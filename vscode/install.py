"""Install bundled Local or Full MCP in a private, per-host environment."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib
import venv

NAME = "interrupt-local"
WHEELS = Path(__file__).resolve().parent / "wheels"


def lock(handle):
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def run(*args):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=240, cwd=Path.home(), text=True, encoding="utf8").stdout


def prepare(env, python):
    if not env.exists():
        app, = WHEELS.glob("interrupt_mcp-*.whl")
        pip, = WHEELS.glob("pip-*.whl")
        env.mkdir(mode=0o700)
        try:
            venv.EnvBuilder(with_pip=False).create(env)
            run(python, "-I", "-c",
                "import sys,runpy;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('pip',run_name='__main__')",
                pip, "--isolated", "--disable-pip-version-check", "install", "--no-input",
                "--only-binary=:all:", app)
            run(python, "-I", "-c", "import interrupt_v2.local, mcp, watchdog")
            (env / ".ready").touch()
        except BaseException:
            shutil.rmtree(env)
            raise
    if not (env / ".ready").is_file() or not python.is_file():
        return False
    return True


def full(root, binary):
    env = root / "venv"
    scripts = env / ("Scripts" if os.name == "nt" else "bin")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    if not prepare(env, python):
        return "incomplete"
    cli = scripts / ("interrupt.exe" if os.name == "nt" else "interrupt")
    adapter = cli.with_name("interrupt-codex" + cli.suffix)
    profile = Path(os.getenv("INTERRUPT_V2_HOME") or run(
        python, "-I", "-c", "from platformdirs import user_state_path; print(user_state_path('interrupt-v2', appauthor=False))"
    ).strip())
    if not profile.is_absolute():
        return "conflict"
    manifest = profile / "services.json"
    marker = root / "installed.json"
    if manifest.exists():
        state = json.loads(manifest.read_text(encoding="utf8"))
        if (not state.get("vscode") or state.get("python") != str(python)
                or state.get("codex") != str(binary.resolve())):
            return "conflict"
        health = json.loads(run(cli, "status", "--json"))
        if not all(health[k]["state"] == "ready" for k in ("session", "delivery")):
            return "unavailable"
        return "ready"
    if marker.exists():
        return "stopped"
    if (profile / "vscode-native.json").exists() or (profile / "active.json").exists():
        return "conflict"
    current = shutil.which("interrupt-codex")
    if current and not adapter.samefile(current):
        return "conflict"
    link = Path.home() / ".local/bin/interrupt-codex"
    if not current and os.name != "nt" and str(link.parent) in os.get_exec_path():
        link.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        stat = link.parent.stat()
        if stat.st_uid != os.getuid() or stat.st_mode & 0o022 or os.path.lexists(link):
            return "conflict"
    else:
        link = None
    run(cli, "enable", "full", "--vscode", "--codex", binary)
    try:
        run(cli, "vscode-native", "--codex", binary)
        if link:
            link.symlink_to(adapter)
    except BaseException:
        run(cli, "disable", "full", "--drain")
        raise
    marker.write_text(json.dumps({"profile": str(profile)}), encoding="utf8")
    return "installed"


def install(root, binary):
    env = root / "venv"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    args = ["-I", "-m", "interrupt_v2.cli", "--home", str(root / "local"), "mcp"]
    config = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
    if not config.is_absolute():
        raise ValueError("CODEX_HOME")

    def existing():
        servers = json.loads(run(binary, "mcp", "list", "--json"))
        local = next((s for s in servers if s["name"] == NAME), None)
        if local:
            transport = local.get("transport", {})
            if (transport.get("command") == str(python) and transport.get("args") == args
                    and local.get("enabled") and python.is_file() and (env / ".ready").is_file()):
                return "ready"
            return "conflict"
        if config.is_file() and NAME in tomllib.loads(config.read_text("utf8")).get("mcp_servers", {}):
            return "conflict"
        return None

    status = existing()
    if status:
        return status
    if not prepare(env, python):
        return "incomplete"
    status = existing()
    if status:
        return status
    run(binary, "mcp", "add", NAME, "--", python, *args)
    return "installed" if existing() == "ready" else "unverified"


if __name__ == "__main__":
    mode = sys.argv[2] if len(sys.argv) > 2 else "local"
    if mode not in ("local", "full"):
        raise ValueError(mode)
    root = Path.home() / ".interrupt-mcp" / ("vscode-" + mode)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.is_symlink() or (os.name != "nt" and
            (root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077)):
        raise PermissionError("private directory required")
    with (root / "install.lock").open("a+b") as handle:
        lock(handle)
        print((full if mode == "full" else install)(root, Path(sys.argv[1])))
