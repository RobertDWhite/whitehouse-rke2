"""Regression against the pinned upstream MCP outcome recorder.

Runs inside the pinned Hermes image (tools.mcp importable); skipped elsewhere.
"""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from matrix_gateway import patch_mcp_tool_errors

try:
    from tools.mcp import handlers, models, policy
except ImportError:
    handlers = models = policy = None


@unittest.skipIf(policy is None, "requires the pinned Hermes image")
class CircuitBreakerTests(unittest.TestCase):
    def test_tool_errors_do_not_disable_other_tools_but_transport_failures_do(self):
        patch_mcp_tool_errors(policy, handlers)
        tool_error = json.dumps({"error": "invalid arguments"})
        for _ in range(models._CIRCUIT_BREAKER_THRESHOLD + 1):
            self.assertEqual(handlers._record_call_outcome("media", tool_error), tool_error)
        self.assertIsNone(policy._check_circuit_breaker("media"))
        for _ in range(models._CIRCUIT_BREAKER_THRESHOLD):
            models._bump_server_error("media")
        self.assertIn("unreachable", policy._check_circuit_breaker("media"))
        handlers._record_call_outcome("media", json.dumps({"result": "ok"}))
        self.assertIsNone(policy._check_circuit_breaker("media"))

    def test_refuses_to_start_on_an_unknown_recorder(self):
        def _record_call_outcome(server_name, result):
            return result
        fake = type(sys)("fake_policy")
        fake._record_call_outcome = _record_call_outcome
        with self.assertRaises(RuntimeError):
            patch_mcp_tool_errors(fake, fake)


if __name__ == "__main__":
    unittest.main()
