import * as vscode from "vscode";
import {writeFile} from "node:fs/promises";
import {Doc, doc, Failure, identifier, label, publicData, required, rows, str, strs, time, verdict} from "./model";
import {Entry, lookup, outstanding, passwordFinal, passwordUncertain} from "./journal";
import {Scope} from "./scope";
import {act, Action, ask, choice, confirm, evidence, Facts, Page, pick, Row, Section, tone} from "./ui";
import {reportBar} from "./navigation";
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

export function duration(step: Doc): string {
    const a = step.started_at, b = step.finished_at;
    if (typeof a !== "number" || typeof b !== "number" || !Number.isFinite(b-a) || b < a) return "";
    const seconds = b-a;
    if (seconds < 1) return Math.max(0,Math.round(seconds*1000))+" ms";
    return seconds < 60 ? Number(seconds.toFixed(1))+" 秒" :
        Math.floor(seconds/60)+" 分 "+Math.floor(seconds%60)+" 秒";
}

function versionLines(step: Doc): string {
    const fields = [["预期版本",step.expected_version],["实际回读",step.version_id]];
    return fields.filter(([,v]) => str(v)).map(([k,v]) => k+"    "+str(v)).join("\n");
}

function at(step:Doc):string {
    const seconds = step.finished_at ?? step.started_at;
    return typeof seconds === "number" && Number.isFinite(seconds) ?
        new Date(seconds*1000).toLocaleTimeString("zh-CN",{hour12:false})+"   " : "";
}

function versionTrail(step: Doc, timeline: Doc[]): {text:string; file?:string} {
    const needs = new Set(strs(step.needs)), related:Doc[] = [];
    const todo = [...needs];
    const visited = new Set<string>();
    while (todo.length) {
        const key = todo.shift()!;
        if (visited.has(key)) continue;
        visited.add(key);
        const parent = timeline.find(t=>t.id===key);
        if (parent) { related.push(parent); todo.push(...strs(parent.needs)); }
    }
    const prior = related.filter(t=>needs.has(str(t.id)));
    const files = related.filter(t=>t.delivered_file && t.state==="succeeded" && t.role===step.role);
    const text = [
        ...prior.map(t=>at(t)+str(t.label,t.id as string)+" · "+label(t.state)),
        ...versionLines(step).split("\n").filter(Boolean).map(line=>at(step)+line),
        ...timeline.filter(t=>t.kind==="test" && t.state==="skipped" && strs(t.needs).includes(str(step.id)))
            .map(t=>at(t)+str(t.label,"TI")+" · 已跳过")
    ].join("\n");
    return {text, file:files.length===1 ? str(files[0]!.delivered_file) : undefined};
}

function stepRow(s: Scope, step: Doc, nodes: Doc[], timeline:Doc[]): Row {
    const role = (key: unknown) => {
        const node = nodes.find(item => item.key === key);
        return [str(node?.label,str(key)),str(node?.target)].filter(Boolean).join(" · ");
    };
    const diagnostic = doc(step.diagnostic);
    const status = step.version_matched === false ? "版本不一致" :
        step.verdict && step.state !== "skipped" ? label(step.verdict) : label(step.state);
    const excerpt = str(diagnostic.excerpt);
    const version = step.expected_version || step.version_matched !== undefined ? versionTrail(step,timeline) : undefined;
    const code = [version?.text, excerpt && excerpt.trim() !== step.version_id ? excerpt : ""].filter(Boolean).join("\n\n");
    return {title:str(step.label) || str(step.test) || str(step.id),key:str(step.id),status,duration:duration(step),
        short:step.state === "succeeded" ? "完成" : step.state === "skipped" ? "跳过" : "",
        evidence:!!version,highlight:step.version_matched === false ? "实际回读" : undefined,
        meta:[role(step.from_role),role(step.role)].filter(Boolean).join(" → "),
        sub:step.version_matched===false ? "" : str(diagnostic.reason) || (step.kind === "test" && step.state === "skipped" ? "本次未派发，无测试结论。" : ""),
        facts:[["关联产物",version?.file],["命令退出码",step.exit_code],["产物",step.produced_file],
            ["版本核对",step.version_matched === true ? "一致" : step.version_matched === false ? "不一致" : ""],
            ["传输校验",step.verification],["接收文件",step.delivered_file],["SHA-256",step.sha256],["测试编号",step.test_run_id],
            ["输出完整性",step.log_incomplete || step.output_truncated ? "存在缺口，请核对原记录" : ""]],
        code,actions:links(s,step),detail:step.version_matched===false ? str(diagnostic.reason) : undefined};
}

