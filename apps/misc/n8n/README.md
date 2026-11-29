# n8n

Event-driven glue for the cluster: https://n8n.internal.white.fm (LAN and
tailnet only).

## Workflows live in Git

`workflows/*.json` is the source of truth. On every start the
`import-workflows` init container imports each file and publishes or
unpublishes it to match its `active` flag. The files are mounted from a
generated ConfigMap, so changing one rolls the pod.

- **Changing a workflow:** edit it in the UI, then run
  `scripts/export-workflow.sh <workflow-id>` and commit the file. A UI-only
  change to a managed workflow is overwritten on the next rollout.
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

## Operations

- Image: `docker.io/n8nio/n8n` (stable channel). Renovate bumps it.
- Executions are pruned after 14 days (`EXECUTIONS_DATA_MAX_AGE=336`).
- The Code node sandbox has no `URL`/`URLSearchParams`. Workflows build URLs
  by hand.
- IntelOwl and Yeti were unhealthy when this was set up (IntelOwl's worker
  was not consuming its queues; Yeti search timed out). The workflow reports
  them as `pending`/`error` and carries on.
