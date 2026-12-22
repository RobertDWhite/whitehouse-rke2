# deliveries

What USPS, FedEx and UPS say is coming to the house, at
https://deliveries.internal.white.fm (internal only, no login).
`GET /api/packages` returns the same data as JSON; the n8n workflow
`homeDeliveries01` turns changes into chat messages. `GET /api/summary` is a
small fixed-shape version (counts and a few short lines) for Home Assistant's
REST sensor; its counts are null when the mailbox has not been read recently.

## Where the data comes from

The carriers' own notification mail, read from Gmail every 5 minutes with a
read-only token. None of the carriers' tracking APIs is used: they answer
questions about a number you already have, and since April 2026 USPS limits its
API to shippers and paid providers. The mail is what tells a recipient that a
package exists.

| Carrier | Needs | Gives |
| --- | --- | --- |
| USPS | Informed Delivery daily digest | every inbound number, once a day: due today, due in 1-2 days, label created. No delivery confirmation unless the per-package email alerts are on. |
| FedEx | Delivery Manager email notifications | sender, date, time window, out for delivery, delivered |
| UPS | My Choice email alerts to (or forwarded to) the same mailbox | the same as FedEx. Written without real samples: check it against the first real emails. |

Packages a carrier doesn't mail about (Amazon's own vans, for example) don't
show up.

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
- Tests, with made-up data: `python3 -m unittest discover -s apps/home/deliveries/src`
