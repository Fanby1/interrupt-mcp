"""Start long-lived work in its own user systemd scope."""
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4


def manager_env(env):
    env = dict(env)
    runtime = Path(env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    if (runtime / "bus").is_socket():
        env.setdefault("XDG_RUNTIME_DIR", str(runtime))
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={runtime / 'bus'}")
    return env


def start(argv, *, role, env, log, required=False):
    env = manager_env(env)
    managed = required or manager_available(env)
    unit, command = scope_command(role, argv)
    proc = subprocess.Popen(command if managed else argv, env=env, stdin=subprocess.DEVNULL,
                            stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    if not managed:
        return {"pid": proc.pid}
    # systemd-run enters the scope and execs the command with the same PID.
    deadline = time.monotonic() + 5
    while proc.poll() is None:
        try:
            group = Path(f"/proc/{proc.pid}/cgroup").read_text()
        except FileNotFoundError:
            break
        if group.rstrip().endswith("/" + unit):
            return {"pid": proc.pid, "unit": unit}
        if time.monotonic() >= deadline:
            proc.terminate()
            raise RuntimeError(f"Timed out starting {unit}")
        time.sleep(0.01)
    if proc.wait():
        raise RuntimeError(f"Could not start {unit}; see {log.name}")
    return {"pid": proc.pid, "unit": unit}


def scope_command(role, argv):
    unit = f"interrupt-mcp-{role}-{uuid4().hex}.scope"
    return unit, ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--unit={unit}", "--", *argv]


def manager_available(env):
    if not env.get("XDG_RUNTIME_DIR"):
        return False
    try:
        return subprocess.run(["systemctl", "--user", "show-environment"], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, env=env, timeout=2).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
