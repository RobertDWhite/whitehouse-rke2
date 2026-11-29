"""FileBot AMC log watcher (sidecar in the filebot pod).

Tails /config/log/amc.log and posts AMC results to n8n:
  moved       [MOVE] from [src] to [dest]
  failed      [AUTO] Failed to process [src] because ...
  skipped     [AUTO] Skipped [src] because ...
  run_failed  a run that ended in "Failure" without naming a file

Serves POST /retry {"path": ...} (bearer WATCH_TOKEN), which removes the path
from AMC's exclude list so the next AMC pass processes it again.

Undelivered events are kept in a queue file and retried, so an n8n restart
does not lose them. On first start the watcher begins at the end of the log
and does not replay history.
"""
import hmac
import json
import os
import re
import socketserver
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen

LOG = os.environ.get("AMC_LOG", "/config/log/amc.log")
EXCLUDES = os.environ.get("AMC_EXCLUDES", "/config/amc-exlude-list.txt")
STATE = os.environ.get("WATCH_STATE", "/config/.filebot-watch.json")
QUEUE = os.environ.get("WATCH_QUEUE", "/config/.filebot-watch-queue.jsonl")
INPUT_ROOT = os.environ.get("AMC_INPUT_ROOT", "/output/complete/")
INTERVAL = float(os.environ.get("WATCH_INTERVAL", "15"))
PORT = int(os.environ.get("WATCH_PORT", "5801"))

MOVE = re.compile(r"^\[MOVE\] from \[(?P<src>.+)\] to \[(?P<dest>.+)\]$")
FAILED = re.compile(r"^\[AUTO\] Failed to process \[(?P<src>.+?)\] because (?P<reason>.+)$")
SKIPPED = re.compile(r"^\[AUTO\] Skipped \[(?P<src>.+?)\] because (?P<reason>.+)$")
RUN_START = re.compile(r"^Run script \[")
RUN_FAILED = re.compile(r"^Failure \(")
lock = threading.Lock()


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class Parser:
    """Turns AMC log lines into events; tracks per-run context."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.tail = []
        self.reported = False

    def feed(self, line):
        line = line.rstrip("\n")
        if RUN_START.match(line):
            self.reset()
            return []
        self.tail = (self.tail + [line])[-8:]
        for event, pattern in (("moved", MOVE), ("failed", FAILED), ("skipped", SKIPPED)):
            match = pattern.match(line)
            if match:
                if event != "moved":
                    self.reported = True
                data = match.groupdict()
                return [{"event": event, "source": data.get("src"), "dest": data.get("dest"),
                         "reason": data.get("reason"), "at": now()}]
        if RUN_FAILED.match(line) and not self.reported:
            self.reported = True
            return [{"event": "run_failed", "tail": self.tail[:-1], "at": now()}]
        return []


def load_state():
    try:
        with open(STATE) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def save_state(state):
    write_atomic(STATE, json.dumps(state))


def write_atomic(path, text):
    folder = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".tmp-")
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    os.replace(tmp, path)


def read_new_lines(state):
    """Return complete new lines since the saved offset; handles rotation."""
    try:
        info = os.stat(LOG)
    except OSError:
        return state, []
    if state is None:
        return {"inode": info.st_ino, "offset": info.st_size}, []
    offset = state["offset"]
    if state.get("inode") != info.st_ino or info.st_size < offset:
        offset = 0
    with open(LOG, "rb") as handle:
        handle.seek(offset)
        data = handle.read()
    end = data.rfind(b"\n")
    if end < 0:
        return {"inode": info.st_ino, "offset": offset}, []
    chunk = data[: end + 1].decode("utf-8", "replace")
    return {"inode": info.st_ino, "offset": offset + end + 1}, chunk.splitlines()


def enqueue(events):
    if events:
        with open(QUEUE, "a") as handle:
            for event in events:
                handle.write(json.dumps(event) + "\n")


def post_event(event):
    request = Request(os.environ["N8N_URL"], data=json.dumps({"events": [event]}).encode(), headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {os.environ['N8N_TOKEN']}"})
    with urlopen(request, timeout=15) as response:
        if response.status // 100 != 2:
            raise OSError(f"HTTP {response.status}")


def flush_queue():
    """Deliver queued events one per request (one n8n execution each, so a
    clean-audio dry run that waits never holds up a failure notice)."""
    try:
        with open(QUEUE) as handle:
            events = [json.loads(line) for line in handle if line.strip()]
    except OSError:
        return
    sent = 0
    for event in events:
        try:
            post_event(event)
        except OSError as error:
            print(f"n8n delivery failed ({len(events) - sent} queued): {error}", flush=True)
            break
        sent += 1
    if sent:
        write_atomic(QUEUE, "".join(json.dumps(event) + "\n" for event in events[sent:]))
        print(f"delivered {sent} event(s)", flush=True)


def remove_exclude(path):
    """Drop path from AMC's exclude list. Returns True if it was listed."""
    with lock:
        try:
            with open(EXCLUDES) as handle:
                lines = handle.read().splitlines()
        except OSError:
            return False
        keep = [line for line in lines if line != path]
        if len(keep) == len(lines):
            return False
        write_atomic(EXCLUDES, "".join(line + "\n" for line in keep))
        return True


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply(200, {"ok": True}) if self.path == "/healthz" else self.reply(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/retry":
            return self.reply(404, {"error": "not found"})
        token = os.environ.get("WATCH_TOKEN", "")
        given = self.headers.get("Authorization", "")
        if not token or not hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
            return self.reply(401, {"error": "unauthorized"})
        try:
            length = min(int(self.headers.get("Content-Length", "0")), 65536)
            path = json.loads(self.rfile.read(length) or b"{}").get("path", "")
        except (ValueError, AttributeError):
            return self.reply(400, {"error": "bad request"})
        if not isinstance(path, str) or not path.startswith(INPUT_ROOT) or "/../" in path:
            return self.reply(400, {"error": "path outside the AMC input folder"})
        removed = remove_exclude(path)
        print(f"retry {'removed' if removed else 'not listed'}: {path}", flush=True)
        return self.reply(200, {"removed": removed, "path": path})

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    def server_bind(self):
        # Skip HTTPServer's reverse-DNS lookup of the bind address, which can
        # stall startup for seconds.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "filebot-watch", self.server_address[1]


def watch():
    parser = Parser()
    state = load_state()
    while True:
        state, lines = read_new_lines(state)
        events = [event for line in lines for event in parser.feed(line)]
        enqueue(events)
        save_state(state)
        flush_queue()
        time.sleep(INTERVAL)


def main():
    server = Server(("0.0.0.0", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"watching {LOG}; retry API on :{PORT}", flush=True)
    watch()


if __name__ == "__main__":
    sys.exit(main())
