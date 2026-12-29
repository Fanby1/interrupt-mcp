"""Linux offline route transaction. Forward-only after activation."""
import asyncio
from contextlib import closing
import json
import sqlite3
import os
from pathlib import Path
import shlex
import subprocess
import uuid

from . import desktop_route, preflight, provider, registration, session
from .cutover import describe
from .owner import owner
from .rpc import call
from .runner import save


def systemctl(*args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True,
                          check=True, timeout=30).stdout


def sync(directory):
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def inspect_unit(path):
    props = systemctl("show", path.name, "--property=ActiveState,UnitFileState,FragmentPath,DropInPaths")
    state = dict(line.split("=", 1) for line in props.splitlines())
    if (state["DropInPaths"] or Path(state["FragmentPath"]).resolve(strict=True) != path.resolve(strict=True)
            or state["ActiveState"] not in ("active", "inactive")
            or state["UnitFileState"] not in ("enabled", "disabled", "linked")):
        raise ValueError("unexpected unit state")
    target = "timers.target" if path.suffix == ".timer" else "default.target"
    link = path.parent / (target + ".wants") / path.name
    enabled = state["UnitFileState"] == "enabled"
    if enabled != link.is_symlink() or (enabled and link.resolve(strict=True) != path.resolve(strict=True)):
        raise ValueError("unexpected enablement")
    return dict(file=describe(path), active=state["ActiveState"] == "active",
                link=str(link), dest=os.readlink(link) if enabled else None)


def validate(tx):
    if "desktop" in tx:
        desktop_route.inspect(tx["desktop"])
        adapter = tx["desktop"].get("legacy_adapter")
        if adapter and (describe(Path(adapter["path"])) != adapter or not os.access(adapter["path"], os.X_OK)):
            raise ValueError("legacy Desktop adapter changed")
        wrapper = tx["desktop"]["wrapper"]
        if describe(Path(wrapper["path"])) != wrapper or not os.access(wrapper["path"], os.X_OK):
            raise ValueError("Desktop wrapper changed")
    for item in tx["units"]:
        current = inspect_unit(Path(item["file"]["path"]))
        if current["file"] != item["file"] or current["dest"] not in (None, item["dest"]):
            raise ValueError("unit changed")
    launcher = Path(tx["terminal"]["path"])
    target = launcher.parent / tx["old"]
    if (str(target.resolve(strict=True)) != tx["terminal"]["resolved"]
            or describe(target)["sha256"] != tx["terminal"]["sha256"]
            or any(describe(Path(entry["path"])) != entry for entry in (tx["wrapper"], tx["script"]))):
        raise ValueError("launcher changed")
    if os.readlink(tx["terminal"]["path"]) not in (tx["old"], tx["wrapper"]["path"]):
        raise ValueError("terminal route changed")
    record = tx["registration"]
    registration.replace(registration.read(Path(record["path"])), record["new"], record["old"])


def terminal(tx, rollback=False):
    path = Path(tx["terminal"]["path"])
    old, new = tx["old"], tx["wrapper"]["path"]
    before, after = (new, old) if rollback else (old, new)
    tmp = path.with_name(path.name + "." + Path(new).name)
    if tmp.is_symlink() and os.readlink(tmp) in (old, new):
        tmp.unlink()
    if os.readlink(path) == after:
        return
    if os.readlink(path) != before:
        raise ValueError("terminal route changed")
    tmp.symlink_to(after)
    os.replace(tmp, path)
    sync(path.parent)


def enablement(tx, rollback=False):
    for item in tx["units"]:
        if item["dest"] is None:
            continue
        link = Path(item["link"])
        if link.is_symlink():
            if os.readlink(link) != item["dest"]:
                raise ValueError("enablement changed")
            if not rollback:
                link.unlink()
        elif rollback:
            link.symlink_to(item["dest"])
        sync(link.parent)
    systemctl("daemon-reload")


async def barrier(home, *, committed=False):
    health = await call(home, "delivery", "health")
    if health["state"] != "ready" or health["gate"] not in ("open", "paused"):
        raise ValueError("candidate unavailable")
    if not committed and (health["gate"] != "paused" or not health["idle"]):
        raise ValueError("candidate not paused and idle")
    backend = await call(home, "session", "health")
    if (backend["state"] != "ready" or backend["python"] != health["python"]
            or backend["implementation"] != health["implementation"]):
        raise ValueError("candidate not ready")
    info = await call(home, "session", "connect")
    if info["backend"] != backend["backend"]:
        raise ValueError("backend changed")
    async with asyncio.timeout(10), session.connection(info) as client:
        account = await provider.identity(client, info)
        if not committed:
            loaded = await client.request("thread/loaded/list")
            if loaded["data"] or loaded.get("nextCursor"):
                raise ValueError("disconnect candidate threads before changing routes")
    identity = {key: backend[key] for key in ("backend", "python", "implementation", "codex_sha256")}
    return dict(identity, account=account)


