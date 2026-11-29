#!/bin/sh
# Copy a workflow edited in the n8n UI back into Git.
#   scripts/export-workflow.sh <workflow-id> [file]
# Writes apps/misc/n8n/workflows/<file> (default: the existing file with that
# id, or <id>.json), normalised so diffs stay small. Commit the result; the
# next rollout re-imports it.
set -eu
id=${1:?usage: export-workflow.sh <workflow-id> [file]}
here=$(cd "$(dirname "$0")/.." && pwd)
file=${2:-$(grep -l "\"id\": \"$id\"" "$here"/workflows/*.json 2>/dev/null | head -1)}
file=${file:-$here/workflows/$id.json}
case $file in /*) ;; *) file=$here/workflows/$file ;; esac
kubectl -n n8n exec deploy/n8n -c n8n -- n8n export:workflow --id="$id" --output=/tmp/export.json >/dev/null
kubectl -n n8n exec deploy/n8n -c n8n -- cat /tmp/export.json | python3 -c '
import json, sys
data = json.load(sys.stdin)
wf = data[0] if isinstance(data, list) else data
keep = ["id", "name", "active", "settings", "nodes", "connections", "pinData", "meta", "tags"]
out = {k: wf[k] for k in keep if k in wf}
out["active"] = bool(wf.get("activeVersionId") or wf.get("active"))
out.pop("pinData", None)
json.dump(out, sys.stdout, indent=2, ensure_ascii=False)
print()
' > "$file"
echo "wrote $file"
