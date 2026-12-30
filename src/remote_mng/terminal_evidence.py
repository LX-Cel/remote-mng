"""Local evidence for the console, CLI and MCP. No transport or input authority here."""
from __future__ import annotations

import asyncio
import json
import re
import time

from . import terminal_output as transcript
from . import workbench
from .activity import linked_runs
from .errors import RemoteError
from .rpc_dispatch import call_handler
from .terminal_output import identifier, integer, invalid


FIELDS = {
    "blocks": {"session_id", "before", "limit"},
    "output": {"session_id", "block", "query", "exclude", "regex", "case_sensitive", "context",
               "offset", "tail", "before_offset", "limit"},
    "compare": {"session_id", "block", "baseline"},
    "context": {"session_id", "ids"},
    "timeline": {"session_id", "after_event"},
    "mark": {"session_id", "offset", "remove"},
    "guide": {"workflow_id", "run_id"},
}


def initialize(db):
    with db:
        db.execute("""CREATE INDEX IF NOT EXISTS terminal_blocks_by_session ON records(
            json_extract(data,'$.session_id'),json_extract(data,'$.created_at') DESC,id DESC)
            WHERE kind='session_exec'""")
        # A marker is a reference, never a copy of a device log, label, password or tab ID.
        db.execute("""CREATE TABLE IF NOT EXISTS terminal_bookmarks(
            session_id TEXT NOT NULL, cursor INTEGER NOT NULL, created REAL NOT NULL,
            PRIMARY KEY(session_id,cursor))""")


def _actor(source):
    from .session_collaboration import public_actor

    actor = public_actor(source)
    return {"kind": actor.get("kind", "unknown"), "name": actor.get("name")}


def _visible(record):
    from .agent_intents import _sensitive

    value = record.get("command")
    return bool(record.get("sensitive") is False and isinstance(value, str)
                and value.strip() and not _sensitive(value) and not transcript.private_text(value))


def _block(manager, record):
    receipt = manager.collaboration.shell_receipt(record)
    if record["session_id"] not in manager.sessions:
        receipt.pop("tracking", None)
    command = record["command"] if _visible(record) else None
    return {
        **receipt, "command": command[:4096] if command else None, "hidden": not command,
        "command_truncated": bool(command and len(command) > 4096),
        "actor": _actor(record.get("created_by")), "cursor": record.get("cursor"),
        "started_at": record.get("started_at") or record["created_at"], "finished_at": record.get("finished_at"),
        "output_range": receipt["output_range"] if command else None,
    }


_KINDS = {"session": "共享终端", "local": "本机", "remote": "远程命令", "job": "后台任务",
          "transfer": "传输", "test": "交互测试", "confirm": "人工确认", "report": "报告"}


def _caption(value):
    return value if workbench._safe(value) else "已隐藏"


def _plan(step):
    """Describe gates, never embed local command bodies, secrets or device bindings."""
    requirements = []
    if step.get("capture_version"):
        requirements.append("记录待加载版本")
    if source := step.get("verify_version_from"):
        requirements.append(f"回读版本须与 {source} 一致")
    if step.get("produces"):
        requirements.append("核对生成文件和摘要")
    if step["kind"] == "transfer":
        requirements.append("核对传输方向、文件和目标位置")
    if step["kind"] == "confirm":
        requirements.append("等待人工确认")
    if step["kind"] == "test":
        requirements.append("核对本次测试的开始、完成和通过证据")
    return {"when": step.get("when", "success"), "checks": requirements}


