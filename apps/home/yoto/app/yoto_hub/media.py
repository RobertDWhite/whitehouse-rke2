"""Episode audio for the players.

Every episode gets a short, stable URL: /m/<token>.<ext>. Yoto players struggle
with publishers' tracking/ad-insertion redirect chains, so the players never
see those. Cached episodes come straight off the PVC; others are proxied with
Range support while a background worker downloads them.
"""

from __future__ import annotations

import asyncio
import os

from typing import Any

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse

from . import db
from .feeds import UA, audio_format

MEDIA_DIR = os.path.join(db.DATA_DIR, "media")
PUBLIC_BASE = os.environ.get("PUBLIC_BASE_URL", "https://yoto.internal.white.fm").rstrip("/")
EXT = {"mp3": "mp3", "x-m4a": "m4a", "aac": "m4a", "ogg": "ogg", "opus": "opus"}

_http: httpx.AsyncClient | None = None


def http() -> httpx.AsyncClient:
    global _http
    if _http is None:
        _http = httpx.AsyncClient(
            headers={"User-Agent": UA},
            follow_redirects=True,
            timeout=httpx.Timeout(30, read=120),
            limits=httpx.Limits(max_connections=20),
        )
    return _http


def ext_for(ep: dict[str, Any]) -> str:
    return EXT.get(audio_format(ep["enclosure_type"], ep["enclosure_url"]), "mp3")


def episode_url(ep: dict[str, Any]) -> str:
    return f"{PUBLIC_BASE}/m/{ep['token']}.{ext_for(ep)}"


def cache_path(ep: dict[str, Any]) -> str:
    return os.path.join(MEDIA_DIR, str(ep["podcast_id"]), f"{ep['token']}.{ext_for(ep)}")


MIME = {"mp3": "audio/mpeg", "m4a": "audio/mp4", "ogg": "audio/ogg", "opus": "audio/ogg"}


async def serve(token: str, request: Request):
    ep = db.row("SELECT * FROM episodes WHERE token = ?", (token,))
    if not ep:
        raise HTTPException(404)
    path = cache_path(ep)
    mime = MIME.get(ext_for(ep), "audio/mpeg")
    if ep["cache_state"] == "done" and os.path.exists(path):
        # Starlette's FileResponse handles Range requests.
        return FileResponse(path, media_type=mime, headers={"Cache-Control": "public, max-age=86400"})

    headers = {}
    if "range" in request.headers:
        headers["Range"] = request.headers["range"]
    client = http()
    req = client.build_request(request.method if request.method == "HEAD" else "GET",
                               ep["enclosure_url"], headers=headers)
    upstream = await client.send(req, stream=True)
    if upstream.status_code >= 400:
        await upstream.aclose()
        raise HTTPException(502, f"publisher returned {upstream.status_code}")
    out = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
    for h in ("content-length", "content-range"):
        if h in upstream.headers:
            out[h.title()] = upstream.headers[h]

    async def body():
        try:
            async for chunk in upstream.aiter_bytes(64 * 1024):
                yield chunk
        finally:
            await upstream.aclose()

    return StreamingResponse(body(), status_code=upstream.status_code, media_type=mime, headers=out)


async def download(ep: dict[str, Any]) -> None:
    path = cache_path(ep)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".part"
    size = 0
    try:
        async with http().stream("GET", ep["enclosure_url"]) as r:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                async for chunk in r.aiter_bytes(256 * 1024):
                    f.write(chunk)
                    size += len(chunk)
        if size < 10_000:
            raise ValueError(f"download too small ({size} bytes)")
        os.replace(tmp, path)
        db.execute(
            "UPDATE episodes SET cache_state = 'done', cache_size = ?, length = ?, cache_error = '' WHERE id = ?",
            (size, size, ep["id"]),
        )
    except Exception as e:  # noqa: BLE001
        if os.path.exists(tmp):
            os.remove(tmp)
        db.execute(
            "UPDATE episodes SET cache_state = 'error', cache_error = ? WHERE id = ?",
            (str(e)[:500], ep["id"]),
        )
        raise


def remove_cached(podcast_id: int) -> None:
    folder = os.path.join(MEDIA_DIR, str(podcast_id))
    if os.path.isdir(folder):
        for name in os.listdir(folder):
            os.remove(os.path.join(folder, name))
        os.rmdir(folder)


class CacheWorker:
    """Downloads episodes of cache-mode podcasts, two at a time, oldest first."""

    def __init__(self) -> None:
        self.wake = asyncio.Event()
        self.current: list[str] = []
        self.last_error = ""

    async def run(self) -> None:
        while True:
            todo = db.rows(
                "SELECT e.* FROM episodes e JOIN podcasts p ON p.id = e.podcast_id "
                "WHERE p.mode = 'cache' AND p.enabled = 1 AND e.hidden = 0 "
                "AND e.cache_state = 'none' "
                "ORDER BY e.podcast_id, e.pub_date LIMIT 2"
            )
            if not todo:
                self.current = []
                self.wake.clear()
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=600)
                except asyncio.TimeoutError:
                    pass
                continue
            self.current = [t["title"] for t in todo]
            results = await asyncio.gather(*(download(ep) for ep in todo), return_exceptions=True)
            for ep, res in zip(todo, results):
                if isinstance(res, Exception):
                    self.last_error = f"{ep['title']}: {res}"
                    db.log("warn", f"cache download failed: {self.last_error}")
                    await asyncio.sleep(5)


worker = CacheWorker()
