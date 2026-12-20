"""Turn a podcast's full episode history into Yoto MYO playlists ("volumes").

Volume 1 holds the oldest episodes. Volumes are cut from the oldest end, so a
new episode only ever changes the last volume (and the optional Latest card);
earlier cards keep their contents and their linked physical cards keep working.
"""

from __future__ import annotations

import asyncio
import collections
import hashlib
import io
import json
import re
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


_PREFIX = re.compile(r"^\s*([^:]{1,40}?)\s*:")


def _year(ts: int) -> str:
    return time.strftime("%Y", time.gmtime(ts)) if ts else ""


def group_art(eps: list[dict[str, Any]], default_art: str = "") -> str:
    """The image most of a group's episodes use (ties go to the earliest),
    preferring anything over the show's default artwork."""
    counts = collections.Counter(e["image_url"] for e in eps if e.get("image_url"))
    special = collections.Counter({u: n for u, n in counts.items() if u != default_art})
    best = special or counts
    return best.most_common(1)[0][0] if best else ""


def seasons(eps: list[dict[str, Any]], default_art: str = "") -> list[dict[str, Any]] | None:
    """Group oldest-first episodes into seasons.

    Uses itunes:season numbers when the feed has them. Otherwise uses a title
    prefix before ':' ("Autumn: Chapter 1 - ..."), as contiguous runs, so a
    second "Autumn" a year later becomes its own season. Episodes without a
    prefix ("Winter Special - ...") join the season they were published in.
    Returns None when no believable seasons are found.
    """
    if not eps:
        return None
    runs: list[dict[str, Any]] = []
    numbered = any(e.get("season") is not None for e in eps)
    for e in eps:
        if numbered:
            key = e.get("season")
        else:
            m = _PREFIX.match(e["title"])
            key = m.group(1).strip() if m else None
        if key is None or (runs and runs[-1]["key"] == key):
            if not runs:
                runs.append({"key": key, "episodes": []})
            runs[-1]["episodes"].append(e)
        else:
            runs.append({"key": key, "episodes": [e]})
    if numbered:
        for r in runs:
            r["label"] = f"Season {r['key']}" if r["key"] is not None else "Extras"
    else:
        # a prefix that changes every episode ("Ep 12: ...") isn't a season
        singles = sum(1 for r in runs if len(r["episodes"]) == 1)
        if len(runs) < 2 or singles > len(runs) / 2:
            return None
        for r in runs:
            first = r["episodes"][0]["pub_date"]
            r["label"] = f"{r['key'] or 'Extras'} {_year(first)}".strip()
    for r in runs:
        r["art_url"] = group_art(r["episodes"], default_art)
    return runs


def _school_year(ts: int) -> str:
    """Aug-Jul school year: 2025-09-01 -> "2025–26"."""
    t = time.gmtime(ts)
    start = t.tm_year if t.tm_mon >= 8 else t.tm_year - 1
    return f"{start}–{(start + 1) % 100:02d}"


def parse_rules(text_or_list: Any) -> list[dict[str, str]]:
    """Rules are [{"match": regex, "label": template}]; "*" matches everything.

    Text form, one per line: `regex => label`. Raises ValueError if invalid.
    """
    if isinstance(text_or_list, str):
        try:
            data = json.loads(text_or_list)
        except ValueError:
            data = []
            for line in text_or_list.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=>" not in line:
                    raise ValueError(f"missing '=>' in rule: {line}")
                m, label = line.rsplit("=>", 1)
                data.append({"match": m.strip(), "label": label.strip()})
    else:
        data = text_or_list or []
    rules = []
    for r in data:
        m, label = str(r.get("match", "")).strip(), str(r.get("label", "")).strip()
        if not m or not label:
            raise ValueError("each rule needs a pattern and a label")
        if m != "*":
            try:
                re.compile(m, re.I)
            except re.error as e:
                raise ValueError(f"bad pattern {m!r}: {e}") from e
        rules.append({"match": m, "label": label})
    return rules


def rules_text(rules: list[dict[str, str]]) -> str:
    return "\n".join(f"{r['match']} => {r['label']}" for r in rules)


def sections(eps: list[dict[str, Any]], rules: list[dict[str, str]],
             default_art: str = "") -> list[dict[str, Any]] | None:
    """Group episodes into named sections by the first rule whose pattern matches
    the title. Labels may use {year} and {school_year} (Aug–Jul, e.g. 2025–26)
    of each episode. Sections need not be contiguous; they are ordered by their
    first episode, so new sections always land after existing ones. Episodes no
    rule matches go to "Other".
    """
    if not eps or not rules:
        return None
    compiled = [(None if r["match"] == "*" else re.compile(r["match"], re.I), r["label"]) for r in rules]
    groups: dict[str, dict[str, Any]] = {}
    for e in eps:
        label = "Other"
        for rx, tmpl in compiled:
            if rx is None or rx.search(e["title"]):
                label = tmpl.replace("{year}", _year(e["pub_date"])).replace(
                    "{school_year}", _school_year(e["pub_date"]) if e["pub_date"] else "")
                break
        g = groups.setdefault(label, {"label": label, "episodes": []})
        g["episodes"].append(e)
    out = sorted(groups.values(), key=lambda g: (g["episodes"][0]["pub_date"], g["episodes"][0].get("id", 0)))
    for g in out:
        g["art_url"] = group_art(g["episodes"], default_art)
    return out


