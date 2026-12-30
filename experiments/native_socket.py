"""Linux fixture: test native VS Code discovery and Codex Unix control socket."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import signal
import sys
import tempfile

from websockets.asyncio.client import unix_connect
from approval_probe import respond
from interrupt_v2.session import Client


@asynccontextmanager
async def connection(path):
    async with unix_connect(str(path), uri="ws://localhost/") as ws:
        client = Client(ws)
        await client.request("initialize", clientInfo=dict(name="socket_lab", version="1"))
        await ws.send(json.dumps(dict(method="initialized")))
        yield client


async def turn(client, thread, text):
    result = await client.request("turn/start", threadId=thread,
                                  input=[dict(type="text", text="warmup " + text)])
    async for raw in client.ws:
        msg = json.loads(raw)
        if msg.get("method") == "turn/completed":
            assert msg["params"]["turn"]["id"] == result["turn"]["id"]
            assert msg["params"]["turn"]["status"] == "completed"
            return result["turn"]["id"]
    raise RuntimeError("connection closed")


async def exercise(path, root):
    async with connection(path) as first:
        start = await first.request("thread/start", cwd=str(root), sandbox="read-only",
                                    approvalPolicy="never", ephemeral=False)
        thread = start["thread"]["id"]
        turns = [await turn(first, thread, "start")]
        async with connection(path) as second:
            assert thread in (await second.request("thread/loaded/list"))["data"]
            await second.request("thread/resume", threadId=thread)
            turns.append(await turn(second, thread, "online"))
            while True:
                event = json.loads(await first.ws.recv())
                if event.get("method") == "turn/completed":
                    assert event["params"]["turn"]["id"] == turns[-1]
                    break
    async with connection(path) as delivery:
        await delivery.request("thread/resume", threadId=thread)
        turns.append(await turn(delivery, thread, "offline"))
    async with connection(path) as reopened:
        result = await reopened.request("thread/resume", threadId=thread)
        assert [t["id"] for t in result["thread"]["turns"]] == turns
    print("Peer notification, offline turn and reconnect passed", flush=True)


async def proxy(binary, root, env, path, upgrade):
    proc = await asyncio.create_subprocess_exec(
        binary, "app-server", "proxy", "--sock", str(path), cwd=root, env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    try:
        request = dict(id=1, method="initialize",
                       params=dict(clientInfo=dict(name="socket_lab", version="1")))
        if upgrade:
            proc.stdin.write(b"GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
                             b"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                             b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n")
            status = await asyncio.wait_for(proc.stdout.readline(), 4)
            print("Proxy upgrade", status.strip())
            assert b" 101 " in status
            return
        proc.stdin.write(json.dumps(request).encode() + b"\n")
        await proc.stdin.drain()
        try:
            line = await asyncio.wait_for(proc.stdout.readline(), 3)
            print("Proxy JSON initialize", bool(line and "result" in json.loads(line)))
        except (TimeoutError, ValueError):
            print("Proxy did not return a line of JSON")
    finally:
        if proc.returncode is None:
            proc.terminate()
        await proc.wait()


async def vscode(root, extension, path, accepted):
    from vscode_probe import environment
    if not extension.name.startswith("openai.chatgpt-"):
        raise ValueError("--vscode requires the bundled extension binary")
    _, _, env = environment(root, extension)
    env["CODEX_HOME"] = str(path.parents[1])
    env.pop("INTERRUPT_V2_HOME")
    settings = root / "data/User/settings.json"
    values = json.loads(settings.read_text())
    del values["chatgpt.cliExecutable"]
    settings.write_text(json.dumps(values))
    proc = await asyncio.create_subprocess_exec(
        "code", "--wait", "--disable-gpu", "--disable-workspace-trust",
        "--user-data-dir", str(root / "data"), "--extensions-dir", str(root / "extensions"),
        "--extensionDevelopmentPath=" + str(root / "driver"),
        "--extensionTestsPath=" + str(root / "driver/test.js"), str(root / "empty"),
        cwd=root, env=env, start_new_session=True)
    seen = set()

    try:
        while proc.returncode is None:
            for p in Path("/proc").glob("[0-9]*/cmdline"):
                try:
                    args = p.read_bytes().split(b"\0")
                except OSError:
                    continue
                if args[0].startswith(os.fsencode(root / "extensions")) and b"app-server" in args:
                    seen.add(tuple(a.decode() for a in args[1:] if a))
            await asyncio.sleep(.1)
        connected = accepted.is_set()
        print("VS Code launch", seen, "connected to preexisting listener", connected)
        assert proc.returncode == 0 and (seen or connected)
    finally:
        if proc.returncode is None:
            os.killpg(proc.pid, signal.SIGTERM)
            await proc.wait()


async def main(root, binary):
    home = root / "codex"
    home.mkdir(mode=0o700)
    path = home / "app-server-control/app-server-control.sock"
    env = dict(PATH=os.environ["PATH"], HOME=str(root), CODEX_HOME=str(home))
    async with await asyncio.start_server(respond, "127.0.0.1", 0) as server:
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
        (home / "config.toml").write_text(
            'model_provider="fixture"\nmodel="gpt-5.4"\n[model_providers.fixture]\n'
            f'name="fixture"\nwire_api="responses"\nbase_url="{url}"\n')
        upstream = root / "backend.sock"
        path.parent.mkdir(mode=0o700)
        accepted = asyncio.Event()

        async def relay(reader, writer):
            accepted.set()
            remote, target = await asyncio.open_unix_connection(upstream)

            async def copy(source, dest):
                try:
                    while data := await source.read(65536):
                        dest.write(data)
                        await dest.drain()
                except ConnectionError:
                    pass
                finally:
                    dest.close()

            await asyncio.gather(copy(reader, target), copy(remote, writer))

        listener = await asyncio.start_unix_server(relay, path)
        os.chmod(path, 0o600)
        proc = await asyncio.create_subprocess_exec(binary, "app-server", "--listen", f"unix://{upstream}",
                                                    cwd=root, env=env)
        try:
            while not upstream.is_socket():
                assert proc.returncode is None
                await asyncio.sleep(.05)
            print("Socket mode", oct(upstream.stat().st_mode & 0o777))
            await exercise(path, root)
            for upgrade in (True, False):
                await proxy(binary, root, env, path, upgrade)
            assert accepted.is_set()
            accepted.clear()
            if "--vscode" in sys.argv:
                await vscode(root, Path(binary).parents[2], path, accepted)
        finally:
            listener.close()
            await listener.wait_closed()
            if proc.returncode is None:
                proc.terminate()
                await proc.wait()


async def run():
    with tempfile.TemporaryDirectory() as tmp:
        async with asyncio.timeout(70):
            await main(Path(tmp), os.environ["LAB_CODEX"])


if __name__ == "__main__":
    asyncio.run(run())
