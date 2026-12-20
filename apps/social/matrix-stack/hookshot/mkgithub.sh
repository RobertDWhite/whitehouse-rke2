#!/usr/bin/env bash
# GitHub repo notifications through hookshot (replaces the maubot GitHub plugin).
#
#   1) in the synapse pod: invite @webhooks:white.fm to the target room, wait
#      for it to join, and write a generic-hook state event with
#      transforms/github.js as its transformation function (re-running keeps
#      the same hookId and only refreshes the transform)
#   2) on this machine: for every repo, delete webhooks that point at
#      maubot.white.fm and create (or update) one pointing at the hookshot URL
#
# Targets (pick one with --target, default github):
#   github  "GitHub" room   <- RobertDWhite personal repos (list below)
#   w3rdw   "W3RDW" room    <- every non-archived repo in the W3RDW org
#
# The webhook URL is a bearer credential: it never goes to stdout or a file,
# only into GitHub's webhook config. Needs kubectl and gh (repo scope).
# Per-repo hooks do not cover repos created later: re-run after adding one.
#
# Usage:
#   matrix-stack/hookshot/mkgithub.sh [--target github|w3rdw] [--transform-only] [repo ...]
set -euo pipefail

AS_USER="@robert:white.fm"
EVENTS='["push","pull_request","pull_request_review","issues","issue_comment","release","fork","star","gollum","repository","meta"]'

TARGET="github"
TRANSFORM_ONLY=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --target) TARGET="${2:?--target needs a value}"; shift 2 ;;
    --transform-only) TRANSFORM_ONLY=1; shift ;;
    --) shift; break ;;
    -*) echo "error: unknown option $1" >&2; exit 64 ;;
    *) break ;;
  esac
done

case "$TARGET" in
  github)
    ROOM='!FUkfQLpytLsNQyRrXq:white.fm'   # "GitHub" room, formerly fed by maubot
    NAME="github"
    OWNER="RobertDWhite"
    REPOS=(
      whitehouse-rke2 WhiteMatterTech home-assistant ansible-role-rke2
      docker-compose-files hugo-PaperMod-WhiteMatterMod homeOps macos_scripts
      windows_scripts IoT-ports t_installed_module_versions unraid
      graylog_docker-compose hugo-webserver-docker arduino_mq-3b harbor-registry
      nginx-proxy-manager python_scripts
    )
    ;;
  w3rdw)
    ROOM='!sjpZHlSpoTujvDwqHg:white.fm'   # "W3RDW" room
    NAME="github-w3rdw"
    OWNER="W3RDW"
    REPOS=()
    while IFS= read -r r; do [[ -n "$r" ]] && REPOS+=("$r"); done < <(
      gh repo list "$OWNER" -L 200 --no-archived --json name --jq '.[].name')
    ;;
  *) echo "error: unknown --target $TARGET" >&2; exit 64 ;;
