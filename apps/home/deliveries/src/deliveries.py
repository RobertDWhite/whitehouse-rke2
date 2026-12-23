#!/usr/bin/env python3
"""deliveries: what USPS, FedEx, UPS and Amazon say is coming to the house.

Reads the carriers' own notification mail from Gmail (read-only OAuth), because
that is the only place all three publish a recipient's inbound packages.
Packages are rebuilt from the mailbox at start; only what the doorbell camera saw
and what was learned from it (porch.py) is kept on disk.

Amazon comes from Tally, which keeps a signed-in Amazon session and reads each
order's Track package page: status line, carrier and tracking number. A package
whose tracking number a carrier also reported is one package, labelled Amazon;
Amazon's own drivers (TBA numbers) appear only here.

Rules that keep it honest:
- One record per tracking number, never a count of today's emails.
- A USPS digest is accepted only if the packages parsed in each section match
  the count USPS printed there; otherwise it is reported as a problem.
- A package that disappears from the USPS digest is not "delivered". It is in
  transit, or "likely delivered" if it was due that day.
- A source that is silent or failing shows as such, never as zero packages.

Standard library only.
"""
import base64
import collections
import datetime as dt
import email.utils
import hmac
import html
import json
import os
import re
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

import porch

TZ = ZoneInfo(os.environ.get("TZ") or "America/New_York")
POLL_SECONDS = int(os.environ.get("POLL_SECONDS", "300"))
LOOKBACK_DAYS = int(os.environ.get("LOOKBACK_DAYS", "45"))
STALE_SECONDS = max(1800, POLL_SECONDS * 4)
# The Gmail label a filter files carrier mail under. Read together with the
# carrier senders, so a filter that misses a message never hides it.
GMAIL_LABEL = os.environ.get("GMAIL_LABEL", "")
SENDERS = {"usps.com": "usps", "usps.gov": "usps", "fedex.com": "fedex", "ups.com": "ups"}
MAIL_CARRIERS = ("usps", "fedex", "ups")
NAMES = {"usps": "USPS", "fedex": "FedEx", "ups": "UPS", "amazon": "Amazon"}
TRACK_URL = {
    "usps": "https://tools.usps.com/go/TrackConfirmAction?tLabels={}",
    "fedex": "https://www.fedex.com/fedextrack/?trknbr={}",
    "ups": "https://www.ups.com/track?tracknum={}",
    "amazon": "https://www.amazon.com/gp/your-account/order-details?orderID={}",
}
TALLY_URL = os.environ.get("TALLY_URL", "http://tally.tally.svc.cluster.local:8080").rstrip("/")
TALLY_TOKEN = os.environ.get("TALLY_TOKEN", "")
AMAZON_STALE = dt.timedelta(hours=2)
# Home Assistant sends this with every porch call.
PORCH_TOKEN = os.environ.get("PORCH_TOKEN", "")
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"

# Event statuses, as stated by a carrier in one email.
LABEL, TRANSIT, TODAY, DELIVERED, EXCEPTION = "label", "in_transit", "today", "delivered", "exception"
# Statuses worked out from the events.
LIKELY, OVERDUE, UNKNOWN = "likely_delivered", "overdue", "unknown"


def log(*args):
    print(dt.datetime.now(TZ).strftime("%F %T"), *args, flush=True)


# ------------------------------------------------------------------ mail parsing

def text_lines(markup):
    markup = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", "", markup)
    markup = re.sub(r"(?s)<!--.*?-->|<[^>]+>", "\n", markup)
    return [x for x in (" ".join(html.unescape(y).split()) for y in markup.split("\n")) if x]


def body(part, mime):
    data = (part.get("body") or {}).get("data")
    if part.get("mimeType") == mime and data:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
    for child in part.get("parts") or []:
        found = body(child, mime)
        if found:
            return found
    return ""


def event(carrier, number, status, at, **extra):
    return {"carrier": carrier, "number": number, "status": status, "at": at,
            "eta": None, "window": "", "sender": "", "recipient": "", "note": "", **extra}


def find_date(text):
    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", text)
    if not m:
        return None
    try:
        return dt.date(int(m[3]), int(m[1]), int(m[2])).isoformat()
    except ValueError:
        return None


def after(lines, label, offset=1):
    for i, line in enumerate(lines):
        if line.rstrip(":").casefold() == label.casefold() and i + offset < len(lines):
            return lines[i + offset]
    return ""


SECTIONS = {"expected today": "today", "expected 1-2 days": "soon",
            "awaiting from sender": "awaiting", "outbound": "outbound"}
USPS_NUMBER = re.compile(r"(?=.*\d{8})[A-Z0-9]{13,34}")


def parse_digest(subject, markup, at):
    """USPS Informed Delivery daily digest -> {date, mail, rows, errors}."""
    lines = text_lines(markup)
    digest = {"at": at, "date": at.date().isoformat(), "mail": None, "rows": [], "errors": []}
    m = re.search(r"\b(\d{1,2})/(\d{1,2})\b", subject)
    if m:
        # The subject has no year; take the one closest to when it was sent.
        near = []
        for year in (at.year - 1, at.year, at.year + 1):
            try:
                near.append(dt.date(year, int(m[1]), int(m[2])))
            except ValueError:
                pass
        if near:
            digest["date"] = min(near, key=lambda d: abs((d - at.date()).days)).isoformat()
    m = re.search(r'id="total-mailpieces"[^>]*>\s*(\d+)', markup)
    digest["mail"] = int(m[1]) if m else None
    m = re.search(r'id="total-packages"[^>]*>\s*(\d+)', markup)
    total = int(m[1]) if m else None

    upper = [x.upper() for x in lines]
    if "PACKAGES" not in upper:
        digest["errors"].append("no package section found")
        return digest
    section, sender, row, declared, seen = None, "", None, {}, collections.Counter()
    for line in lines[upper.index("PACKAGES") + 1:]:
        if line.casefold() in SECTIONS:
            section, sender, row = SECTIONS[line.casefold()], "", None
        elif section is None:
            continue
        elif line.startswith("Refer via"):
            break
        elif section not in declared and re.fullmatch(r"\d{1,3}", line):
            declared[section] = int(line)
        elif line == "FROM:":
            sender, row = "", None
        elif USPS_NUMBER.fullmatch(line):
            # Each number is printed twice (desktop and mobile layouts).
            if not row or row["number"] != line:
                row = {"number": line, "section": section, "sender": sender, "eta": None}
                digest["rows"].append(row)
                seen[section] += 1
        elif line.startswith("Estimated Delivery on"):
            m = re.search(r"([A-Z][a-z]{2})[a-z]* (\d{1,2})$", line)
            if m and row:
                base = dt.date.fromisoformat(digest["date"])
                try:
                    day = dt.datetime.strptime(f"{base.year} {m[1]} {m[2]}", "%Y %b %d").date()
                    if (base - day).days > 180:
                        day = day.replace(year=base.year + 1)
                    row["eta"] = day.isoformat()
                except ValueError:
                    pass
        elif row is None and line not in ("item(s)", "No packages are available to display."):
            sender = line
    for name in SECTIONS.values():
        if name not in declared:
            digest["errors"].append(f"section '{name}' is missing")
        elif declared[name] != seen[name]:
            digest["errors"].append(f"section '{name}' says {declared[name]} but {seen[name]} were read")
    inbound = sum(n for name, n in seen.items() if name != "outbound")
    if total is not None and total != inbound:
        digest["errors"].append(f"header says {total} inbound but {inbound} were read")
    return digest


