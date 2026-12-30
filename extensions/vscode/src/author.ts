import {contributions, actionFields, actionInput, actionTitles} from "./contributions";
import * as vscode from "vscode";
import {randomUUID} from "node:crypto";
import {Doc, doc, Failure, identifier, isDoc, label, publicData, required, rows, runnableTargets, str, strs} from "./model";
import {act, Action, choice, confirm, evidence, Facts, multi, pick, Row, StepEditor} from "./ui";
import {Field, form} from "./form";
import {Scope, targetLabel, workflowDevices} from "./scope";

type Option = [string,string];
const steps: Option[] = [["remote","远端命令"],["local","本机命令"],["job","后台作业"],["transfer","传文件"],
    ["session","终端输入与等待"],["test","交互测试"],["confirm","人工确认"],["report","记录结果"]];
const keys = (value: string) => value.split(/[,，\s]+/).filter(Boolean);
const basic = (id: string, kind: string, title: string, role: string, needs: string[] = []): Doc =>
    ({id,kind,label:title,role,needs,when:"success"});

export function workflowSources(action:Doc, steps:Doc[], roles:Doc[]):Doc[] {
    const rules = doc(action.workflow), types = strs(rules.sources);
    const devices = new Set(roles.filter(role => role.kind === "device").map(role => role.key));
    return rules.available === false ? [] : steps.filter(step => types.includes(str(step.kind)) &&
        (step.kind !== "transfer" || devices.has(step.role) || devices.has(step.from_role)));
}

export function withSource(needs:string[], source:string, previous:Doc[]=[]):string[] {
    if (!source) return needs;
    // Only direct dependencies participate in the step's success/settled condition.
    const parents = new Map(previous.map(step => [str(step.id), strs(step.needs)]));
    const ancestors = new Set(needs);
    for (const id of ancestors) {
        if (id === source) return needs;
        for (const parent of parents.get(id) || []) ancestors.add(parent);
    }
    return [...needs, source];
}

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
    const transfer = step.kind === "transfer";
    const facts: Facts = transfer ? [
        ["来源",from || "待设置"],["源文件",step.source || "待设置"],["目标",place || "待设置"],
        [step.destination_dir === undefined && step.destination ? "接收路径" : "目标目录",step.destination_dir || step.destination || "待设置"],
        ["同名文件",step.overwrite === true ? "允许覆盖，原内容无法恢复" : "暂停并核对"]] :
        [["执行位置",place],["工作目录",step.cwd],["产物",step.produces],
            ["记录版本",step.capture_version ? "是" : ""],["核对版本",step.verify_version_from],
            ["等待输出",step.expect],["复用终端",step.session_from],["超时",step.timeout ? str(step.timeout)+" 秒" : ""]];
    let code = str(step.action) || (step.script ? "脚本  " + str(step.script) : "");
    if (step.kind === "extension") {
        const info = doc(step.extension);
        facts.push(["扩展操作",info.action ?? step.capability],["版本",info.version],["证据来源",step.evidence_from]);
        code = JSON.stringify(publicData(step.input ?? {}));
    }
    if (step.kind === "test") {
        const preview = doc(step.test_preview);
        code = str(preview.command_preview ?? step.test) + "\n" + JSON.stringify(publicData(preview.parameters ?? step.parameters ?? {}));
    }
    const needs = strs(step.needs);
    if (needs.length) facts.push(["前置步骤",needs.join("、")],["执行条件",
        step.when==="failure" ? "前置失败时" : step.when==="settled" ? "前置均已结束" : "前置全部成功"]);
    const icon = transfer ? "transfer" : step.kind==="test" ? "flask" : step.kind==="confirm" ? "lock" :
        step.kind==="report" ? "file" : step.kind==="job" ? "job" : step.verify_version_from || step.capture_version ? "search" :
            step.kind==="local" ? "tool" : "terminal";
    return {title:str(step.label) || str(step.id),key:str(step.id),icon,meta:str(step.id),facts,
        status:step.kind === "extension" ? "扩展操作" : steps.find(([k]) => k === step.kind)?.[1] ?? label(step.kind),actions,code};
}

