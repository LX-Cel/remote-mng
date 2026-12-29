import {contributedActions} from "./contributions";
import * as vscode from "vscode";
import {randomUUID} from "node:crypto";
import {readFile, stat} from "node:fs/promises";
import {bytes, Doc, doc, Failure, identifier, integer, label, publicData, required, rows, str, time} from "./model";
import {act, ask, choice, confirm, evidence, multi, pick} from "./ui";
import {form} from "./form";
import {Scope, targetLabel} from "./scope";
import {group, reviewChange} from "./devices";
import {cleanup} from "./operations";

function settings(s: Scope, info: Doc): void {
    const current = doc(info.settings);
    form(s,"常规设置",s.runtime.install.home,[{title:"命令与日志",fields:[
        {name:"timeout",label:"默认超时（秒）",type:"number",min:5,max:60,decimal:true,initial:current.default_timeout,required:true},
        {name:"limit",label:"单份本地日志最大字节数",type:"number",min:4096,max:1073741824,
            initial:current.local_log_max_bytes,required:true,help:"可设置 4 KiB 到 1 GiB，裁剪过的输出无法补回。"}
    ]}],"预览设置变更",async v => {
        const ok = await reviewChange(s,"保存常规设置",["settings","patch","--file","-","--revision",
            required(info.revision,"配置修订")],{default_timeout:Number(v.timeout),local_log_max_bytes:Number(v.limit)});
        if (ok) s.pages.refresh();
        return ok;
    });
}

async function saveExport(s: Scope, scope: "config"|"target"): Promise<void> {
    const all = scope === "config";
    const chosen = all ? [] : await multi("导出这些设备",(await s.targets()).map(t => choice(str(t.name),str(t.name),targetLabel(t))));
    if (!chosen || !all && !chosen.length) return;
    const item = all ? "本机配置" : "设备包";
    const uri = await vscode.window.showSaveDialog({title:"导出" + item,filters:{"JSON":["json"]},
        defaultUri:s.root && vscode.Uri.joinPath(s.root.uri,all ? "remote-mng-config.json" : "devices.rmg.json")});
    if (!uri) return;
    const path = s.file(uri);
    if (await confirm("导出" + item + "？",[s.title,...chosen,path,
        "仅保存到"+s.fileHost+"的新文件。内容可包含地址、账号、路径、命令与凭据引用，不含凭据库内的值。请妥善保管。"].join("\n"),
        "保存" + item)) {
        await s.runtime.get([scope,"export",...chosen,"--output",await s.runtime.managerPath(path,"output")]);
        await vscode.window.showInformationMessage(item + "已导出。");
    }
}

async function restore(s: Scope, name?: string): Promise<void> {
    const revision = required((await s.runtime.get(["settings","get"])).revision,"配置修订");
    let input: string | undefined;
    let args: string[], source: string;
    if (name) {
        args = ["config","restore",name];
        source = name;
    } else {
        const path = await s.chooseFile("选择导出的本机配置");
        if (!path) return;
        const info = await stat(path);
        if (!info.isFile() || info.size>2097152) throw new Failure("invalid_file","请选择不超过 2 MiB 的普通 JSON 文件。");
        input = (await readFile(path,"utf8")).replace(/^\uFEFF/,"");
        source = path;
        args = ["config","import","--file","-"];
    }
    args.push("--revision",revision);
    const plan = await s.runtime.get(args,{input});
    if (!plan.dry_run || plan.revision !== revision) throw new Failure("config_conflict","无法确认原配置修订。");
    let applied = false;
    s.pages.show("restore:" + randomUUID(),"预览配置变更",async () => ({
        layout:"preview",icon:"history",title:name ? "从备份恢复配置" : "导入整份配置",kicker:s.title,status:applied ? "已保存" : "等待核对",
        facts:[["来源",source],["目标",s.runtime.install.home],["当前修订",revision]],
        actions:applied || !rows(plan.diff).length ? [] : [act("替换当前配置",async () => {
            if (applied || !await confirm("替换当前配置？",[source,s.runtime.install.home,
                "会替换此宿主下的设备、交互配置和全局设置。原连接可能失效。恢复后仍需逐一核实设备身份、目录与凭据。"].join("\n"),
                "替换当前配置")) return;
            const checked = await s.runtime.get(args,{input});
            if (JSON.stringify(checked.diff) !== JSON.stringify(plan.diff) || checked.revision !== revision)
                throw new Failure("config_conflict","待恢复的内容有变化。");
            await s.runtime.submit([...args,"--apply"],{input});
            applied = true;
            s.nav.refresh();
        },"danger")],sections:[{title:"配置差异",code:JSON.stringify(publicData(plan.diff),null,2)}]
    }));
}

