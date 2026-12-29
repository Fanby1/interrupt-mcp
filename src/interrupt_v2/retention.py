"""Explicit channel sealing and removal. Never delete a directory recursively."""
from contextlib import closing
import re
import sqlite3
import time

from .control import OPEN
from .emitter import database


def check_unused(db, channel):
    for table, conditions in (
            ("runs", "status NOT IN ('completed','failed','cancelled','launch_failed')"),
            ("watches", f"status='waiting' OR status IN {OPEN}"),
            ("deliveries", f"status IN {OPEN}")):
        if db.execute(f"SELECT 1 FROM {table} WHERE channel_id=? AND ({conditions}) LIMIT 1",
                      (channel,)).fetchone():
            raise ValueError(f"channel in use by {table}")


def seal(store, channel_id):
    """Serialize against new registrations, then stop appenders at SQLite level."""
    with store.transaction() as db:
        check_unused(db, channel_id)
        path = database(store.channels, channel_id)
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as channel, channel:
            channel.execute("BEGIN IMMEDIATE")
            channel.execute("""CREATE TRIGGER IF NOT EXISTS sealed BEFORE INSERT ON events
                             BEGIN SELECT RAISE(ABORT,'channel sealed'); END""")
            last = channel.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]
        db.execute("INSERT OR IGNORE INTO sealed_channels VALUES(?,?,?,NULL)", (channel_id, last, time.time()))
    return dict(channel_id=channel_id, status="sealed", last_seq=last)


def prune(store, channel_id=None, dry_run=True):
    if channel_id is not None and not re.fullmatch(r"[0-9a-f]{48}", channel_id):
        raise ValueError("invalid channel")
    if dry_run is not True and (dry_run is not False or not channel_id):
        raise ValueError("explicit channel required for removal")
    with store.transaction(write=not dry_run) as db:
        rows = [dict(row) for row in db.execute("""SELECT channel_id,last_seq,sealed_at FROM sealed_channels
            WHERE removed_at IS NULL AND (? IS NULL OR channel_id=?) ORDER BY sealed_at LIMIT 100""",
                                                (channel_id, channel_id))]
        if dry_run:
            return {"dry_run": True, "candidates": rows}
        if not rows:
            raise ValueError("channel not sealed or already removed")
        check_unused(db, channel_id)
        directory = store.channels / channel_id
        path = directory / "events.sqlite"
        if directory.is_symlink() or directory.resolve() != store.channels.resolve() / channel_id:
            raise ValueError("unsafe channel path")
        if path.exists():
            database(store.channels, channel_id)
            with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as channel:
                if not channel.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='sealed'").fetchone():
                    raise ValueError("seal missing")
                if channel.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                    raise ValueError("channel database busy")
            path.unlink()
        # A failed commit after unlink can be completed by retrying this command.
        db.execute("UPDATE sealed_channels SET removed_at=? WHERE channel_id=?", (time.time(), channel_id))
        db.execute("""DELETE FROM prior_inputs WHERE delivery_id IN
                   (SELECT delivery_id FROM deliveries WHERE channel_id=?)""", (channel_id,))
        db.execute("UPDATE deliveries SET prompt='' WHERE channel_id=?", (channel_id,))
        db.execute("UPDATE runs SET spec='' WHERE channel_id=?", (channel_id,))
    return {"channel_id": channel_id, "status": "gone"}
