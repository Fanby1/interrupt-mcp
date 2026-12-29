"""Offline Linux v1 -> v2 -> v1 route drill with real stdio servers."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from interrupt_v2 import registration as route


async def probe(root, path, *, start=None):
    env = dict(HOME=str(root), CODEX_HOME=str(root), INTERRUPT_STATE_DIR=str(root / "legacy"),
               XDG_CONFIG_HOME=str(root), XDG_RUNTIME_DIR=str(root))
    params = StdioServerParameters(**route.registration(route.read(path)), env=env)
    async with asyncio.timeout(20), stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        if start is not None:
            result = await client.call_tool("run_start", start)
            assert not result.isError
            return result.structuredContent
        return {tool.name for tool in (await client.list_tools()).tools}


async def drill(root):
    home = root / "candidate with spaces"
    home.mkdir(mode=0o700)
    path = root / "config.toml"
    script = str(Path(__file__).resolve().parents[1] / "interrupt.py")
    legacy = dict(path=str(path), command=sys.executable, script=dict(path=script))
    path.write_text('token = "private-fixture"\r\n[mcp_servers.interrupt]\r\ncommand = '
                    + json.dumps(sys.executable) + '\r\nargs = ' + json.dumps([script, "serve"])
                    + '\r\n[other]\r\nkeep = true\r\n', encoding="utf8")
    original = path.read_bytes()
    old = await probe(root, path)
    assert len(old) == 5 and "resume_on_event" in old
    route.stage(home, legacy, sys.executable)
    assert b"private-fixture" not in (home / "registration.json").read_bytes()
    assert route.apply(home)
    assert not route.apply(home)
    new = await probe(root, path)
    assert len(new) == 8 and "watch_once" in new
    current = path.read_bytes()
    changed = current.replace(b'"full"', b'"local"')
    path.write_bytes(changed)
    try:
        route.apply(home, rollback=True)
    except ValueError:
        assert path.read_bytes() == changed
    else:
        raise AssertionError("overwrote changed registration")
    path.write_bytes(current.replace(b"true", b"false"))
    assert route.apply(home, rollback=True)
    assert not route.apply(home, rollback=True)
    assert path.read_bytes() == original.replace(b"true", b"false")
    assert await probe(root, path) == old
    inline = root / "inline"
    inline.mkdir(mode=0o700)
    data = ('"mcp_servers" = {"interrupt" = {"command" = ' + json.dumps(sys.executable)
            + ', "args" = ' + json.dumps([script, "serve"]) + '}, "other" = {}}').encode()
    path.write_bytes(data)
    route.stage(inline, legacy, sys.executable)
    assert route.apply(inline)
    assert await probe(root, path) == new
    assert route.apply(inline, rollback=True) and path.read_bytes() == data
    print("PASS: Linux stdio registration 5 -> 8 -> 5, drift refused, unrelated edit retained")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(drill(Path(directory)))
