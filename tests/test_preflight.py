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
