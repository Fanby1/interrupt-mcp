import json
from pathlib import Path
import tempfile
import unittest

from websockets.asyncio.server import serve

from interrupt_v2 import rpc
from interrupt_v2.session import Backend, WrongTarget, Receipt


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.workspace = "first"
        self.turns = []
        self.status = "idle"
        self.calls = []

        async def handle(ws):
            if ws.request.headers["Authorization"] != "Bearer test":
                await ws.close()
                return
            async for raw in ws:
                req = json.loads(raw)
                method = req["method"]
                if "id" not in req:
                    continue
                params = req["params"]
                self.calls.append((method, params))
                response = {
                    "initialize": {},
                    "accountSession/list": {"sessions": [dict(isActive=True, userId="user",
                                                              selectedWorkspaceAccountId=self.workspace)]},
                    "thread/read": {"thread": dict(id="abc", status={"type": self.status}, turns=self.turns)},
                    "thread/turns/list": {"data": self.turns},
                    "turn/start": {"turn": {"id": "new"}},
                    "turn/steer": {"turnId": "active"},
                }[method]
                await ws.send(json.dumps(dict(id=req["id"], result=response)))

        ws = await self.enterAsyncContext(serve(handle, "127.0.0.1", 0))

        async def connect(method, params):
            return dict(url=f"ws://127.0.0.1:{ws.sockets[0].getsockname()[1]}", token="test", backend="backend")
        await self.enterAsyncContext(rpc.listen(self.home, "session", connect))
        self.backend = Backend(self.home)
        backend, account, thread = await self.backend.verify("abc")
        self.item = dict(backend_id=backend, account_ref=account, thread_id=thread,
                         prompt="delivery_1 input", turn_id=None)

    async def test_identity_change_after_prepare(self):
        self.assertEqual(await self.backend.prepare(self.item), ("start", None))
        self.workspace = "second"
        with self.assertRaises(WrongTarget):
            await self.backend.submit(self.item, None)
        self.assertFalse(any(m.startswith("turn/") for m, _ in self.calls))

    async def test_steer_uses_exact_turn(self):
        self.status = "active"
        self.turns = [dict(id="active", status="inProgress")]
        mode, expected = await self.backend.prepare(self.item)
        self.assertEqual((mode, expected), ("steer", "active"))
        self.assertEqual(await self.backend.submit(self.item, expected), Receipt("active"))
        self.assertEqual(self.calls[-1][1]["expectedTurnId"], "active")

    async def test_history_requires_unique_exact_input(self):
        self.assertEqual(await self.backend.submit(self.item, None), Receipt("new"))
        def turn(key, text):
            return dict(id=key, status="completed", items=[
                dict(type="userMessage", content=[dict(type="text", text=text)])])
        self.turns = [turn("unrelated", "prefix " + self.item["prompt"])]
        self.assertIsNone(await self.backend.lookup(self.item))
        self.turns.append(turn("new", self.item["prompt"]))
        self.assertEqual(await self.backend.lookup(self.item), Receipt("new", "completed"))
        self.turns.append(turn("duplicate", self.item["prompt"]))
        self.assertIsNone(await self.backend.lookup(self.item))
        self.item["turn_id"] = "new"
        self.assertEqual(await self.backend.lookup(self.item), Receipt("new", "completed"))
