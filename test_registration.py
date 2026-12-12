"""Regression tests for replacing the legacy extension symlink."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from update_shared import activate, main


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.lib = root / "managed"
        self.lib.mkdir()
        self.source = root / "extension"
        self.source.mkdir()
        self.installed = self.lib / "codex"
        self.queued = self.lib / "codex-next"
        self.binary = self.source / "codex"
        self.binary.write_text("candidate")
        self.host = self.source / "codex-code-mode-host"
        self.host.write_text("matching host")

    def register(self, verification_error=None):
        probe = AsyncMock(side_effect=verification_error)
        with patch("update_shared.LIBRARY", self.lib), patch("update_shared.verify", probe), \
             patch("sys.argv", ["update_shared.py", "register", str(self.binary)]):
            main()
        probe.assert_awaited_once_with(self.queued.resolve())

    def test_registration_survives_extension_removal(self):
        self.installed.symlink_to(self.source / "removed-codex")
        self.register()
        self.assertEqual(self.installed.readlink(), self.source / "removed-codex")
        self.binary.unlink()
        self.host.unlink()
        activate(self.lib)
        self.assertEqual(self.installed.read_text(), "candidate")
        self.assertEqual(self.installed.resolve().with_name(self.host.name).read_text(), "matching host")
        self.assertEqual(self.installed.resolve().parent.parent, self.lib)

    def test_failed_update_preserves_previous_binary_and_queue(self):
        self.installed.write_text("active")
        self.register()
        queued = self.queued.resolve()
        with self.assertRaisesRegex(RuntimeError, "probe failed"):
            self.register(RuntimeError("probe failed"))
        self.assertEqual(self.installed.read_text(), "active")
        self.assertEqual(self.queued.resolve(), queued)
        self.assertEqual(list(self.lib.glob("release-*")), [queued.parent])


if __name__ == "__main__":
    unittest.main()
