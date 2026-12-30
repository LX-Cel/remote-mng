import * as vscode from "vscode";
import {randomUUID} from "node:crypto";
import {Doc, doc, errorMessage, Failure, identifier, integer, label, required, rows, str, strs, taskLocation, time} from "./model";
import {act, Action, ask, choice, confirm, evidence, Facts, pick, Row} from "./ui";
import {Field, form} from "./form";
import {Scope, targetLabel, workflowDevices} from "./scope";
import {createTask, editTask, exportTask, fromHistory, parseObject, stepRow} from "./author";
import {parameterFields, parameterValues} from "./testing";

const taskArgs = (task: Doc): string[] => [identifier(task.id),"--revision",required(task.revision,"任务修订")];
const getFlow = (s: Scope, id: unknown) => s.runtime.get(["workflow","get",identifier(id)]);
const taskName = (task: Doc) => str(task.name) + " · 修订 " + str(task.revision);
const rolesOf = (task: Doc) => rows(doc(task.definition).roles);
const roleName = (task: Doc, key: unknown) => str(rolesOf(task).find(r => r.key === key)?.label,str(key));
function roleLocation(key:unknown, bindings:Doc, titles?:unknown):string {
    const name = str(doc(titles)[str(key)]), value = str(bindings[str(key)],"未指定");
    return name ? name+" · "+value : value;
}
const roleFacts = (task: Doc, bindings: Doc, titles?: unknown): Facts => rolesOf(task).map(role =>
    [str(role.label),roleLocation(role.key,bindings,titles)]);

async function assignGroup(s: Scope, task?: Doc): Promise<void> {
    const current = await s.runtime.get(["workflow","group","list"]);
    const groups = rows(current.groups);
    const ops = task ? [choice("移至分组","move"),choice("移出分组","ungroup")] :
        [choice("重命名分组","rename"),choice("解散分组","dissolve")];
    const action = await pick("管理任务分组",[choice("新建分组","create"),...(groups.length ? ops : [])]);
    if (!action) return;
    const dest = action !== "create" && action !== "ungroup" ? await pick("选择分组",groups.map(g =>
        choice(str(g.name),g,str(g.count) + " 项"))) : undefined;
    if (!dest && action !== "create" && action !== "ungroup") return;
    const name = action === "create" || action === "rename" ? await ask("分组名称",undefined,str(dest?.name)) : "";
    if (name === undefined) return;
    const args = ["workflow","group",action === "ungroup" ? "move" : action];
    if (action === "create") { args.push(name); if (task) args.push("--workflow",identifier(task.id)); }
    else if (action === "rename") args.push(identifier(dest?.id),name);
    else if (action === "dissolve") args.push(identifier(dest?.id));
    else args.push(identifier(task?.id),...(dest ? ["--to",identifier(dest.id)] : ["--ungrouped"]));
    const title = action === "dissolve" ? "解散分组" : "保存任务分组";
    if (action === "dissolve" && !await confirm(title + "？",str(dest?.name)+"\n该分组将移除，组内任务和运行记录会保留。",title)) return;
    await s.write("draft",title,[...args,"--revision",required(current.revision,"分组修订")],"group");
}

async function repeatTask(s:Scope, row:Doc):Promise<void>{
    const previous=identifier(doc(row.latest_run).id);
    try{
        const run=await s.write("workflow","再次运行 · "+str(row.name),["workflow","run",...taskArgs(row),
            "--repeat-from",previous],identifier(row.id),{timeout:90000});
        await s.nav.open("taskReport",run);
    }catch(e){
        if(!(e instanceof Failure))throw e;
        if(["workflow_conflict","workflow_revision_conflict"].includes(e.code))return task(s,{id:row.id});
        if(e.code!=="workflow_review_changed")throw e;
        await previewTask(s,await getFlow(s,row.id));
    }
}

