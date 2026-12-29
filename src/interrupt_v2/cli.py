import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

from platformdirs import user_state_path


def main():
    parser = argparse.ArgumentParser(prog="interrupt")
    parser.add_argument("--home", type=Path)
    commands = parser.add_subparsers(required=True, dest="command")
    commands.add_parser("init").add_argument("--mode", choices=["local"], default="local")
    commands.add_parser("mcp").add_argument("--mode", choices=["local", "full"], default="local")
    commands.add_parser("session").add_argument("--codex", required=True)
    commands.add_parser("delivery")
    commands.add_parser("bind").add_argument("thread_id")
    commands.add_parser("status").add_argument("--json", action="store_true")
    enable = commands.add_parser("enable")
    enable.add_argument("mode", choices=["full"])
    enable.add_argument("--codex", required=True)
    disable = commands.add_parser("disable")
    disable.add_argument("mode", choices=["full"])
    group = disable.add_mutually_exclusive_group()
    group.add_argument("--pause", dest="operation", action="store_const", const="paused")
    group.add_argument("--drain", dest="operation", action="store_const", const="draining")
    commands.add_parser("maintenance").add_argument("mode", choices=["open", "draining", "paused"])
    for table in ("runs", "watches", "deliveries"):
        commands.add_parser(table).add_argument("action", choices=["list"])
    args = parser.parse_args()
    home = Path(args.home or os.getenv("INTERRUPT_V2_HOME") or user_state_path("interrupt-v2", appauthor=False)).resolve()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.command == "init":
        print(json.dumps({"home": str(home), "mode": "local",
                          "mcp": [sys.executable, "-m", "interrupt_v2.cli", "--home", str(home), "mcp"]}))
    elif args.command == "mcp":
        from .local import serve
        serve(home, full=args.mode == "full")
    elif args.command == "session":
        from .session import serve
        asyncio.run(serve(home, args.codex))
    elif args.command == "delivery":
        from .service import serve
        from .session import Backend
        from .native import Native
        asyncio.run(serve(home, Backend(home), Native(home)))
    elif args.command == "enable":
        from .lifecycle import install
        print(json.dumps(asyncio.run(install(home, args.codex))))
    elif args.command == "disable":
        from .lifecycle import disable
        result = asyncio.run(disable(home, args.operation))
        print(json.dumps(result))
        if not result["disabled"]:
            raise SystemExit(2)
    elif args.command == "maintenance":
        from .rpc import call
        print(json.dumps(asyncio.run(call(home, "delivery", "maintenance", mode=args.mode))))
    elif args.command in ("runs", "watches", "deliveries"):
        from .rpc import call
        print(json.dumps(asyncio.run(call(home, "delivery", "list", table=args.command))))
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
