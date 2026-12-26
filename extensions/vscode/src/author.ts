import * as vscode from "vscode";
import {randomUUID} from "node:crypto";
import {Doc, doc, Failure, identifier, isDoc, label, publicData, required, rows, str, strs} from "./model";
import {act, Action, choice, confirm, evidence, multi, pick, Row} from "./ui";
import {Field, form} from "./form";
import {Scope} from "./scope";

type Option = [string,string];
const steps: Option[] = [["remote","远端命令"],["local","本机命令"],["job","后台作业"],["transfer","传文件"],
    ["session","终端输入与等待"],["test","交互测试"],["confirm","人工确认"],["report","记录结果"]];
const keys = (value: string) => value.split(/[,，\s]+/).filter(Boolean);
const basic = (id: string, kind: string, title: string, role: string, needs: string[] = []): Doc =>
    ({id,kind,label:title,role,needs,when:"success"});

export function parseObject(text: string, field: string): Doc {
    try { const data: unknown = JSON.parse(text || "{}"); if (isDoc(data)) return data; }
    catch { /* Report the field, never include potentially private input. */ }
    throw new Failure("invalid_field",field + "需要有效的 JSON 对象。");
}

export function template(type: string): Doc {
    const device = {key:"board",kind:"device",label:"目标设备"};
    const local = {key:"project",kind:"workspace",label:"工程目录"};
    const result: Doc = {format:"remote-mng.workflow",version:2,name:"新任务",description:"",
        requires:[],roles:[device],steps:[]};
    if (type === "send") {
        result.name = "传包与人工核对";
        result.roles = [local,device];
        result.steps = [{...basic("send","transfer","传包","board"),from_role:"project",source:"",destination_dir:"",overwrite:false},
            basic("review","confirm","核对接收目录与文件摘要","",["send"])];
    } else if (type === "build") {
        result.name = "构建、加载与版本核对";
        result.roles = [local,device];
        result.steps = [{...basic("build","local","构建并产出包","project"),action:"",produces:""},
            {...basic("version","local","记录目标版本","project",["build"]),action:"",capture_version:true},
            {...basic("send","transfer","传输产物","board",["version"]),from_role:"project",
                source:"{{steps.build.output}}",destination_dir:"",overwrite:false},
            basic("review","confirm","批准在此设备加载","",["send"]),
            {...basic("load","remote","加载版本","board",["review"]),action:""},
            {...basic("read","remote","回读运行版本","board",["load"]),verify_version_from:"version",action:""}];
    } else if (type === "test") {
        result.name = "核对前台并运行 TI";
        result.steps = [basic("review","confirm","核对进入的测试前台",""),
            {...basic("ti","test","运行本轮 TI","board",["review"]),test:"",parameters:{}}];
    }
    return result;
}

export function stepRow(step: Doc, roles: Doc[], actions: Action[] = []): Row {
    const role = (key: unknown) => str(roles.find(r => r.key === key)?.label,str(key));
    const place = str(step.location,role(step.role));
    const from = str(step.source_location,role(step.from_role ?? step.workspace));
    const info = [step.kind === "transfer" ? [from || "源",place].join(" → ") : place,
        step.cwd ? "目录 " + str(step.cwd) : "",step.produces ? "产物 " + str(step.produces) : "",
        step.capture_version ? "记录版本" : "",step.verify_version_from ? "核对 " + str(step.verify_version_from) + " 的版本" : "",
        step.kind === "transfer" ? (step.overwrite === true ? "允许覆盖" : "同名需核对") : "",
        step.expect ? "等待 " + str(step.expect) : "",step.timeout ? str(step.timeout) + " 秒" : "",
        step.when === "failure" ? "前置失败时" : step.when === "settled" ? "前置结束时" : ""].filter(Boolean);
    let code = str(step.action) || (step.script ? "脚本  " + str(step.script) : "");
    if (step.kind === "transfer") code = [str(step.source,"未设源文件"),str(step.destination_dir ?? step.destination,"未设接收目录")].join(" → ");
    if (step.kind === "test") {
        const preview = doc(step.test_preview);
        code = str(preview.command_preview ?? step.test) + "\n" + JSON.stringify(publicData(preview.parameters ?? step.parameters ?? {}));
    }
    const needs = strs(step.needs);
    return {title:str(step.label),sub:info.join(" · "),meta:str(step.id) + (needs.length ? " ← " + needs.join("、") : ""),
        status:steps.find(([k]) => k === step.kind)?.[1] ?? label(step.kind),actions,code};
}

