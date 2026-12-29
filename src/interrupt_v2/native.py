"""Per-user job registration. Arguments are always passed as data."""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import time


def execute(*args, **options):
    return subprocess.run(args, timeout=35, check=True, stdin=subprocess.DEVNULL, **options)


def systemd_quote(value):
    if any(ord(c) < 32 for c in value):
        raise ValueError("control character in service arguments")
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$') + '"'


WINDOWS = r"""
$ErrorActionPreference = "Stop"
$p = ConvertFrom-Json $env:INTERRUPT_TASK
$name = $p.name
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
if ($p.operation -eq "install") {
    $action = New-ScheduledTaskAction -Execute $p.program -Argument $p.arguments
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $opt = @{
        AllowStartIfOnBatteries = $true
        DontStopIfGoingOnBatteries = $true
        ExecutionTimeLimit = [TimeSpan]::Zero
        MultipleInstances = 'IgnoreNew'
    }
    $task = @{Action=$action; Principal=$principal}
    if ($p.persistent) {
        # Forced termination may not count as a failed task. The scheduler
        # ignores repeated starts while the original instance is running.
        $login = New-ScheduledTaskTrigger -AtLogOn -User $user
        $retry = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1)
        $task.Trigger = @($login, $retry)
    }
    $task.Settings = New-ScheduledTaskSettingsSet @opt
    Register-ScheduledTask -TaskName $name -TaskPath '\' @task | Out-Null
    try {
        Start-ScheduledTask -TaskName $name -TaskPath '\'
    } catch {
        Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false
        throw
    }
} else {
    $job = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
    if ($job) {
        $sid = $job.Principal.UserId
        if ($sid -notmatch '^S-1-') {
            $sid = ([System.Security.Principal.NTAccount]::new($sid)).Translate([System.Security.Principal.SecurityIdentifier]).Value
        }
        if ($sid -ne [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value) {
            throw "Task owner mismatch"
        }
        Stop-ScheduledTask -InputObject $job
        Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false
    }
}
exit 0
"""


def windows_task(name, argv=None, persistent=False):
    config = dict(name=name, operation="remove")
    if argv:
        config.update(operation="install", program=argv[0],
                      arguments=subprocess.list2cmdline(argv[1:]), persistent=persistent)
    execute("powershell.exe", "-NoProfile", "-NonInteractive", "-Command", WINDOWS,
            env=dict(os.environ, INTERRUPT_TASK=json.dumps(config)))


class Native:
    def __init__(self, home):
        self.home = home.resolve()
        self.prefix = "io.interrupt.v2." + hashlib.sha256(os.fsencode(self.home)).hexdigest()[:20]

    def name(self, role):
        if not role.isascii() or not role.replace("-", "").isalnum():
            raise ValueError("invalid role")
        return self.prefix + "." + role

    def definition(self, role, persistent):
        name = self.name(role)
        if sys.platform == "darwin":
            parent = Path.home() / "Library/LaunchAgents" if persistent else self.home / "agents"
            return parent / (name + ".plist")
        parent = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd/user"
        return parent / (name + ".service")

    def install(self, role, argv, persistent=False):
        name = self.name(role)
        if os.name == "nt":
            windows_task(name, argv, persistent)
            return
        if sys.platform.startswith("linux") and not persistent:
            execute("systemd-run", "--user", "--quiet", "--collect", "--service-type=exec",
                    "--property=UMask=0077", "--unit=" + name, *argv)
            return
        path = self.definition(role, persistent)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if sys.platform == "darwin":
            doc = dict(Label=name, ProgramArguments=argv, RunAtLoad=True, Umask=0o077,
                       StandardErrorPath=str(self.home / (role + ".log")))
            if persistent:
                doc["KeepAlive"] = {"SuccessfulExit": False}
            data = plistlib.dumps(doc)
        else:
            command = " ".join(map(systemd_quote, argv))
            data = ("[Unit]\nDescription=Interrupt v2 " + role +
                    "\n[Service]\nType=exec\nUMask=0077\nRestart=on-failure\nRestartSec=3\nExecStart="
                    + command + "\n[Install]\nWantedBy=default.target\n").encode()
        with path.open("xb") as output:
            output.write(data)
        try:
            if sys.platform == "darwin":
                execute("launchctl", "bootstrap", f"gui/{os.getuid()}", str(path))
            else:
                execute("systemctl", "--user", "daemon-reload")
                execute("systemctl", "--user", "enable", "--now", path.name)
        except Exception:
            path.unlink(missing_ok=True)
            raise

    def remove(self, role, persistent=False):
        name = self.name(role)
        if os.name == "nt":
            windows_task(name)
            if persistent:
                from .owner import owner
                deadline = time.monotonic() + 15
                while True:
                    try:
                        with owner(self.home, role):
                            return
                    except RuntimeError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(.25)
            return
        path = self.definition(role, persistent)
        if sys.platform == "darwin":
            if path.exists():
                execute("launchctl", "bootout", f"gui/{os.getuid()}", str(path))
                path.unlink()
        elif persistent:
            if path.exists():
                execute("systemctl", "--user", "disable", "--now", path.name)
                path.unlink()
                execute("systemctl", "--user", "daemon-reload")
        else:
            execute("systemctl", "--user", "stop", name + ".service")

    def launch(self, run_id, directory):
        self.install("run-" + run_id, [sys.executable, "-I", "-m", "interrupt_v2.runner", str(directory)])

    def release(self, run_id):
        if not sys.platform.startswith("linux"):
            self.remove("run-" + run_id)
