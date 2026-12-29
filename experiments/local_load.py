"""Measure Local stdio latency and recovery from suspension of its own test MCP."""
import asyncio
import json
import math
import os
from pathlib import Path
import platform
import sys
import tempfile
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import psutil

from interrupt_v2.emitter import publish


def helpers(child):
    processes = child.children(recursive=True)
    for proc in processes:
        print("Local child:", proc.name(), flush=True)
        if os.name != "nt" or not Path(proc.exe()).samefile(Path(os.environ["SystemRoot"]) / "System32/conhost.exe"):
            raise AssertionError("unexpected Local subprocess")
    return set(processes)


async def measure(home):
    args = ["-I", "-m", "interrupt_v2.cli", "--home", str(home), "mcp", "--mode", "local"]
    server = StdioServerParameters(command=sys.executable, args=args, cwd=home)
    async with stdio_client(server) as streams, ClientSession(*streams) as client:
        await client.initialize()
        child, = [p for p in psutil.Process().children() if p.cmdline()[1:] == args]
        consoles = helpers(child)

        async def call(tool, **params):
            result = await client.call_tool(tool, params)
            assert not result.isError
            return result.structuredContent

        channel = (await call("channel_open"))["channel_id"]
        child.cpu_percent()
        await asyncio.sleep(3)
        idle = child.cpu_percent()
        memory = child.memory_info().rss
        samples = []
        after = 0

        def append(index):
            return publish(home / "channels", channel, "done", str(index), {"index": index})

        async def wait(cursor):
            return await call("event_wait", channel_id=channel, after=cursor, timeout=10)

        for i in range(50):
            pending = asyncio.create_task(wait(after))
            await asyncio.sleep(.05)
            seq = append(i)
            committed = time.perf_counter()
            result = await pending
            samples.append((time.perf_counter() - committed) * 1000)
            assert result["event"]["payload"] == {"index": i}
            assert result["next_after"] == seq == after + 1
            after = seq

        pending = asyncio.create_task(wait(after))
        await asyncio.sleep(.2)
        child.suspend()
        try:
            await asyncio.sleep(.3)
            assert append(50) == append(50) == after + 1
            assert append(51) == after + 2
            assert not pending.done()
        finally:
            resumed = time.perf_counter()
            child.resume()
        first = await pending
        recovery = (time.perf_counter() - resumed) * 1000
        second = await wait(first["next_after"])
        assert [first["next_after"], second["next_after"]] == [after + 1, after + 2]
        assert [first["event"]["payload"]["index"], second["event"]["payload"]["index"]] == [50, 51]
        empty = await call("event_wait", channel_id=channel, after=after + 2, timeout=.1)
        assert empty == {"status": "timeout", "next_after": after + 2}
        consoles.update(helpers(child))
    assert not child.is_running()
    if consoles:
        _, alive = psutil.wait_procs(list(consoles), timeout=5)
        assert not alive, "console outlived Local MCP"
    samples.sort()
    print(json.dumps(dict(os=platform.system(), mode="local", samples=len(samples), idle_cpu_pct=idle,
                          rss_mib=round(memory / 2**20, 2), resume_ms=round(recovery, 2),
                          p50_ms=round(samples[24], 2), p95_ms=round(samples[math.ceil(.95*len(samples))-1], 2),
                          events=after + 2, duplicate_events=0)))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="interrupt 本地 ") as folder:
        asyncio.run(measure(Path(folder).resolve()))
