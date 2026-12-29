"""Kill only the two installed services of a private, disposable profile."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import time

import psutil

from interrupt_v2 import lifecycle, rpc
from interrupt_v2.control import Control
from interrupt_v2.events import read
from interrupt_v2.native import Native


WORKER = """
import json, os, subprocess, time
from pathlib import Path
home = Path(__file__).parent
with (home / "started").open("x") as stream:
    stream.write(str(os.getpid()))
deadline = time.monotonic() + 180
while not (home / "publish").exists():
    if time.monotonic() > deadline:
        raise TimeoutError()
    time.sleep(.02)
subprocess.run([*json.loads(os.environ["INTERRUPT_PUBLISH"]), "offline", "only"],
               input=json.dumps(os.getpid()).encode(), check=True)
(home / "published").touch()
"""


async def restored(home, role, previous):
    async with asyncio.timeout(145):
        while True:
            try:
                current = await rpc.call(home, role, "health")
                if current["service_pid"] != previous and current["state"] == "ready":
                    print("Recovered", role, flush=True)
                    return current
            except (OSError, asyncio.IncompleteReadError):
                pass
            await asyncio.sleep(.3)


async def exercise(home):
    worker = home / "worker.py"
    worker.write_text(WORKER, encoding="utf8")
    (home / "jobs.json").write_text(json.dumps({"offline": [sys.executable, str(worker)]}), encoding="utf8")
    await lifecycle.install(home, os.environ["LAB_CODEX"])
    before = {}
    processes = {}
    for role in ("session", "delivery"):
        before[role] = await rpc.call(home, role, "health")
        process = psutil.Process(before[role]["service_pid"])
        args = process.cmdline()
        if args[1:7] != ["-I", "-m", "interrupt_v2.cli", "--home", str(home), role]:
            raise RuntimeError("refusing to stop a process outside the disposable profile")
        processes[role] = process
    backend = psutil.Process(before["session"]["pid"])
    if backend.ppid() != processes["session"].pid:
        raise RuntimeError("unexpected backend parent")
    store = Control(home)
    # Synthetic target never authorizes a real submission. Pause before publishing.
    target = store.bind("unrelated-backend", "fixture", "unrelated-thread")
    request = dict(job="offline", params={}, request_id="offline",
                   continuation=dict(target=target, after=0, name="offline"))
    run = await rpc.call(home, "delivery", "run_start", **request)
    async with asyncio.timeout(60):
        while (await rpc.call(home, "delivery", "run_get", run_id=run["run_id"]))["status"] != "running":
            await asyncio.sleep(.2)
        while not (home / "started").exists() or not (home / "started").read_text():
            await asyncio.sleep(.1)
    pid = int((home / "started").read_text())
    worker_process = psutil.Process(pid)
    await rpc.call(home, "delivery", "maintenance", mode="paused")
    endpoints = {role: (home / f"{role}.endpoint").read_bytes() for role in processes}
    started = time.monotonic()
    for process in processes.values():
        process.kill()
    await asyncio.gather(*(asyncio.to_thread(p.wait, timeout=5) for p in processes.values()))
    assert worker_process.is_running()
    (home / "publish").touch()
    async with asyncio.timeout(10):
        while not (home / "published").exists():
            await asyncio.sleep(.03)
    for role, previous in endpoints.items():
        assert (home / f"{role}.endpoint").read_bytes() == previous, "service already restarted before publish"
    assert not store.listing("deliveries")["items"]
    event = read(home / "channels", run["channel_id"], 0, "offline")
    assert event["payload"] == pid and event["seq"] == 1
    print("PASS: managed worker wrote a durable event while both services were down", flush=True)
    current, delivery = await asyncio.gather(*(restored(home, role, p.pid) for role, p in processes.items()))
    assert current["backend"] == before["session"]["backend"]
    assert not backend.is_running() or backend.status() == psutil.STATUS_ZOMBIE
    assert delivery["gate"] == "paused"
    assert await rpc.call(home, "delivery", "run_start", **request) == run
    watch = await rpc.call(home, "delivery", "watch_get", watch_id=run["watch_id"])
    assert watch["status"] == "queued" and watch["seq"] == 1
    result, = store.listing("deliveries")["items"]
    assert result["delivery_id"] == watch["delivery_id"] and not result["turn_id"]
    async with asyncio.timeout(30):
        while (await rpc.call(home, "delivery", "run_get", run_id=run["run_id"]))["status"] != "completed":
            await asyncio.sleep(.25)
    print(f"PASS: automatic pair recovery in {time.monotonic()-started:.2f}s, one queued event, same backend and run", flush=True)
    assert (await rpc.call(home, "delivery", "watch_cancel", watch_id=run["watch_id"]))["status"] == "cancelled"
    assert (await lifecycle.disable(home, None))["disabled"]


async def main():
    with tempfile.TemporaryDirectory(prefix="crash 试验 ", dir=Path.home()) as root:
        home = Path(root).resolve()
        try:
            await exercise(home)
        finally:
            (home / "publish").touch()
            host = Native(home)
            if (home / "services.json").exists():
                for role in ("delivery", "session"):
                    await asyncio.to_thread(host.remove, role, True)
                for path in (home / "runs").glob("*"):
                    if path.is_dir() and (os.name == "nt" or sys.platform == "darwin"):
                        await asyncio.to_thread(host.release, path.name)


if __name__ == "__main__":
    asyncio.run(main())
