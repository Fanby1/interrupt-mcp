"""Two networkless Linux QEMU boots with a private ext4 disk. No host mounts."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time

import interrupt_v2
import psutil
import watchdog


INIT = """#!/bin/busybox sh
set -e
export PATH=/usr/bin:/bin HOME=/root LANG=C.UTF-8
/bin/busybox mount -t devtmpfs devtmpfs /dev
exec </dev/console >/dev/console 2>&1
/bin/busybox mount -t proc proc /proc
/bin/busybox mount -t sysfs sysfs /sys
/bin/busybox mount -t ext4 /dev/vda /state
/usr/bin/python3 -I -B /guest.py
/bin/busybox sleep 180
"""


def image(root):
    base = root / "fs"
    for name in ("dev", "proc", "sys", "state", "root", "usr/bin", "bin", "tmp"):
        (base / name).mkdir(parents=True)
    (base / "init").write_text(INIT)
    (base / "init").chmod(0o755)
    shutil.copyfile(Path(__file__).with_name("reboot_guest.py"), base / "guest.py")
    shutil.copy("/usr/bin/busybox", base / "bin/busybox")
    python = Path(sys.executable).resolve()
    if python.parent != Path("/usr/bin"):
        raise RuntimeError("use a virtual environment based on /usr/bin/python3")
    shutil.copy(python, base / "usr/bin/python3")
    stdlib = Path(sysconfig.get_path("stdlib"))
    lib = base / stdlib.relative_to("/")
    skip = shutil.ignore_patterns("__pycache__", "site-packages", "dist-packages", "sitecustomize.py")
    shutil.copytree(stdlib, lib, ignore=skip)
    for package in (interrupt_v2, psutil, watchdog):
        shutil.copytree(Path(package.__file__).parent, lib / package.__name__, ignore=skip)
    binaries = [base / "bin/busybox", base / "usr/bin/python3", *lib.rglob("*.so")]
    for path in binaries:
        for line in subprocess.run(["ldd", path], capture_output=True, text=True).stdout.splitlines():
            for word in line.split():
                if word.startswith("/"):
                    dest = base / word.lstrip("/")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if not dest.exists():
                        shutil.copy(word, dest)
    with (root / "initrd").open("wb") as stream:
        names = b"".join(os.fsencode(p.relative_to(base)) + b"\0" for p in base.rglob("*"))
        subprocess.run(["cpio", "-0", "-o", "-H", "newc"], cwd=base, input=names, stdout=stream, check=True)
    subprocess.run(["mkfs.ext4", "-q", "-F", root / "disk", "64M"], check=True)


def boot(root, marker):
    env = dict(os.environ)
    if env.get("VM_LIB"):
        env["LD_LIBRARY_PATH"] = env["VM_LIB"]
    cmd = [env.get("VM_QEMU", "qemu-system-x86_64"), "-accel", "tcg", "-cpu", "max", "-m", "1536M",
           "-nodefaults", "-no-reboot", "-display", "none", "-serial", "stdio", "-nic", "none",
           "-kernel", env["VM_KERNEL"], "-initrd", "initrd",
           "-append", "console=ttyS0 rootfstype=ramfs quiet panic=1 interrupt_vm=1",
           "-drive", "file=disk,format=raw,if=virtio"]
    for key, flag in (("VM_BIOS", "-bios"), ("VM_DATA", "-L")):
        if env.get(key):
            cmd.extend([flag, env[key]])
    log = root / "serial"
    with log.open("wb") as out, subprocess.Popen(cmd, env=env, cwd=root, stdout=out,
                                                 stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL) as vm:
        try:
            deadline = time.monotonic() + 110
            while vm.poll() is None and time.monotonic() < deadline:
                output = log.read_text(errors="replace")
                if marker in output.splitlines() or any(line.startswith(marker + " ") for line in output.splitlines()):
                    print(output.splitlines()[-1], flush=True)
                    return
                time.sleep(.2)
            raise RuntimeError(log.read_text(errors="replace")[:2200])
        finally:
            if vm.poll() is None:
                vm.kill()
            vm.wait()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        image(root)
        boot(root, "INTERRUPT_VM_READY")
        boot(root, "INTERRUPT_VM_PASS")
