"""Single authenticated native multi-client App Server per isolated v2 profile."""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import sys

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from .dispatch import Receipt, WrongTarget
from . import provider
from .owner import owner
from .rpc import call, listen
from .runner import save


class ProtocolError(Exception):
    pass


class Client:
    def __init__(self, ws):
        self.ws = ws
        self.seq = 0

    async def request(self, method, **params):
        self.seq += 1
        await self.ws.send(json.dumps(dict(id=self.seq, method=method, params=params)))
        async for raw in self.ws:
            message = json.loads(raw)
            if "method" in message:
                if "id" in message:
                    # The background connection cannot give user approval.
                    await self.ws.send(json.dumps(dict(id=message["id"], error=dict(
                        code=-32601, message="No interactive client available"))))
                continue
            if message.get("id") == self.seq:
                if "error" in message:
                    raise ProtocolError(method)
                return message["result"]
        raise ConnectionError("App Server disconnected")


@asynccontextmanager
async def connection(info):
    async with connect(info["url"], proxy=None, open_timeout=4, close_timeout=2,
                       additional_headers={"Authorization": "Bearer " + info["token"]},
                       max_size=32 * 1024 * 1024) as ws:
        client = Client(ws)
        await client.request("initialize", clientInfo={"name": "interrupt_v2", "version": "2"},
                             capabilities={"experimentalApi": True})
        await ws.send(json.dumps({"method": "initialized"}))
        yield client


def windows_session_job():
    # Only Session and its App Server belong to this job. Independently
    # scheduled Delivery and Runner processes must never inherit it.
    import win32api
    import win32job
    job = win32job.CreateJobObject(None, "InterruptSession-" + secrets.token_hex(24))
    kind = win32job.JobObjectExtendedLimitInformation
    limits = win32job.QueryInformationJobObject(job, kind)
    limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, kind, limits)
    return job


async def serve(home, binary):
    home = home.resolve()
    with owner(home, "session"):
        profile = home / "codex"
        profile.mkdir(mode=0o700, exist_ok=True)
        if profile.is_symlink() or profile.resolve() != profile:
            raise ValueError("invalid Codex profile")
        identity = profile / "interrupt-id.json"
        if not identity.exists():
            save(identity, secrets.token_hex(24))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            url = f"ws://127.0.0.1:{sock.getsockname()[1]}"
        token = secrets.token_urlsafe(48)
        info = dict(url=url, token=token, backend=json.loads(identity.read_text()))
        overrides, credentials, info["provider"] = provider.prepare(home)
        job = windows_session_job() if os.name == "nt" else None
        mcp_args = ["-I", "-m", "interrupt_v2.cli", "--home", str(home), "mcp", "--mode", "full"]
        proc = await asyncio.create_subprocess_exec(
            str(Path(binary).resolve(strict=True)), *overrides,
            "-c", "mcp_servers.interrupt.command=" + json.dumps(sys.executable, ensure_ascii=False),
            "-c", "mcp_servers.interrupt.args=" + json.dumps(mcp_args, ensure_ascii=False),
            "app-server", "--listen", url,
            "--ws-auth", "capability-token", "--ws-token-sha256", hashlib.sha256(token.encode()).hexdigest(),
            "--disable", "plugins", env=dict(os.environ, **credentials, CODEX_HOME=str(profile)),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL)
        try:
            if job is not None:
                import win32api
                import win32con
                import win32job
                handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE,
                                              False, proc.pid)
                try:
                    win32job.AssignProcessToJobObject(job, handle)
                finally:
                    handle.Close()
            async with asyncio.timeout(25):
                while proc.returncode is None:
                    try:
                        async with connection(info):
                            break
                    except OSError:
                        await asyncio.sleep(.1)
                else:
                    raise RuntimeError("App Server failed to start")
                try:
                    async with connect(url, proxy=None):
                        raise RuntimeError("App Server accepted unauthenticated connection")
                except InvalidStatus as exc:
                    if exc.response.status_code not in (401, 403):
                        raise

            async def handle(method, params):
                if method in ("connect", "maintenance_inspect"):
                    if method == "connect" and info["provider"]:
                        try:
                            _, _, active = await asyncio.to_thread(provider.prepare, home)
                        except (OSError, KeyError, ValueError) as exc:
                            raise ValueError("provider configuration unavailable or changed") from exc
                        if active != info["provider"]:
                            raise ValueError("provider profile changed")
                    return info
                if method == "health":
                    return dict(state="ready", backend=info["backend"], pid=proc.pid, python=sys.executable)
                raise ValueError("unknown method")

            async with listen(home, "session", handle):
                await proc.wait()
                raise RuntimeError("App Server exited")
        finally:
            if proc.returncode is None:
                proc.terminate()
                await proc.wait()
            if job is not None:
                job.Close()


class Backend:
    def __init__(self, home):
        self.home = home

    @asynccontextmanager
    async def verified(self, thread, item=None):
        try:
            info = await call(self.home, "session", "connect")
        except RuntimeError as exc:
            raise WrongTarget from exc
        async with connection(info) as client:
            try:
                target = (await client.request("thread/read", threadId=thread, includeTurns=False))["thread"]
                account = await provider.identity(client, info, target)
                identity = (info["backend"], account, thread)
                if item and identity != (item["backend_id"], item["account_ref"], item["thread_id"]):
                    raise WrongTarget
                if target["id"] != thread:
                    raise WrongTarget
            except ProtocolError as exc:
                raise WrongTarget from exc
            yield client, identity, target

    async def verify(self, thread):
        async with self.verified(thread) as (_, identity, _):
            return identity

    async def prepare(self, item):
        async with self.verified(item["thread_id"], item) as (client, _, thread):
            status = thread["status"]["type"]
            if status == "active":
                turns = (await client.request("thread/turns/list", threadId=thread["id"], limit=1))["data"]
                if turns and turns[0]["status"] == "inProgress":
                    return "steer", turns[0]["id"]
            if status in ("idle", "notLoaded"):
                return "start", None
            raise RuntimeError("thread busy")

    async def submit(self, item, expected):
        async with self.verified(item["thread_id"], item) as (client, _, thread):
            params = dict(threadId=thread["id"], input=[dict(type="text", text=item["prompt"])])
            if expected:
                result = await client.request("turn/steer", expectedTurnId=expected, **params)
                return Receipt(result["turnId"])
            if thread["status"]["type"] == "notLoaded":
                await client.request("thread/resume", threadId=thread["id"])
            result = await client.request("turn/start", **params)
            return Receipt(result["turn"]["id"])

    async def lookup(self, item):
        async with self.verified(item["thread_id"], item) as (client, _, thread):
            history = await client.request("thread/read", threadId=thread["id"], includeTurns=True)
            if history["thread"]["id"] != thread["id"]:
                raise WrongTarget
            matches = []
            for turn in history["thread"]["turns"]:
                if item.get("candidate_turn") and turn["id"] != item["candidate_turn"]:
                    continue
                if item["turn_id"] and turn["id"] != item["turn_id"]:
                    continue
                if (item["turn_id"] and not item.get("candidate_turn")) or any(
                        part.get("type") == "text" and part.get("text") == item["prompt"]
                        for entry in turn["items"] if entry.get("type") == "userMessage"
                        for part in entry["content"]):
                    state = {"inProgress": "running", "completed": "completed",
                             "interrupted": "failed", "failed": "failed"}.get(turn["status"], "unknown")
                    matches.append(Receipt(turn["id"], state))
            return matches[0] if len(matches) == 1 else None
