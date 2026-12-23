"""Deliver events and hand off paused Goals through Codex App Server."""
import asyncio
from contextlib import asynccontextmanager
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


@asynccontextmanager
async def app_server(binary, socket_path, on_notification=None):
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
        elif on_notification and method:
            on_notification(method, params)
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

    try:
        await call("initialize", {"clientInfo": {"name": "interrupt_listener", "version": "1"},
                                  "capabilities": {"experimentalApi": True}})
        await send({"method": "initialized"})
        yield call, read
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 3)
        except TimeoutError:
            proc.kill()
            await proc.wait()


async def handoff_goal(thread_id, *, socket_path):
    if not socket_path:
        raise ValueError("Goal handoff requires a shared Codex App Server")
    target = {"threadId": str(thread_id)}
    async with app_server("codex", socket_path) as (call, _):
        status = (await call("thread/read", dict(target, includeTurns=False)))["thread"]["status"]["type"]
        if status == "notLoaded":
            await call("thread/resume", target)
        goal = (await call("thread/goal/get", target))["goal"]
        if not goal or goal["status"] != "paused":
            raise ValueError("Pause the target thread's legacy Goal before handing it off")
        status = (await call("thread/read", dict(target, includeTurns=False)))["thread"]["status"]["type"]
        if status != "idle":
            raise ValueError("Wait until the target thread is idle before handing off its Goal")
        prompt = ("Continue the paused Goal below using this thread's history and current workspace. "
                  "Follow its existing constraints and completion criteria. Leave the legacy Goal paused.\n\n"
                  + goal["objective"])
        try:
            result = await call("turn/start", dict(target,
                                input=[{"type": "text", "text": prompt}]))
        except UpgradeInProgress:
            raise
        except AppServerDisconnected as error:
            raise RuntimeError("Goal handoff could not be confirmed. Check the target thread before retrying.") from error
        return {"thread_id": str(thread_id), "turn_id": result["turn"]["id"]}


async def deliver(thread_id, prompt, binary="codex", *, socket_path=None, receipt=None):
    completed = {}
    replies = {}

    def capture(method, params):
        if method == "turn/completed":
            turn = params["turn"]
            completed[turn["id"]] = turn
        elif method == "item/completed" and params["item"]["type"] == "agentMessage":
            replies[params["turnId"]] = params["item"]["text"]

    async def steer_active_turn(target, event_input):
        try:
            turns = (await call("thread/turns/list", dict(target, limit=1)))["data"]
        except RequestRejected:
            # Older servers can still use the idle delivery path.
            return False
        if not turns or turns[0]["status"] != "inProgress":
            return False
        if receipt:
            receipt.begin(None, steer=True)
        try:
            result = await call("turn/steer", dict(target, expectedTurnId=turns[0]["id"], input=event_input))
        except (RequestRejected, UpgradeInProgress) as error:
            if receipt:
                receipt.clear()
            if isinstance(error, UpgradeInProgress):
                raise
            return False
        if receipt:
            receipt.accept(result["turnId"])
        print(f"Event accepted by active turn {result['turnId']}", flush=True)
        return True

    async def wait_until_idle(target, *, allow_unloaded=False, event_input=None):
        waiting = False
        while True:
            thread = (await call("thread/read", dict(target, includeTurns=False)))["thread"]
            status = thread["status"]["type"]
            if status == "idle" or (allow_unloaded and status == "notLoaded"):
                return False
            if status != "active":
                raise RuntimeError("Cannot deliver event in thread state", status)
            if not waiting:
                if event_input is not None and await steer_active_turn(target, event_input):
                    return True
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
        steered = goal_handled == receipt.STEER
        if steered and turn_id:
            print(f"Event accepted by active turn {turn_id}", flush=True)
            return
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
            if steered:
                print(f"Event found in active-turn history {turn_id}", flush=True)
                return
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

    async with app_server(binary, socket_path, capture) as (call, read):
        target = {"threadId": str(thread_id)}
        saved = receipt.load() if receipt else None
        if saved:
            await reconcile(target, saved)
            return
        event_input = [{"type": "text", "text": prompt}]
        shared_input = event_input if socket_path else None
        if await wait_until_idle(target, allow_unloaded=True, event_input=shared_input):
            return
        await call("thread/resume", target)
        if await wait_until_idle(target, event_input=shared_input):
            return
        goal = (await call("thread/goal/get", target))["goal"]
        objective = goal["objective"] if goal and goal["status"] == "paused" else None
        if receipt:
            receipt.begin(objective)
        # Supply the event first so a newly activated goal already has its input.
        try:
            result = await call("turn/start", dict(target, input=event_input))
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