function showDefinition(s: Scope, value: Doc): void {
    const definition = doc(value.definition);
    const revision = value.id ? required(value.revision,"任务修订") : "";
    const draft = structuredClone(definition);
    const id = randomUUID();
    let edit = 0, stored = "", saving = false, verified = -1;
    let editor: StepEditor | undefined, added: Doc | undefined, selected = "";
    const update = (version: number, change: () => void) => {
        if (saving || stored || version !== edit || editor) throw new Failure("workflow_conflict","草稿已有其他修改，请从草稿页重新打开。");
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
        const current = rows(draft.steps), roles = rows(draft.roles);
        const earlier = step ? current.slice(0,current.indexOf(step)) : current;
        const extras = (await contributions(s,"workflow.steps")).filter(action => {
            const rules = doc(action.workflow);
            return rules.available !== false && (step || !strs(rules.sources).length ||
                workflowSources(action,earlier,roles).length);
        });
        const stepTitle = actionTitles(extras);
        const selectedKind = (step?.kind === "extension" ? str(step.capability) : str(step?.kind)) ||
            await pick("选择步骤类型",[...steps.map(([k,v])=>choice(v,k)),
                ...extras.map(item=>choice(str(item.title),str(item.action),str(item.action)))]);
        if (!selectedKind) return;
        const extension = extras.find(row => row.action === selectedKind);
        if (!extension && step?.kind === "extension") throw new Failure("extension_missing","原扩展不可用，保留现有步骤。");
        const kind = extension ? "extension" : selectedKind;
        let order = current.length+1;
        while (current.some(v=>v.id==="step"+order)) order++;
        const suggested = current.at(-1)?.id;
        const old = step ?? basic("step" + order,kind,str(extension?.title),"",suggested ? [str(suggested)] : []);
        const names: Field[] = [
            {name:"id",label:"步骤编号",initial:old.id,required:true,locked:!!step},
            {name:"title",label:"步骤名称",initial:old.label,required:true}];
        const rules: Field[] = [
            {name:"needs",label:"前置步骤",initial:strs(old.needs).join(", "),help:"输入步骤编号，用逗号分隔。留空可独立运行。"},
            {name:"when",label:"执行条件",initial:old.when,options:kind === "test" ? [["success","前置全部成功"]] :
                [["success","前置全部成功"],["failure","前置失败"],["settled","前置均已结束"]]}];
        const options = (type = ""): Option[] => [["","请选择"],...roles.filter(r => !type || r.kind === type)
            .map(r => [str(r.key),str(r.label) + " · " + str(r.key)] as Option)];
        const legacy = kind === "transfer" && !!step && !step.from_role;
        const simple = kind === "confirm" || kind === "report";
        const fields: Field[] = [];
        const role: Field = {name:"role",label:kind === "transfer" ? "接收位置" : "执行位置",required:true,initial:old.role,
            options:options(kind === "local" ? "workspace" : kind === "transfer" && !legacy ? "" : "device")};
        if (!simple && kind!=="transfer" && !extension) fields.push(role);
        if (extension) {
            const sources = workflowSources(extension,earlier,roles);
            const evidence = strs(doc(extension.workflow).sources).length > 0;
            const selected = old.evidence_from || (sources.length === 1 ? sources[0]?.id :
                sources.find(row => row.id === suggested)?.id);
            if (evidence) {
                fields.push({name:"sourceStep",label:"证据来源",required:true,initial:selected,
                    options:[["","选择上游步骤"],...sources.map(item=>[str(item.id),str(item.label)] as Option)]});
            }
            const device = strs(extension.permissions).includes("target.read");
            const relay = sources.some(row => row.kind === "transfer" && row.from_role &&
                ["role","from_role"].every(key=>roles.some(r=>r.key === row[key] && r.kind === "device")));
            if (old.role || device && !evidence) fields.push(role);
            else if (relay || device && sources.some(row=>row.kind === "local"))
                fields.push({...role,required:false,options:[["","跟随来源"],...options("device").slice(1)]});
            for (const field of actionFields(extension)) fields.push({...field,name:"ext_"+field.name,
                initial:doc(old.input)[field.name] ?? field.initial});
        } else if (kind === "transfer") {
            fields.push({name:"from",label:"源位置",options:options(legacy ? "workspace" : ""),required:true,initial:old.from_role ?? old.workspace},
                {name:"source",label:"源文件或上游产物",initial:old.source,required:true,wide:true,hint:"例如 {{steps.build.output}}"},role,
                {name:"destination",label:legacy ? "接收文件路径" : "接收目录",initial:old.destination_dir ?? old.destination,wide:true,required:true});
            if (!legacy) rules.unshift({name:"overwrite",label:"同名文件",initial:old.overwrite ? "yes" : "no",
                options:[["no","遇到冲突时停下"],["yes","允许覆盖同名文件"]]});
        } else if (kind === "test") {
            const catalog = await s.runtime.get(["test","catalog"]);
            const list: Option[] = rows(catalog.tests).filter(d => runnableTargets(d).length)
                .map(d => [str(d.name),str(d.name)]);
            if (old.test && !list.some(([k]) => k === old.test)) list.push([str(old.test),str(old.test) + " · 当前不可用"]);
            fields.push({name:"test",label:"项目测试",initial:old.test || (list.length === 1 ? list[0]?.[0] : ""),required:true,options:[["","请选择已核对的定义"],...list]},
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
        if (version!==edit || editor || saving || stored) throw new Failure("workflow_conflict","草稿已更新，请重新选择步骤。");
        selected = str(old.id);
        if (!step) added = {...old,label:"新增"+str(steps.find(([name])=>name===kind)?.[1],"步骤")};
        const cancel = () => { editor = undefined; added = undefined; };
        editor = {key:selected,groups:[
            ...(!step ? [{title:"步骤信息",fields:names}] : []),
            {title:extension ? stepTitle(extension) : kind==="transfer" ? "文件与位置" : "执行内容",fields},
            {title:"执行规则",fields:rules},
            ...(step ? [{title:"步骤名称与编号",advanced:true,fields:names}] : [])
        ],cancel,apply:async v => {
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
                if (extension) {
                    const values = Object.fromEntries(Object.entries(v).filter(([k])=>k.startsWith("ext_"))
                        .map(([key, value])=>[key.slice(4),value]));
                    Object.assign(next,{capability:extension.action,input:actionInput(extension,values),role:v.role || ""});
                    if (v.sourceStep) {
                        next.evidence_from=v.sourceStep;
                        next.needs=withSource(strs(next.needs),str(v.sourceStep),earlier);
                    } else delete next.evidence_from;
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
                for (const field of ["source","destination","destination_dir","cwd","produces"]) {
                    const value = str(next[field]);
                    if (value) next[field] = await s.workflowPath(roles,field === "source" ? v.from : v.role,field,value);
                }
                if (strs(next.needs).some(id=>!current.some(v=>v.id===id)))
                    throw new Failure("invalid_field","前置步骤包含不存在的编号。",{field:"needs"});
                if (version!==edit) throw new Failure("workflow_conflict","草稿有变化，请重新核对。");
                cancel(); selected = str(v.id);
                return update(version,() => { if (extension) draft.version=2; draft.steps = step ? current.map(r => r === step ? next : r) : [...current,next]; });
        }};
        s.pages.refresh();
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
        if (stored || saving || editor) return;
        saving = true;
        try {
            const input = await validate();
            const name = str(draft.name);
            if (revision && !await confirm("更新已保存的任务？",
                [s.title,name,rows(draft.steps).length + " 步","保存将替换修订 " + revision + "，已有环境可能需要重新核对。"].join("\n"),
                "更新任务")) return;
            const flags = revision ? ["--id",identifier(value.id),"--revision",revision] : [];
            const result = await s.write("draft","保存任务 · " + name,["workflow","save","--file","-",...flags],"library",{input});
            stored = identifier(result.id);
            await s.nav.open("task",{id:stored});
        } finally { saving = false; }
    };
    const move = (step:Doc, delta:number, version = edit) => {
        const list = rows(draft.steps), index = list.indexOf(step);
        if (index < 0 || !list[index+delta]) throw new Failure("workflow_conflict","步骤顺序已变化。");
        update(version,() => {
            list.splice(index,1);
            list.splice(index+delta,0,step);
            draft.steps = list;
            selected = str(step.id);
        });
    };
    s.pages.show("edit-task:" + id,"任务草稿",async () => {
        const roles = rows(draft.roles), items = [...rows(draft.steps),...(added ? [added] : [])], version = edit;
        return {layout:"author",caption:"编辑任务 · "+str(draft.name),editor,
            reorder:stored || editor || items.length<2 ? undefined : (from:number,to:number) => move(items[from]!,to-from,version),
            title:str(draft.name),kicker:s.title+"  /  常用任务  /  "+(revision ? "修订 "+revision : "新建任务"),
            summary:str(draft.description),status:stored ? "已保存" : verified === edit ? "结构校验通过" : "草稿 · 尚未保存",
            actions:stored ? [act("查看已保存任务",() => s.nav.open("task",{id:stored}),"primary")] :
                [act("保存任务",save,"primary"),act("检查依赖",validate),act("任务信息",editHeading,"flat","edit")],
            sections:[{title:"任务步骤",sequence:true,view:"editor",selected,
                note:items.length ? "" : "从一个构建命令、传输或测试步骤开始。",
                action:stored ? undefined : act("添加步骤",()=>editStep(),"quiet","add"),
                rows:items.map((step,i)=>stepRow(step,roles,stored || editor ? [] : [
                    act("编辑步骤",()=>editStep(step),"quiet","edit"),
                    ...(i ? [act("上移",()=>move(step,-1,version),"flat","up")] : []),
                    ...(i+1<items.length ? [act("下移",()=>move(step,1,version),"flat","down")] : []),
                    act("移除步骤",()=>remove("steps",step),"danger")]))},
                {title:"运行位置",action:stored ? undefined : act("添加角色",()=>editRole(),"quiet","add"),
                    note:roles.length ? "" : "添加设备或工程目录角色，再指定步骤位置。",rows:roles.map(r => ({
                    title:str(r.label),meta:str(r.key),icon:r.kind==="device" ? "chip" : "folder",status:r.kind === "device" ? "设备" : "工程目录",
                    actions:stored ? [] : [act("编辑角色",() => editRole(r),"quiet"),act("移除角色",() => remove("roles",r),"danger")]}))},
                ...(!stored ? [{title:"保存与执行",note:"草稿只保留在此标签页。保存后可预览运行位置和实际命令。调整列表顺序不会更改前置依赖。"}] : []),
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
    const source = await s.runtime.managerPath(file,"input");
    const preview = await s.runtime.get(["workflow","import",source]);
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
                ["workflow","import",source,"--sha256",digest,"--apply"],"library");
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
    const args = ["workflow","export",identifier(task.id),"--revision",required(task.revision,"任务修订"),"--output",await s.runtime.managerPath(path,"output")];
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
    if (!await confirm("导出任务到"+s.fileHost+"？",[path,str(task.name),...include,
        "定义、命令与所选脚本可能含有私人路径或内部信息。请核对后保存到私人目录。"].join("\n"),"导出到文件")) return;
    const result = await s.runtime.get(args);
    await vscode.window.showInformationMessage("任务已导出 · SHA-256 " + str(result.sha256));
}

export async function createTask(s: Scope): Promise<void> {
    const targets=await s.targets();
    const devices=workflowDevices(targets,["exec"]);
    const choices:Option[]=[["",!devices.length && targets.length ? "暂无可用设备，可选择本机项目" : "请选择设备或项目"],...devices.map(t=>[str(t.name),
        str(t.display_name,str(t.name))+" · "+targetLabel(t)] as Option),["@local","本机项目"]];
    let saved: Doc | undefined;
    form(s,"添加任务","",[{title:"常用命令",fields:[
        {name:"target",label:"在哪里运行",options:choices,required:true,
            initial:devices.length===1 ? str(devices[0]?.name) : targets.length ? "" : "@local"},
        {name:"project",label:"本机项目目录",initial:s.root?s.project():"",required:true,when:["target","@local"]},
        {name:"name",label:"任务名称（可选）",hint:"根据命令自动命名"},
        {name:"action",label:"命令",lines:4,required:true,hint:"每行一条命令，失败时停止"}]},
        {title:"工作目录",advanced:true,fields:[{name:"cwd",label:"工作目录（可选）"}]}],"保存任务",async v=>{
        if(!saved){
            const name=required(v.target,"运行位置"),local=name==="@local";
            const location=local ? await s.workspaceBinding(required(v.project,"本机项目目录")) : name;
            // This is a validated multiline textarea. Preserve command boundaries.
            const action=str(v.action).replace(/\r\n?/g,"\n").trim(),word=action.split(/\s+/,1)[0]||"";
            const title=str(v.name).trim()||(/^[a-zA-Z][\w.-]{0,39}$/.test(word)?word:"常用命令");
            const command={...basic("run",local?"local":"remote","运行命令","target"),action,timeout:3600,
                ...(action.includes("\n")?{command_mode:"checked"}:{}),...(v.cwd?.trim()?{cwd:v.cwd.trim()}:{})};
            const definition={format:"remote-mng.workflow",version:2,name:title,description:"",requires:[],
                roles:[{key:"target",kind:local?"workspace":"device",label:"执行环境"}],steps:[command]};
            const args=["workflow","save","--file","-","--binding","target="+location];
            if(!local)args.push("--expected-generation","target="+required(
                devices.find(t=>t.name===name)?.target_generation,"设备身份"));
            const result=await s.write("draft","保存任务 · "+title,args,"library",{input:JSON.stringify(definition)});
            saved={id:identifier(result.id),reviewRevision:result.revision};
        }
        await s.nav.open("task",saved);
        return true;
    },{label:"其他任务类型",open:async values=>{
        const kind=await pick("新建任务",[choice("完整步骤","blank"),choice("传包与人工核对","send"),
            choice("构建、加载与版本核对","build"),choice("前台与交互测试","test"),choice("从文件导入","import")]);
        if(!kind)return false;
        if(kind==="import"){await importTask(s);return false;}
        if((values.action||values.name||values.cwd)&&!await confirm("改用其他任务类型？","尚未保存的命令和名称会被清除。","切换类型"))return false;
        showDefinition(s,{definition:template(kind)});
        return undefined;
    }});
}
