"""OpenAI-compatible front for ZeroClaw, so OpenCode (and T3 through it) can talk to it.

ZeroClaw has no chat-completions API. This server takes POST /v1/chat/completions,
sends the latest user message to ZeroClaw's `webhook.t3` channel (HMAC-signed,
sender "robert"), waits for ZeroClaw's reply on POST /reply, and returns it as a
completion (JSON, or SSE when stream=true, with keep-alive comments while ZeroClaw
works). ZeroClaw keeps the conversation itself: each OpenCode conversation maps to
one ZeroClaw thread, keyed by a hash of its first user message.
Standard library only.
"""
import hashlib
import hmac
import json
import os
import threading
import time
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def secret(name):
    with open(os.path.join("/run/secrets/agent-api", name)) as fh:
        return fh.read().strip()


API_KEY = secret("api-key")              # OpenCode -> this server
REPLY_TOKEN = secret("reply-token")      # ZeroClaw -> /reply
WEBHOOK_SECRET = secret("webhook-secret")  # this server -> ZeroClaw (HMAC)
ZC_URL = os.environ["ZEROCLAW_WEBHOOK_URL"]
MODEL = os.environ.get("MODEL_NAME", "zeroclaw")
TURN_TIMEOUT = int(os.environ.get("TURN_TIMEOUT", "1800"))
QUIET_SECONDS = float(os.environ.get("QUIET_SECONDS", "4"))

cond = threading.Condition()
replies = {}  # thread_id -> list of reply texts not yet returned


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content
                         if isinstance(p, dict) and p.get("type") in ("text", "input_text"))
    return ""


def thread_for(messages):
    first = next((text_of(m.get("content")) for m in messages if m.get("role") == "user"), "")
    return "t3-" + hashlib.sha256(first.encode()).hexdigest()[:16]


def forward(thread_id, text):
    body = json.dumps({"sender": "robert", "content": text, "thread_id": thread_id}).encode()
    sig = hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    req = urllib.request.Request(ZC_URL, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Webhook-Signature": f"sha256={sig}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status


def wait_reply(thread_id, tick=None):
    """Block until ZeroClaw replied and then stayed quiet for QUIET_SECONDS."""
    deadline = time.time() + TURN_TIMEOUT
    parts, last = [], None
    with cond:
        while True:
            got = replies.pop(thread_id, [])
            if got:
                parts += got
                last = time.time()
            now = time.time()
            if last and now - last >= QUIET_SECONDS:
                return "\n\n".join(parts)
            if now >= deadline:
                return "\n\n".join(parts) or "(ZeroClaw did not answer in time.)"
            cond.wait(timeout=1.0)
            if tick:
                cond.release()
                try:
                    tick()
                finally:
                    cond.acquire()


class Handler(BaseHTTPRequestHandler):
    server_version = "zeroclaw-agent-api"
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authed(self, token):
        return hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {token}")

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(min(n, 4_000_000)) or b"{}")

    def do_GET(self):
        if self.path == "/healthz":
            return self.send_json(200, {"ok": True})
        if self.path.rstrip("/") == "/v1/models":
            if not self.authed(API_KEY):
                return self.send_json(401, {"error": {"message": "unauthorized"}})
            return self.send_json(200, {"object": "list", "data": [
                {"id": MODEL, "object": "model", "created": 0, "owned_by": "zeroclaw"}]})
        self.send_json(404, {"error": {"message": "not found"}})

    def do_POST(self):
        try:
            payload = self.body()
        except Exception:
            return self.send_json(400, {"error": {"message": "bad json"}})
        if self.path == "/reply":
            if not self.authed(REPLY_TOKEN):
                return self.send_json(401, {"error": "unauthorized"})
            tid, text = payload.get("thread_id") or payload.get("recipient"), payload.get("content") or ""
            if tid and text.strip():
                with cond:
                    replies.setdefault(tid, []).append(text)
                    cond.notify_all()
            return self.send_json(200, {"ok": True})
        if self.path.rstrip("/") != "/v1/chat/completions":
            return self.send_json(404, {"error": {"message": "not found"}})
        if not self.authed(API_KEY):
            return self.send_json(401, {"error": {"message": "unauthorized"}})
        messages = payload.get("messages") or []
        last_user = next((text_of(m.get("content")) for m in reversed(messages)
                          if m.get("role") == "user"), "").strip()
        if not last_user:
            return self.send_json(400, {"error": {"message": "no user message"}})
        tid = thread_for(messages)
        with cond:
            replies.pop(tid, None)  # drop anything late from an earlier turn
        try:
            forward(tid, last_user)
        except Exception as e:
            log("forward failed:", type(e).__name__)
            return self.send_json(502, {"error": {"message": "ZeroClaw unreachable"}})
        log("turn", tid, "stream" if payload.get("stream") else "json")
        cid, created = "chatcmpl-" + uuid.uuid4().hex, int(time.time())

        def chunk(delta, finish=None):
            return {"id": cid, "object": "chat.completion.chunk", "created": created, "model": MODEL,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

        if payload.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True

            def sse(obj):
                data = obj if isinstance(obj, str) else "data: " + json.dumps(obj) + "\n\n"
                self.wfile.write(data.encode())
                self.wfile.flush()

            sse(chunk({"role": "assistant", "content": ""}))
            last_ping = [time.time()]

            def tick():
                if time.time() - last_ping[0] >= 15:
                    sse(": working\n\n")
                    last_ping[0] = time.time()

            text = wait_reply(tid, tick)
            sse(chunk({"content": text}))
            sse(chunk({}, "stop"))
            sse("data: [DONE]\n\n")
            return
        text = wait_reply(tid)
        self.send_json(200, {"id": cid, "object": "chat.completion", "created": created, "model": MODEL,
                             "choices": [{"index": 0, "finish_reason": "stop",
                                          "message": {"role": "assistant", "content": text}}],
                             "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    log(f"listening on :{port}")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