async function deviceImport(s: Scope, source?: string, flags: string[]=[]): Promise<void> {
    const path = source || await s.chooseFile("选择设备包");
    if (!path) return;
    const args = ["target","import",await s.runtime.managerPath(path,"input"),...flags];
    const plan = await s.runtime.get(args);
    const records = rows(plan.rows);
    const planId = identifier(plan.plan_id);
    const id = "vs-" + randomUUID();
    let result: Doc | undefined, attempted = false;
    const available = records.filter(r => r.state === "new");
    const conflicts = records.filter(r => r.state === "conflict");
    s.pages.show("devices-import:" + id,"核对设备包",async () => ({
        layout:"preview",icon:"chip",title:"导入设备",kicker:s.title,status:result ? label(result.state) : attempted ? "请核实导入记录" : available.length + " 台可新增",
        summary:"不会覆盖同名设备。设备包不自动建立连接，导入后需要重新核实主机身份和登录方式。",
        facts:[["来源",path],["同名冲突",conflicts.length],["重复项",integer(doc(plan.counts).duplicate)],["请求编号",id]],
        actions:attempted ? [] : [
            ...(available.length && !conflicts.length ? [act("确认导入",async () => {
                if (attempted || !await confirm("将设备写入本机配置？",[s.title,path,...available.map(r =>
                    str(r.import_name) + " · " + targetLabel({config:r.endpoint}))].join("\n"),"导入所列设备")) return;
                attempted = true;
                result = await s.runtime.submit([...args,"--apply","--plan-id",planId,"--request-id",id]);
                s.nav.refresh();
            },"primary")] : []),
            act("选择跳过或重命名",async () => {
                const row = await pick("选择设备",records.map(r => choice(str(r.name),r,label(r.state))));
                if (!row) return;
                const old = required(row.name,"设备别名");
                const newName = await ask("修改导入名称","留空跳过此设备。",str(row.import_name),undefined,true);
                if (newName === undefined) return;
                const next: string[] = [];
                for (let i=0;i<flags.length;i+=2)
                    if (flags[i+1]?.split("=")[0] !== old) next.push(flags[i]!,flags[i+1]!);
                next.push(...(newName ? ["--rename",old+"="+newName] : ["--skip",old]));
                await deviceImport(s,path,next);
            })],
        sections:[{title:"设备与通道",rows:records.map(r => ({title:str(r.import_name),sub:targetLabel({config:r.endpoint}),
            meta:str(r.group),status:label(r.state)}))},evidence(result ?? plan,"设备包与需重新核对的项目")]
    }));
}

function backups(s: Scope): void {
    s.pages.show("backups","配置与设备包",async () => {
        const r = await s.runtime.get(["config","backups"]);
        return {layout:"settings",icon:"box",title:"配置与设备包",kicker:s.title,summary:s.runtime.install.home,actions:[
            act("导出设备包",() => saveExport(s,"target"),"primary"),act("预览设备包",() => deviceImport(s)),
            act("导出本机配置",() => saveExport(s,"config")),act("预览导入配置",() => restore(s))],
            sections:[{title:"保存过的本机配置",note:rows(r.backups).length ? "" : "此宿主尚无配置备份。",
                rows:rows(r.backups).map(b => ({title:time(b.created_at),sub:str(b.name),meta:bytes(b.bytes),
                    actions:/^[0-9a-f]{16}-[0-9a-f]{8}\.json$/.test(str(b.name)) ?
                        [act("预览恢复",() => restore(s,str(b.name)))] : []}))}]};
    });
}

