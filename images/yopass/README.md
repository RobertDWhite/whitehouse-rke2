# yopass

[Yopass](https://github.com/jhaals/yopass) built from the pinned upstream tag, with our own
license key so the business features are on. Deployed by `apps/misc/yopass`
(https://secrets.white.fm).

Changes from upstream's `Dockerfile`:

- `license_public.pem` replaces upstream's `server/src/license_public.pem`. The server only
  checks that `LICENSE_KEY` is an ES256 JWT signed by the embedded public key with an `exp`
  in the future. Our JWT (`cn: whitehouse-rke2`, expires 2037-01-01) is `LICENSE_KEY` in
  `apps/misc/yopass/11-secret.sops.yaml`. The signing key was not kept: to renew or rotate,
  make a new P-256 key pair, replace `license_public.pem`, sign a new JWT
  (`{"alg":"ES256"}`, claims `cn`, `sub`, `exp`), rebuild and update the secret.
- Runtime base is distroless `cc-debian13:nonroot` (uid 65532) instead of `cc-debian12`.
- amd64 only.

Post-quantum: Yopass's own outbound TLS (OIDC to auth.white.fm) is rustls 0.23 with
aws-lc-rs, which offers X25519MLKEM768 first. Browser TLS ends at Cloudflare (hybrid ML-KEM
for browsers that support it); the tunnel runs `--post-quantum`; Envoy to the pod is Linkerd
mTLS (X25519MLKEM768). Secret payloads are AES-256 (OpenPGP symmetric) with the key in the
URL fragment, which is quantum-resistant. **Secret requests are not**: the requester's
browser makes a Curve25519 key pair and responders encrypt to it (classical ECDH), because
OpenPGP.js 6.3 has no ML-KEM yet.

Build in-cluster (Docker Desktop not required):

```sh
docker buildx build --builder k8s-builder --platform linux/amd64 --provenance=false \
  -t registry.internal.white.fm/yopass:17.1.0-wh1 --push images/yopass
```

Renovate opens a "Yopass upstream" PR for new `jhaals/yopass` tags, bumping the `ADD`
commit and the tag comment. After merging: check that `server/src/license.rs` still embeds
`license_public.pem` and verifies the same way, rebuild, then repin `newTag` + `digest` in
`apps/misc/yopass/kustomization.yaml`. After a deploy, the pod log must say
`license key verified`; without it Yopass refuses to start (OIDC needs a license).
