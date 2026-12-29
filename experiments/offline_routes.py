"""Linux-only, disposable systemd fixtures and real paused v2 services."""
import asyncio
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from contextlib import closing
import sys
import tempfile
import uuid

from interrupt_v2 import lifecycle, offline
from interrupt_v2.owner import client_access
from interrupt_v2.native import Native
from interrupt_v2.rpc import call
from registration import probe


def locks(root):
    return root / "update.lock", root / "admission.lock", root / "legacy"


def paths(root):
    prefix = "interrupt-drill-" + root.name
    units = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user"
    return [units / (prefix + suffix) for suffix in ("-update.timer", "-delivery.service", "-shared.service")]


async def manager(root, crash):
    def checkpoint(phase):
        if phase == crash:
            os._exit(73)

    home = root / "candidate"
    script = Path(__file__).resolve().parents[1] / "interrupt.py"
    legacy = dict(path=str(root / "config.toml"), command=sys.executable, script=dict(path=str(script)))
    try:
        await offline.rehearse(home, legacy, root / "interrupt-server", paths(root), locks(root), checkpoint)
    except ValueError as exc:
        if crash == "pending" and str(exc) == "legacy work outstanding":
            sys.exit(74)
        raise


async def drill(root):
    home = root / "candidate"
    launcher = root / "interrupt-server"
    old = root / "original"
    old.write_text("#!/bin/sh\nexec /usr/bin/sleep infinity\n")
    old.chmod(0o700)
    launcher.symlink_to(old.name)
    script = Path(__file__).resolve().parents[1] / "interrupt.py"
    config = root / "config.toml"
    config.write_text('[mcp_servers.interrupt]\ncommand = ' + json.dumps(sys.executable)
                      + '\nargs = ' + json.dumps([str(script), "serve"]) + '\n')
    original = config.read_bytes()
    database = root / "legacy/subscriptions.sqlite3"
    database.parent.mkdir()
    for path in locks(root)[:2]:
        path.touch()
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE pending (thread, root, channel, after_id)")
        db.execute("CREATE TABLE delivery_receipts (turn_id)")
        db.execute("INSERT INTO pending VALUES ('fixture', '.', 'invalid', 1)")
    untouched = database.read_bytes()
    units = paths(root)
    ctl = offline.systemctl
    created = []
    try:
        for path in reversed(units):
            path.parent.mkdir(parents=True, exist_ok=True)
            data = ("[Timer]\nOnActiveSec=1d\nUnit=" + units[-1].name + "\n[Install]\nWantedBy=timers.target\n"
                    if path.suffix == ".timer" else
                    '[Service]\nType=exec\nExecStart="' + str(launcher) + '"\n[Install]\nWantedBy=default.target\n')
            with path.open("x") as stream:
                created.append(path)
                stream.write(data)
        ctl("daemon-reload")
        ctl("enable", "--now", *(u.name for u in created))
        snapshot = [offline.inspect_unit(u) for u in units]
        await lifecycle.install(home, os.environ["LAB_CODEX"], paused=True)
        try:
            blocked = subprocess.run([sys.executable, __file__, str(root), "pending"], timeout=30)
            assert blocked.returncode == 74 and database.read_bytes() == untouched
            assert [offline.inspect_unit(u) for u in units] == snapshot and not (home / "offline.json").exists()
            print("PASS: blocked by pending legacy subscription", flush=True)
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("DELETE FROM pending")
            untouched = database.read_bytes()
            for phase in ("disabled", ".timer", ".service", "mcp", "terminal",
                          "terminal-restored", "mcp-restored", "units-restored", "normal"):
                result = subprocess.run([sys.executable, __file__, str(root), phase], timeout=60)
                assert result.returncode == (0 if phase == "normal" else 73), phase
                assert database.read_bytes() == untouched
                if phase != "normal":
                    if phase == "terminal":
                        roles = ("session", "delivery")
                        pids = [(await call(home, r, "health"))["service_pid"] for r in roles]
                        ctl("restart", *(Native(home).name(r) + ".service" for r in roles))
                        for role, pid in zip(roles, pids):
                            assert (await lifecycle.ready(home, role))["service_pid"] != pid
                        await offline.barrier(home)
                    try:
                        with client_access(home):
                            raise AssertionError("interactive access during recovery")
                    except RuntimeError as exc:
                        assert "offline" in str(exc)
                    try:
                        await call(home, "delivery", "maintenance", mode="open")
                    except RuntimeError as exc:
                        assert "offline" in str(exc)
                    else:
                        raise AssertionError("reopened after crash")
                    if phase == "terminal":
                        assert len(await probe(root, config)) == 8
                        assert launcher.resolve() != old
                        assert all(not offline.inspect_unit(u)["active"] for u in units)
                        # Refuse drift before restoring any link or starting old units.
                        candidate = config.read_bytes()
                        config.write_bytes(candidate.replace(b'"full"', b'"local"'))
                        try:
                            await offline.recover(home, locks(root))
                        except ValueError as exc:
                            assert "registration changed" in str(exc)
                        else:
                            raise AssertionError("accepted registration drift")
                        assert launcher.resolve() != old and (home / "offline.json").exists()
                        assert all(not offline.inspect_unit(u)["active"] for u in units)
                        config.write_bytes(candidate)
                        # A later edit must not be lost on rollback.
                        config.write_bytes(config.read_bytes() + b"# retained\n")
                        original += b"# retained\n"
                    assert await offline.recover(home, locks(root))
                assert not await offline.recover(home, locks(root))
                assert [offline.inspect_unit(u) for u in units] == snapshot
                assert os.readlink(launcher) == old.name and config.read_bytes() == original
                assert database.read_bytes() == untouched
                assert (await offline.barrier(home))["backend"]
                print("PASS: restored offline routes after", phase, flush=True)
            assert len(await probe(root, config)) == 5
        finally:
            if (home / "offline.json").exists():
                await offline.recover(home, locks(root))
            assert (await lifecycle.disable(home, "paused"))["disabled"]
    finally:
        for path in created:
            subprocess.run(["systemctl", "--user", "disable", "--now", path.name], capture_output=True)
            path.unlink(missing_ok=True)
        ctl("daemon-reload")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        with tempfile.TemporaryDirectory(prefix=uuid.uuid4().hex, dir=Path.home()) as directory:
            asyncio.run(drill(Path(directory)))
    else:
        asyncio.run(manager(Path(sys.argv[1]), sys.argv[2]))
