"""Delivery service lifecycle, independent of Session availability."""
import asyncio
import json
import logging
import os
import sys

from .control import Control
from .evidence import implementation
from .dispatch import Dispatcher, database_call
from .owner import owner
from .rpc import listen
from .runs import Runs


class Delivery:
    def __init__(self, home, backend, host):
        self.implementation = implementation()
        self.store = Control(home)
        self.runs = Runs(self.store, host)
        self.dispatch = Dispatcher(self.store, backend)
        self.launch = asyncio.Event()
        self.ready = False

    async def handle(self, method, params):
        if method == "health":
            return {"implementation": self.implementation, "python": sys.executable,
                    "service_pid": os.getpid(), "state": "ready" if self.ready else "recovering",
                    "degraded": dict(list(self.dispatch.degraded.items())[:20]), "actions": ["notify"],
                    "last_scan": self.dispatch.last_scan, "inflight": len(self.dispatch.inflight),
                    **await database_call(self.store.inventory)}
        if not self.ready:
            raise ValueError("recovering")
        if method == "maintenance":
            if (self.store.home / "offline.json").exists():
                raise ValueError("unfinished offline route transaction")
            journal = self.store.home / "switch.json"
            if journal.exists():
                tx = json.loads(journal.read_text(encoding="utf8"))
                if params.get("switch") != tx["backup"] or params["mode"] not in ("paused", tx["gate"]):
                    raise ValueError("unfinished switch: run recover")
            elif "switch" in params:
                raise ValueError("stale switch")
            result = await database_call(self.store.inventory, params["mode"])
            self.dispatch.changed()
            self.launch.set()
            return result
        if method in ("seal", "prune"):
            from .retention import seal, prune
            return await database_call(seal if method == "seal" else prune, self.store, **params)
        if method == "inspect":
            return await database_call(self.store.delivery, params["delivery_id"])
        if method == "decide":
            return await self.dispatch.decide(**params)
        if method == "list":
            return await database_call(self.store.listing, **params)
        if method == "bind":
            identity = await self.dispatch.backend.verify(params["thread_id"])
            return await database_call(self.store.bind, *identity)
        actions = {"run_start": self.store.run_start, "run_stop": self.runs.stop,
                   "run_get": self.runs.get, "watch_once": self.store.watch_once,
                   "watch_get": self.store.watch_get, "watch_cancel": self.store.watch_cancel}
        if method not in actions:
            raise ValueError("unknown method")
        result = await database_call(actions[method], **params)
        if method in ("watch_once", "watch_cancel", "run_start"):
            self.dispatch.changed()
        if method in ("run_start", "run_stop"):
            self.launch.set()
        return result

    async def monitor(self):
        while True:
            self.launch.clear()
            try:
                await database_call(self.runs.reconcile)
            except Exception:
                logging.exception("worker reconciliation failed")
            try:
                await asyncio.wait_for(self.launch.wait(), 2)
            except TimeoutError:
                pass

    async def run(self):
        async with listen(self.store.home, "delivery", self.handle):
            await database_call(self.runs.reconcile, launch=False)
            indexed = asyncio.Event()
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(self.dispatch.run(indexed=indexed))
                await indexed.wait()
                tasks.create_task(self.monitor())
                self.ready = True
                await asyncio.Future()


async def serve(home, backend, host):
    with owner(home, "delivery"):
        await Delivery(home, backend, host).run()