def plan(podcast: dict[str, Any], eps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Work out which episodes go on which card.

    Returns [{idx, title, episodes, art_url}]; idx 0 is the Latest card.
    """
    for n, ep in enumerate(eps, 1):
        ep["seq"] = n
    name = podcast["title"] or "Podcast"
    out: list[dict[str, Any]] = []
    mode = podcast.get("split_mode")
    groups = None
    default_art = podcast.get("image_url") or ""
    if mode == "season":
        groups = seasons(eps, default_art)
    elif mode == "rules":
        groups = sections(eps, parse_rules(podcast.get("split_rules") or "[]"), default_art)
    if groups:
        idx = 0
        for g in groups:
            chunks = [g["episodes"][i : i + MAX_TRACKS] for i in range(0, len(g["episodes"]), MAX_TRACKS)]
            for k, chunk in enumerate(chunks, 1):
                idx += 1
                part = f" (Part {k})" if len(chunks) > 1 else ""
                out.append({"idx": idx, "title": f"{name} · {g['label']}{part}",
                            "episodes": chunk, "art_url": g["art_url"], "local_numbers": True})
    else:
        size = max(1, min(MAX_TRACKS, int(podcast["volume_size"])))
        for v, start in enumerate(range(0, len(eps), size), 1):
            chunk = eps[start : start + size]
            out.append(
                {
                    "idx": v,
                    "title": f"{name} · Vol {v} ({chunk[0]['seq']}–{chunk[-1]['seq']})",
                    "episodes": chunk,
                    "art_url": "",
                }
            )
    latest = int(podcast.get("latest_size") or 0)
    if latest > 0 and eps:
        chunk = list(reversed(eps[-min(latest, MAX_TRACKS):]))
        art = next((e.get("image_url") for e in chunk if e.get("image_url")), "") if groups else ""
        out.insert(0, {"idx": 0, "title": f"{name} · Latest", "episodes": chunk, "art_url": art})
    return out


def card_body(podcast: dict[str, Any], vol: dict[str, Any], card_id: str = "") -> dict[str, Any]:
    icon = vol.get("icon_ref") or podcast.get("icon_ref") or ""
    display = {"icon16x16": icon} if icon else {}
    chapters = []
    total_dur = total_size = 0
    for i, ep in enumerate(vol["episodes"], 1):
        key = f"{i:02d}"
        # numbered within the card for seasons/sections, across the feed otherwise
        label = str(i) if vol.get("local_numbers") else str(ep["seq"])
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
    cover = vol.get("cover_url") or podcast.get("cover_url")
    if cover:
        metadata["cover"] = {"imageL": cover}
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


async def _fetch_image(url: str):
    from PIL import Image

    async with httpx.AsyncClient(follow_redirects=True, timeout=60, headers={"User-Agent": feeds.UA}) as c:
        r = await c.get(url)
        r.raise_for_status()
    return Image.open(io.BytesIO(r.content)).convert("RGBA")


async def _artwork(podcast: dict[str, Any]):
    return await _fetch_image(podcast["image_url"])


async def art_refs(url: str) -> dict[str, str]:
    """Upload an image once as a Yoto cover and a 16x16 icon; cached by URL."""
    if not url:
        return {}
    key = "art:" + hashlib.sha1(url.encode()).hexdigest()
    cached = db.get_setting(key)
    if cached:
        return cached
    from PIL import Image

    img = await _fetch_image(url)
    icon = img.resize((16, 16), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    icon.save(buf, "PNG")
    res = await yoto.upload_icon(buf.getvalue(), f"art-{key[4:16]}.png")
    refs = {"icon_ref": f"yoto:#{res['mediaId']}" if res.get("mediaId") else ""}
    cover = img.convert("RGB")
    cover.thumbnail((1200, 1200))
    buf = io.BytesIO()
    cover.save(buf, "JPEG", quality=88)
    res = await yoto.upload_cover(buf.getvalue(), "image/jpeg", "podcast")
    refs["cover_url"] = res.get("mediaUrl", "")
    db.set_setting(key, refs)
    return refs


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
        for vol in vols:
            if vol.get("art_url"):
                try:
                    vol.update(await art_refs(vol["art_url"]))
                except Exception as e:  # noqa: BLE001 - fall back to podcast art
                    db.log("warn", f"{p['title']}: season artwork failed: {e}")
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
