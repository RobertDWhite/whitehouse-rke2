# n8n

Event-driven glue for the cluster: https://n8n.internal.white.fm (LAN and
tailnet only).

## Workflows live in Git

`workflows/*.json` is the source of truth. On every start the
`import-workflows` init container imports each file and publishes or
unpublishes it to match its `active` flag. The files are mounted from a
generated ConfigMap, so changing one rolls the pod.

- **Changing a workflow:** edit the Code node scripts in `src/js/` and the
  wiring in `src/build.py`, run `python3 apps/misc/n8n/src/build.py`, and
  commit both the sources and the regenerated `workflows/*.json`. `//@include
  lib_x` pastes a shared helper (the Code node sandbox has no imports). A
  UI-only change to a managed workflow is overwritten on the next rollout;
  `scripts/export-workflow.sh` exports one if you prototype in the UI.
- **New workflow:** build it in the UI, export it the same way, and add the
  file to `configMapGenerator` in `kustomization.yaml`. Workflows without a
  file are left alone and are not backed up by Git.
- **Workflow state** (dedupe ledger, block expiry dates) is n8n static data in
  Postgres. It survives re-imports.

There are no n8n credentials. Code nodes read API keys, ntfy topics and the
link-signing key from the `n8n-workflow-env` Secret through `$env`
(`N8N_BLOCK_ENV_ACCESS_IN_NODE=false`). Core keys (`N8N_ENCRYPTION_KEY`, the DB
password, the owner) are in `n8n-core` and are not exposed to workflows.
Settings that are not secret are in `25-config.yaml`.

The owner account is managed from the Secret (`N8N_INSTANCE_OWNER_*`); its
password is in the `n8n-owner` document of `10-secret.sops.yaml`.

## Notifications and action links

Notifications go to the Matrix **Security** and **Media** rooms through the
hookshot webhooks `n8n-security` and `n8n-media` (`MATRIX_WEBHOOK_*` in the
Secret; created with `apps/social/matrix-stack/hookshot/mkwebhook.sh`).
Action links (Block, Ignore, Undo, Retry, Write clean audio) point at
`https://n8n.internal.white.fm/webhook/...`, so the device must be on the LAN
or tailnet.

Opening a link only shows a confirmation page. The action runs when you press
its button (a POST), so link previews and accidental taps change nothing.
Each link carries an HMAC signature (`ACTION_SIGNING_KEY`) over its
parameters and an expiry (`ACTION_LINK_TTL_HOURS`, 48 h). Tampered or expired
links are rejected.

ntfy is optional: set `NOTIFY_NTFY: "true"` to also send each notification to
the `NTFY_TOPIC_SECURITY` / `NTFY_TOPIC_MEDIA` topics, with tap-to-act buttons.

Machine callers authenticate with bearer tokens:

| Caller | Webhook | Token |
| --- | --- | --- |
| Alertmanager `security` receiver | `/webhook/security/alertmanager` | `INBOUND_TOKEN_OBSERVABILITY` (`observability/n8n-webhook`) |
| UniFi IPS collector | `/webhook/security/ips` | same |
| FileBot watcher sidecar | `/webhook/media/filebot` | `INBOUND_TOKEN_FILEBOT` (`media/filebot-watch`) |

## Security: IPS triage and block approval (`secIpsTriage0001`)

1. Input: UniFi IPS events from the collector (severity at or above
   `SEC_IPS_MIN_SEVERITY`, public source IPs only) and Alertmanager security
   alerts. Security alerts are grouped by host, so the workflow also reads the
   alert's syslog window from Loki and takes the most frequent public source
   IPs.
2. Dedupe: skips IPs that are blocked or ignored, or that were notified in the
   last `SEC_RENOTIFY_HOURS`. Notifies about at most
   `SEC_MAX_NOTIFICATIONS_PER_RUN` IPs per run.
3. Enrichment: RDAP whois, MISP attribute search (user
   `n8n@misp.white.fm`, role User), IntelOwl keyless IP analyzers (user `n8n`;
   waits up to `INTELOWL_WAIT_SECONDS`), Yeti observable search (user `n8n`),
   and the local sighting history. Each lookup fails independently.
4. Summary: qwen-flash (GB10), with structured output and thinking off.
   Falls back to a rule-based line when the model is unavailable.
5. Matrix (Security room): summary plus **Block 30d** and **Ignore 7d** links.
6. Block adds the IP to the UniFi address group `UNIFI_BLOCK_GROUP_ID` over
   TLS pinned to `UNIFI_TLS_SHA256` (the same pin as the IPS collector). It
   then logs `job="n8n_security_actions"` to Loki and posts a confirmation
   with an **Undo** link. A daily run at 04:15 removes blocks older than
   `SEC_BLOCK_DAYS`. Group members added by hand get the same expiry.

**UniFi setup** (created 2026-11-29): address group `n8n-blocklist`
(`UNIFI_BLOCK_GROUP_ID`) and seven BLOCK policies named
`n8n blocklist -> <zone>`, one for each pair from External to Internal, Cluster,
IoT, Dmz, Hotspot, Vpn and Gateway. Each one is first in its zone pair, ahead of the port-forward
and HomeKit allows. n8n signs in with the Home Assistant UniFi account
(`UNIFI_USERNAME`/`UNIFI_PASSWORD` in the Secret). Only IPv4 is blocked.

