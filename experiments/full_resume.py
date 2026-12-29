"""Pause and resume an isolated native Full service pair, without model requests."""
import asyncio
from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import platform
import tempfile
import time

import psutil

from interrupt_v2 import lifecycle, rpc
from interrupt_v2.control import Control
from interrupt_v2.events import create, read
from interrupt_v2.emitter import publish


async def measure(home):
    store = Control(home)
    target = store.bind("unrelated-backend", "fixture", "unrelated-thread")
    channel = create(home / "channels")["channel_id"]

    async def call(method, **kwargs):
        return await rpc.call(home, "delivery", method, **kwargs)

    async def register(key, after, name):
        return await call("watch_once", request_id=key, channel_id=channel,
                          target=target, after=after, name=name)

    async def queued(watch, seq):
        async with asyncio.timeout(40):
            while (state := await call("watch_get", **watch))["status"] == "waiting":
                await asyncio.sleep(.01)
        assert state["status"] == "queued" and state["seq"] == seq and not state["turn_id"]
        return state["delivery_id"]

    def send(index, name="sample"):
        return publish(home / "channels", channel, name, str(index), {"index": index})

    processes = {}
    for role in ("session", "delivery"):
        health = await rpc.call(home, role, "health")
        process = psutil.Process(health["service_pid"])
        if process.cmdline()[1:7] != ["-I", "-m", "interrupt_v2.cli", "--home", str(home), role]:
            raise RuntimeError("unexpected service process")
        processes[role] = process
    watches = [await register(str(i), i, "sample") for i in range(50)]
    first = await register("first", 50, None)
    overlap = await register("overlap", 50, "first")
    second = await register("second", 50, "second")
    await call("maintenance", mode="paused")
    for proc in processes.values():
        proc.cpu_percent()
    await asyncio.sleep(3)
    metrics = {role: dict(cpu_pct=proc.cpu_percent(), rss_mib=round(proc.memory_info().rss / 2**20, 2))
               for role, proc in processes.items()}
    samples = []
    deliveries = set()
    for i, watch in enumerate(watches, 1):
        assert send(i) == i
        committed = time.perf_counter()
        deliveries.add(await queued(watch, i))
        samples.append((time.perf_counter() - committed) * 1000)
    assert len(deliveries) == 50
    with ExitStack() as stack:
        for proc in processes.values():
            proc.suspend()
            stack.callback(proc.resume)
        await asyncio.sleep(.3)
        assert send(51, "first") == send(51, "first") == 51
        assert send(52, "second") == 52
        await asyncio.sleep(.3)
        resumed = time.perf_counter()
    one = await queued(first, 51)
    assert await queued(overlap, 51) == one
    two = await queued(second, 52)
    elapsed = (time.perf_counter() - resumed) * 1000
    assert one != two and not ({one, two} & deliveries)
    assert not read(home / "channels", channel, 52, None)
    rows = store.listing("deliveries")["items"]
    assert [row["seq"] for row in rows] == list(range(52, 0, -1))
    assert all(row["status"] == "queued" and not row["turn_id"] for row in rows)
    for role, proc in processes.items():
        health = await rpc.call(home, role, "health")
        assert proc.is_running() and health["service_pid"] == proc.pid
    health = await call("health")
    assert health["gate"] == "paused" and health["oldest_pending_at"]
    oldest = time.time() - health["oldest_pending_at"]
    for watch in [first, overlap, second, *watches]:
        assert (await call("watch_cancel", **watch))["status"] == "cancelled"
        if watch == first:
            assert await queued(overlap, 51) == one
    assert (await call("health"))["idle"]
    samples.sort()
    print(json.dumps(dict(os=platform.system(), services=metrics, samples=len(samples),
                          p50_ms=round(samples[24], 2), p95_ms=round(samples[math.ceil(.95*len(samples))-1], 2),
                          oldest_seconds=round(oldest, 2), resume_ms=round(elapsed, 2),
                          watches=53, queued=52, duplicate_deliveries=0)), flush=True)


async def main():
    if not __debug__:
        raise RuntimeError("assertions required")
    with tempfile.TemporaryDirectory(prefix="Full 恢复 ", dir=Path.home()) as directory:
        home = Path(directory).resolve()
        await lifecycle.install(home, os.environ["LAB_CODEX"])
        try:
            await measure(home)
        finally:
            assert (await lifecycle.disable(home, "paused"))["disabled"]


if __name__ == "__main__":
    asyncio.run(main())
