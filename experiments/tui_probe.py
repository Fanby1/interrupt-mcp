"""Cross-platform PTY check with an isolated real Codex TUI and optional live turns."""
import argparse
import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile

if os.name == "nt":
    from winpty import Backend, PtyProcess

    class WindowsTerminal(PtyProcess):
        def send(self, text):
            return self.write(text)
else:
    import pexpect

from provider_probe import pair, provider, rpc, session, create, publish
from interrupt_v2.runner import save


@asynccontextmanager
async def terminal(home, *args):
    argv = ["-Im", "interrupt_v2.cli", "--home", str(home), "connect", *args]
    options = dict(dimensions=(42, 130), env=dict(os.environ, TERM="xterm-256color"))
    if os.name == "nt":
        child = WindowsTerminal.spawn([sys.executable, *argv], backend=Backend.ConPTY, **options)
    else:
        child = pexpect.spawn(sys.executable, argv, encoding="utf8", codec_errors="replace", **options)
    screen = []

    async def pump():
        while True:
            if os.name == "nt":
                try:
                    data = await asyncio.to_thread(child.read, 65536)
                except EOFError:
                    return
            else:
                try:
                    data = await asyncio.to_thread(child.read_nonblocking, 65536, .2)
                except pexpect.TIMEOUT:
                    continue
                except pexpect.EOF:
                    return
            if "\x1b[6n" in data:
                child.send("\x1b[1;1R")
            screen.append(data)

    task = asyncio.create_task(pump())
    try:
        yield child, screen
    finally:
        if child.isalive():
            await asyncio.sleep(.7)
            child.sendcontrol("d")
            await asyncio.sleep(.4)
            if child.isalive():
                child.sendcontrol("d")
        try:
            await asyncio.wait_for(task, 8)
        except TimeoutError:
            raise RuntimeError("TUI did not exit normally")
        finally:
            child.close(force=True)


async def probe(home, args):
    provider.configure(home, args.config)
    save(home / "services.json", {"codex": str(Path(args.codex).resolve())})
    async with pair(home, args.codex) as info:
        async with terminal(home) as (child, screen), session.connection(info) as reader:
            async with asyncio.timeout(30):
                while not (threads := (await reader.request("thread/loaded/list"))["data"]):
                    await asyncio.sleep(.3)
            thread, = threads
            async def read():
                return (await reader.request("thread/read", threadId=thread, includeTurns=False))["thread"]
            assert Path((await read())["cwd"]).resolve() == Path.cwd()
            print("PASS: TUI opened a thread in the isolated workspace", flush=True)
            if not args.live:
                return
            await asyncio.sleep(2)
            child.send("Do not use tools. Reply READY. For a later event reply only with payload.receipt.")
            await asyncio.sleep(.3)
            child.send("\r")
            async with asyncio.timeout(90):
                while True:
                    if (await read())["status"]["type"] != "idle":
                        await asyncio.sleep(.5)
                        continue
                    try:
                        turns = (await reader.request("thread/read", threadId=thread, includeTurns=True))["thread"]["turns"]
                    except session.ProtocolError:
                        await asyncio.sleep(.5)
                        continue
                    if turns and turns[0]["status"] == "completed":
                        break
                    await asyncio.sleep(.5)
            binding = await rpc.call(home, "delivery", "bind", thread_id=thread)
        channel = create(home / "channels")["channel_id"]
        watch = await rpc.call(home, "delivery", "watch_once", channel_id=channel, request_id="pty",
                               target=binding, after=0, name="receipt")
        receipt = secrets.token_hex(8)
        publish(home / "channels", channel, "receipt", "one", {"receipt": receipt})
        async with asyncio.timeout(120):
            while True:
                state = await rpc.call(home, "delivery", "watch_get", **watch)
                if state["status"] == "completed":
                    break
                if state["status"] in ("blocked", "uncertain", "turn_failed"):
                    raise RuntimeError(state["status"])
                await asyncio.sleep(.5)
        async with terminal(home, "resume", thread) as (_, screen), session.connection(info) as reader:
            async with asyncio.timeout(30):
                while receipt not in re.sub(r"\x1b\[[0-9;?<>]*[a-zA-Z~]", "", "".join(screen)):
                    await asyncio.sleep(.3)
            history = (await reader.request("thread/read", threadId=thread, includeTurns=True))["thread"]
            first, last = history["turns"]
            assert last["id"] == state["turn_id"]
            assert any(i["type"] == "agentMessage" and receipt in i["text"] for i in last["items"])
            print("PASS: TUI resumed the same thread with one matching background turn")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=lambda s: Path(s).resolve(), required=True)
    parser.add_argument("--codex", type=lambda s: Path(s).resolve(), required=True)
    parser.add_argument("--live", action="store_true", help="submit two real model turns")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=Path.home()) as folder, tempfile.TemporaryDirectory() as work:
        previous = Path.cwd()
        try:
            os.chdir(work)
            asyncio.run(probe(Path(folder), args))
        finally:
            os.chdir(previous)
