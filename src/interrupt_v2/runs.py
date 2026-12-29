"""Launch from a durable intent. Only the runner may signal its own worker."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

from .control import one
from .runner import save


class ProcessHost:
    """Test and Local isolation. Full must select a validated native host."""

    def launch(self, run_id, directory):
        options = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                   else {"start_new_session": True})
        with (directory / "runner.log").open("ab") as log:
            proc = subprocess.Popen([sys.executable, "-I", "-m", "interrupt_v2.runner", str(directory)],
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=log, **options)
        threading.Thread(target=proc.wait, daemon=True).start()


class SystemdHost:
    def launch(self, run_id, directory):
        subprocess.run(["systemd-run", "--user", "--quiet", "--collect", "--service-type=exec",
                        "--property=UMask=0077", "--unit=interrupt-v2-run-" + run_id,
                        sys.executable, "-I", "-m", "interrupt_v2.runner", str(directory)],
                       timeout=15, check=True, stdin=subprocess.DEVNULL)


class Runs:
    def __init__(self, store, host):
        self.store = store
        self.host = host

    def path(self, run):
        return self.store.home / "runs" / run["run_id"]

    def get(self, run_id):
        with self.store.transaction(False) as db:
            run = one(db, "SELECT * FROM runs WHERE run_id=?", (run_id,))
        del run["spec"]
        return dict(run, log=str(self.path(run) / "worker.log"))

    def stop(self, run_id, request_id):
        def stop(db):
            run = one(db, "SELECT * FROM runs WHERE run_id=?", (run_id,))
            if run["status"] != "running":
                return {"status": run["status"]}
            # Marker consumed only by the runner that owns the actual child handle.
            (self.path(run) / "stop").touch()
            return {"status": "stop_requested"}

        return self.store.request("stop", request_id, run_id, stop)

    def _start(self, run):
        directory = self.path(run)
        cid = run["channel_id"]
        channel = {"publish_argv": [sys.executable, "-I", "-S", str(Path(__file__).with_name("emitter.py")),
                                    str(self.store.channels.resolve()), cid]}
        with self.store.transaction() as db:
            if self.store.gate(db) == "paused":
                return False
            if not db.execute("UPDATE runs SET status='launching' WHERE run_id=? AND status='pending'",
                              (run["run_id"],)).rowcount:
                return
        directory.mkdir(mode=0o700, parents=True)
        save(directory / "spec.json", dict(run_id=run["run_id"], channel=channel, job=json.loads(run["spec"])))
        self.host.launch(run["run_id"], directory)

    def _evidence(self, run):
        directory = self.path(run)
        for kind in ("result", "intent"):
            path = directory / (kind + ".json")
            if not path.exists():
                continue
            data = json.loads(path.read_text(encoding="utf8"))
            if data["run_id"] != run["run_id"] or data["attempt"] != 1:
                return "unknown", None, "identity_mismatch"
            if kind == "result":
                status, code = data["status"], data["exit_code"]
                valid = ((status == "launch_failed" and code is None) or
                         (type(code) is int and (status == "cancelled" or
                          (status == "completed" and code == 0) or (status == "failed" and code != 0))))
                if not valid or not isinstance(data.get("error"), (str, type(None))):
                    return "unknown", None, "invalid_result"
                return status, code, data.get("error")
            try:
                if psutil.Process(data["runner"]).create_time() != data["runner_birth"]:
                    return "unknown", None, "runner_replaced"
            except psutil.Error:
                return "unknown", None, "runner_missing"
            started = directory / "started.json"
            if started.exists():
                child = json.loads(started.read_text(encoding="utf8"))
                if child["run_id"] != run["run_id"] or child["attempt"] != 1:
                    return "unknown", None, "worker_identity_mismatch"
                try:
                    process = psutil.Process(child["pid"])
                    if child["birth"] is None or process.create_time() != child["birth"]:
                        return "unknown", None, "worker_replaced"
                    if process.status() == psutil.STATUS_ZOMBIE:
                        return "unknown", None, "awaiting_result"
                except psutil.Error:
                    return "unknown", None, "awaiting_result"
                return "running", None, None
        if time.time() - run["created"] > 30:
            return "launch_unknown", None, "no_start_evidence"
        return "launching", None, None

    def reconcile(self, *, launch=True):
        with self.store.transaction(False) as db:
            rows = [dict(r) for r in db.execute("""SELECT * FROM runs WHERE status IN
                    ('pending','launching','running','unknown','launch_unknown')""")]
        for run in rows:
            try:
                if run["status"] == "pending":
                    if not launch:
                        continue
                    if self._start(run) is False:
                        continue
                status, code, error = self._evidence(run)
            except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, OverflowError) as exc:
                status, code, error = "launch_unknown", None, type(exc).__name__
            if status in ("completed", "failed", "cancelled", "launch_failed") and hasattr(self.host, "release"):
                try:
                    self.host.release(run["run_id"])
                except (OSError, subprocess.SubprocessError) as exc:
                    # Keep the result on disk and retry native cleanup before declaring idle.
                    status, error = "unknown", "release_" + type(exc).__name__
            if (status, code, error) == (run["status"], run["exit_code"], run["last_error"]):
                continue
            with self.store.transaction() as db:
                db.execute("UPDATE runs SET status=?,exit_code=?,last_error=? WHERE run_id=?",
                           (status, code, error, run["run_id"]))
                if status == "launch_failed":
                    db.execute("UPDATE watches SET status='launch_failed' WHERE watch_id=? AND status='waiting'",
                               (run["watch_id"],))
