"""Adapt App Server's newline-delimited IDE transport to its Unix WebSocket."""
import asyncio
import os
from pathlib import Path
import sys

from websockets.asyncio.client import unix_connect


def socket_path():
    configured = os.environ.get("INTERRUPT_APP_SERVER_SOCKET")
    if configured:
        return configured
    return str(Path(os.environ["XDG_RUNTIME_DIR"]) / "interrupt-mcp" / "app.sock")


async def bridge(path):
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=16 * 1024 * 1024)
    transport, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer)
    try:
        async with unix_connect(path, max_size=16 * 1024 * 1024, ping_interval=None) as socket:
            async def upstream():
                while line := await reader.readline():
                    await socket.send(line.decode().rstrip("\r\n"))

            async def downstream():
                async for message in socket:
                    sys.stdout.buffer.write((message.encode() if isinstance(message, str) else message) + b"\n")
                    sys.stdout.buffer.flush()

            tasks = [asyncio.create_task(upstream()), asyncio.create_task(downstream())]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        transport.close()


if __name__ == "__main__":
    asyncio.run(bridge(socket_path()))
