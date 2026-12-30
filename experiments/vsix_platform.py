"""Exercise a packaged VSIX installer and real Codex CLI on a disposable profile."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def check_tools(command, args, env, count):
    server = StdioServerParameters(command=command, args=args, env=env)
    async with asyncio.timeout(40), stdio_client(server) as pipes, ClientSession(*pipes) as client:
        await client.initialize()
        names = {item.name for item in (await client.list_tools()).tools}
        assert len(names) == count and "run_start" in names, names
        print("Tools", sorted(names), flush=True)


def test(package, root):
    binary = Path(os.environ["LAB_CODEX"]).resolve(strict=True)
    with zipfile.ZipFile(package) as archive:
        assert json.loads(archive.read("extension/package.json"))["publisher"] == "Fanby1"
        archive.extractall(root)
    installer = root / "extension/install.py"
    profile = root / "full"
    codex = root / ".codex"
    codex.mkdir()
    paths = [str(root / ".local/bin")]
    for directory in os.get_exec_path():
        if os.path.isabs(directory) and not shutil.which("interrupt-codex", path=directory):
            paths.append(directory)
    env = dict(os.environ, HOME=str(root), USERPROFILE=str(root), CODEX_HOME=str(codex),
               INTERRUPT_V2_HOME=str(profile), PATH=os.pathsep.join(paths))
    if sys.platform.startswith("linux"):
        env.setdefault("XDG_CONFIG_HOME", str(Path.home() / ".config"))

    def run(*args):
        return subprocess.check_output(args, env=env, cwd=root, timeout=350, text=True).strip()

    def install(mode):
        return run(sys.executable, "-I", installer, binary, mode)

    config = codex / "config.toml"
    config.write_text('[mcp_servers.unrelated]\nenabled=false\ncommand="other"\n', encoding="utf8")
    assert install("local") == "installed"
    before = config.read_bytes()
    assert install("local") == "ready" and config.read_bytes() == before
    entries = tomllib.loads(before.decode())["mcp_servers"]
    assert entries["unrelated"]["enabled"] is False
    item = entries["interrupt-local"]
    asyncio.run(check_tools(item["command"], item["args"], env, 5))
    scripts = root / ".interrupt-mcp/vscode-full/venv" / ("Scripts" if os.name == "nt" else "bin")
    cli = scripts / ("interrupt.exe" if os.name == "nt" else "interrupt")
    try:
        assert install("full") == "installed"
        assert install("full") == "ready"
        env["PATH"] += os.pathsep + str(scripts)
        adapter = shutil.which("interrupt-codex", path=env["PATH"])
        assert adapter and run(adapter, "--version") == run(binary, "--version")
        status = json.loads(run(cli, "status", "--json"))
        assert all(status[k]["state"] == "ready" for k in ("session", "delivery"))
        asyncio.run(check_tools(str(cli), ["--home", str(profile), "mcp", "--mode", "full"], env, 8))
    finally:
        if (profile / "services.json").exists():
            assert json.loads(run(cli, "disable", "full", "--drain"))["disabled"]
    assert install("full") == "stopped"
    assert config.read_bytes() == before
    print("PASS: VSIX Local, Full, repeated installation, drain and retained configuration")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=Path.home(), prefix="vsix-lab-") as folder:
        test(Path(sys.argv[1]), Path(folder).resolve())
