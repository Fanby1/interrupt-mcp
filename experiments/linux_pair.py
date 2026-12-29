"""Exercise the installed service pair without touching registered user units."""
import asyncio
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4

from interrupt_v2.rpc import call


async def exercise(home):
    prefix = "interrupt-lab-" + uuid4().hex
    ctl = ["systemctl", "--user"]
    units = []
    try:
        for name in ("session", "delivery"):
            unit = prefix + "-" + name
            args = ["--codex", os.environ["LAB_CODEX"]] if name == "session" else []
            subprocess.run(["systemd-run", "--user", "--quiet", "--collect", "--service-type=exec",
                            "--unit", unit, "--setenv=INTERRUPT_V2_HOME=" + str(home),
                            sys.executable, "-Im", "interrupt_v2.cli", name, *args], check=True)
            units.append(unit)
            async with asyncio.timeout(30):
                while not (home / (name + ".endpoint")).exists():
                    await asyncio.sleep(.1)
                while (await call(home, name, "health"))["state"] != "ready":
                    await asyncio.sleep(.1)
        print("Both services ready")
        subprocess.run([*ctl, "stop", units[0]], check=True)
        assert (await call(home, "delivery", "health"))["state"] == "ready"
        run = await call(home, "delivery", "run_start", request_id="demo", job="demo", params={"receipt": 42})
        async with asyncio.timeout(20):
            while True:
                result = await call(home, "delivery", "run_get", run_id=run["run_id"])
                if result["exit_code"] is not None:
                    assert result["exit_code"] == 0
                    break
                await asyncio.sleep(.2)
        print("PASS: Session stopped, Delivery launched and recovered the demo result")
    finally:
        for unit in reversed(units):
            subprocess.run([*ctl, "stop", unit], stderr=subprocess.DEVNULL)


with tempfile.TemporaryDirectory(dir=Path.home()) as folder:
    asyncio.run(exercise(Path(folder)))
