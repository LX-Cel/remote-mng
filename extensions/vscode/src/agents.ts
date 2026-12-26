import {randomUUID} from "node:crypto";
import {Doc, doc, Failure, identifier, label, required, rows, str, strs, time} from "./model";
import {act, Action, ask, choice, confirm, evidence, pick} from "./ui";
import {form} from "./form";
import {Scope} from "./scope";
import {editTask} from "./author";

const purpose: Record<string,string> = {launch:"检查交互终端启动",test:"验证 Agent 回传",create:"创建任务草稿",
    edit:"修改任务草稿",reuse:"从回执起草任务",failure:"分析本次运行",terminal:"分析终端片段"};
const modeName = (mode: unknown) => mode === "interactive" ? "交互方式" : "直接调用";
const active = (state: unknown) => state === "running" || state === "starting";

async function profile(s: Scope, previous?: Doc): Promise<void> {
    const command = await ask("选择本机 Agent 程序","仅输入命令名或绝对路径，切勿在此处填写访问凭据。",str(previous?.command));
    if (!command) return;
    const check = await s.runtime.get(["agent","profile","inspect",command]);
    const fingerprint = required(check.fingerprint,"程序指纹");
    const fixed = [s.title,check.environment,check.username,command,check.path,check.target,"程序指纹 " + fingerprint]
        .filter(Boolean).join("\n");
    form(s,previous ? "核对自定义程序" : "添加本机 Agent",fixed,[{title:"程序设置",fields:[
        {name:"name",label:"显示名称",required:true,initial:previous?.name ?? check.suggested_name ?? command},
        {name:"mode",label:"调用方式",initial:previous?.mode,options:[["batch","直接调用"],["interactive","终端交互"]]},
        {name:"cwd",label:"工作目录",wide:true,initial:previous?.cwd,help:"指定此宿主上的私人目录，先核实目录内容。"},
        {name:"timeout",label:"超时（秒）",type:"number",min:1,initial:previous?.timeout ?? 180},
        {name:"output",label:"返回格式",initial:previous?.output,options:[["auto","自动"],["json","JSON"],["text","文本"]]}
    ]},{title:"固定参数与环境变量",advanced:true,fields:[
        {name:"batch",label:"直接调用参数",wide:true,initial:previous?.batch_args,help:"可留空以使用标准输入。切勿加入密钥。"},
        {name:"interactive",label:"交互参数",wide:true,initial:previous?.interactive_args},
        {name:"vars",label:"透传的环境变量名",initial:strs(previous?.env_names).join("\n"),lines:3,
            help:"每行一个名称。调用程序将能读取对应的本机变量值。"}]}],"核对程序与权限",async v => {
        const args = ["agent","profile","save",command,"--fingerprint",fingerprint,"--confirm","--direct",
            "--name",str(v.name),"--mode",str(v.mode),"--output",str(v.output),"--batch-args="+str(v.batch),
            "--interactive-args="+str(v.interactive)];
        if (previous) args.push("--id",identifier(previous.id));
        if (v.timeout) args.push("--timeout",v.timeout);
        if (v.cwd) args.push("--cwd",v.cwd);
        for (const key of str(v.vars).split("\n").filter(Boolean)) {
            if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(key)) throw new Failure("invalid_field","请只填写环境变量名称。");
            args.push("--env-name",key);
        }
        if (!await confirm("信任并保存此程序？",[fixed,v.cwd,v.batch,v.interactive,v.vars,
            "此后仍需单独核对每次调用的内容。"].filter(Boolean).join("\n"),"保存已核对的程序")) return;
        await s.runtime.submit(args);
        s.pages.refresh();
        return true;
    });
}

async function changeProfile(s: Scope, p: Doc, action: string): Promise<void> {
    const title = action === "remove" ? "移除程序配置" : "设为默认程序";
    if (await confirm(title + "？",[s.title,p.name,p.path,action === "remove" ?
        "将从此宿主的 Agent 列表中移除自定义配置。程序文件保留。" : "下次选择时会优先列出此程序。"].join("\n"),title))
        await s.runtime.submit(["agent","profile",action,identifier(p.id),"--confirm"]);
}

