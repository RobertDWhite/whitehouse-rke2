"""python3 -m unittest discover -s apps/home/deliveries/src   (all data is made up)"""
import base64
import datetime as dt
import unittest

import deliveries as d

SECTION_NAMES = {"today": "Expected Today", "soon": "Expected 1-2 Days",
                 "awaiting": "Awaiting From Sender", "outbound": "Outbound"}


def at(day, hour=8):
    return dt.datetime(2026, 12, day, hour, tzinfo=d.TZ)


def message(sender, subject, markup, when):
    return {"id": "x", "internalDate": str(int(when.timestamp() * 1000)), "payload": {
        "mimeType": "text/html", "body": {"data": base64.urlsafe_b64encode(markup.encode()).decode()},
        "headers": [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}]}}


def digest(day, miscount=0, **sections):
    rows = "<p>PACKAGES</p>"
    for key, title in SECTION_NAMES.items():
        items = sections.get(key, [])
        rows += f"<h3>{title}</h3><b>{len(items) + (miscount if key == 'today' else 0)}</b><i>item(s)</i>"
        for number, sender, eta in items:
            rows += f"<p>FROM:</p><p>{sender}</p><a>{number}</a><a>{number}</a>"
            rows += f"<p>Estimated Delivery on: {eta}</p>" if eta else ""
    inbound = sum(len(v) for k, v in sections.items() if k != "outbound") + miscount
    return d.parse_message(message(
        "USPS <USPSInformeddelivery@email.informeddelivery.usps.com>",
        f"Your Daily Digest for Mon, 12/{day} is ready to view",
        f'<span id="total-mailpieces">3</span><span id="total-packages">{inbound}</span>{rows}<p>Refer via Email</p>', at(day)))


def fedex(subject, day, extra="", number="100000000001"):
    return d.parse_message(message("FedEx <TrackingUpdates@fedex.com>", f"{subject} {number}",
                                   f"{extra}<p>Tracking ID</p><p>{number}</p><p>From</p><p>Toy Shop</p>"
                                   "<p>To</p><p>PAT EXAMPLE</p>", at(day)))


def one(parsed, now):
    packages = d.packages_from(parsed, now)
    assert len(packages) == 1, packages
    return packages[0]


N = "9400100000000000000001"


class Usps(unittest.TestCase):
    def test_sections_sender_and_eta(self):
        m = digest(21, today=[(N, "SHOP", "")], soon=[(N[:-1] + "2", "", "Wednesday, Dec 23")],
                   outbound=[(N[:-1] + "3", "", "")])
        self.assertEqual(m["digest"]["errors"], [])
        self.assertEqual(m["digest"]["mail"], 3)
        p = {x["number"][-1]: x for x in d.packages_from([m], at(21))}
        self.assertEqual((p["1"]["status"], p["1"]["sender"]), (d.TODAY, "SHOP"))
        self.assertEqual((p["2"]["status"], p["2"]["eta"]), (d.TRANSIT, "2026-12-23"))
        self.assertEqual(p["3"]["direction"], "outbound")

    def test_miscount_and_layout_change_are_reported(self):
        self.assertTrue(digest(21, miscount=1, today=[(N, "", "")])["digest"]["errors"])
        m = digest(21)
        m["digest"] = d.parse_digest("Your Daily Digest for Mon, 12/21", "<p>new design</p>", at(21))
        self.assertFalse(d.sources_from([m], at(21))["usps"]["ok"])

    def test_vanishing_while_awaiting_is_in_transit(self):
        self.assertEqual(one([digest(18, awaiting=[(N, "", "")]), digest(19)], at(19))["status"], d.TRANSIT)

    def test_label_never_used(self):
        days = [digest(n, awaiting=[(N, "", "")]) for n in range(8, 15)]
        days[-1]["digest"]["at"] = at(14, 7)  # digests do not arrive at the same minute
        self.assertEqual(one(days + [digest(15)], at(15))["status"], d.UNKNOWN)

    def test_due_then_gone_is_only_likely_delivered(self):
        first = digest(18, today=[(N, "", "")])
        self.assertEqual(one([first], at(18, 20))["status"], d.TODAY)
        self.assertEqual(one([first], at(19, 1))["status"], d.OVERDUE)
        self.assertEqual(one([first, digest(19)], at(19))["status"], d.LIKELY)

    def test_slipped_package_is_due_again(self):
        self.assertEqual(one([digest(18, today=[(N, "", "")]), digest(19),
                              digest(20, today=[(N, "", "")])], at(20))["status"], d.TODAY)

    def test_december_digest_with_january_eta(self):
        self.assertEqual(one([digest(31, soon=[(N, "", "Saturday, Jan 2")])], at(31))["eta"], "2027-01-02")

    def test_delivered_alert_beats_digest(self):
        alert = d.parse_message(message("USPS <auto-reply@usps.com>",
                                        f"USPS® Item Delivered, Front Door/Porch {N}", "", at(18, 14)))
        p = one([digest(18, today=[(N, "SHOP", "")]), alert], at(18, 15))
        self.assertEqual((p["status"], p["sender"]), (d.DELIVERED, "SHOP"))


