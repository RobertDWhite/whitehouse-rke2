# action1-mcp

In-cluster [MCP](https://modelcontextprotocol.io) server for the
[Action1](https://www.action1.com/) RMM / patch-management API.

- **Source / image:** private repo `RobertDWhite/action1-mcp`, built with
  buildx and pushed to `registry.internal.white.fm/action1-mcp`. Pin tag and
  digest in `kustomization.yaml`.
- **MCP endpoint:** `https://action1-mcp.internal.white.fm/mcp` (tailnet only),
  bearer-gated by `MCP_TOKEN`. `/healthz` is open. DNS is a static A record in
  `platform/networking/technitium/35-zones-secret.sops.yaml`.
- **Tools:** read: organizations, endpoints, groups, missing updates,
  installed software, vulnerabilities, scripts, software repository,
  automations/runs, reports, search, audit trail, raw `api_get`.
  Write: `install_updates`, `reboot_endpoints`, `run_script`,
  `stop_automation_run`. Each one returns a preview of the exact request
  and targets unless called with `confirm=true`. Set `ACTION1_READ_ONLY`
  to `"true"` in `20-deployment.yaml` to make all writes preview-only.

## Secrets (`11-secret.sops.yaml`, SOPS/age)

| Key | Meaning |
| --- | --- |
| `MCP_TOKEN` | Bearer token clients send to `/mcp`. |
| `ACTION1_CLIENT_ID` / `ACTION1_CLIENT_SECRET` | Action1 API credential (console → Configuration → API Credentials). Tools return a "not configured" error while empty. |
| `ACTION1_REGION` | `na`, `na-2`, `eu`, `uk` or `au`. |
| `ACTION1_ORG_ID` | Optional default organization id, so tools can omit `org_id`. |

Edit with `sops apps/ai/action1-mcp/11-secret.sops.yaml`, then restart the
deployment after Argo syncs (the env is read at startup).
