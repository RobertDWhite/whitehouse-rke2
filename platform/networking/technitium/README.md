# Technitium DNS

Cluster-hosted recursive/forwarding DNS with web UI, blocklists, DoH/DoT/DNSCrypt
upstreams, and authoritative zones for the `internal.*` TLDs. Replacement path
for Pi-hole; runs alongside it during cutover.

## Authentication

Two layers, by design:

- **Native OIDC SSO with Authentik.** Technitium 15.1 has built-in OIDC at
  `/api/admin/sso/{get,set}`. An Authentik OAuth2/OpenID Provider is
  created (slug `technitium-sso`) with both hostnames as redirect URIs;
  the issuer + client ID + client secret are stored in
  `30-secret.sops.yaml` and applied to Technitium via API. The UI shows
  an "SSO Login" button that redirects to Authentik. Authentik's
  `authentik Admins` group is mapped to Technitium's `Administrators`.
- **Local fallback** is the Technitium admin password. Recover with
  `sops -d technitium/30-secret.sops.yaml | awk -F': ' '/admin-password/ {print $2}'`
  and reach the UI via `kubectl port-forward technitium-0 5380:5380`. Use
  this if Authentik is unavailable.

To re-create the SSO config (after disaster, or to bootstrap a new install):
see `bin/setup-authentik-sso.md`.

## How records flow

```
35-zones-secret.sops.yaml   ─┐
 (sops-encrypted; edit       │
  with `sops` interactively) │
                             ├─► ksops decrypts → Secret technitium-zones
                             │                              │
                             │                              ▼
                             │              /zones in every Technitium pod
                             │                              │
                             │              sidecar `zone-importer` watches mtime
                             │                              │
                             └────────► Technitium HTTP API on localhost:5380
                                                            │
                                                            ▼
                                                  Authoritative zones
```

The encrypted Secret is the source of truth. Edit via `sops`, push, ArgoCD
applies the new Secret, the sidecar in each pod hot-reloads within ~60s.

## Layout

| File | Purpose |
| --- | --- |
| `bin/pull-from-pihole.py` | Local script — re-seed zones from Pi-hole, writes the encrypted Secret |
| `35-zones-secret.sops.yaml` | sops-encrypted Secret with all zone YAMLs as keys |
| `30-secret.sops.yaml` | sops-encrypted credentials (Technitium admin + Pi-hole API) |
| `10-statefulset.yaml` | 4-replica StatefulSet + `zone-importer` sidecar in each pod |
| `20-service-dns.yaml` | LoadBalancer (MetalLB IPs `10.99.5.50` + `10.99.5.51`) for UDP/TCP 53, DoT/DoQ 853, DoH 443 |
| `25-certificate-dns-tls.yaml` | Let's Encrypt cert + PKCS#12 keystore for `dns.internal.white.fm` (encrypted DNS) |
| `clients/encrypted-dns.mobileconfig` | Apple DoH profile (home-network only via on-demand rules) |
| `21-service-web.yaml` | ClusterIP for the 5380 admin UI |
| `22-service-headless.yaml` | Per-pod DNS for emergency CronJob targeting |
| `40-httproute-internal.yaml` | `technitium.internal.white.fm` + `dns.internal.white.fm` |
| `50-configmap-import-script.yaml` | Sidecar Python script (watch + import) |
| `image/Dockerfile` | Custom Technitium image: upstream binaries on a PQ-capable OS layer (see below) |
| `90-emergency-pihole-sync.yaml` | Disabled by default — manual Pi-hole → Technitium re-sync |

## First-time setup

The credentials Secret and zones Secret have already been generated and
committed. To verify:

```bash
sops -d technitium/30-secret.sops.yaml      | grep -E "(admin|pihole)-password" | sed 's/:.*$/: <set>/'
sops -d technitium/35-zones-secret.sops.yaml | grep -E "^    internal\." | sed 's/:.*$/: <set>/'
```

Recover the Technitium admin password whenever you need it:
```bash
sops -d technitium/30-secret.sops.yaml | awk -F': ' '/admin-password/ {print $2}'
```

(Optional) label your 10G nodes so the soft affinity does something:
```bash
kubectl label node <node-X> network=10g
```

## Updating records (the GitOps way)

Edit the Secret directly with sops — your `$EDITOR` opens the decrypted YAML;
sops re-encrypts on save:

```bash
sops technitium/35-zones-secret.sops.yaml
git commit -am "technitium: add cool-thing.internal.white.fm"
git push
```

Within ~60s of ArgoCD syncing the Secret, every Technitium pod picks up the
change. Confirm:

```bash
kubectl -n technitium logs technitium-0 -c zone-importer --tail=20
dig @10.99.5.50 cool-thing.internal.white.fm
dig @10.99.5.51 cool-thing.internal.white.fm
```

