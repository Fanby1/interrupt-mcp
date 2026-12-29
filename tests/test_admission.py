from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock

from interrupt_v2.owner import owner, client_access
from interrupt_v2.lifecycle import inspect_threads


class AdmissionTests(unittest.IsolatedAsyncioTestCase):
    def test_shared_clients_and_recovery(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with client_access(root), client_access(root):
            with self.assertRaises(RuntimeError), owner(root, "installer"):
                self.fail()
        with owner(root, "installer"):
            with self.assertRaises(RuntimeError), client_access(root):
                self.fail()
        (root / "switch.json").touch()
        with self.assertRaisesRegex(RuntimeError, "recover"), client_access(root):
            self.fail()

    async def test_busy_on_second_page(self):
        client = AsyncMock()
        client.request.side_effect = [{"data": [], "nextCursor": "next"}, {"data": ["busy"]},
                                      {"thread": {"status": {"type": "active"}}}]
        with self.assertRaisesRegex(ValueError, "active thread"):
            await inspect_threads(client)
        self.assertEqual(client.request.await_args_list[1].kwargs, {"cursor": "next"})

    async def test_repeated_cursor(self):
        client = AsyncMock()
        client.request.return_value = {"data": [], "nextCursor": "again"}
        with self.assertRaisesRegex(ValueError, "cursor"):
            await inspect_threads(client)

    def test_foreign_profile_is_never_adopted(self):
        from unittest.mock import patch
        from interrupt_v2.session import isolated_profile
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        profile = root / "codex"
        with patch.dict("os.environ", CODEX_HOME=str(profile)):
            with self.assertRaisesRegex(ValueError, "existing Codex"):
                isolated_profile(root)
        self.assertFalse(profile.exists())
        profile.mkdir()
        (profile / "config.toml").touch()
        with self.assertRaisesRegex(ValueError, "nonempty"):
            isolated_profile(root)
        self.assertFalse((profile / "interrupt-id.json").exists())

    async def test_active_goal_blocks_idle_thread(self):
        client = AsyncMock()
        client.request.side_effect = [{"data": ["t"]}, {"thread": {"status": {"type": "idle"}}},
                                      {"goal": {"status": "active"}}]
        with self.assertRaisesRegex(ValueError, "active goal"):
            await inspect_threads(client)
