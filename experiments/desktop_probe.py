"""Linux Desktop protocol experiment only. Deliberately excludes the Desktop IPC plugin."""
import asyncio
import os
from pathlib import Path
import signal
import sys
import tempfile

from vscode_probe import seeded_session


async def probe(root, require_resume):
    home = root / "profile"
    home.mkdir(mode=0o700)
    runtime = root / "runtime"
    runtime.mkdir(mode=0o700)
    binary = "/usr/lib/chatgpt/resources/codex"
    wrapper = root / "codex"
    wrapper.write_text(f"""#!/bin/sh
set -eu
test "$1" = -c && test "$2" = features.code_mode_host=true && test "$3" = app-server &&
test "$4" = --analytics-default-enabled || exit 2
if [ "$#" = 7 ] && [ "$5" = --print-startup-config ] && [ "$6" = --startup-client-info ]; then
    exec {binary} "$@"
fi
if [ "$#" = 6 ] && [ "$5" = -c ] &&
   [ "$6" = plugins.codex-app-tools@openai-bundled.mcp_servers.codex_app.enabled=true ]; then
    exec "{sys.executable}" -Im interrupt_v2.cli --home "{home}" bridge
fi
exit 2
""")
    wrapper.chmod(0o700)
    env = {key: os.environ[key] for key in ("PATH", "DISPLAY", "XAUTHORITY", "LANG", "USER")
           if key in os.environ}
    env.update(HOME=str(root), CODEX_HOME=str(home / "codex"), CODEX_CLI_PATH=str(wrapper),
               XDG_RUNTIME_DIR=str(runtime))
    methods = set()
    workspace = root / "empty"
    workspace.mkdir()
    required = {"seeded_thread_read", "seeded_thread_visible", "initialize", "thread/list", "account/read"}
    if require_resume:
        required.add("seeded_thread_resumed")
    async with seeded_session(home, binary, workspace, methods) as thread:
        proc = await asyncio.create_subprocess_exec(
            "/usr/lib/chatgpt/ChatGPT", "--disable-gpu", "--user-data-dir=" + str(root / "data"),
            "codex://threads/" + thread,
            cwd=root, env=env, start_new_session=True, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL)
        try:
            async with asyncio.timeout(25):
                while proc.returncode is None:
                    if required <= methods:
                        print("PASS: isolated Desktop read seeded thread metadata without Desktop IPC")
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
    parser.add_argument("--require-resume", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=Path.home()) as folder:
        asyncio.run(probe(Path(folder), args.require_resume))
