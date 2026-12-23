"""iMessage <-> ZeroClaw bridge.

BlueBubbles (on the Mac mini, signed into Robert's own iMessage account) posts
every new message to POST /bluebubbles?token=... . The bridge decides which ones
ZeroClaw may see and forwards them, HMAC-signed, to ZeroClaw's webhook channel.
ZeroClaw posts its replies to POST /send, and the bridge sends them through the
BlueBubbles REST API.

Safety rules, because the account is Robert's and replies go out as him:
  * Only Robert's own messages are forwarded (isFromMe). Messages from other
    people are never forwarded, so ZeroClaw never answers them.
  * In his note-to-self chat, every message is forwarded.
  * In any other chat, only messages that start with the trigger ("zc") are
    forwarded, with the trigger stripped.
  * /send only delivers to chats that Robert triggered in the last REPLY_WINDOW
    seconds, so ZeroClaw cannot start conversations or write to other chats.
  * The bridge ignores the echo of its own sends.
Standard library only.
"""
import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def secret(name):
    with open(os.path.join("/run/secrets/bridge", name)) as fh:
        return fh.read().strip()


BB_URL = os.environ["BLUEBUBBLES_URL"].rstrip("/")
BB_PASSWORD = secret("bluebubbles-password")
INBOUND_TOKEN = secret("inbound-token")        # BlueBubbles -> bridge (query param)
SEND_TOKEN = secret("send-token")              # ZeroClaw -> bridge (Authorization)
WEBHOOK_SECRET = secret("webhook-secret")      # bridge -> ZeroClaw (HMAC)
ZC_URL = os.environ["ZEROCLAW_WEBHOOK_URL"]
CALLBACK_URL = os.environ["CALLBACK_URL"]      # what BlueBubbles should call (no token)
# Robert's own iMessage addresses (comma-separated; in the Secret, as the repo is public).
SELF_HANDLES = {h.strip().lower() for h in secret("self-handles").split(",") if h.strip()}
TRIGGER = re.compile(r"^\s*zc\b[\s:,.-]*", re.IGNORECASE)
REPLY_WINDOW = int(os.environ.get("REPLY_WINDOW", "1800"))
SENDER = "robert"

lock = threading.Lock()
active_chats = {}   # chatGuid -> last time Robert triggered it
recent_sends = {}   # sha256(chatGuid + text) -> time we sent it


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def bb(method, path, body=None):
    q = "&" if "?" in path else "?"
    url = f"{BB_URL}{path}{q}password={urllib.parse.quote(BB_PASSWORD)}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read() or b"{}")


def digest(chat, text):
    return hashlib.sha256(f"{chat}\0{text.strip()}".encode()).hexdigest()


def prune(now):
    for d in (active_chats, recent_sends):
        for k in [k for k, t in d.items() if now - t > REPLY_WINDOW]:
            del d[k]


def is_self_chat(chat):
    # Note-to-self: a one-to-one chat ("iMessage;-;<handle>") with one of Robert's handles.
    guid = (chat.get("guid") or "").lower()
    if ";-;" not in guid:
        return False
    return guid.split(";-;", 1)[1] in SELF_HANDLES


def forward(chat_guid, text):
    body = json.dumps({"sender": SENDER, "content": text, "thread_id": chat_guid}).encode()
    sig = hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    req = urllib.request.Request(ZC_URL, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Webhook-Signature": f"sha256={sig}"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status


def handle_bluebubbles(payload):
    if payload.get("type") != "new-message":
        return "ignored: type"
    m = payload.get("data") or {}
    text = (m.get("text") or "").strip()
    chats = m.get("chats") or []
    if not chats:
        return "ignored: no chat"
    chat = chats[0]
    chat_guid = chat.get("guid")
    now = time.time()
    with lock:
        prune(now)
        if recent_sends.pop(digest(chat_guid, text), None):
            return "ignored: own send"
    if not m.get("isFromMe"):
        return "ignored: not from Robert"
    if not text:
        if m.get("attachments"):
            text = "[Robert sent an attachment over iMessage; the bridge passes text only]"
        else:
            return "ignored: empty"
    if is_self_chat(chat):
        content = TRIGGER.sub("", text, count=1) or text
    else:
        if not TRIGGER.match(text):
            return "ignored: no trigger"
        content = TRIGGER.sub("", text, count=1).strip()
        if not content:
            return "ignored: bare trigger"
    with lock:
        active_chats[chat_guid] = now
    status = forward(chat_guid, content)
    return f"forwarded ({status})"


def handle_send(payload):
    chat_guid = payload.get("thread_id") or payload.get("recipient")
    text = (payload.get("content") or "").strip()
    if not chat_guid or not text:
        return 400, "missing thread_id or content"
    now = time.time()
    with lock:
        prune(now)
        if chat_guid not in active_chats:
            return 403, "chat not triggered by Robert recently"
        active_chats[chat_guid] = now
        recent_sends[digest(chat_guid, text)] = now
    bb("POST", "/api/v1/message/text", {
        "chatGuid": chat_guid, "tempGuid": str(uuid.uuid4()),
        "message": text, "method": "apple-script"})
    return 200, "sent"


class Handler(BaseHTTPRequestHandler):
    server_version = "imessage-bridge"

    def log_message(self, *a):
        pass

    def reply(self, code, msg):
        body = json.dumps({"result": msg}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/healthz":
            return self.reply(200, "ok")
        self.reply(404, "not found")

    def do_POST(self):
        url = urllib.parse.urlsplit(self.path)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(min(n, 1_000_000)) or b"{}")
        except Exception:
            return self.reply(400, "bad json")
        try:
            if url.path == "/bluebubbles":
                token = urllib.parse.parse_qs(url.query).get("token", [""])[0]
                if not hmac.compare_digest(token, INBOUND_TOKEN):
                    return self.reply(401, "unauthorized")
                result = handle_bluebubbles(payload)
                log("bluebubbles:", result)
                return self.reply(200, result)
            if url.path == "/send":
                if not hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {SEND_TOKEN}"):
                    return self.reply(401, "unauthorized")
                code, result = handle_send(payload)
                log("send:", code, result)
                return self.reply(code, result)
        except Exception as e:  # keep the bridge up; BlueBubbles retries nothing
            log("error:", type(e).__name__, str(e).replace(BB_PASSWORD, "***")[:200])
            return self.reply(502, "upstream error")
        self.reply(404, "not found")


def register_loop():
    # Keep exactly one BlueBubbles webhook pointing here (BlueBubbles forgets
    # webhooks now and then, and the Mac mini goes to sleep).
    want = f"{CALLBACK_URL}?token={INBOUND_TOKEN}"
    while True:
        try:
            hooks = bb("GET", "/api/v1/webhook").get("data") or []
            mine = [h for h in hooks if (h.get("url") or "").startswith(CALLBACK_URL)]
            if not any(h.get("url") == want for h in mine):
                for h in mine:
                    bb("DELETE", f"/api/v1/webhook/{h['id']}")
                bb("POST", "/api/v1/webhook", {"url": want, "events": ["new-message"]})
                log("registered BlueBubbles webhook")
        except Exception as e:
            log("register failed:", type(e).__name__, str(e).replace(BB_PASSWORD, "***")[:200])
        time.sleep(600)


if __name__ == "__main__":
    threading.Thread(target=register_loop, daemon=True).start()
    port = int(os.environ.get("PORT", "8080"))
    log(f"listening on :{port}, self handles: {len(SELF_HANDLES)}")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
