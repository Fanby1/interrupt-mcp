"""Local Linux integration using real v1 scripts with isolated unit names."""
import asyncio
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch
import uuid

import offline_routes as lab
from interrupt_v2 import cutover


async def exercise(root):
    home = root / "candidate"
    binary = Path(os.environ["LAB_CODEX"]).resolve(strict=True)
    subprocess.run([sys.executable, str(Path(__file__).with_name("unattended_probe.py")),
                    "--tui", "--record-home", str(home)], check=True, timeout=110)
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
    # Map only read-only discovery calls. Never start, stop or enumerate the
    # normal user's interrupt units in the temporary discovery environment.
    run = subprocess.run
    user_env = dict(os.environ)

    def show(argv, **kwargs):
        if argv[:2] == ["systemctl", "--user"]:
            assert argv[2] in ("show", "list-units")
            argv = [arg.replace("interrupt-mcp-", prefix) for arg in argv]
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
