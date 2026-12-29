"""Real App Server approvals with a loopback Responses fixture. No model credentials."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from client_probe import bridge
from provider_probe import pair


async def respond(reader, writer, *, permission_dir=None, ide_command=False):
    try:
        header = await reader.readuntil(b"\r\n\r\n")
        size = next(int(line.split(b":")[1]) for line in header.lower().splitlines()
                    if line.startswith(b"content-length:"))
        body = json.loads(await reader.readexactly(size))
        done = any(item.get("type") == "function_call_output" for item in body["input"])
        done = done or (not permission_dir and not ide_command and not body.get("tools")) or "warmup" in json.dumps(body["input"][-1])
        unified = any(t.get("name") == "exec_command" for t in body.get("tools", []))
        unified = unified or ide_command
        command = {"cmd" if unified else "command": "echo test > approval-marker"}
        item = dict(type="function_call", name="exec_command" if unified else "shell_command", id="fc_1", call_id="call_1",
                    arguments=json.dumps(dict(**command,
                                              sandbox_permissions="require_escalated",
                                              justification="Test rejection of a disposable marker")))
        if permission_dir:
            item.update(name="request_permissions", arguments=json.dumps({
                "reason": "Decline write access for the isolated Desktop test",
                "permissions": {"file_system": {"write": [str(permission_dir)]}}}))
        if done:
            item = dict(type="message", role="assistant", id="msg_1",
                        content=[dict(type="output_text", text="Finished")])
        events = [dict(type="response.created", response=dict(id="resp_1")),
                  dict(type="response.output_item.done", item=item),
                  dict(type="response.completed", response=dict(id="resp_1", output=[item]))]
        payload = "".join("data: " + json.dumps(e) + "\n\n" for e in events).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n" + payload)
        await writer.drain()
    finally:
        writer.close()


async def test(home, work):
    async with await asyncio.start_server(respond, "127.0.0.1", 0) as server:
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
        args = ["-c", 'model_provider="fixture"', "-c", 'model="gpt-5.4"', "-c",
                'model_providers.fixture={name="fixture",wire_api="responses",base_url="' + url + '"}']
        with patch("interrupt_v2.provider.prepare", return_value=(args, {}, None)):
            async with pair(home, os.environ["LAB_CODEX"]), bridge(home) as a, bridge(home, ide=True) as b:
                async with asyncio.timeout(40):
                    start = await a.call("thread/start", cwd=str(work), sandbox="read-only",
                                         approvalPolicy="on-request", ephemeral=False)
                    thread = start["thread"]["id"]
                    assert thread in (await b.call("thread/loaded/list"))["data"]
                    await a.call("turn/start", threadId=thread, input=[dict(type="text", text="warmup")])
                    while json.loads(await a.child.stdout.readline()).get("method") != "turn/completed":
                        pass
                    try:
                        await b.call("thread/resume", threadId=thread)
                    except RuntimeError as exc:
                        assert "Thread unavailable" in str(exc)
                    else:
                        raise AssertionError("concurrent resume accepted")
                    turn = await a.call("turn/start", threadId=thread, input=[dict(type="text", text="test")])
                    approvals = []

                    async def monitor(client):
                        while line := await client.child.stdout.readline():
                            msg = json.loads(line)
                            method = msg.get("method")
                            if method and "id" in msg:
                                assert client is a and method == "item/commandExecution/requestApproval"
                                assert msg["params"]["threadId"] == thread
                                assert msg["params"]["turnId"] == turn["turn"]["id"]
                                approvals.append(msg["id"])
                                await client.send(dict(id=msg["id"], result={"decision": "decline"}))
                            if method == "turn/completed" and client is a:
                                assert msg["params"]["turn"]["status"] == "completed"
                                return
                        raise RuntimeError("unexpected disconnect")

                    observer = asyncio.create_task(monitor(b))
                    try:
                        await monitor(a)
                        await asyncio.sleep(.5)
                        assert len(approvals) == 1
                        assert not (work / "approval-marker").exists()
                    finally:
                        observer.cancel()
                        try:
                            await observer
                        except asyncio.CancelledError:
                            pass
                    a.child.stdin.close()
                    assert await a.child.wait() == 0
                    resumed = await b.call("thread/resume", threadId=thread)
                    assert resumed["thread"]["id"] == thread
                    print("PASS: disconnected owner handed its thread to the second client")
                    print("PASS: only the originating client received approval and declined execution")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=Path.home()) as root, tempfile.TemporaryDirectory() as workspace:
        asyncio.run(test(Path(root).resolve(), Path(workspace).resolve()))