async function unlock(s: Scope, setup: boolean): Promise<void> {
    const action = setup ? "设置凭据库" : "解锁凭据库";
    const secret = await vscode.window.showInputBox({title:action + " · " + s.title,password:true,ignoreFocusOut:true,
        prompt:"使用此宿主的本机凭据库，输入不会写入设置或命令参数。"});
    if (!secret) return;
    if (setup) {
        const again = await vscode.window.showInputBox({title:"再次输入保护口令",password:true,ignoreFocusOut:true});
        if (again === undefined) return;
        if (again !== secret) throw new Failure("mismatch","两次口令不同。");
    }
    await s.runtime.submit(["vault",setup ? "setup" : "unlock","--stdin"],{input:secret+"\n"});
}

function vault(s: Scope): void {
    s.pages.show("vault","本机凭据",async () => {
        const data = await s.runtime.get(["credential","list"]);
        const info = doc(data.vault), credentials = rows(data.credentials);
        const actions: ActionList = [];
        if (info.requires_passphrase && (info.state === "locked" || !info.configured))
            actions.push(act(info.configured ? "解锁" : "设置凭据库",() => unlock(s,!info.configured)));
        if (info.state === "unlocked" && !info.automatic_unlock) actions.push(act("锁定凭据库",async () => {
            if (await confirm("锁定本机凭据库？","新建连接可能需要重新解锁。","锁定凭据库"))
                await s.runtime.submit(["vault","lock"]);
        }));
        actions.push(act("设置临时凭据",async () => {
            const name = await ask("临时凭据名称","仅在此管理器运行期间有效。已有同名项会被替换。");
            if (!name) return;
            const value = await vscode.window.showInputBox({title:"为 " + name + " 设置临时凭据",password:true,ignoreFocusOut:true});
            if (value && await confirm("设置临时凭据？",s.title + "\n" + name + "\n替换同名临时值，管理器退出后失效。","保存临时凭据"))
                await s.runtime.submit(["credential","set",name,"--stdin"],{input:value+"\n"});
        }));
        return {layout:"settings",icon:"lock",title:"本机凭据",kicker:s.title,status:label(info.state),actions,
            facts:[["系统保护",info.backend],["自动解锁",info.automatic_unlock ? "支持" : "不可用"],["保存数量",info.entry_count]],
            sections:[{title:"凭据引用",note:"只显示引用与使用位置。设备密码可在对应设备页更新。",rows:credentials.map(c => ({
                title:str(c.name),status:c.storage === "memory" ? "管理器退出后失效" : "本机保护",
                sub:rows(c.used_by).map(v => str(v.target) + " · " + str(v.field)).join("，"),
                actions:[act("删除引用",async () => {
                    if (await confirm("永久删除此凭据？",[c.name,...rows(c.used_by).map(v => str(v.target) + " · " + str(v.field)),
                        "受影响的连接将无法用它登录。此操作无法撤销。"].join("\n"),"永久删除此凭据"))
                        await s.runtime.submit(["credential","delete",required(c.reference,"凭据引用"),
                            "--revision",required(data.revision,"凭据修订"),"--confirm"]);
                },"danger")]
            }))}]};
    });
}

type ActionList = ReturnType<typeof act>[];

