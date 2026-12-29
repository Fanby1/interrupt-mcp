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
        if "LAB_PREVIOUS" in os.environ:
            from interrupt_v2.runner import save
            first = await cli("stage", os.environ["LAB_PREVIOUS"])
            save(home / "active.json", {"python": first["python"]})
        result = await cli("enable", "full", "--vscode", "--codex", os.environ["LAB_CODEX"])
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
        if "LAB_PREVIOUS" not in os.environ:
            from client_probe import probe
            await probe(home)
        if "LAB_WHEEL" in os.environ:
            await upgrade(home, cli)
        assert (await cli("disable", "full"))["disabled"]
        assert not (home / "services.json").exists()
        assert (home / "control.sqlite").exists()
        print("PASS: service pair installed, managed task completed, data retained on disable")
    finally:
        for role in ("delivery", "session"):
            host.remove(role, persistent=True)


async def fail_install(home, staged, original, process):
    """Inject one registration failure after the real candidate Session starts."""
    from unittest.mock import patch
    from interrupt_v2.releases import switch
    install = Native.install
    attempts = []

    def inject(host, role, argv, persistent=False):
        attempts.append((role, argv[0]))
        if role == "delivery" and argv[0] == staged["python"]:
            raise RuntimeError("injected registration error")
        return install(host, role, argv, persistent)

    with patch.object(Native, "install", inject):
        try:
            await switch(home, staged["release"])
        except RuntimeError as exc:
            assert str(exc) == "injected registration error"
        else:
            raise AssertionError("fault was not injected")
    assert len(attempts) == 4
    for service in ("session", "delivery"):
        info = await rpc.call(home, service, "health")
        assert info["python"] == original[service]["python"]
    assert info["gate"] == original["delivery"]["gate"]
    assert not (home / "switch.json").exists() and process.is_running()
    print("PASS: actual previous services recovered after candidate registration failure")


async def interrupt_switch(home, cli, staged, phase, original, worker, request, run):
    """Simulate an installer dying with a partially removed pair or committed replacement."""
    script = """
import asyncio, os, sys
from pathlib import Path
from interrupt_v2 import releases
home, release, phase = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
save = releases.save
def fault(path, data):
    save(path, data)
    if phase == "replacing" and path.name == "services.json" and data["installed"] == ["session"]:
        os._exit(73)
    if phase == "committed" and path.name == "switch.json" and data["phase"] == "committed":
        os._exit(73)
releases.save = fault
asyncio.run(releases.switch(home, release))
"""
    proc = await asyncio.create_subprocess_exec(sys.executable, "-I", "-c", script,
                                                str(home), staged["release"], phase)
    assert await proc.wait() == 73
    journal = home / "switch.json"
    tx = json.loads(journal.read_text(encoding="utf8"))
    assert tx["phase"] == phase and worker.is_running()
    if phase == "committed":
        try:
            await rpc.call(home, "delivery", "maintenance", mode="open")
        except RuntimeError as exc:
            assert "unfinished switch" in str(exc)
        else:
            raise AssertionError("unrelated caller reopened a committed switch")
        assert (await rpc.call(home, "delivery", "health"))["gate"] == "paused"
        # Lose the success response after reopening. A second recovery must
        # preserve the newly admitted request, not restore the old DB backup.
        script = """
import asyncio, os, sys
from pathlib import Path
from interrupt_v2 import releases
home = Path(sys.argv[1])
original = releases.call
async def fault(home, role, method, **params):
    result = await original(home, role, method, **params)
    if method == "maintenance" and result["gate"] == "open":
        os._exit(74)
    return result
releases.call = fault
asyncio.run(releases.switch(home, recover=True))
"""
        proc = await asyncio.create_subprocess_exec(sys.executable, "-I", "-c", script, str(home))
        assert await proc.wait() == 74 and journal.exists()
        after = dict(job="demo", params={"receipt": 92}, request_id="post-commit")
        accepted = await rpc.call(home, "delivery", "run_start", **after)
    restored = await cli("recover")
    if phase == "committed":
        assert await rpc.call(home, "delivery", "run_start", **after) == accepted
        async with asyncio.timeout(60):
            while True:
                job = await rpc.call(home, "delivery", "run_get", run_id=accepted["run_id"])
                if job["status"] == "completed":
                    break
                if job["status"] in ("failed", "launch_failed", "cancelled"):
                    raise RuntimeError(job["status"])
                await asyncio.sleep(.3)
        print("PASS: post-commit request retained across loss of gate response", flush=True)
    expected = staged["python"] if phase == "committed" else original["session"]["python"]
    assert restored["recovered"] == ("committed" if phase == "committed" else "previous")
    health = await cli("status")
    assert health["session"]["python"] == health["delivery"]["python"] == expected
    assert health["delivery"]["gate"] == original["delivery"]["gate"]
    assert health["session"]["backend"] == original["session"]["backend"]
    assert not journal.exists() and worker.is_running()
    assert await rpc.call(home, "delivery", "run_start", **request) == run
    print("PASS: recovered interrupted", phase, "switch with live worker and original request", flush=True)


