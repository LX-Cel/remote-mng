import {actionTitles, contributedActions, contributions} from "./contributions";
import * as vscode from "vscode";
import {randomUUID} from "node:crypto";
import {bytes, display, Doc, doc, Failure, identifier, label, owner, required, rows, str, strs, time} from "./model";
import {act, ask, choice, confirm, evidence, guard, pick, Section} from "./ui";
import {differences, form} from "./form";
import {binding, Scope, targetLabel} from "./scope";
import {deviceBar} from "./navigation";
import {settle} from "./reports";
import {openAnother} from "./terminal";
import {fileRoute, updatePassword, verifyKey} from "./identity";

export async function reviewChange(s: Scope, title: string, args: string[], data: Doc, info = ""): Promise<boolean> {
    const input = JSON.stringify(data);
    const plan = await s.runtime.get(args,{input});
    if (plan.dry_run !== true || !plan.revision) throw new Failure("preview_missing","管理器没有提供有效的变更预览。");
    const detail = differences(plan);
    if (!detail) { await vscode.window.showInformationMessage("没有需要保存的修改。"); return false; }
    if (!await confirm(title + "？",[s.title,info,detail].filter(Boolean).join("\n"),"保存变更")) return false;
    const flags = args.includes("--revision") ? [] : ["--revision",required(plan.revision,"配置修订")];
    s.active();
    await s.runtime.submit([...args,...flags,"--apply"],{input});
    s.nav.refresh();
    return true;
}

export async function enrollTarget(s: Scope, connection: string): Promise<void> {
    s.active();
    if (/[\0\r\n]/.test(connection)) throw new Failure("invalid_target","请填写一行连接地址。");
    const saved = await s.runtime.submit(["target","enroll","--stdin"],{input:connection.trim()+"\n"});
    const name = required(saved.name,"设备");
    binding(saved);
    s.active();
    s.nav.refresh();
    await s.nav.open("device",{name,reviewed:saved});
}

export function addTarget(s: Scope): void {
    form(s,"添加设备","",[{title:"连接",fields:[
        {name:"connection",label:"设备地址、别名或连接命令",wide:true,required:true,hint:"ssh dev@board 或 telnet board 23"}
    ]}],"添加设备",async v => {
        await enrollTarget(s,required(v.connection,"地址"));
        return true;
    },{label:"设置登录和端口",open:async v => {
        const input = str(v.connection).trim();
        const parsed = input ? await s.runtime.get(["target","ssh-preview","--stdin"],{input:input+"\n"}) : undefined;
        s.active();
        await editTarget(s,undefined,parsed?.config, str(parsed?.name));
    }});
}

function missingReceipt(error:unknown):boolean {
    return error instanceof Failure && ["timeout","invalid_response","output_limit","manager_unreachable"].includes(error.code);
}

export async function renameTarget(s: Scope, t: Doc, value?: string): Promise<void> {
    const name = required(t.name,"设备"), generation = required(t.target_generation,"设备代次");
    let title = str(t.display_name,name), draft = title, prompt = targetLabel(t);
    let saved: Doc, next: string;
    for (;;) {
        const selected = (value ?? await ask("重命名设备",prompt,draft,
            v=>[...v.trim()].length > 80 ? "名称不能超过 80 个字符。" : undefined))?.trim();
        if (!selected || selected === title) return;
        s.active();
        next = selected;
        try {
            saved = await s.runtime.submit(["target","rename","--expected-generation",generation,
                "--expected-name="+title,"--",name,next]);
        } catch (error) {
            if (error instanceof Failure && error.code==="display_name_changed" &&
                error.details.name===name && error.details.target_generation===generation) {
                s.nav.refresh();
                s.pages?.refresh(deviceKey(t));
                if (value!==undefined) {
                    vscode.window.setStatusBarMessage("设备已再次改名，保留最新名称。",4000);
                    return;
                }
                title = required(error.details.current_display_name,"当前名称");
                prompt = "当前名称已改为「"+title+"」。按回车保存你的输入，按 Esc 取消。";
                draft = next;
                continue;
            }
            if (!missingReceipt(error)) throw error;
            const actual = await s.runtime.get(["target","get",name]);
            if (actual.target_generation !== generation || str(actual.display_name,name) !== next.normalize("NFC")) throw error;
            saved = {...actual,display_name:str(actual.display_name,name),changed:true};
        }
        break;
    }
    if (saved.name !== name || saved.target_generation !== generation || saved.display_name !== next.normalize("NFC"))
        throw new Failure("wrong_receipt","改名结果待核对，请刷新设备列表。");
    s.nav.refresh();
    s.pages?.refresh(deviceKey(t));
    if (value === undefined && saved.changed) {
        void vscode.window.showInformationMessage("已改名为 "+next,"撤销改名").then(async answer=>{
            if (answer === "撤销改名") await guard(()=>renameTarget(s,{...t,...saved},title));
        });
    }
}

