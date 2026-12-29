import asyncio
from contextlib import closing
import json
from pathlib import Path
import secrets
import sqlite3
import sys

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from .emitter import database


def create(root, label=None):
    channel = secrets.token_hex(24)
    directory = root / channel
    directory.mkdir(mode=0o700, parents=True)
    with closing(sqlite3.connect(directory / "events.sqlite")) as db, db:
        db.execute("""CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    emit_id TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
                    payload_json TEXT NOT NULL, created_at REAL NOT NULL)""")
        db.execute("CREATE INDEX match ON events(name,seq)")
        db.execute("CREATE TABLE metadata(label TEXT)")
        db.execute("INSERT INTO metadata VALUES(?)", (label,))
    return {"channel_id": channel, "publish_argv": [
        sys.executable, "-I", "-S", str(Path(__file__).with_name("emitter.py")),
        str(root.resolve()), channel]}


def read(root, channel, after, name):
    return batch(root, channel, [(after, name)])[after, name]


def batch(root, channel, filters):
    """Resolve all subscriptions to one channel from one consistent snapshot."""
    uri = database(root, channel).as_uri() + "?mode=ro"
    matches = {}
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        db.execute("BEGIN")
        for after, name in filters:
            if (after, name) in matches:
                continue
            sql = "SELECT seq,emit_id,name,payload_json,created_at FROM events WHERE seq>?"
            params = [after]
            if name is not None:
                sql += " AND name=?"
                params.append(name)
            row = db.execute(sql + " ORDER BY seq LIMIT 1", params).fetchone()
            matches[after, name] = None if not row else dict(
                seq=row[0], emit_id=row[1], name=row[2], payload=json.loads(row[3]), created_at=row[4])
    return matches


class Changes(FileSystemEventHandler):
    def __init__(self, loop, wake):
        self.loop, self.wake = loop, wake

    def on_any_event(self, event):
        if event.event_type in ("created", "deleted", "modified", "moved"):
            self.loop.call_soon_threadsafe(self.wake.set)


async def wait(root, channel, after, timeout, name=None):
    if not 0 <= after < 2**63 or not 0 <= timeout <= 300:
        raise ValueError("invalid sequence or timeout")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    wake = asyncio.Event()
    path = database(root, channel)
    observer = Observer()
    observer.schedule(Changes(loop, wake), str(path.parent))
    try:
        try:
            observer.start()
        except (OSError, RuntimeError):
            interval = 0.5
        else:
            interval = 30
        while True:
            wake.clear()
            event = await asyncio.to_thread(read, root, channel, after, name)
            if event:
                return dict(status="event", event=event, next_after=event["seq"])
            remaining = deadline - loop.time()
            if remaining <= 0:
                return dict(status="timeout", next_after=after)
            try:
                await asyncio.wait_for(wake.wait(), min(interval, remaining))
            except TimeoutError:
                pass
    finally:
        observer.stop()
        if observer.is_alive():
            await asyncio.to_thread(observer.join)
