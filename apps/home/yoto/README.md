# Yoto Hub (this cluster's configuration)

The app lives in its own public repo, [RobertDWhite/yoto-hub](https://github.com/RobertDWhite/yoto-hub): code, docs, CI, and the Kubernetes base. Image: `ghcr.io/robertdwhite/yoto-hub`.

The Argo CD application (`argo-cd/applications/yoto-app.yaml`) has two sources:

1. `deploy/kubernetes` from that repo's `main`: Deployment, Service, PVC. Hostnames, storage and node placement are patched in the Application.
2. This directory: namespace, SOPS secret (`YOTO_CLIENT_ID`), routes and network policy.

To deploy a new version, release it in the public repo (tag, wait for the image, bump `newTag` in `deploy/kubernetes/kustomization.yaml`). Nothing changes here.

## Access

- UI and API: <https://yoto.internal.white.fm>, internal only. They have no login.
- Episode audio: `https://yoto.white.fm/m/<token>.<ext>`, public through the Cloudflare tunnel. Only `GET`/`HEAD /m/…` is routed (`52-httproute-public.yaml`). At home, Technitium's `*.white.fm` wildcard resolves it straight to Envoy.
- DNS is a proxied CNAME to the tunnel; the ingress entry is in `platform/networking/cloudflared/cloudflared-config.sops.yaml`. cloudflared has no config reloader, and Argo reverts `rollout restart`, so delete its pods one at a time after changing that file.

## Yoto sign-in

The developer app's client ID is in 1Password ("yoto api", Agent Access vault) and `21-secret.sops.yaml`. Allowed callback: `https://yoto.internal.white.fm/auth/callback`. The current refresh token and the podcast → card mapping live in SQLite on the PVC.
