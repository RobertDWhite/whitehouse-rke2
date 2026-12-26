# family-archive

A second, separate Immich for the digitized family archive: Grandma's photos,
albums, letters and cards, going back several generations. It has its own
database, Redis, users, people and face groups, so nothing mixes with the main
library in `apps/media/immich`.

- https://archive.internal.white.fm: Immich (internal only, its own login)
- https://family.internal.white.fm: the family app, same accounts (`90-app.yaml`)
- https://familyarchive.white.fm: the same app from the internet, signed in through Authentik

## What is shared and what is not

| Piece | Where |
|---|---|
| Server, workers, Postgres, Redis | own, in namespace `family-archive` |
| Thumbnails, previews, phone uploads | own PVC `immich-upload` (Longhorn, Retain, 200Gi) |
| Scans | Synology share `FamilyArchive` (`/volume2/FamilyArchive`), PVs in `platform/storage/storage/family-archive` |
| Catalog (dates, evidence, transcribed writing) | own Postgres `catalog-postgres`, not Immich's |
| Ingest worker | `85-ingest.yaml`, source `git.internal.white.fm/robert/family-archive` |
| Family app | `90-app.yaml`, same image as the ingest worker; share mounted read-only |
| Vision model | `qwen-flash` on the GB10, then `qwen-router`; nothing leaves the network |
| Machine learning (faces, CLIP, OCR) | the main Immich's GPU service `immich-machine-learning.immich` |

The ML service is stateless, so sharing it doesn't mix libraries. Two
consequences:
- Upgrade both Immich instances together (same version in both kustomizations).
- Big ML jobs here share a queue slot on node-50 with the main library. If
  node-50 is off, face and search jobs wait; browsing still works.

The scans live outside the `Personal` share on purpose: Synology Drive syncs all
of `Personal` to the Mac, which can't hold hundreds of GB of TIFFs. Only
`FamilyArchive/Inbox` is synced, and it empties itself.

## How a scan gets here

    scanning Mac --Synology Drive--> FamilyArchive/Inbox/<box or album>/
      ingest: check, number (FA-000123), rename into Originals/   (untouched scan)
              vision model: kind, writing, date evidence -> catalog
              Library/<batch>/FA-000123.jpg + .xmp                (what Immich sees)
      Immich: external library /mnt/archive = Library, asked to scan by the worker

- A front, its back (`_b`) and FastFoto's enhanced copy (`_a`) are one item.
  Only the front goes to Immich; the writing on the back is in its caption.
- Flatbed scans with consecutive numbers are compared by the vision model. A clear front
  and back are joined; unclear ones become a question in the app ("Fronts and backs").
- Dates are ranges with a reason. Immich gets the middle of the range and a tag:
  `Date/From label`, `Date/Written on item`, `Date/Estimated`, `Date/Needs a date`.
  Estimates from looks alone can be a decade out.
- Files that can't be filed land in `Inbox/_Needs Attention` with a `- why.txt`.
- Date and caption fixes made in Immich go into the `.xmp` and are never overwritten.
  That needs a writable mount: on a read-only one Immich drops them silently.
  Immich mounts only `Library`, so it can't touch `Originals`.

## Naming faces

Immich finds and groups the faces. The app reads them every two minutes, suggests
people from the family tree, and sends names and dates decided there back to Immich.
The tree is a GEDCOM file loaded in the app's Settings and kept in the catalog, not
here: this repository is public. The app's API key (`family-app` in the admin's
account) can read assets and faces and change names, dates and tags. It also has
`asset.delete`, which Immich requires for taking photos out of the trash; the app never deletes.

## Settings kept here, not in the web UI

`IMMICH_CONFIG_*` in `05-config.yaml` sets the ML address and the minimum of two
photos per person. Immich shows them as locked.

The library id in `85-ingest.yaml` is the library named "Family archive". Its API
key (`ingest` in the admin's account) can only read and scan libraries. If either
is recreated, update `85-ingest.yaml` and `11-ingest-secret.sops.yaml`.

## Backups

- `catalog-backup` (05:50) dumps the catalog to `FamilyArchive/Catalog backups`, 30 days.
- `immich-postgres-logical-backup` (05:40) keeps 30 days of dumps on
  `immich-postgres-backups`: people's names, face groups and albums.
- **The scans have no offsite copy yet.** Volume 2 is a mirrored pair, but Hyper
  Backup only covers `Personal`. Add `FamilyArchive` to a Hyper Backup task.
