"""Read-only inventory of the current Linux v1 installation. Never consume an event."""
import asyncio
from collections import Counter
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

from .session import Client, active_goal


def registry(path):
    result = Counter()
    if not path.is_file():
        return {"registry": "absent"}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("BEGIN")
        result["receipts"], result["no_turn_id"] = db.execute(
            "SELECT count(*),count(*)-count(turn_id) FROM delivery_receipts").fetchone()
        result["threads"] = db.execute("SELECT count(DISTINCT thread) FROM pending").fetchone()[0]
        for root, channel, after in db.execute("SELECT root,channel,after_id FROM pending"):
            result["pending"] += 1
            if not re.fullmatch("[0-9a-f]{48}", channel):
                result["unreadable"] += 1
                continue
            source = Path(root) / channel / "events.db"
            try:
                if not source.is_file() or source.is_symlink() or source.parent.is_symlink():
                    result["unreadable"] += 1
                    continue
                with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=1)) as channel_db:
                    found = channel_db.execute("SELECT 1 FROM events WHERE id>? LIMIT 1", (after,)).fetchone()
                result["has_event" if found else "waiting"] += 1
            except (OSError, sqlite3.Error, ValueError):
                result["unreadable"] += 1
    return dict(result, registry="read")


def scopes():
    result = subprocess.run(["systemctl", "--user", "list-units", "--no-legend", "--plain",
                             "--no-pager", "interrupt-mcp-*.scope"], capture_output=True,
                            check=True, text=True, timeout=5)
    return sum(line.split()[0].endswith(".scope") for line in result.stdout.splitlines() if line.strip())


def receipt_keys(path, endpoint):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        return db.execute("SELECT thread,turn_id FROM delivery_receipts "
                          "WHERE socket=? AND turn_id IS NOT NULL LIMIT 51", (str(endpoint),)).fetchall()


async def receipt_states(client, keys):
    """Only count exact turn IDs. Never infer completion from thread idleness."""
    counts = Counter()
    for thread, turn in keys[:50]:
        params = {}
        for _ in range(15):
            page = await client.request("thread/turns/list", threadId=thread, limit=10, **params)
            match = next((t for t in page["data"] if t["id"] == turn), None)
            if match:
                status = match["status"]
                counts[status if status in ("completed", "interrupted", "failed", "inProgress")
                       else "unknown"] += 1
                break
            cursor = page.get("nextCursor")
            if not cursor or cursor == params.get("cursor"):
                counts["unknown"] += 1
                break
            params = {"cursor": cursor}
        else:
            counts["unknown"] += 1
    return dict(counts)


async def loaded(path, *, receipts=None):
    from websockets.asyncio.client import unix_connect
    async with asyncio.timeout(15), unix_connect(str(path), max_size=32 * 1024 * 1024) as ws:
        client = Client(ws)
        await client.request("initialize", clientInfo=dict(name="interrupt_inventory", version="2"),
                             capabilities=dict(experimentalApi=True))
        await ws.send(json.dumps({"method": "initialized"}))
        if receipts is not None:
            return await receipt_states(client, receipts)
        counts = Counter()
        cursor = None
        seen = set()
        while True:
            page = await client.request("thread/loaded/list", **({"cursor": cursor} if cursor else {}))
            for tid in page["data"]:
                result = await client.request("thread/read", threadId=tid, includeTurns=False)
                state = result["thread"]["status"]["type"]
                counts["loaded"] += 1
                if state not in ("idle", "notLoaded"):
                    counts["busy"] += 1
                elif await active_goal(client, tid, result["thread"]):
                    counts["active_goals"] += 1
            cursor = page.get("nextCursor")
            if not cursor:
                return dict(counts)
            if cursor in seen:
                raise RuntimeError("invalid pagination")
            seen.add(cursor)


async def inspect(*, backend=None, audit=False):
    if not sys.platform.startswith("linux"):
        return dict(state="not_applicable")
    blockers = []
    details = {}
    for name, action in (
            ("subscriptions", lambda: asyncio.to_thread(registry, Path.home() / ".local/state/interrupt-mcp/subscriptions.sqlite3")),
            ("scopes", lambda: asyncio.to_thread(scopes)),
            ("threads", lambda: loaded(backend or Path(os.environ["XDG_RUNTIME_DIR"]) / "interrupt-mcp/app.sock"))):
        try:
            details[name] = await action()
        except Exception as error:
            details[name] = {"error": type(error).__name__}
            blockers.append(name + "_unknown")
    for field in ("pending", "receipts"):
        if details["subscriptions"].get(field):
            blockers.append(field)
    if details["subscriptions"].get("registry") == "absent":
        blockers.append("registry_absent")
    if isinstance(details["scopes"], int) and details["scopes"]:
        blockers.append("live_scopes")
    if details["threads"].get("busy"):
        blockers.append("busy_threads")
    if details["threads"].get("active_goals"):
        blockers.append("active_goals")
    if audit and details["subscriptions"].get("receipts"):
        try:
            endpoint = Path(os.environ["XDG_RUNTIME_DIR"]) / "interrupt-mcp/app.sock"
            path = Path.home() / ".local/state/interrupt-mcp/subscriptions.sqlite3"
            keys = await asyncio.to_thread(receipt_keys, path, endpoint)
            states = await loaded(endpoint, receipts=keys)
            states["uninspected"] = max(0, details["subscriptions"]["receipts"] - sum(states.values()))
            details["receipt_states"] = states
        except Exception as exc:
            details["receipt_states"] = {"error": type(exc).__name__}
            blockers.append("receipt_states_unknown")
    # This snapshot can never authorize a stop. Recheck under the admission gate.
    return dict(state="blocked" if blockers else "snapshot_idle", blockers=blockers, **details)


def lock_paths():
    runtime = Path(os.environ["XDG_RUNTIME_DIR"]) / "interrupt-mcp"
    state = Path.home() / ".local/state/interrupt-mcp"
    update = Path.home() / ".local/lib/interrupt-mcp/update.lock"
    return update, runtime / "app.sock.admission.lock", state


@contextmanager
def freeze():
    """Exclude legacy update, registration and traffic, then recheck privately."""
    locks = lock_paths()
    with admission(*locks):
        backend = locks[1].with_name("app.sock.backend")
        if not backend.is_socket():
            raise RuntimeError("missing private backend")
        yield backend


@contextmanager
def admission(update, gate, state):
    """Exclude v1 work, including during recovery when the backend is stopped."""
    import fcntl
    with update.open("rb") as updater, gate.open("rb") as router:
        fcntl.flock(updater, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(router, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            path = state / "subscriptions.sqlite3"
            if path.is_symlink() or not path.is_file():
                raise RuntimeError("missing registry")
            # Also exclude writers still running the older subscription module.
            with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    yield path
                finally:
                    db.rollback()
        finally:
            os.close(fd)


async def rehearse():
    first = await inspect()
    if first["state"] != "snapshot_idle":
        return dict(first, freeze_attempted=False)
    try:
        with freeze() as backend:
            async with asyncio.timeout(10):
                report = await inspect(backend=backend)
            if report["state"] == "snapshot_idle":
                report["state"] = "rehearsed_idle"
            return dict(report, freeze_attempted=True)
    except Exception as exc:
        return dict(state="blocked", freeze_attempted=True, blockers=["freeze_unavailable"],
                    reason=type(exc).__name__)