def _markdown(guide):
    """A portable outline. Executable definitions still travel through workflow export."""
    def literal(text):
        return "\x60" + re.sub(r"[\x60\r\n<>]", " ", str(text)) + "\x60"

    lines = ["# " + literal(_caption(guide["name"])), "", f"修订 {guide['revision']}", ""]
    if guide.get("test_verdict") and guide["test_verdict"] != "not_evaluated":
        lines += ["本次测试判定 " + literal(guide["test_verdict"]), ""]
    for step in guide.get("steps", guide.get("timeline", [])):
        label = literal(_caption(step.get("label") or step["id"]))
        kind = _KINDS.get(step["kind"], step["kind"])
        role = " · " + literal(step["role"]) if step.get("role") else ""
        lines.append(f"{step['number']}. {label} · {kind}{role} · {literal(step['id'])}")
        if step.get("needs"):
            lines.append("   - 依赖 " + "、".join(map(literal, step["needs"])))
        if step.get("when") and step["when"] != "success":
            lines.append("   - " + {"failure": "前置失败时执行", "settled": "前置结束后执行"}[step["when"]])
        lines.extend("   - " + literal(check) for check in step.get("checks", []))
        if step["state"] != "planned":
            lines.append("   - 状态 " + literal(step["state"]))
        if "version_matched" in step:
            lines.append("   - 版本" + ("一致" if step["version_matched"] else "未确认一致"))
        if step["kind"] == "test" and "verdict" in step:
            lines.append("   - TI " + literal(step["verdict"]))
        if step.get("log_incomplete") or step.get("output_truncated") or step.get("stderr_truncated"):
            lines.append("   - 原始记录有缺口，请核对证据")
    lines += ["", "按项目定义复核设备、文件和通过条件。执行前须在本机完成绑定与预览。"]
    return "\n".join(lines) + "\n"


