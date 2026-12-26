"""Persist the complete reviewed batch before dispatching its first board."""
from __future__ import annotations

import asyncio
import json

from .board_project import digest, reject
from .errors import RemoteError


class BoardBatches:
    def __init__(self, service):
        self.service = service
        self.db = service.runner.db
        self.db.execute("""CREATE TABLE IF NOT EXISTS board_batches(
            request_id TEXT PRIMARY KEY, intent TEXT NOT NULL, state TEXT NOT NULL, receipt TEXT NOT NULL)""")
        # A manager restart never schedules an unconfirmed suffix. Reconstruct
        # the last child's ID from its stable key on the next read.
        self.db.execute("UPDATE board_batches SET state='unknown' WHERE state IN ('running','waiting')")
        self.db.commit()

    def get(self, request_id, *, intent=None):
        row = self.db.execute("SELECT intent,state,receipt FROM board_batches WHERE request_id=?",
                              (request_id,)).fetchone()
        if not row:
            return None
        if intent is not None and intent != row[0]:
            reject("request_conflict", "批量请求编号已用于其他板卡或参数。")
        receipt = json.loads(row[2])
        receipt["state"] = row[1]
        for child in receipt["children"]:
            if child.get("submitted") and not child.get("id"):
                found = self.db.execute("""SELECT id FROM workflow_runs WHERE request_id=?
                  AND json_extract(context,'$.verification.batch')=?""", (child["request_id"], request_id)).fetchone()
                if found:
                    child["id"] = found[0]
        return receipt

    def _save(self, receipt, state):
        with self.db:
            self.db.execute("UPDATE board_batches SET state=?,receipt=? WHERE request_id=?",
                            (state, json.dumps(receipt), receipt["request_id"]))

    async def preview(self, selections):
        """Review the exact ordered set without reserving resources or launching a board."""
        if not isinstance(selections, list) or not 2 <= len(selections) <= 32:
            reject("invalid_params", "请指定 2 到 32 个板卡。")
        endpoints, targets, previews = set(), set(), []
        for options in selections:
            if (not isinstance(options, dict) or options.get("mode") != "verify"
                    or not isinstance(options.get("target"), str) or "workflow" in options
                    or {k: v for k, v in options.items() if k != "target"} !=
                    {k: v for k, v in selections[0].items() if k != "target"}):
                reject("invalid_params", "请选择同一个项目和验证方案中的板卡。")
            preview = await self.service.preflight(options)
            if options["target"] in targets or endpoints.intersection(preview["test_endpoints"]):
                reject("duplicate_board", "板卡重复或指向同一测试端点，请核对后再运行。", target=options["target"])
            targets.add(options["target"])
            endpoints.update(preview["test_endpoints"])
            previews.append(preview)
        return {"state": "ready", "boards": previews,
                "review_token": digest([selections, [item["review_token"] for item in previews]])}

    async def start(self, selections, request_id, review_token=None):
        service = self.service
        service.flows.library._check_request_id(request_id)
        if not isinstance(selections, list) or not 2 <= len(selections) <= 32:
            reject("invalid_params", "请指定 2 到 32 个板卡。")
        intent = digest(selections)
        async with service.lock:
            existing = self.get(request_id, intent=intent)
            if existing:
                return existing
            if service.submission(request_id):
                reject("request_conflict", "该编号已用于单板验证。")
            reviewed = await self.preview(selections)
            if review_token is not None and review_token != reviewed["review_token"]:
                reject("workflow_review_changed", "批次顺序、设备、方案、脚本或包已变化，请重新核对。",
                       business_input="not_sent")
            children, plans = [], []
            for index, (options, preview) in enumerate(zip(selections, reviewed["boards"], strict=True)):
                plans.append((options, preview["review_token"]))
                children.append({"request_id": "batch-" + digest([request_id, index, intent]),
                                 "review_token": preview["review_token"],
                                 "target": options["target"], "submitted": False})
            receipt = {"request_id": request_id, "children": children}
            with self.db:
                self.db.execute("INSERT INTO board_batches VALUES(?,?,'running',?)",
                                (request_id, intent, json.dumps(receipt)))
            service.manager.launch(self._drive(receipt, plans))
            return self.get(request_id)

    async def _wait_for_board(self, receipt, run_id):
        runner = self.service.runner
        while True:
            driver = runner.drivers.get(run_id)
            if driver:
                await asyncio.shield(driver)
            if runner.drivers.get(run_id) is not driver:
                continue
            state = runner.get(run_id)["state"]
            if state != "waiting":
                return state
            # A decision restarts the same run with a new driver. Never send
            # input to release the checkpoint or move on to the next board.
            self._save(receipt, "waiting")
            signal = runner.resume_signals[run_id] = asyncio.Event()
            try:
                await signal.wait()
            finally:
                runner.resume_signals.pop(run_id, None)
            self._save(receipt, "running")

    async def _drive(self, receipt, plans):
        final = "finished"
        try:
            for item, (options, token) in zip(receipt["children"], plans, strict=True):
                if self.service.manager.closing or self.service.manager.maintenance:
                    final = "stopped"
                    break
                item["submitted"] = True
                self._save(receipt, "running")
                try:
                    child = await self.service.start(options, item["request_id"], token, batch=receipt["request_id"])
                except RemoteError as exc:
                    item["error"] = exc.as_dict()
                    final = "failed" if exc.details.get("business_input") == "not_sent" else "unknown"
                    break
                item["id"] = child["id"]
                self._save(receipt, "running")
                state = await self._wait_for_board(receipt, child["id"])
                if state not in {"succeeded", "failed", "partial"}:
                    final = state
                    break
        except asyncio.CancelledError:
            final = "unknown"
            raise
        except Exception:
            final = "unknown"
        finally:
            self._save(receipt, final)
