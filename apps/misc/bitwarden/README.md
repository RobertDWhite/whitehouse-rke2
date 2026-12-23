# bitwarden (Vaultwarden)

The household password manager at https://vault.internal.white.fm, LAN and
tailnet only. The server is **Vaultwarden**, the Bitwarden-compatible server;
everyone uses the official Bitwarden apps and browser extensions against it.
A stopped standby copy on the Synology can take over if the cluster is down.

## Why this setup

- **Fully self-hosted.** No licence file, no installation key, nothing sent to
  bitwarden.com. Organizations (shared collections), TOTP codes, attachments
  and emergency access all work without a subscription. The official server
  needs a paid cloud subscription for any of those, which is why it was
  replaced on 2026-12-23 before any accounts existed.
- **Trade-off.** Vaultwarden reimplements the server API and is not audited the
  way Bitwarden's server is, and it adopts new protocol features (such as the
  post-quantum key work Bitwarden is rolling out) after the official server.
  Vault items are still end-to-end encrypted by the official clients, so the
  server only ever stores ciphertext.
- **Transport is post-quantum.** The gateway negotiates hybrid
  `X25519MLKEM768` TLS 1.3 for this host, and the mesh carries it to the pod
  over mTLS.
- **SQLite.** One small household vault; the whole state is one directory.

## Pieces

| Where | What |
| --- | --- |
| `20-deployment.yaml` | `vaultwarden/server`, uid 1000, read-only root filesystem; `/data` on the `bitwarden-data` volume (Longhorn, LUKS-encrypted). Settings in `settings.properties` |
| `15-certificate.yaml` | Its own Let's Encrypt certificate for `vault.internal.white.fm`, used by the gateway listener `https-vault-internal` via a ReferenceGrant |
| NAS `/volume1/longhorn-backups/bitwarden/backups` | Hourly `vaultwarden_*.tar.gz` from the `backup` sidecar (14 days): a consistent SQLite copy (`vaultwarden backup`), `rsa_key.pem`, attachments and sends |
| NAS `/volume1/longhorn-backups/bitwarden/tls` | The certificate, copied hourly by the same sidecar |
| NAS `/volume1/docker/compose/bitwarden-standby/` | `compose.yaml` and `failover.sh` (from `standby/`) |

`rsa_key.pem` signs login tokens; anyone holding an archive could mint
sessions for that server, but still could not decrypt vault items without the
users' master passwords. Treat the NAS folder as sensitive.

There is no `/admin` page (no `ADMIN_TOKEN`). User management happens through
organizations; set an Argon2 `ADMIN_TOKEN` in a SOPS secret if it is ever
needed.

## First-time setup

1. Open https://vault.internal.white.fm and create the accounts (registration
   is open only for this step).
2. In each account: Settings > Security > Keys: set the KDF to **Argon2id**,
   then turn on two-step login with a **FIDO2 security key** (Settings >
   Security > Two-step login > Passkey/FIDO2 WebAuthn).
3. Close registration: `SIGNUPS_ALLOWED=false` in `settings.properties`. Later
   users can still join through an organization invitation.
4. For shared items: New organization (free here), invite the other account,
   confirm them, and share collections.

Use the desktop, mobile and browser-extension apps day to day (set the server
URL to `https://vault.internal.white.fm` at login, under "Self-hosted"). They
ship their own code. The web vault loads its code from this server.

## Standby on the NAS

Normal state: stopped. Nothing on the NAS writes to the vault.

**Fail over** (cluster down or the vault broken for longer than offline access
covers):

```sh
ssh -i ~/.ssh/id_synology robert@10.100.1.20
sudo /volume1/docker/compose/bitwarden-standby/failover.sh status
sudo /volume1/docker/compose/bitwarden-standby/failover.sh start
```

`start` unpacks the newest hourly archive into the standby, installs the
certificate and starts it on its own LAN address, **10.100.1.26** (macvlan; DSM
owns 443 on the NAS address). Then send `vault.internal.white.fm` to 10.100.1.26:

- if Technitium still answers: change the A record for
  `vault.internal.white.fm` to 10.100.1.26;
- if Technitium is down too, the house has no internal DNS at all (clients use
  10.99.5.50/51, both in the cluster). Put `10.100.1.26 vault.internal.white.fm`
  in `/etc/hosts` on the Macs; phones keep working from their offline copy.

Clients need no other change: same URL, same certificate name, same signing
key, so existing logins keep working. Anything changed since the archive (at
most an hour) is not on the standby.

The standby serves TLS itself (Rocket/rustls); `tls443` (socat) passes 443 to
its 8443 because DSM's kernel cannot let an unprivileged process bind low
ports.

**Fail back:**

1. If nothing was changed on the standby: `failover.sh stop`, remove the DNS
   override. Done.
2. If items were changed there: stop it, and copy its data back to the cluster
   before removing the DNS override:

   ```sh
   sudo /volume1/docker/compose/bitwarden-standby/failover.sh stop
   # on the Mac: scale the cluster Deployment to 0, then copy
   # /volume1/docker/appdata/bitwarden-standby/data/{db.sqlite3,rsa_key.pem,attachments,sends}
   # into the bitwarden-data volume with a one-off pod, and scale back to 1
   ```

**Test it** (safe while the cluster is up, since it binds only 10.100.1.26):
`failover.sh start`, then
`curl --resolve vault.internal.white.fm:443:10.100.1.26 https://vault.internal.white.fm/alive`,
log in from a browser with a hosts entry, then `failover.sh stop`.

## Operations

- Upgrades: bump the tag in `20-deployment.yaml` **and** `standby/compose.yaml`
  (then copy it to the NAS and `docker compose pull`). Take a backup first.
- Backup log: `kubectl -n bitwarden logs deploy/bitwarden -c backup`
- Take one now: `kubectl -n bitwarden exec deploy/bitwarden -c vaultwarden -- /vaultwarden backup`
  (writes `db_*.sqlite3` into `/data`; the sidecar's hourly run archives to the NAS).
- Mail (invitations, new-device notices) goes through the cluster's postfix;
  its `allow-ingress` policy lists this namespace.
- The break-glass secrets for the cluster itself are **not** in this vault (it
  runs on the cluster). They are in the offline KeePassXC file; see
  `docs/break-glass.md`.