async function editPreset(s: Scope, kind: "profile"|"template", src?: Doc): Promise<void> {
    const profile = kind === "profile";
    const revision = required(src?.revision ?? (await s.runtime.get(["settings","get"])).revision,"配置修订");
    const c = doc(src?.config);
    const title = profile ? "交互前台" : "操作模板";
    form(s,(src ? "编辑" : "添加") + title,"设置保存在当前宿主。请输入项目核对过的命令，不要写入密码。",[
        {title:"基本设置",fields:[{name:"key",label:"配置标识",required:true,locked:!!src,initial:src?.name},
            {name:"description",label:profile ? "前台名称" : "说明",initial:profile ? c.name : c.description}]},
        profile ? {title:"进入与退出",fields:[
            {name:"enter",label:"进入命令",initial:c.enter,wide:true},
            {name:"prompt",label:"前台提示符模式",initial:c.prompt,required:true,wide:true},
            {name:"exit",label:"退出命令",initial:c.exit},
            {name:"exit_prompt",label:"退出后提示符模式",initial:c.exit_prompt},
            {name:"timeout",label:"超时（秒）",type:"number",min:0.1,max:60,decimal:true,initial:c.timeout ?? 15,required:true}
        ]} : {title:"操作内容",fields:[
            {name:"kind",label:"执行方式",initial:c.kind ?? "exec",options:[["exec","独立执行"],["job","Helper 后台作业"]]},
            {name:"cwd",label:"工作目录",initial:c.cwd},
            {name:"timeout",label:"超时（秒）",when:["kind","exec"],type:"number",min:0.1,max:86400,decimal:true,initial:c.timeout ?? 30},
            {name:"command",label:"执行脚本",initial:c.command,required:true,lines:6}
        ]}
    ],"预览变更",async v => {
        const name = required(v.key,"名称");
        const value: Doc = profile ? {name:v.description,enter:v.enter,prompt:v.prompt,exit:v.exit,
            exit_prompt:v.exit_prompt,timeout:Number(v.timeout)} : {description:v.description,command:v.command,cwd:v.cwd,kind:v.kind};
        if (!profile && v.kind === "exec" && v.timeout) value.timeout = Number(v.timeout);
        else if (!profile && src && c.timeout !== undefined) value.timeout = null;
        const result = await reviewChange(s,"保存" + title,[kind,src ? "patch" : "create",name,"--revision",revision,"--file","-"],value,name);
        if (result) s.pages.refresh();
        return result;
    });
}

async function deletePreset(s: Scope, kind: string, item: Doc): Promise<void> {
    const args = [kind,"delete",required(item.name,"名称"),"--revision",required(item.revision,"配置修订")];
    const plan = await s.runtime.get(args);
    if (!plan.dry_run || plan.revision !== item.revision) throw new Failure("config_conflict","配置已变化。");
    if (await confirm("删除「" + str(item.name) + "」？",s.title +
        "\n此宿主将移除所选配置，依赖它的操作可能无法启动。不会终止当前执行。","删除此配置"))
        await s.runtime.submit([...args,"--apply"]);
}

async function runTemplate(s: Scope, item: Doc): Promise<void> {
    const target = await s.target(undefined,"选择操作模板的执行设备");
    if (!target) return;
    if (target.revision !== item.revision) throw new Failure("config_conflict","设备或模板已变化。");
    const id = "vs-" + randomUUID();
    const args = ["template","run",required(item.name,"模板"),"--target",str(target.name),
        "--revision",required(item.revision,"配置修订"),"--request-id",id];
    const preview = await s.runtime.get(args);
    if (!preview.dry_run || preview.target !== target.name || preview.revision !== item.revision)
        throw new Failure("config_conflict","模板预览与所选设备不符。");
    let submitted = false, receipt: Doc | undefined;
    s.pages.show("template-run:" + id,"预览模板操作",async () => ({
        layout:"preview",icon:"terminal",title:str(item.name),kicker:s.title,status:receipt ? label(receipt.state) : submitted ? "待核实" : "尚未发送",
        facts:[["目标",targetLabel(target)],["方式",preview.method === "job.start" ? "后台作业" : "独立非交互命令"],
            ["目录",preview.cwd],["请求编号",id],["任务编号",receipt?.task_id]],
        actions:!submitted ? [act("确认执行",async () => {
            if (submitted || !await confirm("在 " + str(target.name) + " 上执行？",
                targetLabel(target) + "\n" + str(preview.command) + "\n派发后可能持续运行，已发生的写入不能撤回。","执行此操作")) return;
            submitted = true;
            try { receipt = await s.runtime.submit([...args,"--apply"],{timeout:90000}); }
            finally { s.nav.refresh(); }
        },"primary")] : receipt?.task_id ? [act("查看原任务",() => s.nav.open("trackedTask",{id:receipt?.task_id}))]
            : [act("查询原请求",async () => {
                const response = await s.runtime.get(args);
                if (response.duplicate && response.task_id) receipt = response;
                else throw new Failure("unknown","没有找到原提交的回执，请继续核对。");
            })],
        sections:[{title:"实际命令",code:str(preview.command)},evidence(receipt ?? preview)]
    }));
}

