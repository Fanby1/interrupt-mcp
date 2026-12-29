"""Local Linux integration using real v1 scripts with isolated unit names."""
import asyncio
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch
import uuid

import offline_routes as lab
from interrupt_v2 import cli, cutover


def invoke(home, *args):
    with patch.object(sys, "argv", ["interrupt", "--home", str(home), "cutover", *args]), redirect_stdout(io.StringIO()) as out:
        cli.main()
        return json.loads(out.getvalue())


async def launch_desktop(root, home, entry):
    import psutil
    import signal
    import shlex

    line, = [line for line in entry.read_text().splitlines() if line.startswith("Exec=")]
    wrapper, field = shlex.split(line[5:])
    assert field == "%U" and Path(wrapper).parent == home and "candidate-desktop-" in wrapper
    env = {key: os.environ[key] for key in ("PATH", "DISPLAY", "XAUTHORITY", "LANG", "USER") if key in os.environ}
    env.update(HOME=str(root), XDG_RUNTIME_DIR=str(root / "runtime"))
    proc = await asyncio.create_subprocess_exec(wrapper, cwd=root, env=env, start_new_session=True,
                                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        async with asyncio.timeout(40):
            while proc.returncode is None:
                for child in psutil.Process(proc.pid).children(recursive=True):
                    try:
                        if any(arg.endswith("/interrupt-desktop-codex") for arg in child.cmdline()):
                            assert child.environ()["INTERRUPT_V2_HOME"] == str(home)
                            print("PASS: switched launcher started installed Desktop adapter", flush=True)
                            return
                    except psutil.NoSuchProcess:
                        continue
                await asyncio.sleep(.25)
            raise RuntimeError("Desktop exited early")
    finally:
        if proc.returncode is None:
            os.killpg(proc.pid, signal.SIGTERM)
            await proc.wait()
            await asyncio.sleep(2)


async def exercise(root):
    home = root / "candidate"
    binary = Path(os.environ["LAB_CODEX"]).resolve(strict=True)
    subprocess.run([sys.executable, str(Path(__file__).with_name("unattended_probe.py")),
                    "--tui", "--record-home", str(home)], check=True, timeout=110)
    proof = os.environ.get("LAB_DESKTOP_RECORD")
    if proof:
        entry = root / ".local/share/applications/chatgpt.desktop"
        entry.parent.mkdir(parents=True, exist_ok=True)
        adapter = Path(__file__).resolve().parents[1] / "bin/codex-desktop-shared"
        original_entry = (root / "chatgpt.desktop").read_bytes().replace(b"/test/codex-desktop-shared", bytes(adapter))
        entry.write_bytes(original_entry)
        (home / "desktop-probe.json").write_bytes(Path(proof).read_bytes())
    prefix = "interrupt-drill-" + root.name + "-"
    config = root / ".config"
    units = config / "systemd/user"
    units.mkdir(parents=True)
    for path in lab.paths(root):
        (units / path.name.replace(prefix, "interrupt-mcp-")).symlink_to(path)
    launcher = root / ".local/bin/interrupt-server"
    launcher.parent.mkdir(parents=True)
    launcher.symlink_to(root / "interrupt-server")
    (root / ".local/lib/interrupt-mcp/codex").symlink_to(binary)
    runtime = root / "runtime/interrupt-mcp"
    runtime.mkdir(parents=True)
    for name in ("app.sock", "app.sock.backend", "app.sock.admission.lock"):
        (runtime / name).symlink_to(root / name)
    # Keep all service actions in the disposable namespace, including recovery.
    allowed = {path.name for path in lab.paths(root)}
    legacy_config = root / ".codex/config.toml"
    original_config = legacy_config.read_bytes()
    script = Path(__file__).resolve().parents[1] / "interrupt.py"
    alias = root / "interrupt.py"
    alias.symlink_to(script)
    legacy_config.write_bytes(original_config.replace(bytes(script), bytes(alias)))
    run = subprocess.run
    user_env = dict(os.environ)

    def show(argv, **kwargs):
        if argv[:2] == ["systemctl", "--user"]:
            if argv[2] in ("show", "list-units"):
                argv = [arg.replace("interrupt-mcp-", prefix) for arg in argv]
            elif argv[2:] != ["daemon-reload"] and not (
                    len(argv) == 4 and argv[2] in ("start", "stop") and argv[3] in allowed):
                raise RuntimeError("refusing non-fixture unit action")
            kwargs["env"] = user_env
        return run(argv, **kwargs)

    real_inspect = lab.offline.inspect_unit

    def mapped_unit(path):
        return real_inspect(path.resolve(strict=True))

    with (patch.dict(os.environ, HOME=str(root), CODEX_HOME=str(root / ".codex"),
                     XDG_RUNTIME_DIR=str(runtime.parent), XDG_CONFIG_HOME=str(config),
                     XDG_DATA_HOME=str(root / ".local/share")),
          patch.object(subprocess, "run", show),
          patch.object(lab.offline, "inspect_unit", mapped_unit)):
        prepared = await cutover.assess(home, "prepare")
        assert prepared["state"] == "snapshot_idle", prepared
        report = await cutover.assess(home, "rehearse")
        assert report["state"] == "rehearsed_idle" and report["freeze_attempted"], report
        assert report["identity_source"] == "provider_profile" and report["plan_matches"]
        assert (await cutover.assess(home, "apply"))["blockers"] == ["close_clients_first"]
        # A connected idle client is enough to make the cutover unsafe.
        from websockets.asyncio.client import unix_connect
        async with unix_connect(str(root / "app.sock")):
            busy = await cutover.assess(home, "apply", clients_closed=True)
            assert busy["blockers"] == ["legacy_connected"], busy
        applied = await asyncio.to_thread(invoke, home, "apply", "--clients-closed")
        assert applied["state"] == "active", applied
        if proof:
            assert applied["routes"] == ["terminal", "desktop"]
            await launch_desktop(root, home, entry)
        assert len(await lab.probe(root, legacy_config)) == 8
        assert (await lab.call(home, "delivery", "health"))["gate"] == "open"
        assert (await cutover.assess(home, "recover", clients_closed=True))["state"] == "no_transaction"
        await lab.call(home, "delivery", "maintenance", mode="paused")
        review = await asyncio.to_thread(invoke, home, "review")
        assert review["state"] == "review_required", review
        stale = await cutover.assess(home, "return", clients_closed=True, review="stale")
        assert stale["blockers"] == ["review_changed"]
        returned = await asyncio.to_thread(invoke, home, "return", "--clients-closed", "--review", review["review"])
        assert returned["state"] == "restored", returned
        if proof:
            assert entry.read_bytes() == original_entry
        assert legacy_config.read_bytes() == original_config.replace(bytes(script), bytes(alias))
        print("PASS: guarded apply, review and explicit return on disposable services", flush=True)
    legacy_config.write_bytes(original_config)
    await lab.verify_legacy(root)
    print("PASS: locked plan matched real isolated services and released public v1 route", flush=True)


async def main(root):
    # Use the point in the drill where v1 has recovered and the test registry is empty.
    original = lab.activation

    async def with_plan(directory, phase):
        if phase == "committed":
            await exercise(directory)
        await original(directory, phase)

    with patch.object(lab, "activation", with_plan):
        await lab.drill(root)


if __name__ == "__main__":
    if not lab.REAL or not __debug__:
        raise SystemExit("Requires LAB_LEGACY=1 and Python assertions")
    with tempfile.TemporaryDirectory(prefix=uuid.uuid4().hex, dir=Path.home()) as folder:
        asyncio.run(main(Path(folder)))
