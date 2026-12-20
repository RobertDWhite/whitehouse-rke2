"""Yoto API client: OAuth (PKCE, rotating refresh tokens), content, devices,
icons, family library groups, and MQTT player control."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import secrets
import ssl
import threading
import time
import urllib.parse
from typing import Any

import httpx

from . import db

API = "https://api.yotoplay.com"
LOGIN = "https://login.yotoplay.com"
AUDIENCE = "https://api.yotoplay.com"
MQTT_HOST = "aqrphjqbp3u2z-ats.iot.eu-west-2.amazonaws.com"
SCOPES = " ".join(
    [
        "openid",
        "profile",
        "offline_access",
        # The API checks each endpoint's exact scope; "manage" does not
        # satisfy a "view" check, so request both.
        "user:content:view",
        "user:content:manage",
        "user:icons:manage",
        "family:view",
        "family:library:view",
        "family:library:manage",
        "family:devices:view",
        "family:devices:manage",
        "family:devices:control",
    ]
)

CLIENT_ID = os.environ.get("YOTO_CLIENT_ID", "")
REDIRECT_URI = os.environ.get("YOTO_REDIRECT_URI", "http://127.0.0.1:8787/callback")


class NotConnected(Exception):
    pass


class YotoError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"Yoto API {status}: {body[:500]}")
        self.status = status
        self.body = body


# ---------------------------------------------------------------- OAuth


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def start_login() -> str:
    """Build the authorize URL and remember the PKCE verifier for the callback."""
    if not CLIENT_ID:
        raise RuntimeError("YOTO_CLIENT_ID is not set")
    verifier = _b64(secrets.token_bytes(48))
    state = _b64(secrets.token_bytes(16))
    pending = db.get_setting("oauth_pending", {})
    now = int(time.time())
    pending = {k: v for k, v in pending.items() if v["ts"] > now - 900}
    pending[state] = {"verifier": verifier, "ts": now}
    db.set_setting("oauth_pending", pending)
    params = {
        "audience": AUDIENCE,
        "scope": SCOPES,
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "state": state,
        "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()),
        "code_challenge_method": "S256",
    }
    return f"{LOGIN}/authorize?{urllib.parse.urlencode(params)}"


async def finish_login(code: str, state: str) -> dict[str, Any]:
    pending = db.get_setting("oauth_pending", {})
    entry = pending.pop(state, None)
    db.set_setting("oauth_pending", pending)
    if not entry:
        raise ValueError("Unknown or expired login attempt. Start the sign-in again.")
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(
            f"{LOGIN}/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": CLIENT_ID,
                "code_verifier": entry["verifier"],
                "code": code,
                "redirect_uri": REDIRECT_URI,
            },
        )
    if r.status_code != 200:
        raise YotoError(r.status_code, r.text)
    _save_tokens(r.json())
    return token_info()


def _save_tokens(tok: dict[str, Any]) -> None:
    current = db.get_setting("yoto_tokens", {})
    current.update(
        {
            "access_token": tok["access_token"],
            "expires_at": int(time.time()) + int(tok.get("expires_in", 3600)) - 120,
            "scope": tok.get("scope", current.get("scope", "")),
        }
    )
    # Refresh tokens are single-use: always keep the newest one.
    if tok.get("refresh_token"):
        current["refresh_token"] = tok["refresh_token"]
    db.set_setting("yoto_tokens", current)


def token_info() -> dict[str, Any]:
    tok = db.get_setting("yoto_tokens")
    if not tok:
        return {"connected": False}
    claims: dict[str, Any] = {}
    try:
        payload = tok["access_token"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except Exception:  # noqa: BLE001 - display only
        pass
    return {
        "connected": True,
        "expires_at": tok.get("expires_at"),
        "scope": tok.get("scope", ""),
        "subject": claims.get("sub", ""),
    }


def disconnect() -> None:
    db.delete_setting("yoto_tokens")


_refresh_lock = asyncio.Lock()


async def access_token() -> str:
    tok = db.get_setting("yoto_tokens")
    if not tok:
        raise NotConnected("Yoto account not connected")
    if tok.get("expires_at", 0) > time.time():
        return tok["access_token"]
    async with _refresh_lock:
        tok = db.get_setting("yoto_tokens")
        if tok.get("expires_at", 0) > time.time():
            return tok["access_token"]
        if not tok.get("refresh_token"):
            raise NotConnected("No refresh token; sign in again")
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(
                f"{LOGIN}/oauth/token",
                data={
                    "grant_type": "refresh_token",
                    "client_id": CLIENT_ID,
                    "refresh_token": tok["refresh_token"],
                },
            )
        if r.status_code in (400, 401, 403):
            db.log("error", f"Yoto token refresh rejected: {r.text[:300]}")
            raise NotConnected("Yoto sign-in expired; sign in again")
        if r.status_code != 200:
            raise YotoError(r.status_code, r.text)
        _save_tokens(r.json())
        return db.get_setting("yoto_tokens")["access_token"]


# ---------------------------------------------------------------- REST


async def request(method: str, path: str, **kw: Any) -> Any:
    token = await access_token()
    headers = kw.pop("headers", {})
    headers["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(base_url=API, timeout=kw.pop("timeout", 60)) as c:
        for attempt in range(4):
            r = await c.request(method, path, headers=headers, **kw)
            if r.status_code == 429 or r.status_code >= 500:
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            break
    if r.status_code == 403 and "required scope" in r.text:
        raise NotConnected(f"Yoto sign-in is missing a permission ({r.text[:200]}); sign in again")
    if r.status_code >= 400:
        raise YotoError(r.status_code, r.text)
    if not r.content:
        return {}
    try:
        return r.json()
    except ValueError:
        return {"raw": r.text}


# content
async def my_cards() -> list[dict[str, Any]]:
    data = await request("GET", "/content/mine")
    return data.get("cards", [])


async def get_card(card_id: str) -> dict[str, Any]:
    data = await request("GET", f"/content/{card_id}")
    return data.get("card", data)


async def save_card(body: dict[str, Any]) -> dict[str, Any]:
    data = await request("POST", "/content", json=body, timeout=120)
    return data.get("card", data)


async def delete_card(card_id: str) -> None:
    await request("DELETE", f"/content/{card_id}")


# devices
async def devices() -> list[dict[str, Any]]:
    data = await request("GET", "/device-v2/devices/mine")
    return data.get("devices", [])


async def device_config(device_id: str) -> dict[str, Any]:
    data = await request("GET", f"/device-v2/{device_id}/config")
    return data.get("device", data)


async def update_device_config(device_id: str, name: str | None, changes: dict[str, Any]) -> None:
    current = await device_config(device_id)
    config = dict(current.get("config") or {})
    config.update(changes)
    body: dict[str, Any] = {"config": config}
    if name:
        body["name"] = name
    await request("PUT", f"/device-v2/{device_id}/config", json=body)


# icons
async def public_icons() -> list[dict[str, Any]]:
    data = await request("GET", "/media/displayIcons/user/yoto")
    return data.get("displayIcons", [])


async def my_icons() -> list[dict[str, Any]]:
    data = await request("GET", "/media/displayIcons/user/me")
    return data.get("displayIcons", [])


async def upload_icon(png: bytes, filename: str) -> dict[str, Any]:
    data = await request(
        "POST",
        "/media/displayIcons/user/me/upload",
        params={"autoConvert": "true", "filename": filename},
        content=png,
        headers={"Content-Type": "image/png"},
    )
    return data.get("displayIcon", data)


async def upload_cover_from_url(image_url: str, cover_type: str = "podcast") -> dict[str, Any]:
    data = await request(
        "POST",
        "/media/coverImage/user/me/upload",
        params={"imageUrl": image_url, "autoconvert": "true", "coverType": cover_type},
    )
    return data.get("coverImage", data)


async def upload_cover(image: bytes, mime: str, cover_type: str = "podcast") -> dict[str, Any]:
    data = await request(
        "POST",
        "/media/coverImage/user/me/upload",
        params={"autoconvert": "true", "coverType": cover_type},
        content=image,
        headers={"Content-Type": mime},
    )
    return data.get("coverImage", data)


# family library groups
async def groups() -> list[dict[str, Any]]:
    data = await request("GET", "/card/family/library/groups")
    return data if isinstance(data, list) else data.get("groups", [])


async def save_group(group_id: str | None, name: str, card_ids: list[str], image_id: str = "") -> dict[str, Any]:
    # imageId is required by the API even when empty ("Invalid request body").
    body: dict[str, Any] = {
        "name": name[:100],
        "imageId": image_id or "",
        "items": [{"contentId": c} for c in card_ids],
    }
    if group_id:
        return await request("PUT", f"/card/family/library/groups/{group_id}", json=body)
    return await request("POST", "/card/family/library/groups", json=body)


async def upload_family_image(image: bytes, mime: str) -> str:
    data = await request("POST", "/media/family/images", content=image, headers={"Content-Type": mime})
    return data.get("imageId", "")


async def delete_group(group_id: str) -> None:
    await request("DELETE", f"/card/family/library/groups/{group_id}")


# ---------------------------------------------------------------- MQTT


def _mqtt_session(device_id: str, token: str, actions, wait: float) -> dict[str, Any]:
    """Blocking: connect over WSS, run `actions(client)`, collect messages for `wait` s."""
    import paho.mqtt.client as mqtt

    got: dict[str, Any] = {}
    connected = threading.Event()

    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"DASH{device_id}",
        transport="websockets",
        protocol=mqtt.MQTTv311,
    )
    client.ws_set_options(path="/mqtt")
    client.username_pw_set(
        f"{device_id}?x-amz-customauthorizer-name=PublicJWTAuthorizer", token
    )
    client.tls_set_context(ssl.create_default_context())

    def on_connect(c, _u, _f, rc, _p=None):
        if not rc.is_failure:
            for t in ("data/events", "data/status", "response"):
                c.subscribe(f"device/{device_id}/{t}")
            connected.set()
        else:
            got["error"] = f"MQTT connect failed: {rc}"
            connected.set()

    def on_message(_c, _u, msg):
        kind = msg.topic.rsplit("/", 1)[-1]
        try:
            payload = json.loads(msg.payload or b"{}")
        except ValueError:
            payload = {"raw": msg.payload.decode(errors="replace")}
        if kind == "status" and isinstance(payload, dict) and "status" in payload:
            got["status"] = payload["status"]
        elif kind == "events":
            got.setdefault("events", {}).update(payload if isinstance(payload, dict) else {})
        elif kind == "response":
            got.setdefault("responses", []).append(payload)

    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(MQTT_HOST, 443, keepalive=60)
    client.loop_start()
    try:
        if not connected.wait(10):
            got["error"] = "MQTT connect timed out"
            return got
        if "error" in got:
            return got
        time.sleep(0.5)  # let subscriptions settle
        actions(client)
        time.sleep(wait)
    finally:
        client.loop_stop()
        client.disconnect()
    return got


async def player_status(device_id: str) -> dict[str, Any]:
    token = await access_token()

    def ask(c):
        c.publish(f"device/{device_id}/command/status/request", "")
        c.publish(f"device/{device_id}/command/events/request", "")

    return await asyncio.to_thread(_mqtt_session, device_id, token, ask, 2.5)


ALLOWED_COMMANDS = {
    "volume/set",
    "ambients/set",
    "sleep-timer/set",
    "card/start",
    "card/stop",
    "card/pause",
    "card/resume",
    "reboot",
}


async def player_command(device_id: str, command: str, payload: dict[str, Any] | None) -> dict[str, Any]:
    if command not in ALLOWED_COMMANDS:
        raise ValueError(f"command not allowed: {command}")
    token = await access_token()
    body = json.dumps(payload or {})

    def send(c):
        c.publish(f"device/{device_id}/command/{command}", body)

    return await asyncio.to_thread(_mqtt_session, device_id, token, send, 1.5)
