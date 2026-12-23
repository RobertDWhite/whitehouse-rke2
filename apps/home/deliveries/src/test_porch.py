"""python3 -m unittest discover -s apps/home/deliveries/src   (all data is made up)"""
import datetime as dt
import json
import os
import sqlite3
import tempfile
import unittest

import deliveries as d
import porch


def ts(day, hour, minute=0):
    return dt.datetime(2026, 12, day, hour, minute, tzinfo=porch.TZ).timestamp()


def pkg(carrier, number, status, name="", eta="2026-12-22", window="", when=None, **extra):
    return {"carrier": carrier, "number": number, "status": status, "eta": eta, "window": window, "sender": "Shop",
            "note": name, "direction": "inbound", "at": dt.datetime.fromtimestamp(when or ts(22, 8), porch.TZ), **extra}


def saw(parcels, carrier="", evidence=""):
    return lambda images: {"parcels": parcels, "carrier": carrier, "evidence": evidence} if images else None


class OnDisk(unittest.TestCase):
    def test_writes_go_to_the_log_and_flush_moves_them(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "porch.db")
            p = porch.Porch(path)
            self.assertEqual(p.q("PRAGMA journal_mode")[0][0], "wal")
            self.assertEqual(p.q("PRAGMA synchronous")[0][0], 1)
            p.put("a", 1)
            p.flush()
            p.put("b", 2)  # still works after a flush
            other = sqlite3.connect(path)  # and another process can read meanwhile
            self.assertEqual({k for k, in other.execute("SELECT key FROM kv")}, {"a", "b", "flushed"})
            other.close()
            p.db.close()
            self.assertEqual(porch.Porch(path).get("b"), 2)


class Base(unittest.TestCase):
    def setUp(self):
        self.look = porch.look
        self.p = porch.Porch(":memory:")
        self.p.follow([], ts(20, 0))  # started two days ago

    def tearDown(self):
        porch.look = self.look
        self.p.db.close()

    def drop(self, packages, at, result=None, visitor=""):
        porch.look = result or (lambda images: None)
        return self.p.drop_off(packages, at, visitor, images=[b"\xff\xd8pic"])

    def notices(self, now):
        porch.look = lambda images: None
        return self.p.take(now, images=[b"\xff\xd8"])


class Guess(Base):
    def test_only_carrier_due(self):
        out = self.drop([pkg("fedex", "1", "today", "Desk"), pkg("usps", "2", "in_transit", eta="2026-12-24")], ts(22, 14), saw(1))
        self.assertEqual(out["title"], "Package at the door: probably FedEx")
        self.assertEqual(out["message"], "Likely Desk.")
        self.assertEqual(out["speech"], "A package was just delivered at the front door, probably FedEx.")

    def test_vision_beats_the_list(self):
        due = [pkg("fedex", "1", "today", "Desk"), pkg("usps", "2", "today", "Lamp")]
        out = self.drop(due, ts(22, 14), saw(2, "usps", "USPS uniform"))
        self.assertIn("USPS", out["title"])
        self.assertTrue(out["title"].startswith("2 packages at the door"))
        self.assertIn("Lamp", out["message"])
        self.assertIn("Still due today: 1 FedEx.", out["message"])

    def test_two_equal_carriers_are_both_named(self):
        out = self.drop([pkg("fedex", "1", "today"), pkg("usps", "2", "today")], ts(22, 14), saw(1))
        self.assertRegex(out["title"], "(FedEx or USPS|USPS or FedEx)$")

    def test_learned_hours_break_the_tie(self):
        for day in range(1, 8):
            self.p.q("INSERT INTO arrivals VALUES (?,?,?)", f"f{day}", "fedex", ts(day, 14, day))
            self.p.q("INSERT INTO arrivals VALUES (?,?,?)", f"u{day}", "usps", ts(day, 17, day))
        due = [pkg("fedex", "1", "today"), pkg("usps", "2", "today")]
        self.assertIn("FedEx", self.drop(due, ts(22, 14, 10), saw(1))["title"])
        self.assertIn("USPS", self.drop(due, ts(22, 17, 10), saw(1))["title"])
        self.assertEqual(self.p.usual(), {"fedex": "2–2:30 PM", "usps": "5–5:30 PM"})

    def test_unexpected(self):
        out = self.drop([pkg("fedex", "1", "delivered", window="9:00am")], ts(22, 14), saw(1))
        self.assertEqual(out["title"], "Package at the door")
        self.assertIn("unexpected", out["message"])
        out = self.drop([], ts(22, 15), None, visitor="A UPS driver with a package")
        self.assertIn("UPS", out["title"])
        self.assertIn("No UPS package was listed", out["message"])

    def test_carrier_already_confirmed(self):
        out = self.drop([pkg("fedex", "1", "delivered", "Desk", window="2:29pm"), pkg("usps", "2", "today")], ts(22, 14, 34), saw(1))
        self.assertEqual(out["title"], "Package at the door: FedEx")
        self.assertIn("Desk.", out["message"])

    def test_nothing_visible_is_not_announced(self):
        out = self.drop([pkg("fedex", "1", "today")], ts(22, 14), saw(0))
        self.assertFalse(out["announce"])
        self.assertFalse(self.p.public(ts(22, 14))["waiting"])

    def test_vision_down_still_works(self):
        self.assertTrue(self.drop([pkg("fedex", "1", "today")], ts(22, 14))["announce"])

    def test_repeats_merge_but_a_second_courier_does_not(self):
        due = [pkg("fedex", "1", "today")]
        first = self.drop(due, ts(22, 14, 34))
        self.assertTrue(self.drop(due, ts(22, 14, 36))["merged"])
        self.assertEqual(self.drop(due, ts(22, 14, 38))["id"], first["id"])
        self.assertFalse(self.drop(due, ts(22, 14, 44))["merged"])

    def test_speech_never_names_items_or_senders(self):
        for p in (pkg("amazon", "1", "today", "Secret Present"), pkg("fedex", "2", "today", "Secret Present")):
            self.p = porch.Porch(":memory:")
            out = self.drop([p], ts(22, 14), saw(2))
            self.assertNotIn("Secret", out["speech"])
            self.assertNotIn("Shop", out["speech"])
            self.assertNotIn("Secret", json.dumps(self.p.public(ts(22, 14))))