async def upgrade(home, cli):
    from interrupt_v2.events import read
    import psutil

    staged = await cli("stage", os.environ["LAB_WHEEL"])
    worker = home / "long.py"
    worker.write_text("""
import os, json, sys, subprocess, time
from pathlib import Path
folder = Path(__file__).parent
(folder / "running").write_text(str(os.getpid()))
until = time.monotonic() + 480
while not (folder / "finish").exists():
    if time.monotonic() > until:
        sys.exit(2)
    time.sleep(.2)
subprocess.run([*json.loads(os.environ["INTERRUPT_PUBLISH"]), "done", "one"],
               input=json.dumps(os.getpid()).encode(), check=True)
""", encoding="utf8")
    (home / "jobs.json").write_text(json.dumps({"long": [sys.executable, str(worker)]}))
    spec = dict(job="long", params={}, request_id="long")
    original = await cli("status")
    run = await rpc.call(home, "delivery", "run_start", **spec)
    try:
        async with asyncio.timeout(45):
            while (await rpc.call(home, "delivery", "run_get", run_id=run["run_id"]))["status"] != "running":
                await asyncio.sleep(.25)
        pid = int((home / "running").read_text())
        process = psutil.Process(pid)
        assert not (await cli("disable", "full", code=2))["disabled"]
        if os.environ.get("LAB_FAIL_INSTALL"):
            await fail_install(home, staged, original, process)
        if os.environ.get("LAB_CRASH_SWITCH"):
            for phase in ("replacing", "committed"):
                await interrupt_switch(home, cli, staged, phase, original, process, spec, run)
            await cli("rollback")
        for action in (("upgrade", staged["release"]), ("rollback",)):
            result = await cli(*action)
            if "LAB_PREVIOUS" in os.environ:
                assert result["active"]["version"] != result["previous"]["version"]
                print("Verified release change", result["previous"]["version"], "to", result["active"]["version"])
            health = await cli("status")
            assert health["session"]["backend"] == original["session"]["backend"]
            assert result["active"]["python"] == health["delivery"]["python"] == health["session"]["python"]
            assert (home / result["backup"]).is_file()
            assert process.is_running()
            assert await rpc.call(home, "delivery", "run_start", **spec) == run
            if action[0] == "upgrade" and "LAB_PREVIOUS" in os.environ:
                from client_probe import probe
                await probe(home)
        assert health["delivery"]["python"] == original["delivery"]["python"]
    finally:
        (home / "finish").touch()
    async with asyncio.timeout(45):
        while (await rpc.call(home, "delivery", "run_get", run_id=run["run_id"]))["status"] != "completed":
            await asyncio.sleep(.25)
    assert read(home / "channels", run["channel_id"], 0, "done")["payload"] == pid
    print("PASS: release swap and rollback retained backend, live worker, request IDs and event")


if sys.platform.startswith("linux") and subprocess.call(
        ["systemctl", "--user", "show-environment"], stdout=subprocess.DEVNULL) != 0:
    print("BLOCKED: no user systemd manager")
else:
    with tempfile.TemporaryDirectory(prefix="pair 试验 ", dir=Path.home()) as folder:
        asyncio.run(exercise(Path(folder).resolve()))
