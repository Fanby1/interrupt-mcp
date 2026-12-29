"""Exercise Linux desktop entry handoff and return on a disposable copy only."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import uuid


from interrupt_v2.desktop_route import change, plan


def run(root, source):
    path = root / "chatgpt.desktop"
    original = source.read_bytes()
    path.write_bytes(original)
    path.chmod(source.stat().st_mode & 0o777)
    output = root / "argv.json"
    wrapper = root / "candidate"
    script = "import json,sys; print(json.dumps(sys.argv[1:]))"
    wrapper.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, "-I", "-c", script])
                       + ' "$@" > ' + shlex.quote(str(output)) + "\n")
    wrapper.chmod(0o700)
    journal = root / "journal.json"
    journal.write_text(json.dumps(plan(path, wrapper)))
    record = json.loads(journal.read_text())
    change(record)
    change(record)
    subprocess.run(["desktop-file-validate", path], check=True)
    urls = ["codex://threads/" + str(uuid.uuid4()), "https://example.invalid/a%20b?q=1&b=2"]
    env = dict(HOME=str(root), PATH=os.environ["PATH"], XDG_DATA_HOME=str(root / "share"))
    subprocess.run(["gio", "launch", path, *urls], env=env, check=True, timeout=10)
    deadline = time.monotonic() + 5
    while not output.exists() or not output.read_bytes().endswith(b"\n"):
        if time.monotonic() > deadline:
            raise TimeoutError("Desktop dispatch")
        time.sleep(.05)
    assert json.loads(output.read_text()) == urls
    candidate = path.read_bytes()
    path.write_bytes(candidate + b"# external edit\n")
    try:
        change(record, rollback=True)
    except ValueError:
        assert path.read_bytes() == candidate + b"# external edit\n"
    else:
        raise AssertionError("unexpected rollback over external edits")
    path.write_bytes(candidate)
    for _ in range(2):
        change(json.loads(journal.read_text()), rollback=True)
    assert path.read_bytes() == original and path.stat().st_mode & 0o777 == record["mode"]
    print("PASS: GIO delivered both URLs, external edit blocked return, original bytes and mode restored")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder), Path.home() / ".local/share/applications/chatgpt.desktop")
