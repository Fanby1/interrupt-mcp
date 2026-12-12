"""Verify a Codex release through both IDE bridges with an isolated local model."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
from threading import Thread

from websockets.asyncio.client import unix_connect
from transport_limits import message_limit

ROOT = Path(__file__).resolve().parent
IDE_ARGS = ("-c", "features.code_mode_host=true", "-c", "features.windows_sandbox_service=true",
            "app-server", "--analytics-default-enabled")
DESKTOP_ARGS = ("-c", "features.code_mode_host=true", "app-server", "--analytics-default-enabled", "-c",
                "plugins.codex-app-tools@openai-bundled.mcp_servers.codex_app.enabled=true")


class Client:
    def __init__(self, proc):
        self.proc = proc
        self.sequence = 0

    @classmethod
    async def connect(cls, desktop=False, env=None):
        adapter, args = ("codex-desktop-shared", DESKTOP_ARGS) if desktop else ("codex-shared", IDE_ARGS)
        proc = await asyncio.create_subprocess_exec(
            ROOT / "bin" / adapter, *args, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, limit=message_limit())
        client = cls(proc)
        try:
            await client.call("initialize", {"clientInfo": {"name": "interrupt_shared_probe", "version": "1"},
                                             "capabilities": {"experimentalApi": True}})
            await client.send({"method": "initialized"})
        except BaseException:
            await client.close()
            raise
        return client

    async def send(self, message):
        self.proc.stdin.write((json.dumps(message) + "\n").encode())
        await self.proc.stdin.drain()

    async def read(self):
        line = await self.proc.stdout.readline()
        if not line:
            raise RuntimeError("App Server client disconnected")
        return json.loads(line)

    async def call(self, method, params):
        self.sequence += 1
        await self.send({"id": self.sequence, "method": method, "params": params})
        while True:
            message = await self.read()
            if message.get("id") == self.sequence and "method" not in message:
                if "error" in message:
                    raise RuntimeError(method, message["error"])
                return message["result"]

    async def close(self):
        self.proc.stdin.close()
        try:
            await asyncio.wait_for(self.proc.wait(), 3)
        except TimeoutError:
            self.proc.kill()
            await self.proc.wait()


class LocalModel(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        request = self.rfile.read(int(self.headers["Content-Length"])).decode()
        receipts = re.findall(r'receipt.{0,24}?([a-f0-9]{16})', request)
        text = f"demo.ready {receipts[-1]}" if receipts else "READY"
        item = {"id": "message_probe", "type": "message", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}]}
        response = {"id": "response_probe", "object": "response", "status": "completed", "output": [item],
                    "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15,
                              "input_tokens_details": {"cached_tokens": 0},
                              "output_tokens_details": {"reasoning_tokens": 0}}}
        events = (
            ("response.created", {"response": dict(response, status="in_progress", output=[])}),
            ("response.output_item.added", {"output_index": 0, "item": dict(item, content=[])}),
            ("response.output_item.done", {"output_index": 0, "item": item}),
            ("response.completed", {"response": response}),
        )
        body = "".join(f"event: {kind}\ndata: {json.dumps(dict(event, type=kind))}\n\n"
                       for kind, event in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


async def verify_thread(owner, observer, directory, env):
    result = await owner.call("thread/start", {"cwd": str(directory), "sandbox": "read-only",
                                                "approvalPolicy": "never"})
    target = {"threadId": result["thread"]["id"]}
    await owner.call("turn/start", dict(target, input=[{"type": "text", "text": "Reply READY."}]))
    while (await owner.read()).get("method") != "turn/completed":
        pass
    objective = "Report the demo.ready event and its receipt."
    goal = await owner.call("thread/goal/set", dict(target, objective=objective, status="paused", origin="user"))
    if goal["goal"]["status"] != "paused":
        raise RuntimeError("Could not pause the verification Goal")
    await observer.call("thread/read", dict(target, includeTurns=False))

    async def tool(name, args):
        result = await owner.call("mcpServer/tool/call", dict(target, server="interrupt", tool=name,
                                                            arguments=args))
        if result.get("isError"):
            raise RuntimeError(name, result["content"])
        return json.loads(result["content"][0]["text"])

    channel = await tool("open_channel", {})
    listener = await tool("resume_on_event", {"thread_id": target["threadId"], "channel": channel["channel"]})
    receipt = secrets.token_hex(8)
    emitter = await asyncio.create_subprocess_exec(
        channel["emitter"], "emit", "demo.ready", json.dumps({"receipt": receipt}),
        "--channel", channel["channel"], env=dict(env, INTERRUPT_STATE_DIR=channel["state_dir"]),
        stdout=asyncio.subprocess.DEVNULL)
    if await emitter.wait():
        raise RuntimeError("Could not emit the verification event")
    log = Path(listener["log"])
    cursor = log.parent / ("cursor-" + target["threadId"])
    try:
        async with asyncio.timeout(15):
            while not cursor.exists() or cursor.read_text() != "1":
                if "Traceback" in log.read_text():
                    raise RuntimeError(log.read_text())
                await asyncio.sleep(0.1)
    finally:
        # The probe listener has its own session and may outlive a failed backend.
        if not cursor.exists() or cursor.read_text() != "1":
            try:
                os.kill(listener["pid"], 15)
            except ProcessLookupError:
                pass
    for client in (owner, observer):
        history = await client.call("thread/read", dict(target, includeTurns=True))
        replies = [item["text"] for turn in history["thread"]["turns"] for item in turn["items"]
                   if item["type"] == "agentMessage"]
        goal = await client.call("thread/goal/get", target)
        if not any(f"demo.ready {receipt}" in text for text in replies):
            raise RuntimeError("Client did not read the event receipt from the original thread")
        if goal["goal"]["objective"] != objective or goal["goal"]["status"] not in ("active", "complete"):
            raise RuntimeError("Client did not read the resumed Goal")


def child_processes(pid):
    children = set()
    for path in Path(f"/proc/{pid}/task").glob("*/children"):
        try:
            children.update(path.read_text().split())
        except (FileNotFoundError, ProcessLookupError):
            continue
    return children


async def verify_code_mode_host(router_pid, binary):
    expected = binary.resolve().with_name("codex-code-mode-host")
    try:
        async with asyncio.timeout(5):
            while True:
                for backend in child_processes(router_pid):
                    for pid in child_processes(backend):
                        try:
                            executable = Path(os.readlink(f"/proc/{pid}/exe"))
                        except (FileNotFoundError, ProcessLookupError):
                            continue
                        if executable == expected:
                            return
                await asyncio.sleep(0.1)
    except TimeoutError as error:
        raise RuntimeError(f"The App Server did not start its bundled Code Mode host: {expected}") from error


async def verify(binary):
    host = binary.resolve().with_name("codex-code-mode-host")
    if not host.is_file() or not os.access(host, os.X_OK):
        raise RuntimeError(f"Bundled Code Mode host missing or not executable: {host}")
    with tempfile.TemporaryDirectory(prefix="interrupt-probe-", dir="/tmp") as temp, \
         ThreadingHTTPServer(("127.0.0.1", 0), LocalModel) as model:
        thread = Thread(target=model.serve_forever, daemon=True)
        thread.start()
        directory = Path(temp)
        codex_home = directory / "codex"
        codex_home.mkdir()
        socket_path = str(directory / "app.sock")
        (codex_home / "config.toml").write_text(f"""
