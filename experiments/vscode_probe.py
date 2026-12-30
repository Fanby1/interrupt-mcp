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
from provider_probe import pair, session, rpc
from approval_probe import respond
import thread_tools


@asynccontextmanager
async def seeded_session(home, binary, workspace, methods, *, pending=False):
    async with await asyncio.start_server(respond, "127.0.0.1", 0) as server:
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
        args = ["-c", 'model_provider="fixture"', "-c", 'model="gpt-5.4"', "-c",
                'model_providers.fixture={name="fixture",wire_api="responses",base_url="' + url + '"}']
        profile = dict(id="fixture", url=url, generation="test") if pending else None
        with patch("interrupt_v2.provider.prepare", return_value=(args, {}, profile)):
            async with pair(home, binary) as info:
                async with session.connection(info) as client, asyncio.timeout(25):
                    start = await client.request("thread/start", cwd=str(workspace), sandbox="read-only",
                                                 approvalPolicy="on-request" if pending else "never",
                                                 ephemeral=False)
                    thread = start["thread"]["id"]
                    await client.request("turn/start", threadId=thread, input=[dict(type="text", text="warmup")])
                    while True:
                        msg = json.loads(await client.ws.recv())
                        if msg.get("method") == "turn/completed":
                            assert msg["params"]["turn"]["status"] == "completed"
                            break
                async with background_turn(home, workspace, info, thread, pending, methods) as turn:
                    with observe_responses(methods, thread, turn):
                        yield thread


@asynccontextmanager
async def background_turn(home, workspace, info, thread, pending, methods):
    if not pending:
        yield None
        return
    watch = await thread_tools.subscribe(home, info, thread)
    marker = workspace / "approval-marker"

    async def status():
        return await rpc.call(home, "delivery", "watch_get", **watch)

    async with asyncio.timeout(25):
        while not (state := await status()).get("action_required"):
            assert state["status"] in ("waiting", "queued", "submitting", "tracking"), (state["status"], state.get("last_error"))
            await asyncio.sleep(.25)
    turn = state["turn_id"]
    assert turn and state["action_required"] == "waiting_on_approval" and not marker.exists()
    print("Background turn is waiting for approval", flush=True)
    try:
        yield turn
        if methods & {"terminal_started", "gui_declined"}:
            async with asyncio.timeout(15):
                while (await status())["status"] == "tracking":
                    await asyncio.sleep(.25)
    finally:
        # The GUI has exited. Cancel only this disposable turn, never answer on its behalf.
        async with asyncio.timeout(20), session.connection(info) as client:
            current = await status()
            assert current["turn_id"] == turn
            if current["status"] == "tracking":
                history = await client.request("thread/read", threadId=thread, includeTurns=True)
                if any(t["id"] == turn and t["status"] == "inProgress" for t in history["thread"]["turns"]):
                    await client.request("turn/interrupt", threadId=thread, turnId=turn)
            while (final := await status())["status"] == "tracking":
                await asyncio.sleep(.25)
            history = await client.request("thread/read", threadId=thread, includeTurns=True)
            await thread_tools.verify(client, thread, watch, final)
            first, last = history["thread"]["turns"]
            assert first["status"] == "completed" and last["id"] == turn
            assert not marker.exists() and not final.get("action_required")
            if "gui_declined" in methods:
                assert last["status"] == "completed" and final["status"] == "completed"
            else:
                assert last["status"] == "interrupted" and final["status"] == "turn_failed"
            print("Verified test turn", last["status"], "and absent marker", flush=True)


