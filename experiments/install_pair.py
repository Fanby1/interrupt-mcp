"""End-to-end install and teardown of two disposable per-user services."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from interrupt_v2 import rpc
from interrupt_v2.native import Native


async def exercise(home):
    async def cli(*args, code=0):
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-m", "interrupt_v2.cli", "--home", str(home), *args,
            stdout=asyncio.subprocess.PIPE)
        stdout, _ = await child.communicate()
        if child.returncode != code:
            raise RuntimeError(f"{args[0]} returned {child.returncode}")
        return json.loads(stdout)

    host = Native(home)
    try:
        result = await cli("enable", "full", "--codex", os.environ["LAB_CODEX"])
        assert result["route"] == "isolated"
        status = await cli("status", "--json")
        report = await cli("doctor", "--mode", "full")
        assert report["loaded_threads"] == 0 and not report["account_identifiable"]
        assert status["session"]["state"] == status["delivery"]["state"] == "ready"
        spec = {"receipt": 17}
        run = await rpc.call(home, "delivery", "run_start", job="demo", params=spec, request_id="one")
        async with asyncio.timeout(55):
            while True:
                result = await rpc.call(home, "delivery", "run_get", run_id=run["run_id"])
                if result["status"] == "completed":
                    break
                if result["status"] not in ("pending", "launching", "running"):
                    raise RuntimeError(result["status"])
                await asyncio.sleep(.25)
        assert (await cli("runs", "list"))["items"][0]["exit_code"] == 0
        assert (await cli("disable", "full"))["disabled"]
        assert not (home / "services.json").exists()
        assert (home / "control.sqlite").exists()
        print("PASS: service pair installed, managed task completed, data retained on disable")
    finally:
        for role in ("delivery", "session"):
            host.remove(role, persistent=True)


if sys.platform.startswith("linux") and subprocess.call(
        ["systemctl", "--user", "show-environment"], stdout=subprocess.DEVNULL) != 0:
    print("BLOCKED: no user systemd manager")
else:
    with tempfile.TemporaryDirectory(prefix="pair 试验 ", dir=Path.home()) as folder:
        asyncio.run(exercise(Path(folder).resolve()))
