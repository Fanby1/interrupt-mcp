"""Linux route transaction for an offline rehearsal. No opening or database restore."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import uuid

from . import registration, preflight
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


async def barrier(home):
    health = await call(home, "delivery", "health")
    if health["state"] != "ready" or health["gate"] != "paused" or not health["idle"]:
        raise ValueError("candidate not paused and idle")
    session = await call(home, "session", "health")
    if (session["state"] != "ready" or session["python"] != health["python"]
            or session["implementation"] != health["implementation"]):
        raise ValueError("candidate not ready")
    return {key: session[key] for key in ("backend", "python", "implementation", "codex_sha256")}


def prepare(home, legacy, launcher, units, identity):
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

    tx = dict(terminal=describe(launcher), old=old, wrapper=describe(wrapper),
              script=describe(Path(legacy["script"]["path"])), identity=identity,
              units=[inspect_unit(path) for path in units],
              registration=registration.plan(home, legacy, identity["python"]))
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


def restore(home, tx, checkpoint):
    systemctl("daemon-reload")
    validate(tx)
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
    checkpoint("units-restored")
    (home / "offline.json").unlink()
    sync(home)
    Path(tx["wrapper"]["path"]).unlink()


async def rehearse(home, legacy, launcher, units, locks, checkpoint):
    """Offline only. Caller must exclude external editors and connected clients."""
    if not units or any(not path.name.startswith("interrupt-drill-") for path in units):
        raise ValueError("only disposable rehearsal services supported")
    with owner(home, "installer"), preflight.admission(*locks) as database:
        inventory = preflight.registry(database)
        if inventory.get("pending") or inventory.get("receipts"):
            raise ValueError("legacy work outstanding")
        if (home / "switch.json").exists() or (home / "offline.json").exists():
            raise ValueError("unfinished transaction")
        identity = await barrier(home)
        tx = prepare(home, legacy, launcher, units, identity)
        try:
            stop(tx, checkpoint)
            validate(tx)
            registration.edit(tx["registration"])
            checkpoint("mcp")
            terminal(tx)
            checkpoint("terminal")
            if await barrier(home) != identity:
                raise ValueError("candidate changed")
        finally:
            await recover_locked(home, tx, checkpoint)


async def recover_locked(home, tx, checkpoint):
    if await barrier(home) != tx["identity"]:
        raise ValueError("candidate changed")
    restore(home, tx, checkpoint)


async def recover(home, locks, checkpoint=lambda phase: None):
    with owner(home, "installer", recovering_routes=True), preflight.admission(*locks):
        path = home / "offline.json"
        if not path.exists():
            return False
        tx = json.loads(registration.read(path))
        await recover_locked(home, tx, checkpoint)
        return True
