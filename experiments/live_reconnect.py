"""Manual one-turn probe of an existing shared backend. Not run on CI.

Only addresses a freshly created test thread. Does not infer or register a
binding, access authentication files, or change the original service.
"""
import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import secrets
import tempfile

from websockets.asyncio.client import unix_connect

from interrupt_v2.session import Client


@asynccontextmanager
async def connection(path):
    async with unix_connect(path, max_size=32 * 1024 * 1024) as ws:
        client = Client(ws)
        await client.request("initialize", clientInfo={"name": "interrupt_reconnect_lab", "version": "2"},
                             capabilities={"experimentalApi": True})
        await ws.send(json.dumps({"method": "initialized"}))
        yield client


async def probe(path):
    receipt = secrets.token_hex(10)
    with tempfile.TemporaryDirectory(prefix="interrupt-reconnect-") as workspace:
        async with connection(path) as first:
            result = await first.request("thread/start", cwd=workspace, approvalPolicy="never",
                                         sandbox="read-only", ephemeral=False)
            thread = result["thread"]["id"]
            if result["thread"].get("turns"):
                raise RuntimeError("not a fresh test thread")
        print("Created isolated thread and disconnected first client", flush=True)
        async with connection(path) as sender:
            state = (await sender.request("thread/read", threadId=thread, includeTurns=False))["thread"]
            if state["id"] != thread:
                raise RuntimeError("unexpected thread")
            if state["status"]["type"] == "notLoaded":
                await sender.request("thread/resume", threadId=thread)
            result = await sender.request("turn/start", threadId=thread, input=[dict(type="text",
                text="Transport test. Do not use tools or change any files. Reply only with " + receipt)])
            turn_id = result["turn"]["id"]
        print("Submitted one test turn and disconnected sender", flush=True)
        async with connection(path) as reader:
            while True:
                result = await reader.request("thread/read", threadId=thread, includeTurns=True)
                assert result["thread"]["id"] == thread
                turns = result["thread"]["turns"]
                if turns and turns[-1]["status"] != "inProgress":
                    assert len(turns) == 1 and turns[0]["id"] == turn_id
                    turn = turns[0]
                    if turn["status"] != "completed":
                        raise RuntimeError("turn ended: " + turn["status"])
                    assert any(item["type"] == "agentMessage" and receipt in item["text"]
                               for item in turn["items"])
                    break
                await asyncio.sleep(1)
            print("PASS: unique real turn and matching receipt on reconnected client", flush=True)
            await reader.request("thread/archive", threadId=thread)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--socket", required=True)
    asyncio.run(asyncio.wait_for(probe(parser.parse_args().socket), 150))
