"""Run the packaged extension in a disposable Linux VS Code instance under Xvfb."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile

from vscode_probe import environment


def test(root, package):
    extension = Path(os.environ["LAB_CODEX"]).parents[2]
    _, _, env = environment(root, extension)
    env.pop("INTERRUPT_V2_HOME")
    settings = root / "data/User/settings.json"
    settings.write_text(json.dumps({"extensions.autoUpdate": False, "update.mode": "none",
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
    assert(env.cli && env.launcher)
    assert.strictEqual(snapshot(), original)
    fs.writeFileSync(require('path').join(__dirname, 'pass'), 'ok')
}
""")
    subprocess.run([*args, "--wait", "--disable-gpu", "--disable-workspace-trust",
                    "--extensionDevelopmentPath=" + str(root / "driver"),
                    "--extensionTestsPath=" + str(root / "driver/test.js"), str(root / "empty")],
                   env=env, cwd=root, check=True, timeout=60)
    assert (root / "driver/pass").read_text() == "ok"
    print("PASS: VSIX installed, activated, registered commands and detected the bundled CLI")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        test(Path(tmp), Path(sys.argv[1]).resolve())
