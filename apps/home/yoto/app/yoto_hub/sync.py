"""Turn a podcast's full episode history into Yoto MYO playlists ("volumes").

Volume 1 holds the oldest episodes. Volumes are cut from the oldest end, so a
new episode only ever changes the last volume (and the optional Latest card);
earlier cards keep their contents and their linked physical cards keep working.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import time
from typing import Any

import httpx

from . import db, feeds, media, yoto

MAX_TRACKS = 100


def episodes_for(podcast_id: int) -> list[dict[str, Any]]:
    return db.rows(
        "SELECT * FROM episodes WHERE podcast_id = ? AND hidden = 0 ORDER BY pub_date, id",
        (podcast_id,),
    )


def plan(podcast: dict[str, Any], eps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Work out which episodes go on which card. Returns [{idx, title, episodes}]."""
    for n, ep in enumerate(eps, 1):
        ep["seq"] = n
    size = max(1, min(MAX_TRACKS, int(podcast["volume_size"])))
    name = podcast["title"] or "Podcast"
    out = []
    for v, start in enumerate(range(0, len(eps), size), 1):
        chunk = eps[start : start + size]
        out.append(
            {
                "idx": v,
                "title": f"{name} · Vol {v} ({chunk[0]['seq']}–{chunk[-1]['seq']})",
                "episodes": chunk,
            }
        )
    latest = int(podcast.get("latest_size") or 0)
    if latest > 0 and eps:
        chunk = list(reversed(eps[-min(latest, MAX_TRACKS):]))
        out.insert(0, {"idx": 0, "title": f"{name} · Latest", "episodes": chunk})
    return out


def card_body(podcast: dict[str, Any], vol: dict[str, Any], card_id: str = "") -> dict[str, Any]:
    icon = podcast.get("icon_ref") or ""
    display = {"icon16x16": icon} if icon else {}
    chapters = []
    total_dur = total_size = 0
    for i, ep in enumerate(vol["episodes"], 1):
        key = f"{i:02d}"
        label = str(ep["seq"])
        size = int(ep["cache_size"] or ep["length"] or 0)
        dur = int(ep["duration"] or 0)
        total_dur += dur
        total_size += size
        track = {
            "key": key,
            "title": ep["title"][:200],
            "trackUrl": media.episode_url(ep),
            "type": "stream",
            "format": feeds.audio_format(ep["enclosure_type"], ep["enclosure_url"]),
            "overlayLabel": label,
            "duration": dur,
            "fileSize": size,
        }
        if display:
            track["display"] = display
        chapter = {
            "key": key,
            "title": ep["title"][:200],
            "overlayLabel": label,
            "tracks": [track],
            "duration": dur,
            "fileSize": size,
        }
        if display:
            chapter["display"] = display
        chapters.append(chapter)
    metadata: dict[str, Any] = {
        "description": (podcast.get("description") or "")[:1000],
        "author": podcast.get("author") or "",
        "category": "stories",
        "media": {"duration": total_dur, "fileSize": total_size, "hasStreams": True},
    }
    if podcast.get("cover_url"):
        metadata["cover"] = {"imageL": podcast["cover_url"]}
    body: dict[str, Any] = {
        "title": vol["title"][:140],
        "content": {"chapters": chapters, "playbackType": "linear", "config": {}},
        "metadata": metadata,
    }
    if card_id:
        body["cardId"] = card_id
    return body


def body_hash(body: dict[str, Any]) -> str:
    b = {k: v for k, v in body.items() if k != "cardId"}
    return hashlib.sha256(json.dumps(b, sort_keys=True).encode()).hexdigest()


async def _artwork(podcast: dict[str, Any]):
    from PIL import Image

    async with httpx.AsyncClient(follow_redirects=True, timeout=60, headers={"User-Agent": feeds.UA}) as c:
        r = await c.get(podcast["image_url"])
        r.raise_for_status()
    return Image.open(io.BytesIO(r.content)).convert("RGBA")