/** Leave inherited fields absent. Supplying the resolved defaults would pin them
 * to today's terminal even when the user only edited an unrelated setting. */
function editEndpoint(changes: Doc, key: "jump" | "transfer", old: Doc, current: Doc | undefined,
    host: string, username: string, port: string): void {
    const original = doc(old[key]);
    const existing = Object.keys(original).length > 0;
    const shown = key === "transfer" ? fileRoute(old) : original;
    const patch: Doc = {};
    if (!existing || host !== shown.host) patch.host = host;
    if (!existing || Number(port || 22) !== Number(shown.port || 22)) patch.port = Number(port || 22);
    if (username !== str(shown.username) || (!existing && username)) patch.username = username || null;
    if (Object.keys(patch).length) changes[key] = current ? patch : {...original,...patch};
}

export async function editTarget(s: Scope, current?: Doc, proposal?: unknown, suggestedName = "", focusFiles = false): Promise<void> {
    const old = doc(current?.config ?? proposal);
    const routes = await contributions(s,"transport.routes");
    const selected = doc(old.transport);
    const selectedKey = selected.action ? str(selected.action) + ":" + str(selected.sha256) : "";
    const routeTitle = actionTitles(routes);
    const choices:[string,string][] = routes.map(item => [str(item.action)+":"+str(item.sha256),routeTitle(item)+" · "+str(item.version)]);
    if (selectedKey && !choices.some(([key])=>key === selectedKey)) choices.push([selectedKey,"原版本不可用"]);
    const transport:import("./form").Field[] = choices.length ? [{name:"transport",label:"连接方式",initial:selectedKey,
        when:["protocol","ssh"],options:[["","直接连接"],...choices]}] : [];
    const revision = required(current?.revision ?? (await s.runtime.get(["settings","get"])).revision,"配置修订");
    const files = fileRoute(old);
    const dedicated = Object.keys(doc(old.transfer)).length > 0;
    const title = current ? "编辑连接 · " + str(current.display_name,str(current.name)) : "添加设备";
    const telnet = old.protocol === "telnet";
    form(s,title,"",[
        {title:"连接",fields:[
            ...(current ? [] : [{name:"name",label:"设备名称",initial:suggestedName,hint:"从地址自动填写"}]),
            {name:"protocol",label:"终端协议",initial:telnet ? "telnet" : "ssh",options:[["ssh","SSH"],["telnet","Telnet"]]},
            {name:"host",label:"主机地址",initial:old.host,required:true,hint:"主机名或 IP 地址"},
            {name:"port",label:"终端端口",type:"number",min:1,max:65535,initial:old.port,
                help:"留空采用协议默认值。SSH 22，Telnet 23。"},
            ...transport,
            {name:"username",label:"SSH 用户",initial:old.username,when:["protocol","ssh"]},
            {name:"shell",label:"终端入口",initial:old.shell ?? "auto",options:[
                ["auto","自动识别"],["posix","已核对的 POSIX Shell"],["unknown","受限入口或专用前台"]]},
            {name:"telnet",label:"Telnet 登录方式",when:["protocol","telnet"],wide:true,
                initial:old.login_flow || rows(old.login_steps).length ? "keep" : "direct",
                options:[["direct","直达终端，不发送账号或口令"],["login","按用户名和密码提示登录"],
                    ...(current ? [["keep","保留已有登录流程"] as [string,string]] : [])],
                help:"Telnet 明文传输，仅在受控网络中使用。"},
            {name:"login",label:"Telnet 用户",initial:old.username,when:["telnet","login"]},
            {name:"passwordEnv",label:"密码环境变量名",when:["telnet","login"],
                help:"只填写本机变量名，勿输入密码。保存后可在设备页改用系统保护。"}]},
        {title:"独立 SSH 文件通道",advanced:!focusFiles,fields:[
            {name:"transfer",label:"文件通道",initial:dedicated ? "dedicated" : "inherit",wide:true,
                options:[["inherit","SSH 沿用终端登录，Telnet 不启用文件传输"],["dedicated","单独配置 SSH 账号"]]},
            {name:"fileHost",label:"文件主机",required:true,when:["transfer","dedicated"],initial:files.host},
            {name:"filePort",label:"文件端口",type:"number",initial:files.port ?? 22,when:["transfer","dedicated"],min:1,max:65535},
            {name:"fileUser",label:"文件用户",required:!dedicated,when:["transfer","dedicated"],initial:files.username,
                help:"与终端账号分别核对目录权限。"}]},
        {title:"高级连接设置",advanced:true,fields:[
            {name:"encoding",label:"终端编码",initial:old.encoding ?? "utf-8"},
            {name:"keys",label:"SSH 私钥文件路径",hint:"留空保留原配置",when:["protocol","ssh"],
                help:"仅填写此宿主上的路径，勿粘贴密钥内容。"},
            {name:"jump",label:"跳板机地址",initial:doc(old.jump).host,when:["protocol","ssh"]},
            {name:"jumpUser",label:"跳板机用户",initial:doc(old.jump).username,when:["protocol","ssh"]},
            {name:"jumpPort",label:"跳板机端口",type:"number",min:1,max:65535,initial:doc(old.jump).port,
                when:["protocol","ssh"]}]}],current ? "保存更改" : "添加设备",async v => {
        const name = current ? required(current.name,"设备") : v.name?.trim() || required(v.host,"地址");
        const ssh = v.protocol === "ssh";
        if (ssh && v.keys?.includes("PRIVATE KEY")) throw new Failure("invalid_key","仅能填写密钥文件的路径。");
        const changes: Doc = {...(!current ? old : {}),host:v.host,protocol:v.protocol,port:Number(v.port || (ssh ? 22 : 23)),
            shell:v.shell,encoding:v.encoding || "utf-8"};
        if (old.transport && (!ssh || !v.transport)) changes.transport = null;
        if (ssh) {
            if (v.transport) {
                const [action,sha256] = v.transport.split(":");
                changes.transport = {action,sha256};
            }
            if (v.username || old.username) changes.username = v.username || null;
            if (v.keys) changes.client_keys = [v.keys];
            if (v.jump) editEndpoint(changes,"jump",old,current,v.jump,v.jumpUser ?? "",v.jumpPort ?? "");
            else if (old.jump) changes.jump = null;
            if (telnet) { changes.login_steps = null; changes.login_flow = null; }
        } else if (v.telnet === "direct") {
            changes.login_steps = [];
            if (current) { changes.username = null; changes.login_flow = null; }
        } else if (v.telnet === "login") {
            changes.username = required(v.login,"Telnet 用户");
            if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(v.passwordEnv ?? ""))
                throw new Failure("invalid_variable","请填写有效的密码环境变量名。");
            changes.password_env = v.passwordEnv;
            changes.login_steps = [{expect:"(?i)(login|username):\\s*$",send:v.login,newline:true},
                {expect:"(?i)password:\\s*$",send_env:v.passwordEnv,newline:true}];
            if (current) changes.login_flow = null;
        }
        if (v.transfer === "dedicated") {
            editEndpoint(changes,"transfer",old,current,required(v.fileHost,"文件主机"),v.fileUser ?? "",v.filePort ?? "");
            if (!ssh && !telnet && !doc(old.transfer).host)
                changes.transfer = {...doc(changes.transfer),host:v.fileHost,port:Number(v.filePort || 22)};
        } else if (dedicated) changes.transfer = null;
        if (current) {
            const defaults: Doc = {protocol:"ssh",shell:"auto",encoding:"utf-8",port:telnet ? 23 : 22,...old};
            for (const field of Object.keys(changes)) {
                if (changes[field] === defaults[field] || (changes[field] === null && defaults[field] == null))
                    delete changes[field];
            }
            if (!Object.keys(changes).length) return true;
        }
        const args = ["target",current ? "patch" : "save","--file","-","--revision",revision];
        if (current) args.push("--expected-generation",required(current.target_generation,"设备代次"));
        const input = JSON.stringify(changes);
        const plan = await s.runtime.get([...args,"--",name],{input});
        if (plan.dry_run !== true || plan.revision !== revision) throw new Failure("config_conflict","配置已变化，请重新核对。");
        if (current && (changes.transfer === null || !Array.isArray(plan.changed_channels) || plan.changed_channels.length)) {
            const cfg = doc(plan.config);
            const paths = [targetLabel(current)+" → "+targetLabel(plan)];
            if (cfg.jump) paths.push("跳板机 · "+targetLabel({config:cfg.jump}));
            if (cfg.transfer || old.transfer) paths.push("文件通道 · "+(cfg.transfer ?
                targetLabel({config:fileRoute(cfg)}) : ssh && !cfg.login_flow && !rows(cfg.login_steps).length ? "与终端相同" : "停用"));
            if (changes.transfer === null) paths.push("将移除单独配置的文件登录方式。");
            if (!await confirm("更改设备连接？",paths.join("\n")+"\n将重新核验变更的通道和绑定目录。","保存新连接")) return;
        }
        s.active();
        const saved = await s.runtime.submit([...args,"--apply","--",name],{input});
        s.nav.refresh();
        await s.nav.open("device",{name:required(saved.name,"设备"),reviewed:saved});
        return true;
    });
}

