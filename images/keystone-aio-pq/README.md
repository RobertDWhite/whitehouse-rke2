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
- `patches/aiport_rtsps.py`: the AI Port pulls Protect's camera restream over RTSPS
  (7441) instead of plain RTSP (7447), using the same stream token. Protect's 7441 TLS is
  classical X25519 (no ML-KEM). The build fails if upstream changes the patched line.
  Upstreamed as `aiport.restream_tls` in seeARMS/keystone#160. Once it ships, drop the
  patch and set that option instead.
- No CPU-only/Intel targets; amd64 only.

Build in-cluster (Docker Desktop not required), see the image-build notes in the ops docs:

```sh
docker buildx build --builder k8s-builder --platform linux/amd64 \
  -t registry.internal.white.fm/keystone-aio-pq:0.1.7-3 --push images/keystone-aio-pq
```

To upgrade, change the commit in the `ADD` line (the tag's peeled commit:
`git ls-remote https://github.com/seeARMS/keystone.git 'refs/tags/vX.Y.Z^{}'`), check
upstream's `docker/Dockerfile.aio` and `docker/aio-entrypoint.sh` for changes (the wrapper
depends on the entrypoint starting `postgres -D "$PGDATA"` from PATH), and bump the tag
and digest in `apps/home/keystone/kustomization.yaml`.
