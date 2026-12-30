"""One authenticated App Server connection per client. Never replay a frame."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

from websockets.asyncio.client import connect

from .rpc import call
from .owner import client_access

VSCODE_ARGS = ["-c", "features.code_mode_host=true", "-c", "features.windows_sandbox_service=true"]
LIMIT = 32 * 1024 * 1024


def launch(home, args):
    with client_access(home):
        return _launch(home, args)


def _launch(home, args):
    """Run the native TUI without putting its bearer token on the command line."""
    info = asyncio.run(call(home, "session", "interactive"))
    state = json.loads((home / "services.json").read_text(encoding="utf8"))
    if args:
        from uuid import UUID
        if len(args) != 2 or args[0] != "resume" or str(UUID(args[1])) != args[1]:
            raise ValueError("use connect or connect resume THREAD_ID")
    env = dict(os.environ, INTERRUPT_TUI_TOKEN=info["token"], CODEX_HOME=str(home / "codex"))
    command = [state["codex"], "--remote", info["url"], "--remote-auth-token-env",
               "INTERRUPT_TUI_TOKEN", *args]
    return subprocess.call(command, env=env)


def pump_input(loop, queue):
    # connect_read_pipe does not support arbitrary Windows stdio handles.
    # Use unbuffered reads so shutdown never blocks on a buffered reader lock.
    import io
    try:
        with io.BufferedReader(io.FileIO(0, "rb", closefd=False)) as stream:
            while True:
                line = stream.readline(LIMIT + 1)
                if len(line) > LIMIT or (line and not line.endswith(b"\n")):
                    raise ValueError("invalid App Server frame")
                asyncio.run_coroutine_threadsafe(queue.put(line), loop).result()
                if not line:
                    return
    except (ValueError, OSError) as exc:
        if not loop.is_closed():
            loop.call_soon_threadsafe(queue.put_nowait, exc)


async def bridge(home, *, vscode=False):
    with client_access(home):
        await _bridge(home, vscode)


async def _bridge(home, vscode):
    info = await call(home, "session", "interactive")
    if vscode and not info.get("vscode"):
        raise RuntimeError("Session requires enable full --vscode")
    async with connect(info["url"], proxy=None, max_size=LIMIT, close_timeout=2,
                       additional_headers={"Authorization": "Bearer " + info["token"]}) as ws:
        queue = asyncio.Queue(maxsize=8)
        threading.Thread(target=pump_input, args=(asyncio.get_running_loop(), queue), daemon=True).start()

        async def upstream():
            while True:
                line = await queue.get()
                if isinstance(line, Exception):
                    raise line
                if not line:
                    return
                await ws.send(line.decode("utf8").rstrip("\r\n"))

        async def downstream():
            async for raw in ws:
                # Preserve request IDs in both directions, including user approvals.
                message = raw.encode() if isinstance(raw, str) else raw
                if b"\n" in message:
                    message = json.dumps(json.loads(message)).encode()
                sys.stdout.buffer.write(message + b"\n")
                sys.stdout.buffer.flush()

        tasks = [asyncio.create_task(upstream()), asyncio.create_task(downstream())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def native_binary(path):
    if not path.is_absolute():
        raise ValueError("expected an absolute native Codex path")
    binary = path.resolve(strict=True)
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise ValueError("native Codex must be executable")
    if binary.stem.lower() in {"interrupt-codex", "interrupt-desktop-codex"}:
        raise ValueError("recursive Codex adapter")
    return binary


def register_native(home, path):
    """Pin the native executable used only when Full is unregistered."""
    from .owner import owner
    from .runner import save
    with owner(home, "installer"):
        binary = native_binary(path)
        if binary.is_relative_to(home / "codex"):
            raise ValueError("choose Codex outside the managed profile")
        config = {"codex": str(binary)}
        save(home / "vscode-native.json", config)
        return config


def adapter():
    """One host-local command. Never retry a failed Full launch as native."""
    from platformdirs import user_state_path
    if os.getenv("INTERRUPT_NATIVE_CHILD"):
        sys.exit("recursive Codex adapter")
    home = Path(os.environ.get("INTERRUPT_V2_HOME", user_state_path("interrupt-v2", appauthor=False)))
    if not home.is_absolute():
        sys.exit("expected an absolute INTERRUPT_V2_HOME")
    home = home.resolve()
    if not home.is_dir():
        sys.exit("configure interrupt vscode-native --codex PATH or enable full --vscode")
    args = sys.argv[1:]
    with client_access(home):
        manifest = home / "services.json"
        native = home / "vscode-native.json"
        if not os.path.lexists(manifest) and native.exists():
            if (home / "active-route.json").exists():
                sys.exit("active managed route without Full registration")
            binary = native_binary(Path(json.loads(native.read_text(encoding="utf8"))["codex"]))
            if binary.samefile(sys.argv[0]):
                sys.exit("recursive Codex adapter")
            if os.getenv("CODEX_HOME") and Path(os.environ["CODEX_HOME"]).resolve() == home / "codex":
                sys.exit("native Codex cannot use the managed profile")
            return subprocess.call([str(binary), *args], env=dict(os.environ, INTERRUPT_NATIVE_CHILD="1"))
        if args == VSCODE_ARGS + ["app-server", "--analytics-default-enabled"]:
            asyncio.run(_bridge(home, True))
        elif args in (["app-server"], ["app-server", "--analytics-default-enabled"]):
            asyncio.run(_bridge(home, False))
        elif args in (["--version"], ["-V"]):
            binary = native_binary(Path(json.loads(manifest.read_text(encoding="utf8"))["codex"]))
            if binary.samefile(sys.argv[0]):
                sys.exit("recursive Codex adapter")
            return subprocess.call([str(binary), *args])
        else:
            sys.exit("unsupported IDE launch arguments")
