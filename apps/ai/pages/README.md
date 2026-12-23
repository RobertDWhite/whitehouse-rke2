# pages

Self-hosted static-site host with an MCP upload tool. Source:
[`github.com/RobertDWhite/pages-mcp`](https://github.com/RobertDWhite/pages-mcp)
(also cloned at `~/Documents/GitHub/pages-mcp`).

- **Serve:** `https://<site>.pages.internal.white.fm/` — one subdomain per site,
  open on the internal (tailnet-only) network, no Authentik gate. The apex
  `https://pages.internal.white.fm/` shows a directory index of all sites.
- **Upload (MCP):** `https://pages-mcp.internal.white.fm/mcp` —
  `Authorization: Bearer <MCP_TOKEN>` (`11-secret.sops.yaml`). Extra per-client
  tokens go in `MCP_TOKENS` (comma-separated) in the same secret; the deploy
  token is in 1Password RKE2 "Pages MCP Deploy Token".
- **Storage:** Longhorn PVC `pages-data` (5Gi) at `/data/sites`, one dir per site.
- **Public family plan:** `https://family-rental-plan.white.fm/` — publicly
  readable through Cloudflare, without an Authentik login. The exact-host
  HTTPRoute in `55-httproute-family-rental-public.yaml` sends traffic directly
  to Pages. ExternalDNS manages the proxied DNS record; the cloudflared ingress
  entry forwards this host to the HTTPS gateway. Pages MCP updates to the
  `family-rental-plan` site update both the internal and public URLs.

One Deployment serves both planes on `:8080`, split by Host header. The apex
`pages.internal.white.fm` + the MCP host ride the shared `*.internal.white.fm`
wildcard listener/cert, but the per-site subdomains are a **nested** wildcard
(`*.pages.internal.white.fm`) — two labels deep — so they need a dedicated gateway
listener (`https-pages-internal`) plus a cert SAN, both in
`platform/networking/envoy-gateway/` (`20-gateway.yaml`, `05-certificates.yaml`).

DNS for `internal.white.fm` is served by Technitium from static records in
`platform/networking/technitium/35-zones-secret.sops.yaml` (not external-dns), so a
wildcard `*.pages.internal.white.fm -> 10.99.5.110` A record must be added there,
alongside the `pages` / `pages-mcp` records.

## Writable data files

A site may let its own pages save JSON back by deploying a `pages-writable.json`
that lists the files (see the pages-mcp README). Writes are accepted only on
`WRITE_HOSTS` (`pages.internal.white.fm`, so public `white.fm` hosts stay
read-only), are committed to the `pages-sites` git mirror, and survive redeploys:
a deploy never overwrites a live writable file. The `cards` site uses this for
saved collages (`collages/saved.json`).

## No images in git

The `pages-sites` mirror never contains image files (jpg, png, gif, webp, heic,
svg, ico, ...): pages-mcp excludes them and untracks any found on startup, and
the history was rewritten on 2026-11-03 to remove those already committed.
Images are served from the volume and kept at their source on Synology (e.g. the
Cards archive's `_site/img/`). If the volume is lost, the git restore brings back
pages without images; redeploy each site from its source.

## Sites owned by the brain repo

Some sites are published from the Forgejo repo `WhiteHouse/brain`, where
`Pages/<site>/` is the source of truth. brain-sync (`apps/ai/brain`) deploys
them through this MCP endpoint and redeploys every 30 minutes, so for those
sites edit the repo, not the site; a direct `deploy_site` is overwritten.

## MCP tools

`deploy_site(name, files, replace=True)`, `list_sites()`, `get_site(name)`,
`delete_site(name)`. See the source README for the `files` shape.

## Build / deploy

CI builds `ghcr.io/robertdwhite/pages-mcp` (amd64+arm64) on push to `main`/`v*`.
Pin the digest in `kustomization.yaml`, commit, push — ArgoCD syncs.

```sh
crane digest ghcr.io/robertdwhite/pages-mcp:latest   # -> paste into kustomization.yaml
```

## Register with Claude Code

```sh
sops -d apps/ai/pages/11-secret.sops.yaml | grep MCP_TOKEN
claude mcp add --transport http pages \
  https://pages-mcp.internal.white.fm/mcp \
  --header "Authorization: Bearer <MCP_TOKEN>"
```
