import * as vscode from "vscode";
import {randomUUID} from "node:crypto";
import {bytes, Doc, doc, Failure, identifier, integer, label, required, rows, str, strs, time} from "./model";
import {act, ask, confirm, evidence, Row} from "./ui";
import {form} from "./form";
import {binding, Scope, targetLabel} from "./scope";
import {settle} from "./reports";

function helperBinding(t: Doc): string[] {
    return ["--revision",required(t.revision,"配置修订"),"--expected-generation",required(t.target_generation,"设备代次")];
}

function account(result: Doc): string {
    const user = doc(result.execution);
    return str(user.protocol).toUpperCase() + " · " + str(user.username,"未知用户") + " · UID " + str(user.uid,"未知");
}

async function storage(s: Scope, t: Doc, custom = false): Promise<void> {
    const name = required(t.name,"设备");
    const args = ["helper","storage",name,...helperBinding(t)];
    if (custom) {
        const path = await ask("指定可用目录","请输入设备上的绝对路径。不会修改目录权限。","",v =>
            v.startsWith("/") ? undefined : "请输入以 / 开头的目录。");
        if (!path) return;
        args.push("--path",path);
    }
    if (!await confirm("在 " + name + " 上实测目录权限？",targetLabel(t) +
        "\n使用终端账号创建并清理临时探测文件。新检查会替换上一次目录预览。","检查可用目录")) return;
    const plan = await s.runtime.get(args,{timeout:100000});
    if (plan.target !== name || plan.target_generation !== t.target_generation || plan.revision !== t.revision)
        throw new Failure("target_binding_changed","设备、配置或终端账号已变化。请重新检查。");
    const planId = identifier(plan.plan_id), relocation = doc(plan.relocation);
    let used = false;
    s.pages.show("storage:" + planId,"可用目录 · " + name,async () => {
        const expired = Number(plan.expires_at)*1000 <= Date.now() || used;
        const candidates: Row[] = rows(plan.candidates).map(c => {
            const path = required(c.resolved_path || c.path,"设备目录");
            const temporary = c.persistence === "volatile";
            const allowed = c.writable === true && !expired && (c.configured === true || relocation.allowed === true);
            const install = c.existing_helper ? "更新 Helper" : "安装 Helper";
            const risk = temporary ? "临时目录内容可在重启或清理后丢失，包括作业记录与日志。" :
                "请确认该目录能跨重启保留，已有作业记录不会移动。";
            return {title:path,status:c.writable ? "实测可写" : c.writable === false ? "无法写入" : "未确认可写",
                tone:c.writable && !temporary ? "good" : "warn",sub:[c.configured ? "当前目录" : "候选目录",
                    c.existing_jobs ? "已有作业" : "",temporary ? risk : "",str(c.reason)].filter(Boolean).join(" · "),
                actions:allowed ? [act(install,async () => {
                    if (used) return;
                    if (!await confirm("在 " + name + " 上" + install + "？",[s.title,targetLabel(t),account(plan),path,
                        c.configured ? "将写入此目录并检查程序。" : "将修改该设备的 Helper 目录并安装。",risk].join("\n"),
                        temporary ? "确认使用临时目录并安装" : install)) return;
                    used = true;
                    const response = await s.runtime.submit(["helper","install-at",name,path,"--revision",str(t.revision),
                        "--generation",str(t.target_generation),"--plan-id",planId,"--confirm"],{timeout:180000});
                    s.nav.refresh();
                    await vscode.window.showInformationMessage("已收到安装回执。请核对运行状态。");
                    resultPage(s,name,response);
                },temporary ? "danger" : "primary")] : []};
        });
        return {layout:"preview",icon:"folder",title:"选择安装目录",kicker:s.title + "  /  " + name,status:expired ? "需重新检查" : "目录检查完成",
            summary:strs(relocation.blockers).join("\n"),facts:[["终端账号",account(plan)],["实际 HOME",doc(plan.execution).home],
                ["当前目录",plan.configured_directory],["有效期至",time(plan.expires_at)]],
            actions:[act("重新检查",() => storage(s,t)),act("其他目录",() => storage(s,t,true))],
            sections:[{title:"实测结果",rows:candidates},evidence(plan)]};
    });
}

