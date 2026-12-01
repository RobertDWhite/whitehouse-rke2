# tally

Personal finance backend (Copilot Money replacement) for the Tally iOS app.

- **Source / image:** private repo `RobertDWhite/tally` (`backend/` Go API,
  `ios/` SwiftUI app). Built with the in-cluster buildx builder and pushed to
  `registry.internal.white.fm/tally`; pin tag + digest in `kustomization.yaml`.
- **API:** `https://tally.internal.white.fm/api/v1/...` (internal only), bearer
  `TALLY_API_TOKEN`. `/healthz` is open.
- **Bank sync:** SimpleFIN Bridge, polled every `SYNC_INTERVAL` (4h). Set up
  from the app (Settings → Bank connection) with a SimpleFIN setup token; the
  claimed access URL is stored AES-GCM sealed with `TALLY_SECRET_KEY`.
- **History:** Copilot CSV import (Settings → Import from Copilot), deduped
  against SimpleFIN rows; re-importing the same file is a no-op.

## Data protection

| Layer | What | Where | Retention |
| --- | --- | --- | --- |
| Longhorn replicas | live `pgdata` volume | cluster nodes | — |
| Longhorn `default` recurring group | hourly snapshot + nightly volume backup | Synology `longhorn-backups` NFS | per group |
| `tally-postgres-dump` CronJob | `pg_dump -Fc` every 6h, verified with `pg_restore --list` | Synology `Personal/Tally/db-backups` | 30 days |
| Velero `daily-critical` | namespace manifests + CSI snapshot of `pgdata` (pre-hook `CHECKPOINT`) | Garage S3 | 7 days |

### Restore from a NAS dump

```sh
kubectl -n tally scale deploy/tally --replicas=0
kubectl -n tally run restore --rm -it --image=postgres:17-alpine --env=PGPASSWORD=... \
  --overrides='{"spec":{"volumes":[{"name":"nas","persistentVolumeClaim":{"claimName":"tally-nas"}}],"containers":[{"name":"restore","image":"postgres:17-alpine","stdin":true,"tty":true,"volumeMounts":[{"name":"nas","mountPath":"/nas"}]}]}}' -- sh
# inside: pg_restore --clean --if-exists -h tally-postgres -U postgres -d tally /nas/Tally/db-backups/tally-<stamp>.dump
kubectl -n tally scale deploy/tally --replicas=1
```

The restore pod needs the `app: tally-postgres-backup` label to pass the
NetworkPolicy (add it under `metadata.labels` in the override).

## Secrets (`11-secret.sops.yaml`)

| Key | Meaning |
| --- | --- |
| `POSTGRES_PASSWORD` | database password |
| `TALLY_API_TOKEN` | bearer token the iOS app sends |
| `TALLY_SECRET_KEY` | seals the SimpleFIN access URL; losing it only means redoing SimpleFIN setup |

SOPS is the only copy (the agents 1Password service account is read-only). Copy them
into 1Password by hand if you want a second source of truth.