def status_from(text):
    t = text.casefold()
    # Order matters: "could not be delivered" is not a delivery.
    if re.search(r"exception|delay|unable|attempt|missed|could not|couldn't|not delivered|held|on hold|action (needed|required)|"
                 r"return(ed|ing) to sender|reschedul", t):
        return EXCEPTION
    if re.search(r"out for delivery|arriving today|scheduled for delivery today|delivery today", t):
        return TODAY
    if re.search(r"\b(was|has been|been|item|package|shipment) delivered\b|delivery notification|^delivered\b", t):
        return DELIVERED
    if re.search(r"label (was |has been )?created|ship(ment)? notification|ready for ups|preparing", t):
        return LABEL
    if re.search(r"on (the|its|it's) way|in transit|scheduled|expected delivery|estimated|arriv|shipped|accepted|departed|tomorrow", t):
        return TRANSIT
    return None


LONG_DATE = r"([A-Z][a-z]{2,8})\.? (\d{1,2}), (\d{4})"
CLOCK = r"(\d{1,2}:\d{2}) ?([ap])\.?m\b\.?"


def long_date(m):
    """A LONG_DATE match -> ISO date, or None."""
    try:
        return dt.datetime.strptime(f"{m[1][:3]} {m[2]} {m[3]}", "%b %d %Y").date().isoformat() if m else None
    except ValueError:
        return None


def parse_usps_alert(subject, markup, at):
    """Per-package USPS mail (Informed Delivery's package tracking notifications).

    Seen: "USPS® Expected Delivery by Monday, December 28, 2026 arriving by 9:00pm <number>"."""
    subject = subject.replace("\u00a0", " ")
    m = re.search(r"\b(9\d{19,33}|[A-Z]{2}\d{9}US)\b", subject)
    said = re.sub(r"^\W*USPS\W*", "", subject.replace(m[1], "") if m else subject).strip()
    status = EXCEPTION if re.search(r"(?i)available for pick-?up|notice left", said) else status_from(said)
    if not m or not status:
        return None
    e = event("usps", m[1], status, at, eta=long_date(re.search(LONG_DATE, said)))
    times = [f"{t}{half.lower()}m" for t, half in re.findall(CLOCK, said, re.I)]
    if status == DELIVERED:
        e["note"] = re.sub(r"(?i)^(your )?(item|package)?\s*(was )?delivered\W*", "", said)
        # "... was delivered at the front door or porch at 4:49 pm on December 22, 2026 in ..."
        text = " ".join(text_lines(markup))
        when = re.search(rf"(?i:delivered)\b.{{0,120}}?\b(?:(?i:at {CLOCK}) on {LONG_DATE}|on {LONG_DATE},? (?i:at {CLOCK}))", text)
        if when:
            clock, half, *day = when.groups()[:5] if when[1] else (when[9], when[10], when[6], when[7], when[8])
            e["eta"] = long_date([None, *day])
            e["window"] = f"{clock}{half.lower()}m"
        e["eta"] = e["eta"] or at.date().isoformat()
        return e
    if len(times) == 2:
        e["window"] = f"{times[0]}–{times[1]}"
    elif times:
        e["window"] = f"by {times[0]}"
    if status == EXCEPTION:
        e["note"] = said
    elif status == TODAY:
        e["eta"] = e["eta"] or at.date().isoformat()
    return e


def parse_fedex(subject, markup, at):
    lines = text_lines(markup)
    number = after(lines, "Tracking ID")
    if not re.fullmatch(r"\d{10,34}", number):
        m = re.search(r"\b(\d{12,22})\b", subject)
        number = m[1] if m else ""
    if not number:
        return None
    status = status_from(subject)
    note = ""
    if status is None:
        status, note = TRANSIT, re.sub(r"\s*\d{10,}\s*", " ", subject).strip()
    elif status == EXCEPTION:
        note = re.sub(r"\s*\d{10,}\s*", " ", subject).strip()
    recipient = after(lines, "To")
    e = event("fedex", number, status, at, sender=after(lines, "From"), note=note,
              recipient=recipient.split()[0].title() if recipient else "")
    e["eta"] = find_date(after(lines, "Estimated delivery date"))
    for line in lines:
        m = re.fullmatch(r"Estimated between (.+?) and (.+)", line)
        if m:
            e["window"] = f"{m[1]}–{m[2]}"
    if status == TODAY:
        e["eta"] = e["eta"] or at.date().isoformat()
    if status == DELIVERED:
        e["eta"] = find_date(after(lines, "Delivered Date")) or at.date().isoformat()
        when = after(lines, "Delivered Date", 2)
        e["window"] = when if re.fullmatch(r"\d{1,2}:\d{2} ?[ap]m", when, re.I) else ""
        e["note"] = after(lines, "Delivery location").rstrip(".")
    return e