function showDefinition(s: Scope, value: Doc): void {
    const definition = doc(value.definition);
    const revision = value.id ? required(value.revision,"任务修订") : "";
    const draft = structuredClone(definition);
    const id = randomUUID();
    let edit = 0, stored = "", saving = false, verified = -1;
    const update = (version: number, change: () => void) => {
        if (saving || stored || version !== edit) throw new Failure("workflow_conflict","草稿已有其他修改，请从草稿页重新打开。");
        change(); edit++; s.pages.refresh();
        return true;
    };
    const editHeading = () => {
        const version = edit;
        form(s,"任务信息","名称、说明与需要的脚本会随任务定义保存。",[{title:"基本信息",fields:[
            {name:"name",label:"任务名称",required:true,initial:draft.name,wide:true},
            {name:"description",label:"用途",initial:draft.description,lines:3},
            {name:"requires",label:"依赖的项目脚本",initial:strs(draft.requires).join("\n"),lines:3,
                help:"每行一个项目相对路径，仅声明引用。保存不会执行脚本。"}]}],"更新草稿",async v =>
            update(version,() => Object.assign(draft,{name:v.name,description:v.description,requires:str(v.requires).split("\n").filter(Boolean)})));
    };
    const editRole = (role?: Doc) => {
        const version = edit;
        form(s,role ? "编辑角色" : "添加角色","先定义任务角色，保存后再绑定实际设备或目录。",[{title:"运行位置",fields:[
            {name:"key",label:"角色编号",required:true,locked:!!role,initial:role?.key,hint:"例如 loader"},
            {name:"label",label:"显示名称",required:true,initial:role?.label,hint:"例如 加载设备"},
            {name:"kind",label:"位置类型",options:[["device","远程设备"],["workspace","此宿主的工程目录"]],initial:role?.kind}
        ]}],"更新草稿",async v => {
            if (!/^[A-Za-z][A-Za-z0-9_-]{0,47}$/.test(str(v.key)) || rows(draft.roles).some(r => r !== role && r.key === v.key))
                throw new Failure("invalid_field","请使用唯一的角色编号，以英文字母开头，仅使用字母、数字、短横线和下划线，最长 48 位。");
            return update(version,() => {
                const next = {key:v.key,label:v.label,kind:v.kind};
                draft.roles = role ? rows(draft.roles).map(r => r === role ? next : r) : [...rows(draft.roles),next];
            });
        });
    };
    const editStep = async (step?: Doc) => {
        const version = edit;
        const kind = str(step?.kind) || await pick("选择步骤类型",steps.map(([k,v]) => choice(v,k)));
        if (!kind) return;
        const current = rows(draft.steps);
        const order = current.length+1;
        const suggested = current.at(-1)?.id;
        const old = step ?? basic("step" + order,kind,"","",suggested ? [str(suggested)] : []);
        const fields: Field[] = [
            {name:"id",label:"步骤编号",initial:old.id,required:true,locked:!!step},
            {name:"title",label:"步骤名称",initial:old.label,required:true},
            {name:"needs",label:"前置步骤",initial:strs(old.needs).join(", "),help:"输入步骤编号，用逗号分隔。留空可独立运行。"},
            {name:"when",label:"执行条件",initial:old.when,options:kind === "test" ? [["success","前置全部成功"]] :
                [["success","前置全部成功"],["failure","前置失败"],["settled","前置均已结束"]]}];
        const roles = rows(draft.roles);
        const options = (type = ""): Option[] => [["","请选择"],...roles.filter(r => !type || r.kind === type)
            .map(r => [str(r.key),str(r.label) + " · " + str(r.key)] as Option)];
        const legacy = kind === "transfer" && !!step && !step.from_role;
        const simple = kind === "confirm" || kind === "report";
        if (!simple) fields.push({name:"role",label:kind === "transfer" ? "接收位置" : "执行位置",required:true,initial:old.role,
            options:options(kind === "local" ? "workspace" : kind === "transfer" && !legacy ? "" : "device")});
        if (kind === "transfer") {
            fields.push({name:"from",label:"源位置",options:options(legacy ? "workspace" : ""),required:true,initial:old.from_role ?? old.workspace},
                {name:"source",label:"源文件或上游产物",initial:old.source,required:true,wide:true,hint:"例如 {{steps.build.output}}"},
                {name:"destination",label:legacy ? "接收文件路径" : "接收目录",initial:old.destination_dir ?? old.destination,wide:true,required:true});
            if (!legacy) fields.push({name:"overwrite",label:"同名文件",initial:old.overwrite ? "yes" : "no",
                options:[["no","遇到冲突时停下"],["yes","允许覆盖同名文件"]]});
        } else if (kind === "test") {
            const catalog = await s.runtime.get(["test","catalog"]);
            const list: Option[] = rows(catalog.tests).map(d => [str(d.name),str(d.name)]);
            if (old.test && !list.some(([k]) => k === old.test)) list.push([str(old.test),str(old.test) + " · 当前未配置"]);
            fields.push({name:"test",label:"项目测试",initial:old.test,required:true,options:[["","请选择已核对的定义"],...list]},
                {name:"parameters",label:"测试参数",initial:JSON.stringify(old.parameters ?? {},null,2),lines:4,
                    help:"使用定义中的参数名和 JSON 类型。空对象沿用默认值。"});
        } else if (!simple) {
            if (old.script) fields.push({name:"script",label:"已声明脚本",initial:old.script,required:true,wide:true});
            else fields.push({name:"action",label:kind === "session" ? "单行输入" : "执行命令",initial:old.action,required:true,
                wide:true,lines:kind === "session" ? undefined : 5,help:"不要在命令中写入凭据。"});
            if (kind === "session") {
                fields.push({name:"expect",label:"期望输出",initial:old.expect,required:true},
                    {name:"session_from",label:"复用上游终端步骤",initial:old.session_from});
            } else {
                fields.push({name:"cwd",label:"Shell 工作目录",initial:old.cwd,wide:true});
                if (kind !== "job" && draft.version === 2 && !old.script && !old.argument) {
                    fields.push({name:"result",label:"产物或版本",initial:old.capture_version ? "record" :
                        old.verify_version_from ? "check" : old.produces !== undefined ? "file" : "none",options:[
                            ["none","不记录产物或版本"],["file","记录产物路径"],["record","记录版本"],["check","核对运行版本"]]},
                    {name:"produces",label:"产物路径",initial:old.produces,required:true,when:["result","file"]},
                    {name:"verify",label:"记录版本的上游步骤编号",initial:old.verify_version_from,required:true,when:["result","check"]});
                }
            }
            fields.push({name:"timeout",label:"超时（秒）",initial:old.timeout,type:"number",min:1,max:kind === "session" ? 60 : 86400});
        } else fields.push({name:"action",label:"确认事项或说明",initial:old.action,lines:3});
        form(s,step ? "编辑步骤" : "新增步骤",str(steps.find(([k]) => k === kind)?.[1]),[{title:"步骤设置",fields}],
            "更新草稿",async v => {
                const next: Doc = {...old,id:v.id,kind,role:simple ? str(old.role) : v.role,label:v.title,
                    when:v.when,needs:keys(str(v.needs))};
                if (!/^[A-Za-z][A-Za-z0-9_-]{0,47}$/.test(str(v.id)) ||
                    current.some(row => row !== step && row.id === v.id) || strs(next.needs).includes(str(v.id)))
                    throw new Failure("invalid_field","请使用唯一的步骤编号。前置步骤不能包含自己。");
                if (kind === "transfer") {
                    next.source = v.source;
                    if (legacy) Object.assign(next,{workspace:v.from,destination:v.destination});
                    else Object.assign(next,{from_role:v.from,destination_dir:v.destination,overwrite:v.overwrite === "yes"});
                }
                if (kind === "test") Object.assign(next,{test:v.test,parameters:parseObject(str(v.parameters),"测试参数")});
                for (const prop of ["action","cwd","script","expect","session_from","timeout"]) {
                    if (!(prop in v)) continue;
                    if (v[prop]) next[prop] = prop === "timeout" ? Number(v[prop]) : v[prop]; else delete next[prop];
                }
                if (v.result) {
                    for (const key of ["produces","capture_version","verify_version_from"]) delete next[key];
                    if (v.result === "file") next.produces = v.produces;
                    if (v.result === "record") next.capture_version = true;
                    if (v.result === "check") next.verify_version_from = v.verify;
                }
                return update(version,() => { draft.steps = step ? current.map(r => r === step ? next : r) : [...current,next]; });
            });
    };

    const remove = async (key: "steps"|"roles", item: Doc) => {
        const version = edit;
        const name = str(item.label);
        if (await confirm("从草稿移除「" + name + "」？","只影响这份草稿。涉及的前置步骤与角色引用需要重新核对。","从草稿移除"))
            update(version,() => { draft[key] = rows(draft[key]).filter(r => r !== item); });
    };
    const validate = async () => {
        const version = edit;
        const input = JSON.stringify(draft);
        const report = await s.runtime.get(["workflow","validate","--file","-"],{input});
        if (report.valid !== true || edit !== version) throw new Failure("invalid_workflow","草稿有变化，请重新检查。");
        verified = version;
        return input;
    };
    const save = async () => {
        if (stored || saving) return;
        saving = true;
        try {
            const input = await validate();
            const name = str(draft.name);
            if (!await confirm(revision ? "更新已保存的任务？" : "保存新的常用任务？",
                [s.title,name,rows(draft.steps).length + " 步",revision ? "基于修订 " + revision + " 保存，已有环境可能需要重新核对。" :
                    "保存后可绑定设备和路径。","保存不会运行步骤或启动设备连接。"].join("\n"),"保存任务")) return;
            const flags = revision ? ["--id",identifier(value.id),"--revision",revision] : [];
            const result = await s.write("draft","保存任务 · " + name,["workflow","save","--file","-",...flags],"library",{input});
            stored = identifier(result.id);
            await s.nav.open("task",{id:stored});
        } finally { saving = false; }
    };
    s.pages.show("edit-task:" + id,"任务草稿",async () => {
        const roles = rows(draft.roles), items = rows(draft.steps);
        return {title:str(draft.name),kicker:s.title + "  /  " + (revision ? "修订 " + revision : "新建任务"),
            summary:[str(draft.description),stored ? "" : "草稿仅保留在此标签页，关闭前请保存。"].filter(Boolean).join(" "),
            status:stored ? "已保存" : verified === edit ? "结构校验通过" : "尚未保存",
            actions:stored ? [act("查看已保存任务",() => s.nav.open("task",{id:stored}),"primary")] :
                [act("添加步骤",() => editStep(),"primary"),act("添加角色",() => editRole()),act("任务信息",editHeading),
                    act("检查依赖",validate),act("保存任务",save)],
            sections:[{title:"角色",note:roles.length ? "" : "添加设备或工程目录角色，再指定步骤位置。",rows:roles.map(r => ({
                title:str(r.label),meta:str(r.key),status:r.kind === "device" ? "设备" : "工程目录",
                actions:stored ? [] : [act("编辑角色",() => editRole(r)),act("移除角色",() => remove("roles",r),"quiet")]}))},
                {title:"执行步骤",sequence:true,note:items.length ? "执行顺序以各步骤的前置依赖为准。" : "添加第一个步骤。",
                    rows:items.map(step => stepRow(step,roles,stored ? [] : [act("编辑步骤",() => editStep(step)),
                        act("移除步骤",() => remove("steps",step),"quiet")]))},
                ...(Object.keys(doc(value.bindings)).length ? [evidence(value.bindings,"原操作使用的位置 · 保存后仍需绑定")] : []),
                evidence(draft,"检查完整定义")]};
    });
}