async function password(s: Scope, target: Doc): Promise<void> {
    const cfg = doc(target.config);
    const options = [];
    if (cfg.protocol !== "telnet" || cfg.login_flow || rows(cfg.login_steps).length)
        options.push(choice("终端登录","login",str(cfg.host)));
    if (cfg.jump) options.push(choice("跳板机","jump",str(doc(cfg.jump).host)));
    if (cfg.transfer) options.push(choice("独立文件通道","transfer",str(doc(cfg.transfer).host)));
    const gateway = doc(doc(cfg.transfer).jump);
    if (gateway.host) options.push(choice("文件跳板机","transfer.jump",str(gateway.host)));
    const endpoint = options.length===1?options[0]!.value:await pick("选择要更新的凭据",options);
    if (!endpoint) return;
    await updatePassword(s,target,endpoint);
}

export async function previewRemoval(s: Scope, target: Doc): Promise<void> {
    const name = required(target.name,"设备");
    const preview = await s.runtime.get(["target","remove",name,"--preview"]);
    if (preview.revision !== target.revision || preview.name !== name)
        throw new Failure("config_conflict","设备已变化，请先核对当前连接。");
    const plan = identifier(preview.plan_id);
    const unknown = rows(preview.unknown_records), sessions = rows(preview.closeable_sessions);
    const blockers = rows(preview.blockers), effects = doc(preview.testing_effects);
    const allowed = preview.can_delete === true && !blockers.length;
    const impact = [
        ...sessions.map(v=>"关闭终端 "+display(v.id)+"，前台程序可能随连接结束"),
        ...(effects.device_binding ? ["移除设备测试绑定"] : []),
        ...rows(effects.definitions).map(v=>(v.action==="remove_definition" ?
            "永久删除专属测试定义 " : "移除此设备与共享测试的关联 ")+display(v.name)),
        ...unknown.map(v=>"结果未确认 "+display(v.title || v.kind)+" · "+display(v.id))
    ];
    const description = "永久删除本机连接配置和专属暂存，无法撤销。保留已保存的凭据、主机指纹、历史记录和远端业务文件。";
    let reviewed = false, removed = false;
    const confirmation = act("永久删除此设备",async () => {
        if (!allowed || removed || (unknown.length && !reviewed)) return;
        s.active();
        if (impact.length && !await confirm("永久删除 " + str(target.display_name,name) + "？",[targetLabel(target),description,...impact,
            ...(unknown.length ? ["未决记录会保留，远端程序可能继续运行。"] : [])].join("\n"),"永久删除此设备")) return;
        s.active();
        await s.runtime.submit(["target","remove",name,"--revision",required(preview.revision,"配置修订"),
            "--plan-id",plan,...(sessions.length ? ["--close-sessions"] : []),
            ...(unknown.length && reviewed ? ["--acknowledge-unknown"] : [])]);
        removed = true;
        s.nav.refresh();
    },"danger");
    s.pages.show("remove:" + plan,"删除预览 · " + name,async () => ({
        layout:"preview",icon:"chip",title:(removed ? "已移除 " : "删除设备 ") + str(target.display_name,name),kicker:s.title,
        summary:removed ? "本机设备配置已移除，历史记录已保留。" : [targetLabel(target),description,...(unknown.length ? ["未决记录会保留，远端程序可能继续运行。"] : [])].join("\n"),
        status:removed ? "已完成" : !allowed ? "存在占用" : unknown.length && !reviewed ? "待核实" : "待确认",
        facts:[["可关闭终端",sessions.length],["结果未确认",unknown.length]],
        actions:!allowed || removed ? [] : [
            ...(unknown.length ? [act(reviewed ? "取消核对" : "已核对未决记录，了解远端程序可能继续运行",
                ()=>{ reviewed = !reviewed; })] : []),
            ...(!unknown.length || reviewed ? [confirmation] : [])],
        sections:[
            ...(blockers.length ? [{title:"需先处理",rows:blockers.map(v=>({
                title:display(v.title || v.message,"设备仍在使用中"),meta:display(v.id),status:label(v.state)}))}] : []),
            ...(impact.length ? [{title:"本次影响",rows:impact.map(title=>({title}))}] : []),
            evidence(preview)]
    }));
}

