"""Transient NFS listing errors must not crash capture or the voice decoder."""
import ast
import errno
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import yaml

APP = Path(__file__).parents[1]


def load(configmap, script, names, **scope):
    """Load functions only; never start the flowgraph or the scan loop."""
    tree = ast.parse(yaml.safe_load((APP / configmap).read_text())['data'][script])
    tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {n.name for n in tree.body} == set(names)
    exec(compile(tree, script, 'exec'), scope)
    return scope


def flaky(failures):
    """os.listdir that raises EREMOTEIO's stand-in `failures` times, then works."""
    left = [failures]

    def listdir(path):
        if left[0]:
            left[0] -= 1
            raise OSError(errno.EIO, 'Remote I/O error')
        return os.listdir(path)
    return listdir


class NfsListingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def capture(self, failures):
        fake_os = SimpleNamespace(listdir=flaky(failures), remove=os.remove, path=os.path)
        return load('04-unified-sdr-configmap.yaml', 'unified_sdr.py', ['remove_stale_parts'],
                    os=fake_os, time=Mock())['remove_stale_parts']

    def test_capture_cleanup_retries_and_keeps_other_captures_files(self):
        for name in ('a.wav.2m.part', 'b.wav.hf.part'):
            (self.dir / name).touch()
        self.capture(1)(str(self.dir), '.2m.part')
        self.assertEqual([p.name for p in self.dir.iterdir()], ['b.wav.hf.part'])

    def test_capture_starts_even_if_listing_keeps_failing(self):
        self.capture(99)(str(self.dir), '.2m.part')

    def test_voice_scan_survives_listing_errors(self):
        (self.dir / f'146940000_{int(time.time())}.wav').write_bytes(b'x')
        for failures, expected in ((0, 1), (1, 1), (3, 0)):
            with self.subTest(failures=failures):
                scope = load('10a-voice-decoder-configmap.yaml', 'transcribe.py',
                             ['list_dir', 'iter_wav_candidates'],
                             os=SimpleNamespace(listdir=flaky(failures), path=os.path),
                             time=SimpleNamespace(time=time.time, sleep=Mock()),
                             AUDIO_DIRS=(str(self.dir),), TEXT_DIR=str(self.dir),
                             _SCAN_WINDOW_SEC=7200)
                self.assertEqual(len(scope['iter_wav_candidates']()[1]), expected)


if __name__ == '__main__':
    unittest.main()
