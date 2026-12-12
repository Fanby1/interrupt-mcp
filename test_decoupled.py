"""Regressions for draining clients and recovering uncertain event submissions."""
import asyncio
from contextlib import redirect_stdout
import fcntl
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve

from goal_delivery import AppServerDisconnected, deliver
from shared_router import DEFERRED, route
from subscriptions import Receipt


class DecoupledTests(unittest.IsolatedAsyncioTestCase):
    async def test_active_turn_acceptance_and_recovery(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for disconnect in (False, True):
            with self.subTest(disconnect=disconnect):
                socket_path = str(directory / f"steer-{disconnect}")
                receipt = Receipt((socket_path, str(directory), "channel", "thread", 1))
                prompt = receipt.marker + "\nworker payload"
                steers = []

                async def backend(socket):
                    async for raw in socket:
                        message = json.loads(raw)
                        if "id" not in message:
                            continue
                        method = message["method"]
                        params = message.get("params", {})
                        turn = {"id": "running-turn", "status": "inProgress"}
                        if method == "initialize":
                            result = {}
                        elif method == "thread/read":
                            thread = {"status": {"type": "active"}}
                            if params["includeTurns"]:
                                turn["items"] = [{"type": "userMessage", "content": steers[0]["input"]}]
                                thread["turns"] = [turn]
                            result = {"thread": thread}
                        elif method == "thread/turns/list":
                            result = {"data": [turn]}
                        elif method == "turn/steer":
                            steers.append(params)
                            if disconnect:
                                await socket.close()
                                return
                            result = {"turnId": turn["id"]}
                        else:
                            self.fail(method)
                        await socket.send(json.dumps({"id": message["id"], "result": result}))

                async with unix_serve(backend, socket_path), asyncio.timeout(10):
                    with patch("subscriptions.Path.home", return_value=directory):
                        if disconnect:
                            with self.assertRaises(AppServerDisconnected):
                                await deliver("thread", prompt, socket_path=socket_path, receipt=receipt)
                        await deliver("thread", prompt, socket_path=socket_path, receipt=receipt)
                        await deliver("thread", prompt, socket_path=socket_path, receipt=receipt)
                        self.assertEqual(receipt.load(), ("running-turn", None, Receipt.STEER))
                self.assertEqual(steers, [{
                    "threadId": "thread", "expectedTurnId": "running-turn",
                    "input": [{"type": "text", "text": prompt}],
                }])

    async def test_idle_client_does_not_hold_admission_but_inflight_request_does(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        backend, public, gate = (directory / name for name in ("backend", "public", "gate"))
        received = asyncio.Event()
        reply = asyncio.Event()

        async def app(socket):
            async for raw in socket:
                received.set()
                await reply.wait()
                await socket.send(json.dumps({"id": json.loads(raw)["id"], "result": {}}))

        async def proxy(socket):
            await route(socket, backend, gate)

        async with unix_serve(app, str(backend)), unix_serve(proxy, str(public)), asyncio.timeout(5):
            async with unix_connect(str(public)) as client:
                with gate.open("a") as lease:
                    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    await client.send('{"id":1,"method":"turn/start"}')
                    self.assertEqual(json.loads(await client.recv())["error"]["code"], DEFERRED)
                    self.assertFalse(received.is_set())
                    fcntl.flock(lease, fcntl.LOCK_UN)
                    await client.send('{"id":2,"method":"turn/start"}')
                    await received.wait()
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    reply.set()
                    self.assertEqual(json.loads(await client.recv())["id"], 2)
                    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)

    async def test_lost_turn_start_reply_is_reconciled_from_original_history(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        socket_path = str(directory / "app.sock")
        receipt = Receipt((socket_path, str(directory), "channel", "thread", 1))
        prompt = "unique channel / event prompt"
        starts = 0

        async def backend(socket):
            nonlocal starts
            async for raw in socket:
                message = json.loads(raw)
                if "id" not in message:
                    continue
                method = message["method"]
                params = message.get("params", {})
                if method == "turn/start":
                    starts += 1
                    await socket.close()
                    return
                if method == "thread/read" and params.get("includeTurns"):
                    result = {"thread": {"turns": [{
                        "id": "original-turn", "status": "completed", "items": [
                            {"type": "userMessage", "content": [{"type": "text", "text": prompt}]},
                            {"type": "agentMessage", "text": "original response"}]}]}}
                elif method == "thread/read":
                    result = {"thread": {"status": {"type": "idle"}}}
                elif method == "thread/goal/get":
                    result = {"goal": None}
                else:
                    result = {}
                await socket.send(json.dumps({"id": message["id"], "result": result}))

        async with unix_serve(backend, socket_path), asyncio.timeout(10):
            with patch("subscriptions.Path.home", return_value=directory), redirect_stdout(io.StringIO()) as output:
                with self.assertRaises(AppServerDisconnected):
                    await deliver("thread", prompt, socket_path=socket_path, receipt=receipt)
                self.assertEqual(receipt.load(), (None, None, 0))
                await deliver("thread", prompt, socket_path=socket_path, receipt=receipt)
                self.assertEqual(receipt.load(), ("original-turn", None, 1))
                self.assertEqual(starts, 1)
                self.assertIn("original response", output.getvalue())
