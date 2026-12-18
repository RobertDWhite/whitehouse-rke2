"""Read-only E2EE Matrix reader for @security-bot:white.fm.

Joins only the rooms Robert invites it to (from an allowlist), decrypts new
messages and forwards each one as JSON to a webhook. It never sends events
into a room: every room-writing method of the client is disabled at startup.

Allowed Matrix writes: joining an allowlisted invite, E2EE key upload/query,
to-device room-key requests, and the sync filter. Nothing else.
"""

import asyncio
import json
import logging
import os
import signal
import sys
import time
from collections import OrderedDict
from pathlib import Path

import aiohttp
import inbox
from nio import (
    AsyncClient,
    AsyncClientConfig,
    ForwardedRoomKeyEvent,
    InviteMemberEvent,
    MatrixRoom,
    MegolmEvent,
    RoomKeyEvent,
    RoomMessage,
    SyncResponse,
)

LOG = logging.getLogger("security-reader")

PLACEHOLDER_PREFIX = "REPLACE_WITH_"


def env(name, default=None, required=False):
    value = os.environ.get(name, default)
    if required and not value:
        sys.exit(f"missing required environment variable {name}")
    return value


HOMESERVER = env("MATRIX_HOMESERVER", required=True)
USER_ID = env("MATRIX_USER_ID", required=True)
ACCESS_TOKEN = env("MATRIX_ACCESS_TOKEN", required=True)
DEVICE_ID = env("MATRIX_DEVICE_ID", required=True)
INVITER = env("MATRIX_ALLOWED_INVITER", "@robert:white.fm")
ROOMS = {r.strip() for r in env("MATRIX_ROOMS", required=True).split(",") if r.strip()}
WEBHOOK_URL = env("WEBHOOK_URL", "")
WEBHOOK_SECRET = env("WEBHOOK_SECRET", "")
STATE_DIR = Path(env("STATE_DIR", "/data"))
HEALTH_FILE = Path(env("HEALTH_FILE", "/tmp/healthy"))
QUEUE_MAX = int(env("QUEUE_MAX", "1000"))
QUEUE_MAX_AGE = int(env("QUEUE_MAX_AGE_SECONDS", str(24 * 3600)))
CATCHUP_MAX = int(env("CATCHUP_MAX_SECONDS", "3600"))
DEDUPE_MAX = 10000

STORE_DIR = STATE_DIR / "store"
STATE_FILE = STATE_DIR / "reader-state.json"


def forwarding_configured():
    return bool(WEBHOOK_URL) and bool(WEBHOOK_SECRET) and not WEBHOOK_SECRET.startswith(PLACEHOLDER_PREFIX)


class State:
    """Persisted watermark, dedupe set and outbound queue (atomic JSON file)."""

    def __init__(self, path):
        self.path = path
        self.watermark_ms = None
        self.seen = OrderedDict()
        self.queue = []
        if path.exists():
            data = json.loads(path.read_text())
            self.watermark_ms = data.get("watermark_ms")
            self.seen = OrderedDict((e, True) for e in data.get("seen", []))
            self.queue = data.get("queue", [])

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        body = json.dumps({"watermark_ms": self.watermark_ms, "seen": list(self.seen), "queue": self.queue})
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.path)

    def mark_seen(self, event_id):
        self.seen[event_id] = True
        while len(self.seen) > DEDUPE_MAX:
            self.seen.popitem(last=False)


class ReadOnlyGuard(Exception):
    pass


def make_read_only(client):
    """Disable every client method that could put an event into a room."""

    def blocked(name):
        async def refuse(*_args, **_kwargs):
            raise ReadOnlyGuard(f"{name} is disabled: this bot is read-only")
        return refuse

    for name in (
        "room_send", "room_put_state", "room_redact", "room_typing", "room_read_markers",
        "update_receipt_marker", "room_invite", "room_kick", "room_ban", "room_unban",
        "room_create", "room_leave", "room_forget", "share_group_session", "set_displayname",
        "set_avatar", "set_presence", "update_room_topic", "room_upload_keys",
    ):
        if hasattr(client, name):
            setattr(client, name, blocked(name))


