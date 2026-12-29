"""Profile-local, side-by-side releases. Never restore old event or receipt data."""
import asyncio
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import uuid
import venv

from . import lifecycle
from .native import Native
from .owner import owner
from .rpc import call
from .runner import save


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


def probe(python):
    result = subprocess.run([python, "-I", "-c", """
import json,sys
from importlib.metadata import version
from interrupt_v2 import cli, service, session, control, rpc
from mcp.server.fastmcp import FastMCP
print(json.dumps(dict(version=version('interrupt-mcp'), protocol=rpc.VERSION,
                      schema=control.SCHEMA_VERSION, python=sys.executable)))
"""], check=True, stdout=subprocess.PIPE, timeout=30)
    return json.loads(result.stdout)


def stage(home, source):
    source = Path(source).resolve(strict=True)
    if source.suffix != ".whl" or not source.name.startswith("interrupt_mcp-"):
        raise ValueError("expected a trusted interrupt_mcp wheel")
    release = uuid.uuid4().hex
    directory = home / "releases" / release
    directory.mkdir(parents=True, mode=0o700)
    wheel = directory / source.name
    wheel.write_bytes(source.read_bytes())
    venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(directory / "env")
    python = directory / "env" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run([sys.executable, "-I", "-X", "utf8", "-m", "pip", "--python", str(python),
                    "install", "--no-input", "--disable-pip-version-check", str(wheel)],
                   env=dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8"),
                   stdout=sys.stderr, check=True, timeout=300)
    info = probe(str(python))
    info.update(release=release, sha256=hashlib.sha256(wheel.read_bytes()).hexdigest())
    save(directory / "release.json", info)
    return info


def candidate(home, release):
    if uuid.UUID(release).hex != release:
        raise ValueError("invalid release")
    directory = home / "releases" / release
    info = load(directory / "release.json")
    if info["release"] != release or not Path(info["python"]).absolute().is_relative_to(directory):
        raise ValueError("invalid release metadata")
    return info["python"]


def backup(home, dest):
    with closing(sqlite3.connect((home / "control.sqlite").as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(dest)) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("control backup failed verification")


async def replace(home, state, python, backend):
    native = Native(home)
    manifest = home / "services.json"
    # A previous installer may have died between the native operation and
    # updating services.json. Both roles belong to this established profile.
    for role in ("delivery", "session"):
        await asyncio.to_thread(native.remove, role, True)
        if role in state["installed"]:
            state["installed"].remove(role)
        save(manifest, state)
    state["python"] = python
    for role in ("session", "delivery"):
        argv = lifecycle.invocation(home, role, state["codex"])
        argv[0] = python
        await asyncio.to_thread(native.install, role, argv, True)
        state["installed"].append(role)
        save(manifest, state)
        health = await lifecycle.ready(home, role)
        if Path(health["python"]) != Path(python):
            raise RuntimeError("unexpected service interpreter")
        if role == "session" and health["backend"] != backend:
            raise RuntimeError("backend identity changed")
        if role == "delivery" and health["gate"] != "paused":
            raise RuntimeError("maintenance barrier lost")


async def switch(home, release=None, *, recover=False):
    journal = home / "switch.json"
    previous = home / "previous.json"
    with owner(home, "installer"):
        state = load(home / "services.json")
        if recover:
            tx = load(journal)
            if tx["phase"] == "committed":
                # Activation may have reached the outside world. Finish forward only.
                await finish(home, tx)
                return {"recovered": "committed"}
            if tx["phase"] == "replacing":
                await replace(home, state, tx["old"], tx["backend"])
            elif tx["phase"] != "freezing":
                raise RuntimeError("unrecognized maintenance phase")
            await call(home, "delivery", "maintenance", mode=tx["gate"])
            journal.unlink()
            return {"recovered": "previous"}
        if journal.exists():
            raise ValueError("unfinished switch: run recover")
        target = candidate(home, release) if release else load(previous)["python"]
        old = state["python"]
        if state["installed"] != ["session", "delivery"]:
            raise ValueError("incomplete service registration")
        if Path(target) == Path(old):
            raise ValueError("already active")
        current, new = await asyncio.gather(*(asyncio.to_thread(probe, p) for p in (old, target)))
        if any(current[k] != new[k] for k in ("protocol", "schema")):
            raise ValueError("incompatible control schema or protocol")
        session = await call(home, "session", "health")
        health = await call(home, "delivery", "health")
        if any(Path(h["python"]) != Path(old) or h["state"] != "ready" for h in (session, health)):
            raise RuntimeError("registered service identity mismatch")
        tx = dict(old=old, new=target, backend=session["backend"], gate=health["gate"],
                  phase="freezing", backup="control-" + uuid.uuid4().hex + ".sqlite")
        save(journal, tx)
        try:
            snapshot = await call(home, "delivery", "maintenance", mode="paused")
            if snapshot["pending"]["deliveries"] or snapshot["pending"]["runs"].get("launching"):
                raise ValueError("unresolved delivery or launch")
            await lifecycle.check_threads(home)
            await asyncio.to_thread(backup, home, home / tx["backup"])
            tx["phase"] = "replacing"
            save(journal, tx)
            await replace(home, state, target, tx["backend"])
        except BaseException:
            if tx["phase"] == "replacing":
                await replace(home, state, old, tx["backend"])
            await call(home, "delivery", "maintenance", mode=tx["gate"])
            journal.unlink()
            raise
        tx["phase"] = "committed"
        save(journal, tx)
        await finish(home, tx)
        return dict(active=new, previous=current, backup=tx["backup"])


async def finish(home, tx):
    session = await lifecycle.ready(home, "session")
    delivery = await lifecycle.ready(home, "delivery")
    if session["backend"] != tx["backend"] or any(
            Path(info["python"]) != Path(tx["new"]) for info in (session, delivery)):
        raise RuntimeError("candidate identity mismatch; maintenance retained")
    save(home / "previous.json", {"python": tx["old"]})
    save(home / "active.json", {"python": tx["new"]})
    await call(home, "delivery", "maintenance", mode=tx["gate"])
    (home / "switch.json").unlink()
