"""porch: what the doorbell camera saw, matched to what the carriers say.

Home Assistant calls in when Protect's package camera detects a package. This
module looks at the snapshots with the local vision model, works out which
carrier it probably was, and later corrects itself from the carriers' own
delivery confirmations. Those confirmations also teach it when each carrier
usually comes.

The camera adds to the carrier data and never replaces it: it misses some
deliveries, so nothing here marks a package delivered.

Messages come in two forms. `message` may name items and is meant for one
phone. `speech` and everything in `public()` never name an item or a sender,
because speakers and wall screens are shared and packages can be presents.

Standard library only.
"""
import base64
import collections
import datetime as dt
import email.utils
import json
import math
import os
import re
import sqlite3
import threading
import time
import urllib.request
from zoneinfo import ZoneInfo

TZ = ZoneInfo(os.environ.get("TZ") or "America/New_York")
DATA_DIR = os.environ.get("DATA_DIR", "")
VISION_URL = os.environ.get("VISION_URL", "").rstrip("/")
VISION_MODEL = os.environ.get("VISION_MODEL", "qwen4-35b-a3b")
# Where Home Assistant puts the snapshots. Only fixed file names are fetched.
SNAPSHOT_URL = os.environ.get("SNAPSHOT_URL", "").rstrip("/")
PACKAGE_JPG, DOOR_JPG, PERSON_JPG = "porch/package.jpg", "porch/door.jpg", "doorbell/person.jpg"

NAMES = {"usps": "USPS", "fedex": "FedEx", "ups": "UPS", "amazon": "Amazon"}
MINUTE, HOUR, DAY = 60, 3600, 86400
MERGE = 3 * MINUTE        # one courier putting down several boxes
NEAR = 25 * MINUTE        # camera time against a carrier's stated delivery time
SLACK = 40 * MINUTE       # Amazon is read every 30 minutes, so "not yet" can be that old
PHOTO_DAYS, DROP_DAYS = 14, 400


def clock(ts):
    return f"{dt.datetime.fromtimestamp(ts, TZ):%-I:%M %p}"


def day_of(ts):
    return dt.datetime.fromtimestamp(ts, TZ).date()


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def listing(items, limit=4):
    items = list(dict.fromkeys(i for i in items if i))
    if len(items) > limit:
        items = items[:limit] + [f"{len(items) - limit} more"]
    return ", ".join(items[:-1]) + " and " + items[-1] if len(items) > 1 else "".join(items)


# ------------------------------------------------------------------ delivery times

