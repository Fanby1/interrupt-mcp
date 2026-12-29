"""Manual opt-in provider probe, always using an isolated v2 profile."""
import argparse
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import secrets
import tempfile

from interrupt_v2 import provider, rpc, session, service
from interrupt_v2.emitter import publish
from interrupt_v2.events import create
from interrupt_v2.runs import ProcessHost


@asynccontextmanager
async def pair(home, binary):
    tasks = [asyncio.create_task(session.serve(home, binary)),
             asyncio.create_task(service.serve(home, session.Backend(home), ProcessHost()))]
    try:
        async with asyncio.timeout(40):
            for role in ("session", "delivery"):
                while not (home / (role + ".endpoint")).exists():
                    for task in tasks:
                        if task.done():
                            await task
                    await asyncio.sleep(.1)
        yield await rpc.call(home, "session", "connect")
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test(home, workspace, args):
    provider.configure(home, args.config)
    async with pair(home, args.codex) as info:
        async with session.connection(info) as client:
            await provider.identity(client, info)
            print("PASS: third-party provider matches the App Server default", flush=True)
            if not args.live:
                return
            result = await client.request("thread/start", cwd=str(workspace), sandbox="read-only",
                                          approvalPolicy="never", ephemeral=False,
                                          developerInstructions="Transport test. Never invoke tools. "
                                          "For a Worker event, reply with only the payload.receipt value.")
            thread = result["thread"]["id"]
            assert not result["thread"].get("turns")
            binding = await rpc.call(home, "delivery", "bind", thread_id=thread)
            channel = create(home / "channels")["channel_id"]
            watch = await rpc.call(home, "delivery", "watch_once", channel_id=channel, request_id="test",
                                   target=binding, after=0, name="receipt")
        receipt = secrets.token_hex(10)
        publish(home / "channels", channel, "receipt", "one", {"receipt": receipt})
        async with asyncio.timeout(120):
            previous = None
            while True:
                state = await rpc.call(home, "delivery", "watch_get", **watch)
                if previous != state["status"]:
                    previous = state["status"]
                    print("delivery", previous, state["last_error"], flush=True)
                if previous == "completed":
                    break
                if previous in ("blocked", "uncertain", "turn_failed"):
                    raise RuntimeError(previous)
                await asyncio.sleep(.5)
        async with session.connection(info) as reader:
            result = await reader.request("thread/read", threadId=thread, includeTurns=True)
            assert result["thread"]["id"] == thread
            turn, = result["thread"]["turns"]
            assert turn["id"] == state["turn_id"] and turn["status"] == "completed"
            assert any(item["type"] == "agentMessage" and receipt in item["text"] for item in turn["items"])
            print("PASS: isolated v2 bound a third-party thread and delivered exactly one matching turn")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--codex", required=True)
    parser.add_argument("--live", action="store_true", help="submit one real model request")
    with tempfile.TemporaryDirectory(dir=Path.home()) as folder, tempfile.TemporaryDirectory() as work:
        asyncio.run(test(Path(folder).resolve(), Path(work), parser.parse_args()))
