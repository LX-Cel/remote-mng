"""The manager is the sole owner of discovery, execution and durable action receipts."""
from __future__ import annotations

import asyncio
from copy import deepcopy

from ..errors import RemoteError
from ..rpc_dispatch import call_handler
from . import API_VERSION
from .access import Access, bind, execute
from .contract import DIGEST, arguments, encode, label, require, valid_id, workflow_requirements
from .journal import Journal, signature
from .registry import Registry
from .worker import Workers, runtime_program


def split_id(name):
    if not isinstance(name, str) or name.count(".") != 1:
        raise RemoteError("invalid_params", "Use an action ID such as notes.echo")
    return tuple(map(valid_id, name.split(".")))


def resolve(registry, action, expected=None, *, contribution=None, metadata_only=False):
    key, verb = split_id(action)
    entry = registry.entries().get(key)
    if not entry or not entry["enabled"]:
        raise RemoteError("extension_disabled", "The extension is missing or disabled")
    spec = entry["active"]
    if expected is not None and expected != spec["sha256"]:
        raise RemoteError("extension_changed", "The installed version changed. Review the action again.")
    package = registry.package(key, spec, metadata_only=metadata_only)
    for cap in package.spec["capabilities"]:
        if cap["id"] == verb:
            if contribution and contribution not in cap["contributions"]:
                raise RemoteError("extension_permission", "This action is not registered for that use")
            runtime_program(package.spec["runtime"])
            return package, cap, spec.get("settings", {})
    raise RemoteError("extension_missing", "Unknown extension action")


