"""Prepare a verified shared Codex update without stopping the current service."""
import argparse
import asyncio
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import tempfile

from websockets.asyncio.client import unix_connect
from websockets.exceptions import WebSocketException

from shared_probe import verify
from shared_router import backend_path, gate_path

LIBRARY = Path.home() / ".local/lib/interrupt-mcp"
DESKTOP_BINARY = Path("/usr/lib/chatgpt/resources/codex")
COMPANIONS = (
    "codex-code-mode-host", "codex-exec-server", "codex-linux-sandbox",
    "codex-package.json", "codex-resources", "codex-path", "rg",
)


def version(binary):
    output = subprocess.check_output([binary, "--version"], text=True, timeout=10).strip()
    match = re.fullmatch(r"codex-cli (\d+)\.(\d+)\.(\d+)(?:-(alpha|beta|rc)\.([\d.]+))?", output)
    if not match:
        raise ValueError(f"Unrecognized Codex version from {binary}: {output}")
    major, minor, patch, level, build = match.groups()
    return (int(major), int(minor), int(patch), {"alpha": 0, "beta": 1, "rc": 2, None: 3}[level],
            tuple(int(part) for part in build.split(".")) if build else ())


def installed_sources():
    home = Path.home()
    architecture = {"x86_64": "x86_64", "aarch64": "aarch64"}.get(platform.machine())
    desktop = Path(os.environ.get("INTERRUPT_DESKTOP_CODEX_BINARY", DESKTOP_BINARY))
    roots = [home / ".vscode/extensions", home / ".vscode-insiders/extensions",
             home / ".vscode-server/extensions", home / ".vscode-server-insiders/extensions"]
    if os.environ.get("VSCODE_AGENT_FOLDER"):
        roots.append(Path(os.environ["VSCODE_AGENT_FOLDER"]) / "extensions")
    candidates = [desktop]
    if architecture:
        for root in roots:
            candidates.extend(root.glob(f"openai.chatgpt-*/bin/linux-{architecture}/codex"))
    return sorted({path.resolve() for path in candidates if path.is_file() and os.access(path, os.X_OK)})


@contextmanager
def update_lock(library, *, blocking):
    with (library / "update.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
        else:
            yield True


def fingerprint(paths):
    result = []
    for path in paths:
        try:
            info = path.stat()
            result.append([str(path), info.st_ino, info.st_size, info.st_mtime_ns])
        except FileNotFoundError:
            continue
    for relative in ("bin/codex-shared", "bin/codex-desktop-shared", "shared_probe.py"):
        path = Path(__file__).resolve().parent / relative
        result.append([relative, path.stat().st_mtime_ns])
    return result


def stage(library, candidate):
    release = Path(tempfile.mkdtemp(prefix="release-", dir=library))
    executable = release / "codex"
    try:
        source = candidate.resolve()
        subprocess.run(["cp", "--reflink=auto", "--", source, executable], check=True)
        executable.chmod(0o700)
        for name in COMPANIONS:
            path = source.with_name(name)
            if path.exists():
                subprocess.run(["cp", "-RL", "--reflink=auto", "--", path, release / name], check=True)
        asyncio.run(verify(executable))
        queued = library / "codex-next"
        old_release = queued.resolve().parent if queued.is_symlink() else None
        link = release / "next"
        link.symlink_to(executable)
        link.replace(queued)
    except BaseException:
        shutil.rmtree(release)
        raise
    if old_release and old_release.parent == library and old_release.name.startswith("release-"):
        shutil.rmtree(old_release, ignore_errors=True)


def check(library):
    active = library / "codex"
    queued = library / "codex-next"
    checked = library / "update-checked.json"
    sources = installed_sources()
    manifests = [path.parents[2] / "package.json" for path in sources if len(path.parents) > 2]
    desktop = Path(os.environ.get("INTERRUPT_DESKTOP_CODEX_BINARY", DESKTOP_BINARY))
    manifests.extend(desktop.with_name(name) for name in ("app.asar", "linux-package-metadata.json"))
    companions = [source.with_name(name) for source in sources for name in COMPANIONS]
    client_state = fingerprint([*sources, *manifests, *companions])
    def backend_state():
        backends = [active, queued]
        hosts = [path.resolve().with_name("codex-code-mode-host") for path in backends]
        return fingerprint([*backends, *hosts])

    current = backend_state() + client_state
    if checked.exists() and json.loads(checked.read_text()) == current:
        print("Installed clients and shared backend unchanged")
        return
    active_version = version(active)
    queued_version = version(queued) if queued.is_file() else active_version
    active_has_helper = active.resolve().with_name("codex-code-mode-host").is_file()
    available = []
    for candidate in sources:
        try:
            candidate_version = version(candidate)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"Skipping {candidate}: {error}", flush=True)
            continue
        missing_bundle = (candidate_version == active_version and not active_has_helper and not queued.is_file()
                          and candidate.with_name("codex-code-mode-host").is_file())
        if candidate_version > max(active_version, queued_version) or missing_bundle:
            available.append((candidate_version, candidate))
    for _, candidate in sorted(available, reverse=True):
        try:
            stage(library, candidate)
        except Exception as error:
            print(f"Candidate failed compatibility verification: {candidate}: {error}", flush=True)
            continue
        print(f"Verified with VS Code and desktop adapters; queued for a shared service restart: {candidate}",
              flush=True)
        break
    else:
        asyncio.run(verify(queued if queued.is_file() else active))
        print("Selected shared backend passed VS Code and desktop adapter checks", flush=True)
    pending_report = checked.with_suffix(".tmp")
    pending_report.write_text(json.dumps(backend_state() + client_state) + "\n")
    pending_report.replace(checked)


