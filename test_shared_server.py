"""Exercise an installed shared backend with the IDE client attached or disconnected."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import tempfile

ROOT = Path(__file__).resolve().parent


class Client:
    def __init__(self, proc):
        self.proc = proc
        self.sequence = 0

    @classmethod
    async def connect(cls):
        proc = await asyncio.create_subprocess_exec(
            ROOT / "bin/codex-shared", "-c", "features.code_mode_host=true",
            "-c", "features.windows_sandbox_service=true", "app-server", "--analytics-default-enabled",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=16 * 1024 * 1024)
        client = cls(proc)
        await client.call("initialize", {"clientInfo": {"name": "shared_backend_test", "version": "1"},
                                         "capabilities": {"experimentalApi": True}})
        await client.send({"method": "initialized"})
        return client

    async def send(self, message):
        self.proc.stdin.write((json.dumps(message) + "\n").encode())
        await self.proc.stdin.drain()

    async def read(self):
        line = await self.proc.stdout.readline()
        if not line:
            raise RuntimeError("Client disconnected")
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
        await self.proc.wait()


async def command(*args):
    proc = await asyncio.create_subprocess_exec(*args)
    if await proc.wait():
        raise RuntimeError(args)


async def start_test_service(unit):
    await command("systemd-run", "--user", "--quiet", "--collect", "--unit", unit,
                  "--setenv=PATH=" + os.environ["PATH"],
                  "--setenv=INTERRUPT_APP_SERVER_SOCKET=" + os.environ["INTERRUPT_APP_SERVER_SOCKET"],
                  str(ROOT / "bin/start-shared-server"))
    from websockets.asyncio.client import unix_connect
    while True:
        try:
            async with unix_connect(os.environ["INTERRUPT_APP_SERVER_SOCKET"]):
                return
        except OSError:
            await asyncio.sleep(0.2)


async def probe(workspace, disconnect, unit=None):
    client = await Client.connect()
    try:
        thread = await client.call("thread/start", {"cwd": workspace, "approvalPolicy": "never",
                                                     "sandbox": "read-only"})
        target = {"threadId": thread["thread"]["id"]}
        await client.call("turn/start", dict(target, input=[{"type": "text", "text": "Reply READY."}]))
        while (await client.read()).get("method") != "turn/completed":
            pass
        objective = "收到 demo.ready 后，报告事件名和 payload.receipt。"
        result = await client.call("thread/goal/set", dict(target, status="paused", origin="user",
                                                           objective=objective))
        assert result["goal"]["status"] == "paused"

        async def tool(name, args):
            result = await client.call("mcpServer/tool/call", dict(target, server="interrupt",
                                       tool=name, arguments=args))
            assert not result.get("isError"), result
            return json.loads(result["content"][0]["text"])

        channel = await tool("open_channel", {})
        watcher = await tool("resume_on_event", {"thread_id": target["threadId"], "channel": channel["channel"]})
        if disconnect:
            await client.close()
            client = None
        if unit:
            proc_dir = Path("/proc") / str(watcher["pid"])
            assert watcher["unit"] in (proc_dir / "cgroup").read_text()
            assert unit not in (proc_dir / "cgroup").read_text()
            await command("systemctl", "--user", "stop", unit)
            assert proc_dir.exists() and ") Z " not in (proc_dir / "stat").read_text()
        receipt = secrets.token_hex(8)
        emitter = await asyncio.create_subprocess_exec(
            channel["emitter"], "emit", "demo.ready", json.dumps({"receipt": receipt}),
            "--channel", channel["channel"], env=dict(os.environ, INTERRUPT_STATE_DIR=channel["state_dir"]))
        assert await emitter.wait() == 0
        log = Path(watcher["log"])
        cursor = log.parent / ("cursor-" + target["threadId"])
        if unit:
            assert not cursor.exists() or cursor.read_text() != "1"
            await start_test_service(unit)
        while not cursor.exists() or cursor.read_text() != "1":
            if "Traceback" in log.read_text():
                raise RuntimeError(log.read_text())
            await asyncio.sleep(0.25)
        assert "Goal resumed" in log.read_text()
        if client is None:
            client = await Client.connect()
        goal = (await client.call("thread/goal/get", target))["goal"]
        assert goal["objective"] == objective and goal["status"] in ("active", "complete"), goal
        history = (await client.call("thread/read", dict(target, includeTurns=True)))["thread"]
        messages = [item["text"] for turn in history["turns"] for item in turn["items"]
                    if item["type"] == "agentMessage"]
        assert any("demo.ready" in text and receipt in text for text in messages), messages
        await client.call("thread/goal/clear", target)
        if unit:
            import subscriptions
            assert not subscriptions.pending(os.environ["INTERRUPT_APP_SERVER_SOCKET"])
        print("PASS", "reconnected" if disconnect else "attached", receipt)
    finally:
        if client is not None:
            await client.close()


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--disconnect", action="store_true")
    parser.add_argument("--restart", action="store_true", help="Test stop/offline event/start in an isolated service")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as workspace:
        async with asyncio.timeout(150):
            if args.restart:
                unit = "interrupt-restart-test-" + secrets.token_hex(6)
                os.environ["INTERRUPT_APP_SERVER_SOCKET"] = str(Path(workspace) / "server.sock")
                try:
                    await start_test_service(unit)
                    await probe(workspace, True, unit)
                finally:
                    proc = await asyncio.create_subprocess_exec("systemctl", "--user", "stop", unit)
                    await proc.wait()
            else:
                await probe(workspace, args.disconnect)


if __name__ == "__main__":
    asyncio.run(main())
