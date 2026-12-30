import * as vscode from "vscode";
import {randomUUID} from "node:crypto";
import {bytes, Doc, doc, Failure, identifier, integer, label, publicData, required, rows, runnableTargets, str, strs, time} from "./model";
import {act, Action, ask, choice, confirm, evidence, Facts, pick, Row} from "./ui";
import {Field, form, Values} from "./form";
import {Scope, targetLabel} from "./scope";
import {exportLocal, settle} from "./reports";

const saved = ["completed","cancelled","rejected"];
const blocked: Record<string,string> = {
    disabled:"设备或测试已停用", target_not_allowed:"该测试未授权在此设备上运行",
    definition_unverified:"判据尚未完成验证", simulator_requires_loopback:"模拟定义仅限回环设备",
    high_risk_not_supported:"不接受此风险级别的测试", missing_frontend_prompt:"未配置前台提示符",
    archive_space:"证据目录空间不足"
};

export function parameterFields(definition: Doc): Field[] {
    return Object.entries(doc(definition.parameters)).map(([name,value],i) => {
        const rule = doc(value);
        const choices = Array.isArray(rule.enum) ? rule.enum : rule.type === "boolean" ? [true,false] : undefined;
        const type = rule.type === "number" || rule.type === "integer" ? "number" : "text";
        return {name:"v" + i,label:name,initial:rule.default,required:!Object.hasOwn(rule,"default"),
            options:choices?.map(v => [str(v),v === true ? "是" : v === false ? "否" : str(v)] as [string,string]),
            type,decimal:rule.type === "number",min:typeof rule.minimum === "number" ? rule.minimum : undefined,
            max:typeof rule.maximum === "number" ? rule.maximum : undefined,
            help:[str(rule.description),rule.minimum !== undefined ? "最小 " + str(rule.minimum) : "",
                rule.maximum !== undefined ? "最大 " + str(rule.maximum) : "",str(rule.unit)].filter(Boolean).join(" · ")};
    });
}

export function parameterValues(definition: Doc, input: Values): Doc {
    const result: Doc = Object.create(null);
    for (const [i,[name,value]] of Object.entries(doc(definition.parameters)).entries()) {
        const rule = doc(value);
        const raw = input["v" + i] ?? "";
        if (raw === "" && Object.hasOwn(rule,"default")) continue;
        if (rule.type === "integer" || rule.type === "number") {
            if (!raw.trim() || !Number.isFinite(Number(raw)) || rule.type === "integer" && !Number.isSafeInteger(Number(raw)))
                throw new Failure("invalid_field","请核对参数 " + name + " 的数值。");
            result[name] = Number(raw);
        } else if (rule.type === "boolean") {
            if (!["true","false"].includes(raw)) throw new Failure("invalid_field","请确认参数 " + name + "。");
            result[name] = raw === "true";
        } else result[name] = raw;
    }
    return result;
}

export function testOutcome(r: Doc): string {
    if (r.state === "needs_attention" || r.verdict === "unknown") return "结果未知 · 需核实";
    if (r.state !== "completed") return label(r.state);
    if (r.verdict === "fail") return "TI 未通过";
    if (r.verdict === "pass" && r.log_incomplete !== true && r.written === true) return "本轮 TI 通过";
    if (r.verdict === "cancelled") return "已取消";
    return "证据不足";
}

function testOptions(catalog: Doc) {
    const devices = rows(catalog.devices);
    const eligible = rows(catalog.tests);
    const available = new Set(eligible.flatMap(runnableTargets));
    return {devices,eligible,usable:devices.filter(d => d.enabled !== false && available.has(str(d.target)))};
}

function runDevice(r: Doc): string {
    return str(r.target_display_name,str(r.target));
}

