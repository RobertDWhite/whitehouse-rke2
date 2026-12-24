#!/usr/bin/env bash
# Trivy gate for pull requests: scans what a PR changes and fails on fixable
# CRITICAL vulnerabilities.
#
#   1. Each changed Dockerfile: `trivy config` (CRITICAL misconfigurations) and
#      `trivy image` on its final-stage base image.
#   2. Container images that the PR adds to the manifests (references listed by
#      list-images.py on the PR head but not on the base).
#
# Images in the internal registry are skipped: hosted runners cannot reach it.
# Usage: scan-changed.sh <base-ref>   (e.g. origin/main)
set -uo pipefail

BASE_REF="${1:?base ref required}"
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"

SKIP_RE='^(registry\.internal\.white\.fm|registry\.white\.fm)/'
TRIVY_IMAGE_ARGS=(--severity CRITICAL --ignore-unfixed --no-progress --quiet --scanners vuln)
failed=()
scanned=0
summary="${GITHUB_STEP_SUMMARY:-/dev/null}"

merge_base="$(git merge-base "$BASE_REF" HEAD)"
changed=()
while IFS= read -r f; do changed+=("$f"); done < <(git diff --name-only --diff-filter=ACMR "$merge_base" HEAD)

# Final-stage base image of a Dockerfile, with ARG defaults expanded. Prints
# nothing for scratch and unresolved references; follows FROM <stage>.
final_base() {
  python3 - "$1" <<'PY'
import re, sys
args, stage_base, base = {}, {}, ""
lines = open(sys.argv[1], encoding="utf-8").read().replace("\\\n", " ").splitlines()
for line in lines:
    line = line.strip()
    m = re.match(r"(?i)^ARG\s+([A-Za-z_][A-Za-z0-9_]*)=(\S+)", line)
    if m and not stage_base and not base:
        args[m.group(1)] = m.group(2).strip("\"'")
        continue
    m = re.match(r"(?i)^FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", line)
    if m:
        ref = re.sub(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", lambda v: args.get(v.group(1), v.group(0)), m.group(1))
        base = stage_base.get(ref.lower(), ref)  # FROM <earlier stage>
        if m.group(2):
            stage_base[m.group(2).lower()] = base
if base.lower() == "scratch" or "$" in base:
    base = ""
print(base)
PY
}

scan_image() {
  local ref="$1" why="$2"
  if [[ "$ref" =~ $SKIP_RE ]]; then
    echo "::notice::skip $ref ($why): internal registry is not reachable from hosted runners"
    echo "- skipped \`$ref\` ($why): internal registry" >> "$summary"
    return
  fi
  echo "::group::trivy image $ref ($why)"
  scanned=$((scanned + 1))
  local out
  out="$(mktemp)"
  if ! trivy image "${TRIVY_IMAGE_ARGS[@]}" --format json --output "$out" "$ref"; then
    failed+=("$ref ($why): scan error")
    echo "- **scan error** \`$ref\` ($why)" >> "$summary"
    echo "::endgroup::"
    return
  fi
  trivy convert --format table --table-mode detailed "$out"
  # --ignore-unfixed hides everything on an end-of-life OS (no fixes are
  # published any more), so an EOSL base fails the gate on its own.
  local crit eosl os
  crit="$(jq '[.Results[]?.Vulnerabilities[]? | select(.Severity == "CRITICAL")] | length' "$out")"
  eosl="$(jq -r '.Metadata.OS.EOSL // false' "$out")"
  os="$(jq -r '((.Metadata.OS.Family // "") + " " + (.Metadata.OS.Name // ""))' "$out")"
  rm -f "$out"
  if [ "$crit" -gt 0 ] || [ "$eosl" = "true" ]; then
    failed+=("$ref ($why): $crit fixable critical, EOSL=$eosl")
    echo "- **fail** \`$ref\` ($why): $crit fixable CRITICAL, OS $os, EOSL=$eosl" >> "$summary"
  else
    echo "- ok \`$ref\` ($why): OS $os" >> "$summary"
  fi
  echo "::endgroup::"
}

echo "## Trivy PR scan" >> "$summary"

for f in ${changed[@]+"${changed[@]}"}; do
  base="$(basename "$f")"
  case "$base" in
    Dockerfile|Dockerfile.*|*.Dockerfile|Containerfile) ;;
    *) continue ;;
  esac
  [ -f "$f" ] || continue
  echo "::group::trivy config $f"
  scanned=$((scanned + 1))
  if trivy config --severity CRITICAL --exit-code 1 --quiet --table-mode detailed "$f"; then
    echo "- ok \`$f\` (config)" >> "$summary"
  else
    failed+=("$f (config)")
    echo "- **CRITICAL** \`$f\` (config)" >> "$summary"
  fi
  echo "::endgroup::"
  ref="$(final_base "$f")"
  [ -n "$ref" ] && scan_image "$ref" "base of $f"
done

yaml_changed=0
for f in ${changed[@]+"${changed[@]}"}; do
  case "$f" in *.yaml|*.yml) yaml_changed=1; break ;; esac
done
if [ "$yaml_changed" = 1 ]; then
  tmp="$(mktemp -d)"
  git worktree add --quiet --detach "$tmp/base" "$merge_base"
  python3 "$HERE/list-images.py" "$tmp/base" > "$tmp/base.txt"
  python3 "$HERE/list-images.py" . > "$tmp/head.txt"
  git worktree remove --force "$tmp/base"
  while IFS= read -r ref; do
    [ -n "$ref" ] && scan_image "$ref" "added in manifests"
  done < <(comm -13 "$tmp/base.txt" "$tmp/head.txt")
fi

echo "Scanned $scanned target(s)."
if [ "${#failed[@]}" -gt 0 ]; then
  printf '::error::%s\n' "${failed[@]}"
  exit 1
fi
[ "$scanned" -eq 0 ] && echo "- nothing to scan" >> "$summary"
exit 0
