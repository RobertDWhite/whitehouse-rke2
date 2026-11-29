import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_dashboards import DASHBOARDS, OUT, render  # noqa: E402


class GeneratedDashboardTests(unittest.TestCase):
    def test_committed_json_matches_generator(self):
        for name, content in render().items():
            with self.subTest(name=name):
                self.assertEqual((OUT / name).read_text(), content,
                                 f"{name} is stale; run security/threat_dashboards.py")

    def test_panels_have_unique_ids_and_known_datasources(self):
        for name, content in render().items():
            dashboard = json.loads(content)
            ids = [panel["id"] for panel in dashboard["panels"]]
            self.assertEqual(len(ids), len(set(ids)), name)
            for panel in dashboard["panels"]:
                for target in panel.get("targets", []):
                    self.assertIn(target["datasource"]["uid"], {"ffbp5qeorery8b", "ffbp5mct1w0lcb"})
                    self.assertEqual(target["expr"].count("("), target["expr"].count(")"), panel["title"])

    def test_drilldown_links_point_at_generated_dashboards(self):
        uids = {json.loads(content)["uid"] for content in render().values()}
        for content in render().values():
            for uid in re.findall(r'/d/(security-[a-z-]+)/', content):
                if uid not in {"security-soc", "security-operations"}:
                    self.assertIn(uid, uids)

    def test_all_dashboards_are_generated(self):
        self.assertEqual(set(DASHBOARDS), {"security-threat-command.json", "security-ip.json",
                                            "security-device.json"})


if __name__ == "__main__":
    unittest.main()
