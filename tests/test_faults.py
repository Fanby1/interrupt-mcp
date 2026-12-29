import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from interrupt_v2 import events
from interrupt_v2.control import Control
from interrupt_v2.dispatch import Dispatcher, Receipt
from interrupt_v2.emitter import publish


class Faults(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Control(self.home)
        self.cid = events.create(self.store.channels)["channel_id"]
        self.target = self.store.bind("backend", "account", "slow")
        self.watch = self.register("slow", self.target)
        self.fast = asyncio.Event()
        self.block = asyncio.Event()
        self.started = asyncio.Event()
        self.sent = []
        self.dispatch = Dispatcher(self.store, self)

    def register(self, name, target):
        return self.store.watch_once(name, self.cid, after=0, name=name, target=target)["watch_id"]

    async def prepare(self, row):
        if row["thread_id"] == "slow":
            self.started.set()
            await self.block.wait()
        return "start", None

    async def submit(self, row, expected):
        self.sent.append(row["thread_id"])
        if row["thread_id"] == "fast":
            self.fast.set()
        return Receipt("turn", "completed")

    async def test_slow_prepare_does_not_block_other_targets(self):
        self.register("fast", self.store.bind("backend", "account", "fast"))
        publish(self.store.channels, self.cid, "slow", "s", {})
        task = asyncio.create_task(self.dispatch.run(sweep=.25))
        try:
            await asyncio.wait_for(self.started.wait(), 3)
            publish(self.store.channels, self.cid, "fast", "f", {})
            await asyncio.wait_for(self.fast.wait(), 3)
            self.assertEqual(self.sent, ["fast"])
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertFalse(self.dispatch.inflight)

    async def test_offline_backend_cannot_starve_other_backends(self):
        for i in range(40):
            self.register("hold" + str(i), self.store.bind("backend", "account", str(i)))
            publish(self.store.channels, self.cid, "hold" + str(i), str(i), {})
        self.register("fast", self.store.bind("other", "account", "fast"))
        publish(self.store.channels, self.cid, "fast", "f", {})
        await self.dispatch.scan()
        self.dispatch.offline["backend"] = float("inf")
        await self.dispatch.tick()
        self.assertEqual(self.sent, ["fast"])

    async def test_missed_notification_recovered_without_replay(self):
        self.block.set()
        with patch.object(self.dispatch, "changed"):
            task = asyncio.create_task(self.dispatch.run(sweep=.1))
            try:
                async with asyncio.timeout(5):
                    while self.dispatch.last_scan is None:
                        await asyncio.sleep(.02)
                    publish(self.store.channels, self.cid, "slow", "one", {})
                    while self.store.watch_get(self.watch)["status"] != "completed":
                        await asyncio.sleep(.05)
                    await asyncio.sleep(.3)
                    self.assertEqual(self.sent, ["slow"])
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    def test_sqlite_full_rejects_emit_and_allows_retry(self):
        original = sqlite3.connect

        def limited(*args, **kwargs):
            db = original(*args, **kwargs)
            used = db.execute("PRAGMA page_count").fetchone()[0]
            db.execute(f"PRAGMA max_page_count={used}")
            return db

        with patch.object(sqlite3, "connect", limited), self.assertRaises(sqlite3.OperationalError) as failed:
            publish(self.store.channels, self.cid, "slow", "one", "a" * 60000)
        self.assertEqual(failed.exception.sqlite_errorcode, sqlite3.SQLITE_FULL)
        self.assertIsNone(events.read(self.store.channels, self.cid, 0, None))
        self.assertEqual(publish(self.store.channels, self.cid, "slow", "one", "a" * 60000), 1)

    async def test_contention_prevents_submission(self):
        self.block.set()
        publish(self.store.channels, self.cid, "slow", "s", {})
        await self.dispatch.scan()
        item, = self.store.heads()
        original = sqlite3.connect
        with closing(original(self.store.path)) as holder:
            holder.execute("BEGIN IMMEDIATE")
            with patch.object(sqlite3, "connect", lambda *a, **kw: original(*a, timeout=.02)):
                with self.assertRaises(sqlite3.OperationalError):
                    await self.dispatch.step(item)
            self.assertEqual(self.sent, [])
        await self.dispatch.tick()
        self.assertEqual(self.sent, ["slow"])
