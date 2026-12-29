"""Linux v1 diagnostic. Count listeners and receipts without taking any work locks."""
from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import UUID


def locks():
    held = set()
    for line in Path("/proc/locks").read_text().splitlines():
        fields = line.split()
        if fields[1:4] == ["FLOCK", "ADVISORY", "WRITE"]:
            major, minor, inode = fields[5].split(":")
            held.add((int(major, 16), int(minor, 16), int(inode)))
    return held


def held(path, snapshot):
    if not path.exists():
        return False
    meta = path.stat()
    return (os.major(meta.st_dev), os.minor(meta.st_dev), meta.st_ino) in snapshot


def inventory(registry):
    snapshot = locks()
    rows = Counter()
    with closing(sqlite3.connect(registry.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("BEGIN")
        for socket, root, channel, thread, after in db.execute(
                "SELECT socket,root,channel,thread,after_id FROM pending"):
            try:
                if not re.fullmatch("[a-f0-9]{48}", channel) or str(UUID(thread)) != thread:
                    raise ValueError("invalid key")
                directory = Path(root) / channel
                source = directory / "events.db"
                if directory.is_symlink() or source.is_symlink() or not source.is_file():
                    raise ValueError("invalid event database")
                with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=1)) as events:
                    event, = events.execute("SELECT min(id) FROM events WHERE id>?", (after,)).fetchone()
                status = "waiting"
                if event is not None:
                    receipt = db.execute("SELECT turn_id IS NOT NULL FROM delivery_receipts WHERE "
                                         "(socket,root,channel,thread,event_id)=(?,?,?,?,?)",
                                         (socket, root, channel, thread, event)).fetchone()
                    status = "event_no_receipt" if not receipt else "turn_recorded" if receipt[0] else "no_turn_id"
                listener = held(directory / f"listen-{thread}-{after}.lock", snapshot)
                cursor = held(directory / f"cursor-{thread}", snapshot)
                rows[(status, listener, cursor)] += 1
            except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error):
                rows[("unknown", None, None)] += 1
    return [dict(state=s, listener_lock=l, cursor_lock=c, count=n) for (s, l, c), n in rows.items()]


if __name__ == "__main__":
    print(json.dumps(inventory(Path.home() / ".local/state/interrupt-mcp/subscriptions.sqlite3"), indent=2))