class Reader:
    def __init__(self):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        STORE_DIR.mkdir(parents=True, exist_ok=True)
        self.state = State(STATE_FILE)
        now_ms = int(time.time() * 1000)
        if self.state.watermark_ms is None:
            # First run ever: nothing sent before the bot started is forwarded.
            self.cutoff_ms = now_ms
        else:
            # Restart: catch up on what arrived while down, bounded; dedupe stops replays.
            self.cutoff_ms = max(self.state.watermark_ms, now_ms - CATCHUP_MAX * 1000)
        self.client = AsyncClient(
            HOMESERVER, USER_ID, device_id=DEVICE_ID, store_path=str(STORE_DIR),
            config=AsyncClientConfig(store_sync_tokens=True, encryption_enabled=True),
        )
        self.client.restore_login(USER_ID, DEVICE_ID, ACCESS_TOKEN)
        make_read_only(self.client)
        self.pending = {}  # megolm session_id -> [(room, MegolmEvent)]
        self.requested_sessions = set()
        self.unencrypted_warned = set()
        self.wake = asyncio.Event()
        self.last_secret_warning = 0.0
        self.synced_once = False
        self.last_prune = 0.0
        if self.state.queue and not forwarding_configured():
            # Messages held for the webhook before pull mode existed: move them to the inbox.
            for item in self.state.queue:
                inbox.append(item["payload"])
            LOG.info("moved %d held webhook message(s) into the inbox", len(self.state.queue))
            self.state.queue = []
            self.state.save()

    # ---------- Matrix callbacks ----------

    async def on_invite(self, room: MatrixRoom, event: InviteMemberEvent):
        if event.state_key != USER_ID or event.membership != "invite":
            return
        if room.room_id in self.client.rooms:
            return
        if event.sender == INVITER and room.room_id in ROOMS:
            LOG.info("accepting invite to %s from %s", room.room_id, event.sender)
            response = await self.client.join(room.room_id)
            LOG.info("join %s -> %s", room.room_id, type(response).__name__)
        else:
            LOG.warning("ignoring invite to %s from %s (not allowlisted)", room.room_id, event.sender)

    async def on_message(self, room: MatrixRoom, event: RoomMessage):
        if room.room_id not in ROOMS:
            return
        if not getattr(event, "decrypted", False) and room.room_id not in self.unencrypted_warned:
            self.unencrypted_warned.add(room.room_id)
            LOG.warning("room %s delivered an UNENCRYPTED m.room.message (%s); forwarding anyway",
                        room.room_id, event.event_id)
        self.accept(room, event)

    async def on_undecryptable(self, room: MatrixRoom, event: MegolmEvent):
        if room.room_id not in ROOMS or not self.is_new(event):
            return
        LOG.warning("cannot decrypt %s in %s yet (session %s from %s); requesting key",
                    event.event_id, room.room_id, event.session_id, event.sender)
        if sum(len(v) for v in self.pending.values()) < 500:
            self.pending.setdefault(event.session_id, []).append((room, event))
        if event.session_id not in self.requested_sessions:
            self.requested_sessions.add(event.session_id)
            try:
                await self.client.request_room_key(event)
            except Exception as error:  # noqa: BLE001
                LOG.warning("room key request for %s failed: %s", event.event_id, type(error).__name__)

    async def on_room_key(self, event):
        session_id = getattr(event, "session_id", None)
        for room, encrypted in self.pending.pop(session_id, []):
            try:
                decrypted = self.client.decrypt_event(encrypted)
            except Exception as error:  # noqa: BLE001
                LOG.warning("retry decrypt of %s failed: %s", encrypted.event_id, type(error).__name__)
                continue
            if isinstance(decrypted, RoomMessage):
                LOG.info("late-decrypted %s in %s", encrypted.event_id, room.room_id)
                self.accept(room, decrypted)

    async def on_sync(self, _response: SyncResponse):
        if not self.synced_once:
            self.synced_once = True
            joined = [r for r in self.client.rooms if r in ROOMS]
            LOG.info("first sync done; joined allowlisted rooms: %s; waiting for invites from %s",
                     ", ".join(joined) or "none yet", INVITER)
        if time.monotonic() - self.last_prune > 3600:
            self.last_prune = time.monotonic()
            pruned = inbox.prune()
            if pruned:
                LOG.info("pruned %d inbox message(s) older than %.0fh", pruned, inbox.RETENTION_HOURS)
        HEALTH_FILE.write_text(str(int(time.time())))
        self.state.watermark_ms = max(self.state.watermark_ms or 0, int(time.time() * 1000) - 5000)
        self.state.save()

    # ---------- forwarding ----------

    def is_new(self, event):
        if event.sender == USER_ID:
            return False
        if event.server_timestamp < self.cutoff_ms:
            return False
        return event.event_id not in self.state.seen

    def accept(self, room, event):
        if not self.is_new(event):
            return
        self.state.mark_seen(event.event_id)
        body = getattr(event, "body", None) or ""
        payload = {
            "room_id": room.room_id,
            "room_name": room.name or room.display_name,
            "sender": event.sender,
            "timestamp_ms": event.server_timestamp,
            "event_id": event.event_id,
            "body": body,
        }
        # Pull mode: always store in the PVC inbox (read with `security-inbox read`).
        seq = inbox.append(payload)
        LOG.info("stored %s (inbox seq %d) from %s in %s (%s)",
                 event.event_id, seq, event.sender, room.room_id, payload["room_name"])
        # Push mode: only when a real webhook secret is configured.
        if forwarding_configured():
            self.state.queue.append({"queued_at": time.time(), "payload": payload})
            dropped = len(self.state.queue) - QUEUE_MAX
            if dropped > 0:
                LOG.warning("webhook queue full; dropping %d oldest message(s)", dropped)
                del self.state.queue[:dropped]
            self.wake.set()
        self.state.save()

    async def forward_loop(self):
        backoff = 1.0
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            while True:
                self.expire_queue()
                if not self.state.queue:
                    self.wake.clear()
                    await self.wake.wait()
                    continue
                if not forwarding_configured():  # pull mode only; never reached in practice
                    self.state.queue.clear()
                    self.state.save()
                    continue
                item = self.state.queue[0]
                event_id = item["payload"]["event_id"]
                status, retry_after = await self.post(session, item["payload"])
                if status is not None and 200 <= status < 300:
                    LOG.info("forwarded %s -> HTTP %d", event_id, status)
                    self.state.queue.pop(0)
                    self.state.save()
                    backoff = 1.0
                    continue
                if status is not None and 400 <= status < 500 and status not in (401, 403, 408, 429):
                    LOG.error("webhook rejected %s with HTTP %d; dropping it", event_id, status)
                    self.state.queue.pop(0)
                    self.state.save()
                    continue
                delay = max(backoff, retry_after or 0)
                LOG.warning("forward of %s failed (%s); retrying in %.0fs (%d queued)",
                            event_id, f"HTTP {status}" if status else "network error", delay, len(self.state.queue))
                await asyncio.sleep(delay)
                backoff = min(backoff * 2, 300.0)

    async def post(self, session, payload):
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {WEBHOOK_SECRET}"}
        try:
            async with session.post(WEBHOOK_URL, data=json.dumps(payload), headers=headers) as response:
                await response.read()
                retry_after = None
                if response.headers.get("Retry-After", "").isdigit():
                    retry_after = min(int(response.headers["Retry-After"]), 900)
                return response.status, retry_after
        except (aiohttp.ClientError, asyncio.TimeoutError) as error:
            LOG.debug("webhook network error: %s", type(error).__name__)
            return None, None

    def expire_queue(self):
        cutoff = time.time() - QUEUE_MAX_AGE
        before = len(self.state.queue)
        self.state.queue = [item for item in self.state.queue if item["queued_at"] >= cutoff]
        if len(self.state.queue) != before:
            LOG.warning("dropped %d queued message(s) older than %ds", before - len(self.state.queue), QUEUE_MAX_AGE)
            self.state.save()

    # ---------- main ----------

    async def run(self):
        client = self.client
        whoami = await client.whoami()
        if getattr(whoami, "user_id", None) != USER_ID or getattr(whoami, "device_id", DEVICE_ID) != DEVICE_ID:
            sys.exit(f"whoami mismatch or login failure: {type(whoami).__name__}")
        LOG.info("logged in as %s device %s; rooms allowlisted: %s; forwarding %s",
                 USER_ID, DEVICE_ID, ", ".join(sorted(ROOMS)),
                 "enabled" if forwarding_configured() else "off (pull mode: security-inbox read)")
        if client.should_upload_keys:
            response = await client.keys_upload()
            LOG.info("device keys upload -> %s", type(response).__name__)
        else:
            LOG.info("device keys already uploaded (crypto store restored)")

        client.add_event_callback(self.on_invite, InviteMemberEvent)
        client.add_event_callback(self.on_message, RoomMessage)
        client.add_event_callback(self.on_undecryptable, MegolmEvent)
        client.add_to_device_callback(self.on_room_key, (RoomKeyEvent, ForwardedRoomKeyEvent))
        client.add_response_callback(self.on_sync, SyncResponse)

        forwarder = asyncio.create_task(self.forward_loop())
        try:
            await client.sync_forever(timeout=30000, full_state=True,
                                      sync_filter={"room": {"timeline": {"limit": 50}}})
        finally:
            forwarder.cancel()
            await client.close()


def main():
    logging.basicConfig(level=env("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stdout)
    logging.getLogger("nio").setLevel(logging.WARNING)
    loop = asyncio.new_event_loop()
    reader = Reader()
    task = loop.create_task(reader.run())
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, task.cancel)
    try:
        loop.run_until_complete(task)
    except asyncio.CancelledError:
        LOG.info("shutting down")
        reader.state.save()


if __name__ == "__main__":
    main()
