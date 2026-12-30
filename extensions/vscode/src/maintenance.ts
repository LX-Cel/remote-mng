import {extensionId} from "./release";
import * as vscode from "vscode";
import {Doc, doc, Failure, identifier, label, required, rows, str, strs, time} from "./model";
import {act, Action, confirm, evidence, pick, choice} from "./ui";
import {Scope} from "./scope";

function installation(s: Scope, agent = false): string[] {
    const i = s.runtime.install;
    if (!i.test) return ["--install-dir",i.root];
    const path = s.runtime.paths;
    const root = path.dirname(i.home);
    return ["--install-dir",path.join(root,"install"),"--claude-dir",path.join(root,"claude"),
        ...(agent ? ["--codex-dir",path.join(root,"codex")] : [])];
}

async function changeConnection(s: Scope, host: Doc, connect: boolean): Promise<void> {
    const custom = host.id === "custom";
    const operation = connect ? (host.state === "not_connected" ? "接入 Skill" : "刷新 Skill") : "移除受管 Skill";
    const info = [s.title,host.location_label || host.label,host.skill_dir || host.skill_file,
        "状态目录 " + s.runtime.install.home,host.bound_home ? "原绑定 " + str(host.bound_home) : "",
        ...(!host.location_label ? strs(host.shared_with).map(peer => "共享目录 " + peer) : []),
        connect ? "将安装或更新此目录内的 remote-mng 受管文件，保留个人指引。不会启动 Agent。" :
            "将移除这个目录中 remote-mng 管理的文件，依赖此目录的入口会失效。保留个人指引和业务数据。"];
    if (!await confirm(operation + "？",info.filter(Boolean).join("\n"),operation)) return;
    if (!custom) {
        const current = await s.runtime.get(["agent","status",...installation(s,true)]);
        const latest = rows(current.hosts).find(item => item.id === host.id);
        if (!latest?.manageable || ["skill_dir","bound_home","state","version","location_id","location_label"].some(k => latest[k] !== host[k]))
            throw new Failure("config_conflict","Skill 归属或目录已经变化，请刷新。");
    }
    await s.runtime.submit(["agent",connect ? "connect" : "disconnect",required(host.id,"接入对象"),
        ...installation(s,true),...(custom ? ["--skill-dir",required(host.skills_dir,"Skill 父目录")] : [])]);
}

export function integrations(s: Scope): void {
    s.pages.show("integrations","Skill 与 MCP",async () => {
        const info = await s.runtime.get(["agent","status",...installation(s,true)]);
        const locations = rows(info.hosts).filter(host=>!host.location_id || host.location_id === host.id);
        const ins = await s.runtime.get(["agent","instructions","--install-dir",installation(s)[1]!]);
        return {layout:"settings",icon:"link",title:"Skill 与 MCP",kicker:s.title,status:str(info.environment),summary:str(info.home),
            actions:[act("选择自定义 Skill 目录",async () => {
                const directory = (await vscode.window.showOpenDialog({title:"选择 Skill 父目录",canSelectFolders:true,
                    canSelectFiles:false,canSelectMany:false,defaultUri:s.root?.uri}))?.[0];
                if (!directory) return;
                const checked = await s.runtime.get(["agent","preview","--skill-dir",await s.runtime.managerPath(s.file(directory),"directory")]);
                await changeConnection(s,{...checked,id:"custom",label:"自定义目录",state:"not_connected"},true);
            },"primary"),act("本机 Agent",() => s.nav.open("agents"))],
            sections:[{title:"此环境的接入位置",rows:locations.map(host => ({
                title:str(host.location_label,str(host.label)),status:label(host.state),meta:str(host.version),sub:[host.skill_dir,host.reason].filter(Boolean).join(" · "),
                actions:host.manageable ? [...(host.state !== "configured" ? [act(host.state === "not_connected" ? "接入 Skill" : "修复接入",
                    () => changeConnection(s,host,true))] : []),...(host.state !== "not_connected" ?
                    [act("移除接入",() => changeConnection(s,host,false),"danger")] : [])] : []
            }))},{title:"Agent 指引",code:str(ins.prompt)},{title:"精简 MCP 配置",code:str(ins.compact_mcp_config)},
            {title:"完整 MCP 配置",code:str(ins.mcp_config),collapsed:true},evidence(info,"检查归属与差异")]};
    });
}

async function changeVersion(s: Scope, action: "update"|"rollback"|"recover", value: Doc): Promise<void> {
    if (s.runtime.install.test) throw new Failure("sandbox","回环开发环境不切换安装。");
    const target = str(value.target_version);
    const snapshot = await s.runtime.get(["update","status",...installation(s)]);
    const installationState = doc(snapshot.installation);
    const sessions = await s.runtime.get(["session","page","--limit","100"]);
    if (installationState.current_version !== s.runtime.install.version ||
        action === "update" && (value.state !== "ready" || value.current_version !== installationState.current_version))
        throw new Failure("install_changed","安装版本或更新计划已变化。");
    const title = action === "update" ? "更新程序" : action === "rollback" ? "回退程序" : "恢复此更新";
    const lines = [s.title,s.runtime.install.root,"从 " + str(installationState.current_version) + " 到 " + target,
        "此安装关联管理器的全部活动会话将结束，共 " + str(sessions.active_total, String(rows(sessions.active).length)) + " 个。",
        ...rows(sessions.active).map(v => str(v.target) + " · " + str(v.id)),
        "会切换程序和受管 Skill，保留业务配置、历史与个人指引。已派发的远端进程可能继续运行，未确认的操作需要按原编号核实。",
        "切换后可能需要重新选择环境，原配对将失效。"];
    if (!await confirm(title + "并结束活动会话？",lines.join("\n"),"结束活动会话并" + title)) return;
    const cmd = action === "update" ? ["--plan-id",identifier(value.plan_id)] : action === "recover" ?
        ["recover","--id",identifier(value.id)] : ["rollback","--to-version",required(target,"保留版本")];
    const result = await s.runtime.submit(["update",...cmd,...installation(s)],{timeout:180000});
    if (result.id) updateRecord(s,identifier(result.id));
    else await vscode.window.showInformationMessage("更新入口已返回，请从更新历史核对结果。");
}

