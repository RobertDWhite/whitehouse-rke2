# mcp-gateway

In-cluster mcpproxy for in-cluster agents (today: ZeroClaw). It holds only
self-hosted MCP servers. The Mac's own mcpproxy (with the SaaS upstreams) is
separate and unchanged.

| Upstream | How |
|---|---|
| brain, clean-audio, congress, freshrss, graphiti, jetlog, media, meerkat, nodebyte, obsidian, pages, sdr, tally | HTTP, `https://<name>.internal.white.fm/mcp` through the Envoy gateway (TLS 1.3, X25519MLKEM768) with each server's bearer token |
| kubernetes | `kubernetes-mcp-server`, ServiceAccount `mcp-gateway` bound to the built-in `view` role (no Secrets), `read_only = true`, core toolset |
| grafana | `mcp-grafana`, Grafana service account `mcp-gateway` (Viewer) |
| home-assistant | `ha-mcp` against `https://homeassistant.internal.white.fm` (the "Hermes Agent" long-lived HA token, copied in before Hermes was removed) |
| unifi-network | `unifi-network-mcp` 0.23.1 against 10.100.0.1, same permission policy as the Mac |
| t3-code | T3 Code's MCP over the T3 relay (OAuth), so ZeroClaw can drive T3 threads and agents on request. The one upstream that leaves the house |

Left out on purpose: googlenews and gsc (they query Google), every SaaS
upstream (GitHub, Outlook, gmail-solus, Stripe, Square, LinkedIn, Ingram Micro,
Mosyle, Flashquotes), and the Mac-only ones (homekit, infra, cua-driver).

## Sovereignty

- Image `images/mcp-gateway`: every binary and package pinned and
  checksum-verified at build time; nothing downloads at runtime. Telemetry and
  update checks off (config and environment). Code execution, Docker isolation,
  registries, server add/remove and prompts are off.
- Default-deny NetworkPolicy. In: ZeroClaw only. Out: kube-dns, the Envoy
  pods (:10443), the API servers (:6443), the UniFi gateway (:443), and the
  internet on 443. `51-egress-lockdown.yaml` is a Linkerd `EgressNetwork` deny
  whose only exception is a TLSRoute for the T3 relay hostname (as in Hermes).
- State on a `longhorn-encrypted` (LUKS) volume. Tokens in the SOPS Secret
  `mcp-gateway-secrets`, mounted at `/run/secrets/mcp` and referenced from
  `mcp_config.json` as `${file:...}`, so the config itself is plain text in git.

## Config

`mcp_config.json` (ConfigMap, hash-suffixed) is copied over the live config on
every start. To add a self-hosted server: add it here, put its token in the
Secret as `auth-<name>` (`Bearer <token>`), and, if it is not behind the Envoy
gateway, add an egress rule and regenerate the `-l5d` siblings.

## Clients

Each client has its own mcpproxy credential (sent as `X-API-Key`):

```sh
kubectl -n mcp-gateway exec deploy/mcp-gateway -c mcpproxy -- \
  mcpproxy client add <id> --display-name "<name>" --profile all --expires-in 365d
```

ZeroClaw's lives in `apps/ai/zeroclaw/10-config.sops.yaml`. Credentials expire
after at most 365 days; rotate with `mcpproxy client rotate <id>`.

## T3 sign-in

T3's OAuth server issues only authorization-code tokens (no refresh), valid 30
days. The token is stored encrypted (`oauth-key` in the Secret). To sign in or
renew, forward the pinned callback port and start the login in the pod:

```sh
kubectl -n mcp-gateway port-forward deploy/mcp-gateway 18761:18761 &
kubectl -n mcp-gateway exec -it deploy/mcp-gateway -c mcpproxy -- \
  mcpproxy auth login --server t3-code -c /data/state/mcp_config.json -d /data/state
```

Open the printed URL on the machine running the port-forward and approve.
