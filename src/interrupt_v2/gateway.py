"""One native socket per interactive connection, one interactive owner per thread."""
import asyncio
from contextlib import asynccontextmanager
import json
import secrets

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

LIMIT = 32 * 1024 * 1024


async def relay(front, back, owners):
    pending = {}
    owned = set()
    questions = {}
    paths = {}

    def claim(thread):
        if not isinstance(thread, str) or not thread:
            return False
        if owners.setdefault(thread, front) is not front:
            return False
        owned.add(thread)
        return True

    async def upstream():
        async for raw in front:
            msg = json.loads(raw)
            method = msg.get("method")
            if not method:
                key = msg.get("id")
                if key not in questions:
                    continue
                target = questions.pop(key)
                if target and owners.get(target) is not front:
                    continue
            if method and "id" in msg:
                key = msg["id"]
                if key in pending:
                    raise ValueError("duplicate pending request")
                params = msg.get("params") or {}
                thread = params.get("threadId")
                if method in ("thread/resume", "turn/start", "turn/steer", "turn/interrupt",
                              "thread/unsubscribe"):
                    # Desktop echoes the rollout path. Only accept a hint already
                    # advertised on this socket, and route exclusively by ID.
                    if (method == "thread/resume" and params.get("path") and
                            isinstance(thread, str) and paths.get(thread) == params["path"]):
                        del params["path"]
                        raw = json.dumps(msg)
                    alternate = params.get("path") is not None or params.get("history") is not None
                    if (method == "thread/resume" and alternate) or not claim(thread):
                        await front.send(json.dumps(dict(id=key, error=dict(
                            code=-32000, message="Thread unavailable. Resume by ID after closing its other client."))))
                        continue
                pending[key] = (method, thread)
            await back.send(raw)

    async def downstream():
        async for raw in back:
            msg = json.loads(raw)
            if "method" not in msg and "id" in msg:
                method, thread = pending.pop(msg["id"], (None, None))
                if "result" in msg:
                    if method in ("thread/list", "thread/read"):
                        rows = msg["result"]["data"] if method == "thread/list" else [msg["result"]["thread"]]
                        for row in rows:
                            if isinstance(row.get("path"), str):
                                paths[row["id"]] = row["path"]
                    if method in ("thread/start", "thread/resume", "thread/fork"):
                        actual = msg["result"]["thread"]["id"]
                        if not claim(actual):
                            raise ValueError("conflicting interactive thread")
                    if method == "thread/unsubscribe" and msg["result"].get("status") == "unsubscribed":
                        owners.pop(thread, None)
                        owned.discard(thread)
            elif "method" in msg and "id" in msg:
                thread = (msg.get("params") or {}).get("threadId")
                if thread and owners.get(thread) is not front:
                    # Never answer another client's approval, even with a denial.
                    continue
                questions[msg["id"]] = thread
            await front.send(raw)

    tasks = [asyncio.create_task(upstream()), asyncio.create_task(downstream())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for thread in owned:
            if owners.get(thread) is front:
                del owners[thread]


@asynccontextmanager
async def gateway(info):
    owners = {}
    token = secrets.token_urlsafe(48)

    def authenticate(ws, request):
        if request.headers.get_all("Authorization") != ["Bearer " + token]:
            return ws.respond(401, "Unauthorized")

    async def handle(ws):
        try:
            async with connect(info["url"], proxy=None, max_size=LIMIT, close_timeout=2,
                               additional_headers={"Authorization": "Bearer " + info["token"]}) as back:
                await relay(ws, back, owners)
        except (ConnectionClosed, OSError, ValueError, TypeError, KeyError, AttributeError):
            await ws.close(1011, "Session disconnected")

    async with serve(handle, "127.0.0.1", 0, process_request=authenticate, origins=[None],
                     max_size=LIMIT, close_timeout=2) as server:
        yield dict(url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}", token=token)
