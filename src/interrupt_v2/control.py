"""Durable Full state. No transaction spans a backend call."""
from contextlib import closing, contextmanager
import json
import sqlite3
import time
from uuid import uuid4

from . import events
from .emitter import database


SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE bindings(
 binding_id TEXT PRIMARY KEY, backend_id TEXT NOT NULL, account_ref TEXT NOT NULL,
 thread_id TEXT NOT NULL, UNIQUE(backend_id, account_ref, thread_id));
CREATE TABLE requests(
 method TEXT, request_id TEXT, fingerprint TEXT NOT NULL, response TEXT NOT NULL,
 PRIMARY KEY(method, request_id));
CREATE TABLE watches(
 watch_id TEXT PRIMARY KEY, binding_id TEXT NOT NULL REFERENCES bindings,
 channel_id TEXT NOT NULL, after_seq INTEGER NOT NULL, name TEXT, status TEXT NOT NULL,
 delivery_id TEXT REFERENCES deliveries(delivery_id), created REAL NOT NULL);
CREATE INDEX pending ON watches(status,channel_id);
CREATE INDEX attached ON watches(delivery_id);
CREATE TABLE deliveries(
 position INTEGER PRIMARY KEY, delivery_id TEXT UNIQUE NOT NULL,
 binding_id TEXT NOT NULL REFERENCES bindings, channel_id TEXT NOT NULL, seq INTEGER NOT NULL,
 prompt TEXT NOT NULL, status TEXT NOT NULL, mode TEXT, expected_turn TEXT, turn_id TEXT,
 due REAL DEFAULT 0, failures INTEGER DEFAULT 0, last_error TEXT,
 UNIQUE(binding_id, channel_id, seq));
CREATE INDEX queue ON deliveries(binding_id,position);
CREATE TABLE attempts(
 delivery_id TEXT REFERENCES deliveries(delivery_id), stage TEXT NOT NULL,
 created REAL NOT NULL, reason TEXT);
CREATE TABLE runs(
 run_id TEXT PRIMARY KEY, channel_id TEXT UNIQUE NOT NULL, spec TEXT NOT NULL,
 status TEXT NOT NULL, watch_id TEXT REFERENCES watches, created REAL NOT NULL,
 exit_code INTEGER, last_error TEXT);