def ups_number_ok(number):
    """1Z check digit, so a random reference is never taken for a package."""
    if not re.fullmatch(r"1Z[0-9A-Z]{15}\d", number):
        return False
    digits = [int(c) if c.isdigit() else (ord(c) - 63) % 10 for c in number[2:17]]
    return (10 - (sum(digits[0::2]) + 2 * sum(digits[1::2])) % 10) % 10 == int(number[17])


def parse_ups(subject, markup, at):
    lines = text_lines(markup)
    text = " ".join(lines)
    number = next((n for n in re.findall(r"\b1Z[0-9A-Z]{16}\b", f"{subject} {text}") if ups_number_ok(n)), "")
    if not number:
        return None
    status = status_from(subject) or status_from(text[:400])
    note = subject if status in (None, EXCEPTION) else ""
    e = event("ups", number, status or TRANSIT, at, note=note.replace(number, "").strip(" ,-"))
    m = re.search(r"(?i)(?:scheduled|estimated|expected|arriving|delivered)[^/]{0,80}?(\d{1,2}/\d{1,2}/\d{4})", text)
    e["eta"] = find_date(m[1]) if m else None
    m = re.search(r"(?i)\b(\d{1,2}:\d{2} [AP]\.?M\.?)\s*(?:-|–|and|to)\s*(\d{1,2}:\d{2} [AP]\.?M\.?)", text)
    e["window"] = f"{m[1]}–{m[2]}".replace(".", "").lower() if m else ""
    e["sender"] = after(lines, "From") or after(lines, "Shipper") or after(lines, "Shipped from")
    if status in (TODAY, DELIVERED):
        e["eta"] = e["eta"] or at.date().isoformat()
    elif not e["eta"] and "tomorrow" in subject.casefold():
        e["eta"] = (at.date() + dt.timedelta(days=1)).isoformat()
    return e


NOT_TRACKING = re.compile(r"(?i)verif|passw|sign[- ]?in|security code|account|welcome|invoice|receipt|survey|"
                          r"offer|save |promo|enroll|confirm your|terms|privacy|manage your mail")


def parse_message(message):
    """Gmail message -> {carrier, at, digest|event|problem}; None if not a carrier's."""
    headers = {h["name"].casefold(): h["value"] for h in message["payload"].get("headers", [])}
    address = email.utils.parseaddr(headers.get("from", ""))[1].casefold()
    domain = address.rpartition("@")[2]
    carrier = next((c for d, c in SENDERS.items() if domain == d or domain.endswith("." + d)), None)
    if not carrier:
        return None
    subject = " ".join(headers.get("subject", "").split())
    at = dt.datetime.fromtimestamp(int(message["internalDate"]) / 1000, TZ)
    out = {"carrier": carrier, "at": at, "subject": subject}
    markup = body(message["payload"], "text/html")
    if not markup:
        markup = html.escape(body(message["payload"], "text/plain")).replace("\n", "<br>")
    if carrier == "usps" and "daily digest" in subject.casefold():
        out["digest"] = parse_digest(subject, markup, at)
        return out
    parsed = {"usps": parse_usps_alert, "fedex": parse_fedex, "ups": parse_ups}[carrier](subject, markup, at)
    if parsed:
        out["event"] = parsed
    elif not NOT_TRACKING.search(subject) and status_from(subject):
        # Looks like a delivery update we could not read: say so.
        out["problem"] = "a delivery email could not be read"
    return out


# ------------------------------------------------------------------ packages

def usps_from_digests(digests, now):
    """Follow each number through the daily digests, oldest to newest."""
    today = now.date().isoformat()
    history = collections.defaultdict(list)
    for d in sorted(digests, key=lambda d: d["at"]):
        for row in d["rows"]:
            history[row["number"]].append((d, row))
    newest = max(digests, key=lambda d: d["at"]) if digests else None
    out = []
    for number, seen in history.items():
        digest, row = seen[-1]
        listed = digest is newest
        due = digest["date"] if row["section"] == "today" else row["eta"]
        section = row["section"]
        if section == "today" or (listed and due == today):
            if digest["date"] == today or due == today:
                status = TODAY
            else:
                # Listed yesterday, next digest not out yet, or dropped off since.
                status = OVERDUE if listed else LIKELY
        elif section == "awaiting":
            # Still a label if listed; otherwise it was scanned and USPS shows
            # nothing until it has a delivery date.
            # USPS also drops labels that were never used after about a week.
            waited = (digest["at"].date() - seen[0][0]["at"].date()).days
            status = LABEL if listed else UNKNOWN if waited >= 6 else TRANSIT
        elif due and due < today:
            status = OVERDUE if listed else LIKELY
        else:
            status = TRANSIT
        out.append({
            **event("usps", number, status, digest["at"], eta=due,
                    sender=next((r["sender"] for _, r in reversed(seen) if r["sender"]), "")),
            "direction": "outbound" if section == "outbound" else "inbound",
            "first_seen": seen[0][0]["at"],
        })
    return out


def packages_from(parsed, now):
    today = now.date().isoformat()
    packages = {}
    for p in usps_from_digests([m["digest"] for m in parsed if m.get("digest")], now):
        packages[("usps", p["number"])] = p
    events = collections.defaultdict(list)
    for m in parsed:
        if m.get("event"):
            events[(m["carrier"], m["event"]["number"])].append(m["event"])
    for key, items in events.items():
        items.sort(key=lambda e: e["at"])
        # Late or repeated mail never un-delivers a package.
        last = next((e for e in reversed(items) if e["status"] == DELIVERED), items[-1])
        base = packages.get(key)
        if base and base["at"] > last["at"] and last["status"] != DELIVERED:
            continue
        p = {**last, "direction": base["direction"] if base else "inbound",
             "first_seen": min(items[0]["at"], base["first_seen"]) if base else items[0]["at"]}
        for field in ("eta", "sender", "recipient"):
            if not p[field]:
                p[field] = next((e[field] for e in reversed(items) if e[field]), base[field] if base else p[field])
        if p["status"] == TRANSIT and p["eta"] == today:
            p["status"] = TODAY
        elif p["status"] in (TRANSIT, TODAY, LABEL) and p["eta"] and p["eta"] < today:
            p["status"] = OVERDUE
        packages[key] = p
    result = []
    for p in packages.values():
        # Stop guessing about packages nobody has mentioned for two weeks.
        if p["status"] not in (DELIVERED, LIKELY, UNKNOWN) and now - p["at"] > dt.timedelta(days=14):
            p["status"] = UNKNOWN
        if "??" in p["sender"]:  # FedEx mails non-Latin names as question marks
            p["sender"] = ""
        p["url"] = TRACK_URL[p["carrier"]].format(p["number"])
        result.append(p)
    return sorted(result, key=lambda p: (p["eta"] or "9999", p["carrier"], p["number"]))


