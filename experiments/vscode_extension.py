"""Run the packaged extension in a disposable Linux VS Code instance under Xvfb."""
from pathlib import Path
import json
import os
import subprocess
import signal
import time
import sys
import tempfile

from vscode_probe import environment


def check_reload(root, args, env):
    """Observe a real window reload without re-running the extension test runner."""
    proc = subprocess.Popen([*args, "--wait", "--disable-gpu", "--disable-workspace-trust",
                             str(root / "empty")], env=env, cwd=root, start_new_session=True)

    def activations():
        return sum(p.read_text(errors="replace").count("_doActivateExtension Fanby1.interrupt-mcp,")
                   for p in (root / "data/logs").glob("*/window*/exthost/exthost.log"))

    try:
        for _ in range(300):
            if activations() >= 2:
                break
            assert proc.poll() is None
            time.sleep(1)
        time.sleep(10)
        assert activations() == 2, activations()
        print("PASS: exactly one reload")
    finally:
        import psutil
        for child in psutil.process_iter():
            try:
                argv = child.cmdline()
                if child.name() == "code" and str(root / "data") in argv and "--user-data-dir" in argv:
                    child.terminate()
            except psutil.Error:
                pass
        try:
            proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=5)
        time.sleep(3)


def test(root, package):
    extension = Path(os.environ["LAB_CODEX"]).parents[2]
    _, _, env = environment(root, extension)
    env.pop("INTERRUPT_V2_HOME")
    reload = os.getenv("LAB_AUTO_RELOAD") == "1"
    auto = reload or os.getenv("LAB_AUTO_INSTALL") == "1"
    if auto:
        env["PATH"] = "/usr/bin:/bin"
        env["LAB_AUTO_INSTALL"] = "1"
        if os.getenv("LAB_PIP_CACHE"):
            import shutil
            shutil.copytree(os.environ["LAB_PIP_CACHE"], root / ".cache/pip")
        Path(env["CODEX_HOME"]).mkdir(mode=0o700)
    settings = root / "data/User/settings.json"
    settings.write_text(json.dumps({"interruptMcp.autoInstall": auto, "interruptMcp.autoReload": reload, "extensions.autoUpdate": False, "update.mode": "none",
                                    "telemetry.telemetryLevel": "off", "chatgpt.openOnStartup": False}))
    args = ["code", "--user-data-dir", str(root / "data"), "--extensions-dir", str(root / "extensions")]
    subprocess.run([*args, "--install-extension", str(package), "--force"],
                   env=env, cwd=root, check=True, timeout=40)
    (root / "driver/test.js").write_text("""
const v = require('vscode'), assert = require('assert'), fs = require('fs')
exports.run = async () => {
    const plugin = v.extensions.getExtension('Fanby1.interrupt-mcp')
    assert(plugin)
    assert.strictEqual(plugin.packageJSON.publisher, 'Fanby1')
    await plugin.activate()
    const snapshot = () => v.workspace.getConfiguration('chatgpt').get('cliExecutable')
    const original = snapshot()
    const registered = await v.commands.getCommands(true)
    for (const item of plugin.packageJSON.contributes.commands)
        assert(registered.includes(item.command), item.command)
    const env = await v.commands.executeCommand('interruptMcp.inspect')
    assert(env.binary && fs.existsSync(env.binary))
    if (process.env.LAB_AUTO_INSTALL) {
        assert(!env.cli && !env.launcher)
        const config = require('path').join(process.env.CODEX_HOME, 'config.toml')
        for(let n = 0; n < 180; n++) {
            if (fs.existsSync(config) && fs.readFileSync(config,'utf8').includes('[mcp_servers.interrupt-local]')) break
            await new Promise(resolve => setTimeout(resolve,1000))
        }
        assert(fs.existsSync(config))
    } else assert(env.cli && env.launcher)
    assert.strictEqual(snapshot(), original)
    fs.writeFileSync(require('path').join(__dirname, 'pass'), 'ok')
}
""")
    if reload:
        check_reload(root, args, env)
    else:
        subprocess.run([*args, "--wait", "--disable-gpu", "--disable-workspace-trust",
                        "--extensionDevelopmentPath=" + str(root / "driver"),
                        "--extensionTestsPath=" + str(root / "driver/test.js"), str(root / "empty")],
                       env=env, cwd=root, check=True, timeout=210)
        assert (root / "driver/pass").read_text() == "ok"
    if auto:
        import asyncio
        import tomllib
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        config = Path(env["CODEX_HOME"]) / "config.toml"
        item = tomllib.loads(config.read_text())["mcp_servers"]["interrupt-local"]

        async def verify():
            params = StdioServerParameters(command=item["command"], args=item["args"], env=env)
            async with stdio_client(params) as streams, ClientSession(*streams) as client:
                await client.initialize()
                names = [t.name for t in (await client.list_tools()).tools]
                print("Local tools", names)
                assert len(names) == 5 and "run_start" in names

        asyncio.run(asyncio.wait_for(verify(), 20))
    print("PASS: VSIX installed, activated, registered commands and detected the bundled CLI")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        test(Path(tmp), Path(sys.argv[1]).resolve())
