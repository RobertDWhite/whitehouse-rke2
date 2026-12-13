# deep-live-cam image

Deep-Live-Cam at a pinned upstream commit on CUDA 13 / cuDNN 9, with Xvfb, fluxbox,
x11vnc, noVNC, filebrowser and nginx under supervisord. Runs as uid 1000; nginx :8080
is the only listener off loopback. Deployment notes: `apps/ai/deep-live-cam/README.md`.

```sh
docker buildx build --platform linux/amd64 --push \
  -t registry.internal.white.fm/deep-live-cam:<date>-<shortsha> images/deep-live-cam
```