def sources_from(parsed, now):
    """Per carrier: when it last said something, and what is wrong with it."""
    out = {}
    for c in MAIL_CARRIERS:
        mine = [m for m in parsed if m["carrier"] == c and (m.get("digest") or m.get("event") or m.get("problem"))]
        last = max((m["at"] for m in mine), default=None)
        src = {"last": last, "ok": True, "message": "", "mail_today": None}
        bad = [m for m in mine if m.get("problem") and now - m["at"] < dt.timedelta(days=3)]
        if c == "usps":
            digests = sorted((m["digest"] for m in mine if m.get("digest")), key=lambda d: d["at"])
            if not digests:
                src.update(ok=False, message=f"No Informed Delivery digest in {LOOKBACK_DAYS} days")
            else:
                d = digests[-1]
                src["last"] = d["at"]
                if d["date"] == now.date().isoformat():
                    src["mail_today"] = d["mail"]
                if d["errors"]:
                    src.update(ok=False, message="Latest digest not fully read: " + "; ".join(d["errors"]))
                # Digests skip some holidays, so allow one missed day.
                elif now - d["at"] > dt.timedelta(hours=54):
                    src.update(ok=False, message=f"No digest since {d['at']:%a %b %-d}")
        elif last is None:
            src.update(ok=False, message=f"No {NAMES[c]} delivery email in {LOOKBACK_DAYS} days, "
                                         f"so {NAMES[c]} packages can't be seen")
        if bad and src["ok"]:
            src.update(ok=False, message=f"{len(bad)} recent delivery email(s) could not be read")
        out[c] = src
    return out


# ------------------------------------------------------------------ Amazon (via Tally)

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
AMAZON_GONE = re.compile(r"(?i)^(return|returned|returning|refund|cancel|order cancel)")
AMAZON_PROBLEM = re.compile(r"(?i)^(running late|delayed|delivery attempted|undeliverable|package (was )?(lost|damaged)|"
                            r"we're sorry|unable to deliver|package may be lost)")
AMAZON_LABEL = re.compile(r"(?i)^(not yet shipped|preparing for shipment|ordered)")


def amazon_day(text, seen):
    """First day named in an Amazon status line, read on date `seen`."""
    low = text.casefold()
    if re.search(r"\btoday\b", low):
        return seen
    if re.search(r"\btomorrow\b", low):
        return seen + dt.timedelta(days=1)
    if re.search(r"\byesterday\b", low):
        return seen - dt.timedelta(days=1)
    m = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? (\d{1,2})\b", low)
    if m:
        for year in (seen.year, seen.year + 1, seen.year - 1):
            try:
                day = dt.date(year, MONTHS[m[1]], int(m[2]))
            except ValueError:
                return None
            if abs((day - seen).days) < 200:
                return day
        return None
    for i, name in enumerate(WEEKDAYS):
        if re.search(rf"\b{name}\b", low):
            ahead = (i - seen.weekday()) % 7
            # "Delivered Saturday" is in the past, "Arriving Saturday" ahead.
            return seen - dt.timedelta(days=(seen.weekday() - i) % 7) if low.startswith("deliver") else seen + dt.timedelta(days=ahead)
    return None


def amazon_status(text, seen, today):
    """Amazon's status line -> (status, eta or delivery date, window); None when not coming."""
    line = " ".join(text.split())
    low = line.casefold()
    if AMAZON_GONE.match(line):
        return None
    day = amazon_day(line, seen)
    window = ""
    m = re.search(r"(?i)\b(by \d{1,2}(?::\d\d)? ?[ap]\.?m\.?|\d{1,2}(?::\d\d)? ?[ap]\.?m\.? ?[-–] ?\d{1,2}(?::\d\d)? ?[ap]\.?m\.?)", line)
    if m:
        window = m[1]
    if low.startswith("deliver") and not low.startswith("delivery"):
        return DELIVERED, day, ""
    if AMAZON_PROBLEM.match(line):
        return EXCEPTION, day, ""
    if low.startswith("out for delivery"):
        status, day = TODAY, (day or seen)
    elif AMAZON_LABEL.match(line):
        return LABEL, day, ""
    elif low.startswith(("arriving", "now arriving", "now expected", "expected", "shipped", "on the way", "in transit")):
        status = TRANSIT
    else:
        return UNKNOWN, day, ""
    if day == today and status == TRANSIT:
        status = TODAY
    if status in (TRANSIT, TODAY) and day and day < today:
        status = OVERDUE
    return status, day, window


def carrier_of(text, number):
    """Our carrier code for Amazon's carrier name and tracking number."""
    name, n = (text or "").casefold(), number.upper()
    if n.startswith("1Z") or "ups" in name.split():
        return "ups"
    if "usps" in name or "postal" in name:
        return "usps"
    if "fedex" in name:
        return "fedex"
    if n.startswith("TBA") or "amazon" in name or not n:
        return "amazon"
    return None  # another carrier (OnTrac, LaserShip, ...): shown under Amazon


def short_title(title):
    t = " ".join(title.split())
    for sep in (" - ", " – ", " | ", ", ", " (", " ["):
        i = t.find(sep)
        if i >= 18:
            t = t[:i]
    return t if len(t) <= 48 else t[:47].rstrip() + "…"


