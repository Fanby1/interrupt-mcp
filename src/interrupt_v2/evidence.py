"""Local terminal probe evidence. Informational only, never authorizes a submission."""
import hashlib
import json
from importlib.metadata import version
from pathlib import Path
import platform
import sys
import time

from .runner import save


def implementation():
    digest = hashlib.sha256()
    digest.update(platform.python_version().encode())
    for package in ("websockets", "mcp", "watchdog", "psutil"):
        digest.update(f"{package}={version(package)}".encode())
    for source in sorted(Path(__file__).parent.glob("*.py")):
        digest.update(source.name.encode())
        digest.update(hashlib.sha256(source.read_bytes()).digest())
    return digest.hexdigest()


def fingerprint(binary):
    with Path(binary).open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    return dict(codex=checksum, implementation=implementation(), platform=sys.platform,
                machine=platform.machine(), os_release=platform.release(), python=platform.python_version())


def begin(home, binary):
    # An interrupted or failed repeat must not retain a previous passing result.
    save(home / "terminal-probe.json", {"test": "pending"})
    return fingerprint(binary)


def record(home, before, binary):
    if before != fingerprint(binary):
        raise ValueError("terminal or installation changed during probe")
    save(home / "terminal-probe.json", dict(fingerprint=before, checked_at=time.time(),
                                            test="terminal-reconnect-cancel-v1"))


def report(home, services):
    path = home / "terminal-probe.json"
    if not path.exists():
        return {"state": "untested"}
    try:
        entry = json.loads(path.read_text(encoding="utf8"))
        if entry.get("test") == "pending":
            return {"state": "incomplete"}
        manifest = json.loads((home / "services.json").read_text(encoding="utf8"))
        if (entry["test"] != "terminal-reconnect-cancel-v1" or manifest.get("vscode")
                or not isinstance(entry["checked_at"], (float, int))):
            return {"state": "unmatched"}
        current = fingerprint(manifest["codex"])
        if current != entry["fingerprint"]:
            return {"state": "stale"}
        for role in ("session", "delivery"):
            health = services[role]
            if health.get("state") != "ready" or health.get("implementation") != current["implementation"]:
                return {"state": "unmatched"}
        if services["session"].get("codex_sha256") != current["codex"]:
            return {"state": "unmatched"}
        return {"state": "verified_in_isolation", "checked_at": entry["checked_at"],
                "reconnect": True, "approval_cancel": True, "model": "loopback_fixture"}
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return {"state": "unavailable"}
