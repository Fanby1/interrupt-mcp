"""Durable one-shot subscriptions for shared Codex backends on this host."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3


@contextmanager
def registry():
    # Independent of INTERRUPT_STATE_DIR: one backend can serve several event roots.
    directory = Path.home() / ".local/state/interrupt-mcp"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "subscriptions.sqlite3", timeout=15)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS pending (
            socket TEXT, root TEXT, channel TEXT, thread TEXT, after_id INTEGER,
            PRIMARY KEY(socket, root, channel, thread, after_id))""")
        yield db


def remember(key):
    with registry() as db:
        db.execute("INSERT OR IGNORE INTO pending VALUES (?, ?, ?, ?, ?)", key)


def forget(key):
    with registry() as db:
        db.execute("DELETE FROM pending WHERE (socket,root,channel,thread,after_id)=(?,?,?,?,?)", key)


def pending(socket):
    with registry() as db:
        return db.execute("SELECT root,channel,thread,after_id FROM pending WHERE socket=?", (socket,)).fetchall()
