"""Disposable v2 platform probes. Never connect to a user's running Codex."""
import json
import os
from pathlib import Path
import platform
import socket
import sqlite3
import subprocess as sp
import sys
import tempfile
import threading
import time
from contextlib import closing

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer
from websockets.sync.client import connect


def until(check, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(.05)
    raise TimeoutError("probe deadline")


def events(root):
    signal = threading.Event()

    class Handler(FileSystemEventHandler):
        def on_any_event(self, event):
            if event.event_type in ("created", "modified", "moved", "deleted"):
                signal.set()

    path = root / "events.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE events(id INTEGER PRIMARY KEY)")
        watcher = Observer()
        watcher.schedule(Handler(), str(root))
        watcher.start()
        try:
            for mode in ("DELETE", "WAL"):
                assert db.execute(f"PRAGMA journal_mode={mode}").fetchone()[0] == mode.lower()
                signal.clear()
                sp.run([sys.executable, "-c", """
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    db.executemany('INSERT INTO events DEFAULT VALUES', [()] * 1000)
""", str(path)], check=True, timeout=15)
                assert signal.wait(5), mode
                assert db.execute("SELECT count(*) FROM events").fetchone()[0] == 1000
                with db:
                    db.execute("DELETE FROM events")
        finally:
            watcher.stop()
            watcher.join()
    return type(watcher).__name__


def child(role):
    if role == "worker":
        Path("ready").touch()
        until(Path("continue").exists, 20)
        Path("done").write_text("42")
        return
    if role == "delivery":
        options = ({"creationflags": sp.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                   else {"start_new_session": True})
        sp.Popen([sys.executable, __file__, "worker"], stdin=sp.DEVNULL,
                 stdout=sp.DEVNULL, stderr=sp.DEVNULL, **options)
    Path(role).touch()
    time.sleep(30)


def survival(root):
    parents = []
    try:
        for role in ("session", "delivery"):
            parents.append(sp.Popen([sys.executable, __file__, role], cwd=root))
            until((root / role).exists)
        until((root / "ready").exists)
    finally:
        for proc in parents:
            proc.kill()
            proc.wait(timeout=5)
        (root / "continue").touch()
    until(lambda: (root / "done").exists() and (root / "done").read_text() == "42")
    return "ordinary parent kill only; service stop unverified"


def rpc(ws, method, params):
    ws.send(json.dumps(dict(id=1, method=method, params=params)))
    deadline = time.monotonic() + 15
    while True:
        msg = json.loads(ws.recv(timeout=max(0, deadline - time.monotonic())))
        if msg.get("id") == 1:
            if "error" in msg:
                raise RuntimeError(msg["error"])
            return msg["result"]


def init(ws):
    rpc(ws, "initialize", {"clientInfo": {"name": "interrupt_lab", "version": "1"},
                           "capabilities": {"experimentalApi": True}})
    ws.send(json.dumps({"method": "initialized"}))


def codex(root):
    cmd = [os.environ["LAB_CODEX"]]
    if cmd[0].endswith(".js"):
        cmd.insert(0, "node")
    env = dict(os.environ, CODEX_HOME=str(root))
    for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN"):
        env.pop(key, None)
    out = root / "schema"
    sp.run([*cmd, "app-server", "generate-json-schema", "--experimental", "--out", str(out)],
           cwd=root, env=env, timeout=30, check=True)
    fields = sorted(json.loads((out / "v2/ThreadGoalSetParams.json").read_text())["properties"])
    print("Goal set fields:", fields, flush=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"ws://127.0.0.1:{sock.getsockname()[1]}"
    proc = sp.Popen([*cmd, "app-server", "--disable", "plugins", "--listen", url], cwd=root, env=env,
                    stdin=sp.DEVNULL, stdout=sp.DEVNULL)
    try:
        def ready():
            if proc.poll() is not None:
                raise RuntimeError("server exited")
            try:
                with connect(url, proxy=None, open_timeout=2):
                    return True
            except OSError:
                return False

        until(ready, 20)
        with connect(url, proxy=None) as first, connect(url, proxy=None) as second:
            init(first)
            init(second)
            thread = rpc(first, "thread/start", {"ephemeral": True})["thread"]["id"]
            assert thread in rpc(second, "thread/loaded/list", {})["data"]
        return {"shared_loaded_thread": True, "goal_fields": fields}
    finally:
        # A Windows helper can inherit the server cwd and keep the profile locked.
        if os.name == "nt" and proc.poll() is None:
            import psutil
            children = psutil.Process(proc.pid).children(recursive=True)
            proc.kill()
            proc.wait(timeout=10)
            _, live = psutil.wait_procs(children, timeout=2)
            for child_proc in live:
                try:
                    child_proc.kill()
                except psutil.NoSuchProcess:
                    pass
            _, live = psutil.wait_procs(live, timeout=5)
            if live:
                raise RuntimeError(f"live Codex helpers: {live}")
        else:
            proc.kill()
        proc.wait(timeout=10)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        child(sys.argv[1])
        sys.exit()
    report = {"platform": platform.platform(), "verified_writer": "UNTESTED",
              "approval_route": "UNTESTED", "conditional_goal": "BLOCKED"}
    for probe in (events, survival, codex):
        try:
            profile = tempfile.TemporaryDirectory(prefix="interrupt 空 格 ")
            tmp = Path(profile.name)
            try:
                result = probe(tmp)
            finally:
                # Windows may briefly retain the killed server's log handles.
                for attempt in range(21):
                    try:
                        profile.cleanup()
                        break
                    except PermissionError as error:
                        if os.name != "nt" or attempt == 20:
                            raise RuntimeError(f"cleanup failed: {error}") from error
                        time.sleep(.25)
            report[probe.__name__] = dict(status="PASS", result=result)
        except Exception as exc:
            report[probe.__name__] = dict(status="FAIL", error=repr(exc))
    print(json.dumps(report, indent=2))
    sys.exit(any(isinstance(v, dict) and v["status"] == "FAIL" for v in report.values()))
