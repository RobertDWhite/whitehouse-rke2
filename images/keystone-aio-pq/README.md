# keystone-aio-pq

[Keystone](https://github.com/seeARMS/keystone) all-in-one image (virtual UniFi AI Key
plus the Find Anything PostgreSQL database), built from the pinned upstream commit with
post-quantum TLS on every listener. Deployed by `apps/home/keystone`.

Changes from upstream `docker/Dockerfile.aio`:

- PostgreSQL 18 (PGDG) replaces Debian's 17. PostgreSQL 17 pins TLS key exchange to
  the single curve in `ssl_ecdh_curve` (prime256v1). 18's `ssl_groups` takes the
  hybrid group.
- `postgres-pq.sh` wraps `postgres` and starts it with `ssl_groups=X25519MLKEM768` and
  `ssl_min_protocol_version=TLSv1.3`. Protect's Find Anything connection must use
  ML-KEM or it fails.
- Keystone's own TLS (8080 adoption, controller WebSockets 7442-7444, downloads) uses
  Debian trixie's OpenSSL 3.5 defaults, which put X25519MLKEM768 first. The build fails
  if Python links an OpenSSL older than 3.5.
- The AI Port's RTSPS camera pull is upstream's `aiport.restream_tls` (set in
  `apps/home/keystone/config/config.yaml`); the old `patches/aiport_rtsps.py` is gone.
- No CPU-only/Intel targets; amd64 only.

Build in-cluster (Docker Desktop not required), see the image-build notes in the ops docs:

```sh
docker buildx build --builder k8s-builder --platform linux/amd64 \
  -t registry.internal.white.fm/keystone-aio-pq:0.1.15-1 --push images/keystone-aio-pq
```

Renovate opens a "Keystone upstream" PR for each new `seeARMS/keystone` tag, bumping the
`ADD` commit and its tag comment together. To upgrade by hand, change the commit in the
`ADD` line (the tag's peeled commit:
`git ls-remote https://github.com/seeARMS/keystone.git 'refs/tags/vX.Y.Z^{}'`) and the tag
in the comment above it. Either way, check upstream's `docker/Dockerfile.aio` and
`docker/aio-entrypoint.sh` for changes (the wrapper depends on the entrypoint starting
`postgres -D "$PGDATA"` from PATH), rebuild, and bump `newTag` (`tag@sha256:digest`) in
`apps/home/keystone/kustomization.yaml`.
