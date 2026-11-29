"""Run: python3 -m unittest apps/media/media/filebot-watch/test_watch.py"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import watch  # noqa: E402

RUN = [
    "Run script [fn:amc] at [Tue Nov 24 07:49:58 EST 2026]",
    "Input: /output/complete/radarr/A/A.mkv",
]


class ParserTest(unittest.TestCase):
    def feed(self, lines):
        parser = watch.Parser()
        return [event for line in lines for event in parser.feed(line)]

    def test_move(self):
        events = self.feed(RUN + ["[MOVE] from [/output/complete/radarr/A [1080p]/A.mkv] to [/output/Movies/A (2015)/A (2015).mkv]",
                                  "Processed 1 file", "Done ヾ(＠⌒ー⌒＠)ノ"])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event"], "moved")
        self.assertEqual(events[0]["source"], "/output/complete/radarr/A [1080p]/A.mkv")
        self.assertEqual(events[0]["dest"], "/output/Movies/A (2015)/A (2015).mkv")

    def test_failed_reported_once(self):
        events = self.feed(RUN + [
            "[AUTO] Failed to process [/output/complete/radarr/B/B.mkv] because [/output/Movies/B (2026)/B (2026).mkv] already exists and cannot be deleted: Access Denied",
            "Processed 0 files", "Finished without processing any files", "Failure (×_×)⌒☆"])
        self.assertEqual([e["event"] for e in events], ["failed"])
        self.assertEqual(events[0]["source"], "/output/complete/radarr/B/B.mkv")
        self.assertIn("already exists", events[0]["reason"])

    def test_skipped(self):
        events = self.feed(RUN + ["[AUTO] Skipped [/output/complete/radarr/C.mkv] because [/output/Movies/C (2026)/C (2026).mkv] already exists",
                                  "Failure (×_×)⌒☆"])
        self.assertEqual([e["event"] for e in events], ["skipped"])

    def test_unexplained_failure(self):
        events = self.feed(RUN + ["Something broke", "Failure (×_×)⌒☆"])
        self.assertEqual(events[0]["event"], "run_failed")
        self.assertIn("Something broke", events[0]["tail"])

    def test_noise_ignored(self):
        self.assertEqual(self.feed(RUN + ["Access Denied: /output/Movies/X/movie.nfo", "No files selected for processing",
                                          "Done ¯\\_(ツ)_/¯"]), [])


class FileTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        watch.LOG = os.path.join(self.dir.name, "amc.log")
        watch.EXCLUDES = os.path.join(self.dir.name, "excludes.txt")

    def tearDown(self):
        self.dir.cleanup()

    def test_tail_starts_at_end_then_reads_new_lines(self):
        with open(watch.LOG, "w") as handle:
            handle.write("old line\n")
        state, lines = watch.read_new_lines(None)
        self.assertEqual(lines, [])
        with open(watch.LOG, "a") as handle:
            handle.write("new line\npartial")
        state, lines = watch.read_new_lines(state)
        self.assertEqual(lines, ["new line"])
        with open(watch.LOG, "a") as handle:
            handle.write(" done\n")
        state, lines = watch.read_new_lines(state)
        self.assertEqual(lines, ["partial done"])

    def test_truncation_restarts_from_top(self):
        with open(watch.LOG, "w") as handle:
            handle.write("a\nb\nc\n")
        state, _ = watch.read_new_lines(None)
        with open(watch.LOG, "w") as handle:
            handle.write("d\n")
        _, lines = watch.read_new_lines(state)
        self.assertEqual(lines, ["d"])

    def test_remove_exclude(self):
        with open(watch.EXCLUDES, "w") as handle:
            handle.write("/output/complete/radarr/A.mkv\n/output/complete/radarr/B.mkv\n")
        self.assertTrue(watch.remove_exclude("/output/complete/radarr/A.mkv"))
        self.assertFalse(watch.remove_exclude("/output/complete/radarr/A.mkv"))
        with open(watch.EXCLUDES) as handle:
            self.assertEqual(handle.read(), "/output/complete/radarr/B.mkv\n")


class QueueTest(unittest.TestCase):
    def test_partial_delivery_keeps_the_rest(self):
        with tempfile.TemporaryDirectory() as folder:
            watch.QUEUE = os.path.join(folder, "q.jsonl")
            watch.enqueue([{"n": 1}, {"n": 2}, {"n": 3}])
            sent = []

            def fake_post(event):
                if event["n"] == 2:
                    raise OSError("down")
                sent.append(event["n"])

            original, watch.post_event = watch.post_event, fake_post
            try:
                watch.flush_queue()
            finally:
                watch.post_event = original
            self.assertEqual(sent, [1])
            with open(watch.QUEUE) as handle:
                self.assertEqual([json.loads(line)["n"] for line in handle], [2, 3])


if __name__ == "__main__":
    unittest.main()
