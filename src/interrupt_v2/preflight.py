"""Read-only inventory of the current Linux v1 installation. Never consume an event."""
import asyncio
from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys


from .session import Client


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


async def loaded(path):
    from websockets.asyncio.client import unix_connect
    async with asyncio.timeout(15), unix_connect(str(path), max_size=32 * 1024 * 1024) as ws:
        client = Client(ws)
        await client.request("initialize", clientInfo=dict(name="interrupt_inventory", version="2"),
                             capabilities=dict(experimentalApi=True))
        await ws.send(json.dumps({"method": "initialized"}))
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
            cursor = page.get("nextCursor")
            if not cursor:
                return dict(counts)
            if cursor in seen:
                raise RuntimeError("invalid pagination")
            seen.add(cursor)


async def inspect():
    if not sys.platform.startswith("linux"):
        return dict(state="not_applicable")
    blockers = []
    details = {}
    for name, action in (
            ("subscriptions", lambda: asyncio.to_thread(registry, Path.home() / ".local/state/interrupt-mcp/subscriptions.sqlite3")),
            ("scopes", lambda: asyncio.to_thread(scopes)),
            ("threads", lambda: loaded(Path(os.environ["XDG_RUNTIME_DIR"]) / "interrupt-mcp/app.sock"))):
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
    # This snapshot can never authorize a stop. Recheck under the admission gate.
    return dict(state="blocked" if blockers else "snapshot_idle", blockers=blockers, **details)
