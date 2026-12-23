# yopass

End-to-end encrypted secret sharing at **https://secrets.white.fm** (public, via cloudflared).
Image: `registry.internal.white.fm/yopass`, built from `images/yopass` (upstream Yopass with
our own license key, which turns on secret requests, OIDC, audit log and webhooks).

## Use

- **Send a secret:** sign in (Authentik, app `yopass`, `authentik Admins` only), paste,
  share the link. One-time by default, 1 day default expiry, up to 30 days.
- **Receive a secret:** sign in, **Requests → new request**, send the request link. The other
  person needs no account; what they type or upload is encrypted in their browser to a key
  pair that lives only in *your* browser's storage. Collect it from the Requests page in the
  same browser (or export/import the request to move it). The ciphertext is deleted when you
  collect it.
- Opening a secret link and answering a request link need no sign-in. Creating secrets and
  requests does (`REQUIRE_AUTH`).

## Layout

- One pod: Yopass + Valkey as a native sidecar on 127.0.0.1 (AOF on the `longhorn-encrypted`
  PVC `yopass-valkey`). Valkey only ever holds ciphertext. No backups on purpose: everything
  in it expires within 30 days.
- Secret `yopass-env` (`11-secret.sops.yaml`): `LICENSE_KEY`, `OIDC_CLIENT_ID`,
  `OIDC_CLIENT_SECRET`, `OIDC_SESSION_KEY` (sessions survive restarts).
- Authentik: provider "Provider for Yopass" (redirect `https://secrets.white.fm/auth/callback`,
  strict), application slug `yopass`, bound to `authentik Admins`. Authentik's email scope
  sends `email_verified: false`, hence `OIDC_REQUIRE_VERIFIED_EMAIL=false`.
- Network: in from Envoy only; out to DNS and Envoy:10443 (auth.white.fm) only. Linkerd
  siblings in `platform/networking/linkerd-mesh/netpol/yopass.sops.yaml`.
- Public route `50-httproute-public.yaml` + the `secrets.white.fm` entry in
  `platform/networking/cloudflared/cloudflared-config.sops.yaml`.
- Audit log (NDJSON) goes to stdout, so it is in Loki.

## Crypto

See `images/yopass/README.md`. Everything is post-quantum except secret requests, whose
responder-to-requester encryption is Curve25519 (classical) until OpenPGP.js ships ML-KEM.
