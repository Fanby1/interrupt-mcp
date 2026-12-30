"""Install only the bundled Local MCP in a private, per-host environment."""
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
        return "incomplete"
    status = existing()
    if status:
        return status
    run(binary, "mcp", "add", NAME, "--", python, *args)
    return "installed" if existing() == "ready" else "unverified"


if __name__ == "__main__":
    root = Path.home() / ".interrupt-mcp" / "vscode-local"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.is_symlink() or (os.name != "nt" and
            (root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077)):
        raise PermissionError("private directory required")
    with (root / "install.lock").open("a+b") as handle:
        lock(handle)
        print(install(root, Path(sys.argv[1])))
