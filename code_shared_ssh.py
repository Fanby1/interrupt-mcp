"""Launch desktop VS Code with a user-data directory dedicated to one SSH alias."""
import argparse
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("alias", help="Host alias from the initiating computer's SSH config")
    parser.add_argument("folder", help="Absolute folder on the SSH host")
    parser.add_argument("--adapter", required=True, help="Absolute remote path to bin/codex-shared")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.alias):
        parser.error("Use a concrete SSH Host alias with letters, numbers, dots, underscores or hyphens")
    if not all(PurePosixPath(p).is_absolute() for p in (args.adapter, args.folder)):
        parser.error("Use absolute Linux paths for the remote folder and adapter")
    if os.environ.get("VSCODE_IPC_HOOK_CLI") and os.environ.get("SSH_CONNECTION"):
        parser.error("Run on the computer initiating Remote-SSH, outside the remote terminal")
    code = shutil.which("code")
    if not code:
        parser.error("Desktop VS Code's code command is required on the initiating computer")
    if sys.platform == "win32":
        # Invoke Code.exe directly so remote paths aren't interpreted by cmd.exe.
        exe = Path(code).resolve().parent.parent / "Code.exe"
        if not exe.is_file():
            parser.error("Could not locate Code.exe beside the desktop VS Code CLI")
        code = str(exe)

    data = Path.home() / ".interrupt-mcp" / "vscode-ssh" / args.alias
    user = data / "User"
    user.mkdir(parents=True, exist_ok=True)
    settings = user / "settings.json"
    if not settings.exists():
        with settings.open("x", encoding="utf-8") as out:
            json.dump({"chatgpt.cliExecutable": args.adapter}, out, indent=2, ensure_ascii=False)
            out.write("\n")
    else:
        # Preserve any JSONC edits made in the dedicated window.
        print(f"Using the existing settings in {settings}", file=sys.stderr)
    return subprocess.call([code, "--new-window", "--user-data-dir", str(data),
                            "--remote", "ssh-remote+" + args.alias, args.folder])


if __name__ == "__main__":
    sys.exit(main())
