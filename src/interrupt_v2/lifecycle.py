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


async def install(home, binary):
    manifest = home / "services.json"
    binary = str(Path(binary).resolve(strict=True))
    native = Native(home)
    with owner(home, "installer"):
        if manifest.exists():
            raise ValueError("existing registration: inspect status or disable first")
        with owner(home, "session"), owner(home, "delivery"):
            pass
        state = {"codex": binary, "python": sys.executable, "installed": []}
        save(manifest, state)
        try:
            for role in ("session", "delivery"):
                await asyncio.to_thread(native.install, role, invocation(home, role, binary), True)
                state["installed"].append(role)
                save(manifest, state)
                await ready(home, role)
        except BaseException:
            await remove_registered(home, state, native)
            raise
        inventory = await call(home, "delivery", "health")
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
        state = json.loads(manifest.read_text(encoding="utf8"))
        if "delivery" in state["installed"]:
            inventory = await call(home, "delivery", "health")
            if not inventory["idle"] and mode is None:
                return {"disabled": False, "reason": "select --drain or --pause", **inventory}
            snapshot = await call(home, "delivery", "maintenance", mode=mode or "draining")
            if not snapshot["idle"] and mode != "paused":
                return {"disabled": False, **snapshot}
        if "session" in state["installed"]:
            from .session import connection
            async with asyncio.timeout(12):
                info = await call(home, "session", "connect")
                async with connection(info) as client:
                    page = await client.request("thread/loaded/list")
                    if page.get("nextCursor"):
                        return {"disabled": False, "reason": "more threads require inspection"}
                    for thread_id in page["data"]:
                        thread = (await client.request("thread/read", threadId=thread_id,
                                                       includeTurns=False))["thread"]
                        if thread["status"]["type"] not in ("idle", "notLoaded"):
                            return {"disabled": False, "reason": "active thread", "thread_id": thread_id}
        await remove_registered(home, state, Native(home))
        return {"disabled": True, "retained": str(home)}