function updateRecord(s: Scope, id: string): void {
    s.pages.show("update:" + id,"更新记录",async () => {
        let r: Doc;
        try { r = await s.runtime.get(["update","status","--id",id,...installation(s)]); }
        catch {
            return {title:"请重新核对安装",kicker:s.title,status:"待核实",
                summary:"更新编号 " + id + "。更新期间入口可能切换，重新选择环境后继续查询此编号。",
                actions:[act("重新选择环境",() => s.nav.open("environment"),"primary")],sections:[]};
        }
        if (r.id !== id) throw new Failure("wrong_receipt","更新编号与记录不匹配。");
        const done = ["succeeded","failed","interrupted","rolled_back","blocked","cancelled","needs_attention"].includes(str(r.state));
        return {icon:"history",title:"更新记录",kicker:s.title,status:label(r.state),summary:str(r.advice),
            facts:[["更新编号",id],["原版本",r.current_version],["目标版本",r.target_version ?? doc(r.plan).target_version]],
            actions:!s.runtime.install.test && ["failed","interrupted","needs_attention"].includes(str(r.state)) ?
                [act("恢复此更新",() => changeVersion(s,"recover",r),"danger")] : [],
            sections:[evidence(r)],autoRefresh:done ? undefined : 3000};
    });
}

export function maintenance(s: Scope): void {
    s.pages.show("maintenance","更新与回退",async () => {
        let status: Doc;
        try {
            status = await s.runtime.get(["update","status",...installation(s)]);
        } catch (error) {
            if (!(error instanceof Failure) || !["invalid_release","invalid_manifest","install_conflict","invalid_install"].includes(error.code)) throw error;
            return {layout:"settings",icon:"tool",title:"更新与回退",kicker:s.title,status:"无法核验发行清单",tone:"warn",
                summary:"此目录可能是开发环境或安装不完整。更新和回退已停用。请核对受管安装，已有会话保持不变。",
                facts:[["安装目录",s.runtime.install.root],["状态目录",s.runtime.install.home],
                    ["版本指针",s.runtime.install.version],["诊断编号",error.code]],
                actions:[act("核对运行环境",() => s.nav.open("environment"),"primary")],sections:[]};
        }
        const installed = doc(status.installation), version = doc(status.components), last = doc(status.latest_plan);
        const test = !!s.runtime.install.test, offline = status.delivery === "offline";
        const archived = strs(installed.versions).filter(v => v !== installed.current_version);
        const actions: Action[] = [];
        if (!test && !offline) {
            actions.push(act("检查可用版本",async () => {
                const channel = await pick("选择检查渠道",[choice("正式版","stable"),choice("包含预览版","preview")]);
                if (!channel || !await confirm("联网检查此安装的可用版本？",
                    [s.title,installed.repository,channel,"只生成版本和摘要计划，不会切换安装。"].join("\n"),"检查版本")) return;
                await s.runtime.get(["update","check","--channel",channel,...installation(s)],{timeout:120000});
            },"primary"));
            if (last.state === "ready" && Number(last.expires_at)*1000 > Date.now())
                actions.push(act("核对更新至 " + str(last.target_version),() => changeVersion(s,"update",last)));
        }
        if (!test && archived.length) actions.push(act("选择回退版本",async () => {
            const selected = await pick("保留的版本",archived.map(v => choice(v,v)));
            if (selected) await changeVersion(s,"rollback",{target_version:selected});
        }));
        const pending = doc(status.pending_recovery);
        if (pending.id) actions.push(act("查询中断的更新",() => updateRecord(s,identifier(pending.id))));
        return {layout:"settings",icon:"tool",title:"更新与回退",kicker:s.title,status:test ? "隔离开发环境" : offline ? "离线安装" : "按需检查",
            summary:test ? "回环开发配置只显示诊断信息，不会切换日常安装。" :
                offline ? "请在此宿主使用已核验的对应平台完整离线安装包。VSIX 通过 VS Code 的“从 VSIX 安装”单独更新。" :
                    "更新只针对这里列出的安装。扩展通过 VS Code 单独更新。远端 Helper 需在各设备核对。",
            facts:[["安装目录",s.runtime.install.root],["CLI",doc(version.cli).version],["管理器",doc(version.daemon).version],
                ["受管 Skill",doc(version.skill).version],["扩展",vscode.extensions.getExtension(extensionId)?.packageJSON.version],
                ["上次检查目标",last.target_version],["保留版本",archived.join("、")],["更新渠道",status.channel]],
            actions,sections:[{title:"活动与阻碍",rows:rows(status.activity).concat(rows(status.blockers)).map(r =>
                ({title:str(r.message ?? r.code ?? r.kind),sub:str(r.target ?? r.id)}))},
                {title:"更新历史",rows:rows(status.history).map(r => ({title:str(r.id),status:label(r.state),meta:time(r.created_at),
                    actions:[act("按编号查询",() => updateRecord(s,identifier(r.id)))]}))},evidence(status,"安装与计划详情")]};
    });
}