def observe_responses(methods, thread, turn):
    original = gateway.relay

    async def observe(front, back, owners):
        terminal = "terminal_started" in methods
        if terminal:
            if "terminal_connected" in methods:
                methods.add("ambiguous_connection")
            methods.add("terminal_connected")
        pending = {}
        approvals = {}

        class Trace:
            async def __aiter__(self):
                async for raw in front:
                    msg = json.loads(raw)
                    if "result" in msg and msg.get("id") in approvals:
                        kind = approvals.pop(msg["id"])
                        if not terminal and (
                            (kind == "item/permissions/requestApproval" and msg["result"].get("permissions") == {})
                            or (kind == "item/commandExecution/requestApproval" and msg["result"].get("decision") == "decline")
                        ):
                            methods.add("gui_declined")
                        if terminal and msg["result"].get("decision") == "cancel":
                            methods.add("terminal_cancel")
                    if "method" in msg and "id" in msg:
                        pending[msg["id"]] = msg["method"]
                        if terminal and msg["method"] == "turn/interrupt":
                            params = msg["params"]
                            if params["threadId"] == thread and params["turnId"] == turn:
                                methods.add("terminal_interrupt")
                    yield raw

            async def send(self, raw):
                await front.send(raw)
                msg = json.loads(raw)
                if turn and msg.get("method") in ("item/commandExecution/requestApproval", "item/permissions/requestApproval"):
                    params = msg["params"]
                    if params["threadId"] == thread and params["turnId"] == turn:
                        approvals[msg["id"]] = msg["method"]
                        methods.add("terminal_approval_forwarded" if terminal else "background_approval_forwarded")
                if "result" in msg and msg.get("id") in pending:
                    method = pending.pop(msg["id"])
                    if terminal:
                        if method == "thread/resume" and msg["result"]["thread"]["id"] == thread:
                            methods.add("terminal_resumed")
                        return
                    if method == "thread/list" and any(t["id"] == thread for t in msg["result"]["data"]):
                        methods.add("seeded_thread_visible")
                    if method == "thread/read" and msg["result"]["thread"]["id"] == thread:
                        methods.add("seeded_thread_read")
                    if method == "thread/resume" and msg["result"]["thread"]["id"] == thread:
                        methods.add("seeded_thread_resumed")
                    methods.add(method)

        try:
            await original(Trace(), back, owners)
        finally:
            if not terminal:
                methods.add("gui_disconnected")

    return patch.object(gateway, "relay", observe)


async def terminal_handoff(home, thread, methods, proc):
    from unattended_probe import decline_terminal
    assert "seeded_thread_visible" in methods and "seeded_thread_resumed" not in methods
    assert proc.returncode is None
    methods.add("terminal_started")
    async with asyncio.timeout(25):
        await decline_terminal(home, thread)
    assert proc.returncode is None and "gui_disconnected" not in methods
    assert "background_approval_forwarded" not in methods
    assert "terminal_resumed" in methods and "ambiguous_connection" not in methods
    assert "terminal_approval_forwarded" in methods
    assert {"terminal_interrupt", "terminal_cancel"} & methods, sorted(methods)


def environment(root, extension):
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
    if os.getenv("LAB_FULL_PATH_ROUTE"):
        env["PATH"] = str(executable.parent) + os.pathsep + env["PATH"]
        config = json.loads((settings / "settings.json").read_text())
        config["chatgpt.cliExecutable"] = "interrupt-codex"
        save(settings / "settings.json", config)
    return home, os.environ["LAB_CODEX"], env


async def probe(root, extension, pending, handoff):
    home, binary, env = environment(root, extension)
    workspace = root / "empty"
    data, extensions, driver = root / "data", root / "extensions", root / "driver"
    test = driver / "test.js"
    methods = set()
    async with seeded_session(home, binary, workspace, methods, pending=pending) as thread:
        proc = await asyncio.create_subprocess_exec(
            "code", "--wait", "--disable-gpu", "--disable-workspace-trust",
            "--user-data-dir", str(data), "--extensions-dir", str(extensions),
            "--extensionDevelopmentPath=" + str(driver), "--extensionTestsPath=" + str(test),
            str(workspace), cwd=workspace, env=env, start_new_session=True)
        try:
            async with asyncio.timeout(55):
                if handoff:
                    while "seeded_thread_visible" not in methods and proc.returncode is None:
                        await asyncio.sleep(.1)
                    await terminal_handoff(home, thread, methods, proc)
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
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--pending-approval", action="store_true")
    parser.add_argument("--terminal-handoff", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=Path.home()) as folder:
        extension, = (Path.home() / ".vscode/extensions").glob("openai.chatgpt-*-linux-x64")
        asyncio.run(probe(Path(folder), extension, args.pending_approval or args.terminal_handoff, args.terminal_handoff))
