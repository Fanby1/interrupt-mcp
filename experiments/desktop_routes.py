"""Exercise Linux desktop entry handoff and return on a disposable copy only."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
import uuid


def plan(path, wrapper):
    data = path.read_bytes()
    lines = data.decode().splitlines(keepends=True)
    exec_lines = [i for i, line in enumerate(lines) if re.match(r"\s*Exec\s*=", line)]
    if not lines or lines[0] != "[Desktop Entry]\n" or len(exec_lines) != 1:
        raise ValueError("unknown Desktop entry")
    old = lines[exec_lines[0]]
    if not re.fullmatch(r'Exec=/usr/bin/env "CODEX_CLI_PATH=/[^"\n%]+/codex-desktop-shared" /usr/bin/chatgpt %U\n', old):
        raise ValueError("unknown Desktop launch")
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(wrapper)):
        raise ValueError("unsupported wrapper path")
    new = f"Exec={wrapper} %U\n"
    updated = data.replace(old.encode(), new.encode(), 1)
    return dict(old=old, new=new, before=hashlib.sha256(data).hexdigest(),
                after=hashlib.sha256(updated).hexdigest(), mode=path.stat().st_mode & 0o777)


def change(path, record, *, rollback=False):
    before, after, old, new = ("after", "before", "new", "old") if rollback else ("before", "after", "old", "new")
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o777 != record["mode"]:
        raise ValueError("unexpected Desktop entry")
    data = path.read_bytes()
    current = hashlib.sha256(data).hexdigest()
    if current == record[after]:
        return
    if current != record[before]:
        raise ValueError("Desktop entry changed")
    updated = data.replace(record[old].encode(), record[new].encode(), 1)
    if hashlib.sha256(updated).hexdigest() != record[after]:
        raise ValueError("invalid Desktop transaction")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(updated)
            os.fchmod(stream.fileno(), record["mode"])
            stream.flush()
            os.fsync(stream.fileno())
            if path.is_symlink() or path.read_bytes() != data:
                raise ValueError("concurrent edit")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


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
    change(path, record)
    change(path, record)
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
        change(path, record, rollback=True)
    except ValueError:
        assert path.read_bytes() == candidate + b"# external edit\n"
    else:
        raise AssertionError("unexpected rollback over external edits")
    path.write_bytes(candidate)
    for _ in range(2):
        change(path, json.loads(journal.read_text()), rollback=True)
    assert path.read_bytes() == original and path.stat().st_mode & 0o777 == record["mode"]
    print("PASS: GIO delivered both URLs, external edit blocked return, original bytes and mode restored")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder), Path.home() / ".local/share/applications/chatgpt.desktop")