export async function test(s: Scope, data: Doc): Promise<void> {
    const catalog = await s.runtime.get(["test","catalog"]);
    const {eligible,usable:devices} = testOptions(catalog);
    if(!devices.length)return testLibrary(s);
    const name = str(data.name) || (devices.length===1 ? str(devices[0]?.target) :
        await pick("选择交互测试设备",devices.map(d => choice(str(d.display_name,str(d.target)),str(d.target),
            str(d.profile),doc(d.control).paused ? "队列已暂停" : label(d.state)))));
    if (name === undefined) return;
    if (!name) return testLibrary(s);
    const t = await s.checked({...data,name});
    if (!t) return;
    const tests = eligible.filter(d => runnableTargets(d).includes(name));
    if (!tests.length || !devices.some(d => d.target === name)) {
        return testLibrary(s);
    }
    const title = str(t.display_name,name);
    const selected = tests.length===1 ? tests[0] : await pick(title + " · 选择测试",tests.map(d =>
        choice(str(d.name),d,d.enabled ? (d.validation === "simulator" ? "仅模拟" : str(d.validation)) : "已停用",
            str(d.description))));
    if (!selected) return;
    if (t.revision !== catalog.revision) throw new Failure("config_conflict","目录或设备配置已变化，请重新选择。");
    const id = required(selected.name,"测试名称");
    const preview = async (v: Values) => {
        const input = JSON.stringify(parameterValues(selected,v));
        const base = [id,"--target",name,"--params-file","-"];
        const plan = await s.runtime.get(["test","preflight",...base],{input});
        if (plan.target !== name || plan.test !== id || plan.revision !== t.revision)
            throw new Failure("config_conflict","测试定义或设备已变化，请重新选择。");
        const queue = doc(plan.control).paused || strs(plan.blocked_by).length > 0;
        const button = queue ? "加入测试队列" : "开始测试";
        const blockers = strs(plan.blockers).map(k => blocked[k] ?? k).join("，");
        let submitted = false;
        s.pages.show("test-preview:" + randomUUID(),"测试预览 · " + id,async () => ({
            layout:"preview",icon:"flask",title:id,kicker:s.title + "  /  " + title,status:submitted ? "请查原记录" :
                !plan.allowed ? "无法提交" : queue ? "将排队" : "预检允许",
            summary:blockers || (queue?"释放资源并恢复队列后，将自动开始测试。":""),
            facts:[["测试设备",targetLabel(t)],["判据",plan.validation === "simulator" ? "回环模拟" : plan.validation],
                ...(queue?[["队列",doc(plan.control).paused ? "已暂停" : "资源占用中"] as [string,string]]:[])],
            actions:[...(plan.allowed === true && !submitted ? [act(button,async () => {
                if (submitted) return;
                submitted = true;
                const result = await s.write("test","测试 · " + name + " · " + id,
                    ["test","run",...base,"--expected-revision",required(plan.revision,"测试修订")],name,{input});
                testReport(s,result);
            },"primary")] : []),...(fields.length?[act("调整参数",() => test(s,{name,reviewed:t}))]:[]),
                ...(queue||blockers?[act("管理队列",() => testLibrary(s))]:[])],
            sections:[{title:"将发送的命令",code:str(plan.command_preview)},
                {title:"参数",facts:Object.entries(doc(plan.parameters))},evidence(plan)]
        }));
        return true;
    };
    const fields = parameterFields(selected);
    if (fields.length) form(s,"交互测试 · " + id,title + " · " + str(selected.description),
        [{title:"本轮参数",fields}],"预览命令与资源",preview);
    else await preview({});
}

