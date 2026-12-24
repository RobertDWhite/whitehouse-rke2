# Image scanning

Used by `.github/workflows/image-scan.yml`.

- `list-images.py [root] [--prefix P] [--exclude P]`: image references in the
  manifests (string `image:` fields plus kustomize `images:` overrides).
- `scan-changed.sh <base-ref>`: PR gate. Runs `trivy config` on changed
  Dockerfiles, `trivy image` on their final-stage base, and `trivy image` on
  references the PR adds. Fails on fixable CRITICAL findings
  (`--ignore-unfixed`) or an end-of-life base OS (which `--ignore-unfixed`
  would otherwise hide). Internal-registry images are skipped.
- `weekly-report.py`: reads references on stdin and prints a Markdown report
  (fixable CRITICAL/HIGH counts, EOSL flag, top critical CVEs).

Run locally (bash 4+, trivy, jq, PyYAML):

```sh
bash scripts/image-scan/scan-changed.sh origin/main
python3 scripts/image-scan/list-images.py --prefix ghcr.io/robertdwhite/ \
  | python3 scripts/image-scan/weekly-report.py
```

A false positive in a Dockerfile can be silenced in place with a
`# trivy:ignore:<ID>` comment above the instruction, with a reason.

Private `ghcr.io/robertdwhite` packages need an Actions secret
`GHCR_READ_TOKEN` (a token with `read:packages`); without it they are listed
as not scanned. `registry.internal.white.fm` is not reachable from
GitHub-hosted runners, so internal images are not covered by CI.
