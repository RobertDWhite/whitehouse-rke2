# MySpeed (rebuilt on a supported base)

The upstream `germannewsmaker/myspeed:1.0.9` image is built on `node:18-alpine`
(Alpine 3.19). Both are past end of life and upstream has not released since
v1.0.9, so this image rebuilds the v1.0.9 tag from source on
`node:24-alpine3.25`. npm dependencies are resolved at build time within
upstream's semver ranges, which picks up in-range security fixes.

It also fixes upstream's Ookla existence check (it tests `bin/ookla` but
installs `bin/speedtest`, forcing a download at every start) and installs the
upstream-pinned Ookla and LibreSpeed binaries while building. Server code and
data format are unchanged. It does not migrate or repair the database.

Build for linux/amd64 and linux/arm64, push to the internal registry, and update
`observability/myspeed/10-deployment.yaml` with the resulting manifest-list
digest. The Dockerfile checks both binaries execute without running a network
speed test.

```sh
docker buildx build --platform linux/amd64,linux/arm64 --push \
  -t registry.internal.white.fm/myspeed:1.0.9-node24 images/myspeed
```
