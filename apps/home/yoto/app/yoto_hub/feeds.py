"""Podcast RSS parsing and refresh.

Keeps every episode a feed has ever listed: episodes that drop out of the
publisher's feed stay in the database, so the Yoto history never shrinks.
"""

from __future__ import annotations

import email.utils
import hashlib
import re
import secrets
import time
from dataclasses import dataclass, field
from xml.etree.ElementTree import Element

import defusedxml.ElementTree as ET
import httpx

from . import db

NS = {
    "itunes": "http://www.itunes.com/dtds/podcast-1.0.dtd",
    "podcast": "https://podcastindex.org/namespace/1.0",
    "atom": "http://www.w3.org/2005/Atom",
}
UA = "yoto-hub/1.0 (+podcast archive for a home Yoto player)"
AUDIO_EXT = {
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/x-m4a": "x-m4a",
    "audio/mp4": "aac",
    "audio/aac": "aac",
    "audio/ogg": "ogg",
    "audio/opus": "opus",
}


@dataclass
class FeedEpisode:
    guid: str
    title: str
    pub_date: int
    url: str
    mime: str
    length: int
    duration: int
    season: int | None = None
    image_url: str = ""


@dataclass
class Feed:
    title: str = ""
    author: str = ""
    description: str = ""
    image_url: str = ""
    next_page: str = ""
    episodes: list[FeedEpisode] = field(default_factory=list)


def parse_duration(text: str | None) -> int:
    if not text:
        return 0
    text = text.strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return int(float(text))
    total = 0
    for part in text.split(":"):
        if not part.strip().isdigit():
            return 0
        total = total * 60 + int(part)
    return total


def parse_date(text: str | None) -> int:
    if not text:
        return 0
    try:
        return int(email.utils.parsedate_to_datetime(text.strip()).timestamp())
    except (TypeError, ValueError, IndexError):
        return 0


def _text(el: Element | None, path: str) -> str:
    if el is None:
        return ""
    found = el.find(path, NS)
    return (found.text or "").strip() if found is not None and found.text else ""


def _int(text: str) -> int | None:
    try:
        return int(text.strip())
    except (AttributeError, ValueError):
        return None


def parse_feed(xml: bytes) -> Feed:
    root = ET.fromstring(xml)
    channel = root.find("channel")
    if channel is None:
        raise ValueError("not an RSS feed (no <channel>)")
    feed = Feed(
        title=_text(channel, "title"),
        author=_text(channel, "itunes:author"),
        description=_text(channel, "description")[:2000],
    )
    img = channel.find("itunes:image", NS)
    if img is not None and img.get("href"):
        feed.image_url = img.get("href", "")
    elif channel.find("image/url") is not None:
        feed.image_url = _text(channel, "image/url")
    for link in channel.findall("atom:link", NS):
        if link.get("rel") == "next" and link.get("href"):
            feed.next_page = link.get("href", "")

    for item in channel.findall("item"):
        enc = item.find("enclosure")
        if enc is None or not enc.get("url"):
            continue
        mime = (enc.get("type") or "audio/mpeg").lower()
        if not mime.startswith("audio/"):
            continue
        url = enc.get("url", "").strip()
        guid = _text(item, "guid") or hashlib.sha1(url.encode()).hexdigest()
        try:
            length = int(enc.get("length") or 0)
        except ValueError:
            length = 0
        feed.episodes.append(
            FeedEpisode(
                guid=guid,
                title=_text(item, "title") or "Untitled episode",
                pub_date=parse_date(_text(item, "pubDate")),
                url=url,
                mime=mime,
                length=length,
                duration=parse_duration(_text(item, "itunes:duration")),
                season=_int(_text(item, "itunes:season") or _text(item, "podcast:season")),
                image_url=(item.find("itunes:image", NS).get("href", "")
                           if item.find("itunes:image", NS) is not None else ""),
            )
        )
    return feed


async def fetch_feed(client: httpx.AsyncClient, url: str, max_pages: int = 50) -> Feed:
    """Fetch a feed, following RFC 5005 `rel="next"` pages when a host pages it."""
    merged: Feed | None = None
    seen: set[str] = set()
    page = url
    for _ in range(max_pages):
        if not page or page in seen:
            break
        seen.add(page)
        r = await client.get(page, headers={"User-Agent": UA}, follow_redirects=True, timeout=60)
        r.raise_for_status()
        feed = parse_feed(r.content)
        if merged is None:
            merged = feed
        else:
            merged.episodes.extend(feed.episodes)
        page = feed.next_page
    assert merged is not None
    return merged


def new_token() -> str:
    return secrets.token_urlsafe(9)


def store_feed(podcast_id: int, feed: Feed) -> dict[str, int]:
    """Upsert a fetched feed. Returns counts of new and updated episodes."""
    added = updated = 0
    with db.tx() as c:
        c.execute(
            "UPDATE podcasts SET title = CASE WHEN title = '' THEN ? ELSE title END, "
            "author = ?, description = ?, image_url = ?, last_fetched = ?, last_error = '' "
            "WHERE id = ?",
            (feed.title, feed.author, feed.description, feed.image_url, int(time.time()), podcast_id),
        )
        for ep in feed.episodes:
            cur = c.execute(
                "SELECT id, enclosure_url FROM episodes WHERE podcast_id = ? AND guid = ?",
                (podcast_id, ep.guid),
            ).fetchone()
            if cur is None:
                c.execute(
                    "INSERT INTO episodes (podcast_id, guid, title, pub_date, enclosure_url, "
                    "enclosure_type, length, duration, token, season, image_url) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (podcast_id, ep.guid, ep.title, ep.pub_date, ep.url, ep.mime,
                     ep.length, ep.duration, new_token(), ep.season, ep.image_url),
                )
                added += 1
            else:
                c.execute(
                    "UPDATE episodes SET title = ?, pub_date = ?, enclosure_url = ?, "
                    "season = ?, image_url = ?, "
                    "enclosure_type = ?, duration = CASE WHEN ? > 0 THEN ? ELSE duration END, "
                    "length = CASE WHEN cache_state = 'done' THEN length ELSE ? END "
                    "WHERE id = ?",
                    (ep.title, ep.pub_date, ep.url, ep.season, ep.image_url,
                     ep.mime, ep.duration, ep.duration,
                     ep.length, cur["id"]),
                )
                updated += 1
    return {"added": added, "updated": updated, "total": len(feed.episodes)}


def audio_format(mime: str, url: str) -> str:
    if mime in AUDIO_EXT:
        return AUDIO_EXT[mime]
    ext = url.split("?")[0].rsplit(".", 1)[-1].lower()
    return {"m4a": "x-m4a", "mp3": "mp3", "aac": "aac", "ogg": "ogg", "opus": "opus"}.get(ext, "mp3")
