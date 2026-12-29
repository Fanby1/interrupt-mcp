"""Real Linux Desktop or VS Code in a fresh virtual display, isolated profile and local model."""
import argparse
import asyncio
from contextlib import asynccontextmanager, chdir
from functools import partial
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
from unittest.mock import patch

from desktop_probe import environment
from provider_probe import pair, session
from vscode_probe import background_turn, observe_responses
from approval_probe import respond


@asynccontextmanager
async def vscode(root, env, thread=None):
    proc = await asyncio.create_subprocess_exec(
        "/usr/share/code/code", "--disable-gpu", "--disable-workspace-trust",
        "--user-data-dir", str(root / "data"), "--extensions-dir", str(root / "extensions"),
        str(root / "empty"), cwd=root / "empty", env=env, start_new_session=True)
    try:
        yield proc
    finally:
        if proc.returncode is None:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), 10)


@asynccontextmanager
async def desktop(root, env, thread=None):
    args = [thread] if thread else []
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-Im", "interrupt_v2.cli", "--home", str(root / "profile"), "desktop", *args,
        cwd=root, env=env, start_new_session=True, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        yield proc
    finally:
        if proc.returncode is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(proc.wait(), 7)
            except TimeoutError:
                os.killpg(proc.pid, signal.SIGKILL)
                await proc.wait()


async def first_turn(info, proc):
    async with session.connection(info) as client, asyncio.timeout(100):
        while proc.returncode is None:
            for tid in (await client.request("thread/loaded/list"))["data"]:
                try:
                    thread = (await client.request("thread/read", threadId=tid, includeTurns=True))["thread"]
                except session.ProtocolError:
                    # Newly loaded threads can precede creation of the rollout file.
                    continue
                turns = thread["turns"]
                if not turns or turns[-1]["status"] != "completed":
                    continue
                if "warmup gui" in json.dumps(turns[-1]["items"]):
                    assert len(turns) == 1 and "Finished" in json.dumps(turns[0]["items"])
                    return thread
            await asyncio.sleep(.5)
        raise RuntimeError("GUI exited")


async def exercise(root, *, ide=False):
    if ide:
        from vscode_probe import environment as setup
        home, binary, env = setup(root, Path(os.environ["LAB_EXTENSION"]))
        launch = vscode
    else:
        home, binary, env = environment(root)
        launch = desktop
    test_dir = root / "deny-test"
    test_dir.mkdir()
    fixture = partial(respond, ide_command=True) if ide else partial(respond, permission_dir=test_dir)
    async with await asyncio.start_server(fixture, "127.0.0.1", 0) as server:
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
        args = ["-c", 'model_provider="fixture"', "-c", 'model="gpt-5.4"', "-c",
                'model_providers.fixture={name="fixture",wire_api="responses",base_url="' + url + '"}']
        profile = dict(id="fixture", url=url, generation="test")
        with patch("interrupt_v2.provider.prepare", return_value=(args, {}, profile)):
            async with pair(home, binary) as info:
                async with launch(root, env) as proc:
                    first = await first_turn(info, proc)
                    assert first["modelProvider"] == "fixture"
                    print("GUI created thread and completed warmup", flush=True)
                    await asyncio.sleep(1)
                tid = first["id"]
                work = Path(first["cwd"]).resolve()
                assert work.is_relative_to(root), "unexpected workspace"
                methods = set()
                async with background_turn(home, work, info, tid, True, methods) as turn:
                    with observe_responses(methods, tid, turn):
                        async with launch(root, env, tid) as proc:
                            try:
                                async with asyncio.timeout(150):
                                    while proc.returncode is None:
                                        await asyncio.sleep(.5)
                                        async with session.connection(info) as client:
                                            thread = (await client.request("thread/read", threadId=tid,
                                                                           includeTurns=True))["thread"]
                                        if thread["turns"][-1]["status"] != "inProgress":
                                            print("GUI outcome", thread["turns"][-1]["status"], flush=True)
                                            break
                            finally:
                                print("Methods:", sorted(methods), flush=True)
                            assert {"seeded_thread_resumed", "background_approval_forwarded", "gui_declined"} <= methods
                            initial, last = thread["turns"]
                            assert initial["id"] == first["turns"][0]["id"]
                            assert last["id"] == turn and last["status"] == "completed"
                            assert not any(test_dir.iterdir())
                print("PASS: GUI rejoined and declined permission", flush=True)


if __name__ == "__main__":
    from interrupt_v2 import desktop as adapter, evidence

    parser = argparse.ArgumentParser()
    parser.add_argument("--vscode", action="store_true")
    parser.add_argument("--record-home", type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("GUI probes require Python assertions")
    client = "vscode" if args.vscode else "desktop"
    binary = adapter.BINARY
    if args.vscode:
        binary = Path(os.environ["LAB_CODEX"]).resolve(strict=True)
        os.environ["LAB_CODEX"] = str(binary)
        extension = Path(os.environ["LAB_EXTENSION"]).resolve(strict=True)
        os.environ["LAB_EXTENSION"] = str(extension)
    if args.record_home:
        target = args.record_home.resolve()
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        before = evidence.begin(target, binary, client)
        if args.vscode and extension != evidence.extension_path():
            parser.error("recording requires the installed VS Code extension")
    with tempfile.TemporaryDirectory(dir=Path.home()) as folder, chdir(folder):
        with patch.dict(os.environ, HOME=folder):
            asyncio.run(exercise(Path(folder), ide=args.vscode))
    if args.record_home:
        evidence.record(target, before, binary, client)
