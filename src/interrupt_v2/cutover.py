"""Linux v1 to v2 planning. No route changes or operational authorization."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tomllib

from . import doctor, preflight, provider, registration, session
from .owner import owner
from .rpc import call
from .runner import save


def describe(path):
    if not path.exists() and not path.is_symlink():
        return None
    if not path.is_file():
        raise ValueError("unreadable client entry")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return dict(path=str(path), resolved=str(path.resolve(strict=True)), sha256=digest)


def unit_states():
    states = {}
    for name in ("shared.service", "delivery.service", "update.timer"):
        unit = "interrupt-mcp-" + name
        result = subprocess.run(["systemctl", "--user", "show", unit,
                                 "--property=ActiveState,UnitFileState,FragmentPath"],
                                capture_output=True, text=True, timeout=5, check=True)
        values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        if not values.get("ActiveState") or not values.get("UnitFileState"):
            raise ValueError("incomplete legacy unit state")
        states[name] = values
    return states


def routes():
    user = Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or user / ".config")
    local = Path(os.environ.get("XDG_DATA_HOME") or user / ".local/share")
    units = config / "systemd/user"
    files = {"terminal": user / ".local/bin/interrupt-server",
             "desktop": local / "applications/chatgpt.desktop",
             "vscode": config / "Code/User/settings.json",
             "codex": user / ".local/lib/interrupt-mcp/codex"}
    for name in ("shared.service", "delivery.service", "update.timer", "update.service"):
        files[name] = units / ("interrupt-mcp-" + name)
    entries = {name: describe(path) for name, path in files.items()}
    clients = ["terminal"]
    for name, marker in (("desktop", "codex-desktop-shared"), ("vscode", "codex-shared")):
        if entries[name] and marker in files[name].read_text(encoding="utf8"):
            clients.append(name)
    # Extract only the known legacy argv. Never copy provider or other MCP secrets.
    path = Path(os.environ.get("CODEX_HOME") or user / ".codex") / "config.toml"
    registration = tomllib.loads(path.read_text(encoding="utf8")).get("mcp_servers", {}).get("interrupt", {})
    args = registration.get("args", [])
    command = Path(registration.get("command", ""))
    if (set(registration) != {"command", "args"} or not command.is_absolute()
            or not command.is_file() or not isinstance(args, list) or len(args) != 2
            or args[1] != "serve" or not Path(args[0]).is_absolute()
            or Path(args[0]).name != "interrupt.py" or not Path(args[0]).is_file()):
        raise ValueError("unrecognized legacy registration")
    entries["mcp"] = dict(path=str(path), command=str(command), script=describe(Path(args[0])), action="serve")
    for name in ("terminal", "codex", "shared.service", "delivery.service"):
        if not entries[name]:
            raise ValueError("incomplete legacy installation")
    states = unit_states()
    for name, state in states.items():
        if not entries[name] or Path(state["FragmentPath"]).resolve(strict=True) != Path(entries[name]["resolved"]):
            raise ValueError("unexpected legacy unit")
    return dict(entries=entries, clients=clients, units=states)


async def candidate(home):
    report = await doctor.doctor(home)
    services = report["services"]
    if any(s["state"] != "ready" for s in services.values()):
        raise ValueError("services unavailable")
    if services["delivery"]["gate"] != "paused" or not services["delivery"]["idle"]:
        raise ValueError("candidate must be paused and idle")
    manifest = json.loads((home / "services.json").read_text(encoding="utf8"))
    if manifest["installed"] != ["session", "delivery"] or any(
            Path(s["python"]) != Path(manifest["python"]) for s in services.values()):
        raise ValueError("unexpected service registration")
    if not report.get("binding_available") or report.get("loaded_threads") != 0 or report.get("additional_threads"):
        raise ValueError("candidate requires verified identity and no loaded threads")
    info = await call(home, "session", "connect")
    async with session.connection(info) as client:
        account = await provider.identity(client, info)
    if info["backend"] != services["session"]["backend"]:
        raise ValueError("backend changed")
    return dict(backend=info["backend"], account=account, provider=report["identity_source"],
                python=manifest["python"], binary=services["session"]["codex_sha256"],
                builds=[services[role]["implementation"] for role in ("session", "delivery")]), report["clients"]


async def assess(home, action):
    if not sys.platform.startswith("linux"):
        return dict(state="not_applicable", blockers=["linux_v1_only"])
    if action not in ("prepare", "check", "rehearse"):
        raise ValueError("unknown cutover action")
    with owner(home, "installer"):
        first = await snapshot(home, action)
        if action != "rehearse":
            return first
        if first["blockers"]:
            return dict(first, freeze_attempted=False)
        try:
            with preflight.freeze() as backend:
                async with asyncio.timeout(30):
                    result = await snapshot(home, action, backend=backend)
                if not result["blockers"]:
                    result["state"] = "rehearsed_idle"
                return dict(result, freeze_attempted=True)
        except (RuntimeError, OSError, ValueError, KeyError, sqlite3.Error) as exc:
            return dict(state="blocked", blockers=["freeze_unavailable"],
                        freeze_attempted=True, reason=type(exc).__name__)


async def snapshot(home, action, *, backend=None):
    plan = home / "cutover-plan.json"
    if (home / "switch.json").exists():
        return dict(state="blocked", blockers=["unfinished_switch"])
    try:
        legacy = await asyncio.to_thread(routes)
    except (ValueError, OSError, TypeError, AttributeError, KeyError, subprocess.SubprocessError):
        return dict(state="blocked", blockers=["legacy_routes_unverified"])
    try:
        async with asyncio.timeout(20):
            target, clients = await candidate(home)
    except Exception as exc:
        return dict(state="blocked", blockers=["candidate_unverified"], reason=type(exc).__name__)
    current = dict(version=1, legacy=legacy, target=target)
    if plan.is_symlink():
        return dict(state="blocked", blockers=["invalid_plan_path"])
    if action == "prepare" and not plan.exists():
        save(plan, current)
    try:
        saved = json.loads(plan.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return dict(state="blocked", blockers=["missing_or_invalid_plan"])
    blockers = []
    if saved != current:
        blockers.append("plan_changed")
    for client in legacy["clients"]:
        if client != "terminal" or clients[client]["state"] != "verified_in_isolation":
            blockers.append(client + "_unverified")
    if action == "rehearse":
        try:
            registration.plan(home, legacy["entries"]["mcp"], target["python"])
            launcher = Path(legacy["entries"]["terminal"]["path"])
            if not launcher.is_symlink() or not os.access(launcher, os.X_OK):
                raise ValueError("unsupported terminal launcher")
            from .offline import inspect_unit
            for name, state in legacy["units"].items():
                unit = await asyncio.to_thread(inspect_unit, Path(legacy["entries"][name]["path"]))
                if (unit["active"] != (state["ActiveState"] == "active")
                        or bool(unit["dest"]) != (state["UnitFileState"] == "enabled")):
                    raise ValueError("unit changed")
        except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
            blockers.append("route_not_reversible")
    inventory = await preflight.inspect(backend=backend, audit=backend is None)
    blockers.extend(inventory["blockers"])
    return dict(state="blocked" if blockers else "snapshot_idle", blockers=blockers,
                routes=legacy["clients"], identity_source=target["provider"],
                plan_matches=current == saved, inventory=inventory)
