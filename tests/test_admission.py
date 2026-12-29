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


class RouteGateTests(unittest.TestCase):
    def test_only_committed_activation_can_open_once_journal_exists(self):
        from interrupt_v2.control import Control
        from interrupt_v2.runner import save
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = Control(root)
        store.inventory("paused")
        path = root / "offline.json"
        for phase in ("preparing", "returning", "unknown"):
            save(path, {"phase": phase, "id": "expected"})
            with self.assertRaisesRegex(ValueError, "unfinished"):
                store.inventory("open", "expected")
        save(path, {"phase": "committed", "id": "expected"})
        for token in (None, "wrong"):
            with self.assertRaisesRegex(ValueError, "unfinished"):
                store.inventory("open", token)
        self.assertEqual(store.inventory()["gate"], "paused")
        self.assertEqual(store.inventory("open", "expected")["gate"], "open")
        path.rename(root / "active-route.json")
        store.inventory("paused")
        with self.assertRaisesRegex(ValueError, "stale"):
            store.inventory("open", "expected")
        self.assertEqual(store.inventory()["gate"], "paused")
