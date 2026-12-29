"""Local client probe evidence. Informational only, never authorizes a submission."""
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


TESTS = {"terminal": "terminal-reconnect-cancel-v1", "desktop": "desktop-reconnect-deny-v1",
         "vscode": "vscode-reconnect-deny-v1"}


def extension_path():
    extension, = (Path.home() / ".vscode/extensions").glob("openai.chatgpt-*-linux-x64")
    return extension.resolve(strict=True)


def gui_files(client, binary, python):
    if sys.platform != "linux":
        raise ValueError("GUI evidence requires Linux")
    if client == "desktop":
        from .desktop import APP, BINARY
        if not Path(binary).samefile(BINARY):
            raise ValueError("Desktop requires bundled Codex")
        return [APP, APP.parent / "resources/app.asar", Path(python).with_name("interrupt-desktop-codex")]
    if client == "vscode":
        app = Path("/usr/share/code")
        return [app / "code", app / "resources/app/package.json", app / "resources/app/out/main.js",
                Path(python).with_name("interrupt-codex"), extension_path()]
    raise ValueError("unknown client")


def client_build(binary, client, python):
    build = fingerprint(binary)
    if client != "terminal":
        digest = hashlib.sha256()
        for root in gui_files(client, binary, python):
            for path in sorted(root.rglob("*")) if root.is_dir() else [root]:
                if path.is_dir():
                    continue
                if not path.is_file():
                    raise ValueError("invalid GUI component")
                digest.update(str(path).encode() + b"\0")
                with path.open("rb") as stream:
                    digest.update(hashlib.file_digest(stream, "sha256").digest())
        build["gui"] = digest.hexdigest()
    return build


def begin(home, binary, client="terminal"):
    # An interrupted or failed repeat must not retain a previous passing result.
    if client not in TESTS:
        raise ValueError("unknown client")
    save(home / f"{client}-probe.json", {"test": "pending"})
    return client_build(binary, client, sys.executable)


def record(home, before, binary, client="terminal"):
    if before != client_build(binary, client, sys.executable):
        raise ValueError("client or installation changed during probe")
    save(home / f"{client}-probe.json", dict(fingerprint=before, checked_at=time.time(), test=TESTS[client]))


def report(home, services, client="terminal"):
    path = home / f"{client}-probe.json"
    if not path.exists():
        return {"state": "untested"}
    try:
        entry = json.loads(path.read_text(encoding="utf8"))
        if entry.get("test") == "pending":
            return {"state": "incomplete"}
        manifest = json.loads((home / "services.json").read_text(encoding="utf8"))
        if (entry["test"] != TESTS[client] or bool(manifest.get("vscode")) != (client == "vscode")
                or (client != "terminal" and services["session"].get("vscode") is not (client == "vscode"))
                or not isinstance(entry["checked_at"], (float, int))):
            return {"state": "unmatched"}
        current = client_build(manifest["codex"], client, manifest.get("python"))
        if current != entry["fingerprint"]:
            return {"state": "stale"}
        for role in ("session", "delivery"):
            health = services[role]
            if health.get("state") != "ready" or health.get("implementation") != current["implementation"]:
                return {"state": "unmatched"}
        if services["session"].get("codex_sha256") != current["codex"]:
            return {"state": "unmatched"}
        outcome = {"approval_cancel": True} if client == "terminal" else {
            "approval_decline": True, "scope": "shared_app_server"}
        return {"state": "verified_in_isolation", "checked_at": entry["checked_at"],
                "reconnect": True, "model": "loopback_fixture", **outcome}
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return {"state": "unavailable"}
