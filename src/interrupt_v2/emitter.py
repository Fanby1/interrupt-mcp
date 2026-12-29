"""Standalone publisher. Keep this file runnable with python -I -S."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import sys
import time


def database(root, channel):
    if not re.fullmatch("[0-9a-f]{48}", channel):
        raise ValueError("invalid channel")
    directory = Path(root) / channel
    path = directory / "events.sqlite"
    if (not path.is_file() or path.is_symlink() or directory.is_symlink()
            or path.resolve() != Path(root).resolve() / channel / path.name):
        raise FileNotFoundError("channel unavailable")
    return path


def publish(root, channel, name, emit_id, payload):
    if not name.strip() or len(name) > 200 or not emit_id.strip() or len(emit_id) > 200:
        raise ValueError("name and emit_id require 1-200 characters")
    data = json.dumps(payload, allow_nan=False, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if len(data.encode()) > 65536:
        raise ValueError("payload exceeds 64 KiB")
    uri = database(root, channel).as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=15)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT seq,name,payload_json FROM events WHERE emit_id=?", (emit_id,)).fetchone()
        if row:
            if row[1:] != (name, data):
                raise ValueError("emit_id conflict")
            return row[0]
        return db.execute("INSERT INTO events(emit_id,name,payload_json,created_at) VALUES(?,?,?,?)",
                          (emit_id, name, data, time.time())).lastrowid


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("root", "channel", "name", "emit_id"):
        parser.add_argument(arg)
    args = parser.parse_args()
    print(json.dumps({"seq": publish(args.root, args.channel, args.name, args.emit_id,
                                     json.loads(sys.stdin.buffer.read().decode("utf-8")))}))
