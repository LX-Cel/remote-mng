import {randomUUID} from "node:crypto";
import {Doc, doc, Failure, identifier, label, required, rows, str, strs, time} from "./model";
import {act, Action, ask, choice, confirm, evidence, pick} from "./ui";
import {form} from "./form";
import {lookup} from "./journal";
import {Scope} from "./scope";
import {editTask} from "./author";

const purpose: Record<string,string> = {launch:"检查交互终端启动",test:"验证 Agent 回传",create:"创建任务草稿",
    edit:"修改任务草稿",reuse:"从回执起草任务",failure:"分析本次运行",terminal:"分析终端片段"};
const modeName = (mode: unknown) => mode === "interactive" ? "交互方式" : "直接调用";
const active = (state: unknown) => state === "running" || state === "starting";

async function profile(s: Scope, previous?: Doc): Promise<void> {
    const command = await ask("选择本机 Agent 程序","仅输入命令名或绝对路径，切勿在此处填写访问凭据。",str(previous?.command));
    if (!command) return;
    const [check,catalog] = await Promise.all([s.runtime.get(["agent","profile","inspect",command]),
        s.runtime.get(["agent","profile","list"])]);
    const useShell = check.shell_candidate && !(previous?.command===command && previous.use_shell===false);
    if (!useShell && !check.available) throw new Failure("invalid_field",str(check.reason,"没有找到此程序。"));
    const fingerprint = required(check.fingerprint,"程序指纹");
    const fixed = [s.title,check.environment,check.username,command,check.path,check.target,
        useShell ? "保存和启动时加载本机 " + check.shell + " 配置" : "",
        "程序指纹 " + fingerprint,"保存后允许以当前账户运行该程序，每次调用前仍需核对发送内容。"]
        .filter(Boolean).join("\n");
    form(s,previous ? "核对自定义程序" : "添加本机 Agent",fixed,[{title:"启动设置",advanced:true,fields:[
        {name:"name",label:"显示名称",required:true,initial:previous?.name ?? check.suggested_name ?? command},
        {name:"mode",label:"调用方式",initial:previous?.mode || "interactive",options:[["interactive","终端交互"],["batch","直接调用"]]},
        {name:"cwd",label:"工作目录",wide:true,initial:previous?.cwd,help:"指定此宿主上的私人目录，先核实目录内容。"},
        {name:"timeout",label:"超时（秒）",type:"number",min:1,initial:previous?.timeout ?? 300},
        {name:"output",label:"返回格式",initial:previous?.output,options:[["auto","自动"],["json","JSON"],["text","文本"]]},
        {name:"preferred",label:"用作默认 Agent",initial:catalog.default_id || previous ? "keep" : "yes",
            options:[["yes","设为默认"],["keep","保持当前设置"]]}
    ]},{title:"固定参数与环境变量",advanced:true,fields:[
        {name:"batch",label:"直接调用参数",wide:true,initial:previous?.batch_args,help:"可留空以使用标准输入。切勿加入密钥。"},
        {name:"interactive",label:"交互参数",wide:true,initial:previous?.interactive_args},
        {name:"vars",label:"透传的环境变量名",initial:strs(previous?.env_names).join("\n"),lines:3,
            help:"每行一个名称。调用程序将能读取对应的本机变量值。"}]}],"信任并保存此程序",async v => {
        const args = ["agent","profile","save",command,"--fingerprint",fingerprint,"--confirm",
            "--name",str(v.name),"--mode",str(v.mode),"--output",str(v.output),"--batch-args="+str(v.batch),
            "--interactive-args="+str(v.interactive)];
        if (!useShell) args.push("--direct");
        if (v.preferred==="yes") args.push("--set-default");
        if (previous) args.push("--id",identifier(previous.id));
        if (v.timeout) args.push("--timeout",v.timeout);
        if (v.cwd) args.push("--cwd",v.cwd);
        for (const key of str(v.vars).split("\n").filter(Boolean)) {
            if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(key)) throw new Failure("invalid_field","请只填写环境变量名称。");
            args.push("--env-name",key);
        }
        await s.runtime.submit(args);
        s.pages.refresh();
        return true;
    });
}

async function changeProfile(s: Scope, p: Doc, action: string): Promise<void> {
    if (action === "remove" && !await confirm("移除程序配置？",
        [s.title,p.name,p.path,"移除自定义配置并取消其默认设置，保留程序文件。"].filter(Boolean).join("\n"),"移除程序配置")) return;
    await s.runtime.submit(["agent","profile",action,identifier(p.id),"--confirm"]);
    s.pages.refresh();
}

