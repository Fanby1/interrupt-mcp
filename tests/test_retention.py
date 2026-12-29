from pathlib import Path
import sqlite3
import tempfile
import unittest

from interrupt_v2 import events, retention
from interrupt_v2.control import Control
from interrupt_v2.emitter import publish


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Control(self.home)
        self.cid = events.create(self.store.channels)["channel_id"]
        self.target = self.store.bind("server", "user", "thread")

    def test_seal_then_explicit_removal(self):
        publish(self.store.channels, self.cid, "name", "one", 123)
        other = self.store.channels / self.cid / "unrelated"
        other.write_text("keep")
        self.assertEqual(retention.prune(self.store)["candidates"], [])
        with self.assertRaises(ValueError):
            retention.prune(self.store, self.cid, False)
        retention.seal(self.store, self.cid)
        with self.assertRaises(sqlite3.IntegrityError):
            publish(self.store.channels, self.cid, "name", "two", 456)
        with self.assertRaises(ValueError):
            self.store.watch_once("watch", self.cid, target=self.target, after=0, name=None)
        dry = retention.prune(self.store)
        self.assertEqual(dry["candidates"][0]["last_seq"], 1)
        self.assertEqual(events.read(self.store.channels, self.cid, 0, None)["payload"], 123)
        with self.assertRaises(ValueError):
            retention.prune(self.store, dry_run=False)
        restarted = Control(self.home)
        self.assertEqual(retention.prune(restarted, self.cid, False)["status"], "gone")
        with self.assertRaises(FileNotFoundError):
            events.read(self.store.channels, self.cid, 0, None)
        self.assertEqual(other.read_text(), "keep")

    def test_unresolved_and_waiting_are_protected(self):
        self.store.watch_once("watch", self.cid, target=self.target, after=0, name=None)
        with self.assertRaises(ValueError):
            retention.seal(self.store, self.cid)
        publish(self.store.channels, self.cid, "a", "one", {})
        self.store.match(self.cid, self.store.waiting())
        row, = self.store.heads()
        self.store.move(row, "uncertain")
        with self.assertRaises(ValueError):
            retention.seal(self.store, self.cid)

    def test_unfinished_worker_is_protected(self):
        run = self.store.run_start("job", "demo", {})
        with self.assertRaises(ValueError):
            retention.seal(self.store, run["channel_id"])

    def test_bounded_worker_log(self):
        import io
        from interrupt_v2.runner import drain
        path = self.home / "worker.log"
        errors = []
        drain(io.BytesIO(b"aaaabbbbcccc"), path, errors, limit=4)
        self.assertFalse(errors)
        self.assertEqual(path.read_bytes(), b"cccc")
        self.assertEqual((self.home / "worker.log.1").read_bytes(), b"bbbb")
        stream = io.BytesIO(b"x" * 100)
        drain(stream, self.home / "missing" / "worker.log", errors, limit=4)
        self.assertTrue(stream.closed)
        self.assertEqual(errors, ["FileNotFoundError"])
