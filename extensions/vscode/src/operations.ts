import {contributedActions} from "./contributions";
import {randomUUID} from "node:crypto";
import {bytes, Doc, doc, Failure, identifier, integer, label, publicData, rows, str, time} from "./model";
import {act, Action, confirm, evidence, Row} from "./ui";
import {form} from "./form";
import {Scope} from "./scope";
import {exportLocal, settle} from "./reports";
import {fromHistory} from "./author";
import {jobReport} from "./jobs";

const pageSize = 25;
function filterHistory(s: Scope, current: Doc): void {
    form(s,"筛选执行记录","基于此宿主的管理器历史。按设备代次过滤可排除同名的其他设备。",[
        {title:"查找范围",fields:[
            {name:"query",label:"名称或编号",initial:current.query,wide:true},
            {name:"kind",label:"操作类型",initial:current.kind,options:[["","全部类型"],["command","命令"],["session","终端"],
                ["job","后台作业"],["transfer","文件传输"],["workflow","常用任务与验证"],["test","交互测试"]]},
            {name:"state",label:"状态",initial:current.state,options:[["","全部状态"],["active","进行中"],["attention","需核实"],
                ["finished","已结束"],["failed","失败"],["unknown","结果未知"]]},
            {name:"name",label:"设备别名",initial:current.name},
            {name:"generation",label:"设备代次",initial:current.generation},
            {name:"source",label:"发起方",initial:current.source,hint:"例如 agent"},
            {name:"days",label:"最近天数",initial:current.days,type:"number",min:1,max:36500}
        ]}],"查找记录",async values => {
        history(s,values);
        return true;
    });
}

export function history(s: Scope, data: Doc, offset = 0): void {
    const filter: Doc = {...data,generation:doc(data.reviewed).target_generation ?? data.generation};
    const args = ["activity","list","--offset",String(offset),"--limit",String(pageSize)];
    for (const [key,flag] of Object.entries({query:"query",name:"target",source:"source",state:"state",kind:"kind",
        generation:"target-generation"})) if (filter[key]) args.push("--" + flag,str(filter[key]));
    if (filter.days) args.push("--since",String(Math.max(0,Math.floor(Date.now()/1000)-Number(filter.days)*86400)));
    s.pages.show("history:" + JSON.stringify(args),"执行记录",async () => {
        const list = await s.runtime.get([...args,"--grouped"]);
        const items = rows(list.items);
        const actions = [act("筛选记录",() => filterHistory(s,filter),"primary"),
            act("按编号找回",() => s.nav.open("recover")),act("Agent 任务记录",() => taskBook(s)),
            act("用回执创建任务",() => fromHistory(s))];
        if (args.length > 6) actions.push(act("清除筛选",() => history(s,{})));
        if (offset > 0) actions.push(act("上一页",() => history(s,filter,Math.max(0,offset-pageSize))));
        if (integer(list.next_offset)>offset) actions.push(act("下一页",() => history(s,filter,integer(list.next_offset))));
        return {layout:"library",icon:"history",title:"执行记录",kicker:s.title,status:integer(list.total) + " 条",actions,
            summary:[filter.query,filter.name,filter.generation,filter.kind ? label(filter.kind) : "",
                filter.state ? label(filter.state) : "",filter.source,filter.days ? "最近 " + filter.days + " 天" : ""].filter(Boolean).join(" · "),
            sections:[{title:items.length ? (offset+1) + " – " + (offset+items.length) + " 条" : "无匹配记录",
                rows:items.map(item => ({
                    key:str(item.id),icon:item.kind==="session" ? "terminal" : item.kind==="transfer" ? "transfer" :
                        item.kind==="test" ? "flask" : item.kind==="workflow" ? "tasks" : "history",
                    title:str(item.label) || label(item.kind) + " · " + (rows(item.targets).map(t => str(t.target_display_name) || str(t.target)).join("、") ||
                        str(item.target_display_name) || str(item.target) || str(item.id)),
                    status:label(item.verdict || item.state),meta:[time(item.updated_at),str(doc(item.source).name),
                        integer(item.operation_count)>1 ? str(item.operation_count)+" 项操作":""].filter(Boolean).join(" · "),
                    actions:[act("查看记录",() => s.nav.open("activity",item)),...(item.workflow_run_id && item.kind !== "workflow" ?
                        [act("所属运行",() => s.nav.open("activity",{kind:"workflow",id:item.workflow_run_id}))] : [])]
                }))}]};
    });
}

