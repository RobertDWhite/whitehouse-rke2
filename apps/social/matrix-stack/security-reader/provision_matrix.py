"""Provision the non-admin @security-bot:white.fm account and write its SOPS secret.

Creates the account once with register_new_matrix_user --no-admin inside the
Synapse pod, logs in to get an access token for a fixed device, and writes
security-reader-secret.sops.yaml (encrypted; plaintext never touches disk or
the terminal). The password is random and discarded. Refuses to run if the
account or the secret file already exists: it never resets anything.

Usage: WEBHOOK_URL=<grok bot routine webhook url> \
       python3 apps/social/matrix-stack/security-reader/provision_matrix.py
"""

import json
import os
from pathlib import Path
import subprocess
import sys

ENCRYPTED_PATH = Path(__file__).resolve().with_name("security-reader-secret.sops.yaml")
SECRET = "matrix-security-reader"
PLACEHOLDER = "REPLACE_WITH_GROK_BOT_WEBHOOK_SECRET"

REMOTE = r"""
import json, secrets, subprocess, sys, tempfile
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

BASE = "http://127.0.0.1:8008"
CLIENT = "/_matrix/client/v3"
USERNAME = "security-bot"
BOT = "@security-bot:white.fm"

def request(path, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None if body is None else json.dumps(body).encode()
    with urlopen(Request(BASE + path, data=data, headers=headers), timeout=12) as response:
        return json.load(response)

try:
    request(f"{CLIENT}/profile/{quote(BOT, safe='')}")
    sys.exit("account already exists; refusing to touch it")
except HTTPError as error:
    if error.code != 404:
        sys.exit(f"profile lookup returned HTTP {error.code}")
try:
    password = secrets.token_urlsafe(48)
    with tempfile.TemporaryFile(mode="w+") as handle:
        handle.write(password); handle.flush(); handle.seek(0)
        fd = handle.fileno()
        subprocess.run(["register_new_matrix_user", "-c", "/config-rendered/homeserver.yaml",
                        "--user", USERNAME, "--no-admin", "--password-file", f"/proc/self/fd/{fd}", BASE],
                       pass_fds=(fd,), capture_output=True, check=True, timeout=25)
    login = request(f"{CLIENT}/login", {
        "type": "m.login.password", "identifier": {"type": "m.id.user", "user": USERNAME},
        "password": password, "device_id": "SECURITYREADER", "initial_device_display_name": "Security Reader",
    })
    if login["user_id"] != BOT:
        sys.exit("unexpected bot identity")
    print(json.dumps({"MATRIX_ACCESS_TOKEN": login["access_token"], "MATRIX_DEVICE_ID": login["device_id"]}))
except HTTPError as error:
    sys.exit(f"Synapse returned HTTP {error.code}")
except subprocess.CalledProcessError:
    sys.exit("register_new_matrix_user failed")
"""


def main():
    webhook_url = os.environ.get("WEBHOOK_URL") or sys.exit("set WEBHOOK_URL (kept only in the SOPS secret)")
    if ENCRYPTED_PATH.exists():
        sys.exit(f"{ENCRYPTED_PATH.name} already exists; refusing to re-provision")
    process = subprocess.run(
        ["kubectl", "-n", "matrix", "exec", "-i", "deploy/synapse", "-c", "synapse", "--", "python", "-c", REMOTE],
        capture_output=True, check=False)
    if process.returncode:
        sys.exit(process.stderr.decode(errors="replace").strip().splitlines()[-1])
    credentials = json.loads(process.stdout)
    secret = json.dumps({
        "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
        "metadata": {"name": SECRET, "namespace": "matrix"},
        "stringData": {**credentials, "WEBHOOK_URL": webhook_url, "WEBHOOK_SECRET": PLACEHOLDER},
    }).encode()
    encrypted = subprocess.run(
        ["sops", "encrypt", "--input-type", "json", "--output-type", "yaml",
         "--filename-override", str(ENCRYPTED_PATH), "/dev/stdin"],
        input=secret, capture_output=True, check=True).stdout
    ENCRYPTED_PATH.write_bytes(encrypted)
    print(f"wrote {ENCRYPTED_PATH} (device {credentials['MATRIX_DEVICE_ID']})")


if __name__ == "__main__":
    main()