async function logs(s: Scope, r: Doc, stream: "normalized"|"events", offset = 0, length = 65536): Promise<void> {
    const id = identifier(r.id);
    const page = await s.runtime.get(["test","logs",id,"--stream",stream,"--offset",String(offset),
        "--limit",String(Math.max(1,Math.min(65536,length)))]);
    if (page.id !== id || page.stream !== stream) throw new Failure("wrong_receipt","日志来源不一致。");
    const next = integer(page.next_offset);
    s.pages.show("test-log:" + randomUUID(),"测试日志",async () => ({
        icon:"terminal",title:stream === "events" ? "事件时间线" : "标准化输出",kicker:runDevice(r) + "  /  " + id,
        status:page.gap || page.log_incomplete ? "输出有缺口" : page.has_more ? "分段读取" : "已到当前末尾",
        facts:[["起始字节",page.offset],["结束字节",page.next_offset],["总长度",bytes(page.size)]],
        actions:[act("从头查看",() => logs(s,r,stream)),act(page.has_more ? "下一段" : "检查新内容",
            () => logs(s,r,stream,next),"primary")],
        sections:[{title:"本轮记录",code:str(page.data) || "此段没有输出。"}]
    }));
}

async function clean(s: Scope, r: Doc): Promise<void> {
    const args = ["test","cleanup",identifier(r.id),"--expected-state",required(r.state,"原状态")];
    const plan = await s.runtime.get(args);
    if (!plan.dry_run || plan.id !== r.id) throw new Failure("wrong_receipt","预览与本次测试不符。");
    if (await confirm("永久删除本轮测试日志？",[runDevice(r),r.test,r.id,bytes(plan.bytes),
        "将删除原始输出、标准化日志和事件文件。保留请求号、结果、证据摘要及审计记录。此操作无法撤销。"].join("\n"),
        "永久删除本轮日志")) await s.runtime.submit([...args,"--expected-plan",identifier(plan.expected_plan),"--apply"]);
}

function testActions(s: Scope, r: Doc): Action[] {
    const id = identifier(r.id), state = required(r.state,"当前状态");
    const base = [id,"--expected-state",state];
    const detail = [runDevice(r),r.test,id,label(state)].join(" · ");
    const actions = [act("查看标准化输出",() => logs(s,r,"normalized"),"primary"),act("事件时间线",() => logs(s,r,"events"))];
    if (r.session_id) actions.push(act("观察原终端",() => s.nav.open("terminal",{id:r.session_id})));
    if (state === "needs_attention") {
        if (!r.log_incomplete && !r.manually_intervened) actions.push(act("核实原测试",async () => {
            if (await confirm("通过原定义查询状态？",detail + "\n可能重新连接前台，只发送已定义的状态查询。","查询原测试"))
                await s.runtime.submit(["test","reconcile",...base]);
        }));
        actions.push(act("人工释放占用",async () => {
            const note = await ask("记录设备已安全停下的依据","核对远端进程、前台和未决输入。请勿输入秘密。","",
                v => v.length > 2000 ? "最多 2,000 个字符。" : undefined);
            if (!note) return;
            if (await confirm("确认设备可以释放？",detail + "\n" + note +
                "\n保留未知结果并释放资源，队列维持暂停。执行前仍需手动恢复。","确认安全并释放"))
                await s.runtime.submit(["test","resolve",...base,"--note",note,"--confirm"]);
        },"danger"));
    }
    if (state === "queued" || state === "running") actions.push(act("请求取消",async () => {
        if (await confirm("请求取消此测试？",detail + "\n可能向设备发送取消命令，请通过原记录核对最终状态。","请求取消测试"))
            await s.runtime.submit(["test","cancel",...base,"--request-id","vs-" + randomUUID()]);
    },"danger"));
    actions.push(act("导出结果",async () => {
        const report = await s.runtime.get(["test","report",id]);
        await exportLocal(s,detail,{id,report});
    }));
    if (saved.includes(state) && !r.archive_cleaned) actions.push(act("清理日志",() => clean(s,r),"danger"));
    if (r.archive_cleaned) actions.splice(0,2);
    return actions;
}

