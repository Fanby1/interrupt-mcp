"""Opt-in Linux Desktop adapter for the shared App Server protocol only."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID

from .client import bridge
from .owner import client_access
from .rpc import call

APP = Path("/usr/lib/chatgpt/ChatGPT")
BINARY = APP.parent / "resources/codex"
PREFIX = ["-c", "features.code_mode_host=true", "app-server", "--analytics-default-enabled"]
SERVER = PREFIX + ["-c", "plugins.codex-app-tools@openai-bundled.mcp_servers.codex_app.enabled=true"]
STARTUP = PREFIX + ["--print-startup-config", "--startup-client-info"]


def registered(home):
    if sys.platform != "linux":
        raise ValueError("Desktop adapter requires Linux")
    state = json.loads((home / "services.json").read_text(encoding="utf8"))
    if not Path(state["codex"]).samefile(BINARY):
        raise ValueError("Desktop requires a Session using the bundled Codex")
    return Path(state["python"]).with_name("interrupt-desktop-codex")


def adapter():
    home = Path(os.environ.get("INTERRUPT_V2_HOME", ""))
    if not home.is_absolute() or os.environ.get("CODEX_HOME") != str(home / "codex"):
        sys.exit("Desktop requires an isolated profile")
    args = sys.argv[1:]
    with client_access(home):
        if not registered(home).samefile(sys.argv[0]):
            sys.exit("Desktop adapter changed, restart Desktop")
        if args == SERVER:
            asyncio.run(bridge(home))
        elif args[:-1] == STARTUP and args[-1] and not args[-1].startswith("-"):
            return subprocess.call([str(BINARY), *args])
        else:
            sys.exit("unsupported Desktop launch arguments")


def launch(home, thread=None):
    urls = []
    if thread is not None:
        if str(UUID(thread)) != thread:
            raise ValueError("expected canonical thread ID")
        urls.append("codex://threads/" + thread)
    return open_items(home, urls)


def open_items(home, urls):
    # Desktop Entry %U may supply file paths or URLs. Never accept Electron flags.
    if any(not url.startswith(("codex://", "https://", "http://", "file://", "/"))
           or any(ord(c) < 32 for c in url) for url in urls):
        raise ValueError("unexpected Desktop item")
    with client_access(home):
        adapter_path = registered(home)
        if not adapter_path.is_absolute() or not os.access(adapter_path, os.X_OK):
            raise ValueError("missing installed Desktop adapter")
        asyncio.run(call(home, "session", "interactive"))
        data = home / "desktop"
        if data.is_symlink():
            raise ValueError("invalid Desktop profile")
        data.mkdir(mode=0o700, exist_ok=True)
        env = dict(os.environ, INTERRUPT_V2_HOME=str(home), CODEX_HOME=str(home / "codex"),
                   CODEX_CLI_PATH=str(adapter_path))
        return subprocess.call([str(APP), "--user-data-dir=" + str(data), *urls], env=env)
