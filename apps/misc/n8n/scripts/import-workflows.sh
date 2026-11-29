#!/bin/sh
# Load workflows/*.json into n8n and match each one's published state to its
# "active" flag. Runs as the init container before every start.
set -eu
dir=/workflows
ls "$dir"/*.json >/dev/null 2>&1 || { echo "no workflows to import"; exit 0; }
n8n import:workflow --separate --input="$dir"
for file in "$dir"/*.json; do
  id=$(node -e 'process.stdout.write(String(require(process.argv[1]).id))' "$file")
  active=$(node -e 'process.stdout.write(String(require(process.argv[1]).active === true))' "$file")
  if [ "$active" = "true" ]; then
    n8n publish:workflow --id="$id"
  else
    n8n unpublish:workflow --id="$id" || true
  fi
done
