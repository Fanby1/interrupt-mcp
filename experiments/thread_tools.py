"""Full MCP checks on a client-created thread in the isolated approval probes."""
import asyncio
import json
import sys
from pathlib import Path

from interrupt_v2 import emitter, rpc, session


async def tool(client, thread, tool_name, **arguments):
    result = await client.request("mcpServer/tool/call", threadId=thread, server="interrupt",
                                  tool=tool_name, arguments=arguments)
    if result.get("isError"):
        raise RuntimeError(f"{tool_name} failed on client thread")
    return result.get("structuredContent") or json.loads(result["content"][0]["text"])


async def subscribe(home, info, thread):
    target = await rpc.call(home, "delivery", "bind", thread_id=thread)
    async with asyncio.timeout(30):
        async with session.connection(info) as first:
            channel = await tool(first, thread, "channel_open", label="reconnect")
            spec = dict(channel_id=channel["channel_id"], request_id="test", target=target,
                        after=0, name="test")
            watch = await tool(first, thread, "watch_once", **spec)
        async with session.connection(info) as second:
            retry = await tool(second, thread, "watch_once", **spec)
            assert retry == watch
            waiting = await tool(second, thread, "watch_get", **watch)
            assert waiting["status"] == "waiting"
    print("PASS: Full MCP registered one watch across two connections", flush=True)
    argv = channel["publish_argv"]
    if (len(argv) != 6 or not Path(argv[0]).samefile(sys.executable) or argv[1:3] != ["-I", "-S"]
            or not Path(argv[3]).samefile(emitter.__file__) or Path(argv[4]) != home.resolve() / "channels"
            or argv[5] != channel["channel_id"]):
        raise RuntimeError("unexpected isolated emitter command")
    for _ in range(2):
        proc = await asyncio.create_subprocess_exec(*argv, "test", "one", stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE)
        out, _ = await asyncio.wait_for(proc.communicate(b'{"probe":"reconnect"}'), 20)
        assert proc.returncode == 0 and json.loads(out) == {"seq": 1}
    return watch


async def verify(client, thread, watch, final):
    state = await tool(client, thread, "watch_get", **watch)
    assert state == final and state["seq"] == 1
    print("PASS: Full MCP confirmed delivery and original event sequence", flush=True)
