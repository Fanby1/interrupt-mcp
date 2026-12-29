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
