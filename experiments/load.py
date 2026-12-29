"""Bounded scheduler benchmark. No model account or service registration."""
import asyncio
import json
import math
from pathlib import Path
import platform
import tempfile
import time

import psutil

from interrupt_v2 import events
from interrupt_v2.control import Control
from interrupt_v2.dispatch import Dispatcher, Receipt
from interrupt_v2.emitter import publish


class Recorder:
    def __init__(self):
        self.hits = asyncio.Queue()
        self.sent = set()

    async def prepare(self, item):
        await self.hits.put((item["seq"], time.perf_counter()))
        return "start", None

    async def submit(self, item, expected):
        key = item["delivery_id"]
        if key in self.sent:
            raise AssertionError("duplicate submission")
        self.sent.add(key)
        return Receipt(key, "completed")


async def run(root):
    store = Control(root)
    proc = psutil.Process()
    initial = proc.memory_info().rss
    backend = Recorder()
    dispatch = Dispatcher(store, backend)
    target = store.bind("mock", "user", "thread")
    channels = [events.create(store.channels)["channel_id"] for _ in range(100)]
    with store.transaction() as db:
        for i in range(1000):
            store.register(db, channels[i % 100], target, 0, "event_" + str(i))
    start = time.perf_counter()
    task = asyncio.create_task(dispatch.run())
    try:
        async with asyncio.timeout(20):
            while dispatch.last_scan is None:
                await asyncio.sleep(.01)
        recovery = time.perf_counter() - start
        assert not proc.children() and not backend.sent
        assert store.inventory()["pending"]["watches"] == {"waiting": 1000}
        extra = proc.memory_info().rss - initial
        proc.cpu_percent()
        await asyncio.sleep(3)
        cpu = proc.cpu_percent()
        samples = []
        for i in range(50):
            # Synchronous publisher on the benchmark loop keeps the dispatch
            # timestamp strictly after publish returns.
            seq = publish(store.channels, channels[i], "event_" + str(i), str(i), {"i": i})
            committed = time.perf_counter()
            found, stamp = await asyncio.wait_for(backend.hits.get(), 8)
            assert found == seq
            samples.append((stamp - committed) * 1000)
        async with asyncio.timeout(10):
            while not store.inventory()["pending"]["deliveries"] == {}:
                await asyncio.sleep(.05)
        assert len(backend.sent) == 50 and backend.hits.empty()
        assert store.inventory()["pending"]["watches"] == {"waiting": 950}
        samples.sort()
        print(json.dumps(dict(os=platform.system(), watches=1000, channels=100,
                              extra_mib=round(extra / 2**20, 2), idle_cpu_pct=cpu,
                              startup_ms=round(recovery * 1000, 2), submissions=len(backend.sent),
                              p50_ms=round(samples[24], 2),
                              p95_ms=round(samples[math.ceil(len(samples)*.95)-1], 2),
                              degraded=dispatch.degraded)))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


with tempfile.TemporaryDirectory() as folder:
    asyncio.run(run(Path(folder)))