export function taskLibrary(s: Scope, offset = 0, query = ""): void {
    s.pages.show("tasks:" + offset + ":" + query,"常用任务",async () => {
        const list = await s.runtime.get(["workflow","list","--summary","--limit","30","--offset",String(offset),
            ...(query ? ["--query",query] : [])]);
        const actions = [act("添加任务",() => createTask(s),"primary","add"),act("从执行记录创建",() => fromHistory(s)),
            act("搜索",async () => {
                const next = await ask("查找常用任务","按任务、分组或设备搜索。留空显示全部。",query,undefined,true);
                if (next !== undefined) taskLibrary(s,0,next.trim());
            }),act("管理分组",() => assignGroup(s)),act("测试与队列",() => s.nav.open("testLibrary")),act("让 Agent 创建",() => s.nav.open("consult",{intent:"create"}))];
        if (offset) actions.push(act("上一页",() => taskLibrary(s,Math.max(0,offset-30),query)));
        if (integer(list.total) > offset+30) actions.push(act("下一页",() => taskLibrary(s,offset+30,query)));
        return {layout:"library",icon:"tasks",title:query || "常用任务",kicker:s.title,status:str(list.total) + " 项",actions,
            sections:[{title:"任务库",note:rows(list.workflows).length ? "" : "暂无匹配任务。",
                rows:rows(list.workflows).map(t => ({key:str(t.id),icon:"tasks",title:str(t.name),status:str(t.step_count) + " 步",
                    sub:[taskLocation(t),str(t.description)].filter(Boolean).join(" · "),meta:str(t.group_name),
                    actions:[act("打开任务",() => task(s,t)),...(t.repeatable&&!t.default_environment_id?
                        [act("再次运行",()=>repeatTask(s,t),"primary")]:[])]}))}]};
    });
}

async function deleteTask(s: Scope, task: Doc): Promise<void> {
    if (!await confirm("永久删除此常用任务？",[s.title,taskName(task),str(task.id),
        "将永久删除任务定义、设备和目录绑定、已保存环境及脚本副本。保留原运行历史与源文件。此操作无法撤销。"
    ].join("\n"),"永久删除此任务")) return;
    await s.write("draft","删除任务 · " + str(task.name),["workflow","delete",...taskArgs(task)],"library");
    taskLibrary(s);
}

interface Selection {environment?: Doc; settings?: Doc;}
function params(chosen: Selection): {flags: string[]; input?: string} {
    if (chosen.environment) return {flags:["--environment",identifier(chosen.environment.id)]};
    return chosen.settings ? {flags:["--settings","-"],input:JSON.stringify(chosen.settings)} : {flags:[]};
}

async function saveEnvironment(s: Scope, task: Doc, settings: Doc): Promise<void> {
    const list = await s.runtime.get(["workflow","environment","list",identifier(task.id)]);
    if (list.revision !== task.revision) throw new Failure("workflow_conflict","任务已变化，请重新核对。");
    const name = await ask("另存运行环境","只保存在此宿主，包含当前选择的设备、路径与参数。");
    if (!name) return;
    const mode = await pick("保存「" + name + "」",[choice("仅保存",false),choice("保存并设为默认",true)]);
    if (mode === undefined) return;
    const detail = roleFacts(task,doc(settings.bindings)).map(([role,value]) => role + " · " + str(value));
    if (!await confirm("保存运行环境？",[s.title,taskName(task),name,...detail,
        mode ? "将成为下次核对的默认环境。保存不执行任务。" : "不会修改任务定义或执行步骤。"].join("\n"),"保存环境")) return;
    await s.write("draft","保存运行环境 · " + name,["workflow","environment","save",...taskArgs(task),name,
        "--environment-revision",required(list.environment_revision,"环境修订"),"--settings","-",...(mode ? ["--make-default"] : [])],
        "environment",{input:JSON.stringify(settings)});
    await vscode.window.showInformationMessage("已保存运行环境「" + name + "」。");
}

async function changeEnvironment(s: Scope, task: Doc, list: Doc, env: Doc, action: "default"|"delete"): Promise<void> {
    const clear = action === "default" && list.default_environment_id === env.id;
    const title = action === "delete" ? "删除运行环境" : clear ? "清除默认环境" : "设为默认环境";
    if (!await confirm(title + "？",[taskName(task),env.name,action === "delete" ?
        "将永久移除此环境的参数与绑定快照。设备、文件和历史记录保留。" : "影响下次任务预览，不会运行步骤。"].join("\n"),title)) return;
    await s.write("draft",title,["workflow","environment",action,...taskArgs(task),clear ? "--clear" : identifier(env.id),
        "--environment-revision",required(list.environment_revision,"环境修订")],"environment");
}