def activate(library):
    active = library / "codex"
    queued = library / "codex-next"
    previous = library / "codex-previous"
    if not queued.is_file():
        return
    # The queued file is already verified and points to a complete release directory.
    obsolete = previous.resolve().parent if previous.is_symlink() else None
    backup = library / ".codex-previous.tmp"
    backup.unlink(missing_ok=True)
    if active.is_file():
        if active.is_symlink():
            backup.symlink_to(active.resolve())
        else:
            os.link(active, backup)
        backup.replace(previous)
    queued.replace(active)
    if obsolete and obsolete.parent == library and obsolete.name.startswith("release-"):
        shutil.rmtree(obsolete, ignore_errors=True)
    print(f"Activated verified shared Codex: {active.resolve()}", flush=True)


def service_processes(unit):
    output = subprocess.check_output(["systemctl", "--user", "show", unit, "-p", "ActiveState",
                                      "-p", "MainPID", "-p", "ControlGroup"], text=True, timeout=5)
    properties = dict(line.split("=", 1) for line in output.splitlines())
    pid = properties.get("MainPID")
    group = properties.get("ControlGroup")
    if properties.get("ActiveState") != "active" or not group or pid in (None, "0"):
        return None, set()
    cgroup = Path("/sys/fs/cgroup", group.lstrip("/"))
    processes = {process for file in cgroup.rglob("cgroup.procs") for process in file.read_text().split()}
    return pid, processes


def service_process_if_idle(unit):
    pid, processes = service_processes(unit)
    if pid not in processes:
        return None
    # The legacy server keeps its own Code Mode host alive after a turn ends.
    # Both executables can still be running after VS Code unlinks their install.
    binary = process_executable(pid)
    if binary is None or binary.name != "codex":
        return None
    host = binary.with_name("codex-code-mode-host")
    return pid if all(process_executable(child) == host for child in processes - {pid}) else None


def process_executable(pid):
    try:
        return Path(os.readlink(f"/proc/{pid}/exe").removesuffix(" (deleted)"))
    except FileNotFoundError:
        return None


def process_args(pid):
    try:
        command = Path(f"/proc/{pid}/cmdline").read_bytes()
    except FileNotFoundError:
        return []
    return command.decode(errors="surrogateescape").rstrip("\0").split("\0") if command else []


def managed_process(unit, socket_path):
    pid, processes = service_processes(unit)
    if pid not in processes:
        return None
    root = Path(__file__).resolve().parent
    supervisor = process_args(pid)
    if supervisor[1:3] != [str(root / "shared_router.py"), str(socket_path)]:
        return None
    private = "unix://" + str(backend_path(socket_path))
    commands = {child: args for child in processes - {pid} if (args := process_args(child))}
    backend = {child for child, args in commands.items() if args[-3:] == ["app-server", "--listen", private]}
    if len(backend) != 1:
        raise RuntimeError("Managed App Server is still starting")
    backend_executable = Path(os.readlink(f"/proc/{next(iter(backend))}/exe"))
    helpers = {backend_executable.with_name("codex-code-mode-host"),
               Path("/usr/lib/chatgpt/resources/cua_node/bin/node_repl")}
    for child, args in commands.items():
        if child in backend:
            continue
        if args[1:] == [str(root / "interrupt.py"), "serve"]:
            continue
        try:
            executable = Path(os.readlink(f"/proc/{child}/exe"))
        except FileNotFoundError:
            if not process_args(child):
                continue
            raise
        if executable not in helpers:
            raise RuntimeError("Shared service still contains background work")
    return pid


async def drain_threads(probe):
    sequence = 0

    async def call(method, params):
        nonlocal sequence
        sequence += 1
        await probe.send(json.dumps({"id": sequence, "method": method, "params": params}))
        while (reply := json.loads(await probe.recv())).get("id") != sequence:
            pass
        if "error" in reply:
            raise RuntimeError(method, reply["error"])
        return reply["result"]

    await call("initialize", {"clientInfo": {"name": "interrupt_upgrade", "version": "1"},
                              "capabilities": {"experimentalApi": True}})
    await probe.send('{"method":"initialized"}')
    page = {"limit": 100}
    while True:
        loaded = await call("thread/loaded/list", page)
        for thread_id in loaded["data"]:
            target = {"threadId": thread_id}
            thread = (await call("thread/read", dict(target, includeTurns=False)))["thread"]
            if thread["status"]["type"] not in ("idle", "notLoaded"):
                return False
            if not thread.get("ephemeral"):
                goal = (await call("thread/goal/get", target))["goal"]
                if goal and goal["status"] == "active":
                    return False
        if not loaded.get("nextCursor"):
            return True
        page["cursor"] = loaded["nextCursor"]