def stated_time(p):
    """The minute a carrier says it delivered a package, or None."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d\d)\s*([ap])\.?m\.?\s*", p.get("window") or "", re.I)
    if p["status"] != "delivered" or not m or not p.get("eta"):
        return None
    hour = int(m[1]) % 12 + (12 if m[3].lower() == "p" else 0)
    return dt.datetime.combine(dt.date.fromisoformat(p["eta"]), dt.time(hour, int(m[2])), TZ).timestamp()


def spread(times):
    """Usual hours from past arrivals: '2–4 PM', or '' while there are too few."""
    minutes = sorted(t.hour * 60 + t.minute for t in (dt.datetime.fromtimestamp(x, TZ) for x in times))
    if len(minutes) < 4:
        return ""
    low = minutes[len(minutes) // 4] // 30 * 30
    high = -(-minutes[(3 * len(minutes)) // 4] // 30) * 30
    if high - low > 5 * 60:
        return ""  # too scattered to be worth saying
    if high == low:
        high += 30

    def part(m, suffix=True):
        h, mm = divmod(m, 60)
        text = f"{h % 12 or 12}" + (f":{mm:02d}" if mm else "")
        return text + (f" {'AM' if h % 24 < 12 else 'PM'}" if suffix else "")
    return f"{part(low, (low < 720) != (high < 720))}–{part(high)}"


# ------------------------------------------------------------------ which carrier

DUE = {"today": 1.0, "overdue": 0.5, "exception": 0.3, "likely_delivered": 0.1, "label": 0.02}


def likelihood(p, now):
    """How plausible it is that this package is the one that just arrived."""
    if p["direction"] != "inbound" or p["status"] == "unknown":
        return 0.0
    if p["status"] == "delivered":
        said = stated_time(p)
        return 20.0 if said and abs(said - now) <= NEAR else 0.0
    if p["status"] == "in_transit":
        tomorrow = (day_of(now) + dt.timedelta(days=1)).isoformat()
        return 0.15 if p["eta"] == tomorrow else 0.08 if not p["eta"] else 0.01
    return DUE.get(p["status"], 0.0)


def weigh(packages, arrivals, seen, now):
    """Probability per carrier for a drop-off at `now`.

    `arrivals`: carrier -> past arrival times. `seen`: carriers named by the
    vision model, carrier -> weight. UPS gets a higher floor than the others
    because its packages are often not in the mail at all."""
    here = dt.datetime.fromtimestamp(now, TZ)
    minute = here.hour * 60 + here.minute
    score = {}
    for c in NAMES:
        due = min(1.5, sum(likelihood(p, now) for p in packages if p["carrier"] == c and p["status"] != "delivered"))
        due += max((likelihood(p, now) for p in packages if p["carrier"] == c and p["status"] == "delivered"), default=0)
        times = [t.hour * 60 + t.minute for t in (dt.datetime.fromtimestamp(x, TZ) for x in arrivals.get(c, []))]
        fit = 0.5
        if len(times) >= 4:
            fit = 0.1 + sum(math.exp(-0.5 * ((minute - t) / 60) ** 2) for t in times) / len(times)
        score[c] = (due + (0.08 if c == "ups" else 0.03)) * fit * seen.get(c, 1.0)
    total = sum(score.values())
    return {c: s / total for c, s in score.items()}


def decide(packages, arrivals, seen, now):
    """-> {carrier, also, sure, expected, odds}. carrier is '' when nothing points to one."""
    odds = weigh(packages, arrivals, seen, now)
    first, second = sorted(odds, key=odds.get, reverse=True)[:2]
    known = {p["carrier"] for p in packages if likelihood(p, now) >= 0.05}
    out = {"carrier": first, "also": "", "sure": odds[first] >= 0.9 and (first in seen or bool(
        [p for p in packages if p["carrier"] == first and likelihood(p, now) >= 5])),
        "expected": first in known, "odds": {c: round(o, 3) for c, o in odds.items()}}
    if not known and not seen:
        out.update(carrier="", sure=False)
    elif odds[first] < 0.55:
        out["also"] = second
    return out


def carrier_words(guess):
    if not guess["carrier"]:
        return ""
    name = NAMES[guess["carrier"]]
    if guess["also"]:
        return f"{name} or {NAMES[guess['also']]}"
    return name if guess["sure"] else f"probably {name}"


# ------------------------------------------------------------------ vision

LOOK = """The first image looks straight down at a front porch. Door mats, plants, trees, pumpkins, wreaths and other \
decorations are not parcels.{door} Reply only with JSON:
{{"parcels": number of delivered parcels on the porch in the first image (boxes, padded or plastic mailers, bags left by a courier),
"carrier": "ups" | "fedex" | "usps" | "amazon" | "other" | "unknown",
"evidence": "the uniform, logo, vehicle or printed label that shows the carrier, or empty"}}
Name a carrier only if a uniform, logo, vehicle or printed label shows it; otherwise answer "unknown"."""
LOOK_DOOR = " The second image is the doorbell view of whoever is or was at the door."


def fetch(name, newer_than=None):
    """A snapshot Home Assistant saved, or None when missing or too old."""
    if not SNAPSHOT_URL:
        return None
    try:
        with urllib.request.urlopen(f"{SNAPSHOT_URL}/{name}", timeout=10) as r:
            saved = email.utils.parsedate_to_datetime(r.headers["Last-Modified"]).timestamp() \
                if r.headers.get("Last-Modified") else None
            if newer_than is not None and (saved is None or saved < newer_than):
                return None
            data = r.read(8_000_000)
            return data if data[:2] == b"\xff\xd8" else None
    except Exception:
        return None


def parse_look(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    got = json.loads(m[0]) if m else {}
    n = got.get("parcels")
    if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= 50:
        raise ValueError("no parcel count in the answer")
    carrier = str(got.get("carrier") or "").lower()
    evidence = " ".join(str(got.get("evidence") or "").split())[:120]
    return {"parcels": n, "carrier": carrier if carrier in NAMES and evidence else "", "evidence": evidence}


def look(images):
    """Parcels on the porch and the carrier, from 1-2 JPEGs; None when vision is unavailable."""
    if not VISION_URL or not images:
        return None
    content = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(i).decode()}}
               for i in images]
    content.append({"type": "text", "text": LOOK.format(door=LOOK_DOOR if len(images) > 1 else "")})
    body = {"model": VISION_MODEL, "temperature": 0, "max_tokens": 200,
            "chat_template_kwargs": {"enable_thinking": False}, "messages": [{"role": "user", "content": content}]}
    try:
        req = urllib.request.Request(f"{VISION_URL}/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return parse_look(json.load(r)["choices"][0]["message"]["content"])
    except Exception as e:
        print("vision failed:", str(e)[:160], flush=True)
        return None


# ------------------------------------------------------------------ store

SCHEMA = """
CREATE TABLE IF NOT EXISTS drops (id INTEGER PRIMARY KEY, at REAL NOT NULL, last REAL NOT NULL, guess TEXT NOT NULL,
  look TEXT, photo BLOB, confirmed TEXT NOT NULL DEFAULT '', packages TEXT NOT NULL DEFAULT '[]');
