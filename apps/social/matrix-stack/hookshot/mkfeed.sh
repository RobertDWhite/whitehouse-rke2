#!/usr/bin/env bash
# Subscribe a Matrix room to an RSS/Atom feed through hookshot.
#
# Invites @webhooks:white.fm to the room (if needed), waits for it to join,
# then writes a uk.half-shot.matrix-hookshot.feed state event keyed by the feed
# URL. Hookshot polls every feeds.pollIntervalSeconds (hookshot-configmap.yaml);
# its first poll only records the items already in the feed, so nothing old is
# reposted. Re-running updates the label/template in place.
#
# Same approach as mkwebhook.sh: a one-shot server admin minted from synapse's
# registration shared secret inside the synapse pod, login-as the room owner,
# then the temp admin is deactivated and erased.
#
# Template tokens: $TITLE $LINK (markdown link) $URL $SUMMARY $AUTHOR $DATE
# $FEEDNAME (label, else feed title) $FEEDTITLE $FEEDURL
#
# Usage:
#   matrix-stack/hookshot/mkfeed.sh <room_id> <feed_url> [label] [template]
# Example:
#   matrix-stack/hookshot/mkfeed.sh '!ScyHZXXANOkryxeZWL:white.fm' \
#     https://whitematter.tech/posts/index.xml WhiteMatter.Tech \
#     'New post on $FEEDNAME: $LINK'
set -euo pipefail

if [[ $# -lt 2 ]]; then
  echo "usage: $0 <room_id> <feed_url> [label] [template]" >&2
  exit 64
fi
ROOM="$1"; URL="$2"; LABEL="${3:-}"; TEMPLATE="${4:-}"
AS_USER="@robert:white.fm"

[[ "$ROOM" =~ ^![A-Za-z0-9_-]+(:[A-Za-z0-9.-]+)?$ ]] || { echo "error: bad room id" >&2; exit 65; }
[[ "$URL" =~ ^https?://[^[:space:]]+$ ]] || { echo "error: feed url must be http(s)" >&2; exit 65; }

PY=''
read -r -d '' PY <<'PYEOF' || true
import hmac, hashlib, json, re, secrets, sys, time, urllib.request, urllib.parse, urllib.error

HS = "http://127.0.0.1:8008"
ROOM, URL, LABEL, TEMPLATE, AS_USER = sys.argv[1:6]
BOT = "@webhooks:white.fm"
FEED_EVENT = "uk.half-shot.matrix-hookshot.feed"

def log(m): print(m, file=sys.stderr, flush=True)

def req(method, path, token=None, body=None):
    h = {"Content-Type": "application/json"}
    if token: h["Authorization"] = "Bearer " + token
    r = urllib.request.Request(HS + path, method=method, headers=h)
    if body is not None: r.data = json.dumps(body).encode()
    try:
        return json.loads(urllib.request.urlopen(r).read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {path} -> {e.code} {e.read().decode()}") from None

cfg = open("/config-rendered/homeserver.yaml").read()
m = re.search(r'^registration_shared_secret_path:\s*["\']?([^"\'\n]+)', cfg, re.M)
if m:
    SECRET = open(m.group(1).strip(), "rb").read().strip()
else:
    m = re.search(r'^registration_shared_secret:\s*"([^"]+)"', cfg, re.M)
    if not m: log("could not find registration_shared_secret"); sys.exit(3)
    SECRET = m.group(1).encode()

admin_user = "mkfeed-" + secrets.token_hex(4)
admin_pw = secrets.token_urlsafe(32)
nonce = req("GET", "/_synapse/admin/v1/register")["nonce"]
mac = hmac.new(SECRET, nonce.encode() + b"\0" + admin_user.encode() + b"\0" + admin_pw.encode() + b"\0admin", hashlib.sha1).hexdigest()
admin = req("POST", "/_synapse/admin/v1/register", body={"nonce": nonce, "username": admin_user, "password": admin_pw, "admin": True, "mac": mac})
admin_token = admin["access_token"]
try:
    q = urllib.parse.quote
    room = q(ROOM)
    as_token = req("POST", f"/_synapse/admin/v1/users/{q(AS_USER)}/login", admin_token, {})["access_token"]
    members = lambda: req("GET", f"/_synapse/admin/v1/rooms/{room}/members", admin_token)["members"]
    if BOT not in members():
        req("POST", f"/_matrix/client/v3/rooms/{room}/invite", as_token, {"user_id": BOT})
        deadline = time.time() + 60
        while BOT not in members():
            if time.time() > deadline: log("hookshot bot did not join within 60s"); sys.exit(2)
            time.sleep(1)
        log(f"{BOT} joined the room")
    state = {"url": URL}
    if LABEL: state["label"] = LABEL
    if TEMPLATE: state["template"] = TEMPLATE
    req("PUT", f"/_matrix/client/v3/rooms/{room}/state/{FEED_EVENT}/{q(URL, safe='')}", as_token, state)
    log(f"subscribed {ROOM} to {URL}")
finally:
    try:
        req("POST", f"/_synapse/admin/v1/deactivate/{urllib.parse.quote(admin['user_id'])}", admin_token, {"erase": True})
    except Exception as e:
        log(f"cleanup WARNING: could not deactivate {admin['user_id']}: {e}")
PYEOF

kubectl exec -n matrix -i deploy/synapse -c synapse -- \
  python3 -c "$PY" "$ROOM" "$URL" "$LABEL" "$TEMPLATE" "$AS_USER" </dev/null
