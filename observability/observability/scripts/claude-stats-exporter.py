#!/usr/bin/python3
"""
claude-stats-exporter — Prometheus exporter for local AI coding-assistant usage.

Scrapes, on the Mac it runs on:
  * Claude Code transcripts   ~/.claude/projects/**/*.jsonl
  * Claude Code stats cache   ~/.claude/stats-cache.json           (optional)
  * Codex rollouts            ~/.codex/{sessions,archived_sessions}/**/*.jsonl[.zst]
  * Cowork sessions           ~/Library/Application Support/Claude/local-agent-mode-sessions/**/local_*.json
  * Grok Build sessions       ~/.grok/sessions/<cwd>/<id>/{summary,usage}.json + events/chat_history.jsonl
  * OpenCode sessions         ~/.local/share/opencode/opencode.db (SQLite, read-only)

Sessions started from T3 Code are included: T3 drives the same CLIs, so they
write to the same places. T3's Codex provider home ("shadow" under
~/.t3/userdata/providers/codex/) symlinks sessions/ and archived_sessions/
back to ~/.codex, and T3's Claude sessions use ~/.claude (entrypoint
"t3-code"). They are counted once, in the per-tool totals, and broken out
again as the t3_* families (a subset, never added to ai_total_*).
T3's own statev2.sqlite only keeps a per-turn context-window snapshot, not a
usage ledger, so it is not read.

and serves them on :9101/metrics for the `claude-code-stats` job in
observability/observability/02-config-prometheus.yaml (one target per Mac,
distinguished by the `host` label set in the scrape config). Metric names,
labels and HELP strings match the original exporter on the primary Mac so
the "AI Code Assistants" (claude-code-obs) and "Claude Code (Solo)"
(claude-code-only) dashboards sum across hosts unchanged.

History: transcripts get pruned (Claude's cleanupPeriodDays) or deleted, so
daily token/cost/session/message rollups are kept in
~/.local/share/claude-stats-exporter/daily-rollups.json (counts only, no
content) and merged with each live scan; totals never drop when old
transcripts disappear. See "history" below.

Install with scripts/install-claude-stats-exporter.sh (launchd, stdlib only,
runs under the system /usr/bin/python3). Test: python3 test_claude_stats_exporter.py
"""

import argparse
import copy
import fcntl
import glob
import shutil
import subprocess
import json
import os
import re
import sqlite3
import sys
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

HOME = os.path.expanduser("~")
CLAUDE_DIR = os.path.join(HOME, ".claude")
CODEX_DIRS = (os.path.join(HOME, ".codex", "sessions"),
              # T3 and Codex Desktop move archived threads here.
              os.path.join(HOME, ".codex", "archived_sessions"))
COWORK_DIR = os.path.join(HOME, "Library", "Application Support", "Claude", "local-agent-mode-sessions")
GROK_DIR = os.path.join(HOME, ".grok", "sessions")
OPENCODE_DB = os.path.join(HOME, ".local", "share", "opencode", "opencode.db")

# USD per 1M tokens: (input, output, cache_read, cache_write). Anthropic list
# prices; cache write = 125% of input (5-minute TTL). Exact ids are matched
# before the prefix fallback, so newer point releases need their own row.
CLAUDE_PRICES = {
    "claude-fable-5-2": (8.0, 40.0, 0.2, 10.0),
    "claude-mythos-5-2": (8.0, 40.0, 0.2, 10.0),
    "claude-opus-5-5": (4.0, 20.0, 0.2, 5.0),
    "claude-sonnet-5-5": (2.0, 10.0, 0.1, 2.5),
    "claude-haiku-5-5": (0.1, 0.5, 0.01, 0.125),
    "claude-fable-5-1": (10.0, 50.0, 2.5, 12.5),
    "claude-fable-5": (10.0, 50.0, 1.0, 12.5),
    "claude-mythos-5-1": (10.0, 50.0, 2.5, 12.5),
    "claude-opus-5": (5.0, 25.0, 0.5, 6.25),
    "claude-opus-4-8": (5.0, 25.0, 0.5, 6.25),
    "claude-opus-4-7": (5.0, 25.0, 0.5, 6.25),
    "claude-opus-4-6": (5.0, 25.0, 0.5, 6.25),
    "claude-opus-4-5": (5.0, 25.0, 0.5, 6.25),
    "claude-sonnet-5": (2.0, 10.0, 0.2, 2.5),
    "claude-sonnet-4-6": (3.0, 15.0, 0.3, 3.75),
    "claude-sonnet-4-5": (3.0, 15.0, 0.3, 3.75),
    "claude-haiku-4-5": (1.0, 5.0, 0.1, 1.25),
}
# Codex (OpenAI GPT-5 family) — flat estimate: input, output, cached input.
CODEX_PRICE = (1.25, 10.0, 0.125)

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
READ_TOOLS = {"Read"}
TOP_FILES = 30


# ----------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------
def claude_price(model):
    m = re.sub(r"\[.*\]$", "", model)              # strip "[1m]" suffix
    m = re.sub(r"-\d{8}$", "", m)                  # strip date suffix
    if m in CLAUDE_PRICES:
        return CLAUDE_PRICES[m]
    for k in sorted(CLAUDE_PRICES, key=len, reverse=True):   # longest prefix wins
        if m.startswith(k):
            return CLAUDE_PRICES[k]
    return None


def parse_ts(ts):
    """ISO-8601 (Claude/Codex) or epoch-ms (Cowork) -> aware datetime, or None."""
    if ts is None:
        return None
    try:
        if isinstance(ts, (int, float)):
            return datetime.fromtimestamp(ts / 1000.0, tz=timezone.utc)
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (ValueError, OSError, OverflowError):
        return None


def local_date(dt):
    return dt.astimezone().strftime("%Y-%m-%d")


def local_hour(dt):
    return dt.astimezone().hour


def short_path(p):
    if not p:
        return ""
    if p == HOME:
        return "~"
    if p.startswith(HOME + "/"):
        return "~" + p[len(HOME):]
    return p


def project_label(cwd):
    """Repo-ish label for a working directory (basename of the checkout for
    anything under GitHub*/, ~-relative otherwise)."""
    if not cwd:
        return "(unknown)"
    parts = cwd.rstrip("/").split("/")
    for i, seg in enumerate(parts):
        if seg.lower().startswith("github") and i + 1 < len(parts):
            return parts[i + 1]
        # T3 worktrees: ~/.t3/worktrees/<repo>/<thread-worktree>
        if seg == ".t3" and i + 2 < len(parts) and parts[i + 1] == "worktrees":
            return parts[i + 2]
    return short_path(cwd)


