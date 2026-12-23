# bitwarden

The household password manager: the official Bitwarden server ("Lite", one
container) at https://vault.internal.white.fm, LAN and tailnet only. A stopped
standby copy on the Synology can take over if the cluster is down.

## Why this setup

- **Official server, not Vaultwarden.** Bitwarden's post-quantum work lands in
  its own server first: ML-DSA signing keys for new accounts since 2026.11, and
  hybrid ML-KEM for sharing keys between users (replacing RSA) planned for 2027.
  Vaultwarden reimplements the API and has trailed client changes before.
- **Transport is already post-quantum.** The gateway negotiates hybrid
  `X25519MLKEM768` TLS 1.3 for this host, and the mesh carries it to the pod over
  mTLS. Vault items themselves are AES-256 encrypted by the clients.
- **SQLite.** One small household vault. The whole state is one directory,
  which makes the hourly archive and the standby restore simple.

## Pieces

| Where | What |
| --- | --- |
| `20-deployment.yaml` | `ghcr.io/bitwarden/lite`, rootless (uid 999), read-only root filesystem. `/etc/bitwarden` on the `bitwarden-data` volume (Longhorn, LUKS-encrypted) |
| `15-certificate.yaml` | Its own Let's Encrypt certificate for `vault.internal.white.fm`, used by the gateway listener `https-vault-internal` via a ReferenceGrant |
| `11-secret.sops.yaml` | Installation ID and key (from bitwarden.com/host) and the `/admin` portal email |
| NAS `/volume1/longhorn-backups/bitwarden/backups` | Hourly archives from Lite's own backup loop (14 days). Each holds the SQLite copy **and** `/etc/bitwarden`, including the data-protection key ring |
| NAS `/volume1/longhorn-backups/bitwarden/tls` | The certificate, copied hourly by the `nas-sync` sidecar |
| NAS `/volume1/docker/compose/bitwarden-standby/` | `compose.yaml`, `failover.sh` (from `standby/`) and `settings.env` (mode 600, not in Git) |

The archives contain the plaintext key ring that protects the stored vault data.
Vault items are still end-to-end encrypted by the users' master passwords, but
treat the NAS folder as sensitive.

## First-time setup

1. Open https://vault.internal.white.fm and create the accounts (registration
   is open only for this step).
2. In each account: Settings > Security > Keys: set the KDF to **Argon2id**
   (default 64 MiB / 3 iterations is fine), then turn on two-step login with a
   **FIDO2 security key** (Settings > Security > Two-step login > Passkey).
3. Close registration: set `globalSettings__disableUserRegistration` to
   `"true"` in `20-deployment.yaml`.
4. Sharing between accounts needs an organization. A self-hosted organization
   needs a licence file from a Bitwarden cloud organization (Families plan),
   uploaded in the web vault. Personal vaults need no licence.

Use the desktop, mobile and browser-extension apps day to day. They ship their
own code. The web vault loads its code from this server.

## Standby on the NAS

Normal state: stopped. Nothing on the NAS writes to the vault.

**Fail over** (cluster down or Bitwarden broken for longer than offline access
covers):

```sh
ssh -i ~/.ssh/id_synology robert@10.100.1.20
sudo /volume1/docker/compose/bitwarden-standby/failover.sh status
sudo /volume1/docker/compose/bitwarden-standby/failover.sh start
```

`start` restores the newest hourly archive into the standby, installs the
certificate and starts it on its own LAN address, **10.100.1.26** (macvlan; DSM
owns 443 on the NAS address). Then send `vault.internal.white.fm` to 10.100.1.26:

- if Technitium still answers: add an A record for `vault.internal.white.fm` ->
  10.100.1.26 (it overrides the `*.internal.white.fm` wildcard);
- if Technitium is down too, the house has no internal DNS at all (clients use
  10.99.5.50/51, both in the cluster). Put `10.100.1.26 vault.internal.white.fm`
  in `/etc/hosts` on the Macs; phones keep working from their offline copy.

Clients need no other change: same URL, same certificate name. Anything changed
since the archive (at most an hour) is not on the standby.

The standby's TLS is Lite's own nginx, which offers classical TLS 1.3 (X25519)
but not ML-KEM. That's fine for an emergency copy; the cluster path stays
post-quantum. `tls443` (socat) passes 443 to Lite's 8443 because DSM's kernel
cannot let an unprivileged process bind low ports.

**Fail back:**

1. If nothing was changed on the standby: `failover.sh stop`, remove the DNS
   override. Done.
2. If items were changed there: take a final backup on the standby, stop it, and
   restore that archive into the cluster before removing the DNS override:

   ```sh
   cd /volume1/docker/compose/bitwarden-standby
   sudo /usr/local/bin/docker compose exec bitwarden /backup-db.sh
   sudo ./failover.sh stop
   # newest file in /volume1/docker/appdata/bitwarden-standby/backups/
   ```

   Copy that archive into `/volume1/longhorn-backups/bitwarden/backups/`, scale
   the cluster Deployment to 0, run `/restore-db.sh /backups/<archive> --clean --yes`
   in a one-off pod with the same volumes (or `kubectl debug`), and scale back to 1.

**Test it** (safe while the cluster is up, since it binds only 10.100.1.26;
last run 2026-12-23: restore, `/alive`, `/api/alive`, identity and web vault all 200):
`failover.sh start`, then
`curl --resolve vault.internal.white.fm:443:10.100.1.26 https://vault.internal.white.fm/alive`,
log in from a browser with a hosts entry, then `failover.sh stop`.

## Operations

- Upgrades: bump the tag in `20-deployment.yaml` **and** `standby/compose.yaml`
  (then copy it to the NAS and `docker compose pull`). The archive written just
  before the new pod starts is the pre-upgrade copy (`BACKUP_ON_START=1` writes
  another after the new version starts, which is not one).
- Backup log: `kubectl -n bitwarden exec deploy/bitwarden -c bitwarden -- cat /var/log/bitwarden/backup.log`
- Take one now: `kubectl -n bitwarden exec deploy/bitwarden -c bitwarden -- /backup-db.sh`
- Mail (verification, invites, new-device notices) goes through the cluster's
  postfix; its `allow-ingress` policy lists this namespace.
- The break-glass secrets for the cluster itself are **not** in this vault (it
  runs on the cluster). They are in the offline KeePassXC file; see
  `docs/break-glass.md`.
