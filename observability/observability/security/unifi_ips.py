import calendar
import hashlib
import http.client
import ipaddress
import json
import os
import re
import sqlite3
import ssl
import sys
import time
from http.cookies import SimpleCookie
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


SUBCATEGORY = "SECURITY_INTRUSION_PREVENTION"
DAY_MS = 86_400_000
PAGE_SIZE = 100
GEO_DB = "/opt/MISP-Dashboard/data/GeoLite2-City/GeoLite2-City.mmdb"
EXPECTED_FILE = "/collector/expected.json"
FLOW_SLICE_MS = 6 * 3_600_000
FLOW_MAX_PAGES = 50
FLOW_BUDGET_SECONDS = 300
PUSH_BATCH = 1000


class UniFi:
    def __init__(self):
        self.url = urlsplit(os.environ["UP_UNIFI_DEFAULT_URL"])
        if self.url.scheme != "https" or not self.url.hostname:
            raise ValueError("UniFi HTTPS URL required")
        self.pin = os.environ["UNIFI_TLS_SHA256"]
        if not re.fullmatch(r"[0-9a-f]{64}", self.pin):
            raise ValueError("UniFi certificate pin required")
        self.headers = {"Content-Type": "application/json"}
        self.cookies = SimpleCookie()

    def post(self, path, payload):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        with_connection = http.client.HTTPSConnection(
            self.url.hostname, self.url.port or 443, timeout=12, context=context
        )
        try:
            with_connection.connect()
            cert = with_connection.sock.getpeercert(binary_form=True)
            if hashlib.sha256(cert).hexdigest() != self.pin:
                raise RuntimeError("UniFi TLS certificate changed; verify before updating pin")
            headers = {**self.headers, "Cookie": "; ".join(cookie.OutputString().split(";", 1)[0] for cookie in self.cookies.values())}
            with_connection.request("POST", path, json.dumps(payload), headers)
            response = with_connection.getresponse()
            if response.status != 200:
                raise RuntimeError(f"UniFi {path} returned HTTP {response.status}")
            for name, value in response.getheaders():
                if name.lower() == "set-cookie":
                    self.cookies.load(value)
                if name.lower() == "x-csrf-token":
                    self.headers["X-CSRF-Token"] = value
            return json.load(response)
        finally:
            with_connection.close()

    def login(self):
        if self.cookies:
            return
        self.post("/api/auth/login", {
            "username": os.environ["UP_UNIFI_DEFAULT_USER"],
            "password": os.environ["UP_UNIFI_DEFAULT_PASS"],
        })
        if not self.cookies:
            raise RuntimeError("UniFi login did not provide a session cookie")

    def events(self, start_ms, end_ms):
        self.login()
        for window_start in range(start_ms, end_ms + 1, DAY_MS):
            yield from self.events_page(window_start, min(window_start + DAY_MS - 1, end_ms))

    def events_page(self, start_ms, end_ms):
        for page in range(10):
            response = self.post("/proxy/network/v2/api/site/default/system-log/all", {
                "timestampFrom": start_ms, "timestampTo": end_ms,
                "categories": ["SECURITY"], "subcategories": [SUBCATEGORY],
                "pageNumber": page, "pageSize": PAGE_SIZE,
            })
            if isinstance(response, list) and len(response) == 1 and isinstance(response[0], dict) and "data" in response[0]:
                response = response[0]
            rows = response.get("data") if isinstance(response, dict) else response
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise RuntimeError("Unexpected UniFi system-log response")
            for row in rows:
                if row.get("subcategory") == SUBCATEGORY and start_ms <= int(row["timestamp"]) <= end_ms:
                    yield row
            if len(rows) < PAGE_SIZE:
                return
        raise RuntimeError("UniFi threat query hit the page limit; delivery is incomplete")


    def flows(self, start_ms, end_ms):
        """Blocked traffic flows (firewall, region, IPS signature, ...) in [start, end]."""
        self.login()
        for page in range(FLOW_MAX_PAGES):
            response = self.post("/proxy/network/v2/api/site/default/traffic-flows", {
                "timestampFrom": start_ms, "timestampTo": end_ms, "policyType": "ALL",
                "risk": ["high", "medium", "low"], "action": ["blocked"],
                "pageNumber": page, "pageSize": PAGE_SIZE,
            })
            rows = response.get("data") if isinstance(response, dict) else None
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise RuntimeError("Unexpected UniFi traffic-flow response")
            for row in rows:
                if start_ms <= int(row.get("time", -1)) <= end_ms:
                    yield row
            if not response.get("has_next"):
                return
        raise RuntimeError("UniFi traffic-flow query hit the page limit; delivery is incomplete")


