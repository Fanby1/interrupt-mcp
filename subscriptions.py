"""Durable one-shot subscriptions for shared Codex backends on this host."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3


@contextmanager
def admit_work():
    """Share a short Linux directory lease with other v1 launchers."""
    import fcntl
    import os
    directory = Path.home() / ".local/state/interrupt-mcp"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Maintenance in progress, retry after cutover") from exc
        yield
    finally:
        os.close(fd)


@contextmanager
def registry():
    # Independent of INTERRUPT_STATE_DIR: one backend can serve several event roots.
    directory = Path.home() / ".local/state/interrupt-mcp"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "subscriptions.sqlite3", timeout=15)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS pending (
            socket TEXT, root TEXT, channel TEXT, thread TEXT, after_id INTEGER,
            PRIMARY KEY(socket, root, channel, thread, after_id))""")
        db.execute("""CREATE TABLE IF NOT EXISTS delivery_receipts (
            socket TEXT, root TEXT, channel TEXT, thread TEXT, event_id INTEGER,
            turn_id TEXT, goal_objective TEXT, goal_handled INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(socket, root, channel, thread, event_id))""")
        yield db


@admit_work()
def remember(key):
    with registry() as db:
        db.execute("INSERT OR IGNORE INTO pending VALUES (?, ?, ?, ?, ?)", key)


def forget(key, event_id=None):
    with registry() as db:
        db.execute("DELETE FROM pending WHERE (socket,root,channel,thread,after_id)=(?,?,?,?,?)", key)
        if event_id is not None:
            db.execute("DELETE FROM delivery_receipts " + Receipt.where, (*key[:-1], event_id))


def pending(socket):
    return [row[1:] for row in all_pending(socket)]


def all_pending(socket=None):
    with registry() as db:
        query = "SELECT socket,root,channel,thread,after_id FROM pending"
        if socket is not None:
            return db.execute(query + " WHERE socket=?", (socket,)).fetchall()
        return db.execute(query).fetchall()


class Receipt:
    where = "WHERE (socket,root,channel,thread,event_id)=(?,?,?,?,?)"
    STEER = 2  # This delivery ends at App Server acceptance, without Goal activation.

    def __init__(self, key):
        self.key = key

    @property
    def marker(self):
        return f"事件标识 {self.key[2]}/{self.key[4]}"

    def load(self):
        with registry() as db:
            return db.execute("SELECT turn_id,goal_objective,goal_handled FROM delivery_receipts " + self.where,
                              self.key).fetchone()

    def begin(self, objective, *, steer=False):
        with registry() as db:
            db.execute("INSERT INTO delivery_receipts VALUES (?,?,?,?,?,NULL,?,?)",
                       (*self.key, objective, self.STEER if steer else 0))

    def accept(self, turn_id):
        with registry() as db:
            db.execute("UPDATE delivery_receipts SET turn_id=? " + self.where, (turn_id, *self.key))

    def goal_handled(self):
        with registry() as db:
            db.execute("UPDATE delivery_receipts SET goal_handled=1 " + self.where, self.key)

    def clear(self):
        with registry() as db:
            db.execute("DELETE FROM delivery_receipts " + self.where, self.key)
