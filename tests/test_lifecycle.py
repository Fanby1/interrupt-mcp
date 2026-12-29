import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from interrupt_v2 import lifecycle
from interrupt_v2.native import systemd_quote
from interrupt_v2.runner import save


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.home / "services.json"

    def test_service_arguments(self):
        self.assertEqual(systemd_quote('a $x %n "space"'), '"a $$x %%n \\"space\\""')
        with self.assertRaises(ValueError):
            systemd_quote("a\nExecStart=bad")

    async def test_failed_second_service_rolls_back_registration(self):
        binary = self.home / "codex-test-binary"
        binary.touch()
        with patch.object(lifecycle, "Native") as native, patch.object(
                lifecycle, "ready", AsyncMock(side_effect=[{}, TimeoutError])):
            with self.assertRaises(TimeoutError):
                await lifecycle.install(self.home, binary)
            self.assertEqual([c.args[0] for c in native.return_value.remove.call_args_list],
                             ["delivery", "session"])
            self.assertFalse(self.path.exists())
            self.assertTrue(binary.exists())

    async def test_pending_work_blocks_implicit_disable(self):
        state = {"installed": ["session", "delivery"]}
        save(self.path, state)
        with patch.object(lifecycle, "Native") as native, patch.object(
                lifecycle, "call", AsyncMock(return_value={"idle": False})):
            self.assertFalse((await lifecycle.disable(self.home, None))["disabled"])
            self.assertFalse((await lifecycle.disable(self.home, "draining"))["disabled"])
            native.return_value.remove.assert_not_called()
        self.assertEqual(json.loads(self.path.read_text()), state)