## Re-seeding from Pi-hole

If Pi-hole has new records you want to bring over:

```bash
PIHOLE_PASSWORD=$(sops -d external-dns/pihole-credentials-secret.sops.yaml \
                    | awk -F': ' '/^    password:/ {print $2; exit}') \
  ./technitium/bin/pull-from-pihole.py
git diff technitium/35-zones-secret.sops.yaml   # diff is encrypted — see below
```

The script overwrites the Secret entirely — manual edits to records that exist
in Pi-hole will be replaced. Records you've only added to Technitium (not
Pi-hole) are wiped. Run intentionally.

To get a meaningful diff against the previous version, compare decrypted
content:

```bash
git show HEAD:technitium/35-zones-secret.sops.yaml | sops -d /dev/stdin \
  | diff - <(sops -d technitium/35-zones-secret.sops.yaml)
```

## High availability

The DNS Service has two MetalLB VIPs (`10.99.5.50` + `10.99.5.51`), both
backed by all 4 pods via kube-proxy. Configure your router to use both:
- Primary DNS: `10.99.5.50`
- Secondary DNS: `10.99.5.51`

Both VIPs ultimately serve the same pods, so this is mostly a comfort feature —
real resilience comes from the 4-pod spread + MetalLB L2 failover (sub-10s when
an elected node dies). Add a public secondary in your router (`1.1.1.1` /
`9.9.9.9`) if you want survivable DNS during a full Technitium outage.

## Custom image (post-quantum TLS)

The Technitium container is `registry.internal.white.fm/technitium-dns`, not
upstream's `technitium/dns-server`. Upstream builds on .NET 10 / Ubuntu 24.04,
whose OpenSSL 3.0 has no ML-KEM, so its TLS endpoints (DoT, DoH, web/cluster
on 53443) can only negotiate classical key exchange. .NET on Linux hands TLS
to the system OpenSSL, and OpenSSL 3.5+ offers hybrid `X25519MLKEM768` by
default, so `image/Dockerfile` only swaps the OS layer:

- base `dotnet/aspnet:10.0.x-resolute` (Ubuntu 26.04, OpenSSL 3.5) plus the
  matching Microsoft repo for `libmsquic`;
- `/opt/technitium/dns` copied unchanged from the pinned upstream release
  image; entrypoint, CMD, ports and extra packages match upstream's Dockerfile.

The build fails if the OS OpenSSL lacks ML-KEM. Classical-only clients still
connect (X25519). Plain DNS on 53 is unencrypted and unaffected.

Upgrading (new Technitium release or .NET patch): Renovate opens a PR bumping
the `FROM` lines in `image/Dockerfile`. Merging that deploys nothing by itself.
Rebuild and repin:

```sh
cd platform/networking/technitium/image
docker buildx build --platform linux/amd64,linux/arm64 \
  -t registry.internal.white.fm/technitium-dns:<ver>-pq1 --push .
# then set newTag + digest in ../kustomization.yaml
```

Verify after rollout (expects `Negotiated TLS1.3 group: X25519MLKEM768`):

```sh
kubectl -n technitium port-forward pod/technitium-0 15344:53443 &
openssl s_client -connect 127.0.0.1:15344 -groups X25519MLKEM768 -brief </dev/null
```

To drop back to upstream, delete the `newName`/`digest` lines from the
`technitium/dns-server` entry in `kustomization.yaml`.

## Encrypted DNS (DoT / DoH / DoQ)

`dns.internal.white.fm` (the `10.99.5.50` VIP; `.51` also serves it) accepts:

| Protocol | Endpoint |
| --- | --- |
| DNS-over-TLS | `dns.internal.white.fm:853` (TCP) |
| DNS-over-QUIC | `quic://dns.internal.white.fm:853` (UDP) |
| DNS-over-HTTPS | `https://dns.internal.white.fm/dns-query` (HTTP/1.1, 2 and 3) |

DoH listens on pod port 8443 (the VIP Services map 443 to it) because the
Block Page app already binds 443 inside each pod.

Plain DNS on 53 is unchanged. The certificate (`25-certificate-dns-tls.yaml`)
is public Let's Encrypt via DNS-01, so clients trust it out of the box.
cert-manager writes a PKCS#12 keystore (password: `tls-keystore-password` in
`30-secret.sops.yaml`) into Secret `technitium-dns-tls`, mounted optionally at
`/etc/dns-tls`. The `zone-importer` sidecar's `ensure_encrypted_dns()` turns the
protocols on once the file exists (at startup and every ~5 min), and Technitium
reloads the file on renewal. TLS key exchange is hybrid post-quantum
(`X25519MLKEM768`) for clients that offer it (see "Custom image").

