"""Yoto Hub: manage Yoto players, MYO cards and full-history podcast cards."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import Body, FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import db, feeds, media, sync, yoto

STATIC = os.path.join(os.path.dirname(__file__), "static")
SPLIT_MODES = ("count", "season", "rules")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init()
    tasks = [asyncio.create_task(media.worker.run()), asyncio.create_task(sync.nightly_loop())]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="Yoto Hub", lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")


@app.exception_handler(yoto.NotConnected)
async def _not_connected(_r: Request, e: yoto.NotConnected):
    return JSONResponse({"detail": str(e), "connect": True}, status_code=401)


@app.exception_handler(yoto.YotoError)
async def _yoto_error(_r: Request, e: yoto.YotoError):
    return JSONResponse({"detail": str(e)}, status_code=502 if e.status >= 500 else 400)


# ------------------------------------------------------------------ pages / auth


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(os.path.join(STATIC, "index.html"), headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/healthz", include_in_schema=False)
async def healthz():
    return {"ok": True}


@app.get("/auth/login", include_in_schema=False)
async def login():
    return RedirectResponse(yoto.start_login())


@app.get("/auth/callback", include_in_schema=False)
async def callback(code: str = "", state: str = "", error: str = "", error_description: str = ""):
    if error:
        return RedirectResponse(f"/?auth_error={error_description or error}")
    try:
        await yoto.finish_login(code, state)
    except Exception as e:  # noqa: BLE001
        db.log("error", f"sign-in failed: {e}")
        return RedirectResponse("/?auth_error=sign-in+failed")
    db.log("info", "Yoto account connected")
    return RedirectResponse("/")


@app.post("/api/auth/logout")
async def logout():
    yoto.disconnect()
    return {"ok": True}


@app.get("/api/status")
async def status():
    du = 0
    if os.path.isdir(media.MEDIA_DIR):
        for root, _d, files in os.walk(media.MEDIA_DIR):
            du += sum(os.path.getsize(os.path.join(root, f)) for f in files)
    st = os.statvfs(db.DATA_DIR)
    return {
        "auth": yoto.token_info(),
        "client_configured": bool(yoto.CLIENT_ID),
        "public_base": media.PUBLIC_BASE,
        "cache": {
            "downloading": media.worker.current,
            "last_error": media.worker.last_error,
            "used_bytes": du,
            "free_bytes": st.f_bavail * st.f_frsize,
        },
        "events": db.rows("SELECT ts, level, msg FROM events ORDER BY id DESC LIMIT 40"),
    }


# ------------------------------------------------------------------ podcasts


def _podcast_summary(p: dict[str, Any]) -> dict[str, Any]:
    c = db.row(
        "SELECT COUNT(*) n, SUM(hidden = 0) visible, SUM(cache_state = 'done') cached, "
        "SUM(cache_state = 'error') failed, SUM(cache_size) bytes FROM episodes WHERE podcast_id = ?",
        (p["id"],),
    )
    p["counts"] = c
    p["volumes"] = db.rows(
        "SELECT idx, card_id, title, synced_at FROM volumes WHERE podcast_id = ? ORDER BY idx", (p["id"],)
    )
    return p


@app.get("/api/podcasts")
async def list_podcasts():
    return [_podcast_summary(p) for p in db.rows("SELECT * FROM podcasts ORDER BY title")]


@app.get("/api/podcasts/search")
async def search_podcasts(q: str):
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(
            "https://itunes.apple.com/search",
            params={"term": q, "media": "podcast", "entity": "podcast", "limit": 25},
        )
    r.raise_for_status()
    return [
        {
            "title": x.get("collectionName"),
            "author": x.get("artistName"),
            "feed_url": x.get("feedUrl"),
            "image": x.get("artworkUrl100"),
            "episodes": x.get("trackCount"),
            "genre": x.get("primaryGenreName"),
        }
        for x in r.json().get("results", [])
        if x.get("feedUrl")
    ]


@app.post("/api/podcasts/preview")
async def preview_podcast(feed_url: str = Body(..., embed=True)):
    feed = await feeds.fetch_feed(media.http(), feed_url)
    eps = sorted(feed.episodes, key=lambda e: e.pub_date)
    groups = sync.seasons([
        {"title": e.title, "pub_date": e.pub_date, "season": e.season, "image_url": e.image_url} for e in eps
    ], feed.image_url)
    return {
        "seasons": [
            {"label": g["label"], "episodes": len(g["episodes"]), "art_url": g["art_url"]} for g in groups or []
        ],
        "title": feed.title,
        "author": feed.author,
        "image_url": feed.image_url,
        "episodes": len(eps),
        "first": eps[0].pub_date if eps else None,
        "last": eps[-1].pub_date if eps else None,
        "hours": round(sum(e.duration for e in eps) / 3600, 1),
        "bytes": sum(e.length for e in eps),
    }


@app.post("/api/podcasts")
async def add_podcast(
    feed_url: str = Body(...),
    mode: str = Body("cache"),
    volume_size: int = Body(50),
    latest_size: int = Body(0),
    use_group: bool = Body(True),
    split_mode: str = Body("count"),
    split_rules: Any = Body(None),
    push: bool = Body(False),
):
    if mode not in ("cache", "stream"):
        raise HTTPException(400, "mode must be cache or stream")
    if split_mode not in SPLIT_MODES:
        raise HTTPException(400, f"split_mode must be one of {SPLIT_MODES}")
    try:
        rules = sync.parse_rules(split_rules or [])
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if db.row("SELECT id FROM podcasts WHERE feed_url = ?", (feed_url,)):
        raise HTTPException(409, "already added")
    pid = db.execute(
        "INSERT INTO podcasts (feed_url, mode, volume_size, latest_size, use_group, split_mode, split_rules) "
        "VALUES (?,?,?,?,?,?,?)",
        (feed_url, mode, max(1, min(100, volume_size)), max(0, min(100, latest_size)), int(use_group),
         split_mode, json.dumps(rules)),
    )
    try:
        counts = await sync.refresh_feed(pid)
    except Exception as e:
        db.execute("DELETE FROM podcasts WHERE id = ?", (pid,))
        raise HTTPException(400, f"could not read the feed: {e}") from e
    result: dict[str, Any] = {"id": pid, "feed": counts}
    if push:
        result["sync"] = await sync.push_podcast(pid)
    return result


@app.get("/api/podcasts/{pid}")
async def get_podcast(pid: int):
    p = db.row("SELECT * FROM podcasts WHERE id = ?", (pid,))
    if not p:
        raise HTTPException(404)
    p = _podcast_summary(p)
    eps = sync.episodes_for(pid)
    seq = {e["id"]: n for n, e in enumerate(eps, 1)}
    all_eps = db.rows("SELECT * FROM episodes WHERE podcast_id = ? ORDER BY pub_date, id", (pid,))
    for e in all_eps:
        e["seq"] = seq.get(e["id"])
        e["url"] = media.episode_url(e)
    p["episodes"] = all_eps
    p["split_rules_text"] = sync.rules_text(json.loads(p.get("split_rules") or "[]"))
    return p


@app.patch("/api/podcasts/{pid}")
async def update_podcast(pid: int, changes: dict[str, Any] = Body(...)):
    allowed = {"title", "mode", "volume_size", "latest_size", "enabled", "use_group", "split_mode", "split_rules"}
    bad = set(changes) - allowed
    if bad:
        raise HTTPException(400, f"cannot change {sorted(bad)}")
    if "mode" in changes and changes["mode"] not in ("cache", "stream"):
        raise HTTPException(400, "mode must be cache or stream")
    if "split_mode" in changes and changes["split_mode"] not in SPLIT_MODES:
        raise HTTPException(400, f"split_mode must be one of {SPLIT_MODES}")
    if "split_rules" in changes:
        try:
            changes["split_rules"] = json.dumps(sync.parse_rules(changes["split_rules"]))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    if "volume_size" in changes:
        changes["volume_size"] = max(1, min(100, int(changes["volume_size"])))
    if "latest_size" in changes:
        changes["latest_size"] = max(0, min(100, int(changes["latest_size"])))
    for k, v in changes.items():
        db.execute(f"UPDATE podcasts SET {k} = ? WHERE id = ?", (v, pid))  # noqa: S608 - whitelisted
    media.worker.wake.set()
    return await get_podcast(pid)


@app.post("/api/podcasts/{pid}/split-preview")
async def split_preview(pid: int, split_mode: str = Body(...), split_rules: Any = Body(None),
                        volume_size: int = Body(50)):
    p = db.row("SELECT * FROM podcasts WHERE id = ?", (pid,))
    if not p:
        raise HTTPException(404)
    try:
        rules = sync.parse_rules(split_rules or [])
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    p.update(split_mode=split_mode, split_rules=json.dumps(rules), volume_size=volume_size, latest_size=0)
    vols = sync.plan(p, sync.episodes_for(pid))
    return [
        {"title": v["title"], "episodes": len(v["episodes"]), "art_url": v.get("art_url", ""),
         "first": v["episodes"][0]["title"], "last": v["episodes"][-1]["title"]}
        for v in vols
    ]


@app.post("/api/podcasts/{pid}/refresh")
async def refresh_podcast(pid: int):
    return await sync.refresh_feed(pid)


@app.post("/api/podcasts/{pid}/sync")
async def sync_podcast(pid: int, force: bool = False):
    return await sync.push_podcast(pid, force=force)


@app.delete("/api/podcasts/{pid}")
async def delete_podcast(pid: int, delete_cards: bool = False):
    await sync.remove_podcast(pid, delete_cards)
    return {"ok": True}


@app.patch("/api/episodes/{eid}")
async def update_episode(eid: int, hidden: bool = Body(..., embed=True)):
    db.execute("UPDATE episodes SET hidden = ? WHERE id = ?", (int(hidden), eid))
    return {"ok": True}


@app.post("/api/episodes/{eid}/recache")
async def recache_episode(eid: int):
    db.execute("UPDATE episodes SET cache_state = 'none', cache_error = '' WHERE id = ?", (eid,))
    media.worker.wake.set()
    return {"ok": True}


# ------------------------------------------------------------------ media for players


@app.api_route("/m/{token}.{ext}", methods=["GET", "HEAD"], include_in_schema=False)
async def episode_audio(token: str, ext: str, request: Request):
    return await media.serve(token, request)


# ------------------------------------------------------------------ MYO library


@app.get("/api/cards")
async def cards():
    managed = {v["card_id"]: v for v in db.rows(
        "SELECT v.card_id, v.podcast_id, p.title podcast FROM volumes v JOIN podcasts p ON p.id = v.podcast_id")}
    out = await yoto.my_cards()
    for c in out:
        c.pop("content", None)
        c["managed_by"] = managed.get(c.get("cardId"))
    return out


@app.get("/api/cards/{card_id}")
async def card(card_id: str):
    return await yoto.get_card(card_id)


@app.put("/api/cards/{card_id}")
async def save_card(card_id: str, body: dict[str, Any] = Body(...)):
    """Overwrite a card. The UI sends the full card it loaded, edited."""
    if card_id != "new":
        body["cardId"] = card_id
    else:
        body.pop("cardId", None)
    for k in ("_id", "userId", "createdAt", "updatedAt", "deleted", "slug", "sharing", "shareLinkUrl"):
        body.pop(k, None)
    return await yoto.save_card(body)


@app.delete("/api/cards/{card_id}")
async def remove_card(card_id: str):
    await yoto.delete_card(card_id)
    db.execute("DELETE FROM volumes WHERE card_id = ?", (card_id,))
    return {"ok": True}


@app.post("/api/upload/audio")
async def upload_audio(file: UploadFile):
    """Upload a local audio file to Yoto and wait for it to be transcoded."""
    data = await file.read()
    sha = hashlib.sha256(data).hexdigest()
    res = await yoto.request("GET", "/media/transcode/audio/uploadUrl",
                             params={"sha256": sha, "filename": file.filename or "audio"})
    up = res.get("upload", res)
    if up.get("uploadUrl"):
        async with httpx.AsyncClient(timeout=600) as c:
            r = await c.put(up["uploadUrl"], content=data,
                            headers={"Content-Type": file.content_type or "audio/mpeg"})
            r.raise_for_status()
    deadline = time.time() + 300
    while time.time() < deadline:
        t = await yoto.request("GET", f"/media/upload/{up['uploadId']}/transcoded", params={"loudnorm": "false"})
        tr = (t.get("transcode") or t.get("data", {}).get("transcode") or {})
        if tr.get("transcodedSha256"):
            info = tr.get("transcodedInfo", {})
            return {
                "trackUrl": f"yoto:#{tr['transcodedSha256']}",
                "type": "audio",
                "format": info.get("format", "aac"),
                "duration": info.get("duration", 0),
                "fileSize": info.get("fileSize", 0),
                "channels": info.get("channels", "stereo"),
                "title": (info.get("metadata") or {}).get("title") or (file.filename or "Track").rsplit(".", 1)[0],
            }
        await asyncio.sleep(2)
    raise HTTPException(504, "Yoto is still transcoding; try again shortly")


# ------------------------------------------------------------------ icons / groups


_icon_cache: dict[str, Any] = {}


@app.get("/api/icons/public")
async def icons_public(q: str = ""):
    if _icon_cache.get("ts", 0) < time.time() - 3600:
        _icon_cache["icons"] = await yoto.public_icons()
        _icon_cache["ts"] = time.time()
    icons = _icon_cache["icons"]
    if q:
        ql = q.lower()
        icons = [i for i in icons if ql in (i.get("title") or "").lower()
                 or any(ql in t.lower() for t in i.get("publicTags") or [])]
    return icons[:300]


@app.get("/api/icons/mine")
async def icons_mine():
    return await yoto.my_icons()


@app.post("/api/icons")
async def icon_upload(file: UploadFile):
    return await yoto.upload_icon(await file.read(), file.filename or "icon.png")


@app.get("/api/groups")
async def groups():
    return await yoto.groups()


@app.put("/api/groups/{group_id}")
async def save_group(
    group_id: str, name: str = Body(...), card_ids: list[str] = Body(...), image_id: str = Body("")
):
    return await yoto.save_group(None if group_id == "new" else group_id, name, card_ids, image_id)


@app.delete("/api/groups/{group_id}")
async def remove_group(group_id: str):
    await yoto.delete_group(group_id)
    return {"ok": True}


# ------------------------------------------------------------------ players


@app.get("/api/devices")
async def devices():
    return await yoto.devices()


@app.get("/api/devices/{device_id}")
async def device(device_id: str, live: bool = True):
    cfg = await yoto.device_config(device_id)
    out: dict[str, Any] = {"device": cfg}
    if live:
        try:
            out["live"] = await asyncio.wait_for(yoto.player_status(device_id), 20)
        except Exception as e:  # noqa: BLE001
            out["live"] = {"error": str(e)}
    return out


@app.patch("/api/devices/{device_id}/config")
async def device_config(device_id: str, name: str | None = Body(None), config: dict[str, Any] = Body(...)):
    await yoto.update_device_config(device_id, name, config)
    db.log("info", f"player {device_id}: settings changed {sorted(config)}")
    return {"ok": True}


@app.post("/api/devices/{device_id}/command")
async def device_command(device_id: str, command: str = Body(...), payload: dict[str, Any] | None = Body(None)):
    try:
        res = await yoto.player_command(device_id, command, payload)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return res
