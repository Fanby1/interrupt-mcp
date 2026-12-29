import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from interrupt_v2 import desktop
from interrupt_v2.owner import owner


@unittest.skipUnless(desktop.sys.platform == "linux", "Linux Desktop")
class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.binary = self.home / "codex-binary"
        self.binary.touch()
        self.adapter = self.home / "interrupt-desktop-codex"
        self.adapter.touch(mode=0o700)
        (self.home / "services.json").write_text(json.dumps(
            dict(codex=str(self.binary), python=str(self.home / "python"))))
        self.enterContext(patch.object(desktop, "BINARY", self.binary))
        self.call = self.enterContext(patch.object(desktop, "call"))
        self.run = self.enterContext(patch.object(desktop.subprocess, "call"))

    def test_launch(self):
        thread = "00000000-0000-0000-0000-000000000001"
        desktop.launch(self.home, thread)
        self.call.assert_awaited_once_with(self.home, "session", "interactive")
        args, kwargs = self.run.call_args
        self.assertEqual(args[0][-1], "codex://threads/" + thread)
        self.assertEqual(kwargs["env"]["CODEX_CLI_PATH"], str(self.adapter))
        self.assertEqual(kwargs["env"]["CODEX_HOME"], str(self.home / "codex"))
        self.assertIn("--user-data-dir=" + str(self.home / "desktop"), args[0])

    def test_no_fallback(self):
        with self.assertRaises(ValueError):
            desktop.launch(self.home, "--help")
        with owner(self.home, "installer"), self.assertRaises(RuntimeError):
            desktop.launch(self.home)
        self.call.side_effect = ConnectionError
        with self.assertRaises(ConnectionError):
            desktop.launch(self.home)
        self.run.assert_not_called()

    def test_adapter_accepts_only_known_shapes(self):
        self.enterContext(patch.dict(os.environ, INTERRUPT_V2_HOME=str(self.home),
                                     CODEX_HOME=str(self.home / "codex")))
        bridge = self.enterContext(patch.object(desktop, "bridge"))
        def invoke(args):
            with patch.object(desktop.sys, "argv", [str(self.adapter), *args]):
                desktop.adapter()

        for args in (["app-server"], desktop.SERVER + ["--listen", "stdio"],
                     desktop.STARTUP + ["--listen"], desktop.PREFIX):
            with self.assertRaises(SystemExit):
                invoke(args)
        bridge.assert_not_awaited()
        self.run.assert_not_called()
        invoke(desktop.SERVER)
        bridge.assert_awaited_once_with(self.home)
        startup = desktop.STARTUP + ["{}"]
        invoke(startup)
        self.run.assert_called_once_with([str(self.binary), *startup])

    def test_desktop_items_never_become_electron_options(self):
        for item in ("--user-data-dir=/other", "javascript:alert(1)", "file:///tmp/a\n"):
            with self.assertRaises(ValueError):
                desktop.open_items(self.home, [item])
        self.run.assert_not_called()
        items = ["codex://threads/123", "/tmp/space name", "https://example.invalid/?a=b&c=d"]
        desktop.open_items(self.home, items)
        self.assertEqual(self.run.call_args.args[0][-3:], items)

    def test_entry_refuses_edits_and_unknown_routes(self):
        from interrupt_v2 import desktop_route
        entry = self.home / "chatgpt.desktop"
        text = ('[Desktop Entry]\nName=ChatGPT\nType=Application\n'
                'Exec=/usr/bin/env "CODEX_CLI_PATH=/test/codex-desktop-shared" /usr/bin/chatgpt %U\n')
        wrapper = self.home / "candidate"
        for suffix in ("Exec=other\n", "DBusActivatable=true\n", "[Desktop Action New]\n"):
            entry.write_text(text + suffix)
            with self.assertRaises(ValueError):
                desktop_route.plan(entry, wrapper)
        entry.write_text(text)
        record = desktop_route.plan(entry, wrapper)
        desktop_route.change(record)
        changed = entry.read_text()
        self.assertIn(f"Exec={wrapper} %U", changed)
        entry.write_text(changed + "# drift\n")
        with self.assertRaises(ValueError):
            desktop_route.change(record, rollback=True)
        self.assertTrue(entry.read_text().endswith("# drift\n"))
        entry.write_text(changed)
        desktop_route.change(record, rollback=True)
        self.assertEqual(entry.read_text(), text)
