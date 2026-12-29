import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from interrupt_v2 import cutover, lifecycle
from interrupt_v2.control import Control


class StandbyTests(unittest.IsolatedAsyncioTestCase):
    async def test_paused_before_any_service_is_started(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        store = Control(home)
        store.run_start("pending", "demo", {})
        gates = []

        def register(*args):
            gates.append(Control(home).inventory()["gate"])

        with patch.object(lifecycle, "Native") as native, patch.object(
                lifecycle, "ready", AsyncMock(return_value={"gate": "paused"})):
            native.return_value.install.side_effect = register
            result = await lifecycle.install(home, sys.executable, paused=True)
        self.assertEqual(gates, ["paused", "paused"])
        self.assertEqual(result["gate"], "paused")
        with self.assertRaisesRegex(ValueError, "maintenance"):
            store.run_start("new", "demo", {})


@unittest.skipUnless(sys.platform.startswith("linux"), "v1 routes are Linux only")
class CutoverTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.root / "candidate"
        self.enterContext(patch.object(cutover, "unit_states", return_value={}))
        self.enterContext(patch.dict(os.environ, HOME=str(self.root), CODEX_HOME=str(self.root),
                                     XDG_CONFIG_HOME=str(self.root / ".config"),
                                     XDG_DATA_HOME=str(self.root / ".local/share")))
        for path in (".local/bin/interrupt-server", ".local/lib/interrupt-mcp/codex",
                     ".config/systemd/user/interrupt-mcp-shared.service",
                     ".config/systemd/user/interrupt-mcp-delivery.service", "interrupt.py"):
            item = self.root / path
            item.parent.mkdir(parents=True, exist_ok=True)
            item.write_text("fixture")
        self.config = self.root / "config.toml"
        self.config.write_text('token="private-value"\n[mcp_servers.interrupt]\ncommand='
                               + json.dumps(sys.executable) + '\nargs='
                               + json.dumps([str(self.root / "interrupt.py"), "serve"]))
        self.plan = self.home / "cutover-plan.json"
        self.target = dict(backend="original", provider="provider_profile")
        self.clients = dict(terminal={"state": "verified_in_isolation"}, desktop={"state": "unverified"})
        self.enterContext(patch.object(cutover, "candidate", AsyncMock(return_value=(self.target, self.clients))))
        self.inventory = self.enterContext(patch.object(cutover.preflight, "inspect",
                                                        AsyncMock(return_value={"blockers": []})))

    async def test_never_overwrite_drift_or_export_provider(self):
        first = await cutover.assess(self.home, "prepare")
        self.assertEqual(first["state"], "snapshot_idle")
        saved = self.plan.read_bytes()
        self.assertNotIn(b"private-value", saved)
        self.target["backend"] = "different"
        self.assertIn("plan_changed", (await cutover.assess(self.home, "prepare"))["blockers"])
        self.assertEqual(saved, self.plan.read_bytes())
        self.target["backend"] = "original"
        (self.root / "interrupt.py").write_text("modified")
        self.assertIn("plan_changed", (await cutover.assess(self.home, "check"))["blockers"])

    async def test_legacy_work_and_unverified_desktop_block(self):
        desktop = self.root / ".local/share/applications/chatgpt.desktop"
        desktop.parent.mkdir(parents=True)
        desktop.write_text("Exec=codex-desktop-shared")
        self.inventory.return_value = {"blockers": ["pending", "busy_threads"]}
        result = await cutover.assess(self.home, "prepare")
        self.assertEqual(result["blockers"], ["desktop_unverified", "pending", "busy_threads"])
        self.assertEqual(desktop.read_text(), "Exec=codex-desktop-shared")
        self.clients["desktop"]["state"] = "verified_in_isolation"
        self.inventory.return_value = {"blockers": []}
        result = await cutover.assess(self.home, "check")
        self.assertEqual(result["blockers"], ["desktop_route_unsupported"])

    async def test_unknown_registration_cannot_create_plan(self):
        self.config.write_text(self.config.read_text() + '\nenv={secret="private-value"}')
        result = await cutover.assess(self.home, "prepare")
        self.assertIn("legacy_routes_unverified", result["blockers"])
        self.assertFalse(self.plan.exists())

    async def test_rehearse_rechecks_inside_both_leases(self):
        from contextlib import contextmanager
        from interrupt_v2.owner import client_access
        launcher = self.root / ".local/bin/interrupt-server"
        original = self.root / "original"
        launcher.rename(original)
        original.chmod(0o700)
        launcher.symlink_to(original)
        self.target["python"] = sys.executable
        registered = self.config.read_bytes()
        await cutover.assess(self.home, "prepare")
        backend = self.root / "private"
        changed = False

        @contextmanager
        def freeze():
            with self.assertRaises(RuntimeError), client_access(self.home):
                self.fail()
            if changed:
                self.target["backend"] = "different"
            yield backend

        with patch.object(cutover.preflight, "freeze", freeze):
            result = await cutover.assess(self.home, "rehearse")
            self.assertEqual(result["state"], "rehearsed_idle")
            self.assertTrue(result["freeze_attempted"])
            self.inventory.assert_awaited_with(backend=backend, audit=False)
            self.inventory.side_effect = [{"blockers": []}, {"blockers": ["pending"]}]
            self.assertEqual((await cutover.assess(self.home, "rehearse"))["blockers"], ["pending"])
            self.inventory.side_effect = None
            changed = True
            result = await cutover.assess(self.home, "rehearse")
            self.assertEqual(result["blockers"], ["plan_changed"])
            self.assertTrue(result["freeze_attempted"])
        self.assertEqual(registered, self.config.read_bytes())
        self.assertTrue(launcher.is_symlink())
        self.assertFalse((self.home / "offline.json").exists())

    async def test_rehearse_skips_freeze_on_nonreversible_route(self):
        self.target["python"] = sys.executable
        await cutover.assess(self.home, "prepare")
        with patch.object(cutover.preflight, "freeze") as freeze:
            result = await cutover.assess(self.home, "rehearse")
        self.assertIn("route_not_reversible", result["blockers"])
        self.assertFalse(result["freeze_attempted"])
        freeze.assert_not_called()

    async def test_no_activation_without_closed_clients_or_while_blocked(self):
        await cutover.assess(self.home, "prepare")
        for action in ("apply", "recover", "return"):
            result = await cutover.assess(self.home, action)
            self.assertEqual(result["blockers"], ["close_clients_first"])
        self.inventory.return_value = {"blockers": ["receipts"]}
        with patch.object(cutover, "activate") as apply:
            report = await cutover.assess(self.home, "apply", clients_closed=True)
        self.assertIn("receipts", report["blockers"])
        self.assertFalse(report["freeze_attempted"])
        apply.assert_not_called()

    async def test_locked_recheck_blocks_apply_after_new_subscription(self):
        from contextlib import nullcontext
        launcher = self.root / ".local/bin/interrupt-server"
        original = self.root / "original"
        launcher.rename(original)
        original.chmod(0o700)
        launcher.symlink_to(original)
        self.target["python"] = sys.executable
        await cutover.assess(self.home, "prepare")
        self.inventory.side_effect = [{"blockers": []}, {"blockers": ["pending"]}]
        with patch.object(cutover, "activate") as apply, patch.object(
                cutover.preflight, "freeze", return_value=nullcontext(self.root / "backend")):
            report = await cutover.assess(self.home, "apply", clients_closed=True)
        self.assertEqual(report["blockers"], ["pending"])
        self.assertTrue(report["freeze_attempted"])
        apply.assert_not_called()

    async def test_active_routes_pin_profile_and_review_is_per_activation(self):
        from interrupt_v2.owner import owner, client_access
        with owner(self.home, "installer"):
            (self.home / "active-route.json").write_text("{}")
        with self.assertRaisesRegex(RuntimeError, "active default route"):
            with owner(self.home, "installer"):
                self.fail()
        with client_access(self.home):
            pass
        work = {"runs": [["job", "completed", 0]], "watches": [], "deliveries": []}
        first = cutover.review_id({"id": "a"}, work)
        self.assertNotEqual(first, cutover.review_id({"id": "b"}, work))
        work["runs"].append(["another", "completed", 0])
        self.assertNotEqual(first, cutover.review_id({"id": "a"}, work))
