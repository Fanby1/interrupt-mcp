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
    inventory = commands.add_parser("preflight").add_mutually_exclusive_group()
    inventory.add_argument("--rehearse", action="store_true")
    inventory.add_argument("--receipts", action="store_true")
    cutover = commands.add_parser("cutover")
    cutover.add_argument("action", choices=["prepare", "check", "rehearse", "apply", "recover", "review", "return"])
    cutover.add_argument("--clients-closed", action="store_true")
    cutover.add_argument("--review")
    commands.add_parser("bridge")
    commands.add_parser("vscode-native").add_argument("--codex", required=True, type=Path)
    commands.add_parser("desktop-open").add_argument("items", nargs="*")
    commands.add_parser("desktop").add_argument("thread_id", nargs="?")
    commands.add_parser("provider").add_argument("--config", required=True)
    commands.add_parser("connect").add_argument("args", nargs=argparse.REMAINDER)
    commands.add_parser("bind").add_argument("thread_id")
    commands.add_parser("status").add_argument("--json", action="store_true")
    commands.add_parser("doctor").add_argument("--mode", choices=["local","full"], default="full")
    enable = commands.add_parser("enable")
    enable.add_argument("mode", choices=["full"])
    enable.add_argument("--codex", required=True)
    enable.add_argument("--vscode", action="store_true")
    enable.add_argument("--paused", action="store_true")
    disable = commands.add_parser("disable")
    disable.add_argument("mode", choices=["full"])
    group = disable.add_mutually_exclusive_group()
    group.add_argument("--pause", dest="operation", action="store_const", const="paused")
    group.add_argument("--drain", dest="operation", action="store_const", const="draining")
    commands.add_parser("maintenance").add_argument("mode", choices=["open", "draining", "paused"])
    commands.add_parser("seal").add_argument("channel_id")
    prune = commands.add_parser("prune")
    choice = prune.add_mutually_exclusive_group(required=True)
    choice.add_argument("--dry-run", action="store_true")
    choice.add_argument("--channel", dest="channel_id")
    actions = commands.add_parser("deliveries").add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    actions.add_parser("inspect").add_argument("delivery_id")
    for action in ("recheck", "associate", "abandon", "resend"):
        decision = actions.add_parser(action)
        decision.add_argument("delivery_id")
        decision.add_argument("--revision", type=int, required=True)
        if action == "associate":
            decision.add_argument("--turn-id", required=True)
        if action == "resend":
            decision.add_argument("--accept-duplicate-risk", action="store_true", required=True)
    for table in ("runs", "watches"):
        commands.add_parser(table).add_argument("action", choices=["list"])
    commands.add_parser("stage").add_argument("wheel")
    commands.add_parser("upgrade").add_argument("release")
    commands.add_parser("rollback")
    commands.add_parser("recover")
    args = parser.parse_args()
    home = Path(args.home or os.getenv("INTERRUPT_V2_HOME") or user_state_path("interrupt-v2", appauthor=False)).resolve()
    if args.command != "preflight":
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.command == "vscode-native":
        from .client import register_native
        print(json.dumps(register_native(home, args.codex)))
        return
    if args.command == "preflight":
        from .preflight import inspect, rehearse
        result = asyncio.run(rehearse() if args.rehearse else inspect(audit=args.receipts))
        print(json.dumps(result, indent=2))
        if result["state"] == "blocked":
            raise SystemExit(2)
    elif args.command == "cutover":
        from .cutover import assess
        result = asyncio.run(assess(home, args.action, clients_closed=args.clients_closed, review=args.review))
        print(json.dumps(result, indent=2))
        if result["blockers"]:
            raise SystemExit(2)
    elif args.command == "stage":
        from .releases import stage
        print(json.dumps(stage(home, args.wheel)))
    elif args.command in ("upgrade", "rollback", "recover"):
        from .releases import switch
        print(json.dumps(asyncio.run(switch(home, getattr(args, "release", None),
                                           recover=args.command == "recover"))))
    elif args.command == "init":
        print(json.dumps({"home": str(home), "mode": "local",
                          "mcp": [sys.executable, "-m", "interrupt_v2.cli", "--home", str(home), "mcp"]}))
    elif args.command == "mcp":
        from .local import serve
        serve(home, full=args.mode == "full")
    elif args.command == "provider":
        from .provider import configure
        from .owner import owner
        with owner(home, "installer"), owner(home, "session"):
            print(json.dumps(configure(home, args.config)))
    elif args.command == "desktop-open":
        from .desktop import open_items
        raise SystemExit(open_items(home, args.items))
    elif args.command == "desktop":
        from .desktop import launch
        raise SystemExit(launch(home, args.thread_id))
    elif args.command == "bridge":
        from .client import bridge
        asyncio.run(bridge(home))
    elif args.command == "connect":
        from .client import launch
        raise SystemExit(launch(home, args.args[1:] if args.args[:1] == ["--"] else args.args))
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
        print(json.dumps(asyncio.run(install(home, args.codex, vscode=args.vscode, paused=args.paused))))
    elif args.command == "disable":
        from .lifecycle import disable
        result = asyncio.run(disable(home, args.operation))
        print(json.dumps(result))
        if not result["disabled"]:
            raise SystemExit(2)
    elif args.command == "maintenance":
        from .rpc import call
        from .owner import client_access
        with client_access(home):
            print(json.dumps(asyncio.run(call(home, "delivery", "maintenance", mode=args.mode))))
    elif args.command in ("seal", "prune"):
        from .rpc import call
        params = dict(channel_id=args.channel_id)
        if args.command == "prune":
            params["dry_run"] = args.dry_run
        print(json.dumps(asyncio.run(call(home, "delivery", args.command, **params))))
    elif args.command == "deliveries" and args.action != "list":
        from .rpc import call
        params = {k: v for k, v in vars(args).items() if k not in ("home", "command")}
        method = "inspect" if args.action == "inspect" else "decide"
        print(json.dumps(asyncio.run(call(home, "delivery", method, **params)), indent=2))
    elif args.command in ("runs", "watches", "deliveries"):
        from .rpc import call
        print(json.dumps(asyncio.run(call(home, "delivery", "list", table=args.command))))
    elif args.command == "bind":
        from .rpc import call
        print(json.dumps(asyncio.run(call(home, "delivery", "bind", thread_id=args.thread_id))))
    elif args.command in ("status", "doctor"):
        from .doctor import status, doctor
        task = status(home) if args.command == "status" else doctor(home, args.mode)
        print(json.dumps(asyncio.run(task), indent=2))


if __name__ == "__main__":
    main()
