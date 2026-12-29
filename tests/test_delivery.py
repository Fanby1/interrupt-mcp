import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from interrupt_v2 import events
from interrupt_v2.control import Control
from interrupt_v2.dispatch import Dispatcher, Receipt, WrongTarget
from interrupt_v2.emitter import publish


class Backend:
    def __init__(self):
        self.inputs = []
        self.active = None
        self.state = "completed"
        self.blocked = False

    async def prepare(self, item):
        if self.blocked:
            raise WrongTarget
        return ("steer", self.active) if self.active else ("start", None)

    async def submit(self, item, expected):
        self.inputs.append(json.loads(item["prompt"].split("\n", 1)[1]))
        return Receipt(expected or "turn", self.state)

    async def lookup(self, item):
        if any(i["delivery_id"] == item["delivery_id"] for i in self.inputs):
            return Receipt(item["expected_turn"] or "turn", self.state)


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Control(self.home)
        self.backend = Backend()
        self.dispatch = Dispatcher(self.store, self.backend)
        self.channel = events.create(self.store.channels)["channel_id"]
        self.target = self.store.bind("server", "account", "thread")

    def watch(self, key, name=None, target=None):
        return self.store.watch_once(key, self.channel, target=target or self.target,
                                     after=0, name=name)["watch_id"]

    def emit(self, name):
        publish(self.store.channels, self.channel, name, name, {"n": 42})

    def status(self, watch):
        return self.store.watch_get(watch)["status"]

    async def test_reverse_order_and_overlap(self):
        self.emit("early")
        self.emit("late")
        a = self.watch("1", "late")
        self.assertEqual(a, self.watch("1", "late"))
        with self.assertRaises(ValueError):
            self.watch("1", "early")
        b = self.watch("2", "late")
        await self.dispatch.scan()
        self.store.watch_cancel(a)
        await self.dispatch.tick()
        self.assertEqual((self.status(a), self.status(b)), ("cancelled", "completed"))
        c = self.watch("3", "early")
        d = self.watch("4", "late")
        await self.dispatch.scan()
        await self.dispatch.tick()
        self.assertEqual((self.status(c), self.status(d)), ("completed", "completed"))
        self.assertEqual([m["event"]["seq"] for m in self.backend.inputs], [2, 1])

    async def test_cancel_before_claim(self):
        watch = self.watch("1")
        self.emit("ready")
        await self.dispatch.scan()
        stale, = self.store.heads()
        self.store.watch_cancel(watch)
        await self.dispatch.step(stale)
        self.assertEqual(self.backend.inputs, [])

    async def test_crash_after_backend_acceptance(self):
        watch = self.watch("1")
        self.emit("ready")
        await self.dispatch.scan()
        script = """
import asyncio,os,sys
from pathlib import Path
from interrupt_v2.control import Control
from interrupt_v2.dispatch import Dispatcher
class Backend:
    async def prepare(self,item):
        return 'start',None
    async def submit(self,item,expected):
        (root/'receipt').write_text(item['prompt'], encoding='utf8')
        os._exit(73)
root=Path(sys.argv[1])
asyncio.run(Dispatcher(Control(root),Backend()).tick())
"""
        proc = await asyncio.create_subprocess_exec(sys.executable, "-c", script, str(self.home))
        self.assertEqual(await proc.wait(), 73)
        self.assertEqual(self.status(watch), "submitting")
        self.assertEqual(self.store.watch_cancel(watch)["status"], "too_late")
        self.backend.inputs.append(json.loads((self.home / "receipt").read_text(encoding="utf8").split("\n")[1]))
        await Dispatcher(Control(self.home), self.backend).tick()
        self.assertEqual(self.status(watch), "completed")
        self.assertEqual(len(self.backend.inputs), 1)

    async def test_ambiguous_blocks_only_one_thread(self):
        first = self.watch("1", "a")
        second = self.watch("2", "b")
        self.emit("a")
        self.emit("b")
        await self.dispatch.scan()
        row, = self.store.heads()
        self.store.move(row, "submitting", mode="start")
        other = self.watch("3", target=self.store.bind("server", "account", "other"))
        await self.dispatch.scan()
        await self.dispatch.tick()
        await self.dispatch.tick()
        self.assertEqual([self.status(w) for w in (first, second, other)],
                         ["uncertain", "queued", "completed"])
        self.assertEqual(len(self.backend.inputs), 1)

    async def test_steer_and_identity(self):
        first = self.watch("1", "a")
        second = self.watch("2", "b")
        self.emit("a")
        self.emit("b")
        await self.dispatch.scan()
        self.backend.active = "abc"
        await self.dispatch.tick()
        self.assertEqual(self.status(first), "accepted")
        self.backend.blocked = True
        await self.dispatch.tick()
        self.assertEqual(self.status(second), "blocked")
        self.assertEqual(len(self.backend.inputs), 1)

    async def test_run_registration(self):
        continuation = dict(target=self.target, name="demo.ready", after=0)
        with self.assertRaises(ValueError):
            self.store.run_start("job", "demo", {}, dict(continuation, action="resume_if_unchanged"))
        result = self.store.run_start("job", "demo", {}, continuation)
        self.assertEqual(result, Control(self.home).run_start("job", "demo", {}, continuation))
        self.assertEqual(self.status(result["watch_id"]), "waiting")
        with self.store.transaction(False) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone()[0], 1)

    async def test_wake(self):
        watch = self.watch("wait")
        task = asyncio.create_task(self.dispatch.run())
        try:
            async with asyncio.timeout(6):
                while not self.dispatch.channels:
                    await asyncio.sleep(.05)
                self.emit("a")
                while self.status(watch) != "completed":
                    await asyncio.sleep(.05)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

    async def test_real_runner_offline_delivery(self):
        from interrupt_v2.runs import Runs, ProcessHost
        continuation = dict(target=self.target, name="demo.ready", after=0)
        run = self.store.run_start("real", "demo", {"receipt": "sample"}, continuation)
        runs = Runs(self.store, ProcessHost())
        await asyncio.to_thread(runs.reconcile)
        result = self.home / "runs" / run["run_id"] / "result.json"
        async with asyncio.timeout(10):
            while not result.exists():
                await asyncio.sleep(.05)
        recovered = Control(self.home)
        runs = Runs(recovered, ProcessHost())
        await asyncio.to_thread(runs.reconcile)
        self.assertEqual(runs.get(run["run_id"])["exit_code"], 0)
        loop = Dispatcher(recovered, self.backend)
        await loop.scan()
        await loop.tick()
        self.assertEqual(self.status(run["watch_id"]), "completed")
        self.assertEqual(self.backend.inputs[0]["event"]["payload"], {"receipt": "sample"})

    async def test_never_replay_unknown_launch(self):
        from interrupt_v2.runs import Runs

        class Host:
            calls = 0

            def launch(self, run_id, directory):
                self.calls += 1
                raise TimeoutError

        run = self.store.run_start("test", "demo", {})
        host = Host()
        Runs(self.store, host).reconcile()
        runs = Runs(Control(self.home), host)
        runs.reconcile()
        self.assertEqual(host.calls, 1)
        self.assertIn(runs.get(run["run_id"])["status"], ("launch_unknown", "launching"))

    async def test_lost_response_rechecks_only(self):
        watch = self.watch("1")
        self.emit("a")
        await self.dispatch.scan()
        original = self.backend.submit

        async def lose(item, expected):
            await original(item, expected)
            raise ConnectionResetError

        self.backend.submit = lose
        await self.dispatch.tick()
        self.assertEqual(self.status(watch), "reconciling")
        with self.store.transaction() as db:
            db.execute("UPDATE deliveries SET due=0")
        await Dispatcher(Control(self.home), self.backend).tick()
        self.assertEqual(self.status(watch), "completed")
        self.assertEqual(len(self.backend.inputs), 1)

    async def test_failed_turn_is_not_repeated(self):
        self.backend.state = "running"
        watch = self.watch("1")
        self.emit("a")
        await self.dispatch.scan()
        await self.dispatch.tick()
        self.assertEqual(self.status(watch), "tracking")
        with self.store.transaction() as db:
            db.execute("UPDATE deliveries SET due=0")
        self.backend.state = "failed"
        await self.dispatch.tick()
        other = self.watch("2")
        await self.dispatch.scan()
        await self.dispatch.tick()
        self.assertEqual(self.status(other), "turn_failed")
        self.assertEqual(len(self.backend.inputs), 1)

    def test_profile_lock(self):
        from interrupt_v2.owner import owner
        with owner(self.home, "session"):
            with owner(self.home, "delivery"):
                with self.assertRaises(RuntimeError), owner(self.home, "delivery"):
                    self.fail("two owners")
            with owner(self.home, "delivery"):
                pass

    async def test_maintenance_is_durable_and_trumps_stale_claim(self):
        watch = self.watch("1")
        self.emit("a")
        await self.dispatch.scan()
        row, = self.store.heads()
        state = self.store.inventory("paused")
        self.assertFalse(state["idle"])
        self.assertEqual(state["pending"]["deliveries"], {"queued": 1})
        await self.dispatch.step(row)
        self.assertEqual(self.status(watch), "queued")
        recovered = Control(self.home)
        self.assertEqual(recovered.inventory(), state)
        with self.assertRaises(ValueError):
            recovered.run_start("no", "demo", {})
        self.assertEqual(self.watch("1"), watch)
        recovered.inventory("draining")
        with self.assertRaises(ValueError):
            self.watch("another")
        await self.dispatch.tick()
        self.assertTrue(recovered.inventory()["idle"])
        self.assertNotIn("prompt", recovered.listing("deliveries")["items"][0])
        recovered.inventory("open")
        self.watch("another")

    async def missing_receipt(self):
        watch = self.watch("missing")
        self.emit("a")
        await self.dispatch.scan()
        item, = self.store.heads()
        self.store.move(item, "submitting", mode="start")
        await self.dispatch.tick()
        inspected = self.store.delivery(item["delivery_id"])
        self.assertNotIn("prompt", inspected)
        self.assertEqual(inspected["status"], "uncertain")
        return watch, item, inspected["revision"]

    async def test_manual_recheck_never_resubmits(self):
        watch, item, revision = await self.missing_receipt()
        key = item["delivery_id"]
        checked = await self.dispatch.decide(key, revision, "recheck")
        self.assertEqual(checked["status"], "uncertain")
        with self.assertRaises(ValueError):
            await self.dispatch.decide(key, revision, "abandon")
        self.backend.inputs.append(json.loads(item["prompt"].split("\n")[1]))
        checked = await self.dispatch.decide(key, checked["revision"], "associate", turn_id="wrong")
        self.assertEqual(checked["status"], "uncertain")
        checked = await self.dispatch.decide(key, checked["revision"], "associate", turn_id="turn")
        self.assertEqual(checked["turn_id"], "turn")
        self.assertEqual(self.status(watch), "completed")
        await self.dispatch.tick()
        self.assertEqual(len(self.backend.inputs), 1)

    async def test_manual_resend_needs_risk_flag_and_fresh_revision(self):
        watch, item, revision = await self.missing_receipt()
        key = item["delivery_id"]
        with self.assertRaises(ValueError):
            await self.dispatch.decide(key, revision, "resend")
        decision = await self.dispatch.decide(key, revision, "resend", accept_duplicate_risk=True)
        self.assertEqual(decision["attempts"][0]["reason"], "manual:resend")
        with self.assertRaises(ValueError):
            await self.dispatch.decide(key, revision, "resend", accept_duplicate_risk=True)
        await self.dispatch.tick()
        self.assertIn("manual_attempt", self.backend.inputs[0])
        self.assertEqual(self.status(watch), "completed")
        with self.store.transaction(False) as db:
            self.assertEqual(db.execute("SELECT prompt FROM prior_inputs").fetchone()[0], item["prompt"])

    async def test_abandon_releases_only_its_queue(self):
        old, item, revision = await self.missing_receipt()
        next_watch = self.watch("next", "b")
        self.emit("b")
        await self.dispatch.scan()
        await self.dispatch.tick()
        self.assertEqual(self.backend.inputs, [])
        await self.dispatch.decide(item["delivery_id"], revision, "abandon")
        await self.dispatch.tick()
        self.assertEqual(self.status(old), "abandoned")
        self.assertEqual(self.status(next_watch), "completed")
        self.assertEqual([r["event"]["name"] for r in self.backend.inputs], ["b"])

    async def test_human_wait_survives_restart_without_attempt_growth(self):
        self.backend.state = "waiting_on_approval"
        watch = self.watch("wait")
        self.emit("ready")
        await self.dispatch.scan()
        await self.dispatch.tick()
        state = self.store.watch_get(watch)
        key = state["delivery_id"]
        self.assertEqual(state["action_required"], "waiting_on_approval")
        self.assertEqual(self.store.inventory()["action_required"], {"waiting_on_approval": 1})
        self.assertEqual(self.store.listing("deliveries")["items"][0]["action_required"], "waiting_on_approval")
        self.assertEqual(self.store.watch_cancel(watch)["status"], "too_late")
        attempts = self.store.delivery(key)["attempts"]
        for phase in ("waiting_on_approval", "waiting_on_input", "completed"):
            self.backend.state = phase
            with self.store.transaction() as db:
                db.execute("UPDATE deliveries SET due=0")
            await Dispatcher(Control(self.home), self.backend).tick()
            record = self.store.delivery(key)
            self.assertEqual(record["failures"], 0)
            if phase == "waiting_on_approval":
                self.assertEqual(record["attempts"], attempts)
            if phase != "completed":
                self.assertEqual(record["action_required"], phase)
        self.assertFalse(self.store.inventory()["action_required"])
        self.assertEqual(self.status(watch), "completed")
        self.assertEqual(len(self.backend.inputs), 1)

    async def test_recovery_validates_result_and_worker_identity_before_launch(self):
        from unittest.mock import Mock
        import psutil
        from interrupt_v2.runs import Runs
        from interrupt_v2.runner import save

        run = self.store.run_start("recover", "demo", {})
        key = run["run_id"]
        host = Mock()
        runs = Runs(self.store, host)
        runs.reconcile(launch=False)
        host.launch.assert_not_called()
        self.assertEqual(runs.get(key)["status"], "pending")
        runs.reconcile()
        host.launch.assert_called_once()
        directory = runs.path(run)
        identity = dict(run_id=key, attempt=1)
        process = psutil.Process()
        save(directory / "intent.json", dict(identity, runner=process.pid, runner_birth=process.create_time()))
        save(directory / "started.json", dict(identity, pid=process.pid, birth=process.create_time() - 1))
        runs.reconcile()
        self.assertEqual(runs.get(key)["last_error"], "worker_replaced")
        for status in ("pending", "completed"):
            save(directory / "result.json", dict(identity, status=status, exit_code=7))
            runs.reconcile()
            self.assertEqual(runs.get(key)["status"], "unknown")
            host.release.assert_not_called()
        save(directory / "result.json", dict(identity, status="failed", exit_code=7))
        runs.reconcile()
        self.assertEqual(runs.get(key)["status"], "failed")
        host.launch.assert_called_once()
        host.release.assert_called_once_with(key)
