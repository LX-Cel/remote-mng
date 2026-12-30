import * as path from "node:path";
import {createHash, randomUUID} from "node:crypto";
import {createReadStream} from "node:fs";
import {lstat, realpath} from "node:fs/promises";
import {inside, samePath} from "./runtime";
import * as vscode from "vscode";
import {Doc, doc, Failure, identifier, label, required, rows, str, strs} from "./model";
import {roleDevices, Scope, targetLabel} from "./scope";
import {Field, form} from "./form";
import {act, ask, choice, confirm, evidence, Facts, multi, Page, pick, Section} from "./ui";

export async function fileHash(file: string): Promise<string> {
    const digest = createHash("sha256");
    for await (const part of createReadStream(file)) digest.update(part);
    return digest.digest("hex");
}

export function planSections(plan: Doc, prefix = ""): Section[] {
    const steps = rows(plan.steps);
    const facts: Facts = [
        ["方案",plan.suite],["目标",plan.target],["修订",plan.revision],["规则 SHA-256",plan.recipe_sha256],
        ["测试端点",strs(plan.test_endpoints).join(" · ")],
        ...Object.entries(doc(plan.devices)).map(([k,v]): [string,unknown] => [k,v]),
        ...Object.entries(doc(plan.scripts)).map(([k,v]): [string,unknown] => ["脚本 " + k,v]),
        ...Object.entries(doc(plan.artifacts)).map(([k,v]): [string,unknown] => ["输入包 " + k,v])
    ];
    return [{title:prefix + "执行范围",facts}, {
        title:prefix + "步骤 · " + steps.length, sequence:true, rows:steps.map(step => {
            const test = doc(step.test_preview);
            const source = str(step.source_location) || str(step.from_role);
            const destination = str(step.location) || str(step.role);
            return {
                key:str(step.id),title:str(step.label) || str(step.id),status:label(step.kind),meta:[source,destination].filter(Boolean).join(" → "),
                code: str(step.action ?? step.command ?? test.command_preview),
                facts:[["来源",step.source],["产物",step.produces],["写入目录",step.destination_dir],
                    ["写入路径",step.destination],["工作目录",step.cwd],["执行方式",step.command_mode],
                    ["同名处理",step.kind === "transfer" ? step.overwrite ? "允许覆盖原文件" : "遇冲突停止并核对" : ""],
                    ["预期版本来自",step.verify_version_from],["TI 项目",test.test],["测试资源",strs(test.resources).join(" · ")],
                    ["参数",test.parameters ? JSON.stringify(test.parameters) : ""]]
            };
        })
    }];
}

export function contextArgs(root: string, suite?: string): string[] {
    return ["project","context","--project",root,...(suite ? ["--suite",suite] : [])];
}
/** A recipe shares its workflow id across bindings. An old alias alone cannot identify a replacement board. */
export function matchBoard(result: Doc, suite: Doc, board: Doc, targets: Doc[]): boolean {
    const v = doc(result.verification);
    const roles = Object.entries(doc(board.devices)), nodes = rows(result.nodes).filter(n=>n.target);
    if (v.source !== "project" || v.suite !== suite.suite || v.target !== board.target ||
        v.recipe_sha256 !== suite.sha256 || result.workflow_id !== board.workflow_id ||
        !roles.length || nodes.length!==roles.length) return false;
    return roles.every(([role,name])=>{
        const actual = targets.find(t=>t.name===name);
        const recorded = nodes.find(n=>n.key===role && n.target===name);
        return actual?.target_generation && actual.target_config_fingerprint && doc(result.devices)[role]===name &&
            actual.target_generation===recorded?.target_generation &&
            actual.target_config_fingerprint===recorded?.target_config_fingerprint;
    });
}
export function deviceNames(board: Doc, suite: Doc): string {
    const roles = rows(suite.roles);
    return Object.entries(doc(board.devices)).map(([k,v]) =>
        str(roles.find(r => r.key === k)?.label,k) + " → " + str(doc(board.device_display_names)[k],str(v))).join("  ·  ");
}

