"""Run the packaged Session with no account, no model requests and no desktop."""
import asyncio
import os
from pathlib import Path
import tempfile

from interrupt_v2 import rpc, session


async def probe(home):
    task = asyncio.create_task(session.serve(home, os.environ["LAB_CODEX"]))
    try:
        async with asyncio.timeout(40):
            while not (home / "session.endpoint").exists():
                if task.done():
                    await task
                await asyncio.sleep(.1)
            info = await rpc.call(home, "session", "connect")
            async with session.connection(info) as first, session.connection(info) as second:
                thread = (await first.request("thread/start", ephemeral=True))["thread"]["id"]
                assert thread in (await second.request("thread/loaded/list"))["data"]
                assert not (await first.request("accountSession/list", refreshWorkspaceMetadata=False))["sessions"]
            if info["provider"]:
                identity = await session.Backend(home).verify(thread)
                assert identity[1].startswith("profile:") and identity[2] == thread
                print("PASS: native App Server verified selected provider and thread")
                return
            try:
                await session.Backend(home).verify(thread)
            except session.WrongTarget:
                print("PASS: authenticated shared visibility and unsigned account refusal")
            else:
                raise AssertionError("unverified binding")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


with tempfile.TemporaryDirectory(prefix="v2-session-") as folder:
    asyncio.run(probe(Path(folder)))

# A synthetic endpoint tests provider selection without credentials or model calls.
with tempfile.TemporaryDirectory(prefix="v2-provider-") as folder:
    from interrupt_v2 import provider
    selected = Path(folder) / "test.toml"
    selected.write_text("""
model_provider = "fixture"
model = "fixture"
[model_providers.fixture]
name = "fixture"
base_url = "https://provider.invalid/v1"
experimental_bearer_token = "fixture-only"
""", encoding="utf8")
    provider.configure(Path(folder), selected)
    asyncio.run(probe(Path(folder)))
