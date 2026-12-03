# tally

Personal finance backend (Copilot Money replacement) for the Tally iOS app.

- **Source / image:** private repo `RobertDWhite/tally` (`backend/` Go API,
  `ios/` SwiftUI app). Built with the in-cluster buildx builder and pushed to
  `registry.internal.white.fm/tally`; pin tag + digest in `kustomization.yaml`.
- **API:** `https://tally.internal.white.fm/api/v1/...` (internal only), bearer
  `TALLY_API_TOKEN`. `/healthz` is open.
- **Bank sync:** Plaid (primary, Transactions product only, OAuth to the bank
  where offered) and SimpleFIN (fallback), polled every `SYNC_INTERVAL` (4h).
  Connect banks from the app (Settings → Bank connections). Plaid access tokens
  and the SimpleFIN access URL are AES-GCM sealed with `TALLY_SECRET_KEY`.
- **Public surface:** only `https://tally.white.fm` (`70-links.yaml`): a static
  nginx serving the Apple app-site-association file and the Plaid OAuth return
  page, so iOS can hand OAuth back to the app. It has no route to the API.
  Cloudflare record via external-dns; ingress entry in
  `platform/networking/cloudflared/cloudflared-config.sops.yaml`.
- **History:** Copilot CSV import (Settings → Import from Copilot), deduped
  against synced rows; re-importing the same file is a no-op. New bank
  transactions are categorized from your own history first (merchant memory),
  then rules, then Plaid's categories.

## Security

- Network: the API pod may only reach DNS, Postgres and public 443; Postgres
  and the link host have no egress; the backup job reaches only Postgres.
  Ingress to the API only from the envoy gateway (internal listener).
- No service account tokens are mounted; all containers run non-root with
  read-only root filesystems where the image allows.
- iOS app: Face ID lock, privacy blur in the app switcher, API token only in
  the Keychain (this-device-only).

## Data protection

| Layer | What | Where | Retention |
| --- | --- | --- | --- |
| Longhorn replicas | live `pgdata` volume | cluster nodes | — |
| Longhorn `default` recurring group | hourly snapshot + nightly volume backup | Synology `longhorn-backups` NFS | per group |
| `tally-postgres-dump` CronJob | `pg_dump -Fc` every 6h, verified with `pg_restore --list`, **age-encrypted** | Synology `Personal/Tally/db-backups` (`*.dump.age`) | 30 days |
| Velero `daily-critical` | namespace manifests + CSI snapshot of `pgdata` (pre-hook `CHECKPOINT`) | Garage S3 | 7 days |

### Restore from a NAS dump

Dumps are age-encrypted to a post-quantum recipient (ML-KEM-768 + X25519
hybrid, `age1pq1...`; `backup-seal` refuses X25519-only keys). The identity is
in the `tally-backup-identity` secret; keep a copy in 1Password RKE2 as
"tally backup identity".
Use age 1.3 or newer. Decrypt on a workstation with `age -d -i identity.txt
tally-<stamp>.dump.age > tally.dump`, or in-cluster:

```sh
kubectl -n tally get secret tally-backup-identity -o jsonpath='{.data.identity\.txt}' | base64 -d > /tmp/id.txt
# copy the .age file off the NAS (Personal/Tally/db-backups), then:
age -d -i /tmp/id.txt tally-<stamp>.dump.age > tally.dump && rm /tmp/id.txt
kubectl -n tally scale deploy/tally --replicas=0
kubectl -n tally run restore --rm -i --image=postgres:17-alpine --labels=app=tally-postgres-backup \
  --env=PGPASSWORD=<POSTGRES_PASSWORD> -- pg_restore --clean --if-exists -h tally-postgres -U postgres -d tally < tally.dump
kubectl -n tally scale deploy/tally --replicas=1
```

The `app: tally-postgres-backup` label lets the pod past the NetworkPolicy.

## Secrets (`11-secret.sops.yaml`)

| Key | Meaning |
| --- | --- |
| `POSTGRES_PASSWORD` | database password |
| `TALLY_API_TOKEN` | bearer token the iOS app sends |
| `TALLY_SECRET_KEY` | seals the SimpleFIN access URL and Plaid access tokens; losing it means reconnecting banks, nothing else |
| `PLAID_ENV` / `PLAID_CLIENT_ID` / `PLAID_SECRET` | Plaid production keys (Trial plan, 10 Items). Source of truth: 1Password "plaid api" (RKE2 vault), which also holds the sandbox secret |
| `tally-backup-identity` (separate secret) | age identity that decrypts NAS dumps; not mounted anywhere |

SOPS is the only copy (the agents 1Password service account is read-only). Copy them
into 1Password by hand if you want a second source of truth.
