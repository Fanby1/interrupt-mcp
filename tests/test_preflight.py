from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from interrupt_v2 import preflight


class SnapshotTests(unittest.IsolatedAsyncioTestCase):
    def test_legacy_read_only_counts(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "old.sqlite"
        self.assertEqual(preflight.registry(path)["registry"], "absent")
        self.assertFalse(path.exists())
        channel = "a" * 48
        (root / channel).mkdir()
        events = root / channel / "events.db"
        with closing(sqlite3.connect(events)) as db, db:
            db.execute("CREATE TABLE events(id INTEGER)")
            db.execute("INSERT INTO events VALUES(1)")
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE pending(root TEXT,channel TEXT,thread TEXT,after_id INTEGER)")
            db.execute("CREATE TABLE delivery_receipts(turn_id TEXT)")
            db.execute("INSERT INTO delivery_receipts VALUES(NULL)")
            db.executemany("INSERT INTO pending VALUES(?,?,'private',?)",
                           [(str(root.resolve()), channel, n) for n in (0, 1)])
        original = path.read_bytes(), events.read_bytes()
        report = preflight.registry(path)
        self.assertEqual(report["waiting"], 1)
        self.assertEqual(report["has_event"], 1)
        self.assertEqual(report["no_turn_id"], 1)
        self.assertNotIn("private", json.dumps(report))
        self.assertEqual(original, (path.read_bytes(), events.read_bytes()))

    async def test_unreachable_backend_is_not_idle(self):
        with patch.object(preflight.sys, "platform", "linux"), patch.object(
                preflight, "registry", return_value={"registry": "read"}), patch.object(
                preflight, "scopes", return_value=0), patch.object(
                preflight, "loaded", AsyncMock(side_effect=TimeoutError)), patch.dict(
                preflight.os.environ, XDG_RUNTIME_DIR="example"):
            report = await preflight.inspect()
        self.assertEqual(report["state"], "blocked")
        self.assertIn("threads_unknown", report["blockers"])


@unittest.skipUnless(preflight.sys.platform.startswith("linux"), "v1 is Linux only")
class RehearsalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import subscriptions
        from shared_router import route
        from websockets.asyncio.server import unix_serve
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(preflight.os.environ, HOME=str(self.root), XDG_RUNTIME_DIR=str(self.root)))
        self.enterContext(patch.object(preflight, "scopes", return_value=0))
        self.state = self.root / ".local/state/interrupt-mcp"
        with subscriptions.registry():
            pass
        updater = self.root / ".local/lib/interrupt-mcp/update.lock"
        updater.parent.mkdir(parents=True)
        updater.touch()
        runtime = self.root / "interrupt-mcp"
        runtime.mkdir()
        self.gate = runtime / "app.sock.admission.lock"
        self.gate.touch()
        self.private = runtime / "app.sock.backend"
        self.public = runtime / "app.sock"
        self.active = False

        async def app(ws):
            async for raw in ws:
                request = json.loads(raw)
                if "id" not in request:
                    continue
                result = {"initialize": {}, "thread/loaded/list": {"data": ["test"]},
                          "thread/read": {"thread": {"status": {"type": "idle"}}},
                          "thread/goal/get": {"goal": {"status": "active" if self.active else "paused"}}}
                await ws.send(json.dumps(dict(id=request["id"], result=result[request["method"]])))

        await self.enterAsyncContext(unix_serve(app, str(self.private)))
        await self.enterAsyncContext(unix_serve(lambda ws: route(ws, self.private, self.gate), str(self.public)))

    async def test_rehearsal_race_and_goal(self):
        self.assertEqual((await preflight.rehearse())["state"], "rehearsed_idle")
        self.active = True
        result = await preflight.rehearse()
        self.assertIn("active_goals", result["blockers"])
        self.assertFalse(result["freeze_attempted"])
        self.active = False
        with patch.object(preflight, "scopes", side_effect=[0, 1]):
            result = await preflight.rehearse()
        self.assertIn("live_scopes", result["blockers"])
        self.assertTrue(result["freeze_attempted"])

    async def test_all_leases_release_on_exception(self):
        import interrupt
        import subscriptions
        from shared_router import DEFERRED
        from websockets.asyncio.client import unix_connect
        path = self.state / "subscriptions.sqlite3"
        before = path.read_bytes()
        async with unix_connect(str(self.public)) as ws:
            with self.assertRaisesRegex(ValueError, "injected"), preflight.freeze():
                await ws.send('{"id":1,"method":"initialize"}')
                self.assertEqual(json.loads(await ws.recv())["error"]["code"], DEFERRED)
                with self.assertRaises(RuntimeError):
                    interrupt.launch_worker(["unused"])
                with self.assertRaises(RuntimeError):
                    subscriptions.remember(("socket", "root", "a", "thread", 0))
                with closing(sqlite3.connect(path, timeout=0)) as db:
                    with self.assertRaises(sqlite3.OperationalError):
                        db.execute("BEGIN IMMEDIATE")
                raise ValueError("injected")
            await ws.send('{"id":2,"method":"initialize"}')
            self.assertEqual(json.loads(await ws.recv())["result"], {})
        self.assertEqual(before, path.read_bytes())
        with subscriptions.admit_work():
            result = await preflight.rehearse()
            self.assertIn("freeze_unavailable", result["blockers"])
        self.assertEqual((await preflight.rehearse())["state"], "rehearsed_idle")
        subscriptions.remember(("socket", "root", "a", "thread", 0))
        self.assertFalse((await preflight.rehearse())["freeze_attempted"])


class ReceiptInventoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_match_only_exact_turn_and_redact(self):
        client = AsyncMock()
        client.request.side_effect = [
            {"data": [{"id": "other", "status": "completed"}], "nextCursor": "cursor"},
            {"data": [{"id": "target", "status": "interrupted", "items": ["private"]}]},
            {"data": []},
        ]
        counts = await preflight.receipt_states(client, [("thread", "target"), ("thread", "missing")])
        self.assertEqual(counts, {"interrupted": 1, "unknown": 1})
        self.assertEqual(client.request.await_args_list[1].kwargs["cursor"], "cursor")
        self.assertNotIn("cursor", client.request.await_args_list[2].kwargs)