esac
if [[ $# -gt 0 ]]; then REPOS=("$@"); fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TRANSFORM="$HERE/transforms/github.js"
[[ -f "$TRANSFORM" ]] || { echo "error: $TRANSFORM missing" >&2; exit 1; }

PY=''
read -r -d '' PY <<'PYEOF' || true
import hmac, hashlib, json, re, secrets, sys, time, urllib.request, urllib.parse, urllib.error

HS = "http://127.0.0.1:8008"
ROOM, NAME, AS_USER = sys.argv[1:4]
TRANSFORM = sys.stdin.read()
BOT = "@webhooks:white.fm"
HOOK_EVENT = "uk.half-shot.matrix-hookshot.generic.hook"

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

# synapse reads the shared secret from registration_shared_secret_path; older
# configs inlined it as registration_shared_secret.
cfg = open("/config-rendered/homeserver.yaml").read()
m = re.search(r'^registration_shared_secret_path:\s*["\']?([^"\'\n]+)', cfg, re.M)
if m:
    SECRET = open(m.group(1).strip(), "rb").read().strip()
else:
    m = re.search(r'^registration_shared_secret:\s*"([^"]+)"', cfg, re.M)
    if not m: log("could not find registration_shared_secret"); sys.exit(3)
    SECRET = m.group(1).encode()

admin_user = "mkgithub-" + secrets.token_hex(4)
admin_pw = secrets.token_urlsafe(32)
nonce = req("GET", "/_synapse/admin/v1/register")["nonce"]
mac = hmac.new(SECRET, nonce.encode() + b"\0" + admin_user.encode() + b"\0" + admin_pw.encode() + b"\0admin", hashlib.sha1).hexdigest()
admin = req("POST", "/_synapse/admin/v1/register", body={"nonce": nonce, "username": admin_user, "password": admin_pw, "admin": True, "mac": mac})
admin_token = admin["access_token"]
try:
    q = urllib.parse.quote
    room = q(ROOM)
    as_token = req("POST", f"/_synapse/admin/v1/users/{q(AS_USER)}/login", admin_token, {})["access_token"]
    bot_token = req("POST", f"/_synapse/admin/v1/users/{q(BOT)}/login", admin_token, {})["access_token"]

    members = req("GET", f"/_synapse/admin/v1/rooms/{room}/members", admin_token)["members"]
    if BOT not in members:
        try:
            req("POST", f"/_matrix/client/v3/rooms/{room}/invite", as_token, {"user_id": BOT})
        except RuntimeError as e:
            if "already in the room" not in str(e) and "is already" not in str(e): raise
        deadline = time.time() + 60
        while BOT not in req("GET", f"/_synapse/admin/v1/rooms/{room}/members", admin_token)["members"]:
            if time.time() > deadline: log("hookshot bot did not join within 60s"); sys.exit(2)
            time.sleep(1)
        log(f"{BOT} joined the room")

    # hookshot only accepts hook state from users with power to send state;
    # the room creator (AS_USER) is admin there.
    req("PUT", f"/_matrix/client/v3/rooms/{room}/state/{HOOK_EVENT}/{q(NAME)}", as_token,
        {"name": NAME, "transformationFunction": TRANSFORM})
    log(f"wrote {HOOK_EVENT}/{NAME} ({len(TRANSFORM)} bytes of transform)")

    acct = f"/_matrix/client/v3/user/{q(BOT)}/rooms/{room}/account_data/{HOOK_EVENT}"
    hook_id, deadline = None, time.time() + 30
    while time.time() < deadline and not hook_id:
        try:
            hook_id = next((k for k, v in req("GET", acct, bot_token).items() if v == NAME), None)
        except RuntimeError:
            pass
        if not hook_id: time.sleep(0.5)
    if not hook_id: log("timed out waiting for hookshot to assign a hookId"); sys.exit(2)
    print("https://webhooks.white.fm/webhook/" + hook_id)
finally:
    try:
        req("POST", f"/_synapse/admin/v1/deactivate/{urllib.parse.quote(admin['user_id'])}", admin_token, {"erase": True})
    except Exception as e:
        log(f"cleanup WARNING: could not deactivate {admin['user_id']}: {e}")
PYEOF

# Pass the script as argv and the transform on stdin.
URL=$(kubectl exec -n matrix -i deploy/synapse -c synapse -- \
  python3 -c "$PY" "$ROOM" "$NAME" "$AS_USER" < "$TRANSFORM")
[[ "$URL" =~ ^https://webhooks\.white\.fm/webhook/[A-Za-z0-9-]+$ ]] || { echo "error: no webhook URL returned" >&2; exit 1; }
HOOK_ID="${URL##*/}"
echo "hookshot hook ready (id ${HOOK_ID:0:8}…)" >&2

[[ $TRANSFORM_ONLY -eq 1 ]] && exit 0

for r in "${REPOS[@]}"; do
  hooks=$(gh api "repos/$OWNER/$r/hooks" --jq '.[] | [.id, .config.url] | @tsv')
  existing=""
  while IFS=$'\t' read -r id url; do
    [[ -z "$id" ]] && continue
    if [[ "$url" == https://maubot.white.fm/* ]]; then
      gh api -X DELETE "repos/$OWNER/$r/hooks/$id" >/dev/null && echo "$r: removed maubot hook $id" >&2
    elif [[ "$url" == "$URL" ]]; then
      existing="$id"
    fi
  done <<< "$hooks"

  payload=$(jq -n --arg url "$URL" --argjson events "$EVENTS" \
    '{name:"web", active:true, events:$events, config:{url:$url, content_type:"json", insecure_ssl:"0"}}')
  if [[ -n "$existing" ]]; then
    gh api -X PATCH "repos/$OWNER/$r/hooks/$existing" --input - <<< "$payload" >/dev/null
    echo "$r: updated hookshot hook $existing" >&2
  else
    id=$(gh api -X POST "repos/$OWNER/$r/hooks" --input - --jq .id <<< "$payload")
    echo "$r: created hookshot hook $id" >&2
  fi
done