export function editTask(s: Scope, task: Doc): void { showDefinition(s,task); }

export async function fromHistory(s: Scope, ids?: string[]): Promise<void> {
    if (!ids) {
        const list = await s.runtime.get(["activity","list","--limit","48"]);
        const candidates = rows(list.items).filter(v => ["exec","session_exec","transfer","test_run"].includes(str(v.record_kind)));
        if (!candidates.length) { await vscode.window.showInformationMessage("最近没有可用于生成任务的命令、传输或测试。"); return; }
        const review = await s.runtime.get(["workflow","draft",...candidates.map(v => identifier(v.id)),"--review-only"]);
        const available = rows(review.items).filter(r => r.reusable === true);
        if (!available.length) {
            s.pages.show("not-reusable:" + randomUUID(),"回执核对",async () => ({title:"没有可复用的独立操作",kicker:s.title,
                actions:[act("浏览任务库",() => s.nav.open("taskLibrary"))],
                sections:[{title:"近期回执",rows:rows(review.items).map(r => ({title:str(r.id),sub:str(r.reason),
                    actions:r.workflow_run_id ? [act("查看原任务",() => s.nav.open("taskReport",{id:r.workflow_run_id}))] : []}))}]}));
            return;
        }
        const selected = await multi("选择用于生成任务的回执",available.reverse().map(item => {
            const row = candidates.find(r => r.id === item.id)!;
            return choice(str(row.label) || label(row.kind) + " · " + str(row.target),str(item.id),str(item.preview),str(item.id));
        }),"按发生时间排列。生成草稿后可调整步骤和依赖。");
        if (!selected?.length) return;
        ids = selected;
    }
    const proposal = await s.runtime.get(["workflow","draft",...ids.map(identifier)]);
    showDefinition(s,proposal);
}

