# Deep-Live-Cam

[Deep-Live-Cam](https://github.com/hacksider/Deep-Live-Cam) (single-image face swap
for images and video) on `rke2-node-50` (RTX 5090), reachable at
`https://deep-live-cam.internal.white.fm` behind Authentik. It is a research and
testing desktop for family media: Immich photos, Home Assistant cameras and the
digitised family VHS tapes. It has no internet access.

Upstream is a desktop PySide6 app, so the image (`images/deep-live-cam`) runs it on a
virtual X display and serves it through noVNC:

| Path | What |
|---|---|
| `/` | noVNC desktop with the Deep-Live-Cam window (auto-restarts if closed) |
| `/files/` | filebrowser over the data volume: upload sources/targets to `input/`, save results to `output/` |
| `/files/family/vhs/` | the family VHS conversions (Synology `Media/VHS_Conversions`), **read-only** |

## Limits

- **No live webcam.** The pod has no camera device, so the "Live" mode has nothing to
  open. Use image or video targets. (A virtual camera would need v4l2loopback on
  node-50 plus a way to feed it, which is out of scope.)
- Throughput is a VNC session, so previews are not smooth; processing runs on the
  GPU at full speed regardless.

## On demand

Runs at **0 replicas** in git. Argo ignores `/spec/replicas` on this Deployment, so a
manual scale sticks. Scale down when done so it does not hold a 5090 time-slice or
VRAM next to Riffado's vLLM.

```sh
kubectl -n deep-live-cam scale deployment/deep-live-cam --replicas=1   # start
kubectl -n deep-live-cam scale deployment/deep-live-cam --replicas=0   # stop
```

## Research sources

Inside the desktop (xterm from the fluxbox menu) or with
`kubectl -n deep-live-cam exec deploy/deep-live-cam -c deep-live-cam -- dlc-fetch ...`:

```sh
dlc-fetch immich albums                     # list albums
dlc-fetch immich album "Grandma 1960s"      # originals -> /data/input/immich/<album>/
dlc-fetch immich people                     # named people (Immich face recognition)
dlc-fetch immich person "<name>" --limit 50 # photos of one person
dlc-fetch ha cameras                        # Home Assistant camera entities
dlc-fetch ha snap camera.front_door         # snapshot -> /data/input/ha/
```

The family VHS tapes need no fetching: pick files under `/data/family/vhs` in the
Deep-Live-Cam file dialogs. The mount is read-only, so results always go to
`/data/output`. Code is `tools/dlc-fetch` (a ConfigMap, on `PATH`).

`dlc-fetch` needs credentials in the optional Secret `deep-live-cam-integrations`
(the pod starts without it). Give it dedicated, revocable keys:

- **Immich:** an API key for the account that owns the photos, with only `asset.read`,
  `asset.download`, `album.read`, `person.read`. Do not reuse the iCloud sync or Homepage keys.
- **Home Assistant:** a long-lived token from a dedicated non-admin HA user.

Commit it as `apps/ai/deep-live-cam/40-integrations.sops.yaml`, then add it to a `ksops.yaml`
generator (`IMMICH_API_KEY`, `HA_TOKEN`), and restart the pod.

## Storage and encryption

- `deep-live-cam-data` (50 GiB): Longhorn class `longhorn-deep-live-cam-encrypted`,
  LUKS2 `aes-xts-plain64` with a 512-bit XTS key and an argon2id KDF, 2 replicas,
  `Retain`. Manifests are in `platform/storage/storage/deep-live-cam/`.
- The CSI unlock secret `deep-live-cam-volume-key` is SOPS-encrypted to the
  hybrid post-quantum age recipient (ML-KEM-768 + X25519). Keep a copy in the
  1Password `RKE2` vault as "Deep-Live-Cam Longhorn volume unlock key". GitOps never
  regenerates it (`Prune=false,Delete=false`), and a new value cannot unlock the
  existing volume.
- node-50 needs `cryptsetup` and `dm_crypt` for the volume to attach. Both are part of the
  standard node prep in rke2-ansible.
- Velero skips the pod volumes. File-system backup would copy plaintext out of
  the LUKS volume and walk the NAS archive. Longhorn backups of the volume stay
  encrypted.

## Mesh and network

The namespace is Linkerd-meshed, so in-cluster traffic (gateway/Authentik → pod,
pod → Immich) is mTLS. `50-networkpolicy.yaml` is default-deny:

- **Ingress:** Envoy Gateway and the Authentik outpost on 8080.
- **Egress:** kube-dns, `immich-server:2283` and Home Assistant `10.100.1.30:8123`
  only. Immich admits the pod in `platform/policy/network-policies/immich.yaml`.
- **No internet.** Linkerd siblings (`-l5d`) are in
  `platform/networking/linkerd-mesh/netpol/deep-live-cam.sops.yaml` and `immich.sops.yaml`.

## Models

All weights live on the encrypted volume and were seeded once through a temporary,
hand-applied egress to `vpn-proxy.media`. That path is not in git, and it was removed
after seeding.

- `/data/models`: `inswapper_128_fp16.onnx`, `gfpgan-1024.onnx`, `GPEN-BFR-256.onnx`,
  `GPEN-BFR-512.onnx`
- `/data/home/.insightface/models/buffalo_l/`

To re-seed (new upstream model or lost volume):

1. Apply a temporary egress policy plus its `-l5d` sibling allowing the pod to reach
   `vpn-proxy` (8888) in `media`, and matching ingress in `media`.
2. Run in the pod:
   `cd /app && HOME=/data/home HTTPS_PROXY=http://vpn-proxy.media.svc.cluster.local:8888 /opt/venv/bin/python -c "from modules.model_downloader import ensure_model, ensure_insightface_pack as p; p('buffalo_l'); [ensure_model(m) for m in ['inswapper_128_fp16.onnx','gfpgan-1024.onnx','GPEN-BFR-256.onnx','GPEN-BFR-512.onnx']]"`
3. Delete the temporary policies.

`HOME=/data/home` matters: without it the insightface pack lands on the container's
ephemeral filesystem.

## Authentik SSO

Proxy Provider "Provider for Deep-Live-Cam" and Application `deep-live-cam-sso` on the
embedded outpost, created with `ak shell` (not in git) and modelled on ComfyUI's:
external `https://deep-live-cam.internal.white.fm`, internal
`http://deep-live-cam.deep-live-cam.svc.cluster.local:8080`.

## nginx

`nginx.conf` here is mounted over the image's copy (keep both in sync). `/` is a
small page linking to `vnc.html` rather than a 302. An absolute redirect would point at
nginx's own `http://<host>:8080`, which is unreachable behind the gateway.

## Upgrading

Bump `DLC_COMMIT` in `images/deep-live-cam/Dockerfile`, rebuild and push (amd64 only):

```sh
docker buildx build --platform linux/amd64 --push \
  -t registry.internal.white.fm/deep-live-cam:<date>-<shortsha> images/deep-live-cam
```

then pin the new tag and digest in `kustomization.yaml`.
