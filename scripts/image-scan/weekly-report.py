#!/usr/bin/env python3
"""Scan a list of images with Trivy and write a Markdown report.

Reads image references (one per line) from stdin, runs
`trivy image --ignore-unfixed --severity CRITICAL,HIGH --format json` on each,
and prints a report sorted by fixable CRITICAL count. End-of-life base OSes
are flagged separately, because --ignore-unfixed hides their findings.

Exit status is 0 even when images have findings; the report is the output.
"""
import json
import subprocess
import sys
import tempfile

MAX_BODY = 60000  # GitHub issue bodies are capped at 65536 characters
TOP_CVES = 8


def scan(ref):
    with tempfile.NamedTemporaryFile(suffix=".json") as out:
        try:
            proc = subprocess.run(
                ["trivy", "image", "--quiet", "--no-progress", "--scanners", "vuln",
                 "--ignore-unfixed", "--severity", "CRITICAL,HIGH",
                 "--format", "json", "--output", out.name, ref],
                capture_output=True, text=True, timeout=1800,
            )
        except subprocess.TimeoutExpired:
            return {"ref": ref, "error": "scan timed out after 30 minutes"}
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip().splitlines()
            return {"ref": ref, "error": err[-1].strip(" \t*")[:300] if err else f"exit {proc.returncode}"}
        data = json.load(open(out.name))
    os_meta = (data.get("Metadata") or {}).get("OS") or {}
    crit, high, cves = 0, 0, {}
    for result in data.get("Results") or []:
        for v in result.get("Vulnerabilities") or []:
            if v.get("Severity") == "CRITICAL":
                crit += 1
                cves.setdefault(v["VulnerabilityID"], set()).add(v.get("PkgName", "?"))
            elif v.get("Severity") == "HIGH":
                high += 1
    return {
        "ref": ref,
        "os": f'{os_meta.get("Family", "")} {os_meta.get("Name", "")}'.strip() or "-",
        "eosl": bool(os_meta.get("EOSL")),
        "critical": crit,
        "high": high,
        "cves": cves,
    }


def main():
    refs = [line.strip() for line in sys.stdin if line.strip()]
    rows = [scan(ref) for ref in refs]
    ok = [r for r in rows if "error" not in r]
    errors = [r for r in rows if "error" in r]
    ok.sort(key=lambda r: (-r["critical"], -int(r["eosl"]), -r["high"], r["ref"]))

    lines = [
        "Weekly Trivy scan of the images this repo deploys from `ghcr.io/robertdwhite`.",
        "Counts are fixable findings only (`--ignore-unfixed`). Images in "
        "`registry.internal.white.fm` are not scanned here: hosted runners cannot reach it.",
        "",
        f"Scanned {len(ok)} of {len(rows)} images; "
        f"{sum(1 for r in ok if r['critical'])} with fixable CRITICAL, "
        f"{sum(1 for r in ok if r['eosl'])} on an end-of-life OS, "
        f"{len(errors)} could not be scanned.",
        "",
        "| Image | OS | EOSL | Critical | High | Critical CVEs |",
        "|---|---|---|---:|---:|---|",
    ]
    for r in ok:
        cves = sorted(r["cves"])
        shown = ", ".join(f"{c} ({'/'.join(sorted(r['cves'][c]))})" for c in cves[:TOP_CVES])
        if len(cves) > TOP_CVES:
            shown += f", +{len(cves) - TOP_CVES} more"
        lines.append(
            f"| `{r['ref']}` | {r['os']} | {'**yes**' if r['eosl'] else 'no'} | "
            f"{r['critical']} | {r['high']} | {shown or '-'} |"
        )
    if errors:
        lines += ["", "### Not scanned", "",
                  "Private packages need an Actions secret `GHCR_READ_TOKEN` "
                  "(a token with `read:packages`).", ""]
        lines += [f"- `{r['ref']}`: {r['error']}" for r in errors]
    body = "\n".join(lines) + "\n"
    if len(body) > MAX_BODY:
        body = body[:MAX_BODY] + "\n\n(truncated; see the workflow run for the full report)\n"
    sys.stdout.write(body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