async function operationLog(s: Scope, record: Doc, stream: string, offset = 0): Promise<void> {
    const id = identifier(record.id);
    const page = await s.runtime.get(["operation","logs",id,"--stream",stream,"--offset",String(offset),"--limit","65536"]);
    if (page.id !== id || page.stream !== stream) throw new Failure("wrong_receipt","日志与操作编号不一致。");
    const next = integer(page.next_offset);
    s.pages.show("operation-log:" + randomUUID(),"命令日志",async () => ({
        title:stream === "stdout" ? "标准输出" : "标准错误",kicker:str(record.target) + "  /  " + id,
        status:page.gap || page.truncated || page.log_truncated ? "内容存在缺口" : page.eof ? "已到当前末尾" : "分段读取",
        facts:[["请求游标",offset],["实际起点",page.offset],["下一游标",next],["快照长度",bytes(page.snapshot_size)]],
        actions:[act("从头查看",() => operationLog(s,record,stream)),act(page.eof ? "读取新增内容" : "下一段",
            () => operationLog(s,record,stream,next),"primary")],
        sections:[{title:"命令日志",code:str(page.data) || "此段没有输出。"}]
    }));
}

export function operation(s: Scope, data: Doc): void {
    const id = identifier(data.operation_id ?? data.id);
    s.pages.show("operation:" + id,"操作回执 · " + id.slice(0,8),async () => {
        const r = await s.runtime.get(["operation","get",id]);
        if (r.id !== id) throw new Failure("wrong_receipt","回执编号不匹配。");
        await settle(s,r);
        const result = doc(r.result), progress = doc(r.progress), err = doc(r.error);
        const actions: Action[] = [];
        const transfer = r.kind === "transfer";
        const digest = str(result.sha256);
        const active = ["running","queued","pending","preparing"].includes(str(r.state));
        if (r.kind === "exec" || r.kind === "session_exec") actions.push(
            act("标准输出",() => operationLog(s,r,"stdout"),"primary"),act("标准错误",() => operationLog(s,r,"stderr")));
        if (r.session_id) actions.push(act("观察原终端",() => s.nav.open("terminal",{id:r.session_id})));
        if (r.job_id && r.target_generation) actions.push(act("核对原作业",async () => {
            const t = await s.checked({name:r.target,target_generation:r.target_generation});
            if (t) jobReport(s,t,r);
        },"primary"));
        if (transfer) actions.push(act("文件记录",() => s.nav.open("fileHistory")));
        if (r.state === "succeeded" && ["exec","session_exec","transfer"].includes(str(r.kind)))
            actions.push(act("生成任务草稿",() => fromHistory(s,[id])),
                act("请 Agent 起草",() => s.nav.open("consult",{intent:"reuse",refs:{ids:[id]}})));
        actions.push(act("保存脱敏回执",() => exportLocal(s,id,r)));
        const title = transfer ? label(r.direction) : label(r.kind);
        return {icon:r.kind==="transfer" ? "transfer" : "terminal",title:title + " · " + str(r.target),kicker:s.title,status:label(r.state),actions,
            summary:str(err.message) || (r.state === "unknown" ? "未确认最终结果。请核对原记录，不要重复派发。" :
                transfer ? "这里只报告文件传输结果，加载、版本回读和测试各有独立证据。" : ""),
            facts:[["发起方",doc(r.created_by).name],["开始",time(r.created_at)],["结束",time(r.finished_at)],
                ["操作编号",r.id],["请求编号",r.request_id],["设备代次",r.target_generation]],
            sections:[transfer ? {title:"文件与校验",facts:[["宿主路径",r.local_path],["设备路径",r.remote_path],
                ["已传输",bytes(progress.bytes_transferred ?? result.transferred_bytes)],["总计",bytes(progress.total_bytes ?? result.bytes)],
                ["校验方式",str(result.verification,"未确认")],["SHA-256",digest || "尚无摘要"]]} :
                {title:"执行信息",code:str(r.command),facts:[["远端作业",r.job_id],["目录",r.cwd],["退出码",result.exit_code],
                    ["信号",result.exit_signal],["退出证据",label(result.outcome ?? r.state)]]},evidence(r)],
            autoRefresh:active && !r.job_id ? 2000 : undefined};
    });
}