export function agents(s: Scope): void {
    s.pages.show("agents","本机 Agent",async () => {
        const [catalog,list] = await Promise.all([s.runtime.get(["agent","profile","list"]),s.runtime.get(["agent","run","list"])]);
        return {layout:"settings",icon:"agent",title:"本机 Agent",kicker:s.title,status:str(catalog.environment),
            summary:"已安装的 Agent 可以通过原会话直接调用 rmg。这里单独启动本机程序，可能将核对过的内容发到模型服务并产生费用。",
            actions:[act("起草任务",() => consult(s,{intent:"create"}),"primary"),act("添加自定义程序",() => profile(s)),
                act("检查 Skill 和 MCP",() => s.nav.open("integrations"))],sections:[
                {title:"可用程序",rows:rows(catalog.profiles).map(p => ({
                    title:str(p.name),status:!p.available ? "不可用" : p.verified ? "已验证回传" : "尚未验证回传",
                    sub:str(p.path) || str(p.reason),meta:[p.id === catalog.default_id ? "默认程序" : "",modeName(p.mode)].filter(Boolean).join(" · "),
                    actions:[...(p.available ? [act("预览回传测试",() => consult(s,{intent:"test",profile:p})),
                        act("核对交互启动",() => consult(s,{intent:"launch",profile:p})),
                        ...(p.id !== catalog.default_id ? [act("设为默认",() => changeProfile(s,p,"default"))] : [])] : []),
                        ...(!p.builtin ? [act("重新核对",() => profile(s,p)),act("移除",() => changeProfile(s,p,"remove"),"danger")] : [])]
                }))},
                {title:"此管理器的调用",note:"只有保留原调用凭据的工作区可读取详情和请求停止。",
                    rows:rows(list.runs).map(r => ({title:str(purpose[str(r.intent)],"Agent 调用"),status:label(r.state),
                        meta:time(r.started_at),sub:str(r.id),actions:[act("查看状态",() => agentReport(s,r))]}))}]};
    });
}

async function startAgent(s: Scope, plan: Doc): Promise<void> {
    const preview = identifier(plan.preview_id);
    const ticket = identifier(plan.request_id);
    const entry = await s.journal.begin("agent","本机 Agent · " + str(plan.name),[preview]);
    const key = s.ownerKey(entry.id);
    try {
        await s.secrets.store(key,ticket);
        if (await s.secrets.get(key) !== ticket) throw new Error();
    } catch {
        await s.journal.settle(entry,{state:"rejected"});
        throw new Failure("storage_error","无法保护原调用凭据，因此没有启动程序。");
    }
    try {
        const result = await s.runtime.submit(["agent","run","start",preview,"--request-id","-","--confirm"],
            {input:JSON.stringify({request_id:ticket}),timeout:60000});
        await s.secrets.store(s.ownerKey("map-" + identifier(result.id)),entry.id);
        await s.journal.settle(entry,result);
        agentReport(s,{id:identifier(result.id),locator:entry.id});
    } catch {
        throw new Failure("agent_unconfirmed","尚未取得启动回执。请从执行记录中找回原调用，不要再次启动。");
    } finally { s.nav.refresh(); }
}

export async function consult(s: Scope, data: Doc): Promise<void> {
    const intent = str(data.intent);
    if (!Object.hasOwn(purpose,intent)) throw new Failure("invalid_arguments","请选择明确的调用用途。");
    const title = purpose[intent]!;
    let p = doc(data.profile);
    if (!p.id) {
        const list = await s.runtime.get(["agent","profile","list"]);
        const selected = await pick("为「" + title + "」选择程序",rows(list.profiles).filter(p => p.available)
            .sort((a,b) => Number(b.id === list.default_id)-Number(a.id === list.default_id))
            .map(p => choice(str(p.name),p,modeName(p.mode),str(p.path))));
        if (!selected) return;
        p = selected;
    }
    const mode = intent === "launch" ? "interactive" : await pick("选择调用方式",strs(p.modes).map(m =>
        choice(modeName(m),m,m === "batch" ? "批准启动时一并发送" : "启动后另行确认发送")));
    if (!mode) return;
    const goal = intent === "test" || intent === "launch" ? "" :
        await ask(title,"输入需要完成的目标。下一页核对实际发送的上下文，请勿填写秘密。");
    if (goal === undefined) return;
    const refs = doc(data.refs);
    const plan = await s.runtime.get(["agent","run","preview",intent,"--profile",identifier(p.id),"--mode",mode,
        "--context-stdin"],{input:JSON.stringify({goal,refs})});
    if (plan.mode !== mode || !plan.request_id || !plan.preview_id) throw new Failure("invalid_response","调用预览不完整。");
    let used = false;
    const send = mode === "batch" ? "启动并发送" : "只启动交互程序";
    s.pages.show("agent-preview:" + randomUUID(),"核对 Agent 调用",async () => ({
        layout:"preview",icon:"agent",title,kicker:s.title,status:used ? "请查看原调用" : "尚未调用",tone:"warn",
        summary:"程序可能访问工作目录、调用外部服务并产生费用。请核对下面的程序、参数和将发送的全部内容。",
        facts:[["程序",plan.name],["可执行文件",plan.path],["工作目录",plan.cwd || "程序默认目录"],
            ["方式",modeName(mode)],["透传变量名",strs(plan.env_names).join("、") || "无"]],
        actions:used ? [] : [act(send,async () => {
            if (used || !await confirm(send + "？",[s.title,title,plan.path,plan.cwd,
                mode === "batch" ? "核对过的内容将交给该程序，可能外发和产生费用。" :
                    "程序可联网或产生费用。发送已核对的需求还需单独确认。"].filter(Boolean).join("\n"),send)) return;
            used = true;
            await startAgent(s,plan);
        },"primary")],
        sections:[{title:"启动参数",code:JSON.stringify(plan.argv,null,2)},
            {title:"将发送的完整内容",code:str(plan.prompt) || "启动测试无需求内容。"},
            ...(plan.context ? [{title:"包含的上下文",code:str(plan.context)}] : [])]
    }));
}