export function deployment(suite: Doc): boolean {
    return suite.mode === "deploy" || (!suite.mode && Array.isArray(suite.tests) && !suite.tests.length);
}

// Project board names are independent of the device from which the user opened the page.
export function checkBoardDevice(board: Doc, source: unknown, binding?: unknown): void {
    if (binding && board.ready && binding!==board.binding_id)
        throw new Failure("target_binding_changed","板卡绑定已更新，请从当前板卡列表重新选择。");
    const device = doc(source);
    if (!device.name || !board.ready) return;
    if (!device.target_generation || !Object.entries(doc(board.devices)).some(([role,name]) =>
        name===device.name && doc(board.binding_generations)[role]===device.target_generation))
        throw new Failure("target_binding_changed","绑定对应的设备已更换，请重新选择设备。");
}

/** A board name and a workflow revision can both survive a rebind. */
function sameDevices(expected: Doc, actual: Doc): boolean {
    const keys = Object.keys(doc(expected.devices));
    if (!keys.length) return false;
    return ["devices","binding_generations"].every(field=>{
        const before=doc(expected[field]), after=doc(actual[field]);
        return Object.keys(before).length===keys.length && Object.keys(after).length===keys.length &&
            keys.every(key=>!!str(before[key]) && before[key]===after[key]);
    });
}

function sameBinding(expected: Doc | undefined, actual: Doc): boolean {
    return !!expected && !!str(expected.binding_id) && expected.binding_id===actual.binding_id &&
        sameDevices(expected,actual);
}

function compatibleRoles(suite: Doc, device: Doc): string[] {
    return rows(suite.roles).filter(r=>r.kind==="device").map(r=>str(r.key))
        .filter(key=>roleDevices([device],suite,key).length);
}

async function suiteFor(s: Scope, data: Doc, options: {mode?: string; file?: string; source?: Doc}): Promise<Doc | undefined> {
    const {mode,file,source} = options;
    const all = rows((await s.runtime.get(contextArgs(s.project()))).suites);
    if (!all.length) { await createSuite(s,undefined,data.fromDevice); return; }
    if (data.suite && !all.some(row => row.suite === data.suite))
        throw new Failure("suite_changed","原工程方案已经变化，请刷新。");
    const candidates = all.filter(v => (!data.suite || v.suite === data.suite) &&
        (!source || compatibleRoles(v,source).length) &&
        (!mode || deployment(v) === (mode === "deploy")) &&
        (mode !== "batch" || rows(v.targets).filter(b => b.ready).length > 1) &&
        (!file || rows(v.targets).some(b => b.ready && acceptsFile(b,file,s.runtime.paths))));
    if (!candidates.length && source) {
        s.pages.show("incompatible:" + randomUUID(),"项目验证",async()=>({
            title:str(source.display_name,str(source.name))+" 不适用于当前方案",icon:"link",kicker:s.title,
            summary:"这台设备不具备方案所需的通道或操作权限。",
            actions:[act("查看该设备",()=>s.nav.open("device",{name:source.name,reviewed:source}),"primary")],sections:[]
        }));
        return;
    }
    if (!candidates.length) {
        const detail = file ? "当前方案没有可替换的同名工程输入包。请核对包名、绑定目录和加载步骤。" :
            mode === "batch" ? "请先在同一含 TI 的方案中绑定至少两块就绪板卡。" :
            mode === "deploy" ? "只部署需要单独的传包、加载和回读方案，不能跳过验证方案中的 TI。" :
            "请选择包含交互测试的方案。只需部署时，请使用「只部署并回读版本」。";
        throw new Failure("suite_required",detail);
    }
    return candidates.length === 1 ? candidates[0] : pick(mode === "deploy" ? "选择部署方案" : "选择项目方案",
        candidates.map(v => choice(str(v.suite),v,str(v.name),deployment(v) ? "只部署并回读版本" : strs(v.tests).join(" · "))));
}