def prepare(home, legacy, launcher, units, identity, backend, desktop=None):
    # The launcher can be referenced by ExecStartPre. Keep the original target intact.
    old = os.readlink(launcher)
    wrapper = home / ("candidate-terminal-" + uuid.uuid4().hex)
    command = shlex.join([identity["python"], "-I", "-m", "interrupt_v2.cli", "--home", str(home)])
    with wrapper.open("x") as stream:
        stream.write('#!/bin/sh\n[ "$1" = connect ] || exit 2\nshift\n'
                     'if [ "$#" = 1 ]; then set -- resume "$1"; elif [ "$#" != 0 ]; then exit 2; fi\n'
                     'exec ' + command + ' connect "$@"\n')
        os.fchmod(stream.fileno(), 0o700)
        stream.flush()
        os.fsync(stream.fileno())

    tx = dict(id=uuid.uuid4().hex, phase="preparing", legacy_backend=backend,
              terminal=describe(launcher), old=old, wrapper=describe(wrapper),
              script=describe(Path(legacy["script"]["path"])), identity=identity,
              units=[inspect_unit(path) for path in units],
              registration=registration.plan(home, legacy, identity["python"]))
    if desktop:
        entry = Path(desktop["path"])
        script = wrapper.with_name("candidate-desktop-" + tx["id"])
        route = desktop_route.plan(entry, script)
        if route["before"] != desktop["sha256"] or describe(entry) != {
                key: desktop[key] for key in ("path", "resolved", "sha256")}:
            raise ValueError("Desktop entry changed")
        if "legacy_adapter" in desktop:
            adapter = desktop["legacy_adapter"]
            if not adapter or adapter["path"] != route["adapter"]:
                raise ValueError("unknown Desktop adapter")
            route["legacy_adapter"] = adapter
        with script.open("x") as stream:
            stream.write('#!/bin/sh\nexec ' + command + ' desktop-open -- "$@"\n')
            os.fchmod(stream.fileno(), 0o700)
            stream.flush()
            os.fsync(stream.fileno())
        tx["desktop"] = dict(route, wrapper=describe(script))
    validate(tx)
    save(home / "offline.json", tx)
    return tx


def stop(tx, checkpoint):
    validate(tx)
    enablement(tx)
    checkpoint("disabled")
    for item in tx["units"]:
        path = Path(item["file"]["path"])
        systemctl("stop", path.name)
        checkpoint(path.suffix)
    for item in tx["units"]:
        current = inspect_unit(Path(item["file"]["path"]))
        if current["active"] or current["dest"]:
            raise ValueError("old unit still available")


async def restore(home, tx, checkpoint):
    systemctl("daemon-reload")
    validate(tx)
    if "desktop" in tx:
        desktop_route.change(tx["desktop"], rollback=True)
        checkpoint("desktop-restored")
    terminal(tx, rollback=True)
    checkpoint("terminal-restored")
    registration.edit(tx["registration"], rollback=True)
    checkpoint("mcp-restored")
    enablement(tx, rollback=True)
    for item in reversed(tx["units"]):
        path = Path(item["file"]["path"])
        if item["active"]:
            systemctl("start", path.name)
        if inspect_unit(path) != item:
            raise ValueError("unit not restored")
    if tx.get("legacy_backend"):
        # The public socket is still gated. Confirm protocol readiness through
        # the old private socket before clearing the durable recovery record.
        backend = Path(tx["legacy_backend"])
        async with asyncio.timeout(35):
            while True:
                try:
                    if backend.with_name("app.sock").is_socket():
                        await preflight.loaded(backend)
                        break
                except OSError:
                    pass
                await asyncio.sleep(.2)
        if any(inspect_unit(Path(item["file"]["path"])) != item for item in tx["units"]):
            raise ValueError("unit changed during recovery")
    if "desktop" in tx and desktop_route.inspect(tx["desktop"])[1] != tx["desktop"]["before"]:
        raise ValueError("Desktop route not restored")
    checkpoint("units-restored")
    if tx["phase"] == "returning":
        (home / "active-route.json").unlink(missing_ok=True)
        sync(home)
    (home / "offline.json").unlink()
    sync(home)
    Path(tx["wrapper"]["path"]).unlink()
    if "desktop" in tx:
        Path(tx["desktop"]["wrapper"]["path"]).unlink()


async def rehearse(home, legacy, launcher, units, locks, checkpoint, *, activate=False, desktop=None):
    """Offline only. Caller must exclude external editors and connected clients."""
    if not units or any(not path.name.startswith("interrupt-drill-") for path in units):
        raise ValueError("only disposable rehearsal services supported")
    with owner(home, "installer"), preflight.admission(*locks) as database:
        inventory = preflight.registry(database)
        if inventory.get("pending") or inventory.get("receipts"):
            raise ValueError("legacy work outstanding")
        await change_locked(home, legacy, launcher, units, checkpoint, activate=activate, desktop=desktop)