async function diagnostic(s: Scope, t: Doc, full: boolean): Promise<void> {
    const target = str(t.name);
    const base = ["target",full ? "inspect-start" : "check",target,...binding(t)];
    if (full) {
        const directory = await ask("在设备上检查读写能力",target + " · 仅在明确指定的目录测试，留空跳过该目录。","",
            path => path && !path.startsWith("/") ? "请指定绝对目录。" : undefined,true);
        if (directory === undefined) return;
        if (directory) base.push("--directory",directory);
    }
    if (full && !await confirm("检查设备能力？",targetLabel(t) +
        "\n将连接实际通道并探测入口、命令和目录权限。目录探测会创建并清理测试文件。","开始检查")) return;
    const result = full ? await s.write("inspect","检查设备 · " + target,base,target) :
        await s.runtime.get(base,{timeout:90000});
    inspection(s,result,full);
}

export function inspection(s: Scope, receipt: Doc, follow = true): void {
    const id = follow ? identifier(receipt.id) : randomUUID();
    s.pages.show("inspection:" + id,"设备检查",async () => {
        const run = follow ? await s.runtime.get(["target","inspect-get",id]) : receipt;
        if (follow) await settle(s,run);
        const result = run.result ? doc(run.result) : run;
        return {icon:"network",title:str(run.target ?? result.target,"设备连接"),kicker:s.title,
            status:label(run.state ?? result.status),summary:str(doc(run.error).message ?? result.advice),
            facts:[["检查编号",run.id],["检查时间",time(result.checked_at)],["耗时",run.elapsed_ms ? run.elapsed_ms + " ms" : ""]],
            sections:[{title:"通道与能力",rows:rows(result.checks).map(c => ({
                title:str(c.name ?? c.check ?? c.id),status:label(c.state ?? c.status),
                sub:display(c.message ?? doc(c.error).message)}))},evidence(run)],
            autoRefresh:["running","queued"].includes(str(run.state)) ? 1700 : undefined};
    });
}

