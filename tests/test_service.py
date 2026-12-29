import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from interrupt_v2 import rpc

# This backend exists only in the test interpreter, never in the installed package.
SERVICE = """
import asyncio,json,sys
from pathlib import Path
from interrupt_v2.service import serve
from interrupt_v2.runs import ProcessHost
from interrupt_v2.dispatch import Receipt
root = Path(sys.argv[1])
class Backend:
    async def verify(self, thread):
        return 'lab', 'account', thread
    async def prepare(self, item):
        return 'start', None
    async def submit(self, item, expected):
        with (root / 'received').open('a',encoding='utf8') as f:
            f.write(json.dumps(item['prompt'])+'\\n')
        return Receipt('verified','completed')
asyncio.run(serve(root,Backend(),ProcessHost()))
"""


@asynccontextmanager
async def service(home):
    proc = await asyncio.create_subprocess_exec(sys.executable, "-c", SERVICE, str(home))
    try:
        async with asyncio.timeout(12):
            while True:
                if proc.returncode is not None:
                    raise RuntimeError("Delivery exited")
                try:
                    if (await rpc.call(home, "delivery", "health"))["state"] == "ready":
                        break
                except OSError:
                    pass
                await asyncio.sleep(.05)
        yield
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_mcp_restart(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="Full 试验 ")))
        server = StdioServerParameters(command=sys.executable, args=["-m", "interrupt_v2.cli",
                                       "mcp", "--mode", "full"], env=dict(os.environ, INTERRUPT_V2_HOME=str(home)))
        async with stdio_client(server) as (rx, tx), ClientSession(rx, tx) as mcp:
            await mcp.initialize()
            tools = {tool.name for tool in (await mcp.list_tools()).tools}
            self.assertEqual(tools, {"channel_open", "event_wait", "watch_once", "watch_get", "watch_cancel",
                                     "run_get", "run_stop", "run_start"})

            async def call(method, **params):
                answer = await mcp.call_tool(method, params)
                self.assertFalse(answer.isError, answer.content)
                return answer.structuredContent

            async with service(home):
                target = await rpc.call(home, "delivery", "bind", thread_id="demo")
                channel = await call("channel_open")
                watch = await call("watch_once", channel_id=channel["channel_id"], after=0, name="done",
                                   target=target, request_id="subscribe")
            failed = await mcp.call_tool("run_start", dict(job="demo", params={}, request_id="offline"))
            self.assertTrue(failed.isError)
            proc = await asyncio.create_subprocess_exec(*channel["publish_argv"], "done", "one",
                                                        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
            await proc.communicate(b'{"value":42}')
            self.assertEqual(proc.returncode, 0)
            async with service(home):
                async def completed(watch_id):
                    async with asyncio.timeout(15):
                        while (await call("watch_get", watch_id=watch_id))["status"] != "completed":
                            await asyncio.sleep(.1)
                await completed(watch["watch_id"])
                result = await call("run_start", job="demo", request_id="run", params={"tag": 17},
                                    continuation=dict(target=target, after=0, name="demo.ready"))
                await completed(result["watch_id"])
                async with asyncio.timeout(10):
                    while (await call("run_get", run_id=result["run_id"]))["status"] != "completed":
                        await asyncio.sleep(.2)
                rows = (home / "received").read_text(encoding="utf8").splitlines()
                self.assertEqual([json.loads(json.loads(row).split("\n", 1)[1])["event"]["payload"]
                                  for row in rows], [{"value": 42}, {"tag": 17}])

    async def test_wrong_key(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        touched = []

        async def action(method, params):
            touched.append(method)
            return {}

        async with rpc.listen(root, "delivery", action):
            endpoint = root / "delivery.endpoint"
            data = json.loads(endpoint.read_text())
            endpoint.write_text(json.dumps(dict(data, key="incorrect")))
            with self.assertRaises(ConnectionError):
                await rpc.call(root, "delivery", "run_start")
            self.assertFalse(touched)

    async def test_recovery_blocks_new_launches_until_initial_index_is_ready(self):
        from unittest.mock import Mock
        from interrupt_v2.service import Delivery

        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        host = Mock()
        delivery = Delivery(home, Mock(), host)
        delivery.store.run_start("existing", "demo", {})
        entered = asyncio.Event()
        release = asyncio.Event()
        scan = delivery.dispatch.scan

        async def paused_scan():
            entered.set()
            await release.wait()
            await scan()

        delivery.dispatch.scan = paused_scan
        task = asyncio.create_task(delivery.run())
        try:
            async with asyncio.timeout(10):
                await entered.wait()
                health = await rpc.call(home, "delivery", "health")
                self.assertEqual(health["state"], "recovering")
                host.launch.assert_not_called()
                with self.assertRaisesRegex(RuntimeError, "recovering"):
                    await rpc.call(home, "delivery", "run_start", request_id="new", job="demo", params={})
                release.set()
                while not host.launch.called:
                    await asyncio.sleep(.05)
                self.assertEqual((await rpc.call(home, "delivery", "health"))["state"], "ready")
                host.launch.assert_called_once()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
