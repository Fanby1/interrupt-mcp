"""One service owner per profile, released by the OS on process death."""
from contextlib import contextmanager
import os


@contextmanager
def owner(home, service, *, recovering_routes=False):
    if service not in ("delivery", "session", "installer"):
        raise ValueError("invalid service")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        metadata = home.stat()
        if metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
            raise PermissionError("Full requires a private profile directory (0700)")
    with (home / (service + ".lock")).open("a+b") as handle:
        if os.name != "nt" and not handle.tell():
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
        if service == "installer" and not recovering_routes and (home / "offline.json").exists():
            raise RuntimeError("unfinished offline route transaction")
        if service == "installer" and not recovering_routes and (home / "active-route.json").exists():
            raise RuntimeError("active default route: return to legacy before replacing the candidate")
        yield


@contextmanager
def client_access(home):
    """Allow concurrent interactive clients, exclude the installer until disconnect."""
    with (home / "installer.lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                import pywintypes
                import win32file
                # Same byte as the installer's exclusive CRT lock, shared mode.
                try:
                    win32file.LockFileEx(msvcrt.get_osfhandle(handle.fileno()),
                                         1, 0, 1, pywintypes.OVERLAPPED())
                except pywintypes.error as exc:
                    raise OSError("shared lock unavailable") from exc
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("installer active, reconnect after maintenance") from exc
        if (home / "offline.json").exists():
            raise RuntimeError("unfinished offline route transaction")
        if (home / "switch.json").exists():
            raise RuntimeError("unfinished switch: run recover")
        yield