export async function deviceCommand(s: Scope, data: Doc): Promise<void> {
    const target = await s.checked(data);
    if (!target) return;
    const cfg = doc(target.config);
    const options = [
        ...(!cfg.allowed_actions || strs(cfg.allowed_actions).includes("check") ? [
            choice("测试连接",()=>diagnostic(s,target,false)),
            choice("完整诊断",()=>diagnostic(s,target,true))
        ] : []),
        ...(cfg.protocol !== "telnet" || cfg.transfer ? [choice("核对 SSH 指纹",async()=>{await verifyKey(s,target);})] : []),
        ...(cfg.protocol !== "telnet" || cfg.login_flow || rows(cfg.login_steps).length ? [choice("更新密码",()=>password(s,target))] : []),
        choice("在原控制台打开",()=>s.console({target:str(target.name)}))
    ];
    const selected = await pick(str(target.display_name,str(target.name))+" · 设备操作",options);
    if (selected) await selected();
}

const deviceKey = (t:Doc) => ["device",t.name,t.target_generation,t.target_config_fingerprint].join(":");

export async function device(s: Scope, data: Doc): Promise<void> {
    const t = await s.checked(data);
    if (!t) return;
    const name = required(t.name,"设备");
    s.pages.show(deviceKey(t),str(t.display_name,name),async () => {
        const cfg = doc(t.config);
        const allowed = (action:string) => !cfg.allowed_actions || strs(cfg.allowed_actions).includes(action);
        const [files,sessions,status] = await Promise.all([
            !allowed("transfer") ? doc({}) : typeof doc(t.file_endpoint).available==="boolean" ? doc(t.file_endpoint) :
                s.runtime.get(["file","endpoint",name]),
            allowed("session") ? s.runtime.get(["session","page","--limit","100"]) : doc({}),
            s.runtime.get(["monitor","status",name])]);
        // Sessions, monitoring and legacy channel summaries must still belong to the same device.
        const target = await s.checked({name,reviewed:t});
        if (!target || status.target !== name || target.target_generation !== status.target_generation ||
            target.target_config_fingerprint !== status.target_config_fingerprint)
            throw new Failure("target_binding_changed","设备已更换，请重新核对。");
        const summary = doc(status.summary);
        const active = rows(sessions.active).filter(v => v.target === name && v.target_generation === target.target_generation &&
            v.target_config_fingerprint === target.target_config_fingerprint);
        const connected = active.find(v => v.state === "open" && !v.disconnect);
        const title = str(target.display_name,name);
        const control = (key: string) => () => s.nav.open(key,{name,reviewed:target});
        const protocols = doc(summary.channels), terminal = doc(protocols.terminal), file = doc(protocols.file);
        const storage = doc(target.storage);
        const recent = !!summary.last_confirmed_at && !status.stale;
        const count = summary.system_logins;
        const fileSeen = file.state === "online" && !status.stale;
        const fileLogin = [files.username,files.host].filter(Boolean).join("@");
        const actions = [
            ...(target.has_runnable_tests ? [act("运行交互测试",control("test"))] : []),
            act("编辑连接",()=>editTarget(s,target),"quiet","settings"),
            ...(s.groupCount ? [act("移动到分组",()=>group(s,target))] : []),
            act("删除设备",()=>previewRemoval(s,target),"danger")];
        const extra = await contributedActions(s,"device.actions",{target:name,target_generation:t.target_generation,
            target_config_fingerprint:t.target_config_fingerprint});
        return {layout:"device",caption:title+" · 概览",bar:{...deviceBar(s,target,"概览",active),
            rename:act("重命名设备",()=>renameTarget(s,target),"flat","edit")},title,kicker:s.title,
            status:summary.last_confirmed_at ? status.stale ? "观测已过期" : str(summary.state_label) : undefined,
            summary:targetLabel(target),actions,
            sections:[
                {title:"连接与服务",view:"services",rows:[
                    ...(allowed("session") ? [{title:str(cfg.protocol,"ssh").toUpperCase()+" 终端",icon:"terminal" as const,
                        sub:active.length===1 ? (active[0]!.shared ? "共享终端" : "独立终端")+" · "+owner(active[0]!) :
                            active.length ? active.length+" 个活动终端" : str(doc(terminal.error).message),
                        status:active.length ? connected ? "已连接" : "连接中断" : undefined,
                        actions:active.length ? [act("另开终端",connected ? () => openAnother(s,connected) :
                            control("connect"),"quiet")] : []}] : []),
                    ...(files.available ? [{title:str(files.protocol)==="sftp" ? "SFTP 文件" : "SSH 文件",icon:"folder" as const,
                        sub:fileLogin+":"+str(files.port,"22"),status:fileSeen ? "可用" :
                            file.last_confirmed_at ? "确认已过期" : undefined}] : []),
                    ...(allowed("job") && (storage.verified || storage.error) ? [{title:"Helper",icon:"box" as const,sub:str(storage.resolved_helper_dir ?? cfg.helper_dir,"终端账号的作业与日志"),
                        status:storage.verified === true ? "就绪" : "尚未检查",
                        actions:[act("管理 Helper",control("helper"),"quiet")]}] : [])
                ]},
                ...(active.length>1 ? [{title:"活动终端",rows:active.map((session,i) => ({
                    key:str(session.id),title:str(doc(session.profile).name) || (session.shared ? "共享终端 " : "独立终端 ")+(i+1),
                    status:owner(session),meta:time(session.created_at ?? session.last_activity_at),
                    actions:[act("观察原终端",() => s.nav.open("terminal",{id:session.id}),"quiet"),
                        ...(s.nav.observe ? [act("在底部观察",()=>s.nav.observe!(identifier(session.id)),"quiet")] : [])]}))}] : []),
                ...(summary.last_confirmed_at ? [{title:"最近活动",view:"services" as const,action:act("执行记录",control("history"),"quiet","history"),rows:[
                    {title:"设备监测",icon:"monitor" as const,sub:(recent ? "最近确认 " : "上次采集 ")+time(summary.last_confirmed_at),
                        status:recent && typeof count==="number" ? "系统登录 "+count+" 个会话" : undefined,
                        actions:[act("查看监测",control("monitor"),"quiet")]}]}] : []),
                ...(extra.length ? [{title:"设备扩展",rows:[{title:"可用操作",actions:extra}]}] : []),
                evidence({environment:doc(target.inspection),storage:target.storage,config:cfg},"查看当前配置与检查结果")
            ]};
    });
}

