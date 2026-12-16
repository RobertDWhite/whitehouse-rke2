# family-archive

A second, separate Immich for the digitized family archive: Grandma's photos,
albums, letters and cards, going back several generations. It has its own
database, Redis, users, people and face groups, so nothing mixes with the main
library in `apps/media/immich`.

https://archive.internal.white.fm (internal only, Immich's own login)

## What is shared and what is not

| Piece | Where |
|---|---|
| Server, workers, Postgres, Redis | own, in namespace `family-archive` |
| Thumbnails, previews, phone uploads | own PVC `immich-upload` (Longhorn, Retain, 200Gi) |
| Master scans | Synology `/volume1/Media/Family Archive`, read-only PV in `platform/storage/storage/family-archive` |
| Machine learning (faces, CLIP, OCR) | the main Immich's GPU service `immich-machine-learning.immich` |

The ML service is stateless, so sharing it doesn't mix libraries. Two
consequences:
- Upgrade both Immich instances together (same version in both kustomizations).
- Big ML jobs here share a queue slot on node-50 with the main library. If
  node-50 is off, face and search jobs wait; browsing still works.

The scans live outside the `Personal` share on purpose: Synology Drive syncs all
of `Personal` to the Mac, which can't hold hundreds of GB of TIFFs.

## First run

1. Open the site and create the admin account.
2. Administration → External Libraries → Create library, import path
   `/mnt/archive`. Leave scanning on. The library is read-only, so Immich can't
   change or delete the masters.
3. Administration → Settings → Machine Learning: leave the URL as configured.
   Turn on facial recognition. Lower "minimum recognized faces" to 1–2, because
   many relatives appear in only a few photos.
4. Phone captures: point the Immich app at this server (a separate login from
   the main Immich) for album pages and things the scanners can't take.

## Scan folder layout

Save scans to `\\synology\Media\Family Archive` over SMB:

    Family Archive/
      B03-A02/              box 3, album 2
        B03-A02-P014.tif    a whole album page
        B03-A02-P014-01.tif a photo cut from that page (pipeline output)
      B05-L/                box 5, loose prints (FastFoto)
        B05-L-0042.jpg
        B05-L-0042_b.jpg    the back of the same print

A back is the same name plus `_b` (FastFoto's convention). The flatbed's backs
follow the same rule so the two scanners match. XMP sidecars written by the
pipeline sit next to their image (`B05-L-0042.jpg.xmp`), where Immich reads them.

## Backups

- `immich-postgres-logical-backup` runs at 05:40 every night and keeps 30 days
  of dumps on `immich-postgres-backups`. The database holds the work that
  isn't in the files: names, face groups, albums, descriptions and date fixes.
- The masters are on the Synology and covered by its own backup.
