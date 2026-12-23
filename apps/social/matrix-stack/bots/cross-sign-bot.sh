#!/usr/bin/env bash
# Cross-sign a bot account's devices so its messages in encrypted rooms aren't
# flagged "encrypted by a device not verified by its owner".
#
# Same idea as ../hookshot/cross-sign.sh, for bots that aren't appservices
# (hermes-media, ...): this repo owns the bot's cross-signing identity.
#   - private seeds (master, self-signing, user-signing) live in
#     cross-signing-<localpart>.sops.yaml next to this script (not applied to
#     the cluster; only read here)
#   - every device of the bot that has E2E keys and isn't signed yet gets signed
#
# Auth: a one-shot Synapse admin (registration_shared_secret, as in
# ../hookshot/mkwebhook.sh) mints a puppet token for the bot; both are
# removed afterwards. --reset publishes a new identity. Synapse only allows
# that without interactive auth when the bot has no cross-signing keys yet
# (MSC3967); a bot that already has an identity nobody holds the seeds for
# needs its password once.
#
# Seeds travel on stdin/stdout between sops and the synapse pod; they never
# touch the working tree or the terminal in plaintext.
#
# Usage: matrix-stack/bots/cross-sign-bot.sh <@bot:white.fm> [--reset]
set -euo pipefail

BOT="${1:?usage: $0 <@bot:server> [--reset]}"
[[ "$BOT" =~ ^@([a-z0-9._=/-]+):[A-Za-z0-9.-]+$ ]] || { echo "error: not a matrix user id: $BOT" >&2; exit 65; }
LOCAL="${BASH_REMATCH[1]}"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOPS_FILE="$DIR/cross-signing-$LOCAL.sops.yaml"
RESET=0
[[ "${2:-}" == "--reset" ]] && RESET=1

if [[ $RESET -eq 0 ]]; then
  [[ -f "$SOPS_FILE" ]] || { echo "error: $SOPS_FILE missing; run with --reset" >&2; exit 1; }
  SEEDS=$(sops -d --extract '["stringData"]["seeds.json"]' "$SOPS_FILE")
else
  SEEDS='{}'
fi

read -r -d '' PY <<'PYEOF' || true
import hmac, hashlib, json, re, secrets, sys, urllib.request, urllib.parse, urllib.error
from signedjson.key import generate_signing_key, get_verify_key, encode_verify_key_base64, \
    encode_signing_key_base64, decode_signing_key_base64
from signedjson.sign import sign_json

HS = "http://127.0.0.1:8008"
BOT = sys.argv[1]
seeds = json.loads(sys.stdin.read() or "{}")
reset = not seeds
def log(m): print(m, file=sys.stderr, flush=True)
qt = lambda s: urllib.parse.quote(s, safe="")

def req(method, path, token, body=None):
    r = urllib.request.Request(HS + path, method=method,
                               headers={"Content-Type": "application/json", "Authorization": "Bearer " + token})
    if body is not None: r.data = json.dumps(body).encode()
    try: return json.loads(urllib.request.urlopen(r).read() or b"{}")
    except urllib.error.HTTPError as e: raise RuntimeError(f"{method} {path.split('?')[0]} -> {e.code} {e.read().decode()[:300]}") from None

_hs = open("/config-rendered/homeserver.yaml").read()
_m = re.search(r'^registration_shared_secret:\s*"([^"]+)"', _hs, re.M)
_p = re.search(r'^registration_shared_secret_path:\s*"?([^"\s]+)"?', _hs, re.M)
secret = (_m.group(1) if _m else open(_p.group(1)).read().strip()).encode()
au, ap = "xsign-" + secrets.token_hex(4), secrets.token_urlsafe(32)
nonce = json.loads(urllib.request.urlopen(HS + "/_synapse/admin/v1/register").read())["nonce"]
mac = hmac.new(secret, nonce.encode() + b"\0" + au.encode() + b"\0" + ap.encode() + b"\0admin", hashlib.sha1).hexdigest()
r = urllib.request.Request(HS + "/_synapse/admin/v1/register", method="POST", headers={"Content-Type": "application/json"},
                           data=json.dumps({"nonce": nonce, "username": au, "password": ap, "admin": True, "mac": mac}).encode())
admin = json.loads(urllib.request.urlopen(r).read())
ADMIN = admin["access_token"]
tok = None
try:
    tok = req("POST", f"/_synapse/admin/v1/users/{qt(BOT)}/login", ADMIN, {})["access_token"]

    def key(name):
        # Cross-signing key ids are "ed25519:<public key>", so the version is the public key.
        k = decode_signing_key_base64("ed25519", "x", seeds[name]) if name in seeds else generate_signing_key("x")
        k.version = encode_verify_key_base64(get_verify_key(k))
        seeds[name] = encode_signing_key_base64(k)
        return k
    master, ssk, usk = key("master"), key("self_signing"), key("user_signing")
    pub = lambda k, usage: {"user_id": BOT, "usage": [usage], "keys": {f"ed25519:{k.version}": k.version}}

    if reset:
        req("POST", "/_matrix/client/v3/keys/device_signing/upload", tok, {
            "master_key": pub(master, "master"),
            "self_signing_key": sign_json(pub(ssk, "self_signing"), BOT, master),
            "user_signing_key": sign_json(pub(usk, "user_signing"), BOT, master),
        })
        log(f"published new cross-signing keys for {BOT}")

    q = req("POST", "/_matrix/client/v3/keys/query", tok, {"device_keys": {BOT: []}})
    published = list((q.get("master_keys", {}).get(BOT) or {}).get("keys", {}).values())
    if published != [master.version]:
        raise SystemExit("published master key doesn't match the stored seed; run with --reset")
    sid = f"ed25519:{ssk.version}"
    todo = {}
    for dev, dk in q.get("device_keys", {}).get(BOT, {}).items():
        if sid in dk.get("signatures", {}).get(BOT, {}):
            log(f"device {dev}: already signed"); continue
        dk.pop("unsigned", None)
        todo[dev] = sign_json(dk, BOT, ssk)
    if todo:
        res = req("POST", "/_matrix/client/v3/keys/signatures/upload", tok, {BOT: todo})
        if res.get("failures"): raise SystemExit(f"signature upload failures: {res['failures']}")
        log(f"signed devices: {', '.join(sorted(todo))}")
    if reset:
        print(json.dumps(seeds))
finally:
    if tok:
        try: req("POST", "/_matrix/client/v3/logout", tok, {})
        except Exception as e: log(f"cleanup warning (puppet logout): {e}")
    try: req("POST", f"/_synapse/admin/v1/deactivate/{qt(admin['user_id'])}", ADMIN, {"erase": True})
    except Exception as e: log(f"cleanup warning (temp admin): {e}")
PYEOF

OUT=$(printf '%s' "$SEEDS" | kubectl exec -n matrix -i deploy/synapse -c synapse -- python3 -c "$PY" "$BOT")

if [[ $RESET -eq 1 ]]; then
  [[ -n "$OUT" ]] || { echo "error: no seeds returned" >&2; exit 1; }
  TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
  python3 -c 'import json,sys; print(json.dumps({"apiVersion":"v1","kind":"Secret","metadata":{"name":"cross-signing-"+sys.argv[1],"namespace":"matrix"},"type":"Opaque","stringData":{"seeds.json":sys.stdin.read()}}))' \
    "$LOCAL" <<<"$OUT" >"$TMP/plain.json"
  sops -e --filename-override "$SOPS_FILE" --input-type json --output-type yaml "$TMP/plain.json" >"$SOPS_FILE"
  echo "wrote $SOPS_FILE" >&2
fi