def normalize(row, geo_db):
    identifier = row.get("id") or row.get("external_id")
    if not isinstance(identifier, str) or not re.fullmatch(r"[\w-]{1,80}", identifier, re.ASCII):
        raise ValueError("Threat event has no usable ID")
    parameters = row.get("parameters") or {}
    source = parameters.get("SRC_IP") or {}
    scope, country, lat, lon = "unknown", "-", "-", "-"
    try:
        address = ipaddress.ip_address(source.get("id") or source.get("name") or "")
    except ValueError:
        if parameters.get("SRC_CLIENT"):
            scope = "local"
    else:
        address = getattr(address, "ipv4_mapped", None) or address
        if address.is_global and not address.is_multicast and not address.is_reserved:
            scope = "public"
            geo = geo_db.get(str(address)) or {}
            code = (geo.get("country") or {}).get("iso_code", "")
            location = geo.get("location") or {}
            if re.fullmatch(r"[A-Z]{2}", code):
                country = code
                latitude, longitude = location.get("latitude"), location.get("longitude")
                if isinstance(latitude, (int, float)) and isinstance(longitude, (int, float)):
                    if -90 <= latitude <= 90 and -180 <= longitude <= 180 and (latitude or longitude):
                        lat, lon = f"{latitude:.4f}", f"{longitude:.4f}"
        else:
            scope = "local"
    outcome = {"THREAT_BLOCKED": "blocked", "THREAT_DETECTED": "detected"}.get(row.get("event"), "other")
    severity = row.get("severity")
    if severity not in {"VERY_LOW", "LOW", "MEDIUM", "HIGH", "VERY_HIGH", "CRITICAL"}:
        severity = "UNKNOWN"
    line = f"country={country} asname=- asnumber=0 lat={lat} lon={lon} action={outcome} severity={severity} scope={scope} event_id={identifier}"
    return identifier, int(row["timestamp"]), line


def public_address(value):
    try:
        address = ipaddress.ip_address(value or "")
    except ValueError:
        return None
    address = getattr(address, "ipv4_mapped", None) or address
    if address.is_global and not address.is_multicast and not address.is_reserved:
        return address
    return None


def locate(address, geo_db, fallback_region=None):
    """(country, lat, lon) from the local GeoLite2 database; UniFi's region as country fallback."""
    country, lat, lon = "", None, None
    if address is not None and geo_db is not None:
        geo = geo_db.get(str(address)) or {}
        code = (geo.get("country") or {}).get("iso_code", "")
        if re.fullmatch(r"[A-Z]{2}", code):
            country = code
        location = geo.get("location") or {}
        latitude, longitude = location.get("latitude"), location.get("longitude")
        if isinstance(latitude, (int, float)) and isinstance(longitude, (int, float)):
            if -90 <= latitude <= 90 and -180 <= longitude <= 180 and (latitude or longitude):
                lat, lon = round(latitude, 4), round(longitude, 4)
    if not country and isinstance(fallback_region, str) and re.fullmatch(r"[A-Z]{2}", fallback_region):
        country = fallback_region
    return country, lat, lon


def text(value, limit=120):
    return value[:limit] if isinstance(value, str) else ""


