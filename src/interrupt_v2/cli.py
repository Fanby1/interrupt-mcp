import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

from platformdirs import user_state_path


def main():
    parser = argparse.ArgumentParser(prog="interrupt")
    commands = parser.add_subparsers(required=True, dest="command")
    commands.add_parser("init").add_argument("--mode", choices=["local"], default="local")
    commands.add_parser("mcp").add_argument("--mode", choices=["local", "full"], default="local")
    commands.add_parser("session").add_argument("--codex", required=True)
    commands.add_parser("delivery")
    commands.add_parser("bind").add_argument("thread_id")
    commands.add_parser("status").add_argument("--json", action="store_true")
    args = parser.parse_args()
    home = Path(os.getenv("INTERRUPT_V2_HOME") or user_state_path("interrupt-v2", appauthor=False)).resolve()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.command == "init":
        print(json.dumps({"home": str(home), "mode": "local",
                          "mcp": [sys.executable, "-m", "interrupt_v2.cli", "mcp"]}))
    elif args.command == "mcp":
        from .local import serve
        serve(home, full=args.mode == "full")
    elif args.command == "session":
        from .session import serve
        asyncio.run(serve(home, args.codex))
    elif args.command == "delivery":
        from .service import serve
        from .session import Backend
        from .runs import SystemdHost
        if not sys.platform.startswith("linux"):
            parser.error("native supervised workers not yet validated on this platform")
        asyncio.run(serve(home, Backend(home), SystemdHost()))
    elif args.command == "bind":
        from .rpc import call
        print(json.dumps(asyncio.run(call(home, "delivery", "bind", thread_id=args.thread_id))))
    elif args.command == "status":
        from .rpc import call
        result = {}
        for name in ("delivery", "session"):
            try:
                result[name] = asyncio.run(call(home, name, "health"))
            except Exception as exc:
                result[name] = dict(state="unavailable", reason=type(exc).__name__)
        print(json.dumps(result))


if __name__ == "__main__":
    main()