class Follow(Base):
    def test_stated_time_confirms_and_corrects(self):
        self.drop([pkg("usps", "2", "today")], ts(22, 14, 34), saw(1))
        self.p.follow([pkg("fedex", "1", "today", "Desk")], ts(22, 14, 35))
        self.p.follow([pkg("fedex", "1", "delivered", "Desk", window="2:29pm")], ts(22, 14, 40))
        n = self.notices(ts(22, 14, 41))
        self.assertEqual([x["title"] for x in n], ["Delivered by FedEx"])
        self.assertEqual(n[0]["message"], "Desk, left at 2:34 PM. Not USPS, as first guessed.")
        self.assertEqual(self.p.arrivals(), {"fedex": [ts(22, 14, 29)]})
        self.assertEqual(self.notices(ts(22, 14, 50)), [])

    def test_amazon_without_a_time_uses_the_window_between_reads(self):
        due = [pkg("amazon", "T1", "today", "Mug", source="amazon"), pkg("amazon", "T2", "today", "Tray", source="amazon")]
        self.p.follow(due, ts(22, 18, 50))
        self.drop(due, ts(22, 19, 1), saw(1))
        done = [{**p, "status": "delivered"} for p in due]
        self.p.follow(done, ts(22, 19, 20))
        n = self.notices(ts(22, 19, 21))
        self.assertEqual(len(n), 1)
        self.assertEqual(n[0]["message"], "Mug and Tray, left at 7:01 PM.")
        self.assertEqual(self.p.arrivals()["amazon"], [ts(22, 19, 1)])
        self.assertEqual(set(self.p.seen_at()), {"amazon:T1", "amazon:T2"})

    def test_two_visits_go_to_their_own_carriers(self):
        due = [pkg("fedex", "1", "today", "Desk"), pkg("amazon", "T1", "today", "Mug", source="amazon")]
        self.drop(due, ts(22, 14, 30), saw(1, "fedex", "FedEx uniform"))
        self.drop(due, ts(22, 14, 50), saw(1, "amazon", "Amazon vest"))
        self.p.follow(due, ts(22, 14, 40))
        self.p.follow([pkg("fedex", "1", "delivered", "Desk", window="2:31pm"),
                       pkg("amazon", "T1", "delivered", "Mug", source="amazon")], ts(22, 15, 10))
        self.assertEqual({r["at"][11:16]: r["confirmed"] for r in self.p.recent(ts(22, 16))}, {"14:30": "fedex", "14:50": "amazon"})

    def test_delivered_but_not_seen(self):
        self.p.follow([pkg("fedex", "1", "today", "Desk"), pkg("usps", "2", "today", "Book")], ts(22, 13, 50))
        done = [pkg("fedex", "1", "delivered", "Desk", window="1:53pm"), pkg("usps", "2", "delivered", "Book")]
        self.p.follow(done, ts(22, 14, 0))
        self.assertEqual(self.p.pending(ts(22, 14, 0)), 0)  # too early to say
        self.p.follow(done, ts(22, 14, 20))
        n = {x["title"]: x for x in self.notices(ts(22, 14, 21))}
        self.assertFalse(n["FedEx delivery not seen"]["quiet"])
        self.assertTrue(n["USPS delivery: check the mailbox"]["quiet"])
        self.p.follow(done, ts(22, 14, 40))
        self.assertEqual(self.p.pending(ts(22, 14, 40)), 0)  # said once

    def test_not_seen_but_on_the_porch_now(self):
        self.p.notice(ts(22, 14), "unseen", "unseen-fedex", "FedEx delivery not seen", "Desk.", quiet=False)
        porch.look = saw(1)
        n = self.p.take(ts(22, 14, 1), images=[b"\xff\xd8"])
        self.assertIn("on the porch now", n[0]["message"])
        self.assertTrue(n[0]["quiet"])

    def test_first_run_is_silent_and_learns_from_old_mail(self):
        p = porch.Porch(":memory:")
        p.follow([pkg("fedex", str(i), "delivered", "x", eta=f"2026-12-{i:02}", window="2:29pm") for i in range(10, 16)], ts(22, 12))
        self.assertEqual(p.pending(ts(22, 12)), 0)
        self.assertEqual(len(p.arrivals()["fedex"]), 6)

    def test_late_mail_about_an_old_delivery_is_silent(self):
        self.p.follow([pkg("fedex", "9", "delivered", "x", eta="2026-12-21", window="2:29pm")], ts(22, 12))
        self.p.follow([pkg("fedex", "9", "delivered", "x", eta="2026-12-21", window="2:29pm")], ts(22, 13))
        self.assertEqual(self.p.pending(ts(22, 13)), 0)

    def test_first_heard_of_in_a_delivered_email(self):
        self.drop([], ts(22, 12, 19), saw(1))
        self.p.follow([pkg("ups", "1Z", "delivered", "Boots", when=ts(22, 12, 25))], ts(22, 12, 28))
        self.assertEqual(self.notices(ts(22, 12, 29))[0]["title"], "Delivered by UPS")