export function taskBook(s: Scope, offset = 0): void {
    s.pages.show("taskbook:" + offset,"Agent 任务记录",async () => {
        const list = await s.runtime.get(["task","search","--limit","25","--offset",String(offset)]);
        const actions = [act("全部执行记录",() => history(s,{}))];
        if (offset) actions.push(act("上一页",() => taskBook(s,Math.max(0,offset-25))));
        if (integer(list.next_offset) > offset) actions.push(act("下一页",() => taskBook(s,integer(list.next_offset))));
        return {layout:"library",icon:"agent",title:"Agent 任务记录",kicker:s.title,status:integer(list.total) + " 项",actions,
            sections:[{title:"已登记的任务",note:integer(list.total) ? "" : "此宿主暂无 Agent 任务记录。",
                rows:rows(list.items).map(r => ({title:str(r.title,r.id as string),status:label(r.state),
                    meta:time(r.updated_at),sub:str(r.target),actions:[act("查看步骤",() => trackedTask(s,r))]}))}]};
    });
}

export function trackedTask(s: Scope, ref: Doc): void {
    const id = identifier(ref.id ?? ref.task_id);
    s.pages.show("tracked:" + id,"任务记录 · " + id,async () => {
        const current = await s.runtime.get(["task","get",id]);
        const steps: Row[] = rows(current.steps).map(step => {
            const receipt = doc(step.resource);
            return {title:str(step.label) || str(step.method),sub:str(step.id),status:label(step.state),
                actions:receipt.operation_id ? [act("打开操作",() => operation(s,receipt))] : []};
        });
        return {title:str(current.title,id),kicker:s.title + "  /  " + id,status:label(current.state),
            facts:[["设备",current.target],["上次变更",time(current.updated_at)]],
            actions:[...await contributedActions(s,"task.actions",{task_id:id}), act("查询原远端作业",async () => {
                if (await confirm("重新查询设备上的作业状态？",id + "\n只读取已登记作业的当前状态。","查询远端作业"))
                    await s.runtime.get(["task","get",id,"--refresh"]);
            }),act("预览清理作业日志",() => cleanup(s,"task",id)),
            act("保存回执",() => exportLocal(s,id,current))],
            sections:[{title:"步骤",rows:steps,sequence:true},evidence(current)]};
    });
}

export async function cleanup(s: Scope, kind: "storage"|"file"|"task", id?: string): Promise<void> {
    const args = [kind,"cleanup"];
    if (kind === "task") args.push(identifier(id));
    if (kind === "file") args.push("--expired-only");
    const title = kind === "storage" ? "本机过期日志" : kind === "file" ? "过期文件暂存" : "远端任务日志";
    const plan = await s.runtime.get(args);
    const planId = identifier(plan.plan_id);
    const jobs = rows(plan.jobs);
    const available = kind === "task" ? !!jobs.length && jobs.every(j => j.eligible === true) :
        (integer(plan.eligible_streams) || integer(plan.eligible_count)) > 0;
    const retained = kind === "task" ? "保留作业号、请求标识和退出结果。不会删除任务记录或共享业务文件。" :
        kind === "file" ? "保留活动或近期文件暂存，不删除源文件和目标文件。" : "保留活动操作、未过期日志和任务回执。";
    let result: Doc | undefined;
    s.pages.show("cleanup:" + randomUUID(),"清理预览",async () => ({
        layout:"preview",icon:"history",title,kicker:s.title,status:result ? "已执行清理" : available ? "预览" : "暂无可清理内容",summary:retained,
        facts:[["日志保留天数",plan.keep_days],["预计释放",plan.eligible_bytes === undefined ? "未提供估算" : bytes(plan.eligible_bytes)],
            ["涉及数量",plan.eligible_streams ?? plan.eligible_count ?? jobs.length],["任务号",id],["设备",plan.target]],
        actions:available && !result ? [act("永久清理" + title,async () => {
            if (result || !await confirm("永久清理" + title + "？",[s.title,id,plan.target,plan.helper_dir,
                ...jobs.map(j => j.job_id),retained,"删除的日志或缓存文件无法恢复。"].filter(Boolean).join("\n"),
                "永久清理" + title)) return;
            result = await s.runtime.submit([...args,"--apply","--expected-plan",planId],{timeout:90000});
        },"danger")] : [],
        sections:[{title:"范围与保留项",code:JSON.stringify(publicData(result ?? plan),null,2)}]
    }));
}
