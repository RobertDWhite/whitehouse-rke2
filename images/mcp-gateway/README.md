# mcp-gateway image

mcpproxy (smart-mcp-proxy/mcpproxy-go) with the stdio MCP servers the in-cluster
gateway runs: kubernetes-mcp-server, mcp-grafana (both release binaries,
sha256-pinned), ha-mcp and unifi-network-mcp (pinned PyPI versions in their own
venvs). Telemetry and auto-update are off by environment. The pod has no route to
the internet, so nothing here may download at runtime.

Build (in-cluster builder, see images/zeroclaw/README.md):

```sh
docker buildx build --builder zc-builder --platform linux/amd64 \
  -t registry.internal.white.fm/mcp-gateway:<mcpproxy>-<date> --push images/mcp-gateway
```

Bumping a component: change its ARG and checksum, rebuild, pin the new digest in
apps/ai/mcp-gateway/kustomization.yaml, and re-check the upstream for new outbound
calls or telemetry.