async function importTask(s: Scope): Promise<void> {
    const file = await s.chooseFile("选择 .rmg-flow.json 或 .rmg-flow.zip");
    if (!file) return;
    const preview = await s.runtime.get(["workflow","import",file]);
    const digest = required(preview.sha256,"导入文件摘要");
    const definition = doc(preview.definition), scripts = rows(preview.scripts);
    let stored = "";
    s.pages.show("task-import:" + randomUUID(),"预览导入",async () => ({
        title:str(preview.name),kicker:s.title + "  /  导入预览",status:stored ? "已导入" : "未保存",
        summary:"核对所有命令与附带脚本。导入后需另行绑定本机路径和设备。",
        facts:[["来源文件",file],["SHA-256",digest],["缺少的脚本",strs(preview.missing).join("、") || "无"]],
        actions:stored ? [act("查看副本",() => s.nav.open("task",{id:stored}))] : [act("导入为独立副本",async () => {
            if (stored || !await confirm("导入任务和附带脚本？",[file,str(preview.name),digest,scripts.length + " 个脚本",
                "写入当前宿主的个人任务库。不会绑定设备、执行脚本或替换同名任务。"].join("\n"),"导入到任务库")) return;
            const result = await s.write("draft","导入任务 · " + str(preview.name),
                ["workflow","import",file,"--sha256",digest,"--apply"],"library");
            stored = identifier(result.id);
            await s.nav.open("task",{id:stored});
        },"primary")],
        sections:[{title:"执行步骤",sequence:true,rows:rows(definition.steps).map(step => stepRow(step,rows(definition.roles)))},
            {title:"随附脚本",rows:scripts.map(script => ({title:str(script.path),sub:str(script.sha256),code:str(script.content)}))},
            evidence(definition,"查看完整定义")]
    }));
}

