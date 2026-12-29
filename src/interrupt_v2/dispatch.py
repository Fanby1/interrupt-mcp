"""Single-owner asynchronous delivery loop. The database is the durable queue."""
import asyncio
from collections import defaultdict
from dataclasses import dataclass
import logging
import random
import time

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer


async def database_call(fn, *args, **kwargs):
    """Cancellation must not release profile ownership before SQLite closes."""
    operation = asyncio.create_task(asyncio.to_thread(fn, *args, **kwargs))
    try:
        return await asyncio.shield(operation)
    except asyncio.CancelledError:
        await asyncio.gather(operation, return_exceptions=True)
        raise


class WrongTarget(Exception):
    """Cannot verify the original backend, account or thread."""


class Rejected(Exception):
    """Backend explicitly guarantees no input was accepted."""


@dataclass(frozen=True)
class Receipt:
    turn_id: str
    state: str = "running"


WAITING = ("waiting_on_approval", "waiting_on_input")


class Dispatcher:
    def __init__(self, store, backend):
        self.store = store
        self.backend = backend
        self.wake = asyncio.Event()
        self.dirty = set()
        self.rescan = True
        self.lock = asyncio.Lock()
        self.calls = asyncio.Semaphore(8)
        self.offline = {}
        self.degraded = {}
        self.channels = set()
        self.inflight = {}
        self.last_scan = None

    def changed(self, channel=None):
        if channel is None:
            self.rescan = True
        elif channel in self.channels:
            self.dirty.add(channel)
        else:
            return
        self.wake.set()

    async def scan(self, dirty=None):
        groups = defaultdict(list)
        for w in await database_call(self.store.waiting, dirty):
            groups[w["channel_id"]].append(w)
        if dirty is None:
            self.channels = set(groups)
        else:
            self.channels.difference_update(dirty)
            self.channels.update(groups)
        for channel in groups:
            try:
                await database_call(self.store.match, channel, groups[channel])
                self.degraded.pop(channel, None)
            except Exception as exc:
                self.degraded[channel] = type(exc).__name__
        if dirty is None:
            self.last_scan = time.time()

    async def step(self, item):
        async def move(status, **kwargs):
            return await database_call(self.store.move, item, status, **kwargs)

        phase = item["status"]
        backend = item["backend_id"]
        try:
            async with self.calls, asyncio.timeout(15):
                if phase == "queued":
                    # prepare must verify the binding and choose start or a specific active turn.
                    mode, expected = await self.backend.prepare(item)
                    if mode not in ("start", "steer") or (mode == "steer" and not expected):
                        raise WrongTarget("unverified submission mode")
                    if not await move("submitting", mode=mode, expected=expected):
                        return  # cancellation won
                    phase = "submitting"
                    item.update(status=phase, mode=mode, expected_turn=expected, prepared_here=True)
                    receipt = await self.backend.submit(item, expected)
                else:
                    # Never replay a submission on an ambiguous transport failure.
                    receipt = await self.backend.lookup(item)
            self.offline.pop(backend, None)
        except WrongTarget:
            await move("blocked", reason="target_unverified")
            return
        except Rejected:
            if phase == "queued" or item.get("prepared_here"):
                await move("queued", reason="rejected", delay=1)
            else:
                await move("uncertain", reason="recheck_failed")
            return
        except Exception as exc:
            delay = min(60, 2 ** min(6, item["failures"]) * random.uniform(1, 1.2))
            if isinstance(exc, (ConnectionError, TimeoutError)):
                self.offline[backend] = time.monotonic() + delay
            await move("reconciling" if phase == "submitting" else phase,
                       reason=type(exc).__name__, delay=delay)
            return

        if not receipt or not receipt.turn_id or (item["turn_id"] and item["turn_id"] != receipt.turn_id):
            await move("uncertain", reason="missing_or_inconsistent_receipt")
        elif item["mode"] == "steer" and receipt.turn_id != item["expected_turn"]:
            await move("uncertain", reason="active_turn_changed")
        elif item["mode"] == "steer":
            await move("accepted", turn=receipt.turn_id)
        elif receipt.state in WAITING:
            await move("tracking", reason=receipt.state, turn=receipt.turn_id, delay=5)
        elif receipt.state == "running":
            await move("tracking", turn=receipt.turn_id, delay=2)
        elif receipt.state in ("completed", "failed"):
            await move("completed" if receipt.state == "completed" else "turn_failed", turn=receipt.turn_id)
        else:
            await move("uncertain", reason="unknown_turn_state", turn=receipt.turn_id)

    async def decide(self, delivery_id, revision, action, turn_id=None, accept_duplicate_risk=False):
        item = await database_call(self.store.delivery, delivery_id, internal=True)
        if item["status"] not in ("uncertain", "blocked") or item["revision"] != revision:
            raise ValueError("inspect the current unresolved delivery first")
        turn = None
        if action == "abandon":
            status = "abandoned"
        elif action == "resend":
            if accept_duplicate_risk is not True or item["status"] != "uncertain":
                raise ValueError("manual resend requires explicit duplicate-risk acceptance")
            await self.backend.prepare(item)
            status = "queued"
        elif action == "recheck" and item["status"] == "blocked" and not item["mode"]:
            # No submission intent was ever written. Revalidate before admission.
            await self.backend.prepare(item)
            status = "queued"
        elif action in ("recheck", "associate"):
            if action == "associate":
                if not turn_id:
                    raise ValueError("turn_id required")
                item["candidate_turn"] = turn_id
            receipt = await self.backend.lookup(item)
            if not receipt or not receipt.turn_id or (
                    item["turn_id"] and item["turn_id"] != receipt.turn_id) or (
                    item["mode"] == "steer" and item["expected_turn"] != receipt.turn_id) or (
                    action == "associate" and turn_id != receipt.turn_id):
                status = "uncertain"
            else:
                turn = receipt.turn_id
                status = "accepted" if item["mode"] == "steer" else {
                    "running": "tracking", **dict.fromkeys(WAITING, "tracking"), "completed": "completed", "failed": "turn_failed"
                }.get(receipt.state, "uncertain")
        else:
            raise ValueError("unknown delivery decision")
        result = await database_call(self.store.decide, item, action, status, turn)
        self.wake.set()
        return result

    async def _dispatch(self, row):
        try:
            await self.step(row)
        except Exception as exc:
            logging.error("delivery step failed: %s", type(exc).__name__)
            # Let a failed database write cool down before the next inspection.
            await asyncio.sleep(1)
        finally:
            self.inflight.pop(row["binding_id"], None)
            self.wake.set()

    async def tick(self, *, wait=True):
        async with self.lock:
            slots = 8 - len(self.inflight)
            if slots:
                offline = tuple(key for key, deadline in self.offline.items()
                                if deadline > time.monotonic())
                heads = await database_call(self.store.heads, slots, tuple(self.inflight), offline)
                for row in heads:
                    self.inflight[row["binding_id"]] = asyncio.create_task(self._dispatch(row))
            pending = list(self.inflight.values())
        if wait and pending:
            await asyncio.gather(*pending)

    async def run(self, sweep=30, *, indexed=None):
        loop = asyncio.get_running_loop()
        dispatcher = self

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event):
                if event.event_type in ("modified", "created", "deleted", "moved"):
                    from pathlib import Path
                    for path in (event.src_path, event.dest_path):
                        if path:
                            loop.call_soon_threadsafe(dispatcher.changed, Path(path).parent.name)

        observer = Observer()
        observer.schedule(Handler(), str(self.store.channels), recursive=True)
        try:
            try:
                observer.start()
            except (OSError, RuntimeError):
                self.degraded["observer"] = "polling"
                sweep = 2
            next_scan = 0
            while True:
                self.wake.clear()
                dirty, self.dirty = self.dirty, set()
                try:
                    if self.rescan or loop.time() >= next_scan:
                        self.rescan = False
                        next_scan = loop.time() + sweep
                        await self.scan()
                        if indexed is not None:
                            indexed.set()
                    elif dirty:
                        await self.scan(dirty)
                    await self.tick(wait=False)
                except Exception:
                    logging.exception("delivery cycle failed")
                    self.rescan = True
                try:
                    await asyncio.wait_for(self.wake.wait(), 1)
                except TimeoutError:
                    pass
        finally:
            tasks = list(self.inflight.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            observer.stop()
            if observer.is_alive():
                await asyncio.to_thread(observer.join)