function acceptsFile(board: Doc, file: string, paths: typeof path.posix): boolean {
    const a = doc(board.artifact);
    return typeof a.workspace === "string" && paths.isAbsolute(a.workspace) && inside(a.workspace,file,paths) &&
        paths.basename(file) === a.name;
}

export async function createSuite(s: Scope, fromRun?: string, fromDevice?: unknown): Promise<void> {
    const root = s.project();
    let args: string[];
    if (fromRun) args = ["verify","learn",identifier(fromRun)];
    else {
        const source = await pick("创建可共享的项目方案",[
            choice("从常用任务创建","workflow"),choice("从工作流 JSON 创建","file")]);
        if (!source) return;
        args = ["project","init"];
        if (source === "workflow") {
            const flows = rows((await s.runtime.get(["workflow","list","--limit","100"])).workflows);
            const id = await pick("选择任务",flows.map(f => choice(str(f.name),str(f.id),str(f.id))));
            if (!id) return;
            args.push("--workflow",id);
        } else {
            const file = await s.chooseFile("选择工作流 JSON");
            if (!file) return;
            args.push("--file",await s.runtime.managerPath(file,"input"));
        }
    }
    const name = await ask("方案名称","1–64 位英文字母、数字、短横线或下划线。","smoke",
        v => /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(v) ? undefined : "请核对格式。");
    if (!name || !await confirm("在工程内创建 " + name + "？",
        root + "\n将写入可版本管理的验证规则。设备绑定单独保存在本机，已有同名方案不会被覆盖。","创建验证方案")) return;
    await s.runtime.submit([...args,"--project",root,"--suite",name]);
    s.nav.refresh();
    await bindProject(s,{suite:name,fromDevice});
}

interface BoardRole {
    key: string;
    label: string;
    actions: string[];
    candidates: Doc[];
    initial: string;
}

function suggestedTarget(roles: BoardRole[], names: string[], existing: Doc[]): string {
    const loader = roles.findIndex(role => role.actions.includes("upload"));
    const alias = names[loader] || names[0] || "board";
    let value = alias;
    for (let index=2; existing.some(b => b.target === value); index++) {
        const suffix = "-" + index;
        value = alias.slice(0,80-suffix.length) + suffix;
    }
    return value;
}