def amazon_packages(feed, now):
    """Tally's shipment list -> package records, one per tracking number."""
    today = now.date()
    out = {}
    for s in feed.get("shipments") or []:
        seen_at = dt.datetime.fromisoformat(s["checked_at"].replace("Z", "+00:00")).astimezone(TZ)
        first = dt.datetime.fromisoformat(s["first_seen"].replace("Z", "+00:00")).astimezone(TZ)
        got = amazon_status(s.get("status_text") or "", seen_at.date(), today)
        if got is None:
            continue
        status, day, window = got
        when = seen_at
        if status == DELIVERED and day and day < seen_at.date():
            when = dt.datetime.combine(day, dt.time(12), TZ)  # delivered on that day, not when read
        elif status == DELIVERED and s.get("status_text", "").strip().casefold() == "delivered":
            when = first  # no date given: don't claim it arrived when it was read
        number = re.sub(r"[^A-Z0-9]", "", (s.get("tracking") or "").upper())
        carrier = carrier_of(s.get("carrier"), number)
        via = "" if carrier else s.get("carrier") or ""
        carrier = carrier or "amazon"
        items = [short_title(t) for t in s.get("items") or [] if t]
        p = event(carrier, number or s["order_id"], status, when,
                  eta=day.isoformat() if day else None, window=window, sender="Amazon",
                  note=(", ".join(items[:2]) + (f" +{len(items) - 2}" if len(items) > 2 else "")) or "",
                  direction="inbound", first_seen=first, source="amazon", order=s["order_id"],
                  amazon_text=s.get("status_text") or "")
        if via:
            p["note"] = (p["note"] + " · " if p["note"] else "") + f"with {via}"
        p["url"] = TRACK_URL["amazon"].format(s["order_id"]) if carrier == "amazon" or not number \
            else TRACK_URL[carrier].format(number)
        key = (p["carrier"], p["number"])
        if key in out and out[key]["at"] >= p["at"]:
            continue
        out[key] = p
    return list(out.values())


def amazon_returns(feed, now):
    """Amazon return windows still open, soonest first."""
    out = []
    for r in feed.get("returns") or []:
        day = dt.date.fromisoformat(r["return_by"])
        items = [short_title(t) for t in r.get("items") or [] if t]
        if day >= now.date() and items:
            out.append({"day": day, "order": r["order_id"], "url": TRACK_URL["amazon"].format(r["order_id"]),
                        "name": items[0] + (f" +{len(items) - 1}" if len(items) > 1 else "")})
    return sorted(out, key=lambda r: (r["day"], r["name"]))


def same_number(a, b):
    if a == b:
        return True
    # USPS numbers are sometimes quoted with a routing prefix (420 + ZIP).
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 20 and long_.endswith(short)


RANK = {DELIVERED: 6, EXCEPTION: 5, TODAY: 4, OVERDUE: 3, TRANSIT: 2, LABEL: 1, LIKELY: 1, UNKNOWN: 0}


def merge_amazon(packages, amazon, now):
    """Label carrier packages Amazon also lists; add the ones only Amazon knows."""
    extra = []
    for a in amazon:
        match = next((p for p in packages if p["carrier"] != "amazon" and p.get("source") != "amazon"
                      and same_number(p["number"], a["number"])), None)
        if not match:
            extra.append(a)
            continue
        match["sender"] = "Amazon"
        match["note"] = a["note"] or match["note"]
        match["order"] = a["order"]
        # The carrier's own word wins, unless Amazon knows something newer and
        # more definite (delivered, a problem, a date the carrier didn't give).
        carrier_settled = match["status"] in (DELIVERED, EXCEPTION, TODAY) and match["at"] >= a["at"]
        if a["status"] == DELIVERED and match["status"] != DELIVERED:
            match.update(status=DELIVERED, at=a["at"], eta=a["eta"] or match["eta"], window="")
        elif not carrier_settled and RANK[a["status"]] > RANK.get(match["status"], 0) and a["status"] != UNKNOWN:
            match.update(status=a["status"], eta=a["eta"] or match["eta"], window=a["window"] or match["window"])
        elif not match["eta"] and a["eta"]:
            match["eta"] = a["eta"]
    return sorted(packages + extra, key=lambda p: (p["eta"] or "9999", p["carrier"], p["number"]))


def amazon_source(feed, error, now):
    last = feed.get("last_ok") if feed else None
    last = dt.datetime.fromisoformat(last.replace("Z", "+00:00")).astimezone(TZ) if last else None
    src = {"last": last, "ok": True, "message": "", "mail_today": None}
    if not TALLY_TOKEN:
        src.update(ok=False, message="not set up (no Tally token)")
    elif error:
        src.update(ok=False, message=f"Tally is not answering: {error}")
    elif not feed.get("connected"):
        src.update(ok=False, message="Amazon is not connected in Tally; sign in to Amazon in the Tally app")
    elif feed.get("error") and (last is None or now - last > AMAZON_STALE):
        msg = feed["error"]
        if "signed" in msg.casefold() and "out" in msg.casefold():
            msg = "Amazon signed Tally out; sign in to Amazon again in the Tally app"
        src.update(ok=False, message=msg)
    elif last is None or now - last > AMAZON_STALE:
        src.update(ok=False, message="Amazon orders have not been read " + (f"since {last:%a %-I:%M %p}" if last else "yet"))
    return src


class Tally:
    """Amazon shipments from Tally; keeps the last good answer."""
    def __init__(self):
        self.feed, self.error = None, ""

    def poll(self):
        if not TALLY_TOKEN:
            return
        try:
            req = urllib.request.Request(f"{TALLY_URL}/api/v1/amazon/shipments",
                                         headers={"Authorization": f"Bearer {TALLY_TOKEN}"})
            with urllib.request.urlopen(req, timeout=20) as r:
                self.feed, self.error = json.load(r), ""
        except Exception as e:  # keep the last good list; report the failure
            self.error = str(e)[:160]


# ------------------------------------------------------------------ Gmail

def mail_query():
    terms = ["from:" + d for d in SENDERS]
    if GMAIL_LABEL:
        terms.insert(0, "label:" + re.sub(r"[\s/]+", "-", GMAIL_LABEL.strip()))
    return f"newer_than:{LOOKBACK_DAYS}d {{{' '.join(terms)}}}"


