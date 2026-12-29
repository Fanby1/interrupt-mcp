"""Linux-only, disposable systemd fixtures and real paused v2 services."""
import asyncio
import json
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
from contextlib import closing
import sys
import tempfile
import uuid

from interrupt_v2 import lifecycle, offline, preflight
from interrupt_v2.owner import client_access
from interrupt_v2.native import Native
from interrupt_v2.rpc import call
from registration import probe


REAL = os.environ.get("LAB_LEGACY") == "1"


def locks(root):
    return (root / ".local/lib/interrupt-mcp/update.lock", root / "app.sock.admission.lock",
            root / ".local/state/interrupt-mcp")


def legacy_script(root):
    repo = Path(__file__).resolve().parents[1]
    if not (repo / ".venv/bin/python").is_file():
        raise RuntimeError("v1 requires its original repository virtual environment")
    env = {"HOME": root, "CODEX_HOME": root / ".codex", "INTERRUPT_STATE_DIR": locks(root)[2],
           "INTERRUPT_MANAGED_GATEWAY": 1, "INTERRUPT_APP_SERVER_SOCKET": root / "app.sock",
           "INTERRUPT_CODEX_BINARY": os.environ["LAB_CODEX"]}
    return ("#!/bin/sh\nset -eu\n" + "".join(f"export {k}={shlex.quote(str(v))}\n" for k, v in env.items())
            + 'if [ "$1" = shared ]; then exec ' + shlex.quote(str(repo / "bin/start-shared-server"))
            + '; fi\nexec ' + shlex.quote(str(repo / "bin/interrupt-server")) + ' "$@"\n')


async def verify_legacy(root):
    async with asyncio.timeout(20):
        while True:
            try:
                assert await preflight.loaded(root / "app.sock") == {}
                return
            except OSError:
                await asyncio.sleep(.2)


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
    legacy = dict(path=str(root / ".codex/config.toml"), command=sys.executable, script=dict(path=str(script)))
    try:
        await offline.rehearse(home, legacy, root / "interrupt-server", paths(root), locks(root), checkpoint)
    except ValueError as exc:
        if crash == "pending" and str(exc) == "legacy work outstanding":
            sys.exit(74)
        raise


async def drill(root):
    (root / ".codex").mkdir(mode=0o700)
    home = root / "candidate"
    launcher = root / "interrupt-server"
    old = root / "original"
    old.write_text(legacy_script(root) if REAL else "#!/bin/sh\nexec /usr/bin/sleep infinity\n")
    old.chmod(0o700)
    launcher.symlink_to(old.name)
    script = Path(__file__).resolve().parents[1] / "interrupt.py"
    config = root / ".codex/config.toml"
    config.write_text('[mcp_servers.interrupt]\ncommand = ' + json.dumps(sys.executable)
                      + '\nargs = ' + json.dumps([str(script), "serve"]) + '\n')
    original = config.read_bytes()
    database = locks(root)[2] / "subscriptions.sqlite3"
    database.parent.mkdir(parents=True)
    for path in locks(root)[:2]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    # Create the v1 schema only under the disposable HOME.
    subprocess.run([sys.executable, "-c", "import subscriptions\nwith subscriptions.registry(): pass"],
                   env={"HOME": str(root)}, cwd=script.parent, check=True, timeout=10)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("INSERT INTO pending VALUES ('fixture', '.', 'invalid', 'invalid', 1)")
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
            if REAL and path.suffix == ".service":
                start = f'ExecStart="{launcher}"'
                if path == units[-1]:
                    data = data.replace(start, f'ExecStartPre="{launcher}" activate-update\n{start} shared')
                else:
                    data = data.replace(start, start + " restore-deliveries")
            with path.open("x") as stream:
                created.append(path)
                stream.write(data)
        ctl("daemon-reload")
        ctl("enable", "--now", *(u.name for u in created))
        if REAL:
            await verify_legacy(root)
            # Only the isolated queued path can be activated. A held update lock must prevent it.
            queued = locks(root)[0].with_name("codex-next")
            queued.symlink_to(Path(os.environ["LAB_CODEX"]).resolve(strict=True))
        snapshot = [offline.inspect_unit(u) for u in units]
        await lifecycle.install(home, os.environ["LAB_CODEX"], paused=True)
        try:
            blocked = subprocess.run([sys.executable, __file__, str(root), "pending"], timeout=30)
            assert blocked.returncode == 74 and database.read_bytes() == untouched
            assert [offline.inspect_unit(u) for u in units] == snapshot and not (home / "offline.json").exists()
            print("PASS: blocked by pending legacy subscription", flush=True)
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("DELETE FROM pending")
                db.execute("INSERT INTO delivery_receipts(socket, thread, turn_id) VALUES ('test', 'test', 'old')")
            receipt = database.read_bytes()
            blocked = subprocess.run([sys.executable, __file__, str(root), "pending"], timeout=30)
            assert blocked.returncode == 74 and database.read_bytes() == receipt
            assert [offline.inspect_unit(u) for u in units] == snapshot and not (home / "offline.json").exists()
            print("PASS: blocked by unresolved legacy receipt", flush=True)
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("DELETE FROM delivery_receipts")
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
                if REAL:
                    await verify_legacy(root)
                    assert queued.is_symlink()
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
            subprocess.run(["systemctl", "--user", "reset-failed", path.name], capture_output=True)
            path.unlink(missing_ok=True)
        ctl("daemon-reload")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        with tempfile.TemporaryDirectory(prefix=uuid.uuid4().hex, dir=Path.home()) as directory:
            asyncio.run(drill(Path(directory)))
    else:
        asyncio.run(manager(Path(sys.argv[1]), sys.argv[2]))