function presets(s: Scope): void {
    s.pages.show("presets","交互前台与操作模板",async () => {
        const [profiles,templates,settings] = await Promise.all([s.runtime.get(["profile","list"]),
            s.runtime.get(["template","list"]),s.runtime.get(["settings","get"])]);
        return {layout:"settings",icon:"terminal",title:"交互前台与操作模板",kicker:s.title,actions:[
            act("添加交互前台",() => editPreset(s,"profile"),"primary"),act("添加操作模板",() => editPreset(s,"template"))],
            sections:[{title:"交互前台",rows:Object.entries(profiles).map(([name,config]) => {
                const item = {name,config,revision:settings.revision};
                return {title:str(doc(config).name,name),meta:name,sub:str(doc(config).enter),
                    actions:[act("使用前台新建终端",() => s.nav.open("connect",{profile:name,revision:settings.revision})),
                        act("编辑前台",() => editPreset(s,"profile",item)),act("删除前台",() => deletePreset(s,"profile",item),"danger")]};
            })},{title:"操作模板",rows:rows(templates.templates).map(t => {
                const item = {...t,revision:templates.revision};
                return {title:str(t.name),status:label(doc(t.config).kind),sub:str(doc(t.config).description),
                    actions:[act("预览操作",() => runTemplate(s,item)),act("编辑模板",() => editPreset(s,"template",item)),
                        act("删除模板",() => deletePreset(s,"template",item),"danger")]};
            })}]};
    });
}

export function manage(s: Scope): void {
    s.pages.show("manage","管理安装与设置",async () => {
        const [info,status] = await Promise.all([s.runtime.get(["settings","get"]),s.runtime.get(["server","status"])]);
        const i = s.runtime.install;
        const extra = [...await contributedActions(s,"workspace.actions",{}),
                       ...await contributedActions(s,"device.adapters",{})];
        const open = (name: string) => () => s.nav.open(name);
        return {layout:"settings",icon:"settings",title:"管理安装与设置",kicker:s.title,status:status.running ? "管理器运行中" : "管理器未运行",
            facts:[["账户",i.host.account],["管理器版本",status.version],["安装目录",i.root],["状态目录",i.home],
                ["当前工程",s.root?.uri.fsPath || "独立设备管理"],["WSL 工程",i.bridge && s.root ? s.project() : ""],["进程",status.pid]],
            actions:[act("常规设置",() => settings(s,info),"primary"),act("切换工程或安装",open("environment")),
                act("选择管理器",open("connection")),
                act("诊断本机环境",async () => {
                    const result = await s.runtime.get(["doctor"],{timeout:60000});
                    s.pages.show("doctor:" + randomUUID(),"环境诊断",async () => ({icon:"network",title:"本机环境",kicker:s.title,
                        status:label(result.state),sections:[evidence(result,"诊断结果")]}));
                })],
            sections:[
                ...(extra.length ? [{title:"可用操作",rows:extra.map(a=>({title:a.label,actions:[a]}))}] : []),
                {title:"工作配置",view:"services",rows:[
                    {title:"设备与凭据",icon:"lock",actions:[act("本机凭据",()=>vault(s),"quiet"),act("管理设备分组",()=>group(s))]},
                    {title:"配置与设备包",icon:"box",actions:[act("备份、导入与恢复",()=>backups(s),"quiet")]},
                    {title:"任务与测试",icon:"tasks",actions:[act("任务与环境",open("taskLibrary"),"quiet"),act("测试与队列",open("testLibrary"))]},
                    {title:"交互前台与操作模板",icon:"terminal",actions:[act("管理模板",()=>presets(s),"quiet")]}]},
                {title:"Agent",view:"services",rows:[
                    {title:"本机 Agent",icon:"agent",actions:[act("管理本机 Agent",open("agents"),"quiet")]},
                    {title:"Skill 与 MCP",icon:"link",actions:[act("检查接入",open("integrations"),"quiet")]}]},
                {title:"维护",rows:[
                    {title:"程序版本",icon:"tool",meta:str(status.version),actions:[act("更新与回退",open("maintenance"),"quiet")]},
                    {title:"查看清理范围",icon:"history",actions:[act("过期本机日志",()=>cleanup(s,"storage"),"quiet"),
                        act("过期文件暂存",()=>cleanup(s,"file"),"quiet"),act("远端作业日志",open("jobs")),
                        act("任务记录",open("taskBook")),act("测试记录",open("testLibrary"))]}]},evidence(info,"常规设置详情")]};
    });
}
