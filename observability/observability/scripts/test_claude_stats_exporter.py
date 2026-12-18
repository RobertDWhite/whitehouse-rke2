#!/usr/bin/python3
"""Smoke tests for claude-stats-exporter's daily-rollup history.

Builds a fake $HOME with Claude, Codex and Grok sessions, then checks that
deleting old transcripts never lowers the exported totals once they have been
persisted, that repeated scans never double count, and that a corrupt history
file is survived. Stdlib only:  python3 test_claude_stats_exporter.py
"""

import importlib.util
import json
import os
import re
import shutil
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
OLD, NEW = "2026-01-01", "2026-01-05"


def load_exporter(home):
    os.environ["HOME"] = home
    os.environ.pop("CLAUDE_STATS_STATE_DIR", None)
    spec = importlib.util.spec_from_file_location(
        "claude_stats_exporter", os.path.join(HERE, "claude-stats-exporter.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read(path):
    with open(path) as fh:
        return fh.read()


def parse(text):
    out = {}
    for line in text.splitlines():
        if line and not line.startswith("#"):
            k, v = line.rsplit(" ", 1)
            out[k] = float(v)
    return out


def write_jsonl(path, recs, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode) as fh:
        for r in recs:
            fh.write(json.dumps(r) + "\n")


def claude_turn(sid, day, mid, inp, out, entry="cli", tool=None):
    ts = "%sT12:00:00Z" % day
    content = [{"type": "text", "text": "x"}]
    if tool:
        content.append({"type": "tool_use", "id": "tu-" + mid, "name": tool, "input": {}})
    return [
        {"type": "user", "sessionId": sid, "timestamp": ts, "cwd": "/w/GitHub/demo",
         "entrypoint": entry, "message": {"role": "user", "content": "hi"}},
        {"type": "assistant", "sessionId": sid, "timestamp": ts, "cwd": "/w/GitHub/demo",
         "entrypoint": entry,
         "message": {"id": mid, "model": "claude-opus-4-5", "content": content,
                     "usage": {"input_tokens": inp, "output_tokens": out,
                               "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 10}}},
    ]


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="cse-test-")
        self._env = dict(os.environ)
        self.ex = load_exporter(self.home)
        self.state = os.path.join(self.home, ".local", "share", "claude-stats-exporter",
                                  "daily-rollups.json")
        self.ex.HISTORY.update(enabled=True, path=self.state)
        proj = os.path.join(self.home, ".claude", "projects", "-w-GitHub-demo")
        self.claude_old = os.path.join(proj, "sess-old.jsonl")
        self.claude_old2 = os.path.join(proj, "sess-old2.jsonl")
        self.claude_new = os.path.join(proj, "sess-new.jsonl")
        write_jsonl(self.claude_old, claude_turn("sess-old", OLD, "m1", 100, 50, tool="Edit"))
        write_jsonl(self.claude_old2, claude_turn("sess-old2", OLD, "m2", 7, 3))
        write_jsonl(self.claude_new, claude_turn("sess-new", NEW, "m3", 200, 20, entry="t3-code"))
        self.codex_old = os.path.join(self.home, ".codex", "sessions", "2026", "01", "01",
                                      "rollout-2026-01-01T12-00-00-aaaa.jsonl")
        write_jsonl(self.codex_old, [
            {"type": "session_meta", "payload": {"originator": "t3-code", "cwd": "/w/GitHub/demo",
                                                 "timestamp": OLD + "T12:00:00Z"}},
            {"type": "response_item", "payload": {"type": "message", "role": "user"}},
            {"type": "response_item", "payload": {"type": "function_call", "name": "shell"}},
            {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {
                "input_tokens": 4000, "cached_input_tokens": 1000, "output_tokens": 1000,
                "total_tokens": 5000}}}},
        ])
        self.grok_old = os.path.join(self.home, ".grok", "sessions", "%2Fw", "g1")
        os.makedirs(self.grok_old)
        with open(os.path.join(self.grok_old, "summary.json"), "w") as fh:
            json.dump({"request_id": "t3-1", "created_at": OLD + "T12:00:00Z",
                       "info": {"cwd": "/w/GitHub/demo"}}, fh)
        with open(os.path.join(self.grok_old, "usage.json"), "w") as fh:
            json.dump({"session": {"totalTokens": 900, "costUsdTicks": 5 * 10 ** 9,
                                   "primaryModelId": "grok-4",
                                   "modelUsage": {"grok-4": {"totalTokens": 900}}}}, fh)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self.home, ignore_errors=True)

    def scrape(self):
        return parse(self.ex.collect())

    def assertSameTotals(self, a, b, keys):
        for k in keys:
            self.assertAlmostEqual(a.get(k, 0), b.get(k, 0), places=4, msg=k)

    TOTALS = [
        "ai_total_tokens", "ai_total_sessions", "ai_total_messages", "ai_total_tool_calls",
        "ai_total_cost_usd", 'ai_tokens_by_tool{tool="claude"}', 'ai_tokens_by_tool{tool="codex"}',
        'ai_tokens_by_tool{tool="grok"}', "claude_deep_total_tokens", "claude_total_cost_usd",
        'claude_deep_model_input_tokens{model="claude-opus-4-5"}',
        'claude_cost_by_model_usd{model="claude-opus-4-5"}',
        "codex_total_tokens", 'codex_tokens_by_account{account="business"}',
        'codex_tokens_by_source{source="t3"}', "grok_total_tokens", 'grok_model_tokens{model="grok-4"}',
        'grok_total_cost_usd', 't3_tokens_by_provider{provider="claude"}',
        't3_tokens_by_provider{provider="codex"}', 't3_tokens_by_provider{provider="grok"}',
        't3_sessions_by_provider{provider="codex"}',
        'claude_stats_daily_tokens{date="%s",model="claude-opus-4-5"}' % OLD,
        'codex_daily_tokens{date="%s"}' % OLD, 'grok_daily_tokens{date="%s"}' % OLD,
        'claude_daily_cost_usd{date="%s"}' % OLD,
    ]

    def test_pruning_keeps_totals_and_never_double_counts(self):
        m1 = self.scrape()
        self.assertEqual(m1['ai_tokens_by_tool{tool="claude"}'], (100 + 50 + 1010) + (7 + 3 + 1010) + (200 + 20 + 1010))
        self.assertEqual(m1["codex_total_tokens"], 5000)
        self.assertTrue(os.path.exists(self.state))
        self.assertEqual(m1["claude_stats_exporter_history_ok"], 1)

        m2 = self.scrape()                          # rescan: idempotent
        self.assertSameTotals(m1, m2, self.TOTALS)

        # Prune one of two transcripts of OLD (partial day), then all of OLD.
        os.remove(self.claude_old2)
        self.assertSameTotals(m1, self.scrape(), self.TOTALS)
        os.remove(self.claude_old)
        os.remove(self.codex_old)
        shutil.rmtree(self.grok_old)
        m3 = self.scrape()
        self.assertSameTotals(m1, m3, self.TOTALS)
        self.assertGreater(m3['claude_stats_exporter_history_preserved_tokens{source="claude"}'], 0)
        self.assertEqual(m3['claude_stats_exporter_history_preserved_tokens{source="codex"}'], 5000)

        # Live-only view really did drop, so history is what kept the totals.
        self.ex.HISTORY["enabled"] = False
        live = self.scrape()
        self.ex.HISTORY["enabled"] = True
        self.assertLess(live["ai_total_tokens"], m1["ai_total_tokens"])

        # A still-live day keeps growing by exactly the new usage (no live+persisted).
        write_jsonl(self.claude_new, claude_turn("sess-new", NEW, "m4", 5, 5, entry="t3-code"), mode="a")
        m4 = self.scrape()
        self.assertEqual(m4["ai_total_tokens"], m1["ai_total_tokens"] + 1020)
        self.assertEqual(m4['t3_tokens_by_provider{provider="claude"}'],
                         m1['t3_tokens_by_provider{provider="claude"}'] + 1020)
        self.assertSameTotals(m4, self.scrape(), ["ai_total_tokens", "ai_total_messages"])

    def test_corrupt_history_recovers(self):
        m1 = self.scrape()
        self.scrape()                               # second save leaves a .bak
        os.remove(self.claude_old)
        with open(self.state, "w") as fh:
            fh.write("{not json")
        m2 = self.scrape()                          # falls back to .bak
        self.assertSameTotals(m1, m2, ["ai_total_tokens", "claude_deep_total_tokens"])
        self.assertEqual(m2["claude_stats_exporter_history_ok"], 1)
        self.assertTrue([f for f in os.listdir(os.path.dirname(self.state)) if ".corrupt-" in f])
        json.loads(read(self.state))                 # rewritten, valid

        for p in (self.state, self.state + ".bak"):
            with open(p, "w") as fh:
                fh.write("garbage")
        m3 = self.scrape()                          # no crash, live data still served
        self.assertEqual(m3["claude_stats_exporter_history_ok"], 0)
        self.assertGreater(m3["ai_total_tokens"], 0)
        json.loads(read(self.state))

    def test_state_file_has_no_content(self):
        self.scrape()
        body = read(self.state)
        self.assertNotIn("hi", re.sub(r'"(host|updated)":"[^"]*"', "", body).replace("history", ""))
        data = json.loads(body)
        self.assertEqual(data["version"], 1)
        self.assertEqual(set(data["sources"]), {"claude", "codex", "grok"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