async function reviewEnvironment(s: Scope, t: Doc, env: Doc): Promise<void> {
    const info = await s.runtime.get(["workflow","environment","resolve",...taskArgs(t),identifier(env.id),"--review-only"]);
    const settings = doc(info.run_settings);
    s.pages.show("saved-env:" + randomUUID(),"核对环境",async () => ({
        layout:"settings",icon:"network",title:str(env.name),kicker:s.title + "  /  " + str(t.name),status:info.stale || !info.can_reuse ? "需重新核对" : "可核对运行",
        facts:[["保存时修订",info.saved_revision],["任务修订",info.revision],...roleFacts(t,doc(settings.bindings))],
        actions:[...(info.can_reuse && !info.stale ? [act("核对运行",() => previewTask(s,t,{environment:env}),"primary")] : []),
            act("重新选择位置",() => chooseRoles(s,t,settings))],sections:[evidence(settings,"查看保存的路径与参数")]
    }));
}

function roleDevices(devices: Doc[], task: Doc, role: Doc): Doc[] {
    const actions = new Set<string>();
    for (const step of rows(doc(task.definition).steps)) {
        if (step.from_role === role.key) actions.add("download");
        if (step.role !== role.key) continue;
        const action = ({remote:"exec",transfer:"upload",job:"job",session:"session",test:"test"} as Record<string,string>)[str(step.kind)];
        if (action) actions.add(action);
        if (step.produces) actions.add("download");
    }
    return workflowDevices(devices, [...actions]);
}

async function chooseRoles(s: Scope, t: Doc, seed?: Doc): Promise<void> {
    const roles = rolesOf(t);
    if (!roles.length) return configure(s,t,{});
    const devices = roles.some(r => r.kind === "device") ? (await s.targets()).filter(d => d.binding_state === "available") : [];
    const bindings = doc(seed?.bindings ?? t.bindings), generation = doc(seed?.expected_target_generations ?? t.binding_generations);
    const fields: Field[] = roles.map((r,index) => {
        const isDevice = r.kind === "device";
        const stored = str(bindings[str(r.key)]);
        const candidates = isDevice ? roleDevices(devices,t,r) : [];
        const choices: [string,string][] = [["",candidates.length ? "请选择设备" : "暂无可用于这些步骤的设备"],
            ...candidates.map(d => [str(d.name),str(d.display_name,str(d.name)) + " · " + targetLabel(d)] as [string,string])];
        const initial = isDevice && !stored && candidates.length===1 ? str(candidates[0]?.name) :
            isDevice && !candidates.some(v => v.name === stored && (!generation[str(r.key)] ||
                generation[str(r.key)] === v.target_generation)) ? "" : stored;
        return {name:"role" + index,label:str(r.label),initial:initial || (!isDevice && s.root ? s.project() : ""),
            required:true,wide:true,options:isDevice ? choices : undefined,
            help:isDevice ? undefined : s.runtime.install.bridge ?
                "可填 Windows 盘符目录或 WSL 绝对目录。命令在 WSL 中执行。" : "填写此宿主上的工程绝对目录。"};
    });
    if (!seed) fields.push({name:"remember",type:"checkbox",label:"以后沿用这些位置"});
    form(s,"更换运行位置",str(t.name),[{title:"设备与目录",fields}],"继续",async v => {
            const save = !seed && v.remember === "yes";
            const replaced: string[] = [];
            const bind: Record<string,string> = Object.create(null);
            const expected: Record<string,string> = Object.create(null);
            const args = ["workflow","bind",...taskArgs(t)];
            const summary: string[] = [];
            for (const [i,role] of roles.entries()) {
                const key = required(role.key,"角色编号");
                const raw = required(v["role" + i],"位置");
                const name = role.kind === "device" ? raw : await s.workspaceBinding(raw);
                bind[key] = name;
                args.push("--binding",key + "=" + name);
                if (role.kind === "device") {
                    const checked = await s.checked({name,reviewed:devices.find(d => d.name === name)});
                    if (!checked) return;
                    const newId = required(checked.target_generation,"设备代次");
                    if (bindings[key] === name && generation[key] && generation[key] !== newId) {
                        if (!save) throw new Failure("target_binding_changed","同名设备已被替换。请先在设备页核对身份，再重新绑定。");
                        replaced.push(str(role.label)+" · "+name);
                    }
                    expected[key] = newId;
                    args.push("--expected-generation",key + "=" + newId);
                    summary.push(str(role.label) + " · " + str(checked.display_name,name) + " · " + targetLabel(checked));
                } else {
                    summary.push(str(role.label) + " · " + name);
                }
            }
            const changed = roles.some(r=>bindings[str(r.key)]!==bind[str(r.key)] || generation[str(r.key)]!==expected[str(r.key)]);
            if (!save || !changed) {
                // A different device cannot inherit absolute paths from the old preview.
                await configure(s,t,{...(changed ? {} : seed),bindings:bind,expected_target_generations:expected});
                return true;
            }
            if (Object.keys(bindings).length > 0 && !await confirm(replaced.length ? "将角色重新绑定到同名新设备？" : "保存新的设备与目录？",
                [s.title,taskName(t),...summary,...(replaced.length ? ["同名新设备 · "+replaced.join("、"),
                    "请先核对终端和文件通道的身份与实际路径。"] : []),
                    "保存将产生新修订，旧环境需重新核对。不会执行任务。"].join("\n"),
                replaced.length ? "绑定已核验的新设备" : "保存位置")) return;
            const saved = await s.write("draft","绑定任务 · " + str(t.name),args,"library");
            await task(s,saved);
            return true;
        });
}

