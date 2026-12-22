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
| USPS | Informed Delivery daily digest | every inbound number, once a day: due today, due in 1-2 days, label created. No delivery confirmation unless the per-package email alerts are on. |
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
- If Amazon signs Tally out, or Tally stops answering, the page and Home
  Assistant say "Amazon: ..." instead of showing no Amazon packages.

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

- No volume or database: the last 45 days are re-read at start (about a minute).
- `11-secret.sops.yaml` holds a copy of brain-sync's Google OAuth client and
  refresh token (`gmail.readonly`). Revoking that grant stops both apps.
- Network policy: egress to the `tally` pods on 8080 (and 4143 for the mesh);
  Tally allows ingress from these pods only.
- Tests, with made-up data: `python3 -m unittest discover -s apps/home/deliveries/src`