class ExtensionHost:
    def __init__(self, manager):
        self.manager = manager
        self.registry = Registry(manager.config.home)
        self.journal = Journal(manager.store.db)
        self.workers = Workers()
        self.active = {}
        self.pending_events = set()

    async def call(self, method, params):
        methods = {"list": self.catalog, "show": self.show, "run": self.run, "get": self.get,
                   "cancel": self.cancel, "history": self.journal.history}
        if method not in methods:
            raise RemoteError("unknown_method", "Unknown extension method")
        return await call_handler("extension." + method, methods[method], params)

    async def catalog(self, contribution=None):
        return await asyncio.to_thread(self._discover, contribution)

    def _discover(self, contribution):
        extensions, actions = [], []
        for key, entry in sorted(self.registry.entries().items()):
            overview = {"id": key, "enabled": entry["enabled"], "sha256": entry["active"]["sha256"]}
            extensions.append(overview)
            try:
                package = self.registry.package(key, entry["active"], metadata_only=True)
            except RemoteError as error:
                overview["error"] = error.as_dict()
                continue
            spec = package.spec
            overview.update(name=spec["name"], version=spec["version"], permissions=package.permissions)
            if not entry["enabled"]:
                continue
            try:
                runtime_program(spec["runtime"])
            except RemoteError as error:
                overview["error"] = error.as_dict()
                continue
            for cap in spec["capabilities"]:
                if contribution is not None and contribution not in cap["contributions"]:
                    continue
                if "workflow.steps" in cap["contributions"]:
                    cap = {**cap, "workflow": workflow_requirements(cap["permissions"])}
                actions.append({**cap, "action": key + "." + cap["id"], "extension": spec["name"],
                                "sha256": package.digest, "version": spec["version"]})
        return {"apiVersion": API_VERSION, "extensions": extensions, "actions": actions}

    async def show(self, id):
        entry = self.registry.entries().get(valid_id(id))
        if not entry:
            raise RemoteError("extension_missing", "Extension is not installed")
        package = await asyncio.to_thread(self.registry.package, id, entry["active"], metadata_only=True)
        return {**package.describe(), "enabled": entry["enabled"]}

    async def run(self, action, request_id, sha256, input=None, context=None):
        if not isinstance(sha256, str) or not DIGEST.fullmatch(sha256):
            raise RemoteError("invalid_params", "Use the SHA-256 returned by extension list or show")
        return await self.start(action, request_id, input, context, sha256)

    async def start(self, action, request_id, data=None, context=None, digest=None, *, event=None,
                    contribution=None, settings_hash=None):
        data = {} if data is None else data
        context = {} if context is None else context
        stamp = signature(action, data, context, digest, event, contribution)
        if old := self.journal.lookup(request_id, stamp):
            return old
        try:
            package, cap, settings = await asyncio.to_thread(
                resolve, self.registry, action, digest, contribution=contribution)
            if old := self.journal.lookup(request_id, stamp):
                return old
            data, scope, access = self._prepare(package, cap, settings, data, context, event, settings_hash)
        except RemoteError as exc:
            # Another caller may have committed this ID while the package was being read.
            # Never describe an accepted request or lost response as safe to resubmit.
            if old := self.journal.lookup(request_id, stamp):
                return old
            raise RemoteError(exc.code, exc.message, {**exc.details, "business_input": "not_sent"}) from exc
        receipt = self.journal.start(request_id, stamp, package, action, scope, event)
        task = self.manager.launch(self._perform(receipt, package, cap, data, access, event))
        self.active[request_id] = (task, receipt)
        task.add_done_callback(lambda _: self._settle(request_id))
        return deepcopy(receipt)

    def _prepare(self, package, cap, settings, data, context, event, settings_hash):
        if self.manager.closing or self.manager.maintenance:
            raise RemoteError("update_in_progress", "The manager is closing")
        if len(self.active) >= 12:
            raise RemoteError("extension_busy", "Finish a running action before starting another")
        if "transport.routes" in cap["contributions"]:
            raise RemoteError("extension_permission", "Only the SSH transport can open a route")
        if event and event["type"] not in cap["events"]:
            raise RemoteError("extension_changed", "The extension no longer subscribes to that event")
        if settings_hash:
            from .packages import sha
            if sha(encode(settings)) != settings_hash:
                raise RemoteError("extension_changed", "Extension settings changed since preflight")
        data = arguments(data, cap["input"])
        scope = bind(self.manager, context)
        approved_settings = encode(settings)
        settings = arguments(settings, package.spec.get("settings", {"type": "object"}))

        def check_approval():
            entry = self.registry.entries().get(package.spec["id"])
            if not entry or not entry["enabled"]:
                raise RemoteError("extension_disabled", "The extension was disabled during this run")
            active = entry["active"]
            if (active["sha256"] != package.digest or active["permissions"] != package.permissions
                    or encode(active.get("settings", {})) != approved_settings):
                raise RemoteError("extension_changed", "The active extension or its settings changed during this run")

        access = Access(self.manager, cap, scope, settings, approval=check_approval)
        return data, scope, access

    def _settle(self, request_id):
        item = self.active.pop(request_id, None)
        if item:
            self.journal.finish(item[1], "cancelled")

    async def _perform(self, receipt, package, cap, data, access, event):
        def progress(percent, message):
            require(type(percent) is int and 0 <= percent <= 100 and isinstance(message, str))
            if message:
                label(message, 160)
            receipt.update(progress=percent, message=message)

        state, result = "unknown", {}
        try:
            output = await execute(self.workers, package, cap, data, access, progress, event)
            state, result = "succeeded", {"output": output, "progress": 100, "reads": sorted(access.reads)}
        except asyncio.CancelledError:
            state = "cancelled"
        except RemoteError as error:
            state = "unknown" if error.code in {"extension_exited", "extension_timeout", "extension_process"} else "failed"
            result = {"error": error.as_dict()}
        except Exception:
            result = {"error": {"code": "extension_interrupted", "message": "No confirmed extension result"}}
        finally:
            self.journal.finish(receipt, state, **result)
            self.active.pop(receipt["request_id"], None)

    async def get(self, request_id, wait=0):
        if type(wait) not in (float, int) or not 0 <= wait <= 20:
            raise RemoteError("invalid_params", "Use a wait of 0 to 20 seconds")
        receipt = self.journal.lookup(request_id)
        if wait and (active := self.active.get(request_id)):
            await asyncio.wait([active[0]], timeout=wait)
            receipt = self.journal.lookup(request_id)
        if receipt["state"] == "running" and (active := self.active.get(request_id)):
            return deepcopy(active[1])
        return receipt

    async def cancel(self, request_id):
        receipt = self.journal.lookup(request_id)
        if active := self.active.get(request_id):
            task = active[0]
            if not task.cancelling():
                task.cancel()
            await asyncio.wait([task])
            self._settle(request_id)
            return self.journal.lookup(request_id)
        return receipt

    def publish(self, kind, identifier, state, context):
        event = {"type": kind, "id": identifier, "state": state}
        if len(self.pending_events) >= 64:
            return
        task = self.manager.launch(self._deliver(event, context))
        self.pending_events.add(task)
        task.add_done_callback(self.pending_events.discard)

    async def _deliver(self, event, context):
        try:
            catalog = await self.catalog()
        except (RemoteError, OSError):
            return
        for action in catalog["actions"]:
            if event["type"] not in action["events"]:
                continue
            request = "event-" + signature(event, action["action"])
            try:
                await self.start(action["action"], request, context=context, digest=action["sha256"], event=event)
            except RemoteError:
                continue  # A stale registration never blocks the service publishing the event.

    async def close(self):
        for task in self.pending_events:
            task.cancel()
        await asyncio.gather(*self.pending_events, return_exceptions=True)
        for request_id in list(self.active):
            await self.cancel(request_id)
        await self.workers.close()
