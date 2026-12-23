# brain

Namespace for the second-brain pipeline. The vault itself is the private
Forgejo repo `WhiteHouse/brain` (https://git.internal.white.fm/WhiteHouse/brain).

Nothing in this directory should describe what is *in* that repo. Folder
names, source repos, routing rules and other data-specific settings live in the
SOPS secrets or in the brain repo itself.

## brain-sync

`sync/brain_sync.py` (standard-library Python, shipped as a ConfigMap) renders
five sources into that repo as Markdown: Meerkat and Riffado every 2 minutes,
HubSpot, Google Calendar and Gmail every 10.

| Source | Repo path | What |
| --- | --- | --- |
| Meerkat | `Meerkat/People/<Name>.md` | One note per contact: details, relationships (as `[[wikilinks]]`), notes, activities, reminders. |
| Riffado | `Riffado/<year>/<date> <title>.md` | One note per recording: summary, key points, action items, full transcript. |
| HubSpot | `$HUBSPOT_DIR/{Companies,Contacts,Deals}/<Name>.md` | One note per record, linked to each other, with a timeline of logged notes, calls, meetings and tasks. Meeting passwords and dial-in PINs are redacted. |
| Google Calendar | `$CALENDAR_DIR/<year>/<date> <title>.md` | One note per event on every calendar of the account, 90 days back to 60 ahead (single instances of recurring events; one note when an event is on several calendars). Time, location, organizer, attendees linked to their entity pages, description. Declined, cancelled and free/busy-only events are skipped, as are titles and copies filtered in `.brain/google.json`; notes older than the window are kept. |
| Gmail | `$EMAIL_DIR/<year>/<date> <subject>.md` | One note per thread (filed by its first message) where another participant is a known entity: an `emails` address of an entity page, or a `domains` entry of a company/business (public mail domains and no-reply senders don't count), plus what `.brain/google.json` adds or removes. Messages oldest first with From/To/Cc, plain text (HTML converted), quoted replies and obvious signatures stripped, each capped at `EMAIL_MAX_CHARS` (4000); attachment names only. |

It also mirrors Forgejo repos listed in the brain repo's `.brain/mirrors.json`
(`{"mirrors": [{"repo": "owner/name", "dest": "Folder/In Brain"}]}`) into
those folders every `MIRROR_INTERVAL_SECONDS` (300): when a source's default
branch moves, the folder is replaced with that tree (any file type, minus
`.github` and `.DS_Store`) plus `.source-commit`, in one commit labeled
`mirror <repo> <sha>`. The folder is one-way: edit the source repo, since
anything else in it is deleted. `dest` may not be under `.brain/` or
`$ENTITIES_DIR`. The `brain-sync` user needs read access to each source repo
(collaborator, Read); a repo it can't read is logged and skipped. Mirrors run
before entities, so mirrored notes count as mentions. This is separate from
the GitHub `repo-mirror` CronJob below.

It also builds `$ENTITIES_DIR` (default `Entities/`): one page per person,
company, business and property, discovered from the records above, from notes
whose frontmatter has `type: person|company|business|property`, and from the
optional config `.brain/entities.json` in the brain repo (`folder_sources`,
extra `entities`, `aliases`, `merge`, `ignore`, `no_match`,
`min_alias_length`). Each page links its records, related entities and every
note that mentions it (multi-word names, domains and explicitly listed
aliases; ambiguous aliases are skipped). A person lists one role per
organization, taken from each record that names one. CRM contacts with no
person behind them (the name is an email address, a role such as "Support",
or the organization itself) get no page. It rebuilds from one repo archive
when `main` moves, at most every `ENTITY_INTERVAL_SECONDS` (600).

Each cycle renders every file it owns, compares git blob hashes with the repo,
and pushes only the differences as a single commit through Forgejo's
change-files API (author `brain-sync`). It only ever touches the folders above and the entities folder;
everything else in the repo is yours. Generated files say so at the top; edit
the source app, not the note. A record deleted at the source is deleted from
the repo.

It also publishes in the other direction: each folder `Pages/<site>/` in the
brain repo is the source of truth for `https://<site>.pages.internal.white.fm/`.
When a folder's git tree changes, brain-sync deploys it through the pages MCP
`deploy_site` tool (replacing the whole site), and it redeploys every 30 minutes
so edits made straight to the pages host don't stick. Removing a folder does not
delete the site; sites without a folder are untouched.

Each entity rebuild also builds a link graph of the repo: every Markdown note
as a node, every `[[wikilink]]` or relative `.md` link between two notes as an
undirected edge, resolved the way Obsidian does. Only note paths, folders and
dates are included, never note text. brain-sync keeps it in memory and serves
it as `GET /graph.json` (gzip, ETag). The HTTPRoute
`apps/ai/pages/57-httproute-graph.yaml` exposes that one path on
`graph.pages.internal.white.fm`, whose viewer is a `Pages/` site, so the data is
always current and never goes through the pages host or its git mirror.

Two optional files in the brain repo (not here) tune how recordings render;
editing either re-renders every recording once:

- `.brain/routes.json`: `[{"note": "<repo path without .md>", "match":
  ["<regex>", ...], "ids": ["<recording id>"], "tags": ["<tag>"]}]`. A recording
  whose title, summary or transcript matches a regex (case-insensitive), or
  whose id is listed, gets a `**Related:**` link to `note` plus the tags.
- `.brain/corrections.json`: `{"<misheard>": "<correct>"}`, whole-word,
  case-insensitive replacements applied to recording titles, summaries and
  transcripts before rendering and routing.

Free text from HubSpot, events and mail goes through one redaction pass:
meeting passwords and `pwd=` URL parameters, passcodes, PINs, meeting ids,
one-tap dial strings, and in mail also one-time/verification codes.

Google access is read-only (`gmail.readonly`, `calendar.readonly`); nothing is
ever modified. Gmail is incremental: each cycle lists the threads of the last
`lookback_days` (default 180, minus the excluded categories), and only threads
that are new or whose `historyId` moved get looked at (metadata first, the full
thread only when it matches). At most `GMAIL_MAX_FETCH` (150) thread fetches per
cycle, so a backfill spreads over several cycles and commits; per-minute quota
errors are retried with backoff. Matched threads are tracked in
`$EMAIL_DIR/.index.json` (path, historyId, participants); participants of
threads that don't match stay in memory only, never in the repo. A thread note
re-renders when its history moves or when the entity pages its participants
link to change. Threads that age out of the window are kept while they still
match; ones deleted or excluded inside the window are removed.

`.brain/google.json` in the brain repo (all keys optional; content filters
live there, not here):

```json
{
  "include_domains": [], "include_addresses": [],
  "exclude_domains": [], "exclude_addresses": [],
  "exclude_labels": ["CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "CATEGORY_UPDATES",
                     "CATEGORY_FORUMS", "SPAM", "TRASH"],
  "lookback_days": 180,
  "exclude_calendars": [],
  "calendar_future_days": {},
  "exclude_event_titles": [],
  "calendar_copy_suffixes": [],
  "self_addresses": []
}
```

`include_*` pull a thread in like an entity match; any participant in
`exclude_*` keeps the whole thread out. `exclude_labels` takes label ids or
names; a thread is skipped when every message carries one of them.
`exclude_calendars` takes calendar ids or names. `calendar_future_days` maps
calendar ids or names to a shorter look-ahead in days (at most
`CALENDAR_FUTURE_DAYS`); that calendar is still read over the whole window, so
copies of its later events are still recognised, but notes for its events past
the cut-off are not written (existing ones are removed). `exclude_event_titles` takes
regexes (case-insensitive, searched in the title). `calendar_copy_suffixes`
lists title endings that a calendar-sync tool appends when it copies events
from one calendar onto another: such a copy is dropped when an event with the
same start and the title minus the suffix is on another calendar, even one
that was itself skipped (declined, working location). The mailbox's own addresses
(the account, its send-as aliases, `self_addresses`) never count as a match,
render as "Me", and don't count as entity mentions.

Calendar and mail notes list participant addresses in their frontmatter
(`attendees`, `participants`, `organizer`); entity pages count a note as a
mention when one of those addresses belongs to the entity, even if the name
isn't in the text. Entities in `.brain/entities.json` may carry `emails` and
`domains` too.

It also writes back into Meerkat, so the brain is visible from a contact's
page there (`MEERKAT_WRITEBACK=0` turns it off). After each entity rebuild, for
every person entity backed by a Meerkat contact:

- one **summary note** on the contact: links to the entity page (`BRAIN_UI`)
  and other records, mention counts and last date per top-level folder,
  upcoming and the `MEERKAT_RECENT` (12) most recent mentions. It's updated in
  place when it changes, never duplicated.
- one **activity** per past meeting or recording that mentions them (notes
  under `MEERKAT_ACTIVITY_DIRS`, default `$CALENDAR_DIR,Riffado`), shared by
  every contact it mentions, with the recording summary and links. Names in the
  optional `meerkat_no_activities` list in `.brain/entities.json` (e.g. the
  repo owner) get the summary note but no activities.

At most `MEERKAT_WRITEBACK_MAX` (60) Meerkat writes per run, so a backfill
spreads over several runs. Nothing is ever deleted in Meerkat.

No loop: the summary note starts with `[brain] ` and every activity ends with a
`[brain:<id>]` line (the id is a hash of the calendar event or recording id).
Rendering `Meerkat/People/` skips marked notes and activities, so write-back
never reaches the repo or the entity mentions, and the markers are how the next
run finds what it wrote. Remove the marker from one in Meerkat and brain-sync
treats it as yours (and writes a new one).

Riffado recordings are only re-fetched when their `updated_at` or
transcript/summary flags change (tracked in `Riffado/.index.json`), with a full
re-render every 6 hours. `POST /trigger` on the service (port 8080) runs a cycle
immediately, so a Riffado webhook pointed at
`http://brain-sync.brain.svc.cluster.local:8080/trigger` makes new transcripts
show up within seconds instead of within 2 minutes.

`GET /events?start=<ms>&end=<ms>` (bearer `EVENTS_TOKEN`) returns the timed
calendar events overlapping that span from the last calendar read, with the
same filters as the notes. n8n uses it to name recordings (`brainRecNames001`).

### Credentials and settings (`11-secret.sops.yaml`)

- `FORGEJO_TOKEN`: token of the Forgejo user `brain-sync` (restricted account,
  write collaborator on `WhiteHouse/brain` only, scope `write:repository`).
- `MEERKAT_TOKEN`: Meerkat API token (same one meerkat-mcp uses).
- `PAGES_MCP_TOKEN`: the pages MCP bearer token (same value as
  `apps/ai/pages/11-secret.sops.yaml`).
- `RIFFADO_TOKEN`: read-only Riffado API key named "brain-sync (Forgejo brain
  repo)"; revoke it under Riffado Settings -> API Keys.
- `HUBSPOT_TOKEN`: HubSpot service key with CRM read scopes (contacts,
  companies, deals, notes, calls, meetings, tasks). Copy in 1Password vault
  RKE2. Rotate it in HubSpot under Development -> Keys -> Service keys.
- `HUBSPOT_DIR`, `HUBSPOT_TAGS`: target folder in the brain repo and extra
  tags (comma-separated) for HubSpot notes.
- `BLUEBUBBLES_URL`, `BLUEBUBBLES_PASSWORD`: used by brain-messages (below).
- `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`: the OAuth client (1Password,
  vault RKE2). `GOOGLE_REFRESH_TOKEN`: refresh token for the mailbox with
  scopes `gmail.readonly` and `calendar.readonly` only (1Password item
  "Google brain-sync (Gmail+Calendar read-only)"). Revoke it in the Google
  account under Security -> Third-party connections. Without these the Google
  sources are skipped.
- `EVENTS_TOKEN`: bearer token for `/events` (same value as
  `BRAIN_EVENTS_TOKEN` in `apps/misc/n8n/10-secret.sops.yaml`).
- `GOOGLE_ACCOUNT`: the mailbox address (for Gmail links and "Me").
  Optional: `CALENDAR_DIR` (default `Calendar`), `EMAIL_DIR` (default `Email`),
  also read by brain-briefing.

### Ops

```sh
kubectl -n brain logs deploy/brain-sync --tail=50
kubectl -n brain exec deploy/brain-sync -- python3 -c \
  "import urllib.request as u; u.urlopen(u.Request('http://localhost:8080/trigger', method='POST'))"
```

Metrics: `brain_sync_last_success_timestamp_seconds{source}` (`google` covers
calendar and mail), plus content counts from each link-graph build: `brain_notes{group}`,
`brain_note_links`, `brain_notes_unlinked`, `brain_notes_dated_within{days}`,
`brain_entities`, `brain_entity_mentions`. Grafana dashboard **Brain** (`brain.json`); alerts
`BrainSyncStale` and `BrainSyncDown` in `cluster-alerts.yml`.

## brain-mcp

Read-only MCP server over the brain repo, for agents:
`https://brain-mcp.internal.white.fm/mcp` (streamable HTTP, JSON responses,
`Authorization: Bearer <MCP_TOKEN>`). Only `/mcp` is routed through the
gateway (listener `https-internal-white-fm`); `/healthz` stays in-cluster.

- `mcp/git-sync.sh` (sidecar, `alpine/git`) keeps a full clone of the repo in an
  emptyDir and fetches every 60 s. After each new commit it writes
  `/work/meta/HEAD` and a per-file last-commit index (`git log --name-only`).
- `mcp/brain_mcp.py` (stock `python` image, standard library only) reloads every
  Markdown file into memory when `HEAD` changes (well under a second) and serves:
  `search(query, path_prefix?, limit, regex?)`, `read_note(path, max_chars,
  offset)`, `get_entity(name, kind?)` (exact name/alias match against
  `Entities/{People,Companies,Businesses,Properties}/`, case-insensitive, else
  fuzzy candidates), `list_recent(path_prefix?, days, limit, sort=modified|date)`,
  `outline(path)`, `list_dir(path)`, `repo_status()`. No write tools.
- Server instructions point clients at the repo's own `CLAUDE.md`, entity pages
  first, and `[[path]]` citations.

Secret `13-mcp-secret.sops.yaml` (`brain-mcp`):

- `FORGEJO_TOKEN`: token `brain-mcp` of Forgejo user `brain-sync`, scope
  `read:repository` only. Revoke it in Forgejo (as admin, user `brain-sync` ->
  Settings -> Applications) or mint a new one with
  `forgejo admin user generate-access-token --username brain-sync --token-name
  brain-mcp --scopes read:repository --raw`.
- `MCP_TOKEN`: bearer token for every client except ZeroClaw (local mcpproxy:
  Claude, Codex, OpenCode). It gets a restricted view: no notes under
  `RESTRICTED_HIDE` (default `Messages`, the iMessage threads), and no lines that
  link into them, in search, read_note, get_entity, list_recent and list_dir.
- `MCP_FULL_TOKEN`: the full view, held only by ZeroClaw's mcp-gateway
  (`apps/ai/mcp-gateway`, `auth-brain`). Since 2026-12-23 iMessage content is for
  ZeroClaw only. Graphiti ingest also skips `Messages/*` (`EXCLUDE_GLOBS`).

Register with Claude Code:

```sh
sops -d apps/ai/brain/13-mcp-secret.sops.yaml | grep MCP_TOKEN
claude mcp add --transport http --scope user brain \
  https://brain-mcp.internal.white.fm/mcp \
  --header "Authorization: Bearer <MCP_TOKEN>"
```

```sh
kubectl -n brain logs deploy/brain-mcp -c git-sync --tail=20
kubectl -n brain logs deploy/brain-mcp -c brain-mcp --tail=20
```
## brain-briefing

CronJob (06:30 America/New_York) that writes a daily note to
`Briefings/<year>/<date>.md` in the brain repo (script: `briefing/briefing.py`,
standard-library Python) and pushes a short summary with a link to it to ntfy
and a fuller one to the Brain Matrix room (see below).

It downloads one archive of the repo and lists, each item linked to its note:
today's calendar, email awaiting a reply, reminders due or overdue and coming up, birthdays in the next 14 days, open CRM
tasks and deals changed in the last 24h or closing soon (from `$HUBSPOT_DIR`),
action items from recordings of the last 7 days, agent sessions of the last
24h, and the entities with the most new mentions in the last 7 days. CRM items
more than `STALE_DAYS` (30) overdue go in a short backlog list (`STALE_LIST`, 10) under each section. Windows and limits
are env vars at the top of the script.

- Top priorities: optional. `LLM_URL` (OpenAI-compatible base) and `LLM_MODEL`
  point at qwen-flash; if unset or failing, the section is left out.
- Calendar and email: read from the notes brain-sync writes. Calendar lists
  today's events on every calendar (time, location, linked attendees) plus
  tomorrow's before `EARLY_HOUR` (10). Email lists threads whose last message
  arrived in the last `EMAIL_HOURS` (24) from a known entity and not from me.
  A folder brain-sync has never written says "Not connected yet".
- Notification: ntfy topic `NTFY_TOPIC` from `13-briefing-secret.sops.yaml`
  (secret `brain-briefing`). ntfy has no auth, so the topic name is the only
  thing protecting it: keep it random. The push carries counts only, unless
  `NTFY_INCLUDE_PRIORITIES=1`.
- Matrix: `MATRIX_WEBHOOK_URL` (same secret) is the Brain room's Hookshot hook.
  That room is end-to-end encrypted, so its post also lists the priorities and
  the first `MATRIX_ITEMS` (5) calendar entries, due reminders, birthdays,
  closing deals and action items.
- Credentials: `FORGEJO_TOKEN` and `HUBSPOT_DIR` from `brain-sync-env`; commits
  as `brain-sync`. Re-running on the same day rewrites that day's note.

Run now: `kubectl -n brain create job --from=cronjob/brain-briefing briefing-manual`.
Preview without writing: run the script with `DRY_RUN=1` (and optionally
`BRIEFING_DATE=YYYY-MM-DD`).

## brain-messages

CronJob (every 10 min) that renders selected iMessage conversations into the
brain repo (script: `messages/messages_sync.py`, standard-library Python),
read from the BlueBubbles server on the Mac mini:

| Repo path | What |
| --- | --- |
| `Messages/People/<name>/<year>/<year-month>.md` | One note per month of the 1:1 conversations with a listed person (all their phone numbers and addresses merged). |
| `Messages/Groups/<group>/<year>/<year-month>.md` | One note per month of a group chat. Unnamed groups are called `Group - <first names> (<short id>)`. |

Each note has frontmatter (`source: imessage`, `name`, `type: person|group`,
`month`, `message_count`, `participants` for groups), then the messages by day
(`### YYYY-MM-DD (Weekday)`, `- HH:MM **Sender:** text`, America/New_York).
Your own messages are `Me`; other senders are named from the Mac's Contacts and
linked to their `Entities/People/` page when one exists. Attachments show as
`[attachment: <file name>]`; reactions and unsent messages are left out.
One-time/verification codes, passwords, API keys, SSNs and card numbers are
redacted.

What is synced is decided only by `.brain/messages.json` in the brain repo,
read every run; nothing else is fetched or written:

```json
{
  "people": [{"name": "<note name>", "contact": "<name in Mac Contacts>", "handles": ["<optional phone or iMessage email>"]}],
  "groups": [{"name": "<note name>", "chat": "<group chat name>"}],
  "since": null,
  "include_groups_with_people": false,
  "add_to_meerkat": false,
  "meerkat_circle": "<circle>"
}
```

- `people`: the contact's phone numbers and email addresses select their 1:1
  chats; `handles` adds numbers or iMessage emails directly (for someone who
  isn't in Contacts, or who uses an extra handle). `groups`: group chats by exact name. `since`: ISO date, or `null` for
  all history.
- `include_groups_with_people`: also sync every group chat that includes a
  listed person.
- `add_to_meerkat`: every member of a synced chat who is in the Mac's Contacts
  and not yet in Meerkat (matched by phone, email or name) is created there with
  the circle `meerkat_circle` (default `iMessage`; `null` or `""` for no
  circle), at most `MEERKAT_MAX_CREATES` (50) per run.
  Existing Meerkat contacts are never modified. Message rendering waits (up to
  30 min) for the new contacts' entity pages so names get linked.

Removing an entry removes its folder. `Messages/.index.json` keeps a cursor per
thread; a thread is only fetched again when the chat list shows a newer message,
and then only from the start of that month. The first runs backfill history in
chunks of `MAX_MESSAGES_PER_RUN` (20000) messages, cut at month boundaries, so
each commit stays small. If BlueBubbles is down the run logs a warning and the
next one retries. Commits as `brain-sync`.

- Credentials (`brain-sync-env`): `FORGEJO_TOKEN`, `MEERKAT_TOKEN`,
  `BLUEBUBBLES_URL` and `BLUEBUBBLES_PASSWORD` (the BlueBubbles server password,
  same as hermes uses).
- Network: the brain namespace has no egress policy; the server is
  `10.100.0.70:1234`.

Run now: `kubectl -n brain create job --from=cronjob/brain-messages messages-manual`.
Preview without writing: run the script with `DRY_RUN=1 OUT_DIR=/tmp/out`
(renders into that directory and keeps its own index there).

## brain-imports

CronJob `brain-imports` (`56-imports-cronjob.yaml`, at :15 and :45) runs import
scripts that live in the brain repo itself, for sources that have no API worth
a brain-sync module (script: `imports/brain_imports.py`, standard-library
Python). What runs is decided only by `.brain/imports.json` in the brain repo:

```json
{"imports": [{"script": "<folder>/<path>.py", "dest": "<folder>", "reads": ["<path>"]}]}
```

- `dest`: the folder the script owns. Not `.brain/`, `$ENTITIES_DIR` or `Pages/`.
- `script`: must be inside `dest`; run as `python3 -I <script>` from a copy of
  the repo that holds only `dest` and the `reads` paths.
- `reads`: other repo paths the script may read (optional).

One pod runs three containers in turn, so code from the brain repo never shares
a container with a token:

| Step | Secrets | Does |
| --- | --- | --- |
| `fetch` (init) | `FORGEJO_TOKEN` | Downloads `main` and copies each import's `dest` and `reads` into an emptyDir. |
| `run` (init) | none | Runs each script (`SCRIPT_TIMEOUT_SECONDS`, 1500). It may use the network and qwen-flash (`LLM_URL`, `LLM_MODEL`). |
| `commit` | `FORGEJO_TOKEN` | Replaces `dest` in the repo with what the script left there, as one commit labeled `import <dest>`. |

A script that exits non-zero or times out changes nothing. If `dest` changed in
the repo while the script ran (e.g. a hand edit), that import is skipped and
the next run retries. Imported notes count as entity mentions like any other
note. Commits as `brain-sync`.

Run now: `kubectl -n brain create job --from=cronjob/brain-imports imports-manual`.

## Brain Matrix room

Private, end-to-end encrypted room "Brain" (`!izMvHnoMYeLtxUakoz:white.fm`) with
one Hookshot generic hook, `brain`, whose transform is
`apps/social/matrix-stack/hookshot/transforms/brain.js`. Two senders use it:

- A Forgejo push webhook on `WhiteHouse/brain` (repo Settings -> Webhooks,
  type Forgejo, push events, in-cluster URL
  `http://matrix-hookshot.matrix.svc.cluster.local:9000/webhook/<hookId>`).
  Every push becomes one message: commit subjects plus changed notes grouped by
  folder (`Meerkat/People`, `Entities/People`, the repo mirror's folder, hand
  edits...), each linked. Forgejo may only call that host because of
  `FORGEJO__webhook__ALLOWED_HOST_LIST`.
- brain-briefing, every morning (above).

NetworkPolicy `allow-brain-to-hookshot` (platform/policy/network-policies/matrix.yaml)
admits both. The hookId is a bearer credential: rotate it with
`apps/social/matrix-stack/hookshot/rotate-webhook.sh`, then update the Forgejo
webhook and `MATRIX_WEBHOOK_URL`.

## repo-mirror

CronJob (every 15 min) that mirrors a private GitHub repo into a folder of the
brain repo (script: `repo-mirror/mirror.sh`).

- It checks the upstream head with `git ls-remote` and does nothing unless it
  moved past the commit recorded in `$DEST_DIR/.source-commit`.
- On a change it replaces the folder with the upstream tree (minus `.git`,
  `.github` and `.DS_Store`) and pushes one commit as `repo-mirror`. Only that
  folder is checked out (sparse, blobless clone), so nothing else in the repo
  is touched.
- GitHub access: a read-only deploy key on the source repo only (revoke under
  that repo's Settings -> Deploy keys). `repo-mirror/known_hosts` pins
  github.com's ed25519 host key, checked against `api.github.com/meta`.
- Forgejo access: `brain-sync` bot token.
- Secret `12-repo-mirror-secret.sops.yaml`: `deploy-key`, `FORGEJO_TOKEN`,
  `SRC_REPO` (ssh URL), `DEST_DIR` (folder in the brain repo), `MIRROR_LABEL`
  (commit message prefix).

The folder is a one-way mirror: edit the source repo, not the brain repo. Run
now: `kubectl -n brain create job --from=cronjob/repo-mirror repo-mirror-manual`.

## brain-nas-sync

CronJob (every 15 min) that copies the brain repo to the Synology under
`Personal/Brain/` (PV `pv-brain-nas`, NFS like Forgejo's dumps): `brain.git`
is a bare mirror with every ref and the full history, `brain/` a checkout of
`main` for browsing and for the NAS's own backup jobs (e.g. Hyper Backup
off-site). Both are read-only copies; Forgejo stays the source of truth. It
uses brain-sync's Forgejo token. Run now:
`kubectl -n brain create job --from=cronjob/brain-nas-sync brain-nas-sync-manual`.