async function configure(s: Scope, t: Doc, settings: Doc): Promise<void> {
    const config = await s.runtime.get(["workflow","run-config",...taskArgs(t),"--settings","-"],
        {input:JSON.stringify(settings)});
    if (strs(config.missing_roles).length) return chooseRoles(s,t);
    const nodes = rows(doc(t.definition).steps);
    const groups: {title:string;fields:Field[];advanced?:boolean}[] = [];
    const paths = rows(config.fields);
    if (paths.length) groups.push({title:"目录与文件",fields:paths.map((row,index) => ({
        name:"path" + index,label:str(row.step_label) + " · " + str(row.label),initial:row.value,wide:true,
        required:!row.linked_to,locked:!!row.linked_to,
        help:roleName(t,row.role) + " · " + roleLocation(row.role,doc(config.bindings),config.device_display_names) +
            (row.linked_to ? " · 随 " + str(row.linked_to) + " 更新，下一页核对实际路径。" : "")
    }))});
    const args = nodes.filter(v => !!v.argument);
    if (args.length) groups.push({title:"命令参数",fields:args.map((node,index) => ({
        name:"arg" + index,label:str(node.label) + " · " + str(doc(node.argument).label),
        options:strs(doc(node.argument).options).map(v => [v,v] as [string,string]),required:true,
        initial:doc(settings.arguments)[str(node.id)] ?? doc(node.argument).default_option
    }))});
    const tests = nodes.filter(node => node.kind === "test");
    const catalog = tests.length ? rows((await s.runtime.get(["test","catalog"])).tests) : [];
    const testFields: {index:number;definition?:Doc;fields:Field[]}[] = [];
    for (const [i,node] of tests.entries()) {
        const definition = catalog.find(d => d.name === node.test);
        const initial = {...doc(node.parameters),...doc(doc(settings.test_parameters)[str(node.id)])};
        const fields: Field[] = definition ? parameterFields(definition).map(f => ({...f,name:"t"+i+"_"+f.name,
            initial:initial[f.label] ?? f.initial})) : [{name:"params"+i,label:"参数对象",initial:JSON.stringify(initial),lines:4}];
        if (fields.length) groups.push({title:str(node.label) + " · " + str(node.test),fields});
        testFields.push({index:i,definition,fields});
    }
    if (!groups.length) return previewTask(s,t,{settings});
    form(s,"核对本次路径和参数",taskName(t) + "。文件通道与 Shell 的可见目录可能不同。请核对命令中写明的其他路径。",
        groups,"预览实际步骤",async input => {
            const output: Doc = {...settings}, pathsByStep: Record<string,Doc> = Object.create(null);
            const selectedArgs: Doc = Object.create(null), selectedTests: Doc = Object.create(null);
            for (const [i,row] of paths.entries()) {
                if (row.linked_to) continue;
                const key = required(row.step_id,"步骤编号");
                const field = required(row.field,"路径字段");
                (pathsByStep[key] ??= Object.create(null))[field] = await s.workflowPath(rolesOf(t),row.role,field,
                    required(input["path"+i],"执行路径"));
            }
            for (const [i,node] of args.entries()) selectedArgs[str(node.id)] = input["arg"+i];
            for (const {index,definition,fields} of testFields) {
                const values = Object.fromEntries(fields.map((f,k) => ["v"+k,str(input[f.name])]));
                selectedTests[str(tests[index]?.id)] = definition ? parameterValues(definition,values) :
                    parseObject(str(input["params"+index]),"测试参数");
            }
            output.paths = pathsByStep;
            output.arguments = selectedArgs;
            output.test_parameters = selectedTests;
            await previewTask(s,t,{settings:output});
            return true;
        });
}

