"""Linux isolated VS Code extension smoke test. Run under xvfb-run with LAB_CODEX."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import shutil
import sysconfig
import tempfile
from unittest.mock import patch

from interrupt_v2 import gateway
from interrupt_v2.runner import save
from provider_probe import pair, session
from approval_probe import respond


@asynccontextmanager
async def seeded_session(home, binary, workspace, methods):
    async with await asyncio.start_server(respond, "127.0.0.1", 0) as server:
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
        args = ["-c", 'model_provider="fixture"', "-c", 'model="gpt-5.4"', "-c",
                'model_providers.fixture={name="fixture",wire_api="responses",base_url="' + url + '"}']
        with patch("interrupt_v2.provider.prepare", return_value=(args, {}, None)):
            async with pair(home, binary) as info:
                async with session.connection(info) as client, asyncio.timeout(25):
                    start = await client.request("thread/start", cwd=str(workspace), sandbox="read-only",
                                                 approvalPolicy="never", ephemeral=False)
                    thread = start["thread"]["id"]
                    await client.request("turn/start", threadId=thread, input=[dict(type="text", text="warmup")])
                    while True:
                        msg = json.loads(await client.ws.recv())
                        if msg.get("method") == "turn/completed":
                            assert msg["params"]["turn"]["status"] == "completed"
                            break
                with observe_responses(methods, thread):
                    yield thread


def observe_responses(methods, thread):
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
                    method = pending.pop(msg["id"])
                    if method == "thread/list" and any(t["id"] == thread for t in msg["result"]["data"]):
                        methods.add("seeded_thread_visible")
                    if method == "thread/read" and msg["result"]["thread"]["id"] == thread:
                        methods.add("seeded_thread_read")
                    if method == "thread/resume" and msg["result"]["thread"]["id"] == thread:
                        methods.add("seeded_thread_resumed")
                    methods.add(method)

        await original(Trace(), back, owners)

    return patch.object(gateway, "relay", observe)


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
    async with seeded_session(home, os.environ["LAB_CODEX"], workspace, methods):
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
        assert result == 0 and {"seeded_thread_visible", "initialize", "thread/list", "config/read", "account/read"} <= methods
        print("PASS: installed VS Code extension initialized through v2")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=Path.home()) as folder:
        extension, = (Path.home() / ".vscode/extensions").glob("openai.chatgpt-*-linux-x64")
        asyncio.run(probe(Path(folder), extension))