function reviewConflict(s: Scope, id: string, step: string, name: string): void {
    const key = "workflow-file:"+id+":"+step;
    s.pages.show(key,"同名文件 · "+name,async () => {
        const latest = await s.runtime.get(["workflow","status",id]);
        const row = rows(latest.steps).find(v=>v.id===step);
        if (latest.id!==id || row?.state!=="waiting" || !row.conflict)
            return {title:name,kicker:s.title,status:"待处理状态已变化",summary:"请返回原报告核对当前步骤。",
                actions:[act("返回原报告",()=>s.pages.close(key))],sections:[evidence(latest)]};
        const c = doc(row.conflict), to = required(c.destination_location,"目标位置");
        const path = required(c.destination_path,"目标路径");
        const args = ["workflow","resolve-conflict",id,step,"--conflict-id",identifier(c.id),
            "--expected-request-id",identifier(doc(row.resource).request_id)];
        const option = (overwrite:boolean) => {
            const note = overwrite ? to+" 上的目标文件将被替换，无法撤销。随后继续执行任务。" :
                "跳过这次写入并结束本次运行。之前完成的步骤仍然生效。";
            const title = overwrite ? "覆盖并继续任务" : "保留原文件并结束运行";
            return {title:overwrite ? "覆盖目标文件" : "保留原文件",note,
                action:act(title,async () => {
                    if (!await confirm(title+"？",str(latest.name)+" · "+name+"\n"+id+"\n"+str(c.source_path)+
                        "\n"+str(c.source_sha256)+"\n↓\n"+to+" · "+path+"\n"+str(c.destination_sha256)+"\n"+note,title)) return;
                    await s.runtime.submit([...args,"--decision",overwrite ? "overwrite" : "keep"]);
                    s.pages.close(key);
                    s.nav.refresh();
                },overwrite ? "danger" : "primary")};
        };
        return {title:"目标已有同名文件",layout:"files",kicker:s.title+"  /  "+str(latest.name)+"  /  "+name,
            status:"任务等待处理",tone:"warn",review:{
                from:{host:str(c.source_location),path:str(c.source_path),size:c.source_bytes,digest:str(c.source_sha256)},
                to:{host:to,path,size:c.destination_bytes,digest:str(c.destination_sha256)},
                hint:"本次决定只对当前步骤生效。",cancel:act("稍后处理",()=>s.pages.close(key)),options:[option(false),option(true)]},
            sections:[evidence(c,"冲突详情")]};
    });
}

