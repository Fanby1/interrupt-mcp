"""Linux Desktop protocol experiment only. Deliberately excludes the Desktop IPC plugin."""
import asyncio
import os
from pathlib import Path
import signal
import sys
import tempfile

from vscode_probe import seeded_session, terminal_handoff
from interrupt_v2.runner import save


def environment(root):
    home = root / "profile"
    home.mkdir(mode=0o700)
    runtime = root / "runtime"
    runtime.mkdir(mode=0o700)
    binary = "/usr/lib/chatgpt/resources/codex"
    env = {key: os.environ[key] for key in ("PATH", "DISPLAY", "XAUTHORITY", "LANG", "USER")
           if key in os.environ}
    env.update(HOME=str(root),
               XDG_RUNTIME_DIR=str(runtime))
    save(home / "services.json", {"codex": binary, "python": sys.executable})
    return home, binary, env


async def probe(root, require_resume, pending, handoff):
    home, binary, env = environment(root)
    methods = set()
    workspace = root / "empty"
    workspace.mkdir()
    required = {"seeded_thread_read", "seeded_thread_visible", "initialize", "thread/list", "account/read"}
    if require_resume:
        required.add("seeded_thread_resumed")
        if pending:
            required.add("background_approval_forwarded")
    async with seeded_session(home, binary, workspace, methods, pending=pending) as thread:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-Im", "interrupt_v2.cli", "--home", str(home), "desktop", thread,
            cwd=root, env=env, start_new_session=True, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL)
        try:
            async with asyncio.timeout(25):
                while proc.returncode is None:
                    if required <= methods:
                        print("PASS: isolated Desktop read seeded thread metadata without Desktop IPC")
                        if handoff:
                            await terminal_handoff(home, thread, methods, proc)
                        return
                    await asyncio.sleep(.25)
                raise RuntimeError("Desktop exited")
        finally:
            print("Successful calls:", sorted(methods))
            if proc.returncode is None:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    await asyncio.wait_for(proc.wait(), 5)
                except TimeoutError:
                    os.killpg(proc.pid, signal.SIGKILL)
                    await proc.wait()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--require-resume", action="store_true")
    mode.add_argument("--terminal-handoff", action="store_true")
    parser.add_argument("--pending-approval", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=Path.home()) as folder:
        asyncio.run(probe(Path(folder), args.require_resume, args.pending_approval or args.terminal_handoff,
                          args.terminal_handoff))