async def restart_drained(library, socket_path, unit, pid):
    with gate_path(socket_path).open("a") as gate:
        try:
            fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Shared App Server has requests in flight; leaving the update queued")
            return
        async with asyncio.timeout(10), unix_connect(str(backend_path(socket_path))) as probe:
            if not await drain_threads(probe):
                print("Shared App Server has active work; leaving the update queued")
                return
        if (library / "codex-next").is_file() and managed_process(unit, socket_path) == pid:
            process = await asyncio.create_subprocess_exec("systemctl", "--user", "restart", unit)
            if await process.wait():
                raise RuntimeError("Could not restart the drained shared service")
            print("Restarted the drained shared service to apply the verified update")


def socket_connections(socket_path):
    address = str(socket_path.resolve())
    count = 0
    for row in Path("/proc/net/unix").read_text().splitlines()[1:]:
        fields = row.split(maxsplit=7)
        if len(fields) == 8 and fields[5] != "01" and fields[7] == address:
            count += 1
    return count


async def restart_idle(library, socket_path, unit="interrupt-mcp-shared.service"):
    queued = library / "codex-next"
    if not queued.is_file():
        return
    if backend_path(socket_path).exists():
        managed = managed_process(unit, socket_path)
        if managed is not None:
            await restart_drained(library, socket_path, unit, managed)
            return
    pid = service_process_if_idle(unit)
    if pid is None or socket_connections(socket_path):
        print("Shared service has clients or other processes; leaving the update queued")
        return
    original = socket_path.stat()
    if not stat.S_ISSOCK(original.st_mode):
        return
    gated = False
    try:
        async with asyncio.timeout(5), unix_connect(str(socket_path)) as probe:
            await probe.send(json.dumps({"id": 1, "method": "initialize", "params": {
                "clientInfo": {"name": "interrupt_idle_check", "version": "1"}}}))
            while json.loads(await probe.recv()).get("id") != 1:
                pass
            await probe.send('{"method":"initialized"}')
            if socket_connections(socket_path) != 1 or not os.path.samestat(original, socket_path.stat()):
                return
            # Filesystem permissions prevent new clients from racing the final idle checks.
            socket_path.chmod(0)
            gated = True
            await probe.send('{"id":2,"method":"thread/loaded/list","params":{"limit":1}}')
            while (reply := json.loads(await probe.recv())).get("id") != 2:
                pass
            if reply.get("result", {}).get("data") != []:
                print("Shared App Server still has loaded threads; leaving the update queued")
                return
            if socket_connections(socket_path) != 1 or service_process_if_idle(unit) != pid:
                return
        await asyncio.sleep(0.05)
        if (queued.is_file() and os.path.samestat(original, socket_path.stat())
                and not socket_connections(socket_path) and service_process_if_idle(unit) == pid):
            process = await asyncio.create_subprocess_exec("systemctl", "--user", "restart", unit)
            if await process.wait():
                raise RuntimeError("Could not restart the idle shared service")
            print("Restarted the idle shared service to apply the verified update")
    finally:
        if gated and socket_path.exists() and os.path.samestat(original, socket_path.stat()):
            socket_path.chmod(stat.S_IMODE(original.st_mode))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("register", "check", "activate", "verify"))
    parser.add_argument("binary", type=Path, nargs="?")
    parser.add_argument("--restart-idle", action="store_true")
    args = parser.parse_args()
    if args.restart_idle and args.command != "check":
        parser.error("--restart-idle is only valid for check")
    if args.command == "verify":
        asyncio.run(verify((args.binary or LIBRARY / "codex").resolve()))
        print("The bundled Code Mode host started; both adapters delivered events and read the other client's receipt")
    elif args.command == "register":
        if not args.binary:
            parser.error("register requires a Codex executable")
        with update_lock(LIBRARY, blocking=True):
            stage(LIBRARY, args.binary)
        print("Verified the release and queued it for the next shared service start")
    else:
        if args.binary:
            parser.error("A binary path is only valid for register or verify")
        checking = args.command == "check"
        with update_lock(LIBRARY, blocking=checking) as locked:
            if locked:
                action = check if checking else activate
                action(LIBRARY)
            else:
                print("Update verification in progress; starting with the current shared backend")
        if args.restart_idle and (LIBRARY / "codex-next").is_file():
            path = Path(os.environ["XDG_RUNTIME_DIR"], "interrupt-mcp", "app.sock")
            try:
                asyncio.run(restart_idle(LIBRARY, path))
            except (OSError, TimeoutError, RuntimeError, WebSocketException, subprocess.SubprocessError) as error:
                print(f"Could not safely restart the shared service: {error}", flush=True)


if __name__ == "__main__":
    main()