function resultPage(s: Scope, name: string, response: Doc): void {
    const result = response.result ? doc(response.result) : response;
    s.pages.show("helper-receipt:" + randomUUID(),"Helper · " + name,async () => ({
        icon:"box",title:"Helper · " + name,kicker:s.title,status:result.verified === true ? "已核验" : label(result.state),
        facts:[["终端账号",account(result)],["实际目录",result.resolved_helper_dir ?? result.helper_dir],
            ["运行方式",result.runtime_mode],["可用空间",bytes(result.free_bytes)]],
        actions:[act("返回设备",() => s.nav.open("device",{name}))],sections:[evidence(response)]
    }));
}

export async function helper(s: Scope, data: Doc): Promise<void> {
    const initial = await s.checked(data);
    if (!initial) return;
    const name = str(initial.name);
    let health: Doc = {};
    s.pages.show("helper:" + initial.target_generation,"Helper · " + name,async () => {
        const t = await s.checked({name,reviewed:initial});
        if (!t) throw new Failure("no_target","设备已移除。");
        const available = !!health.helper_dir;
        return {icon:"box",title:"Helper · " + name,kicker:s.title,status:available ?
            (health.space_ready === false ? "空间不足" : "已响应") : "尚未检查",summary:targetLabel(t),
            facts:[["配置目录",doc(t.config).helper_dir ?? "终端账号默认目录"],["最近账号",available ? account(health) : "待检查"],
                ["最近可用空间",available ? bytes(health.free_bytes) : "待检查"]],
            actions:[act("检查 Helper 状态",async () => {
                health = await s.runtime.get(["helper","health",name,...helperBinding(t)],{timeout:50000});
            },"primary"),act("检查目录并安装或更新",() => storage(s,t)),act("指定其他目录",() => storage(s,t,true)),
            act("后台作业",() => jobs(s,{name,reviewed:t}))],
            sections:[{title:"作业存储",note:"使用实际终端账号检查目录。已有作业时保留原目录，受限入口可回到设备页检查登录能力。",
                facts:available ? [["实际目录",health.helper_dir],["最低可用空间",bytes(health.min_free_bytes)],
                    ["单份日志上限",bytes(health.max_log_bytes)]] : []},
                ...(available ? [evidence(health,"查看健康检查结果")] : [])]};
    });
}

async function cleanup(s: Scope, t: Doc, job: string): Promise<void> {
    const name = str(t.name);
    const args = ["helper","cleanup",name,job,...binding(t)];
    const plan = await s.runtime.get(args);
    const [item] = rows(plan.jobs);
    if (plan.applied !== false || plan.scope !== "logs_only" || !item?.eligible || item.job_id !== job) {
        throw new Failure("cleanup_conflict","作业仍在进行、结果未知或清理范围有变化。请先核实该作业。");
    }
    if (await confirm("永久删除作业日志？",[targetLabel(t),job,str(plan.helper_dir),
        "将永久删除这项作业的输出。保留作业号、请求标识和退出状态。删除的内容无法恢复。"].join("\n"),"永久删除此作业日志"))
        await s.runtime.submit([...args,"--apply","--plan-id",identifier(plan.plan_id)]);
}

async function jobLog(s: Scope, t: Doc, id: string, stream: "stdout"|"stderr", offset = 0): Promise<void> {
    const name = str(t.name);
    const page = await s.runtime.get(["job","logs",name,id,...binding(t),"--stream",stream,"--offset",String(offset),
        "--limit","65536"]);
    const next = integer(page.next_offset);
    s.pages.show("job-log:" + randomUUID(),"作业输出 · " + stream,async () => ({
        title:stream === "stdout" ? "标准输出" : "标准错误",kicker:name + "  /  " + id,
        status:page.gap ? "存在输出缺口" : page.eof ? "已读至当前末尾" : "分段读取",
        facts:[["起始字节",page.offset],["下一游标",next],["快照大小",bytes(page.snapshot_size)]],
        sections:[{title:"远端日志",code:str(page.data) || "此段没有可显示的内容。"}],
        actions:[act("从头读取",() => jobLog(s,t,id,stream)),act(page.eof ? "检查新增内容" : "下一段",
            () => jobLog(s,t,id,stream,next),"primary")]
    }));
}

