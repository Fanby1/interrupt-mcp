"""Offline regression tests: long histories and delivery into an active thread.

No Codex service, model, GPU, or real goal is used.
"""
import asyncio
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from websockets.asyncio.server import unix_serve

from goal_delivery import deliver
from transport_limits import message_limit

ROOT = Path(__file__).resolve().parent
LARGE_TEXT = "x" * 17_678_244


class LargeDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_large_frame_round_trip(self):
        received = []

        async def echo(socket):
            message = await socket.recv()
            received.append(len(message))
            await socket.send(message)
            await socket.wait_closed()

        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "app.sock")
            async with unix_serve(echo, path, max_size=message_limit()):
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, str(ROOT / "shared_client.py"),
                    env=dict(os.environ, INTERRUPT_APP_SERVER_SOCKET=path),
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE, limit=message_limit())
                try:
                    payload = json.dumps({"history": LARGE_TEXT}).encode() + b"\n"
                    proc.stdin.write(payload)
                    await proc.stdin.drain()
                    returned = await asyncio.wait_for(proc.stdout.readline(), 20)
                    self.assertEqual(returned, payload)
                    proc.stdin.close()
                    self.assertEqual(await asyncio.wait_for(proc.wait(), 10), 0,
                                     (await proc.stderr.read()).decode())
                    self.assertEqual(received, [len(payload) - 1])
                finally:
                    if proc.returncode is None:
                        proc.kill()
                        await proc.wait()

    async def test_large_resume_waits_for_idle_and_activates_same_goal(self):
        methods = []
        read_count = 0
        status = "paused"
        objective = "Keep the original research objective"

        async def server(socket):
            nonlocal read_count, status
            async for raw in socket:
                message = json.loads(raw)
                method = message["method"]
                if "id" not in message:
                    continue
                methods.append(method)
                params = message["params"]
                if method == "initialize":
                    result = {}
                elif method == "thread/read":
                    self.assertFalse(params["includeTurns"])
                    read_count += 1
                    result = {"thread": {"status": {"type": "active" if read_count == 1 else "idle"}}}
                elif method == "thread/turns/list":
                    result = {"data": [{"id": "old-turn", "status": "inProgress"}]}
                elif method == "turn/steer":
                    self.assertEqual(params["expectedTurnId"], "old-turn")
                    await socket.send(json.dumps({"id": message["id"], "error": {
                        "code": -32602, "message": "No active turn"}}))
                    continue
                elif method == "thread/resume":
                    self.assertGreaterEqual(read_count, 2)
                    result = {"thread": {"turns": [{"history": LARGE_TEXT}]}}
                elif method == "thread/goal/get":
                    result = {"goal": {"status": status, "objective": objective}}
                elif method == "turn/start":
                    self.assertGreaterEqual(read_count, 3)
                    self.assertEqual(params["input"][0]["text"], "existing completion event")
                    result = {"turn": {"id": "event-turn"}}
                elif method == "thread/goal/set":
                    self.assertIn("turn/start", methods)
                    self.assertNotIn("objective", params)
                    self.assertEqual(params["origin"], "automatic")
                    status = params["status"]
                    result = {"goal": {"status": status, "objective": objective}}
                else:
                    self.fail(method)
                await socket.send(json.dumps({"id": message["id"], "result": result}))
                if method == "thread/goal/set":
                    await socket.send(json.dumps({"method": "item/completed", "params": {
                        "turnId": "event-turn", "item": {"type": "agentMessage", "text": "event handled"}}}))
                    await socket.send(json.dumps({"method": "turn/completed", "params": {
                        "turn": {"id": "event-turn", "status": "completed"}}}))
                    return

        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "app.sock")
            async with unix_serve(server, path, max_size=message_limit()):
                output = io.StringIO()
                with patch.dict(os.environ, {"INTERRUPT_APP_SERVER_SOCKET": path + ".other"}), redirect_stdout(output):
                    await asyncio.wait_for(
                        deliver("test-thread", "existing completion event", socket_path=path), 30)
                self.assertEqual(status, "active")
                self.assertEqual(methods.count("turn/steer"), 1)
                self.assertEqual(methods.count("turn/start"), 1)
                self.assertIn("Waiting for active thread", output.getvalue())
                self.assertIn("Goal resumed", output.getvalue())
                self.assertIn("event handled", output.getvalue())

    def test_limit_is_bounded_and_configurable(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(message_limit(), 128 * 1024 * 1024)
        with patch.dict(os.environ, {"INTERRUPT_MAX_MESSAGE_BYTES": "67108864"}):
            self.assertEqual(message_limit(), 64 * 1024 * 1024)
        with patch.dict(os.environ, {"INTERRUPT_MAX_MESSAGE_BYTES": "0"}):
            with self.assertRaises(ValueError):
                message_limit()


if __name__ == "__main__":
    unittest.main()
