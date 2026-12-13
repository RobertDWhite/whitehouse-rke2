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

On first use the app downloads `inswapper_128_fp16.onnx`, `gfpgan-1024.onnx` and the
insightface `buffalo_l` pack from Hugging Face through `vpn-proxy` into the
`deep-live-cam-data` volume (local-path on node-50, not backed up). `/app/models` is a
symlink to `/data/models`.

## Egress

Default-deny; only cluster DNS and `vpn-proxy.media` (8888/1080). The media namespace
admits it via `apps/media/media/22b-netpol-deep-live-cam-to-vpn.yaml`; the Linkerd
siblings are in `platform/networking/linkerd-mesh/netpol/`.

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
