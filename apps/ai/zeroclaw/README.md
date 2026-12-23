# ZeroClaw

Local-only personal agent; replaced Hermes on 2026-12-23. Matrix bot
`@zeroclaw:white.fm` and iMessage (through the BlueBubbles bridge below), model Qwen4 via `qwen-router`, tools from the internal MCP
servers. Upstream: <https://github.com/zeroclaw-labs/zeroclaw> (Apache-2.0).

## Data sovereignty

- **No cloud anywhere.** The image is compiled here from a pinned upstream commit
  with only the agent runtime, the Matrix and generic-webhook channels, the
  gateway and Prometheus metrics (`images/zeroclaw/build.sh`). The SaaS tools (Composio, Google
  Workspace, Microsoft 365, Jira, Notion, LinkedIn), the coding-CLI bridges and
  every other chat channel are not in the binary.
- **No internet path.** `50-networkpolicy.yaml` is default-deny (ingress only
  from the Envoy gateway, for the dashboard) with egress only
  to kube-dns, `qwen-router:8000`, Synapse `:8008` and the jetlog/tally MCP
  servers `:8080`. `51-egress-lockdown.yaml` adds a Linkerd `EgressNetwork` deny
  for anything outside the cluster, with no exceptions. The Mac mini
  (BlueBubbles) is on the LAN, inside Linkerd's cluster networks.
- **In-mesh, post-quantum.** The namespace is Linkerd-meshed; every hop above is
  pod-to-pod mTLS with the hybrid ML-KEM key exchange. The MCP servers and
  Synapse are reached by their Service names, never through the gateway.
- **Encrypted at rest.** All state (memory, history, Matrix crypto store and
  session, workspaces) lives on `zeroclaw-data`, a LUKS Longhorn volume
  (`platform/storage/storage/zeroclaw`, aes-xts-plain64, 512-bit key, argon2id).
  Velero skips the volume; Longhorn backups carry it encrypted.
- **Secrets in git are SOPS-wrapped** to the hybrid PQ age recipient:
  `10-config.sops.yaml` (the whole `config.toml`: Matrix password, MCP tokens)
  and the volume key.

## Config

Edit config in the dashboard and press **Reload daemon** (`allow_remote_admin`
is on; only paired browsers can do it). The live `config.toml` lives on the
encrypted volume and survives restarts; it also holds the paired browsers.

`10-config.sops.yaml` is the seed and the backup: an init container copies it in
only when no live config exists. After meaningful dashboard changes, ask for
them to be exported back to git. To reset to git's version:

```sh
# from a debug container sharing the pod's process namespace (uid 65534)
rm /proc/1/root/zeroclaw-data/config/config.toml   # then restart the pod
```

- Agent `assistant`, risk level `supervised`: medium-risk tool calls ask for
  approval in the chat, high-risk ones are blocked. Only memory and the
  calculator are pre-approved.
- Who may talk to it: peer group `owner` = `@robert:white.fm` only.
- Rooms: `allowed_rooms` lists the four rooms Hermes was in (Scheduling, Hermes,
  the direct room with Hermes, Hermes Media). Other rooms are ignored; to add
  one, add its canonical ID (Element: Room settings, Advanced) and invite the bot.
- MCP: one server, `gateway` (the in-cluster mcpproxy in `apps/ai/mcp-gateway`,
  credential `zeroclaw`, header `X-API-Key`), granted through bundle `home`. New
  tools are added to the gateway, not here. Read-only gateway calls
  (`retrieve_tools`, `describe_tool`, `read_cache`, `call_tool_read`) are
  pre-approved; `call_tool_write`/`call_tool_destructive` ask in the chat.
- Voice: speech-to-text on Speaches (Whisper large-v3-turbo, GB10) and
  text-to-speech on Kokoro (`af_heart`), both in-mesh.
- Memory: SQLite on the volume, recalled by keyword plus meaning. Embeddings
  come from the Qwen3 embedder in `apps/ai/graph` (TEI, 1024 dims).
