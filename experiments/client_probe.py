"""Bridge two independent stdio clients into an installed v2 Session."""
import asyncio
from contextlib import asynccontextmanager
import json
import sys
import os
import sysconfig
from pathlib import Path


class Client:
    def __init__(self, child):
        self.child = child
        self.seq = 0

    async def send(self, message):
        self.child.stdin.write(json.dumps(message).encode() + b"\n")
        await self.child.stdin.drain()

    async def call(self, method, **params):
        self.seq += 1
        await self.send(dict(id=self.seq, method=method, params=params))
        while True:
            line = await self.child.stdout.readline()
            if not line:
                raise RuntimeError("bridge closed")
            msg = json.loads(line)
            if "method" in msg and "id" in msg:
                raise RuntimeError("unhandled interactive approval")
            if msg.get("id") == self.seq:
                if "error" in msg:
                    raise RuntimeError(method, msg["error"])
                return msg["result"]


@asynccontextmanager
async def bridge(home, ide=False, vscode=False):
    cmd = [sys.executable, "-I", "-m", "interrupt_v2.cli", "--home", str(home), "bridge"]
    if ide:
        binary = Path(sysconfig.get_path("scripts")) / ("interrupt-codex.exe" if os.name == "nt" else "interrupt-codex")
        flags = ["-c", "features.code_mode_host=true", "-c", "features.windows_sandbox_service=true"]
        cmd = [str(binary), *(flags if vscode else []), "app-server", "--analytics-default-enabled"]
    proc = await asyncio.create_subprocess_exec(
        *cmd, env=dict(os.environ, INTERRUPT_V2_HOME=str(home)),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=32 * 1024 * 1024)
    try:
        client = Client(proc)
        await client.call("initialize", clientInfo=dict(name="interrupt_test", version="2"),
                          capabilities=dict(experimentalApi=True))
        await client.send({"method": "initialized"})
        yield client
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 8)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise
        assert proc.returncode == 0


async def probe(home):
    async with asyncio.timeout(70), bridge(home) as first:
        thread = (await first.call("thread/start", ephemeral=True, cwd=str(home),
                                   sandbox="read-only"))["thread"]["id"]

        async def tool(client, name, **args):
            result = await client.call("mcpServer/tool/call", threadId=thread, server="interrupt",
                                       tool=name, arguments=args)
            if result.get("isError"):
                raise RuntimeError(result["content"])
            return result.get("structuredContent") or json.loads(result["content"][0]["text"])

        run = await tool(first, "run_start", job="demo", params={"receipt": 82}, request_id="bridge")
        async with bridge(home, ide=True, vscode=True) as second:
            from interrupt_v2.owner import owner
            try:
                with owner(home, "installer"):
                    raise AssertionError("installer entered with active clients")
            except RuntimeError as exc:
                assert "lock unavailable" in str(exc)
            assert thread in (await second.call("thread/loaded/list"))["data"]
            event = await tool(second, "event_wait", channel_id=run["channel_id"], timeout=20)
            assert event["event"]["payload"] == {"receipt": 82}
            assert (await tool(second, "run_get", run_id=run["run_id"]))["channel_id"] == run["channel_id"]
    from interrupt_v2.rpc import call
    async with asyncio.timeout(45):
        while (await call(home, "delivery", "run_get", run_id=run["run_id"]))["status"] != "completed":
            await asyncio.sleep(.25)
    print("PASS: independent stdio clients used real App Server, Full MCP, Delivery and worker")
