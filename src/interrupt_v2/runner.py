"""Per-run child monitor. No control database or Session access required."""
import json
import os
from pathlib import Path
import sys
import time
import uuid

import psutil

from .local import spawn


def save(path, data):
    tmp = path.with_suffix("." + uuid.uuid4().hex)
    with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf8") as file:
        json.dump(data, file, allow_nan=False)
        file.flush()
        os.fsync(file.fileno())
    os.replace(tmp, path)
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def main(directory):
    spec = json.loads((directory / "spec.json").read_text(encoding="utf8"))
    identity = dict(run_id=spec["run_id"], attempt=1)
    # Exclusive, never recycled. A crash after claiming leaves no automatic replay path.
    (directory / "claim").mkdir()
    save(directory / "intent.json", dict(identity, runner=os.getpid(),
                                         runner_birth=psutil.Process().create_time(), started=time.time()))
    try:
        proc = spawn(*spec["job"], spec["channel"], directory / "worker.log")
    except OSError as exc:
        save(directory / "result.json", dict(identity, status="launch_failed",
                                            error=type(exc).__name__, exit_code=None))
        return
    try:
        birth = psutil.Process(proc.pid).create_time()
    except psutil.Error:
        birth = None
    save(directory / "started.json", dict(identity, pid=proc.pid, birth=birth, started=time.time()))
    stopped = False
    while True:
        code = proc.poll()
        if code is not None:
            break
        if not stopped and (directory / "stop").exists():
            proc.terminate()
            stopped = True
        time.sleep(.1)
    status = "cancelled" if stopped else "completed" if code == 0 else "failed"
    save(directory / "result.json", dict(identity, exit_code=code, status=status, finished=time.time()))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
