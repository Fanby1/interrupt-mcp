"""One bounded JSON-RPC request per authenticated local connection."""
import asyncio
from contextlib import asynccontextmanager
import hmac
import json
import secrets

from .runner import save

LIMIT = 256 * 1024
VERSION = 1


def frame(obj):
    data = json.dumps(obj, allow_nan=False, separators=(",", ":")).encode()
    if len(data) > LIMIT:
        raise ValueError("control frame too large")
    return data + b"\n"


def sign(key, nonce, data):
    return hmac.digest(key.encode(), nonce + data, "sha256")


async def receive(reader):
    data = await reader.readline()
    if not data.endswith(b"\n"):
        raise ConnectionError("truncated control frame")
    return data


@asynccontextmanager
async def listen(home, service, handle):
    secret = secrets.token_hex(32)
    path = home / (service + ".endpoint")
    clients = set()

    async def client(reader, writer):
        task = asyncio.current_task()
        clients.add(task)
        try:
            async with asyncio.timeout(25):
                challenge = await reader.readexactly(32)
                nonce = secrets.token_bytes(32)
                writer.write(nonce + sign(secret, b"server" + challenge, nonce))
                await writer.drain()
                mac = await reader.readexactly(32)
                raw = await receive(reader)
                if not hmac.compare_digest(mac, sign(secret, nonce, raw)):
                    return
                req = json.loads(raw)
                if req["jsonrpc"] != "2.0" or req["version"] != VERSION:
                    return
                answer = {"jsonrpc": "2.0", "id": req["id"]}
                try:
                    answer["result"] = await handle(req["method"], req["params"])
                    data = frame(answer)
                except Exception as error:
                    reason = str(error) if isinstance(error, (KeyError, ValueError)) else type(error).__name__
                    data = frame(dict(jsonrpc="2.0", id=req["id"], error=dict(code=-32000, message=reason[:300])))
                writer.write(sign(secret, nonce, b"reply" + data) + data)
                await writer.drain()
        except (TimeoutError, OSError, ValueError, TypeError, KeyError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
            clients.discard(task)

    server = await asyncio.start_server(client, "127.0.0.1", 0, limit=LIMIT)
    async with server:
        save(path, dict(port=server.sockets[0].getsockname()[1], key=secret, version=VERSION))
        try:
            yield
        finally:
            path.unlink(missing_ok=True)
            server.close()
            for task in clients:
                task.cancel()
            await asyncio.gather(*clients, return_exceptions=True)


async def call(home, service, method, **params):
    async with asyncio.timeout(26):
        endpoint = json.loads((home / (service + ".endpoint")).read_text(encoding="utf8"))
        if endpoint["version"] != VERSION:
            raise RuntimeError("control protocol mismatch")
        key = endpoint["key"]
        req_id = secrets.token_hex(16)
        data = frame(dict(jsonrpc="2.0", version=VERSION, id=req_id, method=method, params=params))
        reader, writer = await asyncio.open_connection("127.0.0.1", endpoint["port"], limit=LIMIT)
        try:
            challenge = secrets.token_bytes(32)
            writer.write(challenge)
            await writer.drain()
            nonce = await reader.readexactly(32)
            proof = await reader.readexactly(32)
            if not hmac.compare_digest(proof, sign(key, b"server" + challenge, nonce)):
                raise ConnectionError("unverified service")
            writer.write(sign(key, nonce, data) + data)
            await writer.drain()
            mac = await reader.readexactly(32)
            reply = await receive(reader)
            if not hmac.compare_digest(mac, sign(key, nonce, b"reply" + reply)):
                raise ConnectionError("invalid control response")
            result = json.loads(reply)
            if result["id"] != req_id or result["jsonrpc"] != "2.0":
                raise ConnectionError("control response mismatch")
            if "error" in result:
                raise RuntimeError(result["error"]["message"])
            return result["result"]
        finally:
            writer.close()
