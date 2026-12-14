# Deep-Live-Cam

[Deep-Live-Cam](https://github.com/hacksider/Deep-Live-Cam) (single-image face swap
for images and video) on `rke2-node-50` (RTX 5090), reachable at
`https://deep-live-cam.internal.white.fm` behind Authentik.

Upstream is a desktop PySide6 app, so the image (`images/deep-live-cam`) runs it on a
virtual X display and serves it through noVNC:

| Path | What |
|---|---|
| `/` | noVNC desktop with the Deep-Live-Cam window (auto-restarts if closed) |
| `/files/` | filebrowser over the data volume: upload sources/targets to `input/`, save results to `output/` |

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

## Models

The pod has no internet access, so every model is pre-seeded on the
`deep-live-cam-data` volume (local-path on node-50, not backed up):

- `/data/models`: `inswapper_128_fp16.onnx`, `gfpgan-1024.onnx`, `GPEN-BFR-256.onnx`,
  `GPEN-BFR-512.onnx` (`/app/models` is a symlink here)
- `/data/home/.insightface/models/buffalo_l/` (face detection/recognition pack)

If the volume is lost or a new upstream version wants another model, temporarily
re-add an egress rule (DNS + `vpn-proxy.media`, plus the media-side and `-l5d`
sibling policies; see git history before the egress block) and run, in the pod:

```sh
cd /app && HOME=/data/home HTTPS_PROXY=http://vpn-proxy.media.svc.cluster.local:8888 \
  /opt/venv/bin/python -c "from modules.model_downloader import ensure_model, ensure_insightface_pack as p; p('buffalo_l'); [ensure_model(m) for m in ['inswapper_128_fp16.onnx','gfpgan-1024.onnx','GPEN-BFR-256.onnx','GPEN-BFR-512.onnx']]"
```

`HOME=/data/home` matters: without it the insightface pack lands on the container's
ephemeral filesystem.

## Egress

Blocked. `default-deny` has no egress allowance. The only egress left is the Linkerd
sibling `default-deny-l5d` (`platform/networking/linkerd-mesh/netpol/`), which allows
kube-dns and the linkerd control plane for the mesh proxy. NetworkPolicy can't
scope that to the proxy container, so the app container can still make DNS lookups,
but it can't open a connection anywhere. Ingress is only the gateway and the Authentik
outpost on 8080.

## Authentik SSO

**Already provisioned**: Proxy Provider pk `86` + Application `deep-live-cam-sso` on the
embedded outpost, created via `ak shell` (not in git), same shape as ComfyUI's:

```
POST /api/v3/providers/proxy/   name="Provider for Deep-Live-Cam", mode=proxy,
                                external_host=https://deep-live-cam.internal.white.fm,
                                internal_host=http://deep-live-cam.deep-live-cam.svc.cluster.local:8080
POST /api/v3/core/applications/ slug=deep-live-cam-sso, provider=<pk>
PATCH /api/v3/outposts/instances/<embedded>/  providers=[... , <pk>]
```

## Upgrading

Bump `DLC_COMMIT` in `images/deep-live-cam/Dockerfile`, rebuild and push (amd64 only):

```sh
docker buildx build --platform linux/amd64 --push \
  -t registry.internal.white.fm/deep-live-cam:<date>-<shortsha> images/deep-live-cam
```

then pin the new tag and digest in `kustomization.yaml`.
