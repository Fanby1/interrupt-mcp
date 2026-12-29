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

from interrupt_v2 import events, lifecycle, offline, preflight, provider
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
        if crash == "returning":
            await offline.return_to_legacy(home, locks(root), offline.effects(home), checkpoint)
            return
        await offline.rehearse(home, legacy, root / "interrupt-server", paths(root), locks(root), checkpoint,
                                activate=crash in ("committed", "opened"),
                                desktop=offline.describe(root / "chatgpt.desktop"))
    except ValueError as exc:
        if crash == "pending" and str(exc) == "legacy work outstanding":
            sys.exit(74)
        raise


async def activation(root, phase):
    home = root / "candidate"
    before = offline.effects(home)
    proc = subprocess.run([sys.executable, __file__, str(root), phase], timeout=60)
    assert proc.returncode == 73
    journal = json.loads((home / "offline.json").read_text())
    assert journal["phase"] == "committed"
    offline.verify_new_routes(journal)
    assert "fixture-only" not in (home / "offline.json").read_text()
    if phase == "committed":
        source = root / "test-provider.toml"
        original = source.read_bytes()
        try:
            source.write_bytes(original.replace(b"fixture-only", b"changed"))
            try:
                await offline.recover(home, locks(root))
            except RuntimeError as exc:
                assert "provider" in str(exc)
            else:
                raise AssertionError("opened with changed credentials")
            assert (home / "offline.json").exists()
            print("PASS: provider drift blocked committed activation", flush=True)
        finally:
            source.write_bytes(original)
    assert (await call(home, "delivery", "health"))["gate"] == ("open" if phase == "opened" else "paused")
    config = root / ".codex/config.toml"
    marker, release = root / "starts", root / "finish"
    request = dict(job="demo", params={"phase": phase}, request_id=phase)
    if phase == "opened":
        request["job"] = "held"
        worker = root / "held.py"
        worker.write_text("""import sys, time
from pathlib import Path
marker, release = map(Path, sys.argv[1:])
with marker.open("a") as stream:
    stream.write("started\\n")
deadline = time.monotonic() + 60
while not release.exists():
    if time.monotonic() >= deadline:
        raise TimeoutError()
    time.sleep(.1)
import interrupt_v2.demo
""")
        job = [sys.executable, "-I", str(worker), str(marker), str(release)]
        (home / "jobs.json").write_text(json.dumps({"held": job}))
        accepted = await probe(root, config, start=request)
        async with asyncio.timeout(30):
            while not marker.exists():
                await asyncio.sleep(.1)
    assert await offline.recover(home, locks(root))
    assert not await offline.recover(home, locks(root))
    offline.verify_new_routes(journal)
    assert (await call(home, "delivery", "health"))["gate"] == "open"
    run = await probe(root, config, start=request)
    if phase == "opened":
        assert run == accepted
    try:
        await offline.return_to_legacy(home, locks(root), before)
    except ValueError as exc:
        assert "not paused" in str(exc)
    else:
        raise AssertionError("returned while open")
    if phase == "opened":
        paused = await call(home, "delivery", "maintenance", mode="paused")
        assert not paused["idle"]
        try:
            await offline.return_to_legacy(home, locks(root), offline.effects(home))
        except ValueError as exc:
            assert "not paused and idle" in str(exc)
        else:
            raise AssertionError("returned with a live worker")
        release.touch()
    async with asyncio.timeout(45):
        while True:
            state = await call(home, "delivery", "run_get", run_id=run["run_id"])
            if state["status"] == "completed":
                break
            assert state["status"] in ("pending", "launching", "running")
            await asyncio.sleep(.25)
    await call(home, "delivery", "maintenance", mode="paused")
    try:
        await call(home, "delivery", "maintenance", mode="open", route=journal["id"])
    except RuntimeError as exc:
        assert "stale route" in str(exc)
    else:
        raise AssertionError("stale activation accepted")
    try:
        await offline.return_to_legacy(home, locks(root), before)
    except ValueError as exc:
        assert "review candidate work" in str(exc)
    else:
        raise AssertionError("unreviewed work ignored")
    after = offline.effects(home)
    assert sorted(before["runs"] + [[run["run_id"], "completed", 0]]) == after["runs"]
    if phase == "opened":
        assert marker.read_text().splitlines() == ["started"]
        proc = subprocess.run([sys.executable, __file__, str(root), "returning"], timeout=60)
        assert proc.returncode == 73
        assert await offline.recover(home, locks(root))
    else:
        await offline.return_to_legacy(home, locks(root), after)
    assert not (home / "active-route.json").exists() and offline.effects(home) == after
    assert await call(home, "delivery", "run_start", **request) == run
    first = events.read(home / "channels", run["channel_id"], 0, None)
    assert first["payload"] == request["params"]
    assert events.read(home / "channels", run["channel_id"], first["seq"], None) is None
    print("PASS: forward recovery, one retained run, reviewed return after", phase, flush=True)


async def drill(root):
    (root / ".codex").mkdir(mode=0o700)
    home = root / "candidate"
    desktop = root / "chatgpt.desktop"
    desktop.write_text('[Desktop Entry]\nType=Application\nName=ChatGPT\n'
                       'Exec=/usr/bin/env "CODEX_CLI_PATH=/test/codex-desktop-shared" /usr/bin/chatgpt %U\n')
    original_desktop = desktop.read_bytes()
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
        home.mkdir(mode=0o700)
        source = root / "test-provider.toml"
        source.write_text('model_provider="fixture"\nmodel="gpt-5.4"\n[model_providers.fixture]\n'
                          'base_url="https://fixture.invalid/v1"\nexperimental_bearer_token="fixture-only"\n')
        provider.configure(home, source)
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
            for phase in ("disabled", ".timer", ".service", "mcp", "terminal", "desktop", "desktop-restored",
                          "terminal-restored", "mcp-restored", "units-restored", "normal"):
                result = subprocess.run([sys.executable, __file__, str(root), phase], timeout=60)
                assert result.returncode == (0 if phase == "normal" else 73), phase
                assert database.read_bytes() == untouched
                if phase == "desktop":
                    updated = desktop.read_bytes()
                    assert b"candidate-desktop-" in updated
                    desktop.write_bytes(updated + b"# other edit\n")
                    try:
                        await offline.recover(home, locks(root))
                    except ValueError as exc:
                        assert "Desktop entry changed" in str(exc)
                    else:
                        raise AssertionError("recovered over Desktop edit")
                    assert launcher.resolve() != old and (home / "offline.json").exists()
                    assert desktop.read_bytes() == updated + b"# other edit\n"
                    desktop.write_bytes(updated)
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
                assert desktop.read_bytes() == original_desktop
                assert [offline.inspect_unit(u) for u in units] == snapshot
                if REAL:
                    await verify_legacy(root)
                    assert queued.is_symlink()
                assert os.readlink(launcher) == old.name and config.read_bytes() == original
                assert database.read_bytes() == untouched
                assert (await offline.barrier(home))["backend"]
                print("PASS: restored offline routes after", phase, flush=True)
            for phase in ("committed", "opened"):
                await activation(root, phase)
                assert desktop.read_bytes() == original_desktop
                assert [offline.inspect_unit(u) for u in units] == snapshot
                assert database.read_bytes() == untouched and config.read_bytes() == original
                if REAL:
                    await verify_legacy(root)
                    assert queued.is_symlink()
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
