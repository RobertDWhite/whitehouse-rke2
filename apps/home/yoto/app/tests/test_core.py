import os
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["PUBLIC_BASE_URL"] = "https://yoto.example"

from yoto_hub import db, feeds, sync  # noqa: E402

RSS = b"""<?xml version="1.0"?>
<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel>
<title>Test Cast</title><itunes:author>Someone</itunes:author>
<itunes:image href="https://img.example/a.png"/>
%s
</channel></rss>"""


def item(n: int) -> bytes:
    return (
        f"<item><title>Ep {n}</title><guid>g{n}</guid>"
        f"<pubDate>Mon, {n:02d} Jan 2024 10:00:00 +0000</pubDate>"
        f"<itunes:duration>{n}:30</itunes:duration>"
        f'<enclosure url="https://cdn.example/{n}.mp3?x=1" type="audio/mpeg" length="{n * 1000}"/></item>'
    ).encode()


def feed(n: int) -> bytes:
    return RSS % b"".join(item(i) for i in range(n, 0, -1))


def test_parse_duration():
    assert feeds.parse_duration("1:02:03") == 3723
    assert feeds.parse_duration("75") == 75
    assert feeds.parse_duration("12.5") == 12
    assert feeds.parse_duration("abc") == 0
    assert feeds.parse_duration(None) == 0


def test_parse_feed_and_volumes():
    f = feeds.parse_feed(feed(25))
    assert f.title == "Test Cast" and f.image_url == "https://img.example/a.png"
    assert len(f.episodes) == 25
    pid = db.execute("INSERT INTO podcasts (feed_url, volume_size, latest_size) VALUES ('u', 10, 5)")
    assert feeds.store_feed(pid, f)["added"] == 25
    p = db.row("SELECT * FROM podcasts WHERE id = ?", (pid,))
    vols = sync.plan(p, sync.episodes_for(pid))
    assert [v["idx"] for v in vols] == [0, 1, 2, 3]
    assert [len(v["episodes"]) for v in vols] == [5, 10, 10, 5]
    # volume 1 starts with the oldest episode; Latest is newest-first
    assert vols[1]["episodes"][0]["title"] == "Ep 1"
    assert vols[0]["episodes"][0]["title"] == "Ep 25"
    body = sync.card_body(p, vols[1])
    ch = body["content"]["chapters"][0]
    assert ch["tracks"][0]["type"] == "stream"
    assert ch["tracks"][0]["trackUrl"].startswith("https://yoto.example/m/")
    assert ch["tracks"][0]["trackUrl"].endswith(".mp3")
    assert ch["overlayLabel"] == "1" and ch["duration"] == 90
    assert "cardId" not in body
    assert sync.body_hash(body) == sync.body_hash(sync.card_body(p, vols[1], "abc12"))


def test_refetch_keeps_dropped_episodes_and_tokens():
    pid = db.execute("INSERT INTO podcasts (feed_url) VALUES ('u2')")
    feeds.store_feed(pid, feeds.parse_feed(feed(30)))
    tokens = {r["guid"]: r["token"] for r in db.rows("SELECT guid, token FROM episodes WHERE podcast_id = ?", (pid,))}
    # publisher trims the feed to the newest 20 and adds one
    trimmed = RSS % b"".join(item(i) for i in range(31, 11, -1))
    counts = feeds.store_feed(pid, feeds.parse_feed(trimmed))
    assert counts["added"] == 1
    eps = db.rows("SELECT guid, token FROM episodes WHERE podcast_id = ?", (pid,))
    assert len(eps) == 31
    assert all(tokens[e["guid"]] == e["token"] for e in eps if e["guid"] in tokens)
