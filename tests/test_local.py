import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from interrupt_v2 import events


class LocalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="v2 试验 ")))
        self.env = dict(os.environ, INTERRUPT_V2_HOME=str(self.root))

    async def test_cancel(self):
        channel = events.create(self.root)["channel_id"]
        task = asyncio.create_task(events.wait(self.root, channel, 0, 60))
        await asyncio.sleep(.1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual((await events.wait(self.root, channel, 0, 0))["status"], "timeout")

    async def test_stdio(self):
        config = json.loads(subprocess.check_output(
            [sys.executable, "-m", "interrupt_v2.cli", "init", "--mode", "local"],
            env=self.env, cwd=self.root))
        command, *args = config["mcp"]
        server = StdioServerParameters(command=command, args=args, env=self.env, cwd=self.root)
        async with stdio_client(server) as (rx, tx), ClientSession(rx, tx) as client:
            await client.initialize()
            self.assertEqual({t.name for t in (await client.list_tools()).tools},
                             {"run_start", "run_get", "run_stop", "event_wait", "channel_open"})

            async def call(tool, **kwargs):
                result = await client.call_tool(tool, kwargs)
                self.assertFalse(result.isError, result.content)
                return result.structuredContent

            channel = await call("channel_open")
            cid = channel["channel_id"]

            def emit(name, key, value):
                return subprocess.run([*channel["publish_argv"], name, key],
                                      input=json.dumps(value).encode(), capture_output=True, timeout=5)

            pending = asyncio.create_task(call("event_wait", channel_id=cid, name="finish", timeout=10))
            await asyncio.sleep(.25)
            for key in ("progress", "finish", "finish"):
                result = await asyncio.to_thread(emit, key, key, "测试")
                self.assertEqual(result.returncode, 0, result.stderr)
            received = await asyncio.wait_for(pending, 5)
            self.assertEqual(received["next_after"], 2)
            self.assertEqual(received["event"]["payload"], "测试")
            self.assertNotEqual(emit("finish", "finish", "changed").returncode, 0)
            self.assertEqual(await call("event_wait", channel_id=cid, after=2, timeout=.1),
                             {"status": "timeout", "next_after": 2})

            spec = dict(job="demo", params={"n": 42}, request_id="one")
            run = await call("run_start", **spec)
            self.assertEqual(run, await call("run_start", **spec))
            self.assertTrue((await client.call_tool("run_start", dict(spec, params={}))).isError)
            output = await call("event_wait", channel_id=run["channel_id"], timeout=5)
            self.assertEqual(output["event"]["payload"], {"n": 42})
            (self.root / "jobs.json").write_text(json.dumps({
                "slow": [sys.executable, "-c", "import time; time.sleep(20)"]}))
            slow = await call("run_start", job="slow", params={}, request_id="two")
            await call("run_stop", run_id=slow["run_id"], request_id="stop")
            for _ in range(50):
                state = await call("run_get", run_id=slow["run_id"])
                if state["exit_code"] is not None:
                    break
                await asyncio.sleep(.05)
            self.assertEqual(state["status"], "cancelled")

        async with stdio_client(server) as (rx, tx), ClientSession(rx, tx) as client:
            await client.initialize()
            history = await call("event_wait", channel_id=cid, timeout=0)
            self.assertEqual(history["event"]["name"], "progress")
