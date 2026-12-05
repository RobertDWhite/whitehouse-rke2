"""LAN-only relay: GET /<path> streams https://huggingface.co/<REPO>/resolve/<REV>/<path> via curl,
passing Range through so wget -c can resume. Only the one pinned repo/revision is served."""
import http.server, re, socketserver, subprocess, sys

REPO = "Qwen/Qwen4-35B-A3B"
REV = "849378c8db0d4537b7c6731738147378729d8920"
SAFE = re.compile(r"^[A-Za-z0-9._/-]+$")

class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.lstrip("/")
        if not SAFE.match(path) or ".." in path:
            self.send_error(400); return
        url = f"https://huggingface.co/{REPO}/resolve/{REV}/{path}"
        hdr = subprocess.run(["curl", "-sSfLI", url] + (["-H", f"Range: {self.headers['Range']}"] if self.headers.get("Range") else []),
                             capture_output=True, text=True)
        if hdr.returncode:
            self.send_error(502, hdr.stderr.strip()[:200]); return
        txt = hdr.stdout.replace("\r\n", "\n").strip()
        last = txt[txt.rfind("HTTP/"):].split("\n")
        status = int(last[0].split()[1])
        heads = dict(l.split(": ", 1) for l in last[1:] if ": " in l)
        heads = {k.lower(): v for k, v in heads.items()}
        self.send_response(status)
        for k in ("content-length", "content-range", "accept-ranges", "etag"):
            if k in heads: self.send_header(k, heads[k])
        self.end_headers()
        cmd = ["curl", "-sSfL", "--retry", "5", "--retry-all-errors", url]
        if self.headers.get("Range"): cmd += ["-H", f"Range: {self.headers['Range']}"]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
        try:
            while chunk := p.stdout.read(1 << 20):
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            p.kill()
    def log_message(self, fmt, *a):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % a))

class S(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

S(("10.100.0.70", 8766), H).serve_forever()