def esc(v):
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def iter_jsonl(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except ValueError:
                    continue
    except OSError:
        return


# ----------------------------------------------------------------------------
# T3 Code attribution (a subset of the per-tool totals, never added to them)
# ----------------------------------------------------------------------------
def t3_stats():
    return {k: Counter() for k in ("sessions", "messages", "tokens", "cost", "daily_tokens", "rollup")}


def t3_add(t3, provider, day, sessions=0, msgs=0, tokens=0, cost=0.0):
    t3["sessions"][provider] += sessions
    t3["messages"][provider] += msgs
    t3["tokens"][provider] += tokens
    t3["cost"][provider] += cost
    if day and tokens:
        t3["daily_tokens"][(provider, day)] += tokens
    if day:
        for metric, v in (("t3_sessions", sessions), ("t3_messages", msgs),
                          ("t3_tokens", tokens), ("t3_cost", cost)):
            if v:
                t3["rollup"][(metric, provider, day)] += v


# ----------------------------------------------------------------------------
# Claude Code (JSONL transcripts)
# ----------------------------------------------------------------------------
def scan_claude():
    sessions = {}                       # sessionId -> {first,last,messages,cwd}
    seen_msg = set()                    # assistant message ids (streaming dupes)
    seen_tool = set()                   # tool_use ids
    model_tokens = defaultdict(lambda: Counter())
    daily = defaultdict(Counter)        # date -> messages/tool_calls/sessions
    daily_model_tokens = defaultdict(Counter)
    daily_cost = Counter()
    tool_usage = Counter()
    skill_usage = Counter()
    file_edits = Counter()
    file_reads = Counter()
    proj = defaultdict(lambda: {"sessions": set(), "messages": 0, "tool_calls": 0,
                                "edited": set(), "read": set()})
    total_messages = 0
    total_tool_calls = 0
    cost_by_model = Counter()
    t3 = t3_stats()
    R = Counter()                       # (metric, label, day) -> value, see HISTORY

    # Recursive: sub-agent (Task/Agent tool) transcripts live in
    # projects/<proj>/<session>/subagents/agent-*.jsonl under the parent's
    # sessionId, and carry their own usage.
    files = glob.glob(os.path.join(CLAUDE_DIR, "projects", "**", "*.jsonl"), recursive=True)
    for path in files:
        fallback_sid = os.path.splitext(os.path.basename(path))[0]
        for rec in iter_jsonl(path):
            rtype = rec.get("type")
            if rtype not in ("user", "assistant"):
                continue
            if rec.get("isSidechain"):
                pass                    # sub-agent turns still count as usage
            sid = rec.get("sessionId") or fallback_sid
            dt = parse_ts(rec.get("timestamp"))
            cwd = rec.get("cwd") or ""
            s = sessions.setdefault(sid, {"first": None, "last": None, "messages": 0, "cwd": cwd,
                                          "t3": False})
            if rec.get("entrypoint") == "t3-code":
                s["t3"] = True
            if dt:
                if s["first"] is None or dt < s["first"]:
                    s["first"] = dt
                if s["last"] is None or dt > s["last"]:
                    s["last"] = dt
            if not s["cwd"] and cwd:
                s["cwd"] = cwd
            pl = project_label(s["cwd"] or cwd)
            proj[pl]["sessions"].add(sid)
            msg = rec.get("message") or {}
            content = msg.get("content")
            day = local_date(dt) if dt else None

            if rtype == "user":
                if rec.get("isMeta"):
                    continue
                # tool_result-only user turns are plumbing, not messages
                if isinstance(content, list) and content and all(
                        isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                    continue
                total_messages += 1
                s["messages"] += 1
                proj[pl]["messages"] += 1
                if day:
                    daily[day]["messages"] += 1
                    R[("messages", "", day)] += 1
                if s["t3"]:
                    t3_add(t3, "claude", day, msgs=1)
                continue

            # assistant
            mid = msg.get("id") or rec.get("uuid")
            model = msg.get("model") or "unknown"
            if mid not in seen_msg:
                seen_msg.add(mid)
                total_messages += 1
                s["messages"] += 1
                proj[pl]["messages"] += 1
                if day:
                    daily[day]["messages"] += 1
                    R[("messages", "", day)] += 1
                usage = msg.get("usage") or {}
                inp = usage.get("input_tokens", 0) or 0
                out = usage.get("output_tokens", 0) or 0
                cr = usage.get("cache_read_input_tokens", 0) or 0
                cw = usage.get("cache_creation_input_tokens", 0) or 0
                mt = model_tokens[model]
                mt["input"] += inp
                mt["output"] += out
                mt["cache_read"] += cr
                mt["cache_create"] += cw
                if day:
                    daily_model_tokens[day][model] += inp + out + cr + cw
                    for metric, v in (("model_input", inp), ("model_output", out),
                                      ("model_cache_read", cr), ("model_cache_create", cw)):
                        if v:
                            R[(metric, model, day)] += v
                price = claude_price(model)
                c = 0.0
                if price:
                    # Claude Code writes 1-hour cache entries, billed at 2x input
                    # rather than the 5-minute 1.25x in price[3].
                    cw_1h = min(cw, ((usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0))
                    c = (inp * price[0] + out * price[1] + cr * price[2]
                         + (cw - cw_1h) * price[3] + cw_1h * price[0] * 2) / 1e6
                    cost_by_model[model] += c
                    if day:
                        daily_cost[day] += c
                        R[("cost", model, day)] += c
                if s["t3"]:
                    t3_add(t3, "claude", day, msgs=1, tokens=inp + out + cr + cw, cost=c)
            if isinstance(content, list):
                for b in content:
                    if not isinstance(b, dict) or b.get("type") != "tool_use":
                        continue
                    tid = b.get("id")
                    if tid in seen_tool:
                        continue
                    seen_tool.add(tid)
                    name = b.get("name") or "unknown"
                    inp_ = b.get("input") or {}
                    total_tool_calls += 1
                    tool_usage[name] += 1
                    proj[pl]["tool_calls"] += 1
                    if day:
                        daily[day]["tool_calls"] += 1
                        R[("tool_calls", "", day)] += 1
                    if name == "Skill" and isinstance(inp_, dict) and inp_.get("skill"):
                        skill_usage[inp_["skill"]] += 1
                    fp = inp_.get("file_path") if isinstance(inp_, dict) else None
                    if fp:
                        if name in EDIT_TOOLS:
                            file_edits[fp] += 1
                            proj[pl]["edited"].add(fp)
                        elif name in READ_TOOLS:
                            file_reads[fp] += 1
                            proj[pl]["read"].add(fp)

    hour_sessions = Counter()
    longest_msgs = 0
    longest_dur = 0.0
    for s in sessions.values():
        if s["t3"]:
            t3_add(t3, "claude", local_date(s["first"]) if s["first"] else None, sessions=1)
        if s["first"]:
            hour_sessions[local_hour(s["first"])] += 1
            daily[local_date(s["first"])]["sessions"] += 1
            R[("sessions", "", local_date(s["first"]))] += 1
            if s["last"]:
                longest_dur = max(longest_dur, (s["last"] - s["first"]).total_seconds())
        longest_msgs = max(longest_msgs, s["messages"])

    total_tokens = sum(sum(c.values()) for c in model_tokens.values())
    return {
        "sessions": len(sessions),
        "messages": total_messages,
        "tool_calls": total_tool_calls,
        "tokens": total_tokens,
        "model_tokens": model_tokens,
        "daily": daily,
        "daily_model_tokens": daily_model_tokens,
        "daily_cost": daily_cost,
        "cost_by_model": cost_by_model,
        "cost": sum(cost_by_model.values()),
        "tool_usage": tool_usage,
        "skill_usage": skill_usage,
        "file_edits": file_edits,
        "file_reads": file_reads,
        "unique_edited": len(file_edits),
        "unique_read": len(file_reads),
        "projects": proj,
        "hour_sessions": hour_sessions,
        "longest_msgs": longest_msgs,
        "longest_dur": longest_dur,
        "t3": t3,
        "rollup": R + t3["rollup"],
    }


def load_stats_cache():
    """~/.claude/stats-cache.json (written by `claude`), if present."""
    try:
        with open(os.path.join(CLAUDE_DIR, "stats-cache.json")) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


# ----------------------------------------------------------------------------
# Codex (rollout JSONL)
# ----------------------------------------------------------------------------
def codex_source(meta):
    src = meta.get("source") or ""
    orig = meta.get("originator") or ""
    # Newer Codex writes subagent sessions as {"subagent": {...}}.
    if isinstance(src, dict):
        return "subagent" if "subagent" in src else "other"
    src = str(src).lower()
    orig = str(orig).lower()
    if "t3" in orig:
        return "t3"
    if src in ("cli", "vscode", "exec"):
        return src
    if "vscode" in orig or "desktop" in orig:
        return "vscode"
    if "exec" in orig:
        return "exec"
    if "cli" in orig:
        return "cli"
    return "other"


def codex_account(meta):
    """personal / business. On this setup T3's ACP "Codex" instance (originator
    t3-code) and Codex Desktop's work mode are the business login; T3's
    "ChatGPT - Personal" instance (openai_token_sharing), Codex Desktop and the
    CLI use the personal one. Sessions don't record the account itself."""
    orig = str(meta.get("originator") or "").lower()
    if orig == "t3-code" or "work" in orig:
        return "business"
    return "personal"


ZSTD_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin")
CODEX_CACHE = {}                        # path -> ((size, mtime), parsed rollout)


def zstd_bin():
    path = os.pathsep.join([os.environ.get("PATH", "")] + list(ZSTD_DIRS))
    return shutil.which("zstd", path=path)


def iter_rollout(path, zstd):
    """Records of a Codex rollout; Codex zstd-compresses older ones in place
    (rollout-*.jsonl.zst). The system python has no zstd module, so shell out."""
    if not path.endswith(".zst"):
        for rec in iter_jsonl(path):
            yield rec
        return
    out = subprocess.run([zstd, "-dcq", path], stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, timeout=300).stdout
    for line in out.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if line:
            try:
                yield json.loads(line)
            except ValueError:
                continue


def parse_rollout(path, zstd):
    meta = None
    start = None
    cwd = ""
    last_usage = None
    msgs = 0
    tools = Counter()
    for rec in iter_rollout(path, zstd):
        rtype = rec.get("type")
        payload = rec.get("payload") or {}
        if rtype == "session_meta":
            meta = payload
            cwd = payload.get("cwd") or cwd
            start = parse_ts(payload.get("timestamp") or rec.get("timestamp"))
        elif rtype == "turn_context":
            cwd = payload.get("cwd") or cwd
        elif rtype == "event_msg" and payload.get("type") == "token_count":
            info = payload.get("info") or {}
            if info.get("total_token_usage"):
                last_usage = info["total_token_usage"]
        elif rtype == "response_item":
            pt = payload.get("type")
            if pt == "message" and payload.get("role") in ("user", "assistant"):
                msgs += 1
            elif pt == "function_call":
                tools[payload.get("name") or "unknown"] += 1
    if meta is None and start is None:
        return None
    if start is None:
        # rollout-2026-06-20T14-54-56-<uuid>.jsonl
        m = re.search(r"rollout-(\d{4}-\d{2}-\d{2})T(\d{2})-(\d{2})-(\d{2})", os.path.basename(path))
        if m:
            start = datetime.strptime("%sT%s:%s:%s" % m.groups(), "%Y-%m-%dT%H:%M:%S").astimezone()
    return {"meta": meta or {}, "start": start, "cwd": cwd, "usage": last_usage or {},
            "msgs": msgs, "tools": tools}


def codex_rollouts():
    """One path per rollout across sessions/ and archived_sessions/, plain or
    .zst. Keyed by file name so a rollout caught mid-move or mid-compression
    is only counted once (the plain .jsonl wins)."""
    found = {}
    for d in CODEX_DIRS:
        for pat in ("*.jsonl", "*.jsonl.zst"):
            for path in glob.glob(os.path.join(d, "**", pat), recursive=True):
                key = os.path.basename(path)
                if key.endswith(".zst"):
                    key = key[:-4]
                if key not in found or found[key].endswith(".zst"):
                    found[key] = path
    return sorted(found.values())


def scan_codex():
    total_sessions = 0
    total_tokens = 0
    total_messages = 0
    total_tool_calls = 0
    by_source_sessions = Counter()
    by_source_tokens = Counter()
    acct = {k: Counter() for k in ("sessions", "tokens", "messages", "tool_calls", "cost")}
    proj_sessions = Counter()
    proj_tokens = Counter()
    daily_sessions = Counter()
    daily_tokens = Counter()
    daily_messages = Counter()
    daily_tool_calls = Counter()
    hour_sessions = Counter()
    tool_usage = Counter()
    cost = 0.0
    t3 = t3_stats()
    R = Counter()
    files = Counter()
    zstd = zstd_bin()

    paths = codex_rollouts()
    for gone in set(CODEX_CACHE) - set(paths):
        del CODEX_CACHE[gone]
    for path in paths:
        if path.endswith(".zst") and not zstd:
            files["zst_skipped"] += 1
            continue
        try:
            st = os.stat(path)
        except OSError:
            continue
        sig = (st.st_size, st.st_mtime)
        hit = CODEX_CACHE.get(path)
        if hit and hit[0] == sig:
            r = hit[1]
        else:
            try:
                r = parse_rollout(path, zstd)
            except (OSError, subprocess.SubprocessError) as e:
                # e.g. zstd starved at Background QoS: skip this file for this
                # scan (uncached, so it is retried) instead of failing them all;
                # days already in the history keep their values meanwhile.
                sys.stderr.write("[claude-stats-exporter] codex rollout skipped: %s: %r\n"
                                 % (os.path.basename(path), e))
                files["failed"] += 1
                continue
            CODEX_CACHE[path] = (sig, r)
        files["archived" if "/archived_sessions/" in path else "live"] += 1
        files["zst" if path.endswith(".zst") else "jsonl"] += 1
        if r is None:
            continue
        meta, start, cwd, u = r["meta"], r["start"], r["cwd"], r["usage"]
        msgs, tools = r["msgs"], sum(r["tools"].values())
        tool_usage.update(r["tools"])
        src = codex_source(meta)
        pl = project_label(cwd)
        tokens = u.get("total_tokens") or ((u.get("input_tokens", 0) or 0) + (u.get("output_tokens", 0) or 0))
        inp = u.get("input_tokens", 0) or 0
        cached = u.get("cached_input_tokens", 0) or 0
        out = u.get("output_tokens", 0) or 0
        session_cost = ((inp - cached) * CODEX_PRICE[0] + cached * CODEX_PRICE[2] + out * CODEX_PRICE[1]) / 1e6
        cost += session_cost
        a = codex_account(meta)
        acct["sessions"][a] += 1
        acct["tokens"][a] += tokens
        acct["messages"][a] += msgs
        acct["tool_calls"][a] += tools
        acct["cost"][a] += session_cost

        total_sessions += 1
        total_tokens += tokens
        total_messages += msgs
        total_tool_calls += tools
        by_source_sessions[src] += 1
        by_source_tokens[src] += tokens
        proj_sessions[pl] += 1
        proj_tokens[pl] += tokens
        d = local_date(start) if start else None
        if src == "t3":
            t3_add(t3, "codex", d, sessions=1, msgs=msgs, tokens=tokens, cost=session_cost)
        if start:
            daily_sessions[d] += 1
            daily_tokens[d] += tokens
            daily_messages[d] += msgs
            daily_tool_calls[d] += tools
            hour_sessions["%02d" % local_hour(start)] += 1
            for metric, label, v in (
                    ("sessions", "", 1), ("tokens", "", tokens), ("messages", "", msgs),
                    ("tool_calls", "", tools), ("cost", "", session_cost),
                    ("source_sessions", src, 1), ("source_tokens", src, tokens),
                    ("acct_sessions", a, 1), ("acct_tokens", a, tokens),
                    ("acct_messages", a, msgs), ("acct_tool_calls", a, tools),
                    ("acct_cost", a, session_cost)):
                if v:
                    R[(metric, label, d)] += v

    return {
        "sessions": total_sessions, "tokens": total_tokens, "messages": total_messages,
        "tool_calls": total_tool_calls, "by_source_sessions": by_source_sessions,
        "by_source_tokens": by_source_tokens, "by_account": acct, "proj_sessions": proj_sessions,
        "proj_tokens": proj_tokens, "daily_sessions": daily_sessions, "daily_tokens": daily_tokens,
        "daily_messages": daily_messages, "daily_tool_calls": daily_tool_calls,
        "hour_sessions": hour_sessions, "tool_usage": tool_usage, "cost": cost,
        "files": files, "t3": t3, "rollup": R + t3["rollup"],
    }


# ----------------------------------------------------------------------------
# Cowork (Claude desktop local-agent-mode sessions)
# ----------------------------------------------------------------------------
def cowork_project(cwd):
    if not cwd:
        return "(unknown)"
    if "local-agent-mode-sessions" in cwd or cwd.startswith("/sessions/"):
        return "(cowork vm)"
    return project_label(cwd)


def scan_cowork():
    sessions = 0
    projects = set()
    active = 0.0
    by_model = Counter()
    proj_sessions = Counter()
    daily = Counter()
    hourly = Counter()
    R = Counter()
    for path in glob.glob(os.path.join(COWORK_DIR, "**", "local_*.json"), recursive=True):
        try:
            with open(path) as fh:
                s = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(s, dict) or "sessionId" not in s:
            continue
        sessions += 1
        pl = cowork_project(s.get("cwd"))
        projects.add(pl)
        proj_sessions[pl] += 1
        by_model[s.get("model") or "unknown"] += 1
        created = parse_ts(s.get("createdAt"))
        last = parse_ts(s.get("lastActivityAt"))
        if created and last and last > created:
            active += (last - created).total_seconds()
        if created:
            daily[local_date(created)] += 1
            hourly["%02d" % local_hour(created)] += 1
            R[("sessions", "", local_date(created))] += 1
            R[("model_sessions", s.get("model") or "unknown", local_date(created))] += 1
    return {"sessions": sessions, "projects": len(projects), "active": active,
            "by_model": by_model, "proj_sessions": proj_sessions, "daily": daily,
            "hourly": hourly, "project_names": projects, "rollup": R}


# ----------------------------------------------------------------------------
# Grok Build and OpenCode (shared shape, rendered as grok_* / opencode_*)
# ----------------------------------------------------------------------------
def agent_stats():
    return {
        "sessions": 0, "messages": 0, "tool_calls": 0, "tokens": 0, "cost": 0.0,
        "by_source_sessions": Counter(), "by_model_sessions": Counter(),
        "by_model_tokens": Counter(), "proj_sessions": Counter(), "proj_tokens": Counter(),
        "daily_sessions": Counter(), "daily_messages": Counter(),
        "daily_tool_calls": Counter(), "daily_tokens": Counter(),
        "hour_sessions": Counter(), "tool_usage": Counter(), "projects": set(),
        "t3": t3_stats(), "rollup": Counter(),
    }


def add_session(st, start, cwd, source, model, tokens, msgs, tools, cost=0.0, model_tokens=None):
    """model_tokens: {model: tokens} for the per-model token split, dated by
    the session start like everything else here (only the history uses it;
    the live by_model_tokens totals are filled by the callers)."""
    pl = project_label(cwd)
    st["sessions"] += 1
    st["messages"] += msgs
    st["tool_calls"] += tools
    st["tokens"] += tokens
    st["cost"] += cost
    st["by_source_sessions"][source] += 1
    st["by_model_sessions"][model or "unknown"] += 1
    st["proj_sessions"][pl] += 1
    st["proj_tokens"][pl] += tokens
    st["projects"].add(pl)
    if start:
        d = local_date(start)
        st["daily_sessions"][d] += 1
        st["daily_messages"][d] += msgs
        st["daily_tool_calls"][d] += tools
        st["daily_tokens"][d] += tokens
        st["hour_sessions"]["%02d" % local_hour(start)] += 1
        R = st["rollup"]
        for metric, label, v in (
                ("sessions", "", 1), ("messages", "", msgs), ("tool_calls", "", tools),
                ("tokens", "", tokens), ("cost", "", cost),
                ("source_sessions", source, 1), ("model_sessions", model or "unknown", 1)):
            if v:
                R[(metric, label, d)] += v
        for m, v in (model_tokens or {}).items():
            if v:
                R[("model_tokens", m, d)] += v


def load_json(path):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def scan_grok():
    st = agent_stats()
    for sdir in glob.glob(os.path.join(GROK_DIR, "*", "*", "")):
        summ = load_json(os.path.join(sdir, "summary.json"))
        if not isinstance(summ, dict):
            continue
        usage = (load_json(os.path.join(sdir, "usage.json")) or {}).get("session") or {}
        msgs = 0
        for rec in iter_jsonl(os.path.join(sdir, "chat_history.jsonl")):
            if rec.get("type") in ("user", "assistant"):
                msgs += 1
        tools = 0
        for rec in iter_jsonl(os.path.join(sdir, "events.jsonl")):
            if rec.get("type") == "tool_started":
                tools += 1
                st["tool_usage"][rec.get("tool_name") or "unknown"] += 1
        model_tokens = {}
        for model, mu in (usage.get("modelUsage") or {}).items():
            model_tokens[model] = mu.get("totalTokens", 0) or 0
            st["by_model_tokens"][model] += model_tokens[model]
        source = "t3" if str(summ.get("request_id") or "").startswith("t3-") else "cli"
        cwd = (summ.get("info") or {}).get("cwd") or ""
        # xAI bills in "USD ticks" (1e-10 USD).
        cost = (usage.get("costUsdTicks", 0) or 0) / 1e10
        start = parse_ts(summ.get("created_at"))
        tokens = usage.get("totalTokens", 0) or 0
        add_session(st, start, cwd, source,
                    usage.get("primaryModelId") or summ.get("current_model_id"),
                    tokens, msgs, tools, cost, model_tokens)
        if source == "t3":
            t3_add(st["t3"], "grok", local_date(start) if start else None,
                   sessions=1, msgs=msgs, tokens=tokens, cost=cost)
    st["rollup"].update(st["t3"]["rollup"])
    return st


def scan_opencode():
    st = agent_stats()
    if not os.path.exists(OPENCODE_DB):
        return st
    db = sqlite3.connect("file:%s?mode=ro" % OPENCODE_DB, uri=True, timeout=5)
    try:
        msgs = Counter()
        for sid, n in db.execute(
                "SELECT session_id, count(*) FROM message"
                " WHERE json_extract(data, '$.role') IN ('user', 'assistant') GROUP BY 1"):
            msgs[sid] = n
        tools = Counter()
        for sid, tool in db.execute(
                "SELECT session_id, json_extract(data, '$.tool') FROM part"
                " WHERE json_extract(data, '$.type') = 'tool'"):
            tools[sid] += 1
            st["tool_usage"][tool or "unknown"] += 1
        model_tokens = defaultdict(Counter)
        for sid, model, provider, n in db.execute(
                "SELECT session_id, json_extract(data, '$.modelID'), json_extract(data, '$.providerID'),"
                " sum(json_extract(data, '$.tokens.total')) FROM message"
                " WHERE json_extract(data, '$.role') = 'assistant' GROUP BY 1, 2, 3"):
            st["by_model_tokens"]["%s/%s" % (provider, model)] += n or 0
            model_tokens[sid]["%s/%s" % (provider, model)] += n or 0
        for sid, cwd, agent, model, cost, tokens, created in db.execute(
                "SELECT id, directory, agent, model, cost,"
                " tokens_input + tokens_output + tokens_reasoning + tokens_cache_read + tokens_cache_write,"
                " time_created FROM session"):
            try:
                m = json.loads(model) if model else {}
                model = "%s/%s" % (m.get("providerID"), m.get("id")) if m else None
            except ValueError:
                pass
            add_session(st, parse_ts(created), cwd, agent or "unknown", model,
                        tokens or 0, msgs[sid], tools[sid], cost or 0.0, model_tokens.get(sid))
    finally:
        db.close()
    return st


# ----------------------------------------------------------------------------
# history: durable daily rollups
# ----------------------------------------------------------------------------
# Every number above is recomputed from what is on disk, but Claude Code prunes
# transcripts after cleanupPeriodDays and Codex/Grok sessions can be deleted.
# So each scanner also returns a "rollup" Counter {(metric, label, day): value}
# -- counts, tokens and cost only, no content -- and collect() merges it into
# a state file (STATE_FILE):
#
#   merged[key] = max(persisted[key], live[key])
#
# A day's numbers only grow while its transcripts exist (new or longer
# sessions) and only shrink when files are pruned, so max() keeps pruned days
# and tracks active ones. What is exported is the live scan plus
# delta = merged - live (always >= 0): a key with live data counts once, at
# its live value, and never as live + persisted. Undated records (no
# timestamp) stay live-only. Per-project, per-tool-name and per-file
# breakdowns are not persisted.
#
# The file is written atomically (temp file + fsync + rename, previous version
# kept as .bak) under an flock, so a crash or a concurrent --once run can't
# corrupt it. A corrupt file is moved aside (.corrupt-<ts>) and the .bak, if
# good, is used instead.

HISTORY_VERSION = 1
STATE_DIR = os.environ.get("CLAUDE_STATS_STATE_DIR") or os.path.join(
    HOME, ".local", "share", "claude-stats-exporter")
STATE_FILE = os.path.join(STATE_DIR, "daily-rollups.json")
HISTORY_SOURCES = ("claude", "codex", "cowork", "grok", "opencode")
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TOKEN_METRICS = {"tokens", "model_input", "model_output", "model_cache_read", "model_cache_create"}


def _num(v):
    """Round floats (cost) so float noise between scans never reads as growth."""
    if isinstance(v, float):
        v = round(v, 6)
        return int(v) if v == int(v) else v
    return v


def _parse_history(path):
    """-> {source: {(metric, label, day): value}}; raises on an unusable file."""
    with open(path) as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("sources"), dict):
        raise ValueError("no sources")
    if data.get("version") != HISTORY_VERSION:
        raise ValueError("unsupported version %r" % data.get("version"))
    out = {}
    for src, metrics in data["sources"].items():
        flat = out.setdefault(src, {})
        for metric, labels in (metrics or {}).items():
            for label, days in (labels or {}).items():
                for day, v in (days or {}).items():
                    if (DAY_RE.match(str(day)) and isinstance(v, (int, float))
                            and not isinstance(v, bool) and v > 0 and v == v):
                        flat[(metric, label, day)] = _num(v)
    return out


def load_history(path):
    """-> (history, status). Never raises: a missing file is "new"; a corrupt
    one is moved aside and the .bak (previous good version) used instead."""
    if not os.path.exists(path) and not os.path.exists(path + ".bak"):
        return {}, "new"
    try:
        return _parse_history(path), "ok"
    except (OSError, ValueError, TypeError, AttributeError) as e:
        sys.stderr.write("[claude-stats-exporter] history %s unreadable: %r\n" % (path, e))
    if os.path.exists(path):
        try:
            os.replace(path, "%s.corrupt-%d" % (path, int(time.time())))
        except OSError:
            pass
    try:
        return _parse_history(path + ".bak"), "restored"
    except (OSError, ValueError, TypeError, AttributeError):
        return {}, "corrupt"


def save_history(path, hist):
    tree = {}
    for src in sorted(hist):
        for (metric, label, day), v in hist[src].items():
            tree.setdefault(src, {}).setdefault(metric, {}).setdefault(label, {})[day] = v
    body = json.dumps({"version": HISTORY_VERSION,
                       "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       "host": os.uname().nodename,
                       "sources": tree}, sort_keys=True, separators=(",", ":"))
    d = os.path.dirname(path)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
        fh.write(body)
        fh.flush()
        os.fsync(fh.fileno())
    if os.path.exists(path):                # keep the previous version as .bak
        try:
            os.link(path, tmp + ".bak")
            os.replace(tmp + ".bak", path + ".bak")
        except OSError:
            pass
    os.replace(tmp, path)
    try:
        dfd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


def merge_history(live, path=None):
    """live: {source: Counter{(metric, label, day): value}}.
    -> (deltas {source: {key: merged - live}}, info) and persists merged."""
    path = path or STATE_FILE
    info = {"ok": True, "status": "", "days": Counter(), "first": {}, "last": {}}
    lock = None
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        lock = open(path + ".lock", "a")
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
    except OSError as e:
        sys.stderr.write("[claude-stats-exporter] history lock failed: %r\n" % (e,))
    try:
        persisted, info["status"] = load_history(path)
        if info["status"] == "corrupt":
            info["ok"] = False
        merged, deltas = {}, {}
        for src in set(live) | set(persisted):
            L, P = live.get(src) or {}, persisted.get(src) or {}
            M, D = {}, {}
            for k in set(L) | set(P):
                lv = _num(L.get(k, 0))
                m = max(lv, P.get(k, 0))
                if m > 0:
                    M[k] = m
                if m > lv:
                    D[k] = m - lv
            merged[src], deltas[src] = M, D
            days = sorted({k[2] for k in M})
            if days:
                info["days"][src] = len(days)
                info["first"][src], info["last"][src] = days[0], days[-1]
        if merged != persisted or info["status"] != "ok":
            try:
                save_history(path, merged)
            except OSError as e:
                sys.stderr.write("[claude-stats-exporter] history save failed: %r\n" % (e,))
                info["ok"] = False
        return deltas, info
    finally:
        if lock:
            lock.close()


def apply_history(src, st, delta):
    """Add the preserved (pruned) part of history onto a deep copy of a
    source's live scan result, in every family that the rollup covers."""
    st = copy.deepcopy(st)
    for (metric, label, day), d in delta.items():
        if metric.startswith("t3_"):
            k = metric[3:]
            st["t3"][k][label] += d
            if k == "tokens":
                st["t3"]["daily_tokens"][(label, day)] += d
        elif src == "claude":
            if metric in ("sessions", "messages", "tool_calls"):
                st[metric] += d
                st["daily"][day][metric] += d
            elif metric.startswith("model_"):
                st["model_tokens"][label][metric[len("model_"):]] += d
                st["tokens"] += d
                st["daily_model_tokens"][day][label] += d
            elif metric == "cost":
                st["cost_by_model"][label] += d
                st["cost"] += d
                st["daily_cost"][day] += d
        elif src == "cowork":
            if metric == "sessions":
                st["sessions"] += d
                st["daily"][day] += d
            elif metric == "model_sessions":
                st["by_model"][label] += d
        else:                               # codex, grok, opencode
            if metric in ("sessions", "messages", "tool_calls", "tokens"):
                st[metric] += d
                st["daily_" + metric][day] += d
            elif metric == "cost":
                st["cost"] += d
            elif metric in ("source_sessions", "source_tokens", "model_sessions", "model_tokens"):
                st["by_" + metric][label] += d
            elif metric.startswith("acct_"):
                st["by_account"][metric[len("acct_"):]][label] += d
    return st


# ----------------------------------------------------------------------------
# rendering
# ----------------------------------------------------------------------------
class Out:
    def __init__(self):
        self.lines = []

    def family(self, name, help_):
        self.lines.append("# HELP %s %s" % (name, help_))
        self.lines.append("# TYPE %s gauge" % name)

    def sample(self, name, value, **labels):
        if labels:
            lbl = ",".join('%s="%s"' % (k, esc(v)) for k, v in labels.items())
            self.lines.append("%s{%s} %s" % (name, lbl, fmt(value)))
        else:
            self.lines.append("%s %s" % (name, fmt(value)))

    def text(self):
        return "\n".join(self.lines) + "\n"


def fmt(v):
    if isinstance(v, float):
        return "%.4f" % v if v != int(v) else str(int(v))
    return str(v)


def render_agent(o, prefix, name, st, source_label):
    """grok_* / opencode_* families, mirroring the codex_* layout."""
    o.family(prefix + "_total_sessions", "Total %s sessions" % name)
    o.sample(prefix + "_total_sessions", st["sessions"])
    o.family(prefix + "_total_messages", "Total %s user/assistant messages" % name)
    o.sample(prefix + "_total_messages", st["messages"])
    o.family(prefix + "_total_tool_calls", "Total %s tool calls" % name)
    o.sample(prefix + "_total_tool_calls", st["tool_calls"])
    o.family(prefix + "_total_tokens", "Total %s tokens" % name)
    o.sample(prefix + "_total_tokens", st["tokens"])
    o.family(prefix + "_total_cost_usd", "%s cost in USD as recorded by the tool" % name)
    o.sample(prefix + "_total_cost_usd", round(st["cost"], 4))
    o.family(prefix + "_total_projects", "Distinct %s projects" % name)
    o.sample(prefix + "_total_projects", len(st["projects"]))
    o.family(prefix + "_sessions_by_" + source_label, "%s sessions by %s" % (name, source_label))
    for k, n in st["by_source_sessions"].most_common():
        o.sample(prefix + "_sessions_by_" + source_label, n, **{source_label: k})
    o.family(prefix + "_sessions_by_model", "%s sessions by primary model" % name)
    for k, n in st["by_model_sessions"].most_common():
        o.sample(prefix + "_sessions_by_model", n, model=k)
    o.family(prefix + "_model_tokens", "%s tokens by model" % name)
    for k, n in st["by_model_tokens"].most_common():
        o.sample(prefix + "_model_tokens", n, model=k)
    o.family(prefix + "_project_sessions", "%s sessions per project" % name)
    for k, n in st["proj_sessions"].most_common():
        o.sample(prefix + "_project_sessions", n, project=k)
    o.family(prefix + "_project_tokens", "%s tokens per project" % name)
    for k, n in st["proj_tokens"].most_common():
        o.sample(prefix + "_project_tokens", n, project=k)
    o.family(prefix + "_tool_usage_total", "%s tool invocations by name" % name)
    for k, n in st["tool_usage"].most_common():
        o.sample(prefix + "_tool_usage_total", n, tool=k)
    for key in ("sessions", "messages", "tool_calls", "tokens"):
        fam = "%s_daily_%s" % (prefix, key)
        o.family(fam, "Daily %s %s" % (name, key.replace("_", " ")))
        for d in sorted(st["daily_" + key]):
            o.sample(fam, st["daily_" + key][d], date=d)
    o.family(prefix + "_hour_sessions", "%s sessions by hour of day" % name)
    for h in sorted(st["hour_sessions"]):
        o.sample(prefix + "_hour_sessions", st["hour_sessions"][h], hour=h)


def render(cl, cache, cx, cw, gk, oc, up, hist=None):
    o = Out()

    # --- claude_stats_* : from stats-cache.json when present, else the JSONL scan
    if cache:
        o.family("claude_stats_total_sessions", "Total CLI sessions (all time)")
        o.sample("claude_stats_total_sessions", cache.get("totalSessions", 0))
        o.family("claude_stats_total_messages", "Total messages (all time)")
        o.sample("claude_stats_total_messages", cache.get("totalMessages", 0))
        ls = cache.get("longestSession") or {}
        o.family("claude_stats_longest_session_messages", "Longest session message count")
        o.sample("claude_stats_longest_session_messages", ls.get("messageCount", 0))
        o.family("claude_stats_longest_session_duration_seconds", "Longest session duration")
        o.sample("claude_stats_longest_session_duration_seconds", (ls.get("duration", 0) or 0) / 1000.0)
        mu = cache.get("modelUsage") or {}
        for key, help_, field in (
                ("claude_stats_model_input_tokens", "Input tokens by model (all time)", "inputTokens"),
                ("claude_stats_model_output_tokens", "Output tokens by model (all time)", "outputTokens"),
                ("claude_stats_model_cache_read_tokens", "Cache read tokens by model", "cacheReadInputTokens"),
                ("claude_stats_model_cache_create_tokens", "Cache creation tokens by model", "cacheCreationInputTokens")):
            o.family(key, help_)
            for model, u in mu.items():
                o.sample(key, (u or {}).get(field, 0), model=model)
        o.family("claude_stats_hour_sessions", "Sessions started by hour of day")
        for h, n in sorted((cache.get("hourCounts") or {}).items(), key=lambda kv: int(kv[0])):
            o.sample("claude_stats_hour_sessions", n, hour=str(int(h)))
        da = cache.get("dailyActivity") or []
        for key, help_, field in (
                ("claude_stats_daily_messages", "Messages per day", "messageCount"),
                ("claude_stats_daily_sessions", "Sessions per day", "sessionCount"),
                ("claude_stats_daily_tool_calls", "Tool calls per day", "toolCallCount")):
            o.family(key, help_)
            for d in da:
                o.sample(key, d.get(field, 0), date=d.get("date"))
        o.family("claude_stats_daily_tokens", "Tokens per day per model")
        for d in cache.get("dailyModelTokens") or []:
            for model, n in (d.get("tokensByModel") or {}).items():
                o.sample("claude_stats_daily_tokens", n, date=d.get("date"), model=model)
    else:
        o.family("claude_stats_total_sessions", "Total CLI sessions (all time)")
        o.sample("claude_stats_total_sessions", cl["sessions"])
        o.family("claude_stats_total_messages", "Total messages (all time)")
        o.sample("claude_stats_total_messages", cl["messages"])
        o.family("claude_stats_longest_session_messages", "Longest session message count")
        o.sample("claude_stats_longest_session_messages", cl["longest_msgs"])
        o.family("claude_stats_longest_session_duration_seconds", "Longest session duration")
        o.sample("claude_stats_longest_session_duration_seconds", cl["longest_dur"])
        for key, help_, field in (
                ("claude_stats_model_input_tokens", "Input tokens by model (all time)", "input"),
                ("claude_stats_model_output_tokens", "Output tokens by model (all time)", "output"),
                ("claude_stats_model_cache_read_tokens", "Cache read tokens by model", "cache_read"),
                ("claude_stats_model_cache_create_tokens", "Cache creation tokens by model", "cache_create")):
            o.family(key, help_)
            for model, c in cl["model_tokens"].items():
                o.sample(key, c[field], model=model)
        o.family("claude_stats_hour_sessions", "Sessions started by hour of day")
        for h in sorted(cl["hour_sessions"]):
            o.sample("claude_stats_hour_sessions", cl["hour_sessions"][h], hour=str(h))
        for key, help_, field in (
                ("claude_stats_daily_messages", "Messages per day", "messages"),
                ("claude_stats_daily_sessions", "Sessions per day", "sessions"),
                ("claude_stats_daily_tool_calls", "Tool calls per day", "tool_calls")):
            o.family(key, help_)
            for d in sorted(cl["daily"]):
                o.sample(key, cl["daily"][d][field], date=d)
        o.family("claude_stats_daily_tokens", "Tokens per day per model")
        for d in sorted(cl["daily_model_tokens"]):
            for model, n in cl["daily_model_tokens"][d].items():
                o.sample("claude_stats_daily_tokens", n, date=d, model=model)

    # --- per project
    P = cl["projects"]
    o.family("claude_project_sessions", "Sessions per project")
    for p, v in P.items():
        o.sample("claude_project_sessions", len(v["sessions"]), project=p)
    o.family("claude_project_messages", "Messages per project")
    for p, v in P.items():
        o.sample("claude_project_messages", v["messages"], project=p)
    o.family("claude_project_tool_calls", "Tool calls per project")
    for p, v in P.items():
        o.sample("claude_project_tool_calls", v["tool_calls"], project=p)
    o.family("claude_project_files_edited", "Unique files edited per project")
    for p, v in P.items():
        o.sample("claude_project_files_edited", len(v["edited"]), project=p)
    o.family("claude_project_files_read", "Unique files read per project")
    for p, v in P.items():
        o.sample("claude_project_files_read", len(v["read"]), project=p)

    o.family("claude_tool_usage_total", "Total tool invocations by tool name")
    for t, n in cl["tool_usage"].most_common():
        o.sample("claude_tool_usage_total", n, tool=t)
    o.family("claude_file_edit_count", "Edit count per file (top 30)")
    for f, n in cl["file_edits"].most_common(TOP_FILES):
        o.sample("claude_file_edit_count", n, file=short_path(f))
    o.family("claude_file_read_count", "Read count per file (top 30)")
    for f, n in cl["file_reads"].most_common(TOP_FILES):
        o.sample("claude_file_read_count", n, file=short_path(f))
    o.family("claude_skill_usage_total", "Skill invocations by name")
    for s, n in cl["skill_usage"].most_common():
        o.sample("claude_skill_usage_total", n, skill=s)

    # --- deep (JSONL) totals
    o.family("claude_deep_total_sessions", "Total sessions (JSONL scan)")
    o.sample("claude_deep_total_sessions", cl["sessions"])
    o.family("claude_deep_total_messages", "Total messages (JSONL scan)")
    o.sample("claude_deep_total_messages", cl["messages"])
    o.family("claude_deep_total_tool_calls", "Total tool calls (JSONL scan)")
    o.sample("claude_deep_total_tool_calls", cl["tool_calls"])
    o.family("claude_deep_unique_files_edited", "Total unique files edited")
    o.sample("claude_deep_unique_files_edited", cl["unique_edited"])
    o.family("claude_deep_unique_files_read", "Total unique files read")
    o.sample("claude_deep_unique_files_read", cl["unique_read"])
    o.family("claude_deep_total_projects", "Total projects")
    o.sample("claude_deep_total_projects", len(P))
    o.family("claude_deep_total_tokens", "Total tokens from JSONL usage data")
    o.sample("claude_deep_total_tokens", cl["tokens"])
    for key, help_, field in (
            ("claude_deep_model_input_tokens", "Input tokens by model (JSONL)", "input"),
            ("claude_deep_model_output_tokens", "Output tokens by model (JSONL)", "output"),
            ("claude_deep_model_cache_read_tokens", "Cache read tokens by model (JSONL)", "cache_read"),
            ("claude_deep_model_cache_create_tokens", "Cache create tokens by model (JSONL)", "cache_create")):
        o.family(key, help_)
        for model, c in cl["model_tokens"].items():
            o.sample(key, c[field], model=model)
    o.family("claude_deep_daily_messages", "Daily messages (JSONL scan)")
    for d in sorted(cl["daily"]):
        o.sample("claude_deep_daily_messages", cl["daily"][d]["messages"], date=d)
    o.family("claude_deep_daily_tool_calls", "Daily tool calls (JSONL scan)")
    for d in sorted(cl["daily"]):
        o.sample("claude_deep_daily_tool_calls", cl["daily"][d]["tool_calls"], date=d)

    o.family("claude_cost_by_model_usd", "Estimated cost in USD by model (JSONL)")
    for model, c in cl["cost_by_model"].items():
        o.sample("claude_cost_by_model_usd", round(c, 4), model=model)
    o.family("claude_total_cost_usd", "Total estimated cost in USD (JSONL)")
    o.sample("claude_total_cost_usd", round(cl["cost"], 4))
    o.family("claude_daily_cost_usd", "Estimated daily cost in USD")
    for d in sorted(cl["daily_cost"]):
        o.sample("claude_daily_cost_usd", round(cl["daily_cost"][d], 4), date=d)

    # --- codex
    o.family("codex_total_sessions", "Total Codex sessions")
    o.sample("codex_total_sessions", cx["sessions"])
    o.family("codex_total_tokens", "Total tokens used by Codex")
    o.sample("codex_total_tokens", cx["tokens"])
    o.family("codex_sessions_by_source", "Sessions by source (cli/vscode/exec)")
    for s, n in cx["by_source_sessions"].items():
        o.sample("codex_sessions_by_source", n, source=s)
    o.family("codex_tokens_by_source", "Tokens by source")
    for s, n in cx["by_source_tokens"].items():
        o.sample("codex_tokens_by_source", n, source=s)
    for key, help_ in (("sessions", "Sessions"), ("tokens", "Tokens"), ("messages", "Messages"),
                       ("tool_calls", "Tool calls")):
        o.family("codex_%s_by_account" % key, "%s by ChatGPT account (personal/business)" % help_)
        for a, n in sorted(cx["by_account"][key].items()):
            o.sample("codex_%s_by_account" % key, n, account=a)
    o.family("codex_cost_by_account_usd", "Estimated Codex cost in USD by ChatGPT account")
    for a, n in sorted(cx["by_account"]["cost"].items()):
        o.sample("codex_cost_by_account_usd", round(n, 4), account=a)
    o.family("codex_project_sessions", "Sessions per project")
    for p, n in cx["proj_sessions"].items():
        o.sample("codex_project_sessions", n, project=p)
    o.family("codex_project_tokens", "Tokens per project")
    for p, n in cx["proj_tokens"].items():
        o.sample("codex_project_tokens", n, project=p)
    o.family("codex_daily_sessions", "Daily Codex sessions")
    for d in sorted(cx["daily_sessions"]):
        o.sample("codex_daily_sessions", cx["daily_sessions"][d], date=d)
    o.family("codex_daily_tokens", "Daily Codex tokens")
    for d in sorted(cx["daily_tokens"]):
        o.sample("codex_daily_tokens", cx["daily_tokens"][d], date=d)
    o.family("codex_hour_sessions", "Sessions by hour of day")
    for h in sorted(cx["hour_sessions"]):
        o.sample("codex_hour_sessions", cx["hour_sessions"][h], hour=h)
    o.family("codex_total_messages", "Total messages (JSONL scan)")
    o.sample("codex_total_messages", cx["messages"])
    o.family("codex_total_tool_calls", "Total tool calls (JSONL scan)")
    o.sample("codex_total_tool_calls", cx["tool_calls"])
    o.family("codex_tool_usage_total", "Tool invocations by name")
    for t, n in cx["tool_usage"].most_common():
        o.sample("codex_tool_usage_total", n, tool=t)
    o.family("codex_daily_messages", "Daily messages (JSONL)")
    for d in sorted(cx["daily_messages"]):
        o.sample("codex_daily_messages", cx["daily_messages"][d], date=d)
    o.family("codex_daily_tool_calls", "Daily tool calls (JSONL)")
    for d in sorted(cx["daily_tool_calls"]):
        o.sample("codex_daily_tool_calls", cx["daily_tool_calls"][d], date=d)

    # --- cowork
    o.family("cowork_total_sessions", "Total Cowork sessions")
    o.sample("cowork_total_sessions", cw["sessions"])
    o.family("cowork_total_projects", "Distinct projects (cwd) used in Cowork")
    o.sample("cowork_total_projects", cw["projects"])
    o.family("cowork_total_active_seconds", "Summed session active time (createdAt..lastActivityAt)")
    o.sample("cowork_total_active_seconds", int(cw["active"]))
    o.family("cowork_sessions_by_model", "Cowork sessions by model")
    for m, n in cw["by_model"].most_common():
        o.sample("cowork_sessions_by_model", n, model=m)
    o.family("cowork_project_sessions", "Cowork sessions per project")
    for p, n in cw["proj_sessions"].most_common():
        o.sample("cowork_project_sessions", n, project=p)
    o.family("cowork_daily_sessions", "Cowork sessions per day")
    for d in sorted(cw["daily"]):
        o.sample("cowork_daily_sessions", cw["daily"][d], date=d)
    o.family("cowork_hour_sessions", "Cowork sessions by hour of day")
    for h in sorted(cw["hourly"]):
        o.sample("cowork_hour_sessions", cw["hourly"][h], hour=h)

    # --- grok / opencode
    render_agent(o, "grok", "Grok Build", gk, "source")
    render_agent(o, "opencode", "OpenCode", oc, "agent")

    # --- cross-tool aggregates
    all_projects = (set(P) | set(cx["proj_sessions"]) | cw["project_names"]
                    | gk["projects"] | oc["projects"])
    tools = (("claude", cl), ("codex", cx), ("grok", gk), ("opencode", oc))
    o.family("ai_total_sessions", "Total sessions across all AI tools")
    o.sample("ai_total_sessions", sum(t["sessions"] for _, t in tools) + cw["sessions"])
    for key in ("messages", "tool_calls", "tokens"):
        o.family("ai_total_" + key, "Total %s across all AI tools" % key.replace("_", " "))
        o.sample("ai_total_" + key, sum(t[key] for _, t in tools))
    o.family("ai_total_projects", "Total projects across all AI tools")
    o.sample("ai_total_projects", len(all_projects))
    o.family("ai_sessions_by_tool", "Sessions by AI tool")
    for name, t in tools:
        o.sample("ai_sessions_by_tool", t["sessions"], tool=name)
    o.sample("ai_sessions_by_tool", cw["sessions"], tool="cowork")
    for key, help_ in (("messages", "Messages"), ("tool_calls", "Tool calls"), ("tokens", "Tokens")):
        o.family("ai_%s_by_tool" % key, "%s by AI tool" % help_)
        for name, t in tools:
            o.sample("ai_%s_by_tool" % key, t[key], tool=name)
    o.family("ai_total_cost_usd", "Estimated total cost in USD across all AI tools")
    o.sample("ai_total_cost_usd", round(sum(t["cost"] for _, t in tools), 4))
    o.family("ai_cost_by_tool_usd", "Cost in USD by AI tool")
    for name, t in tools:
        o.sample("ai_cost_by_tool_usd", round(t["cost"], 4), tool=name)
    o.family("ai_daily_messages_by_tool", "Daily messages by AI tool")
    for name, t in (("claude", {"daily_messages": {d: v["messages"] for d, v in cl["daily"].items()}}),
                    ("codex", cx), ("grok", gk), ("opencode", oc)):
        for d in sorted(t["daily_messages"]):
            o.sample("ai_daily_messages_by_tool", t["daily_messages"][d], tool=name, date=d)

    # --- T3 Code: sessions T3 launched, by provider. A subset of the per-tool
    # families above (same transcripts), so never add these to ai_total_*.
    t3s = (("claude", cl["t3"]), ("codex", cx["t3"]), ("grok", gk["t3"]))
    for key, help_ in (("sessions", "Sessions launched from T3 Code"),
                       ("messages", "Messages in T3 Code sessions"),
                       ("tokens", "Tokens in T3 Code sessions (subset of ai_tokens_by_tool)")):
        o.family("t3_%s_by_provider" % key, "%s by provider" % help_)
        for prov, t in t3s:
            o.sample("t3_%s_by_provider" % key, t[key][prov], provider=prov)
    o.family("t3_cost_by_provider_usd", "Estimated cost in USD of T3 Code sessions by provider")
    for prov, t in t3s:
        o.sample("t3_cost_by_provider_usd", round(t["cost"][prov], 4), provider=prov)
    o.family("t3_daily_tokens", "Daily tokens in T3 Code sessions by provider")
    for prov, t in t3s:
        for (p_, d) in sorted(t["daily_tokens"]):
            if p_ == prov:
                o.sample("t3_daily_tokens", t["daily_tokens"][(p_, d)], provider=prov, date=d)

    o.family("codex_rollout_files", "Codex rollout files scanned, by kind (live/archived, jsonl/zst, zst_skipped, failed)")
    for k, n in sorted(cx["files"].items()):
        o.sample("codex_rollout_files", n, kind=k)

    # --- exporter health
    o.family("claude_stats_exporter_scrape_duration_seconds", "Time to rescan all sources")
    o.sample("claude_stats_exporter_scrape_duration_seconds", round(cl.get("_elapsed", 0.0), 3))
    o.family("claude_stats_exporter_last_success_timestamp_seconds", "Unix time of the last successful rescan")
    o.sample("claude_stats_exporter_last_success_timestamp_seconds", int(cl.get("_ts", 0)))
    o.family("claude_stats_exporter_source_up", "1 if the source's last scan succeeded (0 = serving its last good data)")
    for name, ok in sorted(up.items()):
        o.sample("claude_stats_exporter_source_up", 1 if ok else 0, source=name)
    if hist is not None:
        info = hist["info"]
        o.family("claude_stats_exporter_history_ok",
                 "1 if the daily-rollup history file loaded and saved cleanly")
        o.sample("claude_stats_exporter_history_ok", 1 if info["ok"] else 0)
        o.family("claude_stats_exporter_history_days", "Days held in the daily-rollup history, by source")
        for src in HISTORY_SOURCES:
            o.sample("claude_stats_exporter_history_days", info["days"].get(src, 0), source=src)
        o.family("claude_stats_exporter_history_preserved_tokens",
                 "Tokens exported from history only (transcripts pruned), by source")
        for src in HISTORY_SOURCES:
            o.sample("claude_stats_exporter_history_preserved_tokens",
                     sum(v for k, v in hist["deltas"].get(src, {}).items() if k[0] in TOKEN_METRICS),
                     source=src)
    return o.text()


LAST_GOOD = {}


def scan(name, fn, up):
    """Run one source's scanner; on failure keep its last good result so a
    format change in one tool doesn't freeze every other tool's metrics."""
    try:
        LAST_GOOD[name] = fn()
        up[name] = True
    except Exception as e:
        sys.stderr.write("[claude-stats-exporter] %s scan failed: %r\n" % (name, e))
        up[name] = False
        if name not in LAST_GOOD:
            raise
    return LAST_GOOD[name]


HISTORY = {"enabled": True, "path": None}


def collect():
    t0 = time.time()
    up = {}
    res = {
        "claude": scan("claude", scan_claude, up),
        "codex": scan("codex", scan_codex, up),
        "cowork": scan("cowork", scan_cowork, up),
        "grok": scan("grok", scan_grok, up),
        "opencode": scan("opencode", scan_opencode, up),
    }
    cache = load_stats_cache()
    hist = None
    if HISTORY["enabled"]:
        try:
            deltas, info = merge_history({k: v["rollup"] for k, v in res.items()}, HISTORY["path"])
            for src, d in deltas.items():
                if d and src in res:
                    res[src] = apply_history(src, res[src], d)   # copy: LAST_GOOD stays live
            hist = {"deltas": deltas, "info": info}
        except Exception as e:      # history must never take the live metrics down
            sys.stderr.write("[claude-stats-exporter] history merge failed: %r\n" % (e,))
            hist = {"deltas": {}, "info": {"ok": False, "days": Counter()}}
    cl = dict(res["claude"])
    cl["_elapsed"] = time.time() - t0
    cl["_ts"] = time.time()
    return render(cl, cache, res["codex"], res["cowork"], res["grok"], res["opencode"], up, hist)


# ----------------------------------------------------------------------------
# server
# ----------------------------------------------------------------------------
class State:
    text = "# exporter warming up\n"
    lock = threading.Lock()


def refresher(interval):
    while True:
        try:
            body = collect()
            with State.lock:
                State.text = body
        except Exception as e:  # keep serving the last good scrape
            sys.stderr.write("[claude-stats-exporter] collect failed: %r\n" % (e,))
        time.sleep(interval)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.split("?")[0] not in ("/metrics", "/"):
            self.send_response(404)
            self.end_headers()
            return
        with State.lock:
            body = State.text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt_, *args):
        return


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=9101)
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--interval", type=int, default=300, help="rescan interval in seconds")
    ap.add_argument("--once", action="store_true", help="print metrics to stdout and exit")
    ap.add_argument("--state-file", default=STATE_FILE,
                    help="daily-rollup history file (default: %(default)s)")
    ap.add_argument("--no-history", action="store_true",
                    help="export the live scan only; don't read or write the history file")
    args = ap.parse_args()
    HISTORY["path"] = args.state_file
    HISTORY["enabled"] = not args.no_history
    if args.once:
        sys.stdout.write(collect())
        return
    threading.Thread(target=refresher, args=(args.interval,), daemon=True).start()
    srv = HTTPServer((args.bind, args.port), Handler)
    sys.stderr.write("[claude-stats-exporter] listening on %s:%d\n" % (args.bind, args.port))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
