"""Correlate CrowdSec ban decisions with what the banned address did through Envoy.

For every new decision, look at the Envoy Gateway access log for the 24 hours
before the ban and write one summary record to Loki
({job="security_correlation", kind="crowdsec_ban"}) at the decision's own
timestamp: request count, status classes, hosts touched and the paths that were
answered 2xx. A ban whose address was *served* before it was banned is the case
worth reading first.

Stateless: records already present in Loki are skipped, and Loki drops exact
duplicates, so overlapping runs are harmless. ``--backfill DAYS`` re-scans a
longer window once.
"""

import ipaddress
import json
import os
import re
import sys
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

LOKI = os.environ.get("LOKI_URL", "http://loki.observability.svc.cluster.local:3100")
ENVOY = '{namespace="envoy-gateway-system", container="envoy"}'
WINDOW = "24h"
WINDOW_NS = 24 * 3600 * 10**9
INGEST_LAG_NS = 120 * 10**9
NS = 10**9
# 2xx on these says nothing: every scanner gets the landing page.
TRIVIAL_PATHS = {"/", "/favicon.ico", "/robots.txt"}


def parse_logfmt(line):
    """Minimal logfmt: bare or double-quoted values with JSON/Go escapes."""
    fields, position = {}, 0
    pattern = re.compile(r'\s*([\w.-]+)=("(?:[^"\\]|\\.)*"|\S*)')
    while True:
        match = pattern.match(line, position)
        if not match:
            return fields
        key, value = match.group(1), match.group(2)
        if value.startswith('"'):
            try:
                value = json.loads(value)
            except ValueError:
                value = value[1:-1]
        fields[key] = value
        position = match.end()


def loki(path, **params):
    with urlopen(f"{LOKI}{path}?{urlencode(params)}", timeout=60) as response:
        body = json.load(response)
    if body.get("status") != "success":
        raise RuntimeError(f"Loki {path} failed")
    return body["data"]["result"]


def entries(query, start_ns, end_ns, query_range=loki):
    rows = []
    for stream in query_range("/loki/api/v1/query_range", query=query, start=start_ns, end=end_ns,
                              limit=5000, direction="forward"):
        rows += [(int(stamp), line) for stamp, line in stream["values"]]
    return sorted(rows)


def address_filter(ip):
    """Exact Envoy downstream_remote_address prefix for a validated address (no LogQL injection)."""
    address = ipaddress.ip_address(ip)
    host = f"[{address.compressed}]" if address.version == 6 else address.compressed
    return f'|= "\\"downstream_remote_address\\":\\"{host}:"'


def summarize(ip, decision_ns, instant=loki):
    selector = f'{ENVOY} {address_filter(ip)} | json code="response_code", host="[\\":authority\\"]", ' \
               f'path="[\\"x-envoy-origin-path\\"]"'
    at = str(decision_ns)

    def vector(expr):
        return [(row["metric"], int(float(row["value"][1]))) for row in instant("/loki/api/v1/query", query=expr, time=at)]

    codes = vector(f"sum by (code) (count_over_time({selector} [{WINDOW}]))")
    hosts = vector(f"topk(5, sum by (host) (count_over_time({selector} [{WINDOW}])))")
    served = vector(f'topk(10, sum by (host, path) (count_over_time({selector} | code=~"2.." [{WINDOW}])))')
    classes = {f"s{digit}xx": 0 for digit in "12345"}
    other = 0
    for metric, count in codes:
        code = str(metric.get("code", ""))
        if re.fullmatch(r"[1-5]\d\d", code):
            classes[f"s{code[0]}xx"] += count
        else:
            other += count
    return {
        "requests": sum(count for _, count in codes), **classes, "s_other": other,
        "hosts": [{"host": metric.get("host", ""), "n": count} for metric, count in sorted(hosts, key=lambda r: -r[1])],
        "served_paths": [{"host": metric.get("host", ""), "path": metric.get("path", "")[:300], "n": count}
                         for metric, count in sorted(served, key=lambda r: -r[1])],
    }


def correlate(now_ns, lookback_ns, query=loki):
    start, end = now_ns - lookback_ns, now_ns - INGEST_LAG_NS
    decisions = entries('{job="crowdsec_decisions"}', start, end, query)
    done = {(json.loads(line).get("ip"), stamp)
            for stamp, line in entries('{job="security_correlation", kind="crowdsec_ban"}', start, now_ns, query)}
    records = []
    for stamp, line in decisions:
        decision = parse_logfmt(line)
        ip = decision.get("ip", "")
        if (ip, stamp) in done or decision.get("scope", "").lower() != "ip":
            continue
        try:
            summary = summarize(ip, stamp, query)
        except ValueError:
            continue  # not an address; ranges are not correlated
        record = {
            "ip": ip, "scenario": decision.get("scenario", ""), "country": decision.get("country", ""),
            "asname": decision.get("asname", ""), "fqdn": decision.get("fqdn", ""), "window": WINDOW,
            **summary,
            "served": any(path["path"].split("?")[0] not in TRIVIAL_PATHS for path in summary["served_paths"]),
        }
        records.append((stamp, json.dumps(record, separators=(",", ":"), sort_keys=True)))
    return records


def push(records):
    body = {"streams": [{"stream": {"job": "security_correlation", "source": "rke2-whitehouse", "kind": "crowdsec_ban"},
                         "values": [[str(stamp), line] for stamp, line in records]}]}
    request = Request(f"{LOKI}/loki/api/v1/push", data=json.dumps(body).encode(),
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=30) as response:
        if response.status != 204:
            raise RuntimeError(f"Loki push returned HTTP {response.status}")


def main(argv):
    days = float(argv[argv.index("--backfill") + 1]) if "--backfill" in argv else 2 / 24
    now = time.time_ns()
    records = correlate(now, int(days * 86400 * NS))
    if records and "--dry-run" not in argv:
        push(records)
    served = sum(json.loads(line)["served"] for _, line in records)
    print(f"Correlated {len(records)} new CrowdSec decisions; {served} got 2xx beyond the landing page before the ban")
    if "--dry-run" in argv:
        for _, line in records:
            print(line)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (RuntimeError, OSError, ValueError, KeyError) as error:
        sys.exit(f"Security correlation failed: {type(error).__name__}: {error}")
