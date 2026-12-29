import argparse
import json
import os
from pathlib import Path
import sys

from platformdirs import user_state_path


def main():
    parser = argparse.ArgumentParser(prog="interrupt")
    commands = parser.add_subparsers(required=True, dest="command")
    commands.add_parser("init").add_argument("--mode", choices=["local"], default="local")
    commands.add_parser("mcp")
    args = parser.parse_args()
    home = Path(os.getenv("INTERRUPT_V2_HOME") or user_state_path("interrupt-v2", appauthor=False)).resolve()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.command == "init":
        print(json.dumps({"home": str(home), "mode": "local",
                          "mcp": [sys.executable, "-m", "interrupt_v2.cli", "mcp"]}))
    else:
        from .local import serve
        serve(home)


if __name__ == "__main__":
    main()