model = "test-model"
model_provider = "local-probe"
model_context_window = 16000
[features]
plugins = false
code_mode = true
code_mode_prewarm = true
[analytics]
enabled = false
[model_providers.local-probe]
name = "Local verification"
base_url = "http://127.0.0.1:{model.server_port}/v1"
wire_api = "responses"
[mcp_servers.interrupt]
command = {json.dumps(str(ROOT / '.venv/bin/python'))}
args = [{json.dumps(str(ROOT / 'interrupt.py'))}, "serve"]
[mcp_servers.interrupt.env]
INTERRUPT_APP_SERVER_SOCKET = {json.dumps(socket_path)}
HOME = {json.dumps(temp)}
INTERRUPT_STATE_DIR = {json.dumps(str(directory / "events"))}
""")
        env = dict(os.environ, HOME=temp, CODEX_HOME=str(codex_home), XDG_CONFIG_HOME=temp,
                   XDG_CACHE_HOME=temp, XDG_DATA_HOME=temp, CODEX_SQLITE_HOME=str(codex_home),
                   NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost",
                   INTERRUPT_APP_SERVER_SOCKET=socket_path, INTERRUPT_CODEX_BINARY=str(binary),
                   INTERRUPT_MANAGED_GATEWAY="1")
        with (directory / "server.log").open("wb") as log:
            proc = await asyncio.create_subprocess_exec(
                ROOT / "bin/start-shared-server", env=env, cwd=directory, stderr=log,
                stdout=asyncio.subprocess.DEVNULL)
        clients = []
        try:
            async with asyncio.timeout(45):
                while not Path(socket_path).exists():
                    if proc.returncode is not None:
                        raise RuntimeError(f"Candidate App Server exited with {proc.returncode}")
                    await asyncio.sleep(0.1)
                async with unix_connect(socket_path):
                    pass
                clients.append(await Client.connect(env=env))
                clients.append(await Client.connect(desktop=True, env=env))
                for client in clients:
                    await client.call("config/read", {"includeLayers": False})
                await clients[1].call("configRequirements/read", {})
                await verify_thread(*clients, directory, env)
                await verify_code_mode_host(proc.pid, binary)
                await verify_thread(*reversed(clients), directory, env)
        finally:
            for client in clients:
                await client.close()
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), 5)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
            model.shutdown()