export async function previewTask(s: Scope, t: Doc, selected: Selection = {}): Promise<void> {
    const {flags,input} = params(selected);
    const args = [...taskArgs(t),...flags];
    const preview = await s.runtime.get(["workflow","preflight",...args],{input,timeout:60000});
    const token = required(preview.review_token,"运行核对标识");
    if (preview.id !== t.id || preview.revision !== t.revision || !/^[a-f0-9]{64}$/.test(token))
        throw new Failure("workflow_conflict","核对标识与任务不符。请重新预览。");
    const roles = rolesOf(t), settings = doc(preview.run_settings), bindings = doc(settings.bindings);
    const plan = rows(preview.steps), definition = doc(t.definition);
    const original = rows(definition.steps);
    if (plan.length !== original.length || plan.some((n,i) => n.id !== original[i]?.id || n.kind !== original[i]?.kind) ||
        strs(definition.requires).some(name => !doc(preview.script_sha256)[name]))
        throw new Failure("incompatible","预览中缺少步骤或依赖脚本的摘要。请核对配套管理器。");
    const steps = plan.map((node,i) => stepRow({...original[i],...node},roles));
    const configurable = Object.keys(doc(settings.paths)).length || original.some(n => n.argument || n.kind === "test");
    const pending = plan.flatMap(n => strs(doc(n.test_preview).blocked_by));
    const risk = plan.filter(n => n.overwrite === true);
    const scopeName = str(selected.environment?.name,selected.settings ? "仅本次设置" : "任务绑定");
    let submitted = false;
    s.pages.show("run-preview:" + randomUUID(),"核对运行 · " + str(t.name),async () => ({
        layout:"preview",icon:"run",title:str(t.name),kicker:s.title + "  /  " + scopeName,status:submitted ? "已提交或待核实" :
            pending.length ? "资源已占用" : "已预检 · 尚未运行",
        summary:[pending.length ? "请先核对占用中的测试 " + pending.join("、") : "",
            risk.length ? "以下步骤允许覆盖同名文件，覆盖后无法自动恢复。 " + risk.map(step => step.label).join("、") : "",
            plan.length && !preview.repeat_of ? "确认后将在以下位置执行，已派发的命令无法自动撤销。" : ""]
            .filter(Boolean).join("\n"),
        facts:[["任务修订",t.revision],...roleFacts(t,bindings,preview.device_display_names)],
        actions:[...(!submitted && !pending.length ? [act("确认运行",async () => {
            if (submitted) return;
            submitted = true;
            const result = await s.write("workflow","运行任务 · " + str(t.name),
                ["workflow","run",...args,"--review-token",token],identifier(t.id),{input,timeout:90000});
            await s.nav.open("taskReport",result);
        },"primary")] : []),
            ...(configurable ? [act("调整路径与参数",() => configure(s,t,settings))] : []),
            ...(roles.length ? [act("换设备或目录",() => chooseRoles(s,t,settings))] : []),
            ...(configurable || selected.settings ? [act("另存为运行环境",() => saveEnvironment(s,t,settings))] : []),
            ...pending.map(id => act("查看占用 " + id.slice(0,8),() => s.nav.open("testReport",{id})))],
        sections:[{title:"实际执行步骤",sequence:true,rows:steps},
            ...(strs(definition.requires).length ? [{title:"依赖脚本 · SHA-256",facts:Object.entries(doc(preview.script_sha256))}] : []),
            evidence(preview,"查看本次位置、命令和测试判据")]
    }));
}

function environmentRows(s: Scope, t: Doc, list: Doc): Row[] {
    return rows(list.environments).map(env => {
        const isDefault = env.id === list.default_environment_id;
        const actions = [act("检查环境",() => reviewEnvironment(s,t,env))];
        if (!env.stale) actions.unshift(act("预览运行",() => previewTask(s,t,{environment:env})));
        if (!env.stale || isDefault) actions.push(act(isDefault ? "清除默认" : "设为默认",() => changeEnvironment(s,t,list,env,"default")));
        actions.push(act("删除环境",() => changeEnvironment(s,t,list,env,"delete"),"danger"));
        return {key:str(env.id),icon:"network",title:str(env.name),meta:"修订 " + str(env.revision),status:env.stale ? "已过期" : isDefault ? "默认" : "已保存",actions};
    });
}