def number(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def load_expected(path=EXPECTED_FILE):
    try:
        with open(path) as handle:
            entries = json.load(handle)
    except FileNotFoundError:
        return []
    for entry in entries:
        if not re.fullmatch(r"[a-z0-9-]{3,60}", entry.get("id", "")):
            raise ValueError("Expected-flow entry needs a slug id")
        if not entry.get("match") or not entry.get("owner") or not entry.get("evidence"):
            raise ValueError(f"Expected-flow entry {entry['id']} needs match, owner and evidence")
        entry["expires_ms"] = calendar.timegm(time.strptime(entry["expires"], "%Y-%m-%dT%H:%M:%SZ")) * 1000
    return entries


def classify(record, stamp_ms, expected):
    """Registry id of a reviewed false positive or known flow, or "" (needs review).

    Every match key must be equal (``*_prefix`` keys compare prefixes). Entries stop
    matching at their expiry, judged by the event's own timestamp.
    """
    for entry in expected:
        if stamp_ms >= entry["expires_ms"]:
            continue
        for key, wanted in entry["match"].items():
            if key.endswith("_prefix"):
                if not str(record.get(key[:-7], "")).startswith(wanted):
                    break
            elif record.get(key) != wanted:
                break
        else:
            return entry["id"]
    return ""


def endpoint(side, geo_db):
    side = side if isinstance(side, dict) else {}
    ip = text(side.get("ip"), 45)
    address = public_address(ip)
    country, lat, lon = locate(address, geo_db, side.get("region"))
    domains = side.get("domains") if isinstance(side.get("domains"), list) else []
    return {
        "ip": ip, "port": number(side.get("port")), "public": address is not None,
        "zone": text(side.get("zone_name"), 40), "net": text(side.get("network_name"), 60),
        "name": text(side.get("client_name") or side.get("host_name") or side.get("device_name"), 80),
        "domain": text(domains[0], 120) if domains else "",
        "country": country, "lat": lat, "lon": lon,
    }


def normalize_flow(row, geo_db, expected):
    """(id, timestamp_ms, labels, JSON line) for one blocked UniFi traffic flow."""
    identifier = row.get("id")
    if not isinstance(identifier, str) or not re.fullmatch(r"[\w-]{1,80}", identifier, re.ASCII):
        raise ValueError("Traffic flow has no usable ID")
    stamp = int(row["time"])
    policies = [p for p in row.get("policies") or [] if isinstance(p, dict)]
    policy = text(policies[0].get("internal_type") if policies else "", 40).lower() or "unknown"
    direction = text(row.get("direction"), 20) or "unknown"
    src, dst = endpoint(row.get("source"), geo_db), endpoint(row.get("destination"), geo_db)
    # The internet-facing side is the "remote" party; with two private ends the
    # initiator is treated as the local actor (lateral traffic).
    remote, local = (src, dst) if src["public"] else (dst, src) if dst["public"] else ({}, src)
    ips = row.get("ips") if isinstance(row.get("ips"), dict) else {}
    traffic = row.get("traffic_data") if isinstance(row.get("traffic_data"), dict) else {}
    record = {
        "id": identifier, "action": text(row.get("action"), 20), "policy": policy,
        "policy_name": text(policies[0].get("name") if policies else "", 80),
        "direction": direction, "risk": text(row.get("risk"), 20), "service": text(row.get("service"), 40),
        "proto": text(row.get("protocol"), 12), "count": number(row.get("count")) or 1,
        "bytes": number(traffic.get("bytes_total")) or 0, "packets": number(traffic.get("packets_total")) or 0,
        "sig": text(ips.get("signature"), 160), "sig_id": number(ips.get("signature_id")),
        "sig_class": text(ips.get("signature_class"), 60), "sig_cat": text(ips.get("category_name"), 60),
    }
    for prefix, side in (("src", src), ("dst", dst)):
        for key in ("ip", "port", "zone", "net", "name", "country", "lat", "lon"):
            record[f"{prefix}_{key}"] = side[key]
    record["dst_domain"] = dst["domain"]
    for key in ("ip", "country", "lat", "lon"):
        record[f"remote_{key}"] = remote.get(key) if remote else ("" if key in ("ip", "country") else None)
    for key in ("ip", "name", "zone", "net"):
        record[f"local_{key}"] = local.get(key, "")
    record["scope"] = "inbound" if src["public"] else "outbound" if dst["public"] else "internal"
    record["fp"] = classify(record, stamp, expected)
    labels = {"job": "unifi_flows", "source": "unifi", "policy": policy, "direction": direction}
    return identifier, stamp, labels, json.dumps(record, separators=(",", ":"), sort_keys=True)


def collect_flows(unifi, database, geo_db, expected, end_ms, floor):
    """New blocked flows since the flow cursor, oldest first, within the run's time budget."""
    database.execute("CREATE TABLE IF NOT EXISTS sent_flows (id TEXT PRIMARY KEY, timestamp_ms INTEGER NOT NULL)")
    checkpoint = database.execute("SELECT timestamp_ms FROM cursor WHERE id=2").fetchone()
    start_ms = max(floor, checkpoint[0] - 600_000) if checkpoint else floor
    deadline = time.monotonic() + FLOW_BUDGET_SECONDS
    flows, cursor = {}, start_ms
    while cursor < end_ms and time.monotonic() < deadline:
        slice_end = min(cursor + FLOW_SLICE_MS, end_ms)
        for row in unifi.flows(cursor, slice_end):
            flow = normalize_flow(row, geo_db, expected)
            flows[flow[0]] = flow
        cursor = slice_end
    new = [flow for flow in sorted(flows.values(), key=lambda flow: flow[1])
           if not database.execute("SELECT 1 FROM sent_flows WHERE id=?", (flow[0],)).fetchone()]
    return new, cursor


def push(streams):
    request = Request(os.environ["LOKI_PUSH_URL"], data=json.dumps({"streams": streams}).encode(),
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=20) as response:
        if response.status != 204:
            raise RuntimeError(f"Loki push returned HTTP {response.status}")


def main(check=False):
    import maxminddb

    end_ms = time.time_ns() // 1_000_000
    with sqlite3.connect(":memory:" if check else "/state/events.sqlite3") as database:
        database.execute("CREATE TABLE IF NOT EXISTS sent (id TEXT PRIMARY KEY, timestamp_ms INTEGER NOT NULL)")
        database.execute("CREATE TABLE IF NOT EXISTS cursor (id INTEGER PRIMARY KEY, timestamp_ms INTEGER NOT NULL)")
        database.execute("BEGIN IMMEDIATE")
        checkpoint = database.execute("SELECT timestamp_ms FROM cursor WHERE id=1").fetchone()
        floor = end_ms - 7 * DAY_MS + 600_000
        start_ms = max(floor, checkpoint[0] - 600_000) if checkpoint else floor
        unifi, expected = UniFi(), load_expected()
        with maxminddb.open_database(GEO_DB) as geo_db:
            events = {event[0]: event for event in (normalize(row, geo_db) for row in unifi.events(start_ms, end_ms))}
            flows, flow_cursor = collect_flows(unifi, database, geo_db, expected, end_ms, floor)
        new = [event for event in sorted(events.values(), key=lambda row: row[1:])
               if not database.execute("SELECT 1 FROM sent WHERE id=?", (event[0],)).fetchone()]
        mapped = sum(" lon=- " not in row[2] for row in new)
        caught_up = flow_cursor >= end_ms
        if not check:
            streams = []
            if new:
                streams.append({"stream": {"job": "unifi_ips", "source": "unifi"},
                                "values": [[str(stamp * 1_000_000), line] for _, stamp, line in new]})
            for start in range(0, len(flows), PUSH_BATCH):
                by_labels = {}
                for _, stamp, labels, line in flows[start:start + PUSH_BATCH]:
                    by_labels.setdefault(tuple(sorted(labels.items())), []).append([str(stamp * 1_000_000), line])
                push(streams + [{"stream": dict(key), "values": values} for key, values in by_labels.items()])
                streams = []
            # Heartbeat last: it is only written once every record above was accepted.
            push(streams + [{"stream": {"job": "unifi_ips_health", "source": "unifi"},
                             "values": [[str(time.time_ns()),
                                         f"status=ok delivered={len(new)} mapped={mapped} flows={len(flows)} "
                                         f"flows_caught_up={str(caught_up).lower()}"]]}])
            database.executemany("INSERT INTO sent VALUES (?, ?)", [(key, stamp) for key, stamp, _ in new])
            database.executemany("INSERT INTO sent_flows VALUES (?, ?)", [(flow[0], flow[1]) for flow in flows])
            database.execute("INSERT OR REPLACE INTO cursor VALUES (1, ?)", (end_ms,))
            database.execute("INSERT OR REPLACE INTO cursor VALUES (2, ?)", (flow_cursor,))
            database.execute("DELETE FROM sent WHERE timestamp_ms < ?", (floor,))
            database.execute("DELETE FROM sent_flows WHERE timestamp_ms < ?", (floor,))
        print(f"UniFi IPS: {len(events)} records read; {len(new)} new; {mapped} geolocated public origins; "
              f"{len(flows)} new blocked flows; flows caught up: {caught_up}")


if __name__ == "__main__":
    try:
        main(check="--check" in sys.argv)
    except (RuntimeError, ValueError, KeyError, OSError, sqlite3.Error) as error:
        detail = str(error) if type(error) is RuntimeError else type(error).__name__
        sys.exit(f"UniFi IPS collection failed: {detail}")
