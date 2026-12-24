# Velociraptor image

Upstream release binary on Debian slim, used by both the server Deployment and
the node client DaemonSet in `security/velociraptor`. Bump `VERSION` and both
`SHA256_*` values together (take them from the release assets' digests:
`gh release view vX.Y.Z -R Velocidex/velociraptor --json assets`), then rebuild
for both node architectures and pin the manifest-list digest in
`security/velociraptor/kustomization.yaml`.

```sh
docker buildx build --platform linux/amd64,linux/arm64 --push \
  -t registry.internal.white.fm/velociraptor:0.77.6 images/velociraptor
```

Server and clients must run the same version: upgrade the server first, then
the DaemonSet.