- Personality and skills: copied from Hermes on 2026-12-23. `SOUL.md`,
  `IDENTITY.md`, `USER.md`, `MEMORY.md` and `TOOLS.md` are in
  `/zeroclaw-data/config/agents/assistant/workspace/`. Hermes's six home skills
  (jetlog-flights, media-arr-stack, manual-media-file-triage,
  synology-diagnostic, k8s-network-diagnostics, k8s-database-major-upgrades) are
  in the `home` skill bundle at `/zeroclaw-data/config/shared/skills/home/`.
  These files live only on the volume. Edit them in the dashboard
  (Personality) or from a debug container.

## Matrix

The account was registered with `register_new_matrix_user` (no admin). ZeroClaw
logs in with the password and keeps its device and crypto store on the encrypted
volume. To use it, invite `@zeroclaw:white.fm` to a room from `@robert:white.fm`.

For encrypted rooms, either:

- cross-sign its device with `apps/social/matrix-stack/bots/cross-sign-bot.sh
  @zeroclaw:white.fm --reset` after the first start, or
- give it a recovery key (log into the bot in Element once, Settings → Security
  → Secure Backup → generate, then set `recovery_key` in `[channels.matrix.home]`).
  It then restores room keys and cross-signing on its own after any state loss.

## iMessage

BlueBubbles on the Mac mini is signed into Robert's own iMessage account, so the
bridge (`imessage-bridge/`, Python standard library, same namespace) decides
what ZeroClaw sees:

- Only Robert's own messages are forwarded, never other people's, so ZeroClaw
  never answers a contact as him.
- Everything he writes in his note-to-self chat is forwarded. In any other chat,
  only messages starting with `zc` are forwarded (prefix stripped).
- Replies go only to a chat he triggered in the last 30 minutes. The bridge
  drops the echo of its own sends.

Flow: BlueBubbles refuses webhooks to LAN addresses (it resolves the host and
blocks private IPs), so the bridge polls `/api/v1/message/query` every 3 s, from
"now" on, and posts each allowed message HMAC-signed to ZeroClaw's webhook
channel `webhook.imessage` on :8091 as sender `robert` (peer group
`owner-imessage`). ZeroClaw POSTs replies to the bridge's `/send` (Bearer token,
ClusterIP only), which sends them with BlueBubbles `/api/v1/message/text`
(AppleScript). Secrets (BlueBubbles password, tokens, Robert's iMessage
addresses) are in `imessage-bridge/secret.sops.yaml`; the send token and HMAC
secret are also in ZeroClaw's `[channels.webhook.imessage]`. The peer group
was added to the live config by hand (`zeroclaw config set` cannot create a new
map entry). Text only: attachments arrive as a note.

## T3 / OpenCode

ZeroClaw has no chat-completions API, so `agent-api/server.py` (Python standard
library) provides one at `https://zeroclaw-api.internal.white.fm/v1` (internal
listener, Bearer key from `agent-api/secret.sops.yaml`, model `zeroclaw`). Each
request sends the latest user message, HMAC-signed, to ZeroClaw's
`webhook.t3` channel (:8092) as sender `robert`. ZeroClaw replies to
`agent-api /reply`, and the API returns the reply once ZeroClaw has been quiet for
4 s. Replies stream with keep-alive comments. A conversation maps to one ZeroClaw
thread, keyed by a hash of its first user message, so ZeroClaw keeps the history
and runs its own tools. OpenCode on the Mac has provider `zeroclaw` and a
tools-off agent `zeroclaw`. In T3, pick OpenCode -> ZeroClaw with agent=zeroclaw.

## Dashboard

<https://zeroclaw.internal.white.fm> (internal gateway only, `53-httproute-internal.yaml`).
There is no SSO in front: the gateway requires device pairing, so a new browser
needs the one-time pairing code from the log:

```sh
kubectl -n zeroclaw logs deploy/zeroclaw -c zeroclaw | grep -i pair
```

Config edits made in the dashboard do not survive a restart (see Config above).

## Checking that nothing leaves

Any attempt to reach the internet hits the `EgressNetwork` deny in the proxy
before the NetworkPolicy drops it, so it shows up in the proxy's metrics:

```sh
linkerd diagnostics proxy-metrics -n zeroclaw deploy/zeroclaw | grep -i egressnetwork
```

## Upgrading

Bump `VERSION`/`COMMIT` in `images/zeroclaw/build.sh`, read the upstream
changelog for new default features or outbound calls, rebuild, and pin the new
tag and digest in `kustomization.yaml`.
