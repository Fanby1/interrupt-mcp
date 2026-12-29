"""One service owner per profile, released by the OS on process death."""
from contextlib import contextmanager
import os


@contextmanager
def owner(home, service):
    if service not in ("delivery", "session", "installer"):
        raise ValueError("invalid service")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        metadata = home.stat()
        if metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
            raise PermissionError("Full requires a private profile directory (0700)")
    with (home / (service + ".lock")).open("a+b") as handle:
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError(f"{service} lock unavailable") from exc
        yield