async function reviewBinding(s: Scope, suite: Doc, roles: BoardRole[], names: string[], target: string,
    preference: boolean, edit: () => void, fromDevice?: unknown): Promise<boolean> {
    if (Array.from(target).length>80 || target.startsWith("-"))
        throw new Failure("invalid_field","请使用 1–80 个可见字符，不能以短横线开头。",{field:"target"});
    const suiteName = required(suite.suite,"方案");
    const args = ["project","bind","--project",s.project(),"--suite",suiteName,"--target",target];
    const titles: Doc = Object.create(null);
    const devices: Doc = Object.create(null), generations: Doc = Object.create(null);
    for (const [index,role] of roles.entries()) {
        const name = required(names[index],role.label);
        const reviewed = role.candidates.find(t => t.name === name);
        if (!reviewed) throw new Failure("target_binding_changed","设备已变化，请重新选择。");
        const item = await s.checked({name,reviewed});
        if (!item) return false;
        devices[role.key] = name;
        generations[role.key] = item.target_generation;
        if (item.display_name) titles[role.key] = item.display_name;
        args.push("--binding",role.key+"="+name,"--expected-generation",role.key+"="+required(item.target_generation,"设备代次"));
    }
    if (preference) args.push("--default");
    const plan = await s.runtime.get(args);
    const token = required(plan.review_token,"绑定预览");
    if (target !== plan.target || suiteName !== plan.suite ||
        !str(plan.binding_id) || !sameDevices({devices,binding_generations:generations},plan))
        throw new Failure("target_binding_changed","预览中的设备与所选设备不一致，请重新核对。");
    const replacement = !!plan.replaces;
    const mapped = deviceNames({...plan,device_display_names:titles},suite);
    let status = "尚未保存";
    const inspect = async () => {
        const context = await s.runtime.get(contextArgs(s.project(),suiteName));
        const board = rows(rows(context.suites)[0]?.targets).find(b=>b.target===target);
        if (board?.workflow_id) {
            if (!sameBinding(plan,board))
                throw new Failure("target_binding_changed","当前绑定与保存时不同，请重新核对。");
            return s.nav.open("boardHome",{suite:suiteName,target,workflow_id:board.workflow_id,binding_id:plan.binding_id,fromDevice});
        }
        status = "尚未找到绑定";
        s.pages.refresh();
    };
    s.pages.show("bind:" + randomUUID(),"绑定 · " + target,async () => ({
        layout:"preview",icon:"link",title:target,kicker:s.title + "  /  " + suiteName,status,
        summary:status==="已保存" ? "已保存本机绑定，未执行上板任务。" :
            replacement ? "保存后替换此板的本机绑定，旧运行保留原设备记录。不会启动任务。" :
                "仅保存到当前账户，不会启动任务。",
        facts:[["设备",mapped],["原绑定",replacement ? deviceNames({devices:plan.replaces},suite) : ""],
            ["默认目标",preference ? target : plan.previous_default]],
        actions:status==="已保存" || status==="待核实" ? [act("查看本机绑定",inspect)] :
            status!=="尚未保存" ? [act("重新核对",() => bindProject(s,{suite:suiteName,target,fromDevice}))] : [
            act(replacement ? "替换本机绑定" : "保存绑定",async () => {
                if (status!=="尚未保存") return;
                status = "待核实";
                try {
                    const result = await s.runtime.submit([...args,"--review-token",token]);
                    if (result.state!=="bound" || result.suite!==suiteName || result.target!==target || !sameBinding(plan,result))
                        throw new Failure("invalid_response","请核对本机绑定记录。");
                    status = "已保存";
                } finally { s.nav.refresh(); s.pages.refresh(); }
            },"primary"),
            act("调整绑定",() => {
                if (status!=="尚未保存") return;
                status = "正在调整";
                edit();
                s.pages.refresh();
            })],
        sections:[...planSections(plan),evidence(plan)]
    }));
    return true;
}