CREATE INDEX IF NOT EXISTS drops_at ON drops (at);
CREATE TABLE IF NOT EXISTS progress (id TEXT PRIMARY KEY, waiting REAL, delivered REAL, settled INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS arrivals (id TEXT PRIMARY KEY, carrier TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS notices (id INTEGER PRIMARY KEY, at REAL NOT NULL, kind TEXT NOT NULL, tag TEXT NOT NULL,
  title TEXT NOT NULL, message TEXT NOT NULL, quiet INTEGER NOT NULL DEFAULT 1, sent INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def pid(p):
    return f"{p['carrier']}:{p['number']}"


class Porch:
    """All porch state. `name(p)` turns a package into its private one-line name."""

    def __init__(self, path=None, name=None):
        self.name = name or (lambda p: p["note"] or p["sender"])
        self.path = path or (os.path.join(DATA_DIR, "porch.db") if DATA_DIR else ":memory:")
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=20)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        # A disk sync can take seconds on the cluster's storage, and a doorbell alert must not wait
        # for one. In WAL mode with NORMAL a write does not sync; flush() does, from the poll thread.
        # A node crash can lose the last few minutes, but cannot corrupt the file.
        for pragma in ("journal_mode=WAL", "synchronous=NORMAL", "wal_autocheckpoint=0"):
            self.db.execute(f"PRAGMA {pragma}")
        self.db.executescript(SCHEMA)

    # -- small helpers

    def q(self, sql, *args):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def get(self, key, default=None):
        rows = self.q("SELECT value FROM kv WHERE key=?", key)
        return json.loads(rows[0][0]) if rows else default

    def put(self, key, value):
        self.q("INSERT INTO kv VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, json.dumps(value))

    def arrivals(self):
        """Carrier -> arrival times, one per visit."""
        out, seen = collections.defaultdict(list), set()
        for r in self.q("SELECT carrier, at FROM arrivals ORDER BY at"):
            visit = (r["carrier"], int(r["at"] // (15 * MINUTE)))
            if visit not in seen:
                seen.add(visit)
                out[r["carrier"]].append(r["at"])
        return {c: t[-40:] for c, t in out.items()}

    def usual(self):
        return {c: s for c, s in ((c, spread(t)) for c, t in self.arrivals().items()) if s}

    def notice(self, now, kind, tag, title, message, quiet=True):
        self.q("INSERT INTO notices (at, kind, tag, title, message, quiet) VALUES (?,?,?,?,?,?)",
               now, kind, tag, title, message, int(quiet))

    def flush(self):
        """Copy the write-ahead log into the database, on its own connection so nothing waits."""
        if self.path == ":memory:":
            return
        db = sqlite3.connect(self.path, isolation_level=None, timeout=20)
        try:
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall()
            # The first write after a checkpoint syncs the new log. Take that wait here.
            db.execute("INSERT INTO kv VALUES ('flushed',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (json.dumps(int(time.time())),))
        finally:
            db.close()

    # -- the camera saw a package

    def drop_off(self, packages, now, visitor="", images=None):
        """Record a detection and say what it probably is. Repeats within MERGE join the first."""
        with self.lock:
            last = self.q("SELECT id, last FROM drops ORDER BY last DESC LIMIT 1")
            if last and 0 <= now - last[0]["last"] <= MERGE:
                self.q("UPDATE drops SET last=? WHERE id=?", now, last[0]["id"])
                return {"id": last[0]["id"], "merged": True, "notify": False, "announce": False}
            # Claim the visit before the slow part, so a second detection merges.
            self.q("INSERT INTO drops (at, last, guess) VALUES (?,?,?)", now, now, "{}")
            drop = self.q("SELECT max(id) FROM drops")[0][0]
        if images is None:
            package = fetch(PACKAGE_JPG, now - MINUTE)
            door = fetch(PERSON_JPG, now - 4 * MINUTE) or fetch(DOOR_JPG, now - MINUTE)
            images = [i for i in (package, door) if i] if package else []
        got = look(images)
        seen = {}
        if got and got["carrier"]:
            seen[got["carrier"]] = 12.0
        for c, word in (("ups", r"\bups\b"), ("fedex", r"\bfedex\b"), ("usps", r"\b(usps|mail carrier|postal)\b"),
                        ("amazon", r"\bamazon\b")):
            if re.search(word, visitor or "", re.I):
                seen[c] = max(seen.get(c, 1.0), 8.0)
        guess = decide(packages, self.arrivals(), seen, now)
        # Protect sometimes reports a package when somebody picks one up or walks by.
        doubtful = bool(got and got["parcels"] == 0 and not seen)
        guess["doubtful"] = doubtful
        self.q("UPDATE drops SET guess=?, look=?, photo=? WHERE id=?", json.dumps(guess),
               json.dumps(got) if got else None, images[0] if images else None, drop)
        if not doubtful:
            self.put("waiting", {"since": now, "parcels": got["parcels"] if got else None, "checked": now, "drop": drop})
        return {"id": drop, "tag": f"porch-{drop}", "merged": False, "notify": True, "announce": not doubtful,
                **self.words(packages, guess, got, now)}

    def words(self, packages, guess, got, now):
        if guess["doubtful"]:
            return {"title": "Package camera", "speech": "",
                    "message": "The camera reported a package, but none is visible. Someone may have picked one up."}
        who = carrier_words(guess)
        count = plural(got["parcels"], "package") if got and got["parcels"] > 1 else "Package"
        due = [p for p in packages if p["direction"] == "inbound" and p["status"] in ("today", "overdue")]
        just = [p for p in packages if p["status"] == "delivered" and likelihood(p, now) >= 5]
        parts = []
        if not who:
            parts.append("Nothing was listed for today, so this one is unexpected.")
        else:
            wanted = {guess["carrier"], guess["also"]}
            mine = [p for p in just if p["carrier"] in wanted] or [p for p in due if p["carrier"] in wanted]
            names = [self.name(p) for p in mine]
            unnamed = sum(not n for n in names)
            if any(names):
                parts.append(("" if just else "Could be " if len(mine) > 1 else "Likely ") + listing(names)
                             + (f", or {unnamed} with no name" if unnamed and not just else "") + ".")
            elif not mine and not guess["expected"]:
                parts.append(f"No {NAMES[guess['carrier']]} package was listed, so this one is unexpected.")
            rest = collections.Counter(p["carrier"] for p in due if p["carrier"] not in wanted)
            if rest:
                parts.append("Still due today: " + ", ".join(f"{n} {NAMES[c]}" for c, n in rest.most_common()) + ".")
        if got and got["carrier"] and got["evidence"]:
            parts.append(f"Seen: {got['evidence']}.")
        speech = f"{count if got and got['parcels'] > 1 else 'A package'} {'were' if got and got['parcels'] > 1 else 'was'} " \
                 "just delivered at the front door" + (f", {who}." if who else ".")
        return {"title": f"{count} at the door" + (f": {who}" if who else ""), "message": " ".join(parts), "speech": speech}

    # -- the carriers catch up

    def follow(self, packages, now):
        """After each poll: match confirmations to drop-offs, learn times, queue notices."""
        inbound = [p for p in packages if p["direction"] == "inbound"]
        first_run = self.get("started") is None
        if first_run:
            self.put("started", now)
        rows = {r["id"]: r for r in self.q("SELECT * FROM progress")}
        matched, unseen = collections.defaultdict(list), []
        for p in inbound:
            key, row = pid(p), rows.get(pid(p))
            if p["status"] != "delivered":
                self.q("INSERT INTO progress (id, waiting) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET waiting=excluded.waiting, "
                       "delivered=NULL, settled=0", key, now)
                continue
            said = stated_time(p)
            if said and said <= now:
                self.q("INSERT OR IGNORE INTO arrivals VALUES (?,?,?)", key, p["carrier"], said)
            if row is None or (row["delivered"] is None and row["waiting"] is None):
                # Already delivered when first listed. Useful only with a recent time: the one
                # the carrier states, or that of its own "delivered" email.
                when = said or (p["at"].timestamp() if p.get("source") != "amazon" else 0)
                live = not first_run and when > max(now - 6 * HOUR, self.get("started"))
                self.q("INSERT INTO progress (id, delivered, settled) VALUES (?,?,?) ON CONFLICT(id) DO NOTHING",
                       key, when or now, int(not live))
                row = {"waiting": None, "delivered": when, "settled": int(not live)}
            elif row["delivered"] is None:
                self.q("UPDATE progress SET delivered=? WHERE id=?", now, key)
                row = {"waiting": row["waiting"], "delivered": now, "settled": 0}
            if row["settled"]:
                continue
            low, high = (said - NEAR, said + NEAR) if said else \
                ((row["waiting"] or row["delivered"] - SLACK) - SLACK, row["delivered"])
            drop = self.match(p, low, high, said)
            if drop:
                matched[drop].append(p)
                self.q("UPDATE progress SET settled=1 WHERE id=?", key)
                if not said:
                    at = self.q("SELECT at FROM drops WHERE id=?", drop)[0]["at"]
                    self.q("INSERT OR IGNORE INTO arrivals VALUES (?,?,?)", key, p["carrier"], at)
            elif now >= (said + NEAR if said else row["delivered"] + 5 * MINUTE):
                self.q("UPDATE progress SET settled=1 WHERE id=?", key)
                # Only a delivery from the time the camera was being listened to, and from today.
                if low > self.get("started") and day_of(high) == day_of(now):
                    unseen.append((p, said))
        for drop, items in matched.items():
            self.confirm(drop, items, inbound, now)
        by_carrier = collections.defaultdict(list)
        for p, said in unseen:
            by_carrier[p["carrier"]].append((p, said))
        for c, items in by_carrier.items():
            self.missed(c, items, now)
        self.tidy({pid(p) for p in packages}, now)

    def match(self, p, low, high, said):
        """The drop-off that fits a delivery between two times: same carrier first, then nearest."""
        best = None
        for r in self.q("SELECT id, at, guess, confirmed FROM drops WHERE at BETWEEN ? AND ?", low, high):
            guess = json.loads(r["guess"])
            if r["confirmed"] and r["confirmed"] != p["carrier"]:
                continue
            agrees = r["confirmed"] == p["carrier"] or p["carrier"] in (guess.get("carrier"), guess.get("also"))
            # A detection the vision model saw nothing in, or read as another carrier, is a last resort.
            rank = (agrees, not guess.get("doubtful"), not guess.get("sure") or agrees, -abs(r["at"] - said) if said else r["at"])
            if guess.get("sure") and not agrees and not said:
                continue
            if best is None or rank > best[0]:
                best = (rank, r["id"])
        return best and best[1]

    def confirm(self, drop, items, inbound, now):
        r = self.q("SELECT * FROM drops WHERE id=?", drop)[0]
        guess, known = json.loads(r["guess"]), json.loads(r["packages"])
        carrier = items[0]["carrier"]
        numbers = known + [pid(p) for p in items if pid(p) not in known]
        self.q("UPDATE drops SET confirmed=?, packages=? WHERE id=?", carrier, json.dumps(numbers), drop)
        all_items = [p for p in inbound if pid(p) in numbers]
        names = listing(self.name(p) for p in all_items) or plural(len(all_items), "package")
        was = guess.get("carrier")
        fixed = f" Not {NAMES[was]}, as first guessed." if was and carrier not in (was, guess.get("also")) else ""
        self.notice(now, "confirmed", f"porch-{drop}", f"Delivered by {NAMES[carrier]}",
                    f"{names}, left at {clock(r['at'])}.{fixed}")

    def missed(self, carrier, items, now):
        names = listing(self.name(p) for p, _ in items) or plural(len(items), "package")
        said = next((s for _, s in items if s), None)
        when = f" at {clock(said)}" if said else ""
        if carrier == "usps":
            self.notice(now, "mailbox", f"unseen-{carrier}", "USPS delivery: check the mailbox",
                        f"{names}: marked delivered{when}, but the porch camera saw no package.")
        else:
            self.notice(now, "unseen", f"unseen-{carrier}", f"{NAMES[carrier]} delivery not seen",
                        f"{names}: marked delivered{when}, but the porch camera saw no package. "
                        "Check the other doors, and the camera if it isn't there.", quiet=False)

    def tidy(self, listed, now):
        self.q("UPDATE drops SET photo=NULL WHERE at < ?", now - PHOTO_DAYS * DAY)
        self.q("DELETE FROM drops WHERE at < ?", now - DROP_DAYS * DAY)
        self.q("DELETE FROM arrivals WHERE at < ?", now - DROP_DAYS * DAY)
        self.q("DELETE FROM notices WHERE at < ?", now - 30 * DAY)
        for r in self.q("SELECT id, coalesce(delivered, waiting) AS at FROM progress"):
            if r["id"] not in listed and r["at"] < now - 60 * DAY:
                self.q("DELETE FROM progress WHERE id=?", r["id"])

    # -- is it still there

    def check(self, reason, now, images=None):
        """Look at the porch again. Reasons: routine, dusk, rain, leaving."""
        waiting = self.get("waiting")
        if not waiting:
            return {"waiting": False, "clear": False, "notify": False}
        if images is None:
            package = fetch(PACKAGE_JPG, now - 2 * MINUTE)
            images = [package] if package else []
        got = look(images)
        if got and got["parcels"] == 0:
            self.q("DELETE FROM kv WHERE key='waiting'")
            self.put("cleared", now)
            return {"waiting": False, "clear": True, "notify": False}
        n = got["parcels"] if got else None
        told = waiting.get("told") or []
        again = reason in told and reason != "leaving"  # one dusk and one rain reminder per package
        self.put("waiting", {**waiting, "parcels": n or waiting["parcels"], "checked": now if got else waiting["checked"],
                             "told": sorted({*told, reason})})
        what = plural(n, "package") if n else "A package"
        verb = "are" if n and n > 1 else "is"
        maybe = "" if got else " (last time it was checked)"
        why = {"dusk": "It's getting dark.", "rain": "Rain is on the way.", "leaving": "Everyone has left the house."}.get(reason)
        since = clock(waiting["since"]) if day_of(waiting["since"]) == day_of(now) \
            else f"{dt.datetime.fromtimestamp(waiting['since'], TZ):%A}"
        return {"waiting": True, "clear": False, "notify": bool(why) and not again, "title": "Package still outside",
                "message": f"{what} {verb} on the porch since {since}{maybe}. {why or ''}".strip()}

    # -- notices for the phone

    def pending(self, now):
        return self.q("SELECT count(*) FROM notices WHERE sent=0 AND at > ?", now - 8 * HOUR)[0][0]

    def take(self, now, images=None):
        """Unsent notices, marked sent. The newest per tag wins; old ones are dropped."""
        with self.lock:
            rows = self.q("SELECT * FROM notices WHERE sent=0 AND at > ? ORDER BY id", now - 8 * HOUR)
            self.q("UPDATE notices SET sent=1 WHERE sent=0")
        latest = {}
        for r in rows:
            latest[r["tag"]] = r
        out = []
        for r in latest.values():
            n = {"tag": r["tag"], "title": r["title"], "message": r["message"], "quiet": bool(r["quiet"])}
            if r["kind"] in ("unseen", "mailbox"):
                package = images[0] if images else fetch(PACKAGE_JPG, now - 2 * MINUTE)
                got = look([package]) if package else None
                if got and got["parcels"]:
                    n["message"] += f" There {'is a package' if got['parcels'] == 1 else 'are packages'} on the porch now; it may be this one."
                    n["quiet"] = True
            out.append(n)
        return out

    def returns_digest(self, returns, now):
        """Saturday from 10:00: Amazon return windows closing in the next 8 days, once."""
        here = dt.datetime.fromtimestamp(now, TZ)
        stamp = here.date().isoformat()
        if here.weekday() != 5 or here.hour < 10 or self.get("returns_sent") == stamp:
            return
        self.put("returns_sent", stamp)
        soon = [r for r in returns if 0 <= (r["day"] - here.date()).days <= 8]
        if soon:
            text = "; ".join(f"{r['day']:%a %b %-d}: {r['name']}" for r in soon[:8])
            more = f"; and {len(soon) - 8} more" if len(soon) > 8 else ""
            self.notice(now, "returns", "amazon-returns", f"Amazon returns closing: {len(soon)}", text + more + ".")

    # -- views

    def public(self, now):
        """For shared screens: no item, no sender."""
        waiting = self.get("waiting")
        last = self.q("SELECT at, guess, confirmed FROM drops WHERE coalesce(json_extract(guess,'$.doubtful'),0)=0 "
                      "ORDER BY at DESC LIMIT 1")
        out = {"waiting": bool(waiting), "parcels": (waiting or {}).get("parcels"),
               "since": iso(waiting["since"]) if waiting else None, "last": None, "last_carrier": ""}
        if last:
            guess = json.loads(last[0]["guess"])
            out["last"] = iso(last[0]["at"])
            out["last_carrier"] = NAMES.get(last[0]["confirmed"]) or (carrier_words(guess) if guess.get("odds") else "")
        return out

    def seen_at(self):
        """Package id -> time of its matched drop-off."""
        return {n: r["at"] for r in self.q("SELECT at, packages FROM drops WHERE packages<>'[]'") for n in json.loads(r["packages"])}

    def recent(self, now, days=5):
        out = []
        for r in self.q("SELECT id, at, guess, look, confirmed, packages, photo IS NOT NULL AS pic FROM drops WHERE at > ? "
                        "ORDER BY at DESC", now - days * DAY):
            guess = json.loads(r["guess"])
            if guess.get("odds"):
                out.append({"id": r["id"], "at": iso(r["at"]), "guess": guess, "look": json.loads(r["look"]) if r["look"] else None,
                            "confirmed": r["confirmed"], "packages": json.loads(r["packages"]), "photo": bool(r["pic"])})
        return out

    def photo(self, drop):
        rows = self.q("SELECT photo FROM drops WHERE id=?", drop)
        return rows[0]["photo"] if rows else None


def iso(ts):
    return dt.datetime.fromtimestamp(ts, TZ).isoformat(timespec="seconds")
