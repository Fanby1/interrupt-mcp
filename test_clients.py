"""Exercise the installed client's MCP tool path without a model or GUI."""
import asyncio
import json
from pathlib import Path
import sys


async def smoke(binary):
    proc = await asyncio.create_subprocess_exec(binary, "app-server", stdin=asyncio.subprocess.PIPE,
                                                stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL, limit=4 * 1024 * 1024)
    seq = 0

    async def send(message):
        proc.stdin.write((json.dumps(message) + "\n").encode())
        await proc.stdin.drain()

    async def request(method, params):
        nonlocal seq
        seq += 1
        await send({"id": seq, "method": method, "params": params})
        async with asyncio.timeout(55):
            while line := await proc.stdout.readline():
                message = json.loads(line)
                if message.get("id") == seq and "method" not in message:
                    if "error" in message:
                        raise RuntimeError(method, message["error"])
                    return message["result"]
            raise RuntimeError("Client closed its connection")

    try:
        await request("initialize", {"clientInfo": {"name": "interrupt_smoke", "version": "1"},
                                     "capabilities": {"experimentalApi": True}})
        await send({"method": "initialized"})
        thread = await request("thread/start", {"cwd": str(Path(__file__).resolve().parent),
                                                "ephemeral": True})

        async def tool(name, args):
            result = await request("mcpServer/tool/call", {"threadId": thread["thread"]["id"],
                                   "server": "interrupt", "tool": name, "arguments": args})
            if result.get("isError"):
                raise RuntimeError(result)
            return json.loads(result["content"][0]["text"])

        job = await tool("start_process", {"job": "demo"})
        args = {"channel": job["channel"], "timeout_seconds": 8}
        event = await tool("wait_for_event", args)
        assert event["name"] == "demo.ready" and len(event["payload"]["receipt"]) == 16, event
        assert event == await tool("wait_for_event", args)
        empty = await tool("wait_for_event", dict(args, after=event["id"], timeout_seconds=1))
        assert empty["status"] == "timeout", empty
        print(binary, "PASS", event)
    finally:
        proc.terminate()
        await proc.wait()


if __name__ == "__main__":
    asyncio.run(smoke(sys.argv[1]))