export function jobReport(s: Scope, t: Doc, value: Doc): void {
    const id = identifier(value.job_id), name = str(t.name);
    s.pages.show("job:" + t.target_generation + ":" + id,"后台作业 · " + id,async () => {
        const info = await s.runtime.get(["job","status",name,id,...binding(t)]);
        if (info.job_id !== id) throw new Failure("wrong_receipt","远端作业号与所选记录不符。");
        const done = ["succeeded","failed","cancelled","canceled"].includes(str(info.state));
        if (done && value.request_id) await settle(s,{...info,request_id:value.request_id});
        return {icon:"job",title:"后台作业",caption:"作业 · "+id.slice(0,8),kicker:s.title + "  /  " + name,status:label(info.state),
            summary:done ? "退出状态仅代表远端进程的结果。" : "按原作业号检查远端状态。关闭此页不会结束进程。",
            facts:[["作业编号",id],["退出码",info.exit_code],["结束时间",time(info.finished_at)],["请求编号",value.request_id]],
            actions:[act("标准输出",() => jobLog(s,t,id,"stdout"),"primary"),
                act("标准错误",() => jobLog(s,t,id,"stderr")),
                ...(done ? [act("预览清理日志",() => cleanup(s,t,id),"danger")] :
                    info.state === "running" ? [act("请求取消",async () => {
                        if (await confirm("请求取消远端作业？",[name,id,"已完成的写入无法撤回，取消后仍需复核进程状态。"].join("\n"),
                            "请求取消此作业")) await s.runtime.submit(["job","cancel",name,id,...binding(t)]);
                    },"danger")] : [])],sections:[evidence(info)]};
    });
}

function createJob(s: Scope, t: Doc): void {
    const name = str(t.name);
    form(s,"新建后台作业",name + " · " + targetLabel(t) + "。不要在脚本中粘贴凭据。",[
        {title:"远端执行",fields:[{name:"command",label:"Shell 脚本",required:true,lines:9,wide:true},
            {name:"cwd",label:"远端工作目录",wide:true,hint:"留空沿用终端账号的默认目录"}]}],
    "核对并运行",async v => {
        const args = ["job","start",name,...binding(t),"--script","-"];
        if (v.cwd) args.push("--cwd",v.cwd);
        if (!await confirm("在 " + name + " 运行远端脚本？",[s.title,targetLabel(t),v.cwd || "默认工作目录",
            "此操作会执行脚本，断开连接或关闭窗口后仍可能继续运行。",v.command].join("\n"),"开始后台作业")) return;
        const result = await s.write("job","后台作业 · " + name,args,name,{input:v.command,timeout:90000});
        jobReport(s,t,result);
        return true;
    });
}

export async function jobs(s: Scope, data: Doc): Promise<void> {
    const t = await s.checked(data);
    if (!t) return;
    const name = str(t.name);
    s.pages.show("jobs:" + t.target_generation,"后台作业 · " + name,async () => {
        const results = rows(await s.runtime.read(["job","list",name,...binding(t)]));
        return {icon:"job",layout:"library",title:"后台作业",kicker:s.title + "  /  " + name,status:results.length + " 项",
            actions:[act("新建作业",() => createJob(s,t),"primary"),act("按作业号查询",async () => {
                const id = await ask("输入作业号",name);
                if (id) jobReport(s,t,{job_id:id});
            }),act("查看 Helper",() => helper(s,{name,reviewed:t}))],
            sections:[{title:"此设备的作业",note:results.length ? "" : "此目录尚无作业记录。",
                rows:results.map(item => ({title:str(item.job_id),status:label(item.state),meta:time(item.started_at),
                    actions:[act("查看作业",() => jobReport(s,t,item))]}))}]};
    });
}
