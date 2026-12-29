"""Manage an isolated user service pair. Never edit existing Codex routes."""
import asyncio
import json
from pathlib import Path
import sys
import time

from .native import Native
from .owner import owner
from .rpc import call
from .runner import save


async def ready(home, role):
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        try:
            health = await call(home, role, "health")
            if health["state"] == "ready":
                return health
        except (OSError, ConnectionError, asyncio.IncompleteReadError):
            pass
        await asyncio.sleep(.25)
    raise TimeoutError(f"{role} failed readiness check")


def invocation(home, role, binary):
    argv = [sys.executable, "-I", "-m", "interrupt_v2.cli", "--home", str(home), role]
    if role == "session":
        argv += ["--codex", binary]
    return argv


async def install(home, binary, *, vscode=False, paused=False):
    from .session import isolated_profile
    isolated_profile(home)
    manifest = home / "services.json"
    binary = str(Path(binary).resolve(strict=True))
    native = Native(home)
    with owner(home, "installer"):
        if (home / "switch.json").exists():
            raise ValueError("unfinished switch: run recover")
        if manifest.exists():
            raise ValueError("existing registration: inspect status or disable first")
        with owner(home, "session"), owner(home, "delivery"):
            if paused:
                from .control import Control
                Control(home).inventory("paused")
        active = home / "active.json"
        python = json.loads(active.read_text(encoding="utf8"))["python"] if active.exists() else sys.executable
        state = {"vscode": vscode, "codex": binary, "python": python, "installed": []}
        save(manifest, state)
        try:
            for role in ("session", "delivery"):
                argv = invocation(home, role, binary)
                argv[0] = python
                await asyncio.to_thread(native.install, role, argv, True)
                state["installed"].append(role)
                save(manifest, state)
                inventory = await ready(home, role)
                if paused and role == "delivery" and inventory["gate"] != "paused":
                    raise RuntimeError("initial maintenance barrier lost")
        except BaseException:
            await remove_registered(home, state, native)
            raise
        return {"gate": inventory["gate"], "services": state["installed"], "route": "isolated",
                "client_verified": False, "goal_activation": False}


async def remove_registered(home, state, native):
    manifest = home / "services.json"
    while state["installed"]:
        role = state["installed"][-1]
        await asyncio.to_thread(native.remove, role, True)
        state["installed"].pop()
        save(manifest, state)
    manifest.unlink()


async def disable(home, mode):
    with owner(home, "installer"):
        manifest = home / "services.json"
        if (home / "switch.json").exists():
            raise ValueError("unfinished switch: run recover")
        state = json.loads(manifest.read_text(encoding="utf8"))
        if "delivery" in state["installed"]:
            inventory = await call(home, "delivery", "health")
            if not inventory["idle"] and mode is None:
                return {"disabled": False, "reason": "select --drain or --pause", **inventory}
            snapshot = await call(home, "delivery", "maintenance", mode=mode or "draining")
            if not snapshot["idle"] and mode != "paused":
                return {"disabled": False, **snapshot}
        if "session" in state["installed"]:
            await check_threads(home)
        await remove_registered(home, state, Native(home))
        return {"disabled": True, "retained": str(home)}


async def check_threads(home):
    from .session import connection
    async with asyncio.timeout(12):
        try:
            info = await call(home, "session", "connect")
        except RuntimeError as exc:
            if "provider" not in str(exc):
                raise
            info = await call(home, "session", "maintenance_inspect")
        async with connection(info) as client:
            await inspect_threads(client)


async def inspect_threads(client):
    from .session import active_goal
    seen = set()
    params = {}
    while True:
        page = await client.request("thread/loaded/list", **params)
        for thread_id in page["data"]:
            thread = (await client.request("thread/read", threadId=thread_id,
                                           includeTurns=False))["thread"]
            if thread["status"]["type"] not in ("idle", "notLoaded"):
                raise ValueError("active thread: " + thread_id)
            if await active_goal(client, thread_id, thread):
                raise ValueError("active goal: " + thread_id)
        cursor = page.get("nextCursor")
        if not cursor:
            return
        if cursor in seen:
            raise ValueError("repeated thread cursor")
        seen.add(cursor)
        params = {"cursor": cursor}
