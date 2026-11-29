import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from unifi_ips import normalize


class NormalizeTests(unittest.TestCase):
    def event(self, parameters):
        return {
            "id": "threat-123", "timestamp": 1000, "event": "THREAT_BLOCKED",
            "severity": "VERY_HIGH", "parameters": parameters,
        }

    def test_public_source_uses_local_db_without_emitting_address(self):
        ip = "1.1.1.1"
        geo_db = {ip: {"country": {"iso_code": "AU"}, "location": {"latitude": -33.8, "longitude": 151.2}}}
        _, timestamp, line = normalize(self.event({"SRC_IP": {"id": ip}}), geo_db)
        self.assertEqual(timestamp, 1000)
        self.assertIn("country=AU", line)
        self.assertIn("lat=-33.8000 lon=151.2000 action=blocked", line)
        self.assertIn("scope=public", line)
        self.assertNotIn(ip, line)

    def test_local_multicast_and_named_clients_are_not_looked_up(self):
        for parameters in ({"SRC_IP": {"id": "10.100.1.30"}}, {"SRC_IP": {"id": "224.0.0.252"}},
                           {"SRC_IP": {"id": "::ffff:10.100.1.30"}}, {"SRC_CLIENT": {"name": "internal"}}):
            with self.subTest(parameters=parameters):
                _, _, line = normalize(self.event(parameters), None)
                self.assertIn("scope=local", line)
                self.assertIn("lat=- lon=-", line)

    def test_missing_source_is_not_inferred_from_destination(self):
        _, _, line = normalize(self.event({"DST_IP": {"id": "1.1.1.1"}}), None)
        self.assertIn("scope=unknown", line)
        self.assertIn("country=-", line)


from unifi_ips import classify, load_expected, normalize_flow  # noqa: E402

REGISTRY = Path(__file__).resolve().parents[1] / "unifi-flow-expected.json"


def flow(**overrides):
    row = {
        "id": "flow-1", "time": 1_700_000_000_000, "action": "blocked", "direction": "incoming",
        "risk": "low", "service": "TELNET", "protocol": "TCP", "count": 3,
        "policies": [{"internal_type": "REGION_BLOCKING", "name": "Region Blocking"}],
        "source": {"ip": "1.1.1.1", "port": 50000, "region": "CN", "zone_name": "External"},
        "destination": {"ip": "10.99.5.1", "port": 23, "zone_name": "Gateway", "device_name": "Gateway"},
        "traffic_data": {"bytes_total": 120, "packets_total": 3},
    }
    row.update(overrides)
    return row


class FlowTests(unittest.TestCase):
    geo_db = {"1.1.1.1": {"country": {"iso_code": "AU"}, "location": {"latitude": -33.8, "longitude": 151.2}}}

    def test_inbound_flow_maps_public_source_as_remote(self):
        identifier, stamp, labels, line = normalize_flow(flow(), self.geo_db, [])
        record = json.loads(line)
        self.assertEqual((identifier, stamp), ("flow-1", 1_700_000_000_000))
        self.assertEqual(labels, {"job": "unifi_flows", "source": "unifi", "policy": "region_blocking",
                                  "direction": "incoming"})
        self.assertEqual(record["scope"], "inbound")
        self.assertEqual((record["remote_ip"], record["remote_country"], record["remote_lat"]), ("1.1.1.1", "AU", -33.8))
        self.assertEqual((record["local_ip"], record["local_name"], record["dst_port"]), ("10.99.5.1", "Gateway", 23))
        self.assertEqual((record["count"], record["bytes"], record["fp"]), (3, 120, ""))

    def test_region_is_country_fallback_without_geolocation(self):
        record = json.loads(normalize_flow(flow(), {}, [])[3])
        self.assertEqual(record["remote_country"], "CN")
        self.assertIsNone(record["remote_lat"])

    def test_lateral_flow_has_no_remote_and_initiator_is_local(self):
        row = flow(direction="local",
                   source={"ip": "10.99.5.10", "port": 828, "zone_name": "Cluster", "network_name": "Cluster"},
                   destination={"ip": "10.100.1.20", "port": 2049, "zone_name": "Internal", "client_name": "nas"},
                   ips={"signature": "GPL ATTACK_RESPONSE id check returned root", "signature_id": 2100498,
                        "signature_class": "bad-unknown", "category_name": "emerging-attackresponse"})
        record = json.loads(normalize_flow(row, self.geo_db, load_expected(REGISTRY))[3])
        self.assertEqual((record["scope"], record["remote_ip"], record["local_ip"]), ("internal", "", "10.99.5.10"))
        self.assertEqual((record["sig_id"], record["fp"]), (2100498, "nfs-rpc-root-reply"))

    def test_registry_entries_expire_by_event_time(self):
        entries = load_expected(REGISTRY)
        record = {"sig": "ET P2P eMule KAD Network Connection Request", "src_port": 5355, "dst_port": 5355}
        expiry = next(entry["expires_ms"] for entry in entries if entry["id"] == "llmnr-as-emule-kad")
        self.assertEqual(classify(record, expiry - 1, entries), "llmnr-as-emule-kad")
        self.assertEqual(classify(record, expiry, entries), "")
        self.assertEqual(classify({**record, "dst_port": 53}, expiry - 1, entries), "")

    def test_missing_registry_is_empty_and_bad_ids_are_rejected(self):
        self.assertEqual(load_expected("/nonexistent/expected.json"), [])
        with self.assertRaises(ValueError):
            normalize_flow(flow(id="bad id!"), {}, [])


class CollectFlowsTests(unittest.TestCase):
    class FakeUniFi:
        def __init__(self, rows):
            self.rows, self.windows = rows, []

        def flows(self, start_ms, end_ms):
            self.windows.append((start_ms, end_ms))
            return [row for row in self.rows if start_ms <= row["time"] <= end_ms]

    def test_slices_oldest_first_skips_sent_and_reports_cursor(self):
        import sqlite3
        from unifi_ips import FLOW_SLICE_MS, collect_flows
        database = sqlite3.connect(":memory:")
        database.execute("CREATE TABLE cursor (id INTEGER PRIMARY KEY, timestamp_ms INTEGER NOT NULL)")
        floor, end = 0, 3 * FLOW_SLICE_MS
        rows = [flow(id="late", time=end - 5), flow(id="early", time=10), flow(id="sent", time=20)]
        database.execute("CREATE TABLE sent_flows (id TEXT PRIMARY KEY, timestamp_ms INTEGER NOT NULL)")
        database.execute("INSERT INTO sent_flows VALUES ('sent', 20)")
        fake = self.FakeUniFi(rows)
        new, cursor = collect_flows(fake, database, {}, [], end, floor)
        self.assertEqual([item[0] for item in new], ["early", "late"])
        self.assertEqual(cursor, end)
        self.assertEqual(fake.windows[0][0], 0)
        self.assertTrue(all(a[1] <= b[0] for a, b in zip(fake.windows, fake.windows[1:])))


if __name__ == "__main__":
    unittest.main()
