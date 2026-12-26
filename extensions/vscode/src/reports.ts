import * as vscode from "vscode";
import {writeFile} from "node:fs/promises";
import {Doc, doc, Failure, identifier, label, publicData, required, rows, str, strs, time, verdict} from "./model";
import {outstanding} from "./journal";
import {Scope} from "./scope";
import {act, Action, ask, choice, confirm, evidence, Facts, Page, pick, Row, Section, tone} from "./ui";
import {createSuite} from "./verification";

export async function exportLocal(s: Scope, title: string, value: Doc): Promise<void> {
    const location = await vscode.window.showSaveDialog({title:"保存脱敏回执",filters:{"JSON":["json"]},
        defaultUri:s.root && vscode.Uri.joinPath(s.root.uri,"remote-mng-" + identifier(value.id ?? value.request_id) + ".json")});
    if (!location) return;
    const file = s.file(location);
    if (!await confirm("将回执保存到当前宿主？",title + "\n" + file +
        "\n回执可能含有设备别名、业务路径和命令输出。请放在私人目录，不会自动发送。","保存到文件")) return;
    try { await writeFile(file, JSON.stringify(publicData(value),null,2) + "\n",{flag:"wx",mode:0o600}); }
    catch { throw new Failure("export_failed","无法创建文件，请选择可写目录和未被占用的新文件名。"); }
    await vscode.window.showInformationMessage("回执已保存到 " + file);
}

export async function settle(s: Scope, result: Doc): Promise<void> {
    if (outstanding(result) || !str(result.request_id).startsWith("vs-")) return;
    const pending = (await s.journal.list(true)).find(e => !e.state && e.id === result.request_id);
    if (pending) {
        await s.journal.settle(pending,result);
        s.nav.refresh();
    }
}

function links(s: Scope, row: Doc): Action[] {
    const items: Action[] = [];
    if (row.session_id) items.push(act("观察原终端",() => s.nav.open("terminal",{id:row.session_id})));
    if (row.test_run_id) items.push(act("查看本轮 TI",() => s.nav.open("testReport",{id:row.test_run_id})));
    for (const [key,name] of [["operation_id","操作回执"],["upload_operation_id","上传回执"],["download_operation_id","下载回执"]] as const)
        if (row[key]) items.push(act(name,() => s.nav.open("operation",{id:row[key]}),"quiet"));
    return items;
}

function stepRow(s: Scope, step: Doc, nodes: Doc[]): Row {
    const role = (key: unknown) => {
        const node = nodes.find(item => item.key === key);
        return [str(node?.label,str(key)),str(node?.target)].filter(Boolean).join(" · ");
    };
    const diagnostic = doc(step.diagnostic);
    const status = step.version_matched === false ? "版本不一致" :
        step.verdict && step.state !== "skipped" ? label(step.verdict) : label(step.state);
    return {title:str(step.label) || str(step.test) || str(step.id),status,meta:[role(step.from_role),role(step.role)].filter(Boolean).join(" → "),
        sub:str(diagnostic.reason) || (step.kind === "test" && step.state === "skipped" ? "本次未派发，无测试结论。" : ""),
        facts:[["命令退出码",step.exit_code],["预期版本",step.expected_version],["实际回读",step.version_id],
            ["版本核对",step.version_matched === true ? "一致" : step.version_matched === false ? "不一致" : ""],
            ["传输校验",step.verification],["接收文件",step.delivered_file],["SHA-256",step.sha256],["测试编号",step.test_run_id],
            ["输出完整性",step.log_incomplete || step.output_truncated ? "存在缺口，请核对原记录" : ""]],
        code:str(diagnostic.excerpt),actions:links(s,step)};
}