export async function exportTask(s: Scope, task: Doc): Promise<void> {
    const definition = doc(task.definition);
    const scripts = strs(definition.requires);
    const include = scripts.length ? await multi("选择要随包分享的脚本",scripts.map(p => choice(p,p)),
        "默认只导出定义。选中后脚本原文将写入导出文件。") : [];
    if (!include) return;
    const suffix = include.length ? "zip" : "json";
    const output = await vscode.window.showSaveDialog({title:"导出常用任务",filters:{"任务文件":[suffix]},
        defaultUri:s.root && vscode.Uri.joinPath(s.root.uri,"task.rmg-flow." + suffix)});
    if (!output) return;
    const path = s.file(output);
    const args = ["workflow","export",identifier(task.id),"--revision",required(task.revision,"任务修订"),"--output",path];
    if (include.length) {
        const projects = rows(definition.roles).filter(r => r.kind === "workspace");
        if (projects.length > 1) {
            const role = await pick("脚本来源目录",projects.map(r =>
                choice(str(r.label),str(r.key),str(doc(task.bindings)[str(r.key)]))));
            if (!role) return;
            args.push("--workspace-role",role);
        }
        for (const script of include) args.push("--script",script);
    }
    if (!await confirm("导出任务到当前宿主？",[path,str(task.name),...include,
        "定义、命令与所选脚本可能含有私人路径或内部信息。请核对后保存到私人目录。"].join("\n"),"导出到文件")) return;
    const result = await s.runtime.get(args);
    await vscode.window.showInformationMessage("任务已导出 · SHA-256 " + str(result.sha256));
}

export async function createTask(s: Scope): Promise<void> {
    const kind = await pick("新建常用任务",[choice("从操作记录创建","receipts","选择命令、传包与测试的原回执"),
        choice("空白任务","blank"),choice("传包与人工核对","send"),choice("构建、加载与版本核对","build"),
        choice("前台与交互测试","test"),choice("从文件导入","import","先核对定义、摘要和脚本")]);
    if (!kind) return;
    if (kind === "receipts") return fromHistory(s);
    if (kind === "import") return importTask(s);
    showDefinition(s,{definition:template(kind)});
}
