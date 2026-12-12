"""Gate App Server requests during a managed backend restart."""
import asyncio
import fcntl
import json
import os
from pathlib import Path
import signal
import stat
import sys

from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve
from websockets.exceptions import ConnectionClosed

from transport_limits import message_limit

DEFERRED = -32098


def backend_path(public):
    return Path(str(public) + ".backend")


def gate_path(public):
    return Path(str(public) + ".admission.lock")


async def route(client, backend, gate):
    try:
        async with unix_connect(str(backend), max_size=message_limit(), ping_interval=None) as app:
            with gate.open("a") as lease:
                pending = set()
                forwarding = False

                async def requests():
                    nonlocal forwarding
                    async for raw in client:
                        message = json.loads(raw)
                        request_id = message.get("id")
                        request = "method" in message and "id" in message
                        admitted = bool(pending)
                        while not admitted:
                            try:
                                fcntl.flock(lease, fcntl.LOCK_SH | fcntl.LOCK_NB)
                            except BlockingIOError:
                                if request:
                                    await client.send(json.dumps({"id": request_id, "error": {
                                        "code": DEFERRED, "message": "Shared App Server is restarting"}}))
                                    break
                                # Keep approval responses and notifications queued until admission reopens.
                                await asyncio.sleep(0.05)
                            else:
                                admitted = True
                        if not admitted:
                            continue
                        if request:
                            pending.add(request_id)
                        forwarding = True
                        try:
                            await app.send(raw)
                        finally:
                            forwarding = False
                            if not pending:
                                fcntl.flock(lease, fcntl.LOCK_UN)

                async def replies():
                    async for raw in app:
                        message = json.loads(raw)
                        await client.send(raw)
                        if "id" in message and "method" not in message:
                            pending.discard(message["id"])
                            if not pending and not forwarding:
                                fcntl.flock(lease, fcntl.LOCK_UN)

                tasks = {asyncio.create_task(requests()), asyncio.create_task(replies())}
                try:
                    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
    except (ConnectionClosed, OSError):
        await client.close()


def remove_stale_socket(path):
    if not path.exists() and not path.is_symlink():
        return
    target = path.resolve()
    if path.exists() and not stat.S_ISSOCK(path.stat().st_mode):
        raise RuntimeError(f"App Server path is occupied: {path}")
    for row in Path("/proc/net/unix").read_text().splitlines()[1:]:
        fields = row.split(maxsplit=7)
        if len(fields) == 8 and fields[7] == str(target):
            raise RuntimeError(f"App Server socket is still in use: {path}")
    path.unlink()


async def serve(public, command):
    backend = backend_path(public)
    remove_stale_socket(public)
    remove_stale_socket(backend)
    proc = await asyncio.create_subprocess_exec(*command, "--listen", "unix://" + str(backend))
    try:
        async with asyncio.timeout(30):
            while not backend.exists():
                if proc.returncode is not None:
                    raise RuntimeError(f"App Server exited with status {proc.returncode}")
                await asyncio.sleep(0.1)

        async def handler(client):
            await route(client, backend, gate_path(public))

        async with unix_serve(handler, path=str(public), max_size=message_limit(), ping_interval=None):
            raise RuntimeError(f"App Server exited with status {await proc.wait()}")
    finally:
        if proc.returncode is None:
            proc.terminate()
            await proc.wait()


if __name__ == "__main__":
    os.umask(0o077)

    async def main():
        task = asyncio.create_task(serve(Path(sys.argv[1]), sys.argv[2:]))
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(main())
