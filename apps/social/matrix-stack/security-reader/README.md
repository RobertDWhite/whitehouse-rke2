# security-reader (@security-bot:white.fm)

A read-only E2EE Matrix reader. It decrypts new messages in two rooms and POSTs
each one to the Grok Bot "Security Bot" webhook routine for triage.

| Room | ID | Encrypted |
|---|---|---|
| Security (Alertmanager, n8n via Hookshot) | `!jwEzzWQBepIokbJtfX:white.fm` | yes (megolm) |
| Actions (Hookshot webhook `n8n-actions`) | `!M1cvqXFdX3lDS3ZRO-avHnZSYF5-NWjWDBcAqb8Q6HM` (room v12) | yes (megolm) |

## Behaviour

- matrix-nio 0.26 (vodozemac) with the crypto store, sync token, dedupe set and
  outbound queue on the `security-reader-state` Longhorn PVC (`/data`).
- Joins only invites from `@robert:white.fm` to the two rooms above. Every other
  invite is logged and ignored (not rejected, so that nothing is written to Matrix).
- Never sends room events. Every room-writing client method (`room_send`,
  receipts, read markers, typing, state, redactions, membership changes other
  than the allowlisted join) is replaced with a guard that raises. The only Matrix
  writes are the join, device-key upload and query, to-device room-key requests for
  undecryptable messages, and the sync filter.
- Skips its own events and anything sent before it first started. On a
  restart it catches up on messages that arrived while it was down (at most
  `CATCHUP_MAX_SECONDS`, 1 h by default). `event_id` dedupe stops replays.
- **Pull mode (default):** every new message is appended to `/data/inbox.jsonl`
  on the PVC and kept for 7 days (`INBOX_RETENTION_HOURS`, default 168), whether
  or not it has been read. Read it from inside the pod:

  ```sh
  kubectl -n matrix exec deploy/security-reader -c reader -- security-inbox read    # unread as JSON, then advance cursor
  kubectl -n matrix exec deploy/security-reader -c reader -- security-inbox peek    # unread, cursor unchanged
  kubectl -n matrix exec deploy/security-reader -c reader -- security-inbox ack 42  # advance cursor to seq 42
  kubectl -n matrix exec deploy/security-reader -c reader -- security-inbox replay 72  # last 72 h, cursor unchanged
  kubectl -n matrix exec deploy/security-reader -c reader -- security-inbox status
  ```

  Each message has these fields: `seq, room_id, room_name, sender, timestamp_ms, event_id, body`.
- **Push mode (optional):** only when `WEBHOOK_SECRET` is set to a real value.
  Webhook payload: `{room_id, room_name, sender, timestamp_ms, event_id, body}`,
  with `Authorization: Bearer $WEBHOOK_SECRET`. Network errors, 5xx, 408, 429 and
  401/403 retry with exponential backoff (1 s to 5 min, and `Retry-After` is honoured).
  Other 4xx responses drop the message. The queue holds at most 1000 messages for 24 h.
- While `WEBHOOK_SECRET` is unset or still `REPLACE_WITH_...`, the bot doesn't
  forward anything. It runs in pull mode only.
- Logs event IDs, rooms, senders and HTTP status codes. It never logs message
  bodies or tokens.

## Files

- `image/`: Dockerfile, `reader.py`, `inbox.py` (pull-mode inbox and the `security-inbox` CLI) and pinned requirements. Built as
  `registry.internal.white.fm/matrix-security-reader:<ver>` and pinned by digest
  in `../kustomization.yaml`.
- `security-reader-secret.sops.yaml`: Secret `matrix-security-reader`
  (`MATRIX_ACCESS_TOKEN`, `MATRIX_DEVICE_ID`, `WEBHOOK_URL`, `WEBHOOK_SECRET`),
  applied by `../ksops-secret.yaml`.
- `provision_matrix.py`: one-time account creation (already run on 2026-12-17).
  It refuses to run again.
- `../bots/cross-signing-security-bot.sops.yaml`: cross-signing seeds (see `../bots/`).

## Setting the webhook secret

```sh
sops set apps/social/matrix-stack/security-reader/security-reader-secret.sops.yaml \
  '["stringData"]["WEBHOOK_SECRET"]' '"<key from the Grok Bot routine panel>"'
# or interactively: sops apps/social/matrix-stack/security-reader/security-reader-secret.sops.yaml
git commit -am "security-reader: set webhook secret" && git push   # via PR
# after Argo syncs the Secret:
kubectl -n matrix rollout restart deploy/security-reader
```

## Rebuilding the image

The `image/` directory has no CI. Build it in-cluster with the buildx kubernetes
driver (amd64), push it to `registry.internal.white.fm`, and update the tag and
digest in `../kustomization.yaml`.

## If the PVC is lost

The device keys go with it. Re-provisioning needs a new login (a new device), a
Secret update, and `../bots/cross-sign-bot.sh @security-bot:white.fm` for the new
device. Robert may also need to re-invite the bot.
