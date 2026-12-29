"""Guest-only recovery exercise. Run through reboot_vm.py with a disposable disk."""
import asyncio
import json
import os
from pathlib import Path
import sys
import time

from interrupt_v2.control import Control
from interrupt_v2.dispatch import Dispatcher
from interrupt_v2.events import read
from interrupt_v2.runner import save
from interrupt_v2.runs import ProcessHost, Runs

WORKER = """
import json, os, subprocess, time
with open('/state/starts', 'a') as f:
    f.write('started\\n')
    f.flush()
    os.fsync(f.fileno())
subprocess.run([*json.loads(os.environ['INTERRUPT_PUBLISH']), 'checkpoint', 'one'],
               input=b'{"progress":42}', check=True)
time.sleep(180)
"""


def main():
    home = Path("/state")
    if not __debug__ or "interrupt_vm=1" not in Path("/proc/cmdline").read_text().split() or not home.is_mount():
        raise RuntimeError("requires a disposable guest")
    os.umask(0o077)
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    control = Control(home)
    jobs = Runs(control, ProcessHost())
    record = home / "before.json"
    if not record.exists():
        save(home / "jobs.json", {"held": [sys.executable, "-c", WORKER]})
        target = control.bind("fake", "fixture", "thread")
        request = dict(request_id="same", job="held", params={},
                       continuation=dict(target=target, after=0, name="checkpoint"))
        run = control.run_start(**request)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            jobs.reconcile()
            if jobs.get(run["run_id"])["status"] == "running" and read(control.channels, run["channel_id"], 0, None):
                break
            time.sleep(.1)
        else:
            raise TimeoutError("worker did not publish")
        assert control.watch_get(run["watch_id"])["status"] == "waiting"
        complete = control.run_start("finished", "demo", {"id": "saved"})
        jobs.reconcile()
        # Let the runner persist the result without another Delivery reconciliation.
        result = home / "runs" / complete["run_id"] / "result.json"
        deadline = time.monotonic() + 60
        while not result.exists():
            if time.monotonic() >= deadline:
                raise TimeoutError("runner result missing")
            time.sleep(.1)
        assert jobs.get(complete["run_id"])["status"] in ("launching", "running")
        assert json.loads(result.read_text())["status"] == "completed"
        save(record, dict(boot=boot, request=request, run=run, complete=complete))
        os.sync()
        print("INTERRUPT_VM_READY", flush=True)
        time.sleep(180)
        raise TimeoutError("expected guest shutdown")

    before = json.loads(record.read_text())
    assert before["boot"] != boot
    run = before["run"]
    assert control.run_start(**before["request"]) == run
    for _ in range(2):
        jobs.reconcile()
        state = jobs.get(run["run_id"])
        assert state["status"] == "unknown" and state["last_error"] in ("runner_missing", "runner_replaced"), state
        asyncio.run(Dispatcher(control, None).scan())
    complete = before["complete"]
    assert control.run_start("finished", "demo", {"id": "saved"}) == complete
    finished = jobs.get(complete["run_id"])
    assert finished["status"] == "completed" and finished["exit_code"] == 0
    assert read(control.channels, complete["channel_id"], 0, None)["payload"] == {"id": "saved"}
    assert read(control.channels, complete["channel_id"], 1, None) is None
    assert jobs.stop(run["run_id"], "stop") == {"status": "unknown"}
    assert not (home / "runs" / run["run_id"] / "stop").exists()
    assert (home / "starts").read_text().splitlines() == ["started"]
    event = read(control.channels, run["channel_id"], 0, None)
    assert event["seq"] == 1 and event["payload"] == {"progress": 42}
    assert read(control.channels, run["channel_id"], 1, None) is None
    watch = control.watch_get(run["watch_id"])
    delivery, = control.listing("deliveries")["items"]
    assert watch["status"] == "queued" and watch["delivery_id"] == delivery["delivery_id"]
    assert watch["seq"] == 1 and not delivery["turn_id"]
    print("INTERRUPT_VM_PASS", state["last_error"], finished["status"], "one_delivery", flush=True)


if __name__ == "__main__":
    main()