export function testReport(s: Scope, ref: Doc): void {
    const id = identifier(ref.test_run_id ?? ref.id);
    s.pages.show("test:" + id,"交互测试 · " + id.slice(0,8),async () => {
        const r = await s.runtime.get(["test","get",id]);
        if (r.id !== id) throw new Failure("wrong_receipt","本轮测试编号不匹配。");
        await settle(s,r);
        const metrics: Row[] = Object.entries(doc(r.metrics)).map(([title,item]) => {
            const metric = doc(item), proof = doc(metric.evidence);
            const pos = integer(proof.start);
            return {title,status:str(metric.value),sub:"字节 " + pos + " – " + integer(proof.end),meta:str(metric.unit),
                actions:!r.archive_cleaned && proof.stream === "normalized" && integer(proof.end)>pos ?
                    [act("定位证据",() => logs(s,r,"normalized",pos,integer(proof.end)-pos))] : []};
        });
        const facts: Facts = [["运行状态",label(r.state)],["设备",runDevice(r)],["资源",r.resource_held ? "仍占用" : "未占用"],
            ["开始时间",time(r.started_at)],["结束时间",time(r.finished_at)],["运行编号",id],["请求编号",r.request_id]];
        return {icon:"flask",caption:str(r.test)+" · 测试",title:str(r.test),kicker:s.title + "  /  " + (r.validation === "simulator" ? "回环模拟" : "交互测试"),
            status:testOutcome(r),summary:[r.archive_cleaned ? "归档已清理。" : r.log_incomplete ? "日志不完整，请核实现场。" : "",
                r.resolution_note ? "已人工释放，结果仍未知。" : "",str(r.reason)].filter(Boolean).join(" "),
            facts,actions:testActions(s,r),sections:[{title:"本轮指标",rows:metrics,
                note:metrics.length ? undefined : "暂无解析出的指标。"},
                {title:"本轮参数",facts:Object.entries(doc(r.parameters))},
                {title:"执行证据",rows:rows(r.evidence).map(p => ({title:str(p.event),meta:"字节 " + str(p.start) + " – " + str(p.end),
                    facts:[["SHA-256",p.sha256]]}))},evidence(r)],
            autoRefresh:["running","queued"].includes(str(r.state)) ? 2000 : undefined};
    });
}

async function configureTests(s: Scope): Promise<void> {
    const current = await s.runtime.get(["test","config","get"]);
    const candidate = await s.chooseFile("选择经过核对的测试配置 JSON");
    if (!candidate) return;
    const args = ["test","config","put","--revision",required(current.revision,"配置修订"),"--file","-"];
    const file = await import("node:fs/promises");
    const stat = await file.stat(candidate);
    if (!stat.isFile() || stat.size > 1048576) throw new Failure("invalid_file","请选择不超过 1 MiB 的普通文件。");
    const input = (await file.readFile(candidate,"utf8")).replace(/^\uFEFF/,"");
    const plan = await s.runtime.get(args,{input});
    if (!plan.dry_run || !plan.changed) { await vscode.window.showInformationMessage("没有需要保存的测试设置。"); return; }
    let saved = false;
    s.pages.show("test-config:" + randomUUID(),"预览测试设置",async () => ({
        layout:"preview",icon:"settings",title:"核对测试设置",kicker:s.title,status:saved ? "已保存" : "尚未保存",summary:candidate,
        actions:saved ? [] : [act("保存测试设置",async () => {
            if (saved || !await confirm("替换当前宿主上的测试设置？",s.title + "\n" + candidate +
                "\n将替换测试设备绑定、定义与调度设置。已存在的记录保留。不会执行测试。","保存测试设置")) return;
            const result = await s.runtime.submit([...args,"--apply"],{input});
            saved = result.dry_run === false;
            s.nav.refresh();
        },"primary")],
        sections:[{title:"当前与拟保存的设置",code:JSON.stringify(publicData(plan.diff),null,2)}]
    }));
}

