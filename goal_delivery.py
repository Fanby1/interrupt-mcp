"""Deliver one event to an idle persisted Codex thread through App Server."""
import asyncio
import json
import os
from pathlib import Path
import sys
from transport_limits import message_limit


async def deliver(thread_id, prompt, binary="codex"):
    command = [binary, "app-server"]
    socket_path = os.environ.get("INTERRUPT_APP_SERVER_SOCKET")
    if socket_path:
        command = [sys.executable, str(Path(__file__).with_name("shared_client.py"))]
    proc = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        limit=message_limit())
    seq = 0
    completed = {}
    replies = {}

    async def send(message):
        proc.stdin.write((json.dumps(message) + "\n").encode())
        await proc.stdin.drain()

    async def read():
        line = await proc.stdout.readline()
        if not line:
            raise RuntimeError("Codex App Server disconnected")
        message = json.loads(line)
        method = message.get("method")
        params = message.get("params", {})
        if method and "id" in message:
            await send({"id": message["id"], "error": {"code": -32601,
                        "message": "Unattended event listener cannot answer interactive requests"}})
        elif method == "turn/completed":
            turn = params["turn"]
            completed[turn["id"]] = turn
        elif method == "item/completed" and params["item"]["type"] == "agentMessage":
            replies[params["turnId"]] = params["item"]["text"]
        return message

    async def call(method, params):
        nonlocal seq
        seq += 1
        await send({"id": seq, "method": method, "params": params})
        async with asyncio.timeout(90):
            while True:
                message = await read()
                if message.get("id") == seq and "method" not in message:
                    if "error" in message:
                        raise RuntimeError(method, message["error"])
                    return message["result"]

    async def wait_until_idle(target, *, allow_unloaded=False):
        waiting = False
        while True:
            thread = (await call("thread/read", dict(target, includeTurns=False)))["thread"]
            status = thread["status"]["type"]
            if status == "idle" or (allow_unloaded and status == "notLoaded"):
                return
            if status != "active":
                raise RuntimeError("Cannot deliver event in thread state", status)
            if not waiting:
                print("Waiting for active thread to become idle before event delivery", flush=True)
                waiting = True
            await asyncio.sleep(2)

    try:
        await call("initialize", {"clientInfo": {"name": "interrupt_listener", "version": "1"},
                                  "capabilities": {"experimentalApi": True}})
        await send({"method": "initialized"})
        target = {"threadId": str(thread_id)}
        await wait_until_idle(target, allow_unloaded=True)
        await call("thread/resume", target)
        await wait_until_idle(target)
        goal = (await call("thread/goal/get", target))["goal"]
        # Supply the event first so a newly activated goal already has its input.
        result = await call("turn/start", dict(target, input=[{"type": "text", "text": prompt}]))
        turn_id = result["turn"]["id"]
        if goal and goal["status"] == "paused":
            current = (await call("thread/goal/get", target))["goal"]
            if current and current["status"] == "paused" and current["objective"] == goal["objective"]:
                updated = await call("thread/goal/set", dict(target, origin="automatic", status="active"))
                if updated["goal"]["status"] != "active":
                    raise RuntimeError("Goal activation failed", updated)
                print("Goal resumed", flush=True)
        while turn_id not in completed:
            await read()
        if completed[turn_id]["status"] != "completed":
            raise RuntimeError("Event turn did not complete", completed[turn_id].get("error"))
        print(replies.get(turn_id, ""), flush=True)
    finally:
        if proc.returncode is None:
            proc.terminate()
        await proc.wait()