class Fedex(unittest.TestCase):
    ETA = "<p>Estimated delivery date</p><p>Wed, 12/23/2026</p><p>Estimated between 11:00am and 3:00pm</p>"

    def test_life_cycle(self):
        way = fedex("Your shipment is on the way", 21, self.ETA)
        p = one([way], at(21))
        self.assertEqual((p["status"], p["eta"], p["window"], p["sender"], p["recipient"]),
                         (d.TRANSIT, "2026-12-23", "11:00am–3:00pm", "Toy Shop", "Pat"))
        self.assertEqual(one([way], at(23))["status"], d.TODAY)
        self.assertEqual(one([way], at(24))["status"], d.OVERDUE)
        done = fedex("Your shipment was delivered", 23, "<p>Delivered Date</p><p>Wed, 12/23/2026</p><p>1:53pm</p>"
                                                        "<p>Delivery location</p><p>Left at front door.</p>")
        p = one([way, done, fedex("Your shipment is out for delivery today", 24)], at(24))
        self.assertEqual((p["status"], p["window"], p["note"]), (d.DELIVERED, "1:53pm", "Left at front door"))

    def test_exception(self):
        self.assertEqual(fedex("Your shipment is delayed", 21)["event"]["status"], d.EXCEPTION)

    def test_unknown_wording_still_lists_the_package(self):
        e = fedex("Something new about your box", 21)["event"]
        self.assertEqual((e["status"], e["note"]), (d.TRANSIT, "Something new about your box"))


class Ups(unittest.TestCase):
    NUMBER = "1Z999AA10123456784"

    def test_check_digit(self):
        self.assertTrue(d.ups_number_ok(self.NUMBER))
        self.assertFalse(d.ups_number_ok(self.NUMBER[:-1] + "5"))

    def test_statuses(self):
        for subject, status in (("UPS Update: Package Scheduled for Delivery Tomorrow", d.TRANSIT),
                                ("UPS Update: Your Package Is Out for Delivery", d.TODAY),
                                ("Your UPS Package was delivered", d.DELIVERED),
                                ("UPS Delivery Notification, Tracking Number " + self.NUMBER, d.DELIVERED),
                                ("UPS Ship Notification, Tracking Number " + self.NUMBER, d.LABEL),
                                ("Your package could not be delivered", d.EXCEPTION)):
            m = d.parse_message(message("UPS <mcinfo@ups.com>", subject,
                                        f"<p>{self.NUMBER}</p><p>Scheduled Delivery Date:</p><p>Tuesday, 12/22/2026</p>", at(21)))
            self.assertEqual((m["event"]["status"], m["event"]["eta"]), (status, "2026-12-22"), subject)


class Honesty(unittest.TestCase):
    def test_lookalike_sender_is_ignored(self):
        self.assertIsNone(d.parse_message(message("FedEx <x@notfedex.com>", "Your shipment is on the way", "", at(21))))

    def test_silent_carrier_and_stale_mailbox_are_problems(self):
        snap = d.snapshot([digest(21)], at(21, 8), "boom", at(21, 12))
        self.assertFalse(snap["fresh"])
        self.assertTrue(any("boom" in p for p in snap["problems"]))
        self.assertTrue(any(p.startswith("UPS:") for p in snap["problems"]))
        self.assertIn(b"out of date", d.render(snap, at(21, 12)))

    def test_unreadable_update_is_a_problem(self):
        m = d.parse_message(message("UPS <mcinfo@ups.com>", "Your package is arriving today", "<p>no number</p>", at(21)))
        self.assertFalse(d.sources_from([m], at(21))["ups"]["ok"])

    def test_page_escapes_mail_content(self):
        m = digest(21, today=[(N, "&lt;script&gt;x", "")])
        self.assertNotIn(b"<script", d.render(d.snapshot([m], at(21), "", at(21)), at(21)))


class Summary(unittest.TestCase):
    def test_counts_and_lines(self):
        parsed = [digest(21, today=[(N, "TOY SHOP", "")], soon=[("9400100000000000000002", "Book . Store", "Tuesday, Dec 22")]),
                  fedex("Your shipment was delivered", 21, "<p>Delivered Date</p><p>Mon 12/21/2026 10:01 AM</p>",
                        number="100000000002")]
        s = d.summary(d.snapshot(parsed, at(21), "", at(21)), at(21))
        self.assertEqual((s["today"], s["coming"], s["delivered_today"], s["mail_today"]), (1, 1, 1, 3))
        self.assertEqual(s["today_list"], ["USPS · Toy Shop"])
        self.assertEqual(s["coming_list"], ["USPS · Book.Store · Tomorrow"])

    def test_stale_mailbox_gives_no_counts(self):
        s = d.summary(d.snapshot([digest(21, today=[(N, "Toy Shop", "")])], at(21, 8), "boom", at(21, 12)), at(21, 12))
        self.assertIsNone(s["today"])
        self.assertEqual(s["today_list"], [])
        self.assertTrue(s["problems"])


if __name__ == "__main__":
    unittest.main()