export async function group(s: Scope, t?: Doc): Promise<void> {
    const info = await s.runtime.get(["target","group","list"]);
    const groups = rows(info.groups);
    const current = t && str(doc(info.members)[str(t.name)]);
    const selected = t && groups.length ? await pick("移动 "+str(t.display_name,str(t.name)),[
        ...groups.filter(g=>g.id!==current).map(g=>choice(str(g.name),str(g.id))),
        ...(current?[choice("未分组","@ungrouped")]:[]),choice("新建分组…","@create")]) : undefined;
    const command = t ? !groups.length || selected==="@create" ? "create" : selected==="@ungrouped" ? "ungrouped" : selected ? "move" : undefined :
        !groups.length ? "create" : await pick("管理设备分组",[choice("创建分组","create"),
            choice("重命名分组","rename"),choice("解散分组","dissolve")]);
    if (!command) return;
    const args = ["target","group",command === "ungrouped" ? "move" : command];
    let before = "";
    if (command !== "create" && command !== "ungrouped") {
        const chosen = t ? groups.find(g=>g.id===selected) : await pick("选择分组",groups.map(g => choice(str(g.name),g)));
        if (!chosen) return;
        if (command === "move") args.push("--to");
        args.push(identifier(chosen.id ?? chosen.group_id));
        before = str(chosen.name);
    }
    if (command === "ungrouped") args.push("--ungrouped");
    let name = "";
    if (command === "create" || command === "rename") {
        name = await ask("组名",undefined,before) ?? "";
        if (!name) return;
        args.push(name);
    }
    if (t && ["create","move","ungrouped"].includes(command))
        args.push("--target",str(t.name),required(t.target_generation,"设备代次"));
    const dissolve = command === "dissolve";
    if (dissolve&&!await confirm("解散分组 " + before + "？","组内设备将回到未分组。设备连接与历史不变。","解散此分组")) return;
    const result = await s.runtime.submit([...args,"--revision",required(info.revision,"分组修订")]);
    s.nav.refresh();
    if (!t || !["move","ungrouped","create"].includes(command)) return;
    const target = required(t.name,"设备"), generation = required(t.target_generation,"设备代次");
    const next = str(doc(result.members)[target]);
    if (next !== (command==="create" ? result.group_id : command==="move" ? selected : ""))
        throw new Failure("wrong_receipt","分组已变化，请查看当前位置。");
    const revision = required(result.revision,"分组修订");
    const label = before || name || "未分组";
    void vscode.window.showInformationMessage("已移至「"+display(label)+"」","撤销移动").then(async answer=>{
        if (answer!=="撤销移动") return;
        await guard(async()=>{
            s.active();
            const destination = current ? ["--to",current] : ["--ungrouped"];
            await s.runtime.submit(["target","group","move",...destination,"--target",target,generation,"--revision",revision]);
            s.nav.refresh();
        });
    });
}