class Mailbox:
    def __init__(self):
        self.token, self.expires, self.cache = "", 0.0, {}

    def request(self, url, data=None, headers=None):
        for attempt in range(4):
            try:
                req = urllib.request.Request(url, data=data, headers=headers or {})
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                detail = e.read()[:200].decode(errors="replace")
                if e.code in (403, 429, 500, 502, 503) and attempt < 3 and "insufficient" not in detail.casefold():
                    time.sleep(2 ** attempt * 2)
                    continue
                raise RuntimeError(f"Google returned {e.code}: {detail}") from None
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt == 3:
                    raise RuntimeError(f"Google is unreachable: {e}") from None
                time.sleep(2 ** attempt)

    def get(self, path, **params):
        if time.time() > self.expires - 120:
            data = self.request("https://oauth2.googleapis.com/token", urllib.parse.urlencode({
                "client_id": os.environ["GOOGLE_CLIENT_ID"], "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
                "refresh_token": os.environ["GOOGLE_REFRESH_TOKEN"], "grant_type": "refresh_token"}).encode())
            self.token, self.expires = data["access_token"], time.time() + int(data.get("expires_in", 3600))
        return self.request(f"{GMAIL}/{path}?{urllib.parse.urlencode(params)}",
                            headers={"Authorization": f"Bearer {self.token}"})

    def poll(self):
        query = mail_query()
        ids, page = [], {}
        while True:
            data = self.get("messages", q=query, maxResults=500, **page)
            ids += [m["id"] for m in data.get("messages") or []]
            if not data.get("nextPageToken"):
                break
            page = {"pageToken": data["nextPageToken"]}
        # Messages never change, so each one is fetched and parsed once.
        self.cache = {i: self.cache[i] for i in ids if i in self.cache}
        for i in ids:
            if i not in self.cache:
                message = self.get(f"messages/{i}", format="full")
                try:
                    self.cache[i] = parse_message(message)
                except Exception:
                    log("could not parse message", i, traceback.format_exc())
                    self.cache[i] = self.unreadable(message)
        return [m for m in self.cache.values() if m]

    @staticmethod
    def unreadable(message):
        headers = {h["name"].casefold(): h["value"] for h in message["payload"].get("headers", [])}
        domain = email.utils.parseaddr(headers.get("from", ""))[1].casefold().rpartition("@")[2]
        carrier = next((c for d, c in SENDERS.items() if domain == d or domain.endswith("." + d)), None)
        return carrier and {"carrier": carrier, "problem": "a delivery email could not be read",
                            "at": dt.datetime.fromtimestamp(int(message["internalDate"]) / 1000, TZ)}


# ------------------------------------------------------------------ output

def snapshot(parsed, updated, error, now, amazon=None):
    packages = packages_from(parsed, now) if parsed is not None else []
    sources = sources_from(parsed, now) if parsed is not None else {}
    if amazon is not None:
        feed, amazon_error = amazon
        if feed is not None or amazon_error or not TALLY_TOKEN:
            sources["amazon"] = amazon_source(feed or {}, amazon_error, now)
        if feed and parsed is not None:
            packages = merge_amazon(packages, amazon_packages(feed, now), now)
    fresh = updated is not None and (now - updated).total_seconds() < STALE_SECONDS
    problems = [f"{NAMES[c]}: {s['message']}" for c, s in sources.items() if not s["ok"]]
    if not fresh:
        problems.insert(0, "Gmail has not been read recently" + (f": {error}" if error else ""))
    return {"updated": updated, "fresh": fresh, "problems": problems, "sources": sources, "packages": packages}


def to_json(value):
    return json.dumps(value, default=lambda o: o.isoformat(timespec="seconds"), ensure_ascii=False).encode()


def day_name(iso, now):
    if not iso:
        return ""
    d = dt.date.fromisoformat(iso)
    delta = (d - now.date()).days
    return {0: "Today", 1: "Tomorrow", -1: "Yesterday"}.get(delta) or f"{d:%a %b %-d}"


STYLE = """
:root{--bg:#f4f5f2;--card:#fff;--ink:#1d2420;--dim:#5d6761;--line:#dde1db;--go:#17663f;--warn:#8a4b00;--warnbg:#fff1dc}
@media(prefers-color-scheme:dark){:root{--bg:#131714;--card:#1c211e;--ink:#e8ece9;--dim:#9ba69f;--line:#2e3631;
--go:#74cf9e;--warn:#f3bd74;--warnbg:#33260f}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.45 system-ui,sans-serif}
main{max-width:44rem;margin:0 auto;padding:1.5rem 1rem 3rem}h1{font-size:1.75rem;line-height:1.2;margin:0 0 .25rem;text-wrap:balance}
h2{font-size:1rem;margin:1.75rem 0 .5rem}h2 span{color:var(--dim);font-weight:400}p{margin:0}.dim{color:var(--dim);font-size:.875rem}
.warn{background:var(--warnbg);color:var(--warn);border-radius:.5rem;padding:.7rem .9rem;margin-top:1rem;overflow-wrap:anywhere}
ul{list-style:none;margin:0;padding:0;background:var(--card);border:1px solid var(--line);border-radius:.6rem}
li{display:flex;gap:1rem;justify-content:space-between;padding:.75rem .9rem;border-top:1px solid var(--line)}li:first-child{border-top:0}
li>div{min-width:0}.when{text-align:right;flex:none;max-width:45%}.today .when b{color:var(--go)}b{font-weight:600}
a{color:inherit;text-underline-offset:.15em}.num{font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.porch{border-left:.25rem solid var(--go);padding:.2rem 0 .2rem .8rem;margin-top:1rem;font-weight:600}
details{margin-top:1.75rem}summary{cursor:pointer;font-weight:600;margin-bottom:.5rem}footer{margin-top:2rem}footer p{margin:.2rem 0}
"""


def sender_name(p):
    if p["sender"] == "Amazon" and p["note"]:
        item = p["note"].split(" · ")[0]
        return item if p["carrier"] == "amazon" else "Amazon: " + item
    who = p["sender"].replace(" . ", ".")
    return who.title() if who.isupper() and len(who) > 4 else who


def shared_name(p):
    """For speakers and wall screens: never what is inside an Amazon package."""
    return "Amazon package" if p["sender"] == "Amazon" else sender_name(p)