async function resolveWaiting(s: Scope, id: string): Promise<void> {
    const current = await s.runtime.get(["workflow","status",id]);
    if (current.id !== id) throw new Failure("wrong_receipt","原任务编号不符。");
    const choices: ReturnType<typeof choice<{title:string;args:string[];detail:string;review?:()=>void}>>[] = [];
    for (const row of rows(current.steps)) {
        const resource = doc(row.resource);
        const name = str(row.label,row.id as string), step = required(row.id,"步骤");
        const action = (title: string, args: string[], detail: string) => choice(title,{title,args,detail},name);
        if (row.can_apply_test_result) {
            const test = identifier(resource.test_run_id);
            choices.push(action("采用本次迟到的测试结果",["approve",id,step,"--test-run-id",test],
                "将采用测试 " + test + " 的结果并继续后续步骤。"));
        } else if (row.state === "waiting" && row.conflict) {
            choices.push(choice("核对同名文件",{title:name,args:[],detail:"",review:()=>reviewConflict(s,id,step,name)},
                name,str(doc(row.conflict).destination_path)));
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
    const item = choices.length===1 && choices[0]!.value.review ? choices[0]!.value : await pick("处理原任务 · " + id,choices);
    if (!item) return;
    if (item.review) return item.review();
    if (await confirm(item.title + "？",str(current.name) + " · " + id + "\n" + item.detail,item.title)) {
        await s.runtime.submit(["workflow",...item.args]);
        s.nav.refresh();
    }
}

function resultActions(s: Scope, result: Doc, board: boolean): Action[] {
    const actions: Action[] = [];
    const id = identifier(result.id);
    const timeline = rows(result.timeline).length ? rows(result.timeline) : rows(result.evidence);
    const focus = timeline.find(t=>t.version_matched === false) ?? timeline.find(t=>t.state==="failed") ??
        timeline.find(t=>t.state==="waiting" || t.state==="running") ?? timeline.find(t=>t.expected_version);
    if (result.state !== "unknown" && result.verdict !== "unknown") {
        if (focus?.session_id) actions.push(act("观察终端",()=>s.nav.open("terminal",{id:focus.session_id}),"primary","terminal"));
        else if (focus?.operation_id) actions.push(act("查看操作回执",()=>s.nav.open("operation",{id:focus.operation_id}),"primary","file"));
    }
    if (["waiting","failed","partial"].includes(str(result.state)) && result.verdict !== "unknown")
        actions.push(act("核对可处理步骤",() => resolveWaiting(s,id),actions.length ? undefined : "primary"));
    if (["waiting","running"].includes(str(result.state)))
        actions.push(act("停止后续步骤",async () => {
            if (await confirm("停止此任务后续步骤？",id + "\n已派发的设备动作仍可能完成，已发生的修改不会撤销。",
                "停止后续步骤")) await s.runtime.submit(["workflow","stop",id]);
        },"danger"));
    if (result.state==="unknown" || result.verdict==="unknown")
        actions.unshift(act("查询原记录",()=>s.pages.refresh(),"primary","refresh"));
    else actions.push(act("刷新原记录",() => s.pages.refresh(),actions.length ? undefined : "primary","refresh"));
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

export function testProgress(result: Doc, timeline: Doc[]): string {
    const tests = timeline.filter(row => row.kind === "test");
    if (tests.length && tests.every(row => row.state === "skipped")) return "未运行";
    if (doc(result.verification).mode === "deploy") return "未运行";
    const verdict = str(result.test_verdict);
    if (result.tests_skipped) return (verdict === "fail" || verdict === "unknown" ? label(verdict)+" · " : "")+
        "已跳过 " + result.tests_skipped + " 项";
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
    const summary = mismatch ? (timeline.some(t => t.kind === "test" && t.state === "skipped")
        ? "回读版本与预期不符，后续 TI 未运行。" : "请核对加载记录与实际运行版本。") : result.verdict === "inconclusive" ?
        "缺少完整的通过证据。请核对包校验、运行版本和本轮测试记录。" :
        result.state === "unknown" ? "已派发的操作可能生效。只查询原运行，不会重新派发。" :
        str(issue.reason) || (v.mode === "deploy" ? "仅核对包与运行版本，不产生 TI 结论。" : "");
    const version = mismatch ?? timeline.find(row => row.version_matched !== undefined || row.expected_version);
    const focus = mismatch ?? timeline.find(t => t.state === "unknown" || t.state === "failed") ??
        timeline.find(t => t.state === "waiting" || t.state === "running") ?? version ?? timeline.at(-1);
    const record = str(result.id);
    const target = str(v.target) || str(result.name,"任务运行");
    const session = str(focus?.session_id) || undefined;
    const nodes = rows(result.nodes);
    const started = timeline.map(r=>r.started_at).filter((n):n is number=>typeof n==="number");
    const facts: Facts = [["运行时间",started.length ? time(Math.min(...started)) : ""],["预期版本",version?.expected_version],["实际回读",version?.version_id],
        ["本轮 TI",testProgress(result,timeline)],
        ["运行编号",result.id],["请求编号",result.request_id],["任务修订",result.revision]];
    const sections: Section[] = [
        {title:"执行证据",view:"steps",selected:str(focus?.id),sequence:true,rows:timeline.map(row => stepRow(s,row,nodes,timeline))},
        {title:"实际执行环境",collapsed:true,rows:nodes.map(node => ({title:str(node.label,node.key as string),
            sub:str(node.target ?? node.path),facts:[["设备代次",node.target_generation],["配置指纹",node.target_config_fingerprint]]}))}
    ];
    if (result.baseline) sections.push({title:"与基线的差异 · "+rows(result.changes).length,collapsed:true,facts:[["基线编号",result.baseline]],
        rows:rows(result.changes).map(c => ({title:label(c.field),meta:str(c.step_id ?? c.id),
            sub:str(c.before,JSON.stringify(publicData(c.before))) + " → " + str(c.after,JSON.stringify(publicData(c.after)))})),code:rows(result.changes).length ? "" : "未记录到变化。"});
    sections.push(evidence(result));
    const page: Page = {layout:"report",caption:target+" · "+(board ? "验证结果" : "运行记录"),
        inspector:{id:record,board,suite:str(v.suite),target,session,device:str(nodes.find(n=>n.key===focus?.role)?.target)},
        bar:reportBar(s,board ? target : "运行设备",nodes,session),
        title:board ? str(v.target,"上板验证") + " · " + str(v.suite,"项目验证") : str(result.name,"任务运行"),
        kicker:s.title + (board ? "  /  上板验证" : "  /  常用任务"),status:verdict(result),
        tone:tone(verdict(result)),summary,facts,sections,actions:resultActions(s,result,board),
        autoRefresh:["running","waiting","preparing","queued","cancel_requested"].includes(str(result.state)) ? 2300 : undefined};
    if (s.nav?.inspect) page.actions!.push(act("固定到侧栏",() => s.nav.inspect!(page,true),"quiet","layers"));
    return page;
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
        const suites = new Set(runs.map(r=>str(doc(r.verification).suite)).filter(Boolean));
        const list: Row[] = runs.map(run => {
            const data = rows(result.comparison).find(c => c.target === run.target);
            const evidence = rows(run.evidence);
            const step = evidence.find(r=>r.version_matched === false) ?? evidence.find(r=>r.version_matched !== undefined);
            const linked = str(step?.session_id);
            const times = evidence.filter(r=>r.state!=="skipped");
            const known = times.length && times.every(t=>typeof t.started_at==="number" &&
                typeof t.finished_at==="number" && t.started_at<=t.finished_at);
            const elapsed = known ? duration({started_at:Math.min(...times.map(t=>Number(t.started_at))),
                finished_at:Math.max(...times.map(t=>Number(t.finished_at)))}) : "";
            const stepLabel = (t:Doc) => str(t.label) || (t.version_matched!==undefined ? "核对版本" :
                t.kind==="test" ? "TI 测试" : t.kind==="transfer" ? "传输校验" : t.version_id ? "记录版本" :
                t.kind==="confirm" ? "人工确认" : label(t.kind)+" · "+str(t.id));
            return {title:str(run.target),key:str(run.target),status:verdict(run),duration:elapsed,
                code:step ? versionLines(step).split("\n").map(line=>at(step)+line).join("\n") : undefined,evidence:true,
                highlight:step?.version_matched === false ? "实际回读" : undefined,
                progress:evidence.map(t=>({title:stepLabel(t),status:t.version_matched===false ? "版本不一致" : label(t.state)})),
                sub:str(doc(run.issue).reason) || str(doc(run.error).message),
                facts:[["预期版本",step?.expected_version],["回读版本",strs(data?.versions).join(" · ") || step?.version_id],
                    ["本轮 TI",testProgress(run,evidence)],["包 SHA-256",strs(data?.packages).join(" · ")],
                    ["子请求号",run.request_id]],actions:run.id ? [act("查看单板报告",() => report(s,run,true),"primary","expand"),
                        ...(linked ? [act("观察终端",()=>s.nav.open("terminal",{id:linked}),undefined,"terminal")] : [])] : []};
        });
        return {layout:"batch",caption:"多板验证 · "+id.slice(-6),title:"多板验证",kicker:s.title+"  /  "+(suites.size===1 ? [...suites][0] : "执行记录"),
            status:label(result.state),facts:[["批次请求号",id],["已启动",runs.length],
            ["未启动",remaining.length]],summary:(runs.length+remaining.length)+" 块板 · 顺序执行"+
                (remaining.length && !["running","waiting"].includes(str(result.state)) ? "。尚未执行的目标不会由插件重试。" : ""),
            icon:"layers",actions:[act("查询原记录",()=>s.pages.refresh(),
                ["running","waiting","unknown"].includes(str(result.state)) ? "primary" : "flat","refresh"),
                act("保存对比结果",() => exportLocal(s,id,result),undefined,"save")],
            sections:[{title:"逐板结果",sequence:true,view:"batch",rows:[...list,...remaining.map(title =>
                ({title,key:title,status:"未启动",facts:[["本轮 TI","未运行"]] as Facts,sub:"这块板尚未派发，没有验证结果。"}))]},
                evidence(result)],autoRefresh:result.state === "running" || result.state === "waiting" ? 2500 : undefined};
    });
}

/** Only an explicit review of the original request may allow a separate password update. */
export function passwordReport(s: Scope, entry: Entry, initial: Doc): void {
    let result = initial;
    let pending = !entry.state;
    const query = async (reviewed: boolean) => {
        s.active();
        const current = await s.runtime.get(lookup(entry));
        s.active();
        if (passwordFinal(entry,current)) {
            await s.journal.settle(entry,current);
            pending = false;
        } else if (passwordUncertain(entry,current)) {
            if (reviewed && pending) {
                await s.journal.preserveUnknownPassword(entry,current);
                pending = false;
            }
        } else throw new Failure("wrong_receipt","未能核对原密码请求。");
        result = current;
        s.nav.refresh();
    };
    s.pages.show("password:"+entry.id,entry.label,async () => {
        const confirmed = passwordFinal(entry,result);
        return {title:entry.label,kicker:s.title,sections:[],facts:[["原请求号",entry.id]],
            summary:confirmed ? (result.state==="succeeded"?"密码已保存。":"上次密码更新未生效。") :
                pending ? "上次保存可能已生效，未重新提交。核对当前账号后，可以保留原记录并另行更新。" :
                    "已保留原记录，未重复提交。可以在设备上另行更新密码。",
            actions:confirmed ? [] : [act("查询保存结果",()=>query(false),"primary"),
                ...(pending?[act("已核对，允许另行更新",()=>query(true),"quiet")]:[])]};
    });
}

export async function recover(s: Scope): Promise<void> {
    const all = await s.journal.list();
    const entries = [...all.filter(e=>!e.state),...all.filter(e=>e.state).slice(0,40)];
    const type = await pick("找回原执行",[
        ...entries.map(e => choice(e.label,() => s.recover(e),e.state ? label(e.state) : "待核实",time(e.created) + " · " + e.id)),
        ...["验证请求号或批次号","验证运行编号","常用任务运行编号","操作请求号","操作编号","交互测试编号","终端编号","设备中转请求号",
            "常用任务请求号","交互测试请求号"].map((name,i) =>
            choice(name,async () => {
                const raw = await ask(name,"只读查询，不会重新派发。");
                if (!raw) return;
                const id = identifier(raw.trim());
                s.active();
                if (i === 8 || i === 9) {
                    const test = i===9;
                    const parent = await ask(test ? "原测试设备" : "原任务编号",
                        test ? "填写提交时的设备别名，包括已从本机移除的设备。" : "填写提交时的任务编号。");
                    if (!parent) return;
                    const args = test ? ["test","request-get","--target",parent.trim()] :
                        ["workflow","request-get",identifier(parent.trim())];
                    const r = await s.runtime.get([...args,"--request-id",id]);
                    if (r.request_id!==id || (test ? r.target!==parent.trim() : r.workflow_id!==parent.trim()))
                        throw new Failure("wrong_receipt","返回结果与原请求不符，已停止。");
                    await s.nav.open(test ? "testReport" : "taskReport",r);
                } else if (i === 0) {
                    const r = await s.runtime.get(["verify","resume","--request-id",id,"--wait","0"]);
                    if (r.request_id!==id) throw new Failure("wrong_receipt","请核对原验证请求号。");
                    if (Array.isArray(r.runs)) batchReport(s,r); else report(s,r,true);
                } else if (i === 1 || i === 2) report(s,{id},i === 1);
                else if (i === 3 || i === 7) {
                    const r = await s.runtime.get([i === 3 ? "operation" : "file","request-get",id]);
                    if (r.request_id!==id) throw new Failure("wrong_receipt","请核对原操作请求号。");
                    await s.nav.open(i === 7 ? "fileReport" : r.kind === "session" ? "terminal" : "operation",r);
                } else await s.nav.open(i === 4 ? "operation" : i === 5 ? "testReport" : "terminal",{id});
            }))
    ]);
    if (type) await type();
}