class TerminalEvidence:
    def __init__(self, manager):
        self.manager = manager
        self.store = manager.store
        self.db = self.store.db
        self.checkpoints = transcript.Checkpoints()

    async def call(self, action, params):
        if action not in FIELDS:
            raise RemoteError("unknown_method", "Unknown terminal action")
        return await call_handler("terminal." + action, getattr(self, action), params)

    def _session(self, session_id):
        item = self.store.get(identifier(session_id))
        if item["kind"] != "session":
            raise RemoteError("not_a_session", "请选择原始终端会话。")
        return item

    def _record(self, session_id, block):
        record = self.store.get(identifier(block))
        if record["kind"] != "session_exec" or record.get("session_id") != session_id:
            raise RemoteError("terminal_block_mismatch", "命令与当前会话不匹配，请重新选择。")
        return record

    def _blocks(self, session_id, before, limit):
        where = ""
        values = [session_id]
        if before is not None:
            anchor = self._record(session_id, before)
            # Read both sides of the boundary with SQLite's JSON parser. Its
            # timestamp can round differently from Python's decoded float.
            where = """AND (json_extract(data,'$.created_at'),id) <
                (SELECT json_extract(data,'$.created_at'),id FROM records WHERE id=?)"""
            values.append(anchor["id"])
        records = self.db.execute(f"""SELECT data FROM records WHERE kind='session_exec'
            AND json_extract(data,'$.session_id')=? {where}
            ORDER BY json_extract(data,'$.created_at') DESC,id DESC LIMIT ?""", (*values, limit))
        return [json.loads(row[0]) for row in records]

    def _marks(self, session_id):
        return [row[0] for row in self.db.execute(
            "SELECT cursor FROM terminal_bookmarks WHERE session_id=? ORDER BY cursor", (session_id,))]

    def blocks(self, session_id, before=None, limit=32):
        session = self._session(session_id)
        records = self._blocks(session_id, before, integer(limit, 1, 64) + 1)
        items = [_block(self.manager, r) for r in records[:limit]]
        return {"session_id": session_id, "target": session["target"], "blocks": items,
                "before": items[-1]["id"] if len(records) > limit else None,
                "bookmarks": self._marks(session_id), "notice": transcript.NOTICE}

    def mark(self, session_id, offset, remove=False):
        self._session(session_id)
        integer(offset)
        if type(remove) is not bool:
            invalid("请选择添加或移除书签。")
        with self.db:
            if remove:
                self.db.execute("DELETE FROM terminal_bookmarks WHERE session_id=? AND cursor=?", (session_id, offset))
            else:
                page = self.store.read(session_id, offset=offset, limit=1)
                if page["gap"] or not page["data"]:
                    raise RemoteError("terminal_output_missing", "原始位置已不可用，无法添加书签。")
                saved = self._marks(session_id)
                if len(saved) >= 100 and offset not in saved:
                    invalid("本会话已有 100 个书签，请先移除一个。")
                self.db.execute("INSERT OR IGNORE INTO terminal_bookmarks VALUES(?,?,?)",
                                (session_id, offset, time.time()))
        return {"session_id": session_id, "bookmarks": self._marks(session_id)}

    async def output(self, session_id, block=None, query="", exclude="", regex=False, case_sensitive=False,
                     context=0, offset=None, tail=False, limit=160, before_offset=None):
        self._session(session_id)
        if any(type(flag) is not bool for flag in (regex, case_sensitive, tail)):
            invalid("正则、大小写与末尾选项必须是布尔值。")
        begin, stop = 0, self.store.size(session_id)
        if block is not None:
            item = _block(self.manager, self._record(session_id, block))
            bounds = item["output_range"]
            if not bounds or bounds["end"] > stop:
                raise RemoteError("terminal_range_unavailable", "没有可公开且边界明确的输出，请查原始回执。")
            begin, stop = bounds["start"], bounds["end"]
        result = await transcript.page(
            self.store, self.checkpoints, session_id, begin, stop, offset, tail, before_offset,
            query=query, exclude=exclude, regex=regex,
            case_sensitive=case_sensitive, context=integer(context, 0, 8), limit=integer(limit, 1, 300))
        return {"session_id": session_id, "block": block, "bookmarks": self._marks(session_id), **result}

    def timeline(self, session_id, after_event=0):
        session = self._session(session_id)
        raw = self.manager.collaboration.events(session_id, integer(after_event))
        events = []
        for row in raw:
            event = {k: row[k] for k in ("sequence", "kind", "mode", "outcome", "at", "cursor") if k in row}
            event["actor"] = _actor(row.get("actor"))
            if receipt := row.get("command_receipt"):
                event.update(block=receipt["id"], state=receipt["state"], exit_code=receipt["exit_code"])
            events.append(event)
        result = {"session_id": session_id, "target": session["target"], "state": session["state"],
                  "events": events, "after_event": events[-1]["sequence"] if events else after_event,
                  "has_more": len(events) == 100}
        # A device name, alias or time overlap is not sufficient to link a
        # verification. Require the frozen step to reference this exact session.
        if not after_event or any("block" in event for event in events):
            rows = self.db.execute("""SELECT id,name,state,created_at FROM workflow_runs AS w
                WHERE instr(w.record,?)>0 AND EXISTS (
                    SELECT 1 FROM json_tree(w.record, '$.steps') v
                    WHERE v.key='session_id' AND v.value=?)
                ORDER BY created_at DESC,id DESC LIMIT 13""", (session_id, session_id)).fetchall()
            result["runs"] = [{"id": rid, "name": _caption(name), "state": state, "created_at": at}
                              for rid, name, state, at in rows[:12]]
            result["runs_limited"] = len(rows) > 12
        return result

    async def compare(self, session_id, block, baseline=None):
        self._session(session_id)
        current = self._record(session_id, block)
        if baseline is None:
            if not _visible(current):
                raise RemoteError("terminal_range_unavailable", "敏感命令不参与对比。")
            row = self.db.execute("""SELECT id FROM records WHERE kind='session_exec'
                AND json_extract(data,'$.session_id')=? AND json_extract(data,'$.command')=?
                AND json_extract(data,'$.sensitive')=0 AND json_extract(data,'$.state')='succeeded'
                AND json_extract(data,'$.created_at') <
                    (SELECT json_extract(data,'$.created_at') FROM records WHERE id=?)
                ORDER BY json_extract(data,'$.created_at') DESC,id DESC LIMIT 1""",
                                  (session_id, current["command"], block)).fetchone()
            if not row:
                raise RemoteError("no_baseline", "本会话里没有更早成功的同一命令。也可选中两个输出对比。")
            baseline = row[0]
        if baseline == block:
            invalid("请选两次不同的执行。")
        before = await self.output(session_id, block=baseline, limit=300)
        after = await self.output(session_id, block=block, limit=300)
        result = await asyncio.to_thread(transcript.differences, before, after)
        return {"session_id": session_id, "baseline": baseline, "block": block,
                **result, "notice": transcript.NOTICE}

    async def context(self, session_id, ids):
        """Select only the named intervals. Do not silently append a newer terminal tail."""
        session = self._session(session_id)
        if not isinstance(ids, list) or not 1 <= len(ids) <= 8:
            invalid("请选择 1 到 8 条执行记录。")
        if len({identifier(rid) for rid in ids}) != len(ids):
            invalid("请勿重复选择同一条执行记录。")
        items = [_block(self.manager, self._record(session_id, rid)) for rid in ids]
        links = linked_runs(self.manager.store.db, ids)
        budget = 12288 // len(items)
        for item in items:
            if item["hidden"]:
                raise RemoteError("terminal_private", "所选记录包含敏感命令，不能用于分析。")
            if item["id"] in links:
                item["workflow_run_id"] = links[item["id"]]
            if not item["output_range"]:
                item["output"] = None
                item["incomplete"] = True
                continue
            page = await self.output(session_id, block=item["id"], limit=160)
            text = "\n".join(row["text"] for row in page["lines"])
            item["output"] = text.encode()[:budget].decode(errors="ignore")
            item["incomplete"] = bool(page["gap"] or page["has_more"] or page["clipped"]
                                      or page["masked"] or item["output"] != text)
        return {"session_id": session_id, "target": session["target"], "blocks": items,
                "notice": transcript.NOTICE}

    async def guide(self, workflow_id=None, run_id=None):
        """Render the *existing* reviewed definition, or its frozen revision with evidence."""
        if (workflow_id is None) == (run_id is None):
            invalid("请选择一个已保存任务或一次运行。")
        if run_id is None:
            saved = await self.manager.dispatch("workflow.get", {"id": identifier(workflow_id)})
            definition = saved["definition"]
            steps = []
            for number, step in enumerate(definition["steps"], 1):
                label = step.get("label") or step.get("test") or step["kind"]
                steps.append({"number": number, "id": step["id"], "kind": step["kind"],
                              "label": label if workbench._safe(label) else f"步骤 {number}",
                              "role": step.get("role"), "needs": step.get("needs", []),
                              **_plan(step), "state": "planned"})
            guide = {"workflow_id": workflow_id, "name": _caption(saved["name"]),
                     "revision": saved["revision"], "steps": steps, "state": "planned"}
            return {**guide, "markdown": _markdown(guide)}
        report = await self.manager.dispatch("workbench.report", {"run_id": identifier(run_id)})
        definitions = self.db.execute(
            "SELECT json_extract(context,'$.definition.steps') FROM workflow_runs WHERE id=?", (run_id,)).fetchone()
        if definitions and definitions[0]:
            plans = {step["id"]: _plan(step) for step in json.loads(definitions[0])}
            for step in report["timeline"]:
                step.update(plans.get(step["id"], {}))
        # A session can be reused for unrelated work. Only join events inside
        # original step windows. Don't infer an actor from the device account.
        handoffs = []
        for step in report["timeline"]:
            sid, start = step.get("session_id"), step.get("started_at")
            if not sid or not start:
                continue
            stop = step.get("finished_at")
            if not stop and step["state"] != "running":
                continue
            rows = self.db.execute("""SELECT sequence,data FROM terminal_events
                WHERE session_id=? AND json_extract(data,'$.at') BETWEEN ? AND ?
                AND json_extract(data,'$.kind') IN ('claim','release','abandon','expired','disconnect','interrupt','close')
                ORDER BY sequence LIMIT 101""", (sid, start, stop or time.time()))
            for seq, raw in rows:
                if len(handoffs) == 100:
                    break
                event = json.loads(raw)
                handoffs.append({"step": step["id"], "session_id": sid, "sequence": seq,
                                 "kind": event["kind"], "actor": _actor(event.get("actor")), "at": event["at"]})
        return {key: report[key] for key in ("id", "workflow_id", "name", "revision", "state", "test_verdict",
                                            "baseline", "changes", "timeline", "verification") if key in report} | {
            "handoffs": sorted(handoffs, key=lambda row: row["at"]), "handoffs_limited": len(handoffs) == 100,
            "markdown": _markdown(report)}