export function agentReport(s: Scope, ref: Doc): void {
    const id = identifier(ref.id);
    let after = 0, output = "";
    s.pages.show("agent:" + id,"Agent 调用",async () => {
        const entries = (await s.journal.list()).filter(e => e.kind === "agent");
        const locator = str(ref.locator) || await s.secrets.get(s.ownerKey("map-" + id));
        const entry = entries.find(e => e.id === locator || e.resource === id);
        const owner = entry ? await s.secrets.get(s.ownerKey(entry.id)) : undefined;
        const cursor = after;
        const r = owner ? await s.runtime.get(["agent","run","get",id,"--owner","-","--after",String(cursor)],
            {input:JSON.stringify({owner})}) : await s.runtime.get(["agent","run","get",id]);
        if (r.id !== id) throw new Failure("wrong_receipt","调用编号不匹配。");
        if (entry && !active(r.state)) await s.journal.settle(entry,r);
        if (owner && cursor === after && Number(r.cursor)>=after) {
            after = Number(r.cursor);
            output = (output + str(r.output)).slice(-1048576);
        }
        const actions: Action[] = [];
        const name = str(purpose[str(r.intent)],"Agent 调用");
        const result = doc(r.result);
        if (owner && r.state === "succeeded" && result.kind === "draft" && result.definition)
            actions.push(act("检查并编辑草稿",() => editTask(s,result),"primary"));
        if (owner && active(r.state) && !r.status_only) {
            const agentAction = async (verb: string, additional: string[] = [], data: Doc = {}) =>
                s.runtime.submit(["agent","run",verb,id,"--owner","-",...additional],{input:JSON.stringify({owner,...data})});
            if (r.mode === "interactive" && r.state === "running") {
                if (!r.sent && r.intent !== "launch") actions.push(act("发送已批准的需求",async () => {
                    if (await confirm("发送已核对的内容？",[id,r.name,r.goal,"内容可能外发，调用可能产生费用。"].join("\n"),
                        "确认发送")) await agentAction("send");
                },"primary"));
                actions.push(act("输入一行",async () => {
                    const line = await ask("向本机 Agent 输入一行","请勿输入口令、令牌或其他秘密。");
                    if (!line || !await confirm("发送此行并回车？",[id,r.name,line,"这可能批准程序提出的请求或向外部服务发送内容。"].join("\n"),
                        "发送这一行")) return;
                    await agentAction("input",["--confirm","--input-id",randomUUID(),"--file","-"],{data:line+"\r"});
                }));
                if (r.intent === "launch") actions.push(act("确认启动完成",async () => {
                    if (await confirm("已看到程序启动界面？",id + "\n结束本次启动测试，不代表已验证模型回传。","确认并结束"))
                        await agentAction("finish",["--confirm"]);
                }));
                else if (r.intent !== "test" && r.delivered) actions.push(act("登记手动回传",() =>
                    form(s,"登记回传内容",name + " · " + id,[{title:"已核对的答复",fields:[
                        {name:"answer",label:"原程序返回的结果 JSON",lines:9,required:true}]}],"核对回传",async v => {
                            if (!await confirm("按这份答复结束本次调用？",id + "\n仍会校验内容，不会保存或运行任务。","登记结果")) return;
                            await agentAction("finish",["--confirm","--file","-"],{text:v.answer});
                            return true;
                        })));
            }
            actions.push(act("停止调用",async () => {
                if (await confirm("停止此 Agent 进程？",id + "\n已经发送的内容无法撤回，已发生的费用不会取消。","停止此调用"))
                    await agentAction("cancel");
            },"danger"));
        }
        return {icon:"agent",title:name,kicker:s.title,status:label(r.state),actions,
            summary:r.status_only ? "这里只能查看状态，内容与操作权限属于原调用方。" :
                (r.sent && !r.delivered && r.mode === "interactive" ? "尚未确认输入送达，请勿补发。" : str(doc(r.error).message ?? r.error)),
            facts:[["调用编号",id],["程序",r.name],["开始",time(r.started_at)],["方式",modeName(r.mode)],
                ["需求",r.sent ? "已派发" : "未发送"],["回传",r.manual ? "人工登记" : r.result ? "已取得" : "尚无结果"]],
            sections:[...(result.text ? [{title:"答复",code:str(result.text)}] : []),
                ...(output ? [{title:"程序输出",code:output}] : []),
                ...(result.definition ? [evidence(result.definition,"检查建议的定义")] : []),
                ...(r.diagnosis ? [evidence(r.diagnosis,"查看诊断")] : [])],
            autoRefresh:active(r.state) ? 2000 : undefined};
    });
}