async function resolveWaiting(s: Scope, id: string): Promise<void> {
    const current = await s.runtime.get(["workflow","status",id]);
    const choices = [];
    for (const row of rows(current.steps)) {
        const resource = doc(row.resource);
        const name = str(row.label,row.id as string), step = required(row.id,"步骤");
        const action = (title: string, args: string[], detail: string) => choice(title,{title,args,detail},name);
        if (row.can_apply_test_result) {
            const test = identifier(resource.test_run_id);
            choices.push(action("采用本次迟到的测试结果",["approve",id,step,"--test-run-id",test],
                "将采用测试 " + test + " 的结果并继续后续步骤。"));
        } else if (row.state === "waiting" && row.conflict) {
            const args = ["resolve-conflict",id,step,"--conflict-id",identifier(doc(row.conflict).id),
                "--expected-request-id",identifier(resource.request_id)];
            for (const d of ["keep","overwrite"]) {
                choices.push(action(d === "keep" ? "保留目标文件" : "覆盖目标文件",
                    [...args,"--decision",d],JSON.stringify(publicData(row.conflict)) +
                    (d === "overwrite" ? "\n覆盖后原文件不能自动恢复。" : "\n保留旧文件，不继续此次写入。")));
            }
        } else if (row.state === "waiting" && row.kind === "confirm") {
            const definition = rows(doc(current.definition).steps).find(v => v.id === step);
            choices.push(action("批准继续",["approve",id,step],[name,definition?.action,
                "将继续此任务的后续步骤，请确认已经核对所需事项。"].filter(Boolean).join("\n")));
        } else if (row.state === "waiting" && strs(row.candidates).length) {
            for (const path of strs(row.candidates))
                choices.push(action("选择 " + path,["select-file",id,step,"--expected-request-id",
                    identifier(resource.request_id),"--path",path],"使用原步骤列出的候选文件 " + path + "。"));
        }
    }
    const retry = doc(current.retryable_step);
    if (retry.request_id) {
        choices.push(choice("重新执行可恢复步骤",{title:"重新执行此步骤",
            args:["retry",id,identifier(retry.id ?? retry.step_id),"--expected-request-id",identifier(retry.request_id)],
            detail:"仅重试管理器明确标记的步骤。之前已完成的操作仍然生效。\n" + JSON.stringify(publicData(retry))}));
    }
    if (!choices.length) {
        s.pages.show("block:"+id,"等待详情",async () => ({title:str(current.name),kicker:s.title,
            status:label(current.state),summary:"目前没有可安全继续的步骤。请核对原任务与设备状态。",
            sections:[evidence(current,"查看原步骤与占用")]}));
        return;
    }
    const item = await pick("处理原任务 · " + id,choices);
    if (!item) return;
    if (await confirm(item.title + "？",str(current.name) + " · " + id + "\n" + item.detail,item.title)) {
        await s.runtime.submit(["workflow",...item.args]);
        s.nav.refresh();
    }
}

function resultActions(s: Scope, result: Doc, board: boolean): Action[] {
    const actions: Action[] = [];
    const id = identifier(result.id);
    if (["waiting","failed","partial","unknown"].includes(str(result.state)))
        actions.push(act("核对可处理步骤",() => resolveWaiting(s,id),"primary"));
    if (["waiting","running"].includes(str(result.state)))
        actions.push(act("停止后续步骤",async () => {
            if (await confirm("停止此任务后续步骤？",id + "\n已派发的设备动作仍可能完成，已发生的修改不会撤销。",
                "停止后续步骤")) await s.runtime.submit(["workflow","stop",id]);
        },"danger"));
    actions.push(act("刷新原记录",() => s.pages.refresh()));
    if (board && result.verdict === "pass" && s.root) actions.push(act("保存为项目方案",() => createSuite(s,id)));
    if (result.workflow_id) actions.push(act("对比历史运行",async () => {
        const list = await s.runtime.get(["workflow","runs","--id",identifier(result.workflow_id),"--limit","100"]);
        const other = await pick("选择比较基线",rows(list.runs).filter(v => v.id !== id)
            .map(v => choice(time(v.created_at),v,label(v.state),str(v.id))));
        if (other) report(s,{id},board,identifier(other.id));
    }));
    if (["failed","partial","unknown"].includes(str(result.state)))
        actions.push(act("请 Agent 分析",() => s.nav.open("consult",{intent:"failure",refs:{run_id:id}})));
    actions.push(act("保存脱敏回执",() => exportLocal(s,id,result),"quiet"));
    return actions;
}

function testProgress(result: Doc, timeline: Doc[]): string {
    const tests = timeline.filter(row => row.kind === "test");
    if (result.tests_skipped) return "已跳过 " + result.tests_skipped + " 项";
    if (doc(result.verification).mode === "deploy") return "未运行";
    const verdict = str(result.test_verdict);
    if (verdict && verdict !== "unknown") return label(verdict);
    if (["running","waiting","queued","preparing"].includes(str(result.state)) && tests.length) {
        if (tests.some(t => t.state === "unknown")) return "结果未知";
        const active = tests.find(t => ["running","waiting","queued","preparing"].includes(str(t.state)));
        if (active) return label(active.state);
        if (tests.some(t => t.state === "pending")) return "待执行";
        if (tests.every(t => t.state === "skipped")) return "已跳过";
    }
    return verdict ? label(verdict) : "无结论";
}