def summary(snap, now, door=None):
    """Small fixed-shape view for Home Assistant: counts plus a few short lines.

    Home Assistant shows these on shared screens, so Amazon items are not named.

    Counts are null when the mailbox has not been read recently, so a dashboard
    shows "unknown" instead of a reassuring zero."""
    today = now.date().isoformat()
    inbound = [p for p in snap["packages"] if p["direction"] == "inbound"]

    def of(*statuses):
        return [p for p in inbound if p["status"] in statuses]

    def line(p, when=True):
        name = shared_name(p)
        parts = [name] if p["carrier"] == "amazon" and name else [NAMES[p["carrier"]], name or "sender not given"]
        if when:
            parts.append(day_name(p["eta"], now) or "no date yet")
        elif p["window"]:
            parts.append(p["window"])
        elif usual.get(p["carrier"]):
            parts.append("usually " + usual[p["carrier"]])
        return " · ".join(parts)

    usual = door.usual() if door else {}
    fresh = snap["fresh"]
    due = of(TODAY)
    coming = of(TRANSIT)
    delivered = [p for p in of(DELIVERED) if p["at"].date().isoformat() == today]
    counts = {
        "today": len(due), "coming": len(coming), "overdue": len(of(OVERDUE)),
        "attention": len(of(EXCEPTION)), "label": len(of(LABEL)), "delivered_today": len(delivered),
        "mail_today": (snap["sources"].get("usps") or {}).get("mail_today"),
    }
    if not fresh:
        counts = dict.fromkeys(counts)
    return {
        "updated": snap["updated"], "fresh": fresh, "problems": snap["problems"], **counts,
        "today_list": [line(p, when=False) for p in due][:10] if fresh else [],
        "coming_list": [line(p) for p in coming if p["eta"]][:10] if fresh else [],
        "attention_list": [line(p) for p in of(EXCEPTION, OVERDUE)][:10] if fresh else [],
        "porch": door.public(now.timestamp()) if door else None,
        "usual": {NAMES[c]: hours for c, hours in usual.items()},
        "notices": door.pending(now.timestamp()) if door else 0,
    }


def camera_words(drop):
    """What the page says about one drop-off."""
    if drop["confirmed"]:
        return NAMES[drop["confirmed"]], "confirmed by the carrier"
    guess = drop["guess"]
    if guess["doubtful"]:
        return "No package visible", "the camera reported one"
    who = porch.carrier_words(guess)
    return (who[0].upper() + who[1:] if who else "Unexpected package"), "" if guess["expected"] else "nothing was listed for it"


def render(snap, now, door=None, returns=()):
    esc = html.escape
    ts = now.timestamp()
    usual = door.usual() if door else {}
    seen = door.seen_at() if door else {}
    packages = {porch.pid(p): p for p in snap["packages"]}
    inbound = [p for p in snap["packages"] if p["direction"] == "inbound"]
    recent = (now.date() - dt.timedelta(days=5)).isoformat()

    def of(*statuses):
        return [p for p in inbound if p["status"] in statuses]

    def item(p):
        who = sender_name(p) or "Sender not given"
        day = day_name(p["eta"], now)
        top, sub = {
            TODAY: ("Today", p["window"] or (f"usually {usual[p['carrier']]}" if p["carrier"] in usual else "")),
            DELIVERED: (f"Delivered {day}", p["window"]),
            LIKELY: ("Probably delivered", f"was due {day}; USPS stopped listing it"),
            OVERDUE: (f"Was due {day}", "no delivery confirmation yet"),
            EXCEPTION: ("Needs attention", day),
            LABEL: (day or "Not shipped yet", ""),
            UNKNOWN: ("No news", f"since {day_name(p['at'].date().isoformat(), now)}"),
        }.get(p["status"], (day or "No date yet", p["window"]))
        facts = [f'<a class="num" href="{esc(p["url"])}" rel="noreferrer">{NAMES[p["carrier"]]} {esc(p["number"])}</a>']
        if p["recipient"]:
            facts.append("for " + esc(p["recipient"]))
        if p["note"]:
            facts.append(esc(p["note"]))
        if porch.pid(p) in seen:
            facts.append(f"camera saw it at {porch.clock(seen[porch.pid(p)])}")
        return (f'<li><div><b>{esc(who)}</b><p class="dim">{" · ".join(facts)}</p></div>'
                f'<div class="when"><b>{esc(top)}</b><p class="dim">{esc(sub)}</p></div></li>')

    def group(title, items, cls=""):
        if not items:
            return ""
        return f'<h2>{title} <span>{len(items)}</span></h2><ul class="{cls}">{"".join(map(item, items))}</ul>'

    today = of(TODAY)
    n = len(today)
    headline = f"{n} package{'' if n == 1 else 's'} due today" if n else "Nothing listed for today"
    if not snap["fresh"]:
        headline = "Delivery information is out of date"
    mail = (snap["sources"].get("usps") or {}).get("mail_today")
    sub = f"USPS is also bringing {mail} piece{'' if mail == 1 else 's'} of mail." if mail else ""
    parts = [f"<h1>{headline}</h1>", f'<p class="dim">{sub}</p>' if sub else ""]
    parts += [f'<p class="warn">{esc(x)}</p>' for x in snap["problems"]]
    if door:
        w = door.public(ts)
        if w["waiting"]:
            n = w["parcels"] or 1
            parts.append(f'<p class="porch">{porch.plural(n, "package")} on the porch since '
                         f'{day_name(w["since"][:10], now)} {dt.datetime.fromisoformat(w["since"]):%-I:%M %p}</p>')
    transit = of(TRANSIT)
    parts += [
        group("Needs attention", of(EXCEPTION)),
        group("Today", today, "today"),
        group("Past due, not confirmed", of(OVERDUE)),
        group("Coming up", [p for p in transit if p["eta"]]),
        group("On the way, no date yet", [p for p in transit if not p["eta"]]),
        group("Label created, not shipped yet", of(LABEL)),
        group("Last 5 days", [p for p in reversed(of(DELIVERED, LIKELY)) if (p["eta"] or "") >= recent]),
    ]
    drops = door.recent(ts) if door else []
    if drops:
        rows = []
        for d in drops:
            who, sub = camera_words(d)
            at = dt.datetime.fromisoformat(d["at"])
            names = porch.listing(sender_name(packages[i]) for i in d["packages"] if i in packages)
            facts = [x for x in (esc(names), esc(sub), f'<a href="/porch/{d["id"]}.jpg">photo</a>' if d["photo"] else "") if x]
            rows.append(f'<li><div><b>{esc(who)}</b><p class="dim">{" · ".join(facts)}</p></div><div class="when">'
                        f'<b>{day_name(d["at"][:10], now)}</b><p class="dim">{at:%-I:%M %p}</p></div></li>')
        parts.append(f'<h2>Seen by the doorbell <span>{len(rows)}</span></h2><ul>{"".join(rows)}</ul>')
    closing = [r for r in returns if (r["day"] - now.date()).days <= 8]
    if closing:
        rows = "".join(f'<li><div><a href="{esc(r["url"])}" rel="noreferrer">{esc(r["name"])}</a></div>'
                       f'<div class="when">{day_name(r["day"].isoformat(), now)}</div></li>' for r in closing)
        parts.append(f"<details><summary>Amazon returns closing soon ({len(closing)})</summary><ul>{rows}</ul></details>")
    quiet = [p for p in of(UNKNOWN) if now - p["at"] < dt.timedelta(days=21)]
    if quiet:
        parts.append(f'<details><summary>No recent news ({len(quiet)})</summary><ul>{"".join(map(item, quiet))}</ul></details>')
    out = [p for p in snap["packages"] if p["direction"] == "outbound" and p["status"] in (TODAY, TRANSIT, OVERDUE)]
    if out:
        parts.append(f'<details><summary>Packages you sent ({len(out)})</summary><ul>{"".join(map(item, out))}</ul></details>')
    foot = []
    for c, s in snap["sources"].items():
        last = f"{day_name(s['last'].date().isoformat(), now)} {s['last']:%-I:%M %p}" if s["last"] else "never"
        foot.append(f"<p>{NAMES[c]}: last update {last}" + (f", usually comes {usual[c]}" if c in usual else "") + "</p>")
    if snap["updated"]:
        foot.append(f"<p>Mailbox checked {snap['updated']:%-I:%M %p}</p>")
    parts.append(f'<footer class="dim">{"".join(foot)}</footer>')
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,'
            'initial-scale=1"><meta http-equiv="refresh" content="300"><title>Deliveries</title>'
            f'<style>{STYLE}</style></head><body><main>{"".join(parts)}</main></body></html>').encode()