async def change_locked(home, legacy, launcher, units, checkpoint, *, activate, expected=None, desktop=None):
    """Requires the installer, old registry, update and admission locks."""
    if any((home / name).exists() for name in ("switch.json", "offline.json", "active-route.json")):
        raise ValueError("unfinished transaction")
    identity = await barrier(home)
    if expected is not None and identity != expected:
        raise ValueError("planned candidate changed")
    backend = str(preflight.lock_paths()[1].with_name("app.sock.backend")) if expected is not None else None
    tx = prepare(home, legacy, launcher, units, identity, backend, desktop)
    try:
        stop(tx, checkpoint)
        validate(tx)
        registration.edit(tx["registration"])
        checkpoint("mcp")
        terminal(tx)
        checkpoint("terminal")
        if "desktop" in tx:
            desktop_route.change(tx["desktop"])
            checkpoint("desktop")
        if await barrier(home) != identity:
            raise ValueError("candidate changed")
        if activate:
            verify_new_routes(tx)
            await verify_desktop(home, tx)
            save(home / "offline.json", dict(tx, phase="committed"))
            checkpoint("committed")
    finally:
        # Even a failed directory fsync may have published the commit.
        durable = json.loads(registration.read(home / "offline.json"))
        await recover_locked(home, durable, checkpoint)


def verify_new_routes(tx):
    validate(tx)
    if "desktop" in tx and desktop_route.inspect(tx["desktop"])[1] != tx["desktop"]["after"]:
        raise ValueError("Desktop no longer points at candidate")
    for item in tx["units"]:
        current = inspect_unit(Path(item["file"]["path"]))
        if current["active"] or current["dest"]:
            raise ValueError("legacy unit reopened")
    if os.readlink(tx["terminal"]["path"]) != tx["wrapper"]["path"]:
        raise ValueError("terminal no longer points at candidate")
    record = tx["registration"]
    text = registration.read(Path(record["path"]))
    if registration.replace(text, record["old"], record["new"]) != text:
        raise ValueError("MCP no longer points at candidate")


async def verify_desktop(home, tx):
    if tx.get("desktop", {}).get("legacy_adapter"):
        from . import doctor, evidence
        services = await doctor.status(home)
        result = await asyncio.to_thread(evidence.report, home, services, "desktop")
        if result["state"] != "verified_in_isolation":
            raise ValueError("Desktop evidence changed")


async def recover_locked(home, tx, checkpoint):
    if tx["phase"] == "committed":
        verify_new_routes(tx)
        await verify_desktop(home, tx)
        if await barrier(home, committed=True) != tx["identity"]:
            raise ValueError("candidate changed")
        result = await call(home, "delivery", "maintenance", mode="open", route=tx["id"])
        if result["gate"] != "open":
            raise RuntimeError("activation incomplete")
        checkpoint("opened")
        os.replace(home / "offline.json", home / "active-route.json")
        sync(home)
    elif tx["phase"] in ("preparing", "returning"):
        identity = (await verify_review(home, tx["reviewed"])
                    if tx["phase"] == "returning" else await barrier(home))
        if identity != tx["identity"]:
            raise ValueError("candidate changed")
        await restore(home, tx, checkpoint)
    else:
        raise ValueError("unknown route transaction phase")


async def recover(home, locks, checkpoint=lambda phase: None):
    with owner(home, "installer", recovering_routes=True), preflight.admission(*locks) as database:
        path = home / "offline.json"
        if not path.exists():
            return False
        inventory = preflight.registry(database)
        if inventory.get("pending") or inventory.get("receipts"):
            raise ValueError("legacy work outstanding")
        tx = json.loads(registration.read(path))
        await recover_locked(home, tx, checkpoint)
        return True


def effects(home):
    """Read every result, including finished work beyond the CLI's listing limit."""
    uri = (home / "control.sqlite").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
        db.execute("BEGIN")
        if db.execute("SELECT value FROM service_meta WHERE key='gate'").fetchone() != ("paused",):
            raise ValueError("pause before reviewing work")
        return {table: [list(row) for row in db.execute(f"SELECT {fields} FROM {table} ORDER BY 1")]
                for table, fields in (("runs", "run_id,status,exit_code"),
                                      ("watches", "watch_id,status,delivery_id"),
                                      ("deliveries", "delivery_id,status,turn_id"))}


async def verify_review(home, reviewed):
    identity = await barrier(home)
    if await asyncio.to_thread(effects, home) != reviewed:
        raise ValueError("review candidate work before return")
    return identity


async def return_to_legacy(home, locks, reviewed, checkpoint=lambda phase: None, *, transaction=None):
    """Separate operator decision after activation. Never invoked by forward recovery."""
    with owner(home, "installer", recovering_routes=True), preflight.admission(*locks) as database:
        if (home / "offline.json").exists():
            raise ValueError("unfinished transaction")
        tx = json.loads(registration.read(home / "active-route.json"))
        if transaction is not None and transaction != tx["id"]:
            raise ValueError("activation changed")
        if tx["phase"] != "committed" or (home / "switch.json").exists():
            raise ValueError("unexpected route state")
        inventory = preflight.registry(database)
        if inventory.get("pending") or inventory.get("receipts"):
            raise ValueError("legacy work outstanding")
        verify_new_routes(tx)
        if await verify_review(home, reviewed) != tx["identity"]:
            raise ValueError("candidate changed")
        returning = dict(tx, phase="returning", reviewed=reviewed)
        save(home / "offline.json", returning)
        checkpoint("returning")
        await recover_locked(home, returning, checkpoint)
