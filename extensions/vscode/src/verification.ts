import * as path from "node:path";
import {createHash, randomUUID} from "node:crypto";
import {createReadStream} from "node:fs";
import {lstat, realpath} from "node:fs/promises";
import {inside, samePath} from "./runtime";
import * as vscode from "vscode";
import {Doc, doc, Failure, identifier, label, required, rows, str, strs} from "./model";
import {Scope, targetLabel} from "./scope";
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
        str(roles.find(r => r.key === k)?.label,k) + " → " + str(v)).join("  ·  ");
}

export function deployment(suite: Doc): boolean {
    return suite.mode === "deploy" || (!suite.mode && Array.isArray(suite.tests) && !suite.tests.length);
}

async function suiteFor(s: Scope, data: Doc, mode?: string, file?: string): Promise<Doc | undefined> {
    const all = rows((await s.runtime.get(contextArgs(s.project()))).suites);
    if (!all.length) { await createSuite(s); return; }
    if (data.suite && !all.some(row => row.suite === data.suite))
        throw new Failure("suite_changed","原工程方案已经变化，请刷新。");
    const candidates = all.filter(v => (!data.suite || v.suite === data.suite) &&
        (!mode || deployment(v) === (mode === "deploy")) &&
        (mode !== "batch" || rows(v.targets).filter(b => b.ready).length > 1) &&
        (!file || rows(v.targets).some(b => b.ready && acceptsFile(b,file,s.runtime.paths))));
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

export async function createSuite(s: Scope, fromRun?: string): Promise<void> {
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
    await bindProject(s,{suite:name});
}

export async function bindProject(s: Scope, data: Doc): Promise<void> {
    const suite = await suiteFor(s,data);
    if (!suite) return;
    const target = await ask("本机板卡名称","在此工程中区分样机。",str(data.target),
        name => name.length > 80 || name.startsWith("-") ? "请使用 1–80 个可见字符。" : undefined);
    if (!target) return;
    const args = ["project","bind","--project",s.project(),"--suite",required(suite.suite,"方案"),"--target",target];
    const available = (await s.targets()).filter(t => t.binding_state === "available");
    for (const role of rows(suite.roles)) {
        const key = required(role.key,"角色");
        if (role.kind === "workspace") {
            args.push("--binding",key + "=" + s.project());
            continue;
        }
        const name = await pick("为「" + str(role.label,key) + "」选择设备",available.map(t =>
            choice(str(t.name),str(t.name),targetLabel(t))));
        if (!name) return;
        const t = await s.checked({name,reviewed:available.find(a => a.name === name)});
        if (!t) return;
        args.push("--binding",key + "=" + name,"--expected-generation",key + "=" + required(t.target_generation,"设备代次"));
    }
    const preference = await pick("默认目标",[
        choice("保留现有默认目标",false),choice("设为默认目标",true,target)]);
    if (preference === undefined) return;
    if (preference) args.push("--default");
    const plan = await s.runtime.get(args);
    const token = required(plan.review_token,"绑定预览");
    let used = false;
    s.pages.show("bind:" + randomUUID(),"预览绑定 · " + target,async () => ({
        layout:"preview",icon:"link",title:target,kicker:s.title + "  /  " + str(suite.suite),status:used ? "请刷新绑定" : "尚未保存",
        summary:plan.replaces ? "保存后替换此板的本机绑定。旧运行仍保留原设备记录。" : "保存到此账户，不运行任何步骤。",
        facts:[["原绑定",deviceNames({devices:plan.replaces},suite)],["默认目标",preference ? target : plan.previous_default]],
        actions:used ? [act("重新绑定",() => bindProject(s,{suite:suite.suite,target}))] : [
            act("保存设备绑定",async () => {
                if (!await confirm("保存 " + target + " 的设备绑定？",deviceNames(plan,suite) + "\n仅修改本机绑定。","保存绑定")) return;
                used = true;
                await s.runtime.submit([...args,"--review-token",token]);
                s.nav.refresh();
                await vscode.window.showInformationMessage("已保存 " + target + " 的设备绑定。");
            },"primary")],
        sections:[...planSections(plan),evidence(plan)]
    }));
}

export async function verify(s: Scope, mode: "batch" | "deploy" | "verify", data: Doc, uri?: vscode.Uri): Promise<void> {
    const selected = uri ? s.file(uri,true) : "";
    if (selected && (!(await lstat(selected)).isFile() || !samePath(selected,await realpath(selected))))
        throw new Failure("unsafe_path","请选择工程目录中的普通文件，不能通过链接替换输入包。");
    const input = selected ? await s.runtime.managerPath(selected,"input") : "";
    const suite = await suiteFor(s,data,mode,input);
    if (!suite) return;
    const boards = rows(suite.targets);
    const ready = boards.filter(b => b.ready === true && (!input || acceptsFile(b,input,s.runtime.paths)));
    if (data.workflow_id && !boards.some(v => v.target === data.target && v.workflow_id === data.workflow_id))
        throw new Failure("target_binding_changed","原板卡绑定已替换。请从当前板卡列表重新选择。");
    const batch = mode === "batch";
    const deploy = mode === "deploy";
    const batchArgs = ["verify","batch"];
    if (!ready.length || (data.target && !ready.some(b => b.target === data.target))) {
        if (await confirm("需要核对本机绑定",str(suite.suite) + " 暂无匹配且可用的板卡。","核对绑定"))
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
        p.target !== names[i] || p.recipe_sha256 !== suite.sha256 || (selected && !Object.values(doc(p.artifacts)).includes(digest)))) {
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
