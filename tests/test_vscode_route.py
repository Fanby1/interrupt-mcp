import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from interrupt_v2 import client


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, INTERRUPT_V2_HOME=str(self.home)))
        self.enterContext(patch.object(sys, "argv", [__file__, *client.VSCODE_ARGS,
                                                   "app-server", "--analytics-default-enabled"]))
        self.spawn = self.enterContext(patch.object(client.subprocess, "call", return_value=0))
        self.bridge = self.enterContext(patch.object(client, "_bridge"))
        client.register_native(self.home, Path(sys.executable))

    def test_native_then_full_then_native(self):
        self.assertEqual(client.adapter(), 0)
        self.assertEqual(self.spawn.call_args.args[0], [str(Path(sys.executable).resolve()), *sys.argv[1:]])
        manifest = self.home / "services.json"
        manifest.write_text('{"vscode":true}')
        client.adapter()
        self.bridge.assert_awaited_once_with(self.home, True)
        self.assertEqual(self.spawn.call_count, 1)
        manifest.unlink()
        self.assertEqual(client.adapter(), 0)
        self.assertEqual(self.spawn.call_count, 2)

    def test_no_native_retry(self):
        (self.home / "services.json").write_text("{}")
        self.bridge.side_effect = ConnectionError
        with self.assertRaises(ConnectionError):
            client.adapter()
        self.spawn.assert_not_called()

    def test_maintenance_blocks_native(self):
        (self.home / "offline.json").write_text("{}")
        with self.assertRaises(RuntimeError):
            client.adapter()
        self.spawn.assert_not_called()

    def test_invalid_binary(self):
        with self.assertRaises(ValueError):
            client.register_native(self.home, Path("codex"))
        with patch.dict(os.environ, INTERRUPT_NATIVE_CHILD="1"), self.assertRaises(SystemExit):
            client.adapter()
