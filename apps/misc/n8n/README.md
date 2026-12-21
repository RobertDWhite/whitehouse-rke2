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

### More inputs to the IPS triage (added 2026-12-08)

- **CrowdSec** (every 5 min): local CrowdSec decisions from Loki
  (`job="crowdsec_decisions"`, written by CrowdSec's http notification with the
  client IP). CrowdSec itself already bans for 4 h.
- **Edge scan** (every 15 min): public clients of the Envoy gateway with at
  least `EDGE_MIN_PROBES` exploit-path probes (`.env`, `.git/`, `wp-login`,
  `phpmyadmin`, ...) or `EDGE_MIN_4XX` 4xx responses in 15 min. Public sites are
  reached through cloudflared, so the client is `cf-connecting-ip` when the
  socket peer is a pod (10.42.0.0/16), else the socket peer - the same rule as
  CrowdSec's `local/envoy-json` parser. Every public client also goes to the
  retro-hunt ledger.

A UniFi block does not stop traffic that comes through the Cloudflare tunnel.
Block therefore also adds a CrowdSec ban (LAPI machine `n8n-security`,
`CROWDSEC_MACHINE_PASSWORD` in the Secret; the LAPI only accepts a
`crowdsec/*` User-Agent at login). The Envoy bouncer enforces it on every route
of the main Gateway (`platform/networking/envoy-gateway/30-crowdsec-extauth.yaml`),
tunnel traffic included; it expires with the block, and Undo removes it. IPv6
addresses (no UniFi ipv6 group) are blocked by CrowdSec only.
Optionally set `CLOUDFLARE_FIREWALL_TOKEN` (Account > Account Firewall Access Rules: Edit)
and `CLOUDFLARE_ACCOUNT_ID` in the Secret to also add an account-wide
Cloudflare IP access rule on Block; Undo and the daily expiry remove it. The
external-dns token is DNS-only and cannot do this.

## Security flows (added 2026-12-08)

Each posts to the Security room (decisions go to the Actions room like the IPS
flow) with signed links, and uses the local model with a rule-based fallback.
Settings are in `25-config.yaml`; `TECHNITIUM_ADMIN_PASSWORD`,
`HEADSCALE_API_KEY` (created 2026-12-08, expires 2027-12-08) and
`AUTHENTIK_TOKEN` (service account `n8n-security`: view events, view and change
users) are in the Secret.

| Workflow | Schedule | Looks at | Links |
| --- | --- | --- | --- |
| `secFalcoTriage01` Falco runtime triage | every 10 min | Falco Error+ events that `runtime-policy.json` does not classify as expected (the classifier is generated by `runtime_policy.py` at build time) | Mute 30d, Restart workload (only in `RECOVERY_RESTART_NAMESPACES`); the message carries a draft policy entry to review into Git |
| `secNewDevice0001` new network devices | every 5 min | UniFi clients never seen before; the first run is a silent baseline; guests are recorded only | Block device (UniFi client block, with Undo) |
| `secDnsThreats001` DNS lookups of known-bad domains | every 15 min | Technitium query logs of all four pods (newest first; a `start` filter scans the whole SQLite table) vs. MISP domain/hostname indicators, parents included | Block domain (all pods), Block device, Ignore 7d |
| `secKubeAccess001` Kubernetes access check | every 5 min | audit log: exec/attach, secret reads by non-system users, RBAC changes outside Argo CD / control plane, per identity + source IP | It was me (silence 12 h), Not me (incident steps) |
| `secTrivyDigest01` weekly Trivy digest | Monday 09:00 | Critical CVEs with a fixed version in running images, new ones called out | Accept 30d per image |
| `secIdentity00001` tailnet and sign-in events | every 5 min | new Headscale nodes; Authentik failed-login bursts, logins from a new place (country/ASN, or /16 without GeoIP), impersonation, password and admin changes | Expire node, Lock user (with Undo) |
| `secCertWatch0001` Certificate Transparency | daily 07:00 | crt.sh for `CT_DOMAINS`; new certificates from issuers not in `CT_EXPECTED_ISSUERS` | crt.sh link |
| `secRetroHunt0001` MISP retro-hunt | daily 05:00 | indicators MISP added in the last day vs. 30 days of the `job="n8n_observed"` ledger (gateway clients, alerting IPs, DNS names; each value once per day) | Block IP / Block domain |

MISP had no enabled feeds until 2026-12-08, so every lookup returned 0 hits.
`apps/misc/misp/manifests/cronjobs/ensure-feeds.yaml` now keeps a curated set
enabled. The workflow ConfigMap is about 620 KB of the 1 MiB limit.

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

## Brain: recording names (`brainRecNames001`)

Every 5 minutes n8n lists Riffado's recordings. A newly transcribed one is
compared with the calendar events around it (brain-sync's `/events`, every
calendar of the household Google account; no Google login in n8n). If any
overlap, the **Brain** room gets the best matches and a **Choose name** link:
a page with one button per event, a field for any other name, and Keep. No
overlap, no message. Links last 14 days.

- `RECORDING_AUTO_RENAME: "true"` renames clear matches right away and posts a
  **Change name** link instead.
- A chosen name is put back when Riffado's automatic title replaces it after a
  re-transcription. A rename by hand in Riffado is left alone.
- `RIFFADO_COOKIE` is a signed Riffado session (its API keys are read-only),
  so it has full access to the Riffado account. It is the `sessions` row with
  `user_agent = 'n8n-recording-names'` in Riffado's database and lasts one
  year; delete the row to revoke it. When it stops working n8n says so in the
  Brain room. `scripts/riffado-session.py` makes a new one.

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
