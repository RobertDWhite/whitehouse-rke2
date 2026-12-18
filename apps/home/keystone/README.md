# Keystone

[Keystone](https://github.com/seeARMS/keystone) (Apache-2.0) is a virtual UniFi
**AI Key**: Protect adopts it under UniFi Devices and sends it events. It provides
plain-English and photo search (Find Anything, local CLIP), event descriptions,
native face recognition, and license-plate recognition. Image:
`images/keystone-aio-pq` (upstream v0.1.15 with PostgreSQL 18).

- Protect: UNVR Pro at 10.100.5.10 (Protect 7.4.118)
- Keystone address: `keystone-lb` 10.99.5.61 (MetalLB `cluster-only-pool`, Local)
- Dashboard: https://keystone.internal.white.fm (LAN/tailnet only; no login)
- Captions: `qwen-flash` (qwen3.6-35b-a3b, thinking off) over the mesh
- Transcripts (Protect Speech-to-Text): NVIDIA Nemotron 3.5 Transcribe on `riffado/nemotron-transcribe` over the mesh. Its vLLM starts on demand (24 GiB free on node-50's 5090, ~3 min cold, and the adapter unloads Ollama models from the 5090 first), so the first transcript after 10 idle minutes is slow
- Face Image Enhancement: GFPGAN v1.4 on CPU, unloads after 5 idle minutes
- State: PVC `keystone-data` (`longhorn-retain`): PostgreSQL, device identity, pins, models

## Post-quantum coverage

| Link | Transport | Key exchange |
| --- | --- | --- |
| Keystone → Protect 7442/7443/7444 (control, search, media) | TLS 1.3, leaf pinned | X25519MLKEM768 (OpenSSL 3.5 default; Protect supports it) |
| Protect → Keystone 8080 (adoption API) | TLS, Python ssl on OpenSSL 3.5 | X25519MLKEM768 preferred |
| Protect → Keystone 5432 (Find Anything) | TLS 1.3 only | X25519MLKEM768 only (`postgres-pq.sh`) |
| Keystone → qwen-flash, nemotron-transcribe | Linkerd mTLS | X25519MLKEM768 |
| Browser → Envoy → Keystone dashboard | Envoy TLS, then Linkerd mTLS | X25519MLKEM768 |
| Model downloads (Hugging Face, GitHub CDN) | TLS | X25519MLKEM768 where offered; github.com itself has no ML-KEM, so its redirects fall back to X25519 |
| UDP 10001 discovery | plaintext by protocol | none (MAC/IP/model only, adoption-time) |
| Protect → Keystone 443 (AI Port adoption API) | TLS, Python ssl on OpenSSL 3.5 | X25519MLKEM768 preferred |
| AI Port camera pull, Keystone ← Protect RTSPS 7441 | TLS (`aiport.restream_tls`; default is plain RTSP 7447) | **X25519 only**: Protect's RTSP server offers no ML-KEM |
| AI Port video and detections, Keystone → Protect FLV 7550 | plain TCP unless Protect asks for TLS | **none** |

Certificates are still RSA/ECDSA (Protect pins and checks them). Key exchange is what
protects recorded traffic from later decryption.

**AI Port (PQ exception, accepted 2026-12-05).** The virtual UP AI PORT X gives the G3
cameras smart detections (person, vehicle, animal, package, smart audio, faces, plates).
Protect has no post-quantum option on these paths. `aiport.restream_tls: true`
moves the camera pull from plain RTSP 7447 to RTSPS 7441 (same stream token, classical
TLS). The relay back to Protect's 7550 stays plain TCP unless Protect requests TLS. Pair
cameras in Protect → UniFi Devices → keystone-aiport (capacity: 10 HD cameras).

## Adoption (one time)

Protect learns an unadopted AI Key's address only from UDP 10001 discovery, and the
UNVR is on another VLAN. Use Keystone's unicast announce:

1. Find Protect's discovery port on the UNVR: `ss -ulpn | grep unifi-protect`
   (needs SSH to the console).
2. `kubectl -n keystone exec deploy/keystone -- setpriv --reuid=keystone --regid=keystone --init-groups keystone announce -c /config/config.yaml --port <PORT>`
   Without SSH, send the same packet to every ephemeral port instead (~28k packets, ~12 s;
   other services drop it). This is how it was adopted:

   ```sh
   kubectl -n keystone exec -i deploy/keystone -c keystone -- setpriv --reuid=keystone \
     --regid=keystone --init-groups python3 - <<'PY'
   import socket, time
   from keystone.config import load_config
   from keystone.cli import _read_persisted_device_state
   from keystone.discovery import build_discovery_response
   cfg = load_config("/config/config.yaml")
   s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
   for state, dev, ip in ((cfg.state_dir, cfg.device, cfg.device.advertise_ip),
                          (cfg.state_dir / "aiport", cfg.aiport, cfg.effective_aiport_advertise_ip)):
       if not getattr(dev, "enabled", True) or not (state / "device-state.json").exists():
           continue
       mac, adopted = _read_persisted_device_state(state, dev.mac)
       info = {"mac": mac, "type": dev.model, "sysid": dev.sysid, "version": dev.firmware_version, "uptime": 1}
       pkt = build_discovery_response(info, ip=ip, hostname=dev.hostname, adopted=adopted)
       for port in range(32768, 61000):
           s.sendto(pkt, (cfg.controller.host, port))
           if port % 50 == 0:
               time.sleep(0.02)
   PY
   ```
3. Adopt "keystone" (AI Key) and "keystone-aiport" (AI Port) in Protect → UniFi Devices. Protect rotates the factory
   `ubnt`/`ubnt` login, and Keystone syncs the new password into PostgreSQL.

After adoption Keystone reconnects over TCP; discovery isn't needed again unless the
PVC is lost or the device MACs change.

### Protect 7.4.118+: Ubiquiti-prefixed MACs

Protect 7.4.118 (auto-updated on the UNVR 2026-12-16) refuses AI Key and AI Port
connections whose MAC lacks a Ubiquiti OUI. It drops the control and AI Port sockets
with `close_code=1006` and the Find Anything socket with 4403. Keystone 0.1.14+ generates
Ubiquiti MACs, but an install adopted earlier keeps its old MAC until reset
([upstream notes](https://keystone.armstr.ng/docs/troubleshooting/#protect-7-4-118-mac)):

1. `device.mac` and `aiport.mac` are pinned to Ubiquiti-OUI MACs in `config/config.yaml`.
   Keystone clears the stale adoption state itself when a configured MAC changes
   (models, faces, history, search index and TLS pins are kept). Pinning also keeps the
   identity if the PVC is ever lost.
2. Re-send discovery with the sweep above, then adopt the new "keystone" and
   "keystone-aiport" in Protect → UniFi Devices, re-pair the AI Port cameras, and remove
   the old offline cards.

## Operations

- Logs: `kubectl -n keystone logs deploy/keystone -c keystone`
- Status: dashboard, or `curl -s localhost:8088/api/status` in the pod
- PQ check on 5432: `openssl s_client -starttls postgres -connect 10.99.5.61:5432 -groups X25519MLKEM768`
  (with `-groups X25519` it must fail)
- Upgrade: see `images/keystone-aio-pq/README.md`
