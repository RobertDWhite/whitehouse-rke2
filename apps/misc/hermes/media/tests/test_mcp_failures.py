"""Regression against the actual pinned upstream MCP handler source.

Set HERMES_MCP_SOURCE to the pinned image's tools/mcp_tool.py.
"""
import asyncio
import json
import os
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from matrix_gateway import patch_mcp_tool_errors

class CircuitBreakerTests(unittest.TestCase):
    def test_tool_errors_do_not_disable_other_tools_but_transport_failures_do(self):
        source_path = os.environ.get("HERMES_MCP_SOURCE")
        if not source_path:
            self.skipTest("HERMES_MCP_SOURCE requires pinned upstream source")
        source = Path(source_path).read_text()
        start = source.index("def _make_tool_handler(")
        end = source.find("\ndef ", start + 1)
        handler_source = source[start:end if end != -1 else None]
        module = types.ModuleType("handler_test")
        exec(handler_source, module.__dict__)
        with patch("matrix_gateway.inspect.getsource", return_value=handler_source):
            patch_mcp_tool_errors(module)
        counts, opened = {}, {}
        mode = ["tool"]
        class Lock:
            async def __aenter__(self): pass
            async def __aexit__(self, *args): pass
        async def call_tool(*args, **kwargs):
            if mode[0] == "transport": raise ConnectionError("offline")
            return types.SimpleNamespace(isError=mode[0] == "tool", content=[types.SimpleNamespace(text="invalid arguments")])
        server = types.SimpleNamespace(session=types.SimpleNamespace(call_tool=call_tool), _rpc_lock=Lock())
        import contextvars, logging, time
        def bump(name):
            counts[name] = counts.get(name, 0) + 1
            opened[name] = time.monotonic()
        module.__dict__.update(json=json, time=time, contextvars=contextvars,
            _server_error_counts=counts, _server_breaker_opened_at=opened,
            _CIRCUIT_BREAKER_THRESHOLD=3, _CIRCUIT_BREAKER_COOLDOWN_SEC=60,
            _get_connected_server_for_call=lambda name: server,
            _mark_server_call_started=lambda server: None,
            _run_on_mcp_loop=lambda fn, timeout: asyncio.run(fn()),
            _reset_server_error=lambda name: counts.update({name: 0}),
            _bump_server_error=bump, _sanitize_error=lambda text: text,
            _handle_auth_error_and_retry=lambda *args: None,
            _handle_session_expired_and_retry=lambda *args: None,
            _exc_str=str, logger=logging.getLogger(__name__))
        handler = module._make_tool_handler("media", "inventory", 5)
        for _ in range(4): self.assertIn("invalid arguments", handler({}))
        self.assertEqual(counts["media"], 0)
        mode[0] = "success"
        self.assertIn("result", json.loads(module._make_tool_handler("media", "other", 5)({})))
        mode[0] = "transport"
        for _ in range(3): self.assertIn("MCP call failed", handler({}))
        self.assertIn("unreachable after 3", handler({}))
