"""Read-only capability report. Do not infer a verified client from a live socket."""
import asyncio
import os
import shutil
import sys

from .rpc import call
from . import evidence


async def status(home):
    async def health(name):
        try:
            async with asyncio.timeout(4):
                return await call(home, name, "health")
        except Exception as exc:
            return dict(state="unavailable", reason=type(exc).__name__)

    names = ["delivery", "session"]
    return dict(zip(names, await asyncio.gather(*(health(n) for n in names))))


async def doctor(home, mode="full"):
    if mode == "local":
        from watchdog.observers import Observer
        return dict(mode=mode, profile=str(home), writable=os.access(home, os.W_OK),
                    notifier=Observer.__name__, python=sys.version.split()[0])
    tools = {"darwin": ["launchctl"], "win32": ["powershell.exe"]}.get(
        sys.platform, ["systemctl", "systemd-run"])
    report = dict(platform=sys.platform, python=sys.version.split()[0], profile=str(home),
                  writable=os.access(home, os.W_OK), tools={name: bool(shutil.which(name)) for name in tools},
                  client_route="unverified", approval_route="unverified",
                  goal_activation="blocked_no_conditional_update", services=await status(home))
    report["clients"] = {"terminal": await asyncio.to_thread(evidence.report, home, report["services"]),
                         "vscode": {"state": "unverified"}, "desktop": {"state": "unverified"}}
    if os.name == "posix":
        report["private"] = home.stat().st_uid == os.getuid() and not home.stat().st_mode & 0o077
    if report["services"]["session"]["state"] == "ready":
        from .session import connection
        try:
            async with asyncio.timeout(6):
                info = await call(home, "session", "connect")
                async with connection(info) as client:
                    from .provider import identity, WrongTarget
                    report["identity_source"] = "provider_profile" if info.get("provider") else "chatgpt"
                    try:
                        await identity(client, info)
                        report["binding_available"] = True
                    except WrongTarget:
                        report["binding_available"] = False
                    report["account_identifiable"] = not info.get("provider") and report["binding_available"]
                    threads = await client.request("thread/loaded/list")
                    report["loaded_threads"] = len(threads["data"])
                    report["additional_threads"] = bool(threads.get("nextCursor"))
        except Exception as exc:
            report["backend_error"] = type(exc).__name__
    return report
