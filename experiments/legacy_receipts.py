"""Bounded read-only v1 review. Never print message text, identifiers or tool arguments."""
import asyncio
from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3

from websockets.asyncio.client import unix_connect
from interrupt_v2.session import Client


def summarize(turn, channel, event):
    marker = f"事件标识 {channel}/{event}"
    counts = Counter()
    matches = 0
    known = {"userMessage", "agentMessage", "reasoning", "commandExecution", "fileChange",
             "mcpToolCall", "dynamicToolCall", "collabAgentToolCall", "webSearch", "plan",
             "imageView", "imageGeneration", "contextCompaction"}
    for item in turn.get("items") or []:
        kind = item.get("type")
        counts[kind if kind in known else "other"] += 1
        if kind == "userMessage":
            matches += sum(part.get("text", "").splitlines().count(marker)
                           for part in item.get("content", []) if part.get("type") == "text")
    state = turn.get("status")
    return dict(state=state if state in ("interrupted", "failed", "completed", "inProgress") else "unknown",
                marker_matches=matches, visible_items=dict(counts))


async def review(client, thread, turn_id, channel, event):
    if not turn_id or not re.fullmatch("[a-f0-9]{48}", channel):
        return dict(state="unknown")
    params = {}
    for _ in range(15):
        page = await client.request("thread/turns/list", threadId=thread, limit=10, **params)
        for turn in page["data"]:
            if turn["id"] == turn_id:
                return summarize(turn, channel, event)
        cursor = page.get("nextCursor")
        if not cursor or cursor == params.get("cursor"):
            break
        params["cursor"] = cursor
    return dict(state="unknown")


async def main():
    endpoint = Path(os.environ["XDG_RUNTIME_DIR"]) / "interrupt-mcp/app.sock"
    path = Path.home() / ".local/state/interrupt-mcp/subscriptions.sqlite3"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        rows = db.execute("SELECT thread,turn_id,channel,event_id FROM delivery_receipts "
                          "WHERE socket=? LIMIT 51", (str(endpoint),)).fetchall()
    if not rows:
        return []
    async with asyncio.timeout(20), unix_connect(str(endpoint), max_size=32 * 1024 * 1024) as ws:
        client = Client(ws)
        await client.request("initialize", clientInfo=dict(name="interrupt_review", version="2"),
                             capabilities=dict(experimentalApi=True))
        await ws.send(json.dumps({"method": "initialized"}))
        result = [await review(client, *row) for row in rows[:50]]
    if len(rows) > 50:
        result.append(dict(state="truncated"))
    return result


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main()), indent=2))