Clients:

- **Fleet-managed Apple devices** (fleets Family - macOS, iPhones, iPads) get
  `apps/misc/fleet/gitops/lib/apple/profiles/encrypted-dns.mobileconfig`:
  Technitium DoH at home; off-site the device uses the local network's DNS.
  Apple activates only one DNS settings payload at a time, so the profile
  must carry just this one (an earlier home + Cloudflare-away version left
  the Technitium payload disabled and devices on plain UDP at home).
- **Other Apple devices (macOS/iOS/iPadOS):** install `clients/encrypted-dns.mobileconfig`.
  It only applies on the home Wi-Fi SSID (or wired with a Technitium VIP as
  DHCP DNS), so it stays out of the way off-site. Don't match Wi-Fi on DNS
  server address: once the profile is active the device's DNS servers are
  the VIPs, so the rule kept matching after leaving home and DNS died.
- **Android:** Settings > Network > Private DNS > `dns.internal.white.fm`.
  This is device-wide and doesn't fall back. Off-site, the name won't
  resolve or connect, so switch it back to Automatic when you leave.
- **Browsers/other:** the DoH URL above.

Check:

```sh
kdig @10.99.5.50 +tls-ca +tls-host=dns.internal.white.fm example.com
curl -s -H 'accept: application/dns-json' \
  'https://dns.internal.white.fm/dns-query?name=example.com&type=A'
openssl s_client -connect 10.99.5.50:853 -servername dns.internal.white.fm \
  -groups X25519MLKEM768 -brief </dev/null
```

## Upstream resolvers + blocklists

Technitium 15.1 doesn't natively support ODoH or DNSCrypt — only plain UDP/TCP,
DoT, DoH, and DoQ. To get ODoH, an in-cluster `dnscrypt-proxy` Deployment
(see `60..62-*`) provides the relay+target dance and Technitium forwards
to it on plain UDP/53.

Topology:
```
client → Technitium pod → dnscrypt-proxy Service (UDP/53)
                              │
                              ▼
                          dnscrypt-proxy Deployment (2 replicas)
                              │
                  ODoH relay → ODoH target → answer
```

Bootstrap defaults applied **once**, on first boot of a fresh Technitium pod:
- Forwarder: `dnscrypt-proxy.technitium.svc.cluster.local` (UDP)
- DNSSEC validation: on
- Blocklist: `https://big.oisd.nl/`

After the first boot the UI is the source of truth — sidecar reloads don't
overwrite forwarder/blocklist settings.

The dnscrypt-proxy config (`60-configmap-dnscrypt-proxy.yaml`) lists 4 ODoH
targets (cloudflare, crypto.sx, koki-ams, ibksturm) and 4 relays. Routes are
randomized per query so each query goes target↔relay independently.

Bootstrap defaults live as env vars on the `zone-importer` container in
`10-statefulset.yaml` — only edit those if you want fresh pods to start
out with a different forwarder.

## Emergency Pi-hole sync

Disabled by default. To run a one-off Pi-hole → Technitium copy without
committing zone changes:

```bash
# 1. Uncomment the resource line in kustomization.yaml:
#    - 90-emergency-pihole-sync.yaml
# 2. Commit + push; ArgoCD applies the suspended CronJob + ConfigMap.
# 3. Trigger:
kubectl -n technitium create job --from=cronjob/pihole-sync sync-now
kubectl -n technitium logs -l job-name=sync-now -f
# 4. Re-comment the line and push to prune the resources.
```

## Cutover from Pi-hole

1. Stand up Technitium (this directory).
2. Verify both VIPs respond:
   ```bash
   dig @10.99.5.50 some.internal.white.fm
   dig @10.99.5.51 some.internal.white.fm
   dig @10.99.5.50 anthropic.com    # confirms recursion through Quad9/Cloudflare
   ```
3. Flip your router's DHCP DNS option to `10.99.5.50` (primary) +
   `10.99.5.51` (secondary).
4. Once happy, remove the Pi-hole `external-dns` deployments
   (`external-dns/deployment-pihole{,-b,-c}.yaml`) and shut down the Pi-holes.
5. Optionally, point CoreDNS upstream at `10.99.5.50` so pods get the
   blocklists too.

## Known caveats

- Sidecar imports *additively* with `overwrite=true`. Removing a record from a
  zone in the Secret will not delete it from Technitium's existing zone —
  delete via UI when needed, or extend `import.py` to compare-and-prune.
- The MetalLB Service uses `externalTrafficPolicy: Cluster`, so Technitium
  query logs show node IPs rather than real client IPs.
- No Prometheus scrape yet — Technitium has no native `/metrics`. Add the
  community exporter later if needed.