async def group_image(podcast: dict[str, Any]) -> str:
    """Family-library image for the podcast's group (uploaded once)."""
    key = f"group_image_{podcast['id']}"
    cached = db.get_setting(key)
    if cached or not podcast["image_url"]:
        return cached or ""
    try:
        img = (await _artwork(podcast)).convert("RGB")
        img.thumbnail((600, 600))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=88)
        image_id = await yoto.upload_family_image(buf.getvalue(), "image/jpeg")
    except Exception as e:  # noqa: BLE001 - the group works without an image
        db.log("warn", f"{podcast['title']}: group image upload failed: {e}")
        return ""
    db.set_setting(key, image_id)
    return image_id


async def ensure_art(podcast: dict[str, Any]) -> dict[str, Any]:
    """Upload the podcast artwork once as a cover image and a 16x16 icon."""
    if not podcast["image_url"] or (podcast["icon_ref"] and podcast["cover_url"]):
        return podcast
    from PIL import Image

    img = await _artwork(podcast)
    updates: dict[str, str] = {}
    if not podcast["icon_ref"]:
        icon = img.resize((16, 16), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        icon.save(buf, "PNG")
        res = await yoto.upload_icon(buf.getvalue(), f"podcast-{podcast['id']}.png")
        if res.get("mediaId"):
            updates["icon_ref"] = f"yoto:#{res['mediaId']}"
    if not podcast["cover_url"]:
        cover = img.convert("RGB")
        cover.thumbnail((1200, 1200))
        buf = io.BytesIO()
        cover.save(buf, "JPEG", quality=88)
        res = await yoto.upload_cover(buf.getvalue(), "image/jpeg", "podcast")
        if res.get("mediaUrl"):
            updates["cover_url"] = res["mediaUrl"]
    for k, v in updates.items():
        db.execute(f"UPDATE podcasts SET {k} = ? WHERE id = ?", (v, podcast["id"]))  # noqa: S608
        podcast[k] = v
    return podcast


async def refresh_feed(podcast_id: int) -> dict[str, int]:
    p = db.row("SELECT * FROM podcasts WHERE id = ?", (podcast_id,))
    if not p:
        raise KeyError(podcast_id)
    try:
        feed = await feeds.fetch_feed(media.http(), p["feed_url"])
    except Exception as e:
        db.execute("UPDATE podcasts SET last_error = ? WHERE id = ?", (f"feed: {e}"[:500], podcast_id))
        raise
    counts = feeds.store_feed(podcast_id, feed)
    # give failed downloads another go after each refresh
    db.execute(
        "UPDATE episodes SET cache_state = 'none' WHERE podcast_id = ? AND cache_state = 'error'",
        (podcast_id,),
    )
    media.worker.wake.set()
    return counts


_sync_lock = asyncio.Lock()


async def push_podcast(podcast_id: int, force: bool = False) -> dict[str, Any]:
    """Create or update every card for one podcast."""
    async with _sync_lock:
        p = db.row("SELECT * FROM podcasts WHERE id = ?", (podcast_id,))
        if not p:
            raise KeyError(podcast_id)
        try:
            p = await ensure_art(p)
        except Exception as e:  # noqa: BLE001 - art is optional
            db.log("warn", f"{p['title']}: artwork upload failed: {e}")
        vols = plan(p, episodes_for(podcast_id))
        existing = {v["idx"]: v for v in db.rows("SELECT * FROM volumes WHERE podcast_id = ?", (podcast_id,))}
        created = updated = unchanged = 0
        wanted = set()
        for vol in vols:
            wanted.add(vol["idx"])
            prev = existing.get(vol["idx"])
            card_id = prev["card_id"] if prev else ""
            body = card_body(p, vol, card_id)
            h = body_hash(body)
            if prev and card_id and prev["content_hash"] == h and not force:
                unchanged += 1
                continue
            card = await yoto.save_card(body)
            new_id = card.get("cardId") or card_id
            ids = json.dumps([e["id"] for e in vol["episodes"]])
            db.execute(
                "INSERT INTO volumes (podcast_id, idx, card_id, title, episode_ids, content_hash, synced_at) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT(podcast_id, idx) DO UPDATE SET "
                "card_id = excluded.card_id, title = excluded.title, episode_ids = excluded.episode_ids, "
                "content_hash = excluded.content_hash, synced_at = excluded.synced_at",
                (podcast_id, vol["idx"], new_id, vol["title"], ids, h, int(time.time())),
            )
            if card_id:
                updated += 1
            else:
                created += 1
        # volumes that no longer exist (volume size grew, Latest switched off)
        removed = 0
        for idx, prev in existing.items():
            if idx not in wanted:
                if prev["card_id"]:
                    try:
                        await yoto.delete_card(prev["card_id"])
                    except yoto.YotoError as e:
                        if e.status != 404:
                            raise
                db.execute("DELETE FROM volumes WHERE id = ?", (prev["id"],))
                removed += 1

        if p["use_group"]:
            await _sync_group(p)

        db.execute(
            "UPDATE podcasts SET last_synced = ?, last_error = '' WHERE id = ?",
            (int(time.time()), podcast_id),
        )
        result = {"created": created, "updated": updated, "unchanged": unchanged, "removed": removed,
                  "volumes": len(vols)}
        db.log("info", f"{p['title']}: synced {result}")
        return result


async def _sync_group(p: dict[str, Any]) -> None:
    cards = [v["card_id"] for v in db.rows(
        "SELECT card_id FROM volumes WHERE podcast_id = ? AND card_id != '' ORDER BY idx", (p["id"],))]
    if not cards:
        return
    image_id = await group_image(p)
    try:
        g = await yoto.save_group(p["group_id"] or None, p["title"] or "Podcast", cards, image_id)
    except yoto.YotoError as e:
        if e.status == 404 and p["group_id"]:
            g = await yoto.save_group(None, p["title"] or "Podcast", cards, image_id)
        else:
            db.log("warn", f"{p['title']}: library group update failed: {e}")
            return
    gid = (g or {}).get("id") or p["group_id"]
    if gid != p["group_id"]:
        db.execute("UPDATE podcasts SET group_id = ? WHERE id = ?", (gid, p["id"]))


async def remove_podcast(podcast_id: int, delete_cards: bool) -> None:
    p = db.row("SELECT * FROM podcasts WHERE id = ?", (podcast_id,))
    if not p:
        return
    if delete_cards:
        for v in db.rows("SELECT card_id FROM volumes WHERE podcast_id = ?", (podcast_id,)):
            if v["card_id"]:
                try:
                    await yoto.delete_card(v["card_id"])
                except yoto.YotoError as e:
                    if e.status != 404:
                        raise
        if p["group_id"]:
            try:
                await yoto.delete_group(p["group_id"])
            except yoto.YotoError:
                pass
    db.execute("DELETE FROM podcasts WHERE id = ?", (podcast_id,))
    media.remove_cached(podcast_id)


async def nightly_loop() -> None:
    """Refresh every enabled feed and push changes, every SYNC_INTERVAL seconds."""
    import os

    interval = int(os.environ.get("SYNC_INTERVAL", "21600"))
    await asyncio.sleep(60)
    while True:
        for p in db.rows("SELECT id, title FROM podcasts WHERE enabled = 1"):
            try:
                await refresh_feed(p["id"])
                # Unchanged cards are skipped by content hash, so pushing is cheap.
                if yoto.token_info()["connected"]:
                    await push_podcast(p["id"])
            except Exception as e:  # noqa: BLE001
                db.execute("UPDATE podcasts SET last_error = ? WHERE id = ?", (str(e)[:500], p["id"]))
                db.log("error", f"{p['title']}: scheduled sync failed: {e}")
        await asyncio.sleep(interval)