## Media: FileBot events and clean-audio (`mediaFilebotEvt1`)

The `filebot-watch` sidecar in the FileBot pod (`apps/media/media/filebot-watch`)
tails `/config/log/amc.log` and posts each AMC result to n8n as its own
request:

- **moved:** files that land in Movies or Documentaries (Movies) start a
  clean-audio dry run (`CLEAN_AUDIO_ON_IMPORT`: `movies`, `all` or `off`).
  n8n checks the job every `CLEAN_AUDIO_POLL_MINUTES`. When the job is done,
  the Media room gets the report with a **Write clean audio** link, which runs
  `clean_start dry_run=false`.
- **failed / skipped / run_failed:** the Media room gets the reason and a
  **Retry** link. Retry calls the sidecar, which removes the file from AMC's exclude
  list so the next AMC pass (within 5 minutes) processes it again. For
  "already exists" skips, deal with the library copy first.

## Ops: recovery desk and daily digest (`opsRecovery00001`)

The vpn-proxy and dns watchdogs heal routine failures by themselves. This
workflow covers what they leave to a human and posts to the Matrix **Server**
room:

- **Every 5 minutes:** every VPN backend down (the kill switch holds; routes
  are never changed, the fix is the VPN), fewer than `DNS_MIN_SERVING`
  Technitium pods answering, dnscrypt-proxy down, pods in CrashLoopBackOff
  longer than `OPS_CRASHLOOP_MINUTES`, IntelOwl jobs pending longer than
  `OPS_INTELOWL_STUCK_HOURS`. Each problem is posted once (again after
  `OPS_RENOTIFY_HOURS`) with signed links (Restart, Restart pod, Restart VPN
  backends, Flush DNS cache) and a "Recovered" note when it clears.
- **Daily 08:30:** Argo CD apps unhealthy or out of sync for over a day,
  ClusterSecretStores not ready, CronJobs whose last run failed, pods pending
  over an hour. Silent when there is nothing to report.

Kubernetes access is the `n8n` service account (`70-rbac.yaml`): read-only
cluster-wide, and `n8n-restarter` (patch Deployments/StatefulSets, delete
pods) bound only in the namespaces of `RECOVERY_RESTART_NAMESPACES` (the
Technitium binding lives in `platform/networking/technitium`). The token is
in env (`K8S_TOKEN`) because Code nodes cannot read files.

## Home: unknown faces (`homeFaces0000001`)

Every 2 minutes n8n reads new Double Take matches. A face that passed the size
checks but matched nobody goes to the **Protect** room (one per camera per
`FACE_COOLDOWN_MINUTES`) with a **Review** link: the page shows the boxed
snapshot and a button per trained person, a new-name field and Ignore.
Pressing a name calls Double Take `POST /api/train/add/<name>` with the match,
so answering trains recognition. With `FACE_AWAY_ALERT`, a known face while
every `person.*` in Home Assistant is away is flagged too. Names come from
Double Take at runtime; none are stored in this repo.

## Home: weekly device health (`homeHealth000001`)

Sunday 10:00, **Server** room: Home Assistant devices with unavailable
entities (new this week, back since last week, still out) and batteries below
`HA_BATTERY_LOW_PERCENT`. (n8n has no webhook in the Home Assistant room.)

## Media: new arrivals and weekly Plex summary (`mediaArrEvents01`)

Radarr and Sonarr have a Webhook connection (On Import / On Upgrade) to
`http://n8n.n8n.svc.cluster.local:5678/webhook/media/arr`, Basic auth user
`n8n`, password `INBOUND_TOKEN_ARR`. Movies post "Now available" at once;
episodes are grouped per series after 90 quiet seconds, so a season pack is
one message. Sunday 18:00: Tautulli plays, top movies, shows and users for the
week. qBittorrent stall checks are not built: the NAS qBittorrent API refuses
connections from the cluster.

## Rooms: decisions vs. information

`notify()` (src/js/lib_common.js) sends anything with a signed action link
(`action: 'http'`: Block, Review, Restart, Retry, Write clean audio, Undo), and
the result of acting on one (`outcome: true`: Done, Unblocked, failed,
Recovered after an actionable alert), to the **Actions** room
(`MATRIX_WEBHOOK_ACTIONS`, hookshot `n8n-actions`). The title is prefixed with
its topic room (🛡️ Security, 🎬 Media, 🏠 Protect, 🖥️ Server). Everything else
(digests, deliveries, new arrivals, health reports) stays in the topic room.
Without `MATRIX_WEBHOOK_ACTIONS`, everything goes to the topic rooms.

## Operations

- Image: `docker.io/n8nio/n8n` (stable channel). Renovate bumps it.
- Executions are pruned after 14 days (`EXECUTIONS_DATA_MAX_AGE=336`).
- `25-config.yaml` and the Secret are not hashed into the pod template: after
  changing only those, delete the n8n pod once Argo CD has synced.
- The Code node sandbox has no `URL`/`URLSearchParams`. Workflows build URLs
  by hand.
- IntelOwl and Yeti were unhealthy when this was set up (IntelOwl's worker
  was not consuming its queues; Yeti search timed out). The workflow reports
  them as `pending`/`error` and carries on.
