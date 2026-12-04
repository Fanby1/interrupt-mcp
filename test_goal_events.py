"""Probe goal transitions and delivery of a worker receipt in a disposable thread."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile

import interrupt


async def run(binary, workspace, initially_paused):
    proc = await asyncio.create_subprocess_exec(
        binary, "app-server", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=4 * 1024 * 1024)
    sequence = 0
    notifications = []

    async def send(message):
        proc.stdin.write((json.dumps(message) + "\n").encode())
        await proc.stdin.drain()

    async def read():
        line = await proc.stdout.readline()
        if not line:
            raise RuntimeError("App Server exited")
        message = json.loads(line)
        if "method" in message:
            notifications.append(message)
        return message

    async def request(method, params):
        nonlocal sequence
        sequence += 1
        await send({"id": sequence, "method": method, "params": params})
        while True:
            message = await read()
            if message.get("id") == sequence and "method" not in message:
                return message

    async def call(method, params):
        response = await request(method, params)
        if "error" in response:
            raise RuntimeError(method, response["error"])
        return response["result"]

    try:
        await call("initialize", {"clientInfo": {"name": "goal_event_test", "version": "1"},
                                  "capabilities": {"experimentalApi": True}})
        await send({"method": "initialized"})
        thread = await call("thread/start", {"cwd": workspace, "sandbox": "read-only",
                                             "approvalPolicy": "never"})
        target = {"threadId": thread["thread"]["id"]}
        objective = "本次测试只需在收到 demo.ready 事件后报告事件名和 payload.receipt。"
        await call("thread/goal/set", dict(target, objective=objective,
                                           status="paused" if initially_paused else "active", origin="user"))

        async def transition(status, origin):
            response = await request("thread/goal/set", dict(target, status=status, origin=origin))
            goal = (await call("thread/goal/get", target))["goal"]
            assert goal["objective"] == objective
            print(origin, status, response.get("error", "accepted"), "read back", goal["status"], flush=True)
            return goal["status"] == status and "error" not in response

        if not initially_paused:
            assert await transition("paused", "automatic")
        job = interrupt.start_job("demo")
        event = await interrupt.wait(job["channel"], 0, 10)
        assert event["name"] == "demo.ready"
        before_resume = len(notifications)
        assert await transition("active", "automatic")

        async def observe():
            while True:
                await read()

        try:
            await asyncio.wait_for(observe(), 3)
        except TimeoutError:
            pass
        for label, batch in [("Before resume", notifications[:before_resume]),
                             ("During/after resume", notifications[before_resume:])]:
            print(label, [n["method"] for n in batch if n["method"] in
                          ("turn/started", "turn/completed")], flush=True)
        prompt = interrupt.event_prompt(event)
        result = await call("turn/start", dict(target, input=[{"type": "text", "text": prompt}]))
        turn_id = result["turn"]["id"]
        while not any(n["method"] == "turn/completed" and n["params"]["turn"]["id"] == turn_id
                      for n in notifications):
            await read()
        replies = [n["params"]["item"]["text"] for n in notifications if n["method"] == "item/completed"
                   and n["params"].get("turnId") == turn_id and n["params"]["item"]["type"] == "agentMessage"]
        assert replies and event["name"] in replies[-1] and event["payload"]["receipt"] in replies[-1], replies
        print("PASS", replies[-1], flush=True)
    finally:
        proc.terminate()
        await proc.wait()


async def main():
    with tempfile.TemporaryDirectory() as workspace:
        interrupt.ROOT = Path(workspace) / "events"
        async with asyncio.timeout(120):
            await run(sys.argv[1], workspace, "--initially-paused" in sys.argv[2:])


if __name__ == "__main__":
    asyncio.run(main())
