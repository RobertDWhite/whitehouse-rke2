"""Pull-mode inbox for security-reader: decrypted messages on the PVC + a read cursor.

The reader daemon appends every new message to /data/inbox.jsonl (one JSON
object per line, each with a monotonically increasing "seq"). Consumers read it
with the CLI below; the cursor (last acknowledged seq) lives in /data/inbox.cursor.
Entries older than INBOX_RETENTION_HOURS (default 168 = 7 days) are pruned.
All access is serialised with flock on /data/inbox.lock.

CLI (inside the pod):
  security-inbox read            unread messages as a JSON array, then advance the cursor
  security-inbox peek            unread messages, cursor unchanged
  security-inbox ack <seq>       advance the cursor to <seq> (after a peek)
  security-inbox replay <hours>  everything from the last <hours>, cursor unchanged
  security-inbox status          counts, cursor, oldest/newest timestamps
"""

import fcntl
import json
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path

STATE_DIR = Path(os.environ.get("STATE_DIR", "/data"))
INBOX = STATE_DIR / "inbox.jsonl"
CURSOR = STATE_DIR / "inbox.cursor"
LOCK = STATE_DIR / "inbox.lock"
RETENTION_HOURS = float(os.environ.get("INBOX_RETENTION_HOURS", "168"))
FIELDS = ("seq", "room_id", "room_name", "sender", "timestamp_ms", "event_id", "body")


@contextmanager
def locked():
    fd = os.open(LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _load():
    if not INBOX.exists():
        return []
    entries = []
    for line in INBOX.read_text().splitlines():
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # torn final line after a crash
    return entries


def _write_atomic(path, text):
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def _cursor():
    try:
        return int(CURSOR.read_text().strip() or 0)
    except (FileNotFoundError, ValueError):
        return 0


def append(payload):
    """Called by the daemon for every new message. Returns the assigned seq."""
    with locked():
        entries = _load()
        seq = (entries[-1]["seq"] if entries else _cursor()) + 1
        entry = {"seq": seq, "stored_at": time.time(), **payload}
        fd = os.open(INBOX, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as handle:
            handle.write(json.dumps(entry) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return seq


def prune():
    """Drop entries older than the retention window (acked or not)."""
    cutoff = time.time() - RETENTION_HOURS * 3600
    with locked():
        entries = _load()
        keep = [e for e in entries if e.get("stored_at", 0) >= cutoff]
        if len(keep) != len(entries):
            _write_atomic(INBOX, "".join(json.dumps(e) + "\n" for e in keep))
        return len(entries) - len(keep)


def _public(entries):
    return [{k: e.get(k) for k in FIELDS} for e in entries]


def main(argv):
    command = argv[1] if len(argv) > 1 else "read"
    with locked():
        entries = _load()
        cursor = _cursor()
        unread = [e for e in entries if e["seq"] > cursor]
        if command in ("read", "peek"):
            print(json.dumps(_public(unread), ensure_ascii=False, indent=1))
            if command == "read" and unread:
                _write_atomic(CURSOR, str(unread[-1]["seq"]))
        elif command == "ack" and len(argv) == 3:
            target = int(argv[2])
            if target > cursor:
                _write_atomic(CURSOR, str(target))
            print(json.dumps({"cursor": max(target, cursor)}))
        elif command == "replay" and len(argv) == 3:
            since = time.time() - float(argv[2]) * 3600
            print(json.dumps(_public([e for e in entries if e.get("stored_at", 0) >= since]),
                             ensure_ascii=False, indent=1))
        elif command == "status":
            print(json.dumps({
                "stored": len(entries), "unread": len(unread), "cursor": cursor,
                "retention_hours": RETENTION_HOURS,
                "oldest_timestamp_ms": entries[0]["timestamp_ms"] if entries else None,
                "newest_timestamp_ms": entries[-1]["timestamp_ms"] if entries else None,
            }))
        else:
            sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
