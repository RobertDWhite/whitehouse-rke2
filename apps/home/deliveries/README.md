# deliveries

What USPS, FedEx, UPS and Amazon say is coming to the house, at
https://deliveries.internal.white.fm (internal only, no login).
`GET /api/packages` returns the same data as JSON; the n8n workflow
`homeDeliveries01` turns changes into chat messages. `GET /api/summary` is a
small fixed-shape version (counts and a few short lines) for Home Assistant's
REST sensor; its counts are null when the mailbox has not been read recently.

## Where the data comes from

The carriers' own notification mail, read from Gmail every 5 minutes with a
read-only token. A Gmail filter files carrier mail (from ups.com,
usps.com, fedex.com or amazon.com) under the `Deliveries` label and skips the
inbox; the app reads that label together with the carrier senders
(`GMAIL_LABEL`), so mail the filter misses is still read. The filter itself is
set in Gmail's settings: the app's token is read-only and cannot change it. None of the carriers' tracking APIs is used: they answer
questions about a number you already have, and since April 2026 USPS limits its
API to shippers and paid providers. The mail is what tells a recipient that a
package exists.

| Carrier | Needs | Gives |
| --- | --- | --- |
| USPS | Informed Delivery daily digest | every inbound number, once a day: due today, due in 1-2 days, label created. Informed Delivery's package tracking notifications (email, on since 2026-12-23) add changes during the day: new dates and, once delivered, the time. usps.com refuses scripts, so mail is the only source. |
| FedEx | Delivery Manager email notifications | sender, date, time window, out for delivery, delivered |
| UPS | My Choice email alerts to (or forwarded to) the same mailbox | the same as FedEx. Written without real samples: check it against the first real emails. |

### Amazon

Amazon has no order API, and a cluster browser signing in hits Amazon's bot
check. Tally (`apps/home/tally`) already keeps a signed-in Amazon session for
order matching (you sign in once in the Tally app; it stores cookies, never the
password). Every 30 minutes it follows each recent order's Track package link
and keeps the status line, carrier and tracking number
(`GET /api/v1/amazon/shipments`). This app reads that every 5 minutes with a
`deliveries:read` token (`TALLY_TOKEN` in the secret; that scope can call only
this route).

- A tracking number a carrier also reported is one package: the carrier's
  record, labelled Amazon with the item name. Amazon's word replaces the
  carrier's only when it is newer and more definite (delivered, a problem, a
  date the carrier didn't give), so a USPS "probably delivered" becomes
  delivered once Amazon says so.
- Amazon's own drivers (TBA numbers) and smaller carriers appear only here,
  as carrier "Amazon", linked to the order.
- Returns, refunds and cancellations are left out.
- Return windows ("Eligible through ...") come from the same feed.
- If Amazon signs Tally out, or Tally stops answering, the page and Home
  Assistant say "Amazon: ..." instead of showing no Amazon packages.

### The front door (`src/porch.py`)

When Protect's package camera detects a package, Home Assistant saves snapshots
under `/local/porch/` and calls `POST /api/porch/drop`. The app then:

1. asks the local vision model (`qwen-router`) how many parcels are on the porch and
   whether a uniform, logo, vehicle or label shows the carrier;
2. weighs each carrier by what is due, its usual hours, and what was seen, and answers
   "probably FedEx", "FedEx or USPS", or "unexpected";
3. when a carrier confirms a delivery (FedEx to the minute, Amazon between two
   readings), matches it to the drop-off, corrects the guess and learns the hour.

- **Marked delivered but not seen** within 25 minutes of the stated time becomes an
  alert; for USPS it is a quiet "check the mailbox". The camera misses some
  deliveries, so it never marks a package delivered or undelivered.
- **Still on the porch**: `POST /api/porch/check` counts parcels again. Home Assistant
  calls it every 20 minutes while something is waiting, at dusk, before rain and when
  everyone leaves.
- **Notices** (confirmations, not seen, Saturday's Amazon return windows) wait in the
  database. `/api/summary` gives only their count; Home Assistant collects them with
  `POST /api/porch/notices` and sends them to one phone.
- **Private names**: `/api/summary`, `speech` and everything Home Assistant can put on
  a shared screen say "Amazon package", never the item. The POST answers can name
  items and need `PORCH_TOKEN` (also in Home Assistant's `secrets.yaml`). The page
  itself shows item names and photos to anyone on the LAN.
- If the app or the vision model is down, the phone still gets an alert: Home
  Assistant falls back to its plain one, and the app to matching without pictures.

## How it avoids wrong answers

- One record per tracking number, followed over time.
- Each USPS digest prints how many packages each section holds. If what was
  parsed differs, the page and the chat say so.
- A package that drops off the USPS digest is not called delivered. If it was
  due, it is "probably delivered"; in 40 days of real mail 3 of 47 such calls
  turned out to be late packages. If it had no date yet, it is on the way.
- A silent carrier or an unreadable mailbox is shown as a problem, not as zero
  packages.

## Operations

- Packages have no database: the last 45 days are re-read at start (about a minute).
  `porch.db` on the `deliveries-data` volume holds camera drop-offs (photos for 14
  days) and past arrival times; losing it loses only that history. Writes go to
  SQLite's log without a disk sync, because a sync on this storage can take
  seconds; the poll thread copies them in every few minutes.
- `11-secret.sops.yaml` holds a copy of brain-sync's Google OAuth client and
  refresh token (`gmail.readonly`). Revoking that grant stops both apps.
- Network policy: egress to the `tally` pods on 8080 (and 4143 for the mesh);
  Tally allows ingress from these pods only. Also `qwen-router` (8000, 4143) and
  Home Assistant (8123) for the snapshots.
- Tests, with made-up data: `python3 -m unittest discover -s apps/home/deliveries/src`
