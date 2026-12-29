"""Linux v1 to v2 terminal and Desktop cutover with explicit offline and recovery actions."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tomllib

from . import desktop_route, doctor, preflight, provider, registration, session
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
    if "desktop" in clients:
        try:
            route = desktop_route.plan(files["desktop"], Path("/preview"))
            entries["desktop_adapter"] = describe(Path(route["adapter"]))
        except (OSError, ValueError):
            entries["desktop_adapter"] = None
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


def check_clients(home, legacy=None, desktop=False):
    """Check known stdio and Unix endpoints. External clients must also be closed."""
    import psutil
    if legacy:
        socket = preflight.lock_paths()[1].with_name("app.sock")
        paths = {str(p.resolve()) for p in (socket, socket.with_name("app.sock.backend"))}
        for line in Path("/proc/net/unix").read_text().splitlines()[1:]:
            fields = line.split(maxsplit=7)
            if len(fields) == 8 and fields[7] in paths and fields[5] != "01":
                raise ValueError("legacy client connected")
    for proc in psutil.process_iter():
        try:
            if proc.uids().effective != os.getuid():
                continue
            if desktop and proc.name() == "ChatGPT":
                raise ValueError("Desktop still running")
            if not proc.name().startswith("python"):
                continue
            argv = proc.cmdline()
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied as exc:
            raise ValueError("unable to verify clients") from exc
        if legacy and argv[1:] == [legacy["script"]["path"], "serve"]:
            raise ValueError("legacy MCP still running")
        if "interrupt_v2.cli" in argv and str(home) in argv and "mcp" in argv:
            raise ValueError("candidate MCP still running")


async def activate(home, approved):
    from . import offline
    legacy = approved["legacy"]
    entries = legacy["entries"]
    wanted = approved["target"]
    if legacy["clients"] not in (["terminal"], ["terminal", "desktop"]) or len(set(wanted["builds"])) != 1:
        raise ValueError("unverified routes or services")
    identity = dict(backend=wanted["backend"], account=wanted["account"], python=wanted["python"],
                    implementation=wanted["builds"][0], codex_sha256=wanted["binary"])
    if legacy["units"]["shared.service"]["ActiveState"] != "active":
        raise ValueError("legacy service unavailable")
    units = [Path(entries[name]["path"]) for name in ("update.timer", "delivery.service", "shared.service")]
    desktop = None
    if "desktop" in legacy["clients"]:
        desktop = dict(entries["desktop"], legacy_adapter=entries["desktop_adapter"])
    await asyncio.to_thread(check_clients, home, entries["mcp"], bool(desktop))
    if await asyncio.to_thread(routes) != legacy:
        raise ValueError("legacy routes changed")
    await offline.change_locked(home, entries["mcp"], Path(entries["terminal"]["path"]), units,
                                lambda phase: None, activate=True, expected=identity, desktop=desktop)


def review_id(tx, work):
    encoded = json.dumps([tx["id"], work], sort_keys=True).encode()
    return hashlib.sha256(encoded).hexdigest()


async def manage(home, action, review):
    from . import offline
    if action == "recover":
        if not (home / "offline.json").exists():
            return dict(state="no_transaction", blockers=[])
        tx = json.loads(registration.read(home / "offline.json"))
        await asyncio.to_thread(check_clients, home, desktop="desktop" in tx)
        await offline.recover(home, preflight.lock_paths())
        state = "active" if (home / "active-route.json").exists() else "restored"
        return dict(state=state, blockers=[])
    with owner(home, "installer", recovering_routes=True):
        if (home / "offline.json").exists():
            return dict(state="blocked", blockers=["recover_required"])
        tx = json.loads(registration.read(home / "active-route.json"))
        await asyncio.to_thread(check_clients, home, desktop="desktop" in tx)
        offline.verify_new_routes(tx)
        if await offline.barrier(home) != tx["identity"]:
            raise ValueError("candidate changed")
        work = await asyncio.to_thread(offline.effects, home)
        digest = review_id(tx, work)
        if action == "review":
            return dict(state="review_required", blockers=[], review=digest, work=work)
        if not review or review != digest:
            return dict(state="blocked", blockers=["review_changed"])
    await offline.return_to_legacy(home, preflight.lock_paths(), work, transaction=tx["id"])
    return dict(state="restored", blockers=[])


async def assess(home, action, *, clients_closed=False, review=None):
    if not sys.platform.startswith("linux"):
        return dict(state="not_applicable", blockers=["linux_v1_only"])
    if action in ("apply", "recover", "return") and not clients_closed:
        return dict(state="blocked", blockers=["close_clients_first"])
    try:
        if action in ("recover", "review", "return"):
            return await manage(home, action, review)
        return await assess_plan(home, action)
    except Exception as exc:
        known = {"Desktop still running": "desktop_running", "legacy client connected": "legacy_connected", "legacy MCP still running": "legacy_mcp",
                 "candidate MCP still running": "candidate_mcp", "candidate not paused and idle": "pause_and_drain",
                 "disconnect candidate threads before changing routes": "loaded_threads",
                 "candidate changed": "candidate_changed", "legacy work outstanding": "legacy_work",
                 "legacy routes changed": "plan_changed", "legacy service unavailable": "legacy_unavailable"}
        reason = known.get(str(exc), "route_check_failed")
        if (home / "offline.json").exists():
            reason = "recover_required"
        return dict(state="blocked", blockers=[reason], reason=type(exc).__name__)


async def assess_plan(home, action):
    if action not in ("prepare", "check", "rehearse", "apply"):
        raise ValueError("unknown cutover action")
    with owner(home, "installer"):
        first = await snapshot(home, action)
        if action not in ("rehearse", "apply"):
            return first
        if first["blockers"]:
            return dict(first, freeze_attempted=False)
        try:
            with preflight.freeze() as backend:
                approved = {}
                async with asyncio.timeout(30):
                    result = await snapshot(home, action, backend=backend, approved=approved)
                if not result["blockers"] and action == "apply":
                    await activate(home, approved)
                    return dict(state="active", blockers=[], routes=result["routes"], freeze_attempted=True)
                if not result["blockers"]:
                    result["state"] = "rehearsed_idle"
                return dict(result, freeze_attempted=True)
        except (RuntimeError, OSError, ValueError, KeyError, sqlite3.Error) as exc:
            if action == "apply":
                raise
            return dict(state="blocked", blockers=["freeze_unavailable"],
                        freeze_attempted=True, reason=type(exc).__name__)


async def snapshot(home, action, *, backend=None, approved=None):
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
        if clients[client]["state"] != "verified_in_isolation":
            blockers.append(client + "_unverified")
        elif client == "desktop":
            try:
                adapter = legacy["entries"]["desktop_adapter"]
                if not adapter or not os.access(adapter["path"], os.X_OK):
                    raise ValueError("missing Desktop adapter")
                desktop_route.plan(Path(legacy["entries"]["desktop"]["path"]), home / "candidate-desktop-preview")
            except (OSError, ValueError):
                blockers.append("desktop_route_unsupported")
        elif client != "terminal":
            blockers.append(client + "_route_unsupported")
    if action in ("rehearse", "apply"):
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
    if not blockers and approved is not None:
        approved.update(current)
    return dict(state="blocked" if blockers else "snapshot_idle", blockers=blockers,
                routes=legacy["clients"], identity_source=target["provider"],
                plan_matches=current == saved, inventory=inventory)
