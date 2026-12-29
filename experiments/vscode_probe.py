"""Linux isolated VS Code extension smoke test. Run under xvfb-run with LAB_CODEX."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import sysconfig
import tempfile
from unittest.mock import patch

from interrupt_v2 import gateway
from interrupt_v2.runner import save
from provider_probe import pair


async def probe(root, extension):
    home = root / "profile"
    home.mkdir(mode=0o700)
    data = root / "data"
    settings = data / "User"
    settings.mkdir(parents=True)
    extensions = root / "extensions"
    extensions.mkdir()
    shutil.copytree(extension, extensions / extension.name)
    executable = Path(sysconfig.get_path("scripts")) / "interrupt-codex"
    save(home / "services.json", {"vscode": True, "codex": os.environ["LAB_CODEX"]})
    save(settings / "settings.json", {
        "chatgpt.cliExecutable": str(executable), "chatgpt.openOnStartup": True,
        "extensions.autoUpdate": False, "extensions.autoCheckUpdates": False,
        "telemetry.telemetryLevel": "off", "update.mode": "none",
        "workbench.startupEditor": "none",
    })
    workspace = root / "empty"
    workspace.mkdir()
    driver = root / "driver"
    driver.mkdir()
    save(driver / "package.json", dict(name="probe", publisher="interrupt", version="1.0.0",
                                       engines={"vscode": "^1.95.0"}, main="./index.js"))
    (driver / "index.js").write_text("exports.activate = () => {};")
    test = driver / "test.js"
    test.write_text("""
const vscode = require('vscode');
exports.run = async () => {
    const extension = vscode.extensions.getExtension('openai.chatgpt');
    if (!extension) throw new Error('missing Codex extension');
    await extension.activate();
    await vscode.commands.executeCommand('chatgpt.openSidebar');
    await new Promise(resolve => setTimeout(resolve, 5000));
    await vscode.commands.executeCommand('chatgpt.newChat');
    await new Promise(resolve => setTimeout(resolve, 5000));
};
""")
    env = {key: os.environ[key] for key in ("PATH", "DISPLAY", "XAUTHORITY", "LANG", "USER")
           if key in os.environ}
    env.update(HOME=str(root), CODEX_HOME=str(home / "codex"), INTERRUPT_V2_HOME=str(home))
    methods = set()
    original = gateway.relay

    async def observe(front, back, owners):
        pending = {}

        class Trace:
            async def __aiter__(self):
                async for raw in front:
                    msg = json.loads(raw)
                    if "method" in msg and "id" in msg:
                        pending[msg["id"]] = msg["method"]
                    yield raw

            async def send(self, raw):
                await front.send(raw)
                msg = json.loads(raw)
                if "result" in msg and msg.get("id") in pending:
                    methods.add(pending.pop(msg["id"]))

        await original(Trace(), back, owners)

    with patch.object(gateway, "relay", observe):
        async with pair(home, os.environ["LAB_CODEX"]):
            proc = await asyncio.create_subprocess_exec(
                "code", "--wait", "--disable-gpu", "--disable-workspace-trust",
                "--user-data-dir", str(data), "--extensions-dir", str(extensions),
                "--extensionDevelopmentPath=" + str(driver), "--extensionTestsPath=" + str(test),
                str(workspace), cwd=workspace, env=env, start_new_session=True)
            try:
                async with asyncio.timeout(55):
                    result = await proc.wait()
            finally:
                if proc.returncode is None:
                    import signal
                    os.killpg(proc.pid, signal.SIGTERM)
                    await proc.wait()
            print("Methods:", sorted(methods))
            assert result == 0 and {"initialize", "thread/list", "config/read", "account/read"} <= methods
            print("PASS: installed VS Code extension initialized through v2")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=Path.home()) as folder:
        extension, = (Path.home() / ".vscode/extensions").glob("openai.chatgpt-*-linux-x64")
        asyncio.run(probe(Path(folder), extension))
