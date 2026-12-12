"""Deliver one event to an idle persisted Codex thread through App Server."""
import asyncio
import json
import os
from pathlib import Path
import sys
from transport_limits import message_limit


class AppServerDisconnected(ConnectionError):
    pass


class UpgradeInProgress(AppServerDisconnected):
    pass


class RequestRejected(RuntimeError):
    pass


async def deliver(thread_id, prompt, binary="codex", *, socket_path=None, receipt=None):
    command = [binary, "app-server"]
    env = None
    if socket_path:
        command = [sys.executable, str(Path(__file__).with_name("shared_client.py"))]
        env = dict(os.environ, INTERRUPT_APP_SERVER_SOCKET=socket_path)
    endpoint = socket_path or binary
    proc = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        env=env, limit=message_limit())
    seq = 0
    completed = {}
    replies = {}

    async def send(message):
        proc.stdin.write((json.dumps(message) + "\n").encode())
        await proc.stdin.drain()

    async def read():
        line = await proc.stdout.readline()
        if not line:
            raise AppServerDisconnected(f"Codex App Server disconnected ({endpoint})")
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
        try:
            await send({"id": seq, "method": method, "params": params})
            async with asyncio.timeout(90):
                while True:
                    message = await read()
                    if message.get("id") == seq and "method" not in message:
                        if "error" in message:
                            if message["error"].get("code") == -32098:
                                raise UpgradeInProgress(f"{method} deferred for a shared backend upgrade")
                            raise RequestRejected(method, message["error"])
                        return message["result"]
        except UpgradeInProgress:
            raise
        except (ConnectionError, TimeoutError) as error:
            raise AppServerDisconnected(f"{method} failed on Codex App Server ({endpoint})") from error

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

    async def activate_goal(target, objective):
        if objective is not None:
            current = (await call("thread/goal/get", target))["goal"]
            if current and current["status"] == "paused" and current["objective"] == objective:
                updated = await call("thread/goal/set", dict(target, origin="automatic", status="active"))
                if updated["goal"]["status"] != "active":
                    raise RuntimeError("Goal activation failed", updated)
                print("Goal resumed", flush=True)
        if receipt:
            receipt.goal_handled()

    async def reconcile(target, saved):
        turn_id, objective, goal_handled = saved
        while True:
            thread = (await call("thread/read", dict(target, includeTurns=True)))["thread"]
            for turn in reversed(thread["turns"]):
                if turn_id and turn["id"] != turn_id:
                    continue
                if not turn_id and not any(
                    item.get("type") == "userMessage" and any(
                        part.get("type") == "text" and
                        (part["text"] == prompt or receipt.marker in part["text"].splitlines())
                        for part in item.get("content", []))
                    for item in turn["items"]
                ):
                    continue
                if not turn_id:
                    turn_id = turn["id"]
                    receipt.accept(turn_id)
                break
            else:
                raise RuntimeError("Unconfirmed event submission; it will not be sent again automatically")
            if not goal_handled and turn["status"] in ("inProgress", "completed"):
                await activate_goal(target, objective)
                goal_handled = True
            if turn["status"] == "completed":
                for item in turn["items"]:
                    if item.get("type") == "agentMessage":
                        print(item["text"], flush=True)
                return
            if turn["status"] != "inProgress":
                raise RuntimeError("Previous event turn did not complete", turn.get("error"), turn["status"])
            await asyncio.sleep(2)

    try:
        await call("initialize", {"clientInfo": {"name": "interrupt_listener", "version": "1"},
                                  "capabilities": {"experimentalApi": True}})
        await send({"method": "initialized"})
        target = {"threadId": str(thread_id)}
        saved = receipt.load() if receipt else None
        if saved:
            await reconcile(target, saved)
            return
        await wait_until_idle(target, allow_unloaded=True)
        await call("thread/resume", target)
        await wait_until_idle(target)
        goal = (await call("thread/goal/get", target))["goal"]
        objective = goal["objective"] if goal and goal["status"] == "paused" else None
        if receipt:
            receipt.begin(objective)
        # Supply the event first so a newly activated goal already has its input.
        try:
            result = await call("turn/start", dict(target, input=[{"type": "text", "text": prompt}]))
        except (RequestRejected, UpgradeInProgress):
            if receipt:
                receipt.clear()
            raise
        turn_id = result["turn"]["id"]
        if receipt:
            receipt.accept(turn_id)
        await activate_goal(target, objective)
        while turn_id not in completed:
            await read()
        if completed[turn_id]["status"] != "completed":
            raise RuntimeError("Event turn did not complete", completed[turn_id].get("error"))
        print(replies.get(turn_id, ""), flush=True)
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 3)
        except TimeoutError:
            proc.kill()
            await proc.wait()