export function monitorSections(status: Doc, events: Doc): Section[] {
    const latest = doc(status.snapshot);
    const sample = doc(status.system_sample ?? latest), metrics = doc(sample.metrics);
    const summary = doc(status.summary), schedule = doc(status.schedule), channels = doc(summary.channels);
    const logins = doc(sample.sessions);
    const percent = (value: unknown) => typeof value === "number" ? value.toFixed(1) + "%" : "未提供";
    const route = (key: string): string => {
        const c = doc(channels[key]);
        const state = str(doc(c.error).message) || (c.state === "online" ? "可用" : c.last_confirmed_at ? "确认已过期" : "尚未确认");
        return state + (c.last_confirmed_at ? " · " + time(c.last_confirmed_at) : "");
    };
    const types: Record<string,string> = {log:"设备日志",log_gap:"采集范围",environment:"环境变化",
        session:"登录记录",connection:"连接状态",monitor:"监测设置"};
    const recent = rows(events.events);
    const files = rows(sample.files).map(file => ({title:str(file.path),meta:"文件",
        status:file.state === "available" ? "已建立内容对照" : "不可读、超限或不支持"}));
    const logs = rows(sample.log_sources).map(log => ({title:str(log.path),meta:"日志",
        status:log.state === "ok" ? "采集中" : log.state === "changed_during_read" ? "读取期间变化" : "不可读或不支持"}));
    return [
        {title:"连接与采集",note:str(doc(latest.error).message) ||
            (doc(summary.collection_deferred).reason === "test_resource_busy" ? "测试占用，采集暂缓。" : undefined),
            facts:[["终端入口",route("terminal")],["文件入口",route("file")],
                ["最近调度",schedule.last_scheduled_at ? time(schedule.last_scheduled_at) : ""],
                ["调度状态",status.collecting ? "正在采集" : schedule.state === "queued" ? "等待调度" : ""],
                ["调度异常",doc(schedule.last_error).code]]},
        {title:"系统指标",note:str(sample.metrics_unavailable) || (!sample.observed_at ? "尚无可用样本。" :
            "样本时间 " + time(sample.observed_at)),facts:sample.metrics_unavailable || !sample.observed_at ? [] :
            [["CPU 使用率",percent(metrics.cpu_percent)],["内存使用率",percent(metrics.memory_percent)],
             ["根目录可用空间",metrics.root_free_bytes === undefined ? "未提供" : bytes(metrics.root_free_bytes)],
             ["运行时长",typeof metrics.uptime_seconds === "number" ? (metrics.uptime_seconds/3600).toFixed(1) + " 小时" : "未提供"]]},
        {title:"系统登录来源",note:rows(logins.rows).length ? undefined : logins.count === 0 ?
            "系统返回了 0 条登录记录，统计范围可能不完整。" : "设备尚未提供可用的登录记录。",
            rows:rows(logins.rows).map(row => ({title:str(row.username,"账号未知"),meta:str(row.login_time),
                status:row.monitor_connection ? "本次监测连接" : undefined,
                facts:[["来源",str(row.source) || "系统未提供"],["终端",row.terminal]]}))},
        {title:"文件与日志",rows:[...files,...logs]},
        {title:"近期事件",note:recent.length ? "" : "暂无事件。",rows:recent.map(e => ({
            title:str(e.title ?? e.label ?? e.kind),meta:time(e.observed_at ?? e.at),
            status:types[str(e.kind)] ?? str(e.kind),sub:str(e.message ?? e.path ?? e.summary)}))},
        evidence(status,"查看最近采集与调度"),evidence(events,"查看事件详情")
    ];
}

