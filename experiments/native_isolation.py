"""Isolated OS scheduler experiment. No login persistence or existing services."""
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from interrupt_v2.native import Native


def until(check):
    deadline = time.monotonic() + 55
    while not check():
        if time.monotonic() >= deadline:
            raise TimeoutError("native job deadline")
        time.sleep(.2)


def entry(role, home):
    if role == "worker":
        (home / "alive").touch()
        until((home / "continue").exists)
        (home / "done").write_text("completed")
        return
    if role == "delivery":
        Native(home).install("worker", command("worker", home))
    (home / role).touch()
    time.sleep(120)


def command(role, home):
    return [sys.executable, "-I", str(Path(__file__).resolve()), role, str(home)]


def probe(home):
    host = Native(home)
    installed = []
    try:
        for role in ("session", "delivery"):
            host.install(role, command(role, home))
            installed.append(role)
            until((home / role).exists)
        until((home / "alive").exists)
        while installed:
            host.remove(installed.pop())
        (home / "continue").touch()
        until(lambda: (home / "done").exists() and (home / "done").read_text() == "completed")
        print("PASS: native runner survived stopping both scheduled services")
    finally:
        for role in installed + ["worker"]:
            try:
                host.remove(role)
            except subprocess.CalledProcessError:
                if not sys.platform.startswith("linux"):
                    raise


if len(sys.argv) == 3:
    entry(sys.argv[1], Path(sys.argv[2]))
elif sys.platform.startswith("linux") and subprocess.call(
        ["systemctl", "--user", "show-environment"], stdout=subprocess.DEVNULL) != 0:
    print("BLOCKED: no user systemd manager on this runner")
else:
    with tempfile.TemporaryDirectory(prefix="native 试验 ", dir=Path.home()) as folder:
        probe(Path(folder).resolve())
