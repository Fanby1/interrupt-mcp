import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest

from websockets.asyncio.server import serve

from interrupt_v2 import rpc
from interrupt_v2.session import Client


class ApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def test_interactive_bridge_preserves_approval_owner(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        responses = asyncio.Queue()
        approval = dict(method="item/commandExecution/requestApproval", id=1,
                        params={"threadId": "target", "turnId": "turn"})

        async def handler(ws):
            req = json.loads(await ws.recv())
            await ws.send(json.dumps(approval))
            response = json.loads(await ws.recv())
            await responses.put(response)
            await ws.send(json.dumps(dict(id=req["id"], result={})))
            await ws.wait_closed()

        async with serve(handler, "127.0.0.1", 0) as server, asyncio.timeout(15):
            async def connect(method, params):
                return dict(url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}", token="test")

            async with rpc.listen(root, "session", connect):
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, "-Im", "interrupt_v2.cli", "--home", str(root), "bridge",
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
                try:
                    proc.stdin.write(b'{"method":"turn/start","id":1}\n')
                    self.assertEqual(json.loads(await proc.stdout.readline()), approval)
                    self.assertTrue(responses.empty())
                    decline = dict(id=1, result={"decision": "decline"})
                    proc.stdin.write(json.dumps(decline).encode() + b"\n")
                    self.assertEqual(await responses.get(), decline)
                    self.assertEqual(json.loads(await proc.stdout.readline()), {"id": 1, "result": {}})
                finally:
                    proc.stdin.close()
                    await proc.wait()
                self.assertEqual(proc.returncode, 0)

    async def test_background_never_approves(self):
        class Socket:
            def __init__(self):
                self.messages = []

            async def send(self, msg):
                self.messages.append(json.loads(msg))

            async def __aiter__(self):
                yield '{"method":"item/commandExecution/requestApproval","id":1}'
                yield '{"id":1,"result":{}}'

        ws = Socket()
        await Client(ws).request("turn/start")
        self.assertEqual(ws.messages[-1]["id"], 1)
        self.assertIn("error", ws.messages[-1])
        self.assertNotIn("result", ws.messages[-1])


class ResumeTests(unittest.IsolatedAsyncioTestCase):
    async def test_resume_only_by_id_with_verified_hint(self):
        from interrupt_v2.gateway import relay

        class Socket:
            def __init__(self):
                self.inbox = asyncio.Queue()
                self.outbox = asyncio.Queue()

            async def __aiter__(self):
                while (msg := await self.inbox.get()) is not None:
                    yield json.dumps(msg)

            async def send(self, raw):
                await self.outbox.put(json.loads(raw))

        front, back = Socket(), Socket()
        owners = {}
        async with asyncio.timeout(5), asyncio.TaskGroup() as group:
            group.create_task(relay(front, back, owners))
            async def resume(**params):
                await front.inbox.put(dict(id=2, method="thread/resume", params=params))

            await resume(threadId="a", path="p")
            self.assertIn("error", await front.outbox.get())
            await front.inbox.put(dict(id=1, method="thread/read", params=dict(threadId="a")))
            await back.outbox.get()
            await back.inbox.put(dict(id=1, result=dict(thread=dict(id="a", path="p"))))
            await front.outbox.get()
            for params in [dict(threadId="b", path="p"), dict(path="p"),
                           dict(threadId="a", path="q"), dict(threadId="a", history=[]),
                           dict(threadId="a", path="p", history=[1])]:
                await resume(**params)
                self.assertIn("error", await front.outbox.get())
            self.assertFalse(owners)
            owners["a"] = object()
            await resume(threadId="a", path="p")
            self.assertIn("error", await front.outbox.get())
            owners.clear()
            await resume(threadId="a", path="p")
            self.assertEqual((await back.outbox.get())["params"], dict(threadId="a"))
            await front.inbox.put(None)
        self.assertFalse(owners)