export async function bindProject(s: Scope, data: Doc): Promise<void> {
    const origin = doc(data.fromDevice);
    const targets = await s.targets();
    const source = origin.name && origin.target_generation && origin.target_config_fingerprint ?
        targets.find(t => t.name===origin.name && t.binding_state==="available" &&
            t.target_generation===origin.target_generation && t.target_config_fingerprint===origin.target_config_fingerprint) : undefined;
    if (origin.name && !source) throw new Failure("target_binding_changed","连接设置或设备已更换，请从设备列表重新选择。");
    const suite = await suiteFor(s,data,{source});
    if (!suite) return;
    const preferredRoles = source ? compatibleRoles(suite,source) : [];
    const existing = rows(suite.targets);
    const current = existing.find(t => t.target===data.target);
    if (data.workflow_id && current?.workflow_id !== data.workflow_id)
        throw new Failure("target_binding_changed","原板卡绑定已变化，请从当前板卡列表重新选择。");
    if (current) checkBoardDevice(current,source,data.binding_id);
    if (current?.reason === "board_busy" && current.run_id)
        return s.nav.open("boardReport",{id:current.run_id});
    const roles = rows(suite.roles).filter(r => r.kind==="device").map(r => {
        const key = required(r.key,"角色");
        const actions = strs(doc(suite.role_actions)[key]);
        const candidates = roleDevices(targets,suite,key);
        const saved = str(doc(current?.devices)[key]), generation = str(doc(current?.binding_generations)[key]);
        const previous = current?.ready && generation && candidates.some(t => t.name===saved && t.target_generation===generation);
        const selected = preferredRoles.length===1 && preferredRoles[0]===key && actions.length && source;
        const initial = data.target ? (previous ? saved : "") :
            selected ? str(selected.name) : candidates.length===1 && actions.length ? str(candidates[0]?.name) : "";
        return {key,label:str(r.label,key),actions,candidates,initial};
    });
    const missing = roles.find(r => !r.candidates.length);
    if (missing) {
        const tests = missing.actions.includes("test");
        s.pages.show("missing:" + randomUUID(),"补齐设备",async()=>({
            title:"「"+missing.label+"」暂无可用设备",icon:"link",kicker:s.title,
            summary:tests ? "请核对方案指定的测试与允许的设备。" : "请核对设备可用的连接和操作权限。",
            actions:[act(tests ? "查看交互测试" : "添加设备",()=>s.nav.open(tests?"testLibrary":"addTarget",{}),"primary"),
                act("重新读取设备",()=>bindProject(s,data))],sections:[]
        }));
        return;
    }
    const review = async (names: string[], value: string, preferred: boolean) => {
        if (source && !names.includes(str(source.name)))
            throw new Failure("invalid_field","请为所选设备「"+str(source.display_name,str(source.name))+"」指定一个角色。",
                {field:"role"+roles.findIndex(r=>preferredRoles.includes(r.key))});
        const name = value.trim() || suggestedTarget(roles,names,existing);
        return reviewBinding(s,suite,roles,names,name,preferred,()=>edit(names,name,preferred),data.fromDevice);
    };
    function edit(names: string[], value: string, preferred: boolean) {
        const fields: Field[] = roles.map((role,index) => ({
            name:"role"+index,label:role.label,initial:names[index],required:true,wide:true,
            options:[["","请选择设备"],...role.candidates.map(t =>
                [str(t.name),str(t.display_name,str(t.name))+" · "+targetLabel(t)] as [string,string])]
        }));
        fields.push({name:"target",label:"本机板卡名称（可选）",initial:value,hint:"默认按设备标识命名"});
        if (!current?.default) fields.push({name:"preferred",type:"checkbox",label:"设为默认板卡",initial:preferred ? "yes" : ""});
        form(s,"绑定设备",s.project(),[{title:"验证方案 · "+str(suite?.suite),fields}],"预览绑定",
            v=>review(roles.map((_,i)=>str(v["role"+i])),str(v.target),v.preferred==="yes"));
    }
    const names = roles.map(role=>role.initial);
    if (roles.length && names.every(Boolean) && !data.target && (!source || names.includes(str(source.name)))) {
        await review(names,"",false);
    } else edit(names,str(data.target),false);
}

