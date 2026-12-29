"""Kill disposable services only, with their worker in a separate transient unit."""
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

from probe import until

prefix = "interrupt-lab-" + uuid.uuid4().hex
session, delivery, worker = [prefix + "-" + role for role in ("session", "delivery", "worker")]
ctl = ["systemctl", "--user"]
launch = ["systemd-run", "--user", "--collect", "--quiet", "--service-type=exec"]
with tempfile.TemporaryDirectory(prefix="lab 空 ") as directory:
    root = Path(directory)
    try:
        subprocess.run([*launch, "--unit", session, "/usr/bin/sleep", "60"], check=True)
        subprocess.run([*launch, "--unit", delivery, sys.executable, "-c",
                        "import sys,subprocess,time; subprocess.run(sys.argv[1:],check=True);time.sleep(60)",
                        *launch, "--unit", worker, "--working-directory", directory,
                        sys.executable, str(Path(__file__).with_name("probe.py")), "worker"], check=True)
        until((root / "ready").exists)
        for unit in (session, delivery):
            subprocess.run([*ctl, "kill", "--signal=SIGKILL", unit], check=True)
            until(lambda: subprocess.call([*ctl, "is-active", "--quiet", unit]) != 0)
        subprocess.run([*ctl, "is-active", "--quiet", worker], check=True)
        (root / "continue").touch()
        until(lambda: (root / "done").exists() and (root / "done").read_text() == "42")
        print("PASS: independent transient worker wrote result after both services died")
    finally:
        subprocess.run([*ctl, "stop", session, delivery, worker], stderr=subprocess.DEVNULL)