export async function monitor(s: Scope, data: Doc): Promise<void> {
    const t = await s.checked(data);
    if (!t) return;
    const name = str(t.name);
    s.pages.show("monitor:" + t.target_generation,"监测 · " + name,async () => {
        const [status,events] = await Promise.all([s.runtime.get(["monitor","status",name]),
            s.runtime.get(["monitor","events",name,"--limit","30"])]);
        if ([status,events].some(row => row.target !== name || row.target_generation !== t.target_generation ||
            row.target_config_fingerprint !== t.target_config_fingerprint))
            throw new Failure("target_binding_changed","请重新选择设备。");
        const summary = doc(status.summary), snapshot = doc(status.snapshot);
        const settings = doc(status.settings);
        const flags = ["--revision",required(status.revision,"监测修订"),...binding(status)];
        const configure = () => form(s,"配置独立监测",name + " · 只读取明确指定的目录与日志。",[
            {title:"采集",fields:[{name:"interval",label:"采集间隔（秒）",type:"number",min:1,initial:settings.interval,required:true},
                {name:"watch",label:"关注文件或目录",lines:3,initial:strs(settings.watch_paths).join("\n"),help:"每行一个路径。"},
                {name:"logs",label:"日志路径",lines:3,initial:strs(settings.log_paths).join("\n")}]}],"预览监测设置",async v => {
                const args = ["monitor","configure",name,...flags,"--interval",str(v.interval)];
                for (const [key,flag,empty] of [["watch","--watch","--no-files"],["logs","--log","--no-logs"]] as const) {
                    const lines = (v[key] ?? "").split("\n").filter(Boolean);
                    if (!lines.length) args.push(empty);
                    else for (const item of lines) args.push(flag,item);
                }
                if (!await confirm("保存 " + name + " 的采集设置？",str(v.interval) + " 秒\n" + v.watch + "\n" + v.logs,
                    "保存监测设置")) return;
                await s.runtime.submit(args); s.pages.refresh(); return true;
            });
        const action = settings.enabled ? "停止周期采集" : "启动周期采集";
        return {icon:"monitor",caption:name+" · 监测",title:name,kicker:s.title + "  /  设备监测",status:status.stale ? "数据已过期" : str(summary.state_label,"待观测"),
            facts:[["采集时间",snapshot.observed_at ? time(snapshot.observed_at) : "尚未采集"],["来源",label(snapshot.channel ?? summary.channel)],["本机终端",status.local_sessions],
                ["系统登录会话",str(summary.system_logins,"未取得")],["采集间隔",settings.enabled ? settings.interval + " 秒" : "未开启"]],
            summary:"共享账号下的会话数不能用于推断人数。文件变化与日志时间接近也不能证明归因。",
            actions:[act("采集一次",() => s.runtime.submit(["monitor","refresh",name,...binding(status)]),"primary"),
                act(action,async () => {
                    if (await confirm(action + "？",name + " · 采集使用独立的只读连接，可能增加一条设备登录记录。",action))
                        await s.runtime.submit(["monitor",settings.enabled ? "stop" : "start",name,...flags]);
                }),act("设置采集范围",configure)],
            sections:monitorSections(status,events),
            autoRefresh:settings.enabled ? Math.max(5000,Number(settings.interval)*1000) : undefined};
    });
}
