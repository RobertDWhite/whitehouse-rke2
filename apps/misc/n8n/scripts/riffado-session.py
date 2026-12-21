#!/usr/bin/env python3
"""Create or renew n8n's Riffado session and store it as RIFFADO_COOKIE in 10-secret.sops.yaml.

Riffado's API keys are read-only, so renaming a recording needs a session. This
replaces the 'n8n-recording-names' row in Riffado's sessions table (one year) and
signs it with BETTER_AUTH_SECRET, like apps/ai/riffado/scripts/transcribe-batch.py.
Needs kubectl and sops. Prints no secret. Commit the changed file afterwards.
"""
import base64, hashlib, hmac, secrets, subprocess, sys, urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from set_secret import set_secret

NAME = "n8n-recording-names"


def sql(q):
    return subprocess.run(["kubectl", "-n", "riffado", "exec", "-i", "riffado-postgres-0", "-c", "postgres", "--", "psql",
                           "-U", "postgres", "-d", "riffado", "-tAq", "-v", "ON_ERROR_STOP=1"],
                          input=q, capture_output=True, text=True, check=True).stdout.strip()


users = sql("select id from users").splitlines()
if len(users) != 1:
    sys.exit(f"expected one Riffado user, found {len(users)}")
key = base64.b64decode(subprocess.run(
    ["kubectl", "-n", "riffado", "get", "secret", "riffado-env", "-o", "jsonpath={.data.BETTER_AUTH_SECRET}"],
    capture_output=True, text=True, check=True).stdout)
token = secrets.token_urlsafe(32)
sql(f"begin; delete from sessions where user_agent = '{NAME}'; "
    f"insert into sessions (id, token, user_id, expires_at, user_agent) values "
    f"('n8n-{secrets.token_hex(6)}', '{token}', '{users[0]}', now() + interval '1 year', '{NAME}'); commit;")
sig = base64.b64encode(hmac.new(key, token.encode(), hashlib.sha256).digest()).decode()
set_secret(Path(__file__).parents[1] / "10-secret.sops.yaml", "n8n-workflow-env",
           {"RIFFADO_COOKIE": "__Secure-better-auth.session_token=" + urllib.parse.quote(f"{token}.{sig}", safe="")})
print("RIFFADO_COOKIE updated")