class State:
    parsed, updated, error = None, None, "starting"
    tally = Tally()
    door = None  # porch.Porch, opened at start

    @classmethod
    def snap(cls, now):
        return snapshot(cls.parsed, cls.updated, cls.error, now, (cls.tally.feed, cls.tally.error))


def poll_forever():
    box = Mailbox()
    while True:
        State.tally.poll()
        try:
            parsed = box.poll()
            State.parsed, State.updated, State.error = parsed, dt.datetime.now(TZ), ""
            snap = State.snap(State.updated)
            try:
                now = State.updated.timestamp()
                State.door.follow(snap["packages"], now)
                State.door.returns_digest(amazon_returns(State.tally.feed or {}, State.updated), now)
                State.door.flush()
            except Exception:  # the camera side must never stop the tracking
                log("porch update failed:", traceback.format_exc())
            counts = collections.Counter(p["status"] for p in snap["packages"] if p["direction"] == "inbound")
            log(f"{len(parsed)} messages, inbound {dict(counts)}, problems {snap['problems']}")
        except Exception as e:
            State.error = str(e)[:200]
            log("poll failed:", State.error)
        time.sleep(POLL_SECONDS)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        now = dt.datetime.now(TZ)
        path = self.path.split("?")[0]
        if path == "/healthz":
            return self.reply(200, b"ok", "text/plain")
        photo = re.fullmatch(r"/porch/(\d{1,9})\.jpg", path)
        if photo:
            data = State.door.photo(int(photo[1]))
            return self.reply(200, data, "image/jpeg") if data else self.reply(404, b"no photo", "text/plain")
        snap = State.snap(now)
        if path == "/api/packages":
            seen = State.door.seen_at()
            for p in snap["packages"]:
                at = seen.get(porch.pid(p))
                p["camera_at"] = porch.iso(at) if at else None
            return self.reply(200, to_json({**snap, "drops": State.door.recent(now.timestamp())}), "application/json")
        if path == "/api/summary":
            return self.reply(200, to_json(summary(snap, now, State.door)), "application/json")
        if path == "/":
            returns = amazon_returns(State.tally.feed or {}, now)
            return self.reply(200, render(snap, now, State.door, returns), "text/html; charset=utf-8")
        self.reply(404, b"not found", "text/plain")

    def do_POST(self):
        """Home Assistant's porch calls. Answers can name items, so they need the token."""
        given = self.headers.get("Authorization", "")
        if not PORCH_TOKEN or not hmac.compare_digest(given.encode(), f"Bearer {PORCH_TOKEN}".encode()):
            return self.reply(401, b"unauthorized", "text/plain")
        size = int(self.headers.get("Content-Length") or 0)
        if size > 10_000:
            return self.reply(413, b"too large", "text/plain")
        try:
            body = json.loads(self.rfile.read(size) or b"{}")
            assert isinstance(body, dict)
        except (ValueError, AssertionError):
            return self.reply(400, b"bad json", "text/plain")
        now = dt.datetime.now(TZ)
        if self.path == "/api/porch/drop":
            out = State.door.drop_off(State.snap(now)["packages"], now.timestamp(), str(body.get("visitor") or "")[:300])
            log("drop-off", {k: out.get(k) for k in ("id", "merged", "announce")})
        elif self.path == "/api/porch/check":
            out = State.door.check(str(body.get("reason") or "routine"), now.timestamp())
        elif self.path == "/api/porch/notices":
            out = {"notices": State.door.take(now.timestamp())}
        else:
            return self.reply(404, b"not found", "text/plain")
        self.reply(200, to_json(out), "application/json")

    def reply(self, code, data, kind):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    State.door = porch.Porch(name=sender_name)
    threading.Thread(target=poll_forever, daemon=True).start()
    log("listening on :8080")
    try:
        ThreadingHTTPServer(("", 8080), Handler).serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)
