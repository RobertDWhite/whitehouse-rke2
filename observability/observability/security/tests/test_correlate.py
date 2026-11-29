import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from correlate import address_filter, correlate, parse_logfmt  # noqa: E402

NEW = ('country=KR asname="MICROSOFT CORP" asnumber="8075" lat=37.5 lon=126.9 iprange=20.192.0.0/10 '
       'scenario="crowdsecurity/http-probing" type="ban" duration="4h" scope="Ip" ip="203.0.113.7" '
       'origin="crowdsec" events=11 fqdn="app.example.org" method="GET" status="404" uris="/a,/b" '
       'ua="curl/8 \\"x\\"" machine="m" alert_uuid="u"')
OLD = ("country=US asname=EXAMPLE asnumber=64500 lat=1 lon=2 iprange=198.51.100.0/24 "
       "scenario=crowdsecurity/http-crawl-non_statics type=ban duration=4h scope=Ip ip=198.51.100.9")


class ParseTests(unittest.TestCase):
    def test_new_quoted_and_old_bare_formats(self):
        new, old = parse_logfmt(NEW), parse_logfmt(OLD)
        self.assertEqual((new["asname"], new["ip"], new["events"], new["ua"]),
                         ("MICROSOFT CORP", "203.0.113.7", "11", 'curl/8 "x"'))
        self.assertEqual((old["scenario"], old["ip"], old["scope"]),
                         ("crowdsecurity/http-crawl-non_statics", "198.51.100.9", "Ip"))

    def test_address_filter_rejects_non_addresses(self):
        self.assertIn('\\"downstream_remote_address\\":\\"203.0.113.7:', address_filter("203.0.113.7"))
        self.assertIn("[2001:db8::1]:", address_filter("2001:db8:0::1"))
        with self.assertRaises(ValueError):
            address_filter('1.2.3.4" or 1=1')


class FakeLoki:
    def __init__(self, decisions, existing=()):
        self.decisions, self.existing, self.instant = decisions, list(existing), []

    def __call__(self, path, **params):
        if path.endswith("query_range"):
            rows = self.existing if "security_correlation" in params["query"] else self.decisions
            return [{"stream": {}, "values": [[str(s), l] for s, l in rows]}] if rows else []
        self.instant.append(params)
        query = params["query"]
        if query.startswith("sum by (code)"):
            return [{"metric": {"code": "200"}, "value": [0, "3"]}, {"metric": {"code": "404"}, "value": [0, "9"]},
                    {"metric": {"code": "0"}, "value": [0, "1"]}]
        if "by (host, path)" in query:
            return [{"metric": {"host": "app.example.org", "path": "/login"}, "value": [0, "3"]}]
        return [{"metric": {"host": "app.example.org"}, "value": [0, "13"]}]


class CorrelateTests(unittest.TestCase):
    def test_summarizes_new_decisions_at_their_timestamp_and_skips_done(self):
        now = 10_000 * 10**9
        fake = FakeLoki([(now - 600 * 10**9, NEW), (now - 500 * 10**9, OLD)],
                        existing=[(now - 500 * 10**9, json.dumps({"ip": "198.51.100.9"}))])
        records = correlate(now, 3600 * 10**9, fake)
        self.assertEqual(len(records), 1)
        stamp, line = records[0]
        record = json.loads(line)
        self.assertEqual(stamp, now - 600 * 10**9)
        self.assertEqual((record["requests"], record["s2xx"], record["s4xx"], record["s_other"]), (13, 3, 9, 1))
        self.assertTrue(record["served"])
        self.assertEqual(record["served_paths"][0]["path"], "/login")
        self.assertTrue(all(call["time"] == str(stamp) for call in fake.instant))

    def test_landing_page_alone_is_not_served(self):
        now = 10_000 * 10**9

        class RootOnly(FakeLoki):
            def __call__(self, path, **params):
                if "by (host, path)" in params.get("query", ""):
                    return [{"metric": {"host": "app.example.org", "path": "/?x=1"}, "value": [0, "2"]}]
                return super().__call__(path, **params)

        record = json.loads(correlate(now, 3600 * 10**9, RootOnly([(now - 600 * 10**9, NEW)]))[0][1])
        self.assertEqual((record["s2xx"], record["served"]), (3, False))

    def test_injection_attempt_in_ip_is_skipped(self):
        now = 10_000 * 10**9
        bad = NEW.replace('ip="203.0.113.7"', 'ip="1.2.3.4\\" |= \\"x"')
        self.assertEqual(correlate(now, 3600 * 10**9, FakeLoki([(now - 600 * 10**9, bad)])), [])


if __name__ == "__main__":
    unittest.main()
