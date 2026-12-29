"""Exercise a real background turn requesting approval after the original client exits."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from websockets.asyncio.client import connect

from approval_probe import respond
from provider_probe import create, pair, publish, rpc, session


async def probe(home, work):
    async with await asyncio.start_server(respond, "127.0.0.1", 0) as server:
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
        args = ["-c", 'model_provider="fixture"', "-c", 'model="gpt-5.4"', "-c",
                'model_providers.fixture={name="fixture",wire_api="responses",base_url="' + url + '"}']
        profile = dict(id="fixture", url=url, generation="test")
        with patch("interrupt_v2.provider.prepare", return_value=(args, {}, profile)):
            async with pair(home, os.environ["LAB_CODEX"]) as info, asyncio.timeout(40):
                async with session.connection(info) as client:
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
                while (final := await status())["status"] == "tracking":
                    await asyncio.sleep(.3)
                assert final["status"] == "completed" and not final.get("action_required")
                assert final["turn_id"] == state["turn_id"]
                async with session.connection(info) as reader:
                    history = await reader.request("thread/read", threadId=tid, includeTurns=True)
                    turn, = history["thread"]["turns"]
                    assert turn["id"] == state["turn_id"]
                assert not (work / "approval-marker").exists()
                print("PASS: unattended approval visible, declined after reconnect, only one turn")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=Path.home()) as root, tempfile.TemporaryDirectory() as workspace:
        asyncio.run(probe(Path(root).resolve(), Path(workspace).resolve()))