export function agents(s: Scope): void {
    s.pages.show("agents","本机 Agent",async () => {
        const [catalog,list] = await Promise.all([s.runtime.get(["agent","profile","list"]),s.runtime.get(["agent","run","list"])]);
        const known = rows(catalog.profiles).filter(p=>p.available || !p.builtin || p.id === catalog.default_id);
        const available = known.filter(p=>p.available);
        return {layout:"settings",icon:"agent",title:"本机 Agent",kicker:s.title,status:str(catalog.environment),
            actions:[...(available.length ? [act("让 Agent 创建",() => consult(s,{intent:"create"}),"primary")] : []),
                act("添加 Agent",() => profile(s),available.length ? "quiet" : "primary"),
                act("接入 Skill 和 MCP",() => s.nav.open("integrations"))],sections:[
                {title:"本机程序",rows:known.map(p => ({
                    title:str(p.name),status:!p.available ? "请重新核对" : p.id===catalog.default_id?"默认":
                        p.id===catalog.suggested_id?"自动选用":modeName(p.mode),
                    sub:p.available ? modeName(p.mode) : str(p.reason),
                    actions:[...(p.available && p.id !== catalog.default_id && p.id !== catalog.suggested_id ?
                        [act("设为默认",() => changeProfile(s,p,"default"))] : []),
                        ...(!p.builtin ? [act(p.available?"编辑":"重新核对",() => profile(s,p))] : [])]
                }))},
                ...(rows(list.runs).length ? [{title:"最近的调用",
                    rows:rows(list.runs).map(r => ({title:str(purpose[str(r.intent)],"Agent 调用"),status:label(r.state),
                        meta:time(r.started_at),sub:str(r.name),actions:[act("查看状态",() => agentReport(s,r))]}))}] : []),
                ...(known.length ? [{title:"程序路径与诊断",collapsed:true,rows:known.map(p=>({
                    title:str(p.name),sub:str(p.path)||str(p.reason),
                    status:p.verified ? "已验证回传" : p.launched?"已确认启动":"",
                    actions:[...(p.available ? [act("验证回传",() => consult(s,{intent:"test",profile:p})),
                        act("测试启动",() => consult(s,{intent:"launch",profile:p}))] : []),
                        ...(!p.builtin ? [act("移除配置",() => changeProfile(s,p,"remove"),"danger")] : [])]
                }))}] : [])]};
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
    let rejected = false;
    try {
        const input = JSON.stringify({request_id:ticket});
        let result: Doc;
        try {
            result = await s.runtime.submit(["agent","run","start",preview,"--request-id","-","--confirm"],
                {input,timeout:60000});
        } catch (error) {
            // Only a proven pre-dispatch failure closes a ticket without a receipt.
            if (error instanceof Failure && error.details.business_input === "not_sent" && error.details.outcome !== "unknown") {
                rejected = true;
                await s.journal.settle(entry,{state:"rejected"});
                throw error;
            }
            s.active();
            result = await s.runtime.get(lookup(entry),{input,timeout:5000});
        }
        s.active();
        if (!result.id || result.profile_id !== plan.profile_id || result.intent !== plan.intent || result.mode !== plan.mode)
            throw new Failure("wrong_receipt","返回的 Agent 调用与预览不符。");
        await s.secrets.store(s.ownerKey("map-" + identifier(result.id)),entry.id);
        await s.journal.settle(entry,result);
        agentReport(s,{id:identifier(result.id),locator:entry.id});
    } catch (error) {
        if (rejected || error instanceof Failure && error.code === "wrong_receipt") throw error;
        throw new Failure("agent_unconfirmed","尚未取得启动回执。请从执行记录中找回原调用，不要再次启动。");
    } finally { s.nav.refresh(); }
}

export async function consult(s: Scope, data: Doc): Promise<void> {
    const intent = str(data.intent);
    if (!Object.hasOwn(purpose,intent)) throw new Failure("invalid_arguments","请选择明确的调用用途。");
    const title = purpose[intent]!;
    let p = doc(data.profile);
    let mode = "";
    if (!p.id) {
        const list = await s.runtime.get(["agent","profile","list"]);
        const available = rows(list.profiles).filter(p => p.available);
        if (!available.length) return profile(s);
        const preferred = str(list.default_id) || str(list.suggested_id) ||
            (available.length===1 ? str(available[0]?.id) : "");
        const automatic = available.find(v => v.id === preferred);
        if (automatic) p = automatic;
        else {
            const selected = await pick("为「" + title + "」选择程序",
                available.map(item=>choice(str(item.name),item,modeName(item.mode),str(item.path))));
            if (!selected) return;
            p=selected;
        }
    }
    mode = intent === "launch" ? "interactive" : required(p.mode,"调用方式");
    const goal = intent === "test" || intent === "launch" ? "" :
        await ask(title,"输入需要完成的目标。下一页核对实际发送的上下文，请勿填写秘密。");
    if (goal === undefined) return;
    const refs = doc(data.refs);
    const preview = async (p:Doc, mode:string) => {
        const plan = await s.runtime.get(["agent","run","preview",intent,"--profile",identifier(p.id),"--mode",mode,
            "--context-stdin"],{input:JSON.stringify({goal,refs})});
        if (plan.mode !== mode || !plan.request_id || !plan.preview_id || (p.signature && plan.signature !== p.signature))
            throw new Failure("invalid_response","Agent 或调用方式已变更，请重新核对。");
        return plan;
    };
    let plan = await preview(p,mode);
    let used = false;
    const key = "agent-preview:" + randomUUID();
    s.pages.show(key,"核对 Agent 调用",async () => ({
        layout:"preview",icon:"agent",title,kicker:s.title,status:used ? "请查看原调用" : "尚未调用",tone:"warn",
        summary:"程序可能访问工作目录、调用外部服务并产生费用。请核对下面的程序、参数和将发送的全部内容。",
        facts:[["程序",plan.name],["可执行文件",plan.path],["工作目录",plan.cwd || "程序默认目录"],
            ["方式",modeName(mode)],["透传变量名",strs(plan.env_names).join("、") || "无"]],
        actions:used ? [] : [act(mode === "batch" ? "启动并发送" : "只启动交互程序",async () => {
            if (used) return;
            used = true;
            await startAgent(s,{...plan,profile_id:p.id,intent});
        },"primary"),...(intent==="launch" ? [] : [act("更改程序或调用方式",async () => {
            if (used) return;
            const list=await s.runtime.get(["agent","profile","list"]);
            const choiceMade = await pick("更改程序或调用方式",rows(list.profiles).filter(item => item.available)
                .flatMap(item=>strs(item.modes).map(key=>choice(str(item.name),{item,key},modeName(key),str(item.path)))));
            if (!choiceMade || used) return;
            const next = await preview(choiceMade.item,choiceMade.key);
            if (used) return;
            plan=next;
            mode=choiceMade.key;
            p=choiceMade.item;
        })])],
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
