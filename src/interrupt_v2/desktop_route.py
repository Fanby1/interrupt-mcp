"""Known Linux Desktop entry only. Called under the offline installer lock."""
import hashlib
import os
from pathlib import Path
import re
import tempfile


def plan(path, wrapper):
    if path.is_symlink() or not path.is_file() or path.stat().st_uid != os.getuid() or path.stat().st_nlink != 1:
        raise ValueError("unexpected Desktop entry")
    data = path.read_bytes()
    lines = data.decode().splitlines(keepends=True)
    exec_lines = [i for i, line in enumerate(lines) if re.match(r"\s*Exec\s*=", line)]
    if not lines or lines[0] != "[Desktop Entry]\n" or len(exec_lines) != 1:
        raise ValueError("unknown Desktop entry")
    if any(line.startswith("[") or re.match(r"\s*(DBusActivatable|TryExec)\s*=", line) for line in lines[1:]):
        raise ValueError("unsupported Desktop activation")
    old = lines[exec_lines[0]]
    match = re.fullmatch(r'Exec=/usr/bin/env "CODEX_CLI_PATH=(/[^"\n%]+/codex-desktop-shared)" /usr/bin/chatgpt %U\n', old)
    if not match:
        raise ValueError("unknown Desktop launch")
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(wrapper)):
        raise ValueError("unsupported wrapper path")
    new = f"Exec={wrapper} %U\n"
    updated = data.replace(old.encode(), new.encode(), 1)
    return dict(path=str(path), adapter=match[1], old=old, new=new, before=hashlib.sha256(data).hexdigest(),
                after=hashlib.sha256(updated).hexdigest(), mode=path.stat().st_mode & 0o777)


def inspect(record):
    path = Path(record["path"])
    if path.is_symlink() or not path.is_file():
        raise ValueError("unexpected Desktop entry")
    metadata = path.stat()
    if metadata.st_uid != os.getuid() or metadata.st_nlink != 1 or metadata.st_mode & 0o7777 != record["mode"]:
        raise ValueError("unexpected Desktop metadata")
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest not in (record["before"], record["after"]):
        raise ValueError("Desktop entry changed")
    return data, digest


def change(record, *, rollback=False):
    path = Path(record["path"])
    before, after, old, new = ("after", "before", "new", "old") if rollback else ("before", "after", "old", "new")
    data, current = inspect(record)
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
            if inspect(record)[0] != data:
                raise ValueError("concurrent edit")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
