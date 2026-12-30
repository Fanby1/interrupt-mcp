"""Linux, Xvfb: two isolated VS Code instances, distinct application settings."""
import asyncio
import json
import os
from pathlib import Path
import shlex
import signal
import tempfile

import psutil

from vscode_probe import environment


async def window(root, extension, name):
    root.mkdir()
    home, _, env = environment(root, extension)
    env.pop("INTERRUPT_V2_HOME")
    Path(env["CODEX_HOME"]).mkdir(mode=0o700)
    marker = root / "launch"
    launcher = root / ("cli-" + name)
    binary = root / "extensions" / extension.name / "bin/linux-x86_64/codex"
    launcher.write_text("#!/bin/sh\n" +
                        f'printf "%s\\n" "$*" >> {shlex.quote(str(marker))}\n' +
                        f'exec {shlex.quote(str(binary))} "$@"\n')
    launcher.chmod(0o700)
    settings = root / "data/User/settings.json"
    config = json.loads(settings.read_text())
    config["chatgpt.cliExecutable"] = str(launcher)
    if os.getenv("LAB_PATH_ROUTE"):
        import sysconfig
        from interrupt_v2.client import register_native
        (home / "services.json").unlink()
        env["XDG_STATE_HOME"] = str(root / "state")
        register_native(root / "state/interrupt-v2", launcher)
        env["PATH"] = sysconfig.get_path("scripts") + os.pathsep + env["PATH"]
        config["chatgpt.cliExecutable"] = "interrupt-codex"
    settings.write_text(json.dumps(config))
    workspace = root / "empty"
    (workspace / ".vscode").mkdir()
    (workspace / ".vscode/settings.json").write_text(json.dumps(
        {"chatgpt.cliExecutable": str(root / "nonexistent")}))
    test = root / "driver/test.js"
    test.write_text(test.read_text().replace("    await extension.activate();", """
    const value = vscode.workspace.getConfiguration('chatgpt').get('cliExecutable');
    require('fs').writeFileSync(require('path').join(__dirname, 'setting'), String(value));
    await extension.activate();"""))
    proc = await asyncio.create_subprocess_exec(
        "code", "--wait", "--new-window", "--disable-gpu", "--disable-workspace-trust",
        "--user-data-dir", str(root / "data"), "--extensions-dir", str(root / "extensions"),
        "--extensionDevelopmentPath=" + str(root / "driver"), "--extensionTestsPath=" + str(test),
        str(workspace), cwd=workspace, env=env, start_new_session=True)
    return proc, root, launcher, marker


async def run():
    extension = Path(os.environ["LAB_CODEX"]).resolve().parents[2]
    assert extension.name.startswith("openai.chatgpt-")
    with tempfile.TemporaryDirectory() as tmp:
        windows = []
        try:
            for name in ("one", "two"):
                windows.append(await window(Path(tmp) / name, extension, name))
            async with asyncio.timeout(60):
                for proc, root, launcher, marker in windows:
                    assert await proc.wait() == 0
                    assert (root / "driver/setting").read_text() == (
                        "interrupt-codex" if os.getenv("LAB_PATH_ROUTE") else str(launcher))
                    assert "app-server" in marker.read_text()
                    print(launcher.name, "selected and launched")
        finally:
            for proc, *_ in windows:
                if proc.returncode is None:
                    os.killpg(proc.pid, signal.SIGTERM)
                    await proc.wait()
            # The VS Code CLI can exit before its extension host and helpers.
            async with asyncio.timeout(20):
                while True:
                    for child in psutil.process_iter():
                        try:
                            if os.getpgid(child.pid) in {w[0].pid for w in windows} and child.status() != psutil.STATUS_ZOMBIE:
                                break
                        except (OSError, psutil.NoSuchProcess, psutil.AccessDenied):
                            pass
                    else:
                        break
                    await asyncio.sleep(.25)


if __name__ == "__main__":
    asyncio.run(run())