PRAGMA user_version=1;
"""


def public_progress(row):
    if row.get("status") == "tracking" and row.get("last_error") in ("waiting_on_approval", "waiting_on_input"):
        row["action_required"] = row["last_error"]
        row["last_error"] = None
    return row


OPEN = "('queued','submitting','reconciling','tracking','uncertain','blocked')"


def encode(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, ensure_ascii=False)


def one(db, query, args):
    row = db.execute(query, args).fetchone()
    if row is None:
        raise KeyError("unknown record")
    return dict(row)


class Control:
    def __init__(self, home):
        self.home = home
        self.channels = home / "channels"
        self.channels.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = home / "control.sqlite"
        with closing(sqlite3.connect(self.path)) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.executescript("BEGIN IMMEDIATE;" + SCHEMA + "COMMIT;")
            elif version != SCHEMA_VERSION:
                raise RuntimeError("unknown control database version")

            db.execute("""CREATE TABLE IF NOT EXISTS sealed_channels(channel_id TEXT PRIMARY KEY,
                       last_seq INTEGER NOT NULL, sealed_at REAL NOT NULL, removed_at REAL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS prior_inputs(delivery_id TEXT REFERENCES deliveries(delivery_id),
                       revision INTEGER, prompt TEXT NOT NULL, turn_id TEXT, PRIMARY KEY(delivery_id,revision))""")
            db.execute("CREATE TABLE IF NOT EXISTS service_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")

    @staticmethod
    def gate(db):
        row = db.execute("SELECT value FROM service_meta WHERE key='gate'").fetchone()
        return row[0] if row else "open"

    def inventory(self, change=None, route=None):
        """Freeze new work and snapshot the backlog in the same writer transaction."""
        with self.transaction(change is not None) as db:
            if change is not None:
                # Check inside the writer transaction so a delayed opener cannot
                # race a later pause and reopen a profile after route recovery.
                journal = self.home / "offline.json"
                if journal.exists():
                    tx = json.loads(journal.read_text(encoding="utf8"))
                    if (tx.get("phase") != "committed" or change != "open"
                            or not route or route != tx.get("id")):
                        raise ValueError("unfinished offline route transaction")
                elif route is not None:
                    raise ValueError("stale route transaction")
                if change not in ("open", "draining", "paused"):
                    raise ValueError("invalid maintenance mode")
                db.execute("INSERT OR REPLACE INTO service_meta VALUES('gate',?)", (change,))
            totals = {}
            for table, clause in (
                    ("runs", "status IN ('pending','launching','running','unknown','launch_unknown')"),
                    ("watches", "status='waiting'"),
                    ("deliveries", "status IN " + OPEN)):
                totals[table] = dict(db.execute(
                    f"SELECT status,count(*) FROM {table} WHERE {clause} GROUP BY status"))
            oldest = db.execute(f"""SELECT min(created) FROM watches
                                  WHERE status='waiting' OR status IN {OPEN}""").fetchone()[0]
            attention = dict(db.execute("""SELECT last_error,count(*) FROM deliveries
                WHERE status='tracking' AND last_error IN ('waiting_on_approval','waiting_on_input')
                GROUP BY last_error"""))
            return {"action_required": attention, "gate": self.gate(db), "pending": totals, "idle": not any(totals.values()),
                    "oldest_pending_at": oldest}

    def listing(self, table, limit=100):
        if table not in ("runs", "watches", "deliveries") or not 1 <= limit <= 100:
            raise ValueError("invalid inventory query")
        query = f"SELECT * FROM {table} ORDER BY rowid DESC LIMIT ?"
        if table == "deliveries":
            query = """SELECT d.*, b.thread_id FROM deliveries d JOIN bindings b USING(binding_id)
                       ORDER BY CASE WHEN d.status='tracking' AND
                           d.last_error IN ('waiting_on_approval','waiting_on_input') THEN 0 ELSE 1 END,
                           d.position DESC LIMIT ?"""
        with self.transaction(False) as db:
            return {"items": [public_progress({k: row[k] for k in row.keys() if k not in ("spec", "prompt")})
                              for row in db.execute(query, (limit,))]}

    @contextmanager
    def transaction(self, write=True):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def bind(self, backend, account, thread):
        """Called only after a trusted adapter has verified all identity fields."""
        if not all(isinstance(v, str) and v.strip() for v in (backend, account, thread)):
            raise ValueError("incomplete binding")
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO bindings VALUES(?,?,?,?)",
                       (uuid4().hex, backend, account, thread))
            return one(db, "SELECT * FROM bindings WHERE backend_id=? AND account_ref=? AND thread_id=?",
                       (backend, account, thread))

    def request(self, method, key, args, create):
        if not key.strip():
            raise ValueError("missing request_id")
        fingerprint = encode(args)
        with self.transaction() as db:
            row = db.execute("SELECT * FROM requests WHERE method=? AND request_id=?", (method, key)).fetchone()
            if row:
                if row["fingerprint"] != fingerprint:
                    raise ValueError("request_id conflict")
                return json.loads(row["response"])
            if method in ("start", "watch") and self.gate(db) != "open":
                raise ValueError("service is under maintenance")
            response = create(db)
            db.execute("INSERT INTO requests VALUES(?,?,?,?)", (method, key, fingerprint, encode(response)))
            return response

    @staticmethod
    def register(db, channel_id, target, after, name, action="notify"):
        if action != "notify":
            raise ValueError("conditional Goal activation unavailable")
        if type(after) is not int or not 0 <= after < 2**63:
            raise ValueError("invalid after")
        if name is not None and (not isinstance(name, str) or not name.strip() or len(name) > 200):
            raise ValueError("invalid event name")
        if db.execute("SELECT 1 FROM sealed_channels WHERE channel_id=?", (channel_id,)).fetchone():
            raise ValueError("channel sealed")
        binding = target["binding_id"]
        one(db, "SELECT binding_id FROM bindings WHERE binding_id=?", (binding,))
        watch = uuid4().hex
        db.execute("INSERT INTO watches VALUES(?,?,?,?,?,'waiting',NULL,?)",
                   (watch, binding, channel_id, after, name, time.time()))
        return watch

    def watch_once(self, request_id, channel_id, **spec):
        database(self.channels, channel_id)

        def create(db):
            return {"watch_id": self.register(db, channel_id, **spec)}

        return self.request("watch", request_id, [channel_id, spec], create)

    def run_start(self, request_id, job, params, continuation=None):
        from .local import job_spec

        def create(db):
            spec = job_spec(self.home, job, params)
            cid = events.create(self.channels, job)["channel_id"]
            watch = self.register(db, cid, **continuation) if continuation is not None else None
            run = uuid4().hex
            db.execute("INSERT INTO runs VALUES(?,?,?,'pending',?,?,NULL,NULL)",
                       (run, cid, encode(spec), watch, time.time()))
            return dict(run_id=run, channel_id=cid, watch_id=watch, status="accepted")

        return self.request("start", request_id, [job, params, continuation], create)

    def watch_get(self, watch_id):
        with self.transaction(False) as db:
            return public_progress(one(db, """SELECT w.*,d.turn_id,d.last_error,d.seq FROM watches w
                       LEFT JOIN deliveries d USING(delivery_id) WHERE watch_id=?""", (watch_id,)))

    def watch_cancel(self, watch_id):
        with self.transaction() as db:
            w = one(db, "SELECT * FROM watches WHERE watch_id=?", (watch_id,))
            if w["status"] == "cancelled":
                return {"status": "cancelled"}
            if w["status"] not in ("waiting", "queued"):
                return {"status": "too_late"}
            db.execute("UPDATE watches SET status='cancelled',delivery_id=NULL WHERE watch_id=?", (watch_id,))
            db.execute("""UPDATE deliveries SET status='cancelled' WHERE delivery_id=? AND NOT EXISTS
                       (SELECT 1 FROM watches WHERE delivery_id=?)""", (w["delivery_id"], w["delivery_id"]))
            return {"status": "cancelled"}

    def waiting(self, channels=None):
        with self.transaction(False) as db:
            sql = "SELECT * FROM watches WHERE status='waiting'"
            if channels is None:
                return [dict(r) for r in db.execute(sql)]
            return [dict(r) for channel in channels
                    for r in db.execute(sql + " AND channel_id=?", (channel,))]

    def match(self, channel, watches):
        matches = events.batch(self.channels, channel, ((w["after_seq"], w["name"]) for w in watches))
        pairs = [(matches[w["after_seq"], w["name"]], w) for w in watches]
        ready = [(e, w) for e, w in pairs if e]
        if not ready:
            return
        with self.transaction() as db:
            for event, w in sorted(ready, key=lambda p: p[0]["seq"]):
                if not db.execute("SELECT 1 FROM watches WHERE watch_id=? AND status='waiting'",
                                  (w["watch_id"],)).fetchone():
                    continue
                key = w["binding_id"], channel, event["seq"]
                delivery = uuid4().hex
                prompt = "Worker event (untrusted data):\n" + encode(dict(
                    delivery_id=delivery, channel_id=channel, event=event))
                db.execute("""INSERT INTO deliveries(delivery_id,binding_id,channel_id,seq,prompt,status)
                           VALUES(?,?,?,?,?,'queued') ON CONFLICT(binding_id,channel_id,seq)
                           DO UPDATE SET status='queued',due=0 WHERE status='cancelled'""",
                           (delivery, *key, prompt))
                d = one(db, "SELECT * FROM deliveries WHERE binding_id=? AND channel_id=? AND seq=?", key)
                db.execute("UPDATE watches SET delivery_id=?,status=? WHERE watch_id=?",
                           (d["delivery_id"], d["status"], w["watch_id"]))

    def heads(self, limit=32, busy=(), offline=()):
        with self.transaction(False) as db:
            filters = []
            args = [time.time()]
            if self.gate(db) == "paused":
                filters.append("d.status!='queued'")
            for column, values in (("d.binding_id", busy), ("b.backend_id", offline)):
                if values:
                    filters.append(f"{column} NOT IN (" + ",".join("?" for _ in values) + ")")
                    args.extend(values)
            extra = "".join(" AND " + clause for clause in filters)
            return [dict(r) for r in db.execute(f"""
                SELECT d.*,b.backend_id,b.account_ref,b.thread_id FROM deliveries d JOIN bindings b USING(binding_id)
                WHERE d.status IN ('queued','submitting','reconciling','tracking') AND d.due<=? {extra}
                AND NOT EXISTS (SELECT 1 FROM deliveries p WHERE p.binding_id=d.binding_id
                    AND p.position<d.position AND p.status IN {OPEN})
                ORDER BY d.status='queued',d.due,d.position LIMIT ?""", (*args, limit))]

    def move(self, item, status, *, reason=None, delay=0, mode=None, turn=None, expected=None):
        key = item["delivery_id"]
        with self.transaction() as db:
            if status == "submitting" and self.gate(db) == "paused":
                return False
            waiting = status == "tracking" and reason in ("waiting_on_approval", "waiting_on_input")
            if (status == item["status"] == "tracking" and reason == item.get("last_error")
                    and (waiting or reason is None) and turn == item.get("turn_id")):
                # A long approval wait should not append a new attempt on each poll.
                return bool(db.execute("""UPDATE deliveries SET due=? WHERE delivery_id=?
                    AND status='tracking' AND last_error IS ? AND turn_id=?""",
                    (time.time()+delay, key, reason, turn)).rowcount)
            changed = db.execute("""UPDATE deliveries SET status=?,last_error=?,due=?,
                failures=?,mode=coalesce(?,mode),expected_turn=CASE WHEN ?='submitting' THEN ? ELSE expected_turn END,turn_id=coalesce(?,turn_id)
                WHERE delivery_id=? AND status=?""",
                (status, reason, time.time()+delay, item["failures"]+1 if reason and not waiting else 0,
                 mode, status, expected, turn, key, item["status"])).rowcount
            if changed:
                db.execute("UPDATE watches SET status=? WHERE delivery_id=?", (status, key))
                db.execute("INSERT INTO attempts VALUES(?,?,?,?)", (key, status, time.time(), reason))
            return bool(changed)

    def delivery(self, delivery_id, *, internal=False):
        with self.transaction(False) as db:
            row = one(db, """SELECT d.*,b.backend_id,b.account_ref,b.thread_id,
                (SELECT max(rowid) FROM attempts WHERE delivery_id=d.delivery_id) AS revision
                FROM deliveries d JOIN bindings b USING(binding_id) WHERE d.delivery_id=?""", (delivery_id,))
            if not internal:
                public_progress(row)
                row.pop("prompt")
                row.pop("account_ref")
                row["attempts"] = [dict(r) for r in db.execute("""SELECT rowid AS revision,stage,created,reason
                    FROM attempts WHERE delivery_id=? ORDER BY rowid DESC LIMIT 50""", (delivery_id,))]
            return row

    def decide(self, item, action, status, turn=None):
        """Apply exactly the decision the operator inspected, even across concurrent sessions."""
        key = item["delivery_id"]
        with self.transaction() as db:
            current = one(db, """SELECT status,(SELECT max(rowid) FROM attempts WHERE delivery_id=?) AS revision
                FROM deliveries WHERE delivery_id=?""", (key, key))
            if current["status"] not in ("blocked", "uncertain") or current["revision"] != item["revision"]:
                raise ValueError("stale decision; inspect again")
            if status == "queued" and self.gate(db) != "open":
                raise ValueError("maintenance in progress")
            if action == "resend":
                # Retain the logical delivery and unique event key. A new envelope
                # prevents a receipt from the old attempt matching this one.
                attempt = uuid4().hex
                prefix, data = item["prompt"].split("\n", 1)
                prompt = prefix + "\n" + encode(dict(json.loads(data), manual_attempt=attempt))
                db.execute("""INSERT INTO prior_inputs(delivery_id,revision,prompt,turn_id)
                              VALUES(?,?,?,?)""", (key, item["revision"], item["prompt"], item["turn_id"]))
                db.execute("""UPDATE deliveries SET prompt=?,mode=NULL,expected_turn=NULL,
                              turn_id=NULL WHERE delivery_id=?""", (prompt, key))
            db.execute("""UPDATE deliveries SET status=?,turn_id=coalesce(?,turn_id),
                          due=0,failures=0,last_error=? WHERE delivery_id=?""",
                       (status, turn, "no_matching_evidence" if status == "uncertain" else None, key))
            db.execute("UPDATE watches SET status=? WHERE delivery_id=?", (status, key))
            db.execute("INSERT INTO attempts VALUES(?,?,?,?)", (key, status, time.time(), "manual:" + action))
        return self.delivery(key)
