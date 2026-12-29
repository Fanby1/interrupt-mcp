"""Exercise a real background turn requesting approval after the original client exits."""
import argparse
import asyncio
from contextlib import chdir
import json
import os
from pathlib import Path
import re
import tempfile
from unittest.mock import patch

from websockets.asyncio.client import connect

from approval_probe import respond
from provider_probe import create, pair, publish, rpc, session


async def decline(home, tid, state):
    approvals = 0
    access = await rpc.call(home, "session", "interactive")
    async with connect(access["url"], proxy=None, max_size=32*1024*1024,
                       additional_headers={"Authorization": "Bearer " + access["token"]}) as ws:
        await session.Client(ws).request("initialize", clientInfo=dict(name="rejoin", version="1"),
                                         capabilities=dict(experimentalApi=True))
        await ws.send(json.dumps({"method": "initialized"}))
        await ws.send(json.dumps(dict(id=2, method="thread/resume", params=dict(threadId=tid))))
        async for raw in ws:
            msg = json.loads(raw)
            method = msg.get("method")
            assert "error" not in msg
            if method and "id" in msg:
                approvals += 1
                assert method == "item/commandExecution/requestApproval"
                assert msg["params"]["turnId"] == state["turn_id"]
                await ws.send(json.dumps(dict(id=msg["id"], result={"decision": "decline"})))
            if method == "turn/completed":
                assert msg["params"]["turn"]["id"] == state["turn_id"]
                break
    assert approvals == 1


async def start_terminal(home, info, work):
    from tui_probe import terminal
    from interrupt_v2.runner import save
    save(home / "services.json", {"codex": str(Path(os.environ["LAB_CODEX"]).resolve())})
    async with terminal(home) as (child, _), session.connection(info) as client:
        while not (threads := (await client.request("thread/loaded/list"))["data"]):
            await asyncio.sleep(.25)
        print("Terminal created thread", flush=True)
        tid, = threads
        thread = (await client.request("thread/read", threadId=tid, includeTurns=False))["thread"]
        assert Path(thread["cwd"]).resolve() == work
        await asyncio.sleep(2)
        child.send("warmup")
        await asyncio.sleep(.3)
        child.send("\r")
        while True:
            try:
                result = await client.request("thread/read", threadId=tid, includeTurns=True)
                turns = result["thread"]["turns"]
                if turns and turns[0]["status"] == "completed":
                    print("Terminal warmup completed", flush=True)
                    return tid
            except session.ProtocolError:
                pass
            await asyncio.sleep(.3)


async def decline_terminal(home, tid):
    from tui_probe import terminal
    async with terminal(home, "resume", tid) as (child, screen):
        while True:
            text = re.sub(r"\x1b\[[0-9;?<>]*[a-zA-Z~]", "", "".join(screen))
            normalized = "".join(text.lower().split())
            if "approval-marker" in normalized and "esctocancel" in normalized:
                print("Terminal displayed pending approval", flush=True)
                break
            await asyncio.sleep(.25)
        child.send("\x1b")
        await asyncio.sleep(1)


async def probe(home, work, tui=False):
    async with await asyncio.start_server(respond, "127.0.0.1", 0) as server:
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
        model = "gpt-6" if tui else "gpt-5.4"
        args = ["-c", 'model_provider="fixture"', "-c", f'model="{model}"', "-c",
                'model_providers.fixture={name="fixture",wire_api="responses",base_url="' + url + '"}']
        profile = dict(id="fixture", url=url, generation="test")
        with patch("interrupt_v2.provider.prepare", return_value=(args, {}, profile)):
            async with pair(home, os.environ["LAB_CODEX"]) as info, asyncio.timeout(65):
                async with session.connection(info) as client:
                    if tui:
                        tid = await start_terminal(home, info, work)
                    else:
                        start = await client.request("thread/start", cwd=str(work), sandbox="read-only",
                                                     approvalPolicy="on-request", ephemeral=False)
                        tid = start["thread"]["id"]
                    target = await rpc.call(home, "delivery", "bind", thread_id=tid)
                    channel = create(home / "channels")["channel_id"]
                    watch = await rpc.call(home, "delivery", "watch_once", channel_id=channel,
                                           request_id="test", target=target, after=0, name="test")
                publish(home / "channels", channel, "test", "one", {})
                async def status():
                    return await rpc.call(home, "delivery", "watch_get", **watch)

                while not (state := await status()).get("action_required"):
                    assert state["status"] in ("waiting", "queued", "submitting", "tracking")
                    await asyncio.sleep(.3)
                assert state["status"] == "tracking" and state["action_required"] == "waiting_on_approval"
                assert state["turn_id"] and not state["last_error"]
                health = await rpc.call(home, "delivery", "health")
                assert health["action_required"] == {"waiting_on_approval": 1}
                assert not (work / "approval-marker").exists()
                if tui:
                    print("Reconnecting terminal for approval", flush=True)
                    await decline_terminal(home, tid)
                else:
                    await decline(home, tid, state)
                while (final := await status())["status"] == "tracking":
                    await asyncio.sleep(.3)
                print("Final delivery:", final["status"], flush=True)
                assert final["status"] == ("turn_failed" if tui else "completed")
                assert not final.get("action_required")
                assert final["turn_id"] == state["turn_id"]
                async with session.connection(info) as reader:
                    history = await reader.request("thread/read", threadId=tid, includeTurns=True)
                    turns = history["thread"]["turns"]
                    assert len(turns) == (2 if tui else 1)
                    turn = turns[-1]
                    assert turn["id"] == state["turn_id"]
                    if tui:
                        assert turn["status"] == "interrupted"
                assert not (work / "approval-marker").exists()
                print("PASS: unattended approval visible, declined after reconnect, only one background turn")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--tui", action="store_true")
    parser.add_argument("--record-home", type=Path, help="record an isolated terminal pass for doctor")
    args = parser.parse_args()
    if args.record_home and (not args.tui or not __debug__):
        parser.error("recording requires --tui with Python assertions enabled")
    os.environ["LAB_CODEX"] = str(Path(os.environ["LAB_CODEX"]).resolve(strict=True))
    if args.record_home:
        from interrupt_v2 import evidence
        args.record_home = args.record_home.resolve()
        args.record_home.mkdir(mode=0o700, parents=True, exist_ok=True)
        before = evidence.begin(args.record_home, os.environ["LAB_CODEX"])
    with tempfile.TemporaryDirectory(dir=Path.home()) as root, tempfile.TemporaryDirectory() as workspace:
        with chdir(workspace):
            asyncio.run(probe(Path(root).resolve(), Path(workspace).resolve(), args.tui))
    if args.record_home:
        evidence.record(args.record_home, before, os.environ["LAB_CODEX"])