async function replay(s: Scope, testName: string): Promise<void> {
    const file = await s.chooseFile("选择此轮已脱敏的终端记录");
    if (!file) return;
    const id = await ask("原运行编号","只在本机解析文本，不连接设备或重发命令。","replay");
    if (!id) return;
    const result = await s.runtime.get(["test","replay",testName,"--file",await s.runtime.managerPath(file,"input"),"--run-id",id]);
    s.pages.show("test-replay:" + randomUUID(),"离线判据检查",async () => ({
        icon:"flask",title:"离线判据检查",kicker:s.title + "  /  " + testName,status:label(result.verdict),
        summary:"仅说明所选文本与判据的匹配情况。不会写入设备验证历史。",sections:[evidence(result)]
    }));
}

async function controlQueue(s: Scope, device: Doc, revision: unknown): Promise<void> {
    const name = required(device.target,"设备");
    const t = await s.target(name);
    if (!t || t.revision !== revision) throw new Failure("config_conflict","设备或测试设置已变化。");
    const resume = doc(device.control).paused === true;
    const action = resume ? "恢复队列" : "暂停队列";
    if (!await confirm(action + "？",[s.title,str(t.display_name,name),targetLabel(t),resume ? "等待中的测试可能立即运行。" :
        "暂停后不再派发排队中的测试，不会取消已运行的测试。"].join("\n"),action)) return;
    const latest = await s.runtime.get(["test","catalog","--target",name]);
    if (latest.revision !== revision || doc(rows(latest.devices)[0]?.control).paused !== resume)
        throw new Failure("config_conflict","设备或队列状态已变化，请刷新。");
    await s.runtime.submit(["test",resume ? "resume" : "pause",name]);
}

export function testLibrary(s: Scope, filter = "all", cursor?: string): void {
    s.pages.show("test-library:" + filter + ":" + (cursor ?? ""),"测试与队列",async () => {
        const [catalog,list] = await Promise.all([s.runtime.get(["test","catalog"]),
            s.runtime.get(["test","list","--limit","25","--state",filter,...(cursor ? ["--cursor",cursor] : [])])]);
        const {devices,usable} = testOptions(catalog);
        const actions = [...(usable.length?[act("交互测试",() => test(s,{}),"primary")]:[]),
            act("导入测试配置",() => configureTests(s),usable.length?undefined:"primary"),
            act("筛选记录",async () => {
                const next = await pick("测试状态",[choice("全部","all"),choice("活动测试","active"),
                    choice("待核实","attention"),choice("已结束","completed")]);
                if (next) testLibrary(s,next);
            })];
        if (list.next_cursor) actions.push(act("下一页",() => testLibrary(s,filter,str(list.next_cursor))));
        return {layout:"library",icon:"flask",title:"测试与队列",kicker:s.title,status:devices.length + " 台设备",actions,
            sections:[{title:"测试设备",note:devices.length ? undefined : "在此宿主预览项目提供的测试配置文件，核对前台、命令与判据后再保存。",
                rows:devices.map(d => ({title:str(d.display_name,str(d.target)),sub:str(d.profile),status:doc(d.control).paused ? "队列已暂停" : label(d.state),
                    actions:[...(usable.includes(d)?[act("选择测试",() => test(s,{name:d.target}))]:[]),act(doc(d.control).paused ? "恢复队列" : "暂停队列",
                        () => controlQueue(s,d,catalog.revision))]}))},
                {title:"运行记录",rows:rows(list.runs).map(r => ({title:str(r.test) + " · " + runDevice(r),status:testOutcome(r),
                    sub:str(r.id),meta:time(r.created_at),actions:[act("查看本轮",() => testReport(s,r))]}))},
                {title:"判据与定义",rows:rows(catalog.tests).map(d => ({title:str(d.name),sub:str(d.description),
                    status:d.validation === "simulator" ? "回环模拟" : str(d.validation),
                    actions:[act("离线检查判据",() => replay(s,str(d.name)))]}))},
                evidence(catalog,"查看命令与判据")],
            autoRefresh:rows(list.runs).some(r => r.state === "running" || r.state === "queued") ? 3500 : undefined};
    });
}