export function resultPage(s: Scope, result: Doc, board: boolean): Page {
    const v = doc(result.verification);
    const timeline = rows(result.timeline).length ? rows(result.timeline) : rows(result.evidence);
    const mismatch = timeline.find(step => step.version_matched === false);
    const issue = doc(result.issue);
    const summary = mismatch ? "预期 " + str(mismatch.expected_version,"待确认") + "，实际回读 " +
        str(mismatch.version_id,"待确认") + "。" + (timeline.some(step => step.kind === "test" && step.state === "skipped")
            ? "本次 TI 未运行。" : "") : result.verdict === "inconclusive" ?
        "缺少完整的通过证据。请核对包校验、运行版本和本轮测试记录。" :
        result.state === "unknown" ? "已派发的操作可能生效。只查询原运行，不会重新派发。" :
        str(issue.reason) || (v.mode === "deploy" ? "仅核对包与运行版本，不产生 TI 结论。" : "");
    const version = timeline.find(row => row.version_matched !== undefined || row.expected_version);
    const facts: Facts = [["预期版本",version?.expected_version],["实际回读",version?.version_id],
        ["本轮 TI",testProgress(result,timeline)],
        ["运行编号",result.id],["请求编号",result.request_id],["任务修订",result.revision]];
    const sections: Section[] = [
        {title:"执行证据",sequence:true,rows:timeline.map(row => stepRow(s,row,rows(result.nodes)))},
        {title:"实际执行环境",rows:rows(result.nodes).map(node => ({title:str(node.label,node.key as string),
            sub:str(node.target ?? node.path),facts:[["设备代次",node.target_generation],["配置指纹",node.target_config_fingerprint]]}))}
    ];
    if (result.baseline) sections.push({title:"与基线的差异",note:"基线 " + str(result.baseline),
        rows:rows(result.changes).map(c => ({title:label(c.field),meta:str(c.step_id ?? c.id),
            sub:str(c.before,JSON.stringify(publicData(c.before))) + " → " + str(c.after,JSON.stringify(publicData(c.after)))})),code:rows(result.changes).length ? "" : "未记录到变化。"});
    sections.push(evidence(result));
    return {title:board ? str(v.target,"上板验证") + " · " + str(v.suite,"项目验证") : str(result.name,"任务运行"),
        kicker:s.title + (board ? "  /  上板验证" : "  /  常用任务"),status:verdict(result),
        tone:tone(verdict(result)),summary,facts,sections,actions:resultActions(s,result,board),
        autoRefresh:["running","waiting","preparing","queued","cancel_requested"].includes(str(result.state)) ? 2300 : undefined};
}

export function report(s: Scope, ref: Doc, board: boolean, baseline?: string): void {
    const id = identifier(ref.id ?? ref.run_id);
    s.pages.show("report:" + id + ":" + (baseline ?? ""), "运行 · " + id.slice(0,8),async () => {
        const result = await s.runtime.get([board ? "verify" : "workflow","report",id,
            ...(baseline ? ["--baseline",baseline] : [])]);
        if (result.id !== id) throw new Failure("wrong_receipt","返回的运行编号不符。");
        await settle(s,result);
        return resultPage(s,result,board);
    });
}

export function batchReport(s: Scope, ref: Doc): void {
    const id = identifier(ref.request_id);
    s.pages.show("batch:" + id, "批次 · " + id.slice(0,10),async () => {
        const result = await s.runtime.get(["verify","resume","--request-id",id,"--wait","0"]);
        if (!Array.isArray(result.runs) || result.request_id !== id)
            throw new Failure("wrong_receipt","请核对原批次请求号。");
        await settle(s,result);
        const runs = rows(result.runs);
        const remaining = strs(result.not_started);
        const list: Row[] = runs.map(run => {
            const data = rows(result.comparison).find(c => c.target === run.target);
            return {title:str(run.target),status:verdict(run),sub:str(doc(run.issue).reason) || str(doc(run.error).message),
                facts:[["回读版本",strs(data?.versions).join(" · ")],["包 SHA-256",strs(data?.packages).join(" · ")],
                    ["子请求号",run.request_id]],actions:run.id ? [act("查看此板",() => report(s,run,true))] : []};
        });
        return {title:"多板验证",kicker:s.title,status:label(result.state),facts:[["批次请求号",id],["已启动",runs.length],
            ["未启动",remaining.length]],summary:remaining.length ? "尚未执行的目标不会由插件重试。" : "",
            actions:[act("刷新批次",() => s.pages.refresh()),act("保存对比结果",() => exportLocal(s,id,result))],
            sections:[{title:"逐板结果",sequence:true,rows:[...list,...remaining.map(title => ({title,status:"未启动"}))]},
                evidence(result)],autoRefresh:result.state === "running" || result.state === "waiting" ? 2500 : undefined};
    });
}

export async function recover(s: Scope): Promise<void> {
    const entries = (await s.journal.list()).slice(0,40);
    const type = await pick("找回原执行",[
        ...entries.map(e => choice(e.label,() => s.recover(e),e.state ? label(e.state) : "待核实",time(e.created) + " · " + e.id)),
        ...["验证请求号或批次号","验证运行编号","常用任务运行编号","操作请求号","操作编号","交互测试编号","终端编号","设备中转请求号"].map((name,i) =>
            choice(name,async () => {
                const raw = await ask(name,"只读查询，不会重新派发。");
                if (!raw) return;
                const id = identifier(raw.trim());
                if (i === 0) {
                    const r = await s.runtime.get(["verify","resume","--request-id",id,"--wait","0"]);
                    if (Array.isArray(r.runs)) batchReport(s,r); else report(s,r,true);
                } else if (i === 1 || i === 2) report(s,{id},i === 1);
                else if (i === 3 || i === 7) {
                    const r = await s.runtime.get([i === 3 ? "operation" : "file","request-get",id]);
                    await s.nav.open(i === 7 ? "fileReport" : r.kind === "session" ? "terminal" : "operation",r);
                } else await s.nav.open(i === 4 ? "operation" : i === 5 ? "testReport" : "terminal",{id});
            }))
    ]);
    if (type) await type();
}
