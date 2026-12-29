from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from interrupt_v2 import releases
from interrupt_v2.control import Control
from interrupt_v2.runner import save


class SwitchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        Control(self.home)
        save(self.home / "services.json", dict(installed=["session", "delivery"], python="old"))
        save(self.home / "previous.json", {"python": "candidate"})
        self.journal = self.home / "switch.json"
        self.tx = dict(old="old", new="candidate", gate="open", backend="server", backup="copy.sqlite")
        self.replace = self.enterContext(patch.object(releases, "replace", AsyncMock()))
        self.call = self.enterContext(patch.object(releases, "call", AsyncMock()))
        self.enterContext(patch.object(releases, "probe", return_value=dict(schema=1, protocol=1)))
        self.enterContext(patch.object(releases.lifecycle, "check_threads", AsyncMock()))
        self.enterContext(patch.object(releases, "backup"))
        self.health = dict(backend="server", python="old", state="ready", gate="open")

        self.ready = self.enterContext(patch.object(releases.lifecycle, "ready", AsyncMock(return_value=self.health)))
        self.call.return_value = {"gate": "open"}

    async def test_failed_candidate_restores_before_reopening(self):
        self.call.side_effect = [self.health, self.health, dict(gate="paused", pending=dict(deliveries={}, runs={})), {"gate": "open"}]
        self.replace.side_effect = [RuntimeError("unhealthy"), None]
        with self.assertRaisesRegex(RuntimeError, "unhealthy"):
            await releases.switch(self.home)
        self.assertEqual([c.args[2] for c in self.replace.await_args_list], ["candidate", "old"])
        self.assertEqual(self.call.await_args.kwargs["mode"], "open")
        self.assertFalse(self.journal.exists())

    async def test_never_remove_with_unresolved_side_effects(self):
        self.call.side_effect = [self.health, self.health, dict(gate="paused", pending=dict(deliveries={"uncertain": 1})), {"gate": "open"}]
        with self.assertRaisesRegex(ValueError, "unresolved"):
            await releases.switch(self.home)
        self.replace.assert_not_awaited()
        self.assertFalse(self.journal.exists())

    async def test_recover_before_stop_only_reopens(self):
        save(self.journal, dict(self.tx, phase="freezing"))
        await releases.switch(self.home, recover=True)
        self.replace.assert_not_awaited()
        self.assertEqual(self.call.await_args.kwargs["mode"], "open")

    async def test_recover_mid_replacement(self):
        save(self.journal, dict(self.tx, phase="replacing"))
        await releases.switch(self.home, recover=True)
        self.assertEqual(self.replace.await_args.args[2], "old")

    async def test_commit_recovery_never_rewinds(self):
        save(self.journal, dict(self.tx, phase="committed"))
        with patch.object(releases.lifecycle, "ready", AsyncMock(return_value=self.health)):
            with self.assertRaisesRegex(RuntimeError, "identity"):
                await releases.switch(self.home, recover=True)
        self.assertTrue(self.journal.exists())
        self.call.assert_not_awaited()
        with patch.object(releases.lifecycle, "ready", AsyncMock(return_value=dict(self.health, python="candidate"))):
            await releases.switch(self.home, recover=True)
        self.replace.assert_not_awaited()
        self.assertFalse(self.journal.exists())
        self.assertEqual(releases.load(self.home / "active.json")["python"], "candidate")

    async def test_recover_never_reopens_foreign_backend(self):
        save(self.journal, dict(self.tx, phase="freezing"))
        self.ready.return_value = dict(self.health, backend="other")
        with self.assertRaisesRegex(RuntimeError, "identity"):
            await releases.switch(self.home, recover=True)
        self.call.assert_not_awaited()
        self.assertTrue(self.journal.exists())

    async def test_real_schema_checked_before_stopping_services(self):
        with Control(self.home).transaction() as db:
            db.execute("PRAGMA user_version=99")
        with self.assertRaisesRegex(ValueError, "on-disk"):
            await releases.switch(self.home)
        save(self.journal, dict(self.tx, phase="replacing"))
        with self.assertRaisesRegex(ValueError, "on-disk"):
            await releases.switch(self.home, recover=True)
        self.replace.assert_not_awaited()
        self.call.assert_not_awaited()
        self.assertTrue(self.journal.exists())

    async def test_no_success_when_gate_was_not_restored(self):
        save(self.journal, dict(self.tx, phase="freezing"))
        self.call.return_value = {"gate": "paused"}
        with self.assertRaisesRegex(RuntimeError, "gate not restored"):
            await releases.switch(self.home, recover=True)
        self.assertTrue(self.journal.exists())