class StillThere(Base):
    def test_reminder_then_clear(self):
        self.assertFalse(self.p.check("dusk", ts(22, 17))["notify"])
        self.drop([pkg("fedex", "1", "today")], ts(22, 14), saw(2))
        porch.look = saw(2)
        self.assertFalse(self.p.check("routine", ts(22, 15), [b"x"])["notify"])
        out = self.p.check("dusk", ts(22, 17), [b"x"])
        self.assertEqual(out["message"], "2 packages are on the porch since 2:00 PM. It's getting dark.")
        self.assertFalse(self.p.check("dusk", ts(22, 17, 5), [b"x"])["notify"])
        self.assertTrue(self.p.check("leaving", ts(22, 17, 10), [b"x"])["notify"])
        porch.look = saw(0)
        self.assertTrue(self.p.check("routine", ts(22, 18), [b"x"])["clear"])
        self.assertFalse(self.p.public(ts(22, 18))["waiting"])

    def test_no_picture_never_clears(self):
        self.drop([pkg("fedex", "1", "today")], ts(22, 14), saw(1))
        porch.look = lambda images: None
        out = self.p.check("rain", ts(22, 15), [])
        self.assertTrue(out["waiting"] and out["notify"])
        self.assertIn("last time it was checked", out["message"])


class Other(Base):
    def test_look_answers(self):
        good = porch.parse_look('```json\n{"parcels": 2, "carrier": "FedEx", "evidence": "purple  logo"}\n```')
        self.assertEqual(good, {"parcels": 2, "carrier": "fedex", "evidence": "purple logo"})
        self.assertEqual(porch.parse_look('{"parcels":0,"carrier":"ups","evidence":""}')["carrier"], "")
        for bad in ("", "no idea", '{"parcels": "many"}', '{"parcels": true}'):
            with self.assertRaises(ValueError):
                porch.parse_look(bad)

    def test_returns_digest_once_on_saturday(self):
        feed = {"returns": [{"order_id": "1", "items": ["Lamp", "Bulb"], "return_by": "2026-12-28"},
                            {"order_id": "2", "items": ["Mug"], "return_by": "2027-01-31"},
                            {"order_id": "3", "items": ["Old"], "return_by": "2026-12-20"}]}
        sat = dt.datetime(2026, 12, 26, 10, 3, tzinfo=porch.TZ)
        returns = d.amazon_returns(feed, sat)
        self.assertEqual([r["name"] for r in returns], ["Lamp +1", "Mug"])
        self.p.returns_digest(returns, ts(25, 11))
        self.assertEqual(self.p.pending(ts(25, 11)), 0)
        self.p.returns_digest(returns, sat.timestamp())
        self.p.returns_digest(returns, sat.timestamp() + 300)
        self.assertEqual([(n["title"], n["message"]) for n in self.notices(sat.timestamp() + 301)],
                         [("Amazon returns closing: 1", "Mon Dec 28: Lamp +1.")])

    def test_page_and_summary(self):
        now = dt.datetime(2026, 12, 22, 15, tzinfo=porch.TZ)
        p = pkg("amazon", "T1", "today", "Secret Present", recipient="", url="https://example.com", source="amazon", order="1")
        p["sender"] = "Amazon"
        snap = {"updated": now, "fresh": True, "problems": [], "sources": {}, "packages": [p]}
        self.drop([p], ts(22, 14), saw(1))
        self.p.follow([p], ts(22, 14, 1))
        s = d.summary(snap, now, self.p)
        self.assertNotIn("Secret", d.to_json(s).decode())
        self.assertEqual(s["today_list"], ["Amazon package"])
        self.assertEqual(s["porch"]["last_carrier"], "probably Amazon")
        page = d.render(snap, now, self.p, d.amazon_returns({}, now)).decode()
        self.assertIn("Seen by the doorbell", page)
        self.assertIn("1 package on the porch since Today 2:00 PM", page)
        self.assertIn("Secret Present", page)


if __name__ == "__main__":
    unittest.main()