export async function verify(s: Scope, mode: "batch" | "deploy" | "verify", data: Doc, uri?: vscode.Uri): Promise<void> {
    const selected = uri ? s.file(uri,true) : "";
    if (selected && (!(await lstat(selected)).isFile() || !samePath(selected,await realpath(selected))))
        throw new Failure("unsafe_path","请选择工程目录中的普通文件，不能通过链接替换输入包。");
    const input = selected ? await s.runtime.managerPath(selected,"input") : "";
    if (data.fromDevice && !await s.checked(doc(data.fromDevice))) return;
    const suite = await suiteFor(s,data,{mode,file:input});
    if (!suite) return;
    const boards = rows(suite.targets);
    const ready = boards.filter(b => b.ready === true && (!input || acceptsFile(b,input,s.runtime.paths)));
    if (data.workflow_id && !boards.some(v => v.target === data.target && v.workflow_id === data.workflow_id))
        throw new Failure("target_binding_changed","原板卡绑定已替换。请从当前板卡列表重新选择。");
    const selectedBoard = boards.find(b=>b.target===data.target);
    if (selectedBoard) checkBoardDevice(selectedBoard,data.fromDevice,data.binding_id);
    const batch = mode === "batch";
    const deploy = mode === "deploy";
    const batchArgs = ["verify","batch"];
    if (!ready.length || (data.target && !ready.some(b => b.target === data.target))) {
        const pending = boards.filter(b => b.reason==="board_busy" && (!data.target || b.target===data.target));
        if (pending.length) {
            const run = pending[0]?.run_id;
            return pending.length===1 && run ? s.nav.open("boardReport",{id:run}) : s.nav.open("history",{});
        }
        await bindProject(s,{...data,suite:suite.suite});
        return;
    }
    const choices = ready.map(b => choice(str(b.target),str(b.target),b.default ? "默认" : undefined,deviceNames(b,suite)));
    let names: string[];
    if (batch) {
        const chosen = await multi("选择同一方案的 2–32 块板",choices,"按预览中显示的顺序运行。");
        if (!chosen) return;
        if (chosen.length < 2 || chosen.length > 32) throw new Failure("targets","多板验证需要 2–32 个不同的目标。");
        names = chosen;
    } else {
        const picked = str(data.target) || (choices.length === 1 ? choices[0]?.value : await pick("选择板卡",choices));
        if (!picked) return;
        names = [picked];
    }
    const reviewed = names.map(name=>ready.find(board=>board.target===name));
    if (!batch && reviewed[0]) checkBoardDevice(reviewed[0],data.fromDevice,data.binding_id);
    const title = names.join(" → ");
    const suiteName = required(suite.suite,"方案");
    const params = ["--project",s.project(),"--suite",suiteName,...names.flatMap(name => ["--target",name])];
    if (selected) {
        const board = ready.find(b => b.target === names[0]);
        const folder = required(doc(board?.artifact).workspace,"输入包绑定目录");
        params.push("--artifact",s.runtime.paths.relative(folder,input).split(s.runtime.paths.sep).join("/"));
    }
    const review = batch ? [...batchArgs,...params,"--preview"] :
        ["verify","preflight",...params,...(deploy ? ["--deploy"] : [])];
    const plan = await s.runtime.get(review,{timeout:120000});
    const token = required(plan.review_token,"预检确认标识");
    const previews = batch ? rows(plan.boards) : [plan];
    const digest = selected ? await fileHash(selected) : "";
    if (previews.length !== names.length || previews.some((p,i) => p.state !== "ready" || p.suite !== suiteName ||
        p.target !== names[i] || p.workflow_id!==reviewed[i]?.workflow_id || !sameBinding(reviewed[i],p) ||
        p.recipe_sha256 !== suite.sha256 || (selected && !Object.values(doc(p.artifacts)).includes(digest)))) {
        throw new Failure("plan_changed","预检的板卡、项目规则或输入包与所选对象不同，请重新核对。");
    }
    const action = batch ? "按顺序验证 " + names.length + " 块板" : "在 "+title+(deploy ? " 上部署并回读版本" : " 上加载并验证");
    const consequence = deploy ? "只执行部署与回读，不运行 TI。" : "按项目规则执行，可能覆盖文件、加载版本并运行 TI。";
    const dispatch = batch ? batchArgs : deploy ? ["deploy"] : ["verify","run"];
    let used = false;
    s.pages.show("preview:" + randomUUID(),"预检 · " + title,async (): Promise<Page> => ({
        layout:"preview",icon:batch ? "layers" : deploy ? "box" : "flask",title,kicker:s.title + "  /  " + suiteName,status:used ? "预览已使用" : "预检就绪",
        summary:consequence,facts:[["工程",s.project()],["本次输入包",selected],["WSL 输入包",input !== selected ? input : ""],["SHA-256",digest]],
        actions:[...(!used ? [act(action,async () => {
            if (!await confirm(action + "？",s.title + "\n" + title + "\n" + consequence +
                " 已派发的操作无法通过关闭窗口撤回。",action)) return;
            used = true;
            const receipt = await s.write(batch ? "batch" : "board",suiteName + " · " + title,
                [...dispatch,...params,"--review-token",token,"--wait","0"],names[0],{timeout:120000});
            s.active();
            if (!batch) s.nav.followBoard?.(s,receipt);
            await s.nav.open(batch ? "batchReport" : "boardReport",receipt);
        },"primary")] : []),act("重新预检",() => verify(s,mode,{...data,suite:suiteName},uri))],
        sections:[...previews.flatMap(p => planSections(p,batch ? str(p.target) + " · " : "")),evidence(plan)]
    }));
}