export async function task(s: Scope, data: Doc): Promise<void> {
    if (!data.id) return taskLibrary(s);
    const id = identifier(data.id);
    let savedNote = "";
    if (integer(data.reviewRevision)) {
        // A successful save is final even when the read-only check fails.
        // Show the original task in that case, never resubmit the draft.
        try {
            const stored = await getFlow(s,id);
            if (stored.id === id && stored.revision === data.reviewRevision) {
                await previewTask(s,stored);
                return;
            }
            savedNote = "任务已保存，当前版本已变化。";
        } catch (error) {
            savedNote = "任务已保存，运行位置待核对。" + errorMessage(error);
        }
    }
    s.pages.show("task:" + id,str(data.name,"常用任务"),async () => {
        const [t,env,runs] = await Promise.all([getFlow(s,id),s.runtime.get(["workflow","environment","list",id]),
            s.runtime.get(["workflow","runs","--id",id,"--limit","6"])]);
        if (t.id !== id || env.id !== id || env.revision !== t.revision)
            throw new Failure("workflow_conflict","任务修订与运行环境已变化，请刷新。");
        const roles = rolesOf(t), bindings = doc(t.bindings), definition = doc(t.definition);
        const saved = rows(env.environments).find(r => r.id === env.default_environment_id);
        const incomplete = !saved && roles.some(r => !bindings[str(r.key)]);
        const actions: Action[] = [];
        if (env.default_environment_id && !saved) throw new Failure("workflow_conflict","默认环境已丢失，请重新核对。");
        if (saved?.stale) actions.push(act("检查已过期的环境",() => reviewEnvironment(s,t,saved),"primary"));
        else if (incomplete) actions.push(act("选择设备与目录",() => chooseRoles(s,t),"primary"));
        else if (!saved && data.repeatable && data.revision===t.revision && doc(data.latest_run).id===rows(runs.runs)[0]?.id)
            actions.push(act("再次运行",()=>repeatTask(s,{...t,latest_run:data.latest_run}),"primary"));
        else actions.push(act("核对运行",() => previewTask(s,t,{environment:saved}),"primary"));
        actions.push(act("编辑任务",()=>editTask(s,t),undefined,"edit"));
        if (!incomplete && roles.length) actions.push(act("换设备或路径",() => chooseRoles(s,t)));
        actions.push(act("导出任务",() => exportTask(s,t)));
        const recent: Row[] = rows(runs.runs).map(r => ({title:time(r.created_at),meta:"修订 " + str(r.revision),
            status:label(r.state),sub:str(doc(r.issue).message),actions:[act("查看运行",() => s.nav.open("activity",
                {kind:"workflow",id:r.id}))]}));
        return {layout:"task",caption:str(t.name),title:str(t.name),kicker:s.title + "  /  " + str(t.group_name,"常用任务"),summary:savedNote || str(definition.description),
            status:saved?.stale ? "默认环境已过期" : incomplete ? "尚未绑定" : "修订 " + str(t.revision),
            facts:[["任务编号",id],["运行时使用",saved?.name ?? "任务绑定"],["步骤",rows(definition.steps).length]],actions,
            sections:[{title:"任务步骤",view:"editor",rows:rows(definition.steps).map(step => stepRow(step,roles))},
                {title:"任务绑定",facts:roleFacts(t,bindings,t.device_display_names),note:saved ? "默认环境会覆盖以下绑定，运行前展示实际位置。" : ""},
                ...(rows(env.environments).length ? [{title:"运行环境",rows:environmentRows(s,t,env)}] : []),
                ...(recent.length ? [{title:"最近运行",rows:recent}] : []),
                {title:"任务管理",rows:[{title:"此宿主的任务库",actions:[
                    act("调整分组",() => assignGroup(s,t)),
                    act("请 Agent 修改",() => s.nav.open("consult",{intent:"edit",refs:{id,revision:t.revision}})),act("新建副本",() => editTask(s,{definition:{...definition,name:str(t.name) + " 副本"}})),
                    act("删除任务",() => deleteTask(s,t),"danger")]}]},evidence(t,"查看定义、依赖脚本与绑定")]};
    });
}
