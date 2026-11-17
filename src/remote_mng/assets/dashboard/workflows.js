"use strict";

(() => {
  const dashboard = window.rmgDashboard, ui = window.rmgWorkflowEditor;
  const space = document.getElementById("workflow-space");
  if (!dashboard || !ui || !space) return;
  const {el, button, field, input, select, details} = ui;
  const page = space.closest("[data-page]"), legacy = document.getElementById("single-command-panel");
  const notice = document.getElementById("workflow-notice");
  const api = (action, body = {}) => dashboard.api("workflows/" + action,"POST",body);
  const panels = {library:"工作流", setup:"使用工作流", edit:"编辑工作流", run:"运行记录", import:"导入工作流", export:"导出工作流", history:"运行记录"};
  const states = {queued:"待执行",running:"运行中",waiting:"需要确认",succeeded:"已完成",partial:"部分完成",failed:"失败",unknown:"结果待核实",skipped:"已跳过",stopped:"已停止"};
  const recoveryKey = "remote-mng.workflow.pending.v1";
  const pageSize = 25;
  let pending = {}, screen = "library", active = !page.hidden, generation = 0, visit = 0, current = null, runId = null, draft = null, libraryOffset = 0;
  let polling = false, runSignature = "", displayedRun = null, historySignature = "", historyOffset = 0, runRead = 0, historyRead = 0;
  try {
    const stored = JSON.parse(sessionStorage.getItem(recoveryKey) || "{}");
    if (stored && typeof stored === "object" && !Array.isArray(stored)) pending = stored;
  } catch { /* Private browsing retains current requests in memory. */ }

  function message(value = "", bad = false) {
    notice.textContent = value;
    notice.hidden = !value;
    notice.className = "notice" + (bad ? " bad" : "");
  }
  function failure(error) { message(error.message || String(error),true); }
  function remember(key, value) {
    if (value) pending[key]=value; else delete pending[key];
    try { sessionStorage.setItem(recoveryKey,JSON.stringify(pending)); } catch { /* Continue with in-memory receipts. */ }
  }
  function id() {
    return "ui-workflow-" + (typeof crypto.randomUUID === "function" ? crypto.randomUUID() : Array.from(crypto.getRandomValues(new Uint8Array(18)),v=>v.toString(16).padStart(2,"0")).join(""));
  }
  function open(name) {
    screen = name; draft = null; runId = null; displayedRun = null; runSignature = ""; historySignature = "";
    generation++; message(); space.replaceChildren(); legacy.hidden = name !== "library"; return generation;
  }
  const live = token => token === generation && active && dashboard.hasToken();
  function heading(title, ...actions) {
    const header = el("div",null,"panel-heading wf-heading");header.append(el("h2",title));
    if (actions.length) {const buttons=el("div",null,"actions");buttons.append(...actions);header.append(buttons);}
    return header;
  }
  function waiting(text = "正在读取…") { return el("p",text,"muted"); }
  function back(label = "返回工作流", handler = () => library()) { return button("← "+label,handler); }
  function retry(token, fn, error) {
    if (live(token)) {failure(error);space.append(button("重新读取",fn));}
  }
  function formatted(value) { return typeof value === "string" ? value : JSON.stringify(value,null,2); }
  function commandList(doc, visible = false) {
    const list=el("ol",null,"wf-command-list");
    for(const step of doc.steps) {
      const line=el("li");
      const action={local:"在项目里执行",remote:"在设备上执行",transfer:"传文件到设备"}[step.kind] || ui.kinds[step.kind];
      const locations=[step.workspace,step.role].filter(Boolean).map(key=>doc.roles.find(r=>r.key===key))
        .filter(r=>r && doc.roles.filter(other=>other.kind===r.kind).length>1).map(r=>r.label);
      const context=[action,...locations].join(" · ");
      const content=[
        step.script?"项目脚本："+step.script:step.action,
        step.kind==="transfer" ? (step.source || "未指定源文件")+" → "+(step.destination || "未指定目的路径") : "",
        step.artifact?"产物："+step.artifact:"",step.cwd?"工作目录："+step.cwd:"",step.expect?"等待："+step.expect:""
      ].filter(Boolean).join("\n");
      const first = content.split("\n")[0];
      if (step.label && ![first,step.action,step.script,ui.kinds[step.kind],action].includes(step.label)) {
        line.append(el("strong",step.label),el("small"," · "+context,"muted"));
      } else line.append(el("small",context,"muted"));
      if(content)line.append(el("pre",content));
      list.append(line);
    }
    return visible ? list : details("查看 "+doc.steps.length+" 个步骤与命令",list);
  }
  function showEditor(rec, definition) {
    const token=open("edit");
    let lastIntent = "", requestId;
    const leave=async()=>{if(!draft?.dirty() || await dashboard.confirm("放弃尚未保存的工作流修改？")) {if(live(token)) rec ? setup(rec.id) : library();}};
    space.append(heading(rec?"编辑工作流":"新建工作流"));
    draft=ui.editor(space,definition,{cancel:leave,error:text=>message(text,true),save:async doc=>{
      try {
        const body = {definition:doc,...(rec?{id:rec.id,revision:rec.revision}:{})};
        const intent = JSON.stringify(body);
        if (intent !== lastIntent) { lastIntent = intent; requestId = id(); }
        const saved=await api("save",{...body,request_id:requestId});
        if(live(token)) {await setup(saved.id);if(screen==="setup"&&current?.id===saved.id)message("工作流已保存。");}
      } catch(error) {if(live(token))failure(error);}
    }});
  }
  function paginate(host, offset, total, change) {
    if (total <= pageSize && !offset) return;
    const nav = el("div", null, "actions");
    const prev = button("上一页", () => change(Math.max(0, offset-pageSize)));
    const next = button("下一页", () => change(offset+pageSize));
    prev.disabled = !offset;
    next.disabled = offset+pageSize >= total;
    nav.append(prev, el("span", (offset+1)+"–"+Math.min(total,offset+pageSize)+" / "+total, "muted"), next);
    host.append(nav);
  }
  async function library(offset=0) {
    const token=open("library");current=null;libraryOffset=offset;
    space.append(heading("我的工作流",button("新建工作流",()=>showEditor(null,ui.blank()),"primary"),button("让 Agent 创建",()=>agentHandoff()),button("导入工作流",beginImport)),waiting());
    try {
      const result=await api("list",{offset,limit:pageSize});if(!live(token))return;
      space.lastChild.remove();
      if (!result.workflows.length) {
        space.append(el("p","还没有保存的工作流。","empty"));
      }
      const list=el("div",null,"wf-library");
      for(const row of result.workflows) {
        const card=el("article",null,"wf-row"),summary=el("div");
        summary.append(el("h3",row.name));if(row.description)summary.append(el("p",row.description));
        summary.append(el("small",row.step_count+" 步","muted"));const use=button("打开",()=>setup(row.id));
        use.dataset.wfUse=row.id;card.append(summary,use);list.append(card);
      }
      space.append(list);
      paginate(space,offset,result.total,library);
      space.append(button("查看运行记录",()=>history(null)));
    } catch(error) {retry(token,()=>library(offset),error);}
  }
  async function agentHandoff(rec = null) {
    const token=open("agent");current=rec;
    const leave=back(rec?"返回流程":"返回工作流",()=>rec?setup(rec.id):library());
    space.append(heading(rec?"让 Agent 修改工作流":"让 Agent 创建工作流",leave));
    const form=el("form",null,"wf-bind-form");
    const goal=input("",rec?"例如：在最后加一步查看设备剩余空间。":"例如：收集项目的版本信息，再到设备上检查磁盘空间。",true);
    goal.required=true;
    const copy=el("button","复制给 Agent","primary");copy.type="submit";copy.disabled=true;
    const fallback=el("div");fallback.hidden=true;
    form.append(field(rec?"要改什么":"想把什么操作做成工作流？",goal),copy,fallback);
    space.append(form);goal.focus();
    let managerHome, cliPrefix, shell, guide;
    try {
      const admin=await dashboard.api("admin");
      managerHome=admin.paths?.home;
      if(!managerHome)throw Error("暂时读不到管理器目录，请重试。");
      cliPrefix=admin.workflow_cli?.argv;
      guide=admin.workflow_cli?.guide;
      if(!Array.isArray(cliPrefix)||!cliPrefix.length||!cliPrefix.every(a=>typeof a==="string"&&a.length))cliPrefix=["rmg"];
      shell=admin.workflow_cli?.system || (managerHome.startsWith("/")?"该目录所在的 Linux／WSL 终端":"Windows PowerShell");
      if(!live(token))return;
      copy.disabled=false;
    } catch(error) { retry(token,()=>agentHandoff(rec),error);return; }
    form.addEventListener("submit",async event=>{
      event.preventDefault();
      const task=goal.value.trim();
      if(!task){goal.focus();return;}
      const target=rec ? "请修改现有工作流 "+JSON.stringify(rec.name)+"（ID "+rec.id+"）。先用 workflow get 读取当前修订号，保存时带上原 ID 和已读取的修订号。" :
        "请根据需求制作一份可复用的 remote-mng 工作流，并保存到工作流库。";
      const argv=[...cliPrefix,"--home",managerHome,"--json"];
      const prompt=[target,"我的需求：",task,"","管理器终端："+shell,"每次调用使用以下起始参数（JSON 数组，后接 workflow 子命令）：",
        JSON.stringify(argv),guide && "工作流格式和保存示例见本机文件 "+guide,
        "根据授权核对项目命令和脚本。用 workflow save 保存，再用 workflow get 读回名称、编号和步骤给我。本次只制作和保存，设备与项目可以等我首次运行时再选。"].filter(line=>line!==undefined).join("\n");
      try {
        await navigator.clipboard.writeText(prompt);
        if(live(token)){fallback.hidden=true;message("已复制。粘贴到你平时使用的 Agent 对话即可。");}
      } catch {
        if(!live(token))return;
        const text=input(prompt,"",true);text.readOnly=true;text.rows=6;
        fallback.replaceChildren(field("复制到 Agent 对话",text));fallback.hidden=false;text.focus();text.select();
        message("浏览器未允许自动复制，请复制已选中的请求。");
      }
    });
  }
  async function setup(workflowId, configure = false) {
    const token=open("setup");current=null;
    space.append(heading(panels.setup,back()),waiting());
    try {
      const [rec,admin]=await Promise.all([api("get",{id:workflowId}),configure?dashboard.api("admin"):{}]);
      if(!live(token))return;current=rec;showSetup(token,rec,admin,configure);
    } catch(error){retry(token,()=>setup(workflowId,configure),error);}
  }
  function showSetup(token,rec,admin,configure) {
    const doc=rec.definition,targets=admin.targets || [];
    space.replaceChildren(heading(rec.name,back(),button("编辑步骤",()=>showEditor(rec,doc)),button("导出分享",()=>exportFlow(rec))));
    if(doc.description)space.append(el("p",doc.description,"muted"));
    space.append(commandList(doc,true));
    const form=el("form",null,"wf-bind-form"),locations=el("div",null,"wf-inputs"),choices=new Map();
    form.noValidate=true;
    locations.append(el("h3","选择运行位置"));
    let busy=false,choosing=configure && doc.roles.length>0;
    for(const role of doc.roles) {
      const saved=rec.bindings[role.key] || "";
      const options = [["","请选择已配置设备"],...targets.map(t=>[t.name,[t.name,t.config?.host].filter(Boolean).join(" · ")])];
      if (saved && role.kind==="device" && !targets.some(t=>t.name===saved)) options.push([saved,saved+" · 已移除"]);
      const control=role.kind==="device" ? select(options,saved) : input(saved,"管理器所在系统的项目绝对路径");
      control.setAttribute("data-wf-role",role.key);control.required=true;choices.set(role.key,control);
      locations.append(field(role.label,control));
      if(role.kind==="workspace" && admin.paths?.home) control.placeholder=admin.paths.home.startsWith("/") ?
        "管理器上的项目目录，如 /home/me/project" : "管理器上的项目目录，如 D:\\projects\\app";
    }
    if(doc.roles.some(r=>r.kind==="device")&&!targets.length) {
      locations.append(el("p","还没有配置设备。","muted"),button("去设备页",()=>document.dispatchEvent(new CustomEvent("rmg:navigate",{detail:"devices"}))));
    }
    const attached=new Set((rec.attachments||[]).map(a=>a.path));
    const needed=doc.requires.filter(p=>!attached.has(p));
    if(needed.length)locations.append(el("p","项目需准备："+needed.join("、"),"muted"));
    const values = () => Object.fromEntries([...choices].map(([key,control])=>[key,control.value.trim()]));
    const changed = bindings => Object.entries(bindings).some(([key,value])=>(rec.bindings[key]||"")!==value);
    async function bind(bindings,reviewDevice=false) {
      const generations = {};
      for (const role of doc.roles.filter(r=>r.kind==="device" && bindings[r.key])) {
        const alias = bindings[role.key];
        const item = targets.find(t=>t.name===alias);
        const pin = reviewDevice || rec.bindings[role.key]!==alias ? item?.target_generation : rec.binding_generations[role.key];
        if (!pin) throw Error("设备列表已变化，请返回工作流列表后重新选择。");
        generations[role.key]=pin;
      }
      const result = await api("bind",{id:rec.id,revision:rec.revision,bindings,expected_target_generations:generations,request_id:id()});
      rec = result;
      if (live(token)) current = result;
    }
    const reconcile=details("设备地址或身份已变更？",button("重新绑定当前选择",async()=>{
        if (busy || !form.reportValidity()) return;
        const bindings=values();
        if (!await dashboard.confirm("核对设备名称和地址后，将本工作流重新绑定到当前选择？") || !live(token)) return;
        busy=true;form.inert=true;
        try { await bind(bindings,true); if(live(token))message("已重新绑定。"); }
        catch(error) { if(live(token))failure(error); }
        finally {busy=false;form.inert=false;bindingsChanged();}
      }),button("重新读取设备列表",()=>setup(rec.id,true)));
    locations.append(reconcile);
    const actions=el("div",null,"actions"),launch=el("button","运行工作流","primary");launch.type="submit";
    const recover=el("div",null,"wf-recovery");
    const saveBindings=button("仅保存绑定",async()=>{
      if(busy || !live(token))return;
      busy=true;form.inert=true;
      try {await bind(values());if(live(token)){choosing=false;message("已保存运行位置。");}}
      catch(error){if(live(token))failure(error);}
      finally{busy=false;form.inert=false;bindingsChanged();}
    });
    const changeLocation=button("更改运行位置",()=>{
      if(!configure)return setup(rec.id,true);
      choosing=!choosing;
      if(!choosing)for(const [key,control] of choices)control.value=rec.bindings[key]||"";
      bindingsChanged();
      if(choosing)choices.values().next().value?.focus();
    });
    const destination=el("p",null,"muted");
    const records=button("查看运行记录",()=>history(rec));
    const delegate=button("让 Agent 修改",()=>agentHandoff(rec));
    function bindingsChanged() {
      const bound=doc.roles.filter(r=>rec.bindings[r.key]);
      destination.textContent=bound.map(r=>r.label+" · "+rec.bindings[r.key]).join("　");
      destination.hidden=choosing || !bound.length;
      locations.hidden=!choosing;
      launch.textContent=choosing?"确认并运行":"运行工作流";
      changeLocation.textContent=choosing?"取消选择":bound.length?"更改运行位置":"选择运行位置";
      changeLocation.hidden=!doc.roles.length;
      records.hidden=choosing;delegate.hidden=choosing;
      saveBindings.hidden=!choosing||!changed(values());
      reconcile.hidden=!doc.roles.some(r=>r.kind==="device" && rec.bindings[r.key]);
    }
    form.addEventListener("input",bindingsChanged);
    form.addEventListener("change",bindingsChanged);
    actions.append(launch,saveBindings,changeLocation,records,delegate);form.append(destination,locations,actions,recover);space.append(form);bindingsChanged();
    function recovery() {
      const rid=pending[rec.id];launch.disabled=busy||Boolean(rid);recover.replaceChildren();if(!rid)return;
      recover.append(el("p","本次提交还没有收到回执。请求编号："+rid));
      recover.append(button("查询本次提交",async()=>{
        try {
          const run=await api("request-get",{id:rec.id,request_id:rid});
          if(!live(token)||pending[rec.id]!==rid)return;
          remember(rec.id,null);viewRun(run.id,rec,run);
        } catch(error){if(live(token))failure(error);}
      }),button("结束这次查询",async()=>{
        if(await dashboard.confirm("结束查询会保留已有运行记录。准备重新运行前，请先核对这次是否已经执行。")&&live(token)&&pending[rec.id]===rid){remember(rec.id,null);recovery();}
      }));
    }
    recovery();form.addEventListener("submit",async event=>{
      event.preventDefault();if(!live(token)||busy||pending[rec.id])return;
      if(!choosing && doc.roles.some(r=>!rec.bindings[r.key])) {
        if(!configure){setup(rec.id,true);return;}
        choosing=true;bindingsChanged();
        [...choices.values()].find(control=>!control.value)?.focus();
        return;
      }
      if(!form.reportValidity())return;
      const startedVisit=visit,rid=id();
      const bindings=values();
      busy=true;form.inert=true;message();launch.textContent="正在提交…";
      try {
        if(changed(bindings)) {
          await bind(bindings);
        }
        if(!live(token)||startedVisit!==visit)return;
        remember(rec.id,rid);
        const run=await api("run",{id:rec.id,revision:rec.revision,request_id:rid});
        if(pending[rec.id]===rid)remember(rec.id,null);
        if(live(token))viewRun(run.id,rec,run);
      } catch(error) {
        if (["target_binding_changed","workflow_conflict","workflow_binding_required","workflow_workspace_required","workflow_revision_conflict","invalid_workflow_package","invalid_workflow_step","invalid_workflow"].includes(error.code) && pending[rec.id]===rid) remember(rec.id,null);
        if(live(token))failure(error);
      } finally {
        busy=false;form.inert=false;launch.textContent="运行工作流";recovery();bindingsChanged();
      }
    });
  }
  async function history(rec,offset=0) {
    historyOffset=offset;
    const token=open("history");current=rec;space.append(heading(rec?"运行记录 · "+rec.name:"所有工作流的运行记录",back(rec?"返回流程":"返回工作流",()=>rec?setup(rec.id):library())));
    const list=el("div",null,"wf-library");list.id="wf-history";space.append(list);await refreshHistory(token);
  }
  async function refreshHistory(token) {
    const read=++historyRead;
    try{
      const result=await api("runs",{...(current?{id:current.id}:{}),offset:historyOffset,limit:pageSize});
      if(!live(token)||screen!=="history"||read!==historyRead)return;
      const list=document.getElementById("wf-history"),signature=JSON.stringify([result.total,result.runs]);
      if(signature===historySignature)return; historySignature=signature; list.replaceChildren();
      for(const run of result.runs){
        const row=el("article",null,"wf-row"),summary=el("div");
        summary.append(el("strong",run.name),el("p",(states[run.state]||run.state)+" · "+new Date(run.created_at*1000).toLocaleString()+" · "+run.id,"muted"));
        row.append(summary,button("查看",()=>viewRun(run.id,current)));list.append(row);
      }
      if(!result.runs.length)list.append(el("p","暂无运行记录。","empty"));
      paginate(list,historyOffset,result.total,n=>history(current,n));
    }catch(error){if(live(token)&&read===historyRead)failure(error);}
  }
  function viewRun(rid,rec,loaded=null) {
    const token=open("run");current=rec;runId=rid;
    space.append(heading("运行记录",back("返回记录",()=>history(rec))),el("div",null,"wf-run"));
    if(loaded&&loaded.id===rid)paintRun(token,loaded);else refreshRun(token);
  }
  async function refreshRun(token) {
    const wanted=runId,read=++runRead;try{
      const run=await api("status",{run_id:wanted});if(live(token)&&read===runRead&&runId===wanted&&run.id===wanted)paintRun(token,run);
    }catch(error){if(live(token)&&read===runRead)failure(error);}
  }
  function paintRun(token,run) {
    const signature=JSON.stringify(run);if(signature===runSignature)return;
    runSignature=signature;displayedRun=run;
    const box=space.querySelector(".wf-run"), opened=new Set([...box.querySelectorAll("details[open]")].map(d=>d.dataset.step));
    box.replaceChildren(el("h3",run.name),el("p",(states[run.state]||run.state)+" · "+run.id));
    async function mutate(action, extra, trigger) {
      if(!live(token)||runId!==run.id||trigger.disabled)return;trigger.disabled=true;
      try{await api(action,{run_id:run.id,...extra});if(live(token)&&runId===run.id)await refreshRun(token);}
      catch(error){if(live(token))failure(error);}
      finally{trigger.disabled=false;}
    }
    const list=el("ol",null,"wf-editor-list");
    for(const step of run.steps||[]){
      const item=el("li");item.append(el("strong",step.label),el("small"," · "+(states[step.state]||step.state),"muted"));
      if(step.instruction)item.append(el("p",step.instruction));
      const evidence=[step.output,step.evidence,step.error,step.reason,step.resource].filter(v=>v!=null&&v!=="").map(formatted).join("\n");
      if(evidence){const section=details("查看输出与依据",el("pre",evidence));section.dataset.step=step.id;section.open=opened.has(step.id);item.append(section);}
      if(step.state==="waiting")item.append(button("确认并继续",e=>mutate("approve",{step_id:step.id},e.currentTarget),"primary"));
      if(step.resource?.session_id)item.append(button("打开此终端",()=>document.dispatchEvent(new CustomEvent("rmg:select-session",{detail:{id:step.resource.session_id}}))));
      list.append(item);
    }
    box.append(list);
    if(["running","waiting"].includes(run.state))box.append(button("停止后续步骤",async e=>{
      const trigger=e.currentTarget;
      if(await dashboard.confirm("停止派发后续步骤？已启动的操作仍需按其运行记录核实。"))await mutate("stop",{},trigger);
    }));
    box.append(button("刷新状态",()=>refreshRun(token)));
  }

  function bytesToBase64(bytes) {
    const parts=[]; for(let i=0;i<bytes.length;i+=8192)parts.push(String.fromCharCode(...bytes.subarray(i,i+8192)));
    return btoa(parts.join(""));
  }
  async function saveDownload(result) {
    const bytes=Uint8Array.from(atob(result.content_b64),s=>s.charCodeAt(0));
    const hash=Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",bytes)),v=>v.toString(16).padStart(2,"0")).join("");
    if(bytes.length!==result.size||hash!==result.sha256)throw Error("下载内容与导出校验不一致，请重新导出。");
    return new Blob([bytes],{type:result.name.endsWith(".zip")?"application/zip":"application/json"});
  }
  function exportFlow(rec) {
    const token=open("export");current=rec;const doc=rec.definition, attachments=new Set((rec.attachments||[]).map(a=>a.path));
    space.append(heading("导出分享",back("返回流程",()=>setup(rec.id))),el("h3",doc.name));
    const form=el("form",null,"wf-bind-form");let busy=false,version=rec.revision;
    const mode=select([["flow","只分享工作流"],["bundle","同时打包脚本"]],"flow");mode.id="wf-export-mode";
    form.append(field("分享内容",mode));
    const scripts=el("div",null,"wf-inputs");scripts.hidden=true;
    const roles=doc.roles.filter(r=>r.kind==="workspace");
    const owners=new Map();
    const checks=doc.requires.map(path=>{
      const sources = new Set();
      for (const step of doc.steps) {
        if (step.script===path) {
          const key=step.kind==="local"?step.role:step.workspace;
          if (key) sources.add(key);
        } else if (step.kind==="transfer" && step.source===path) {
          sources.add(step.workspace);
        }
      }
      owners.set(path,sources);
      const check=el("input");check.type="checkbox";check.checked=true;check.value=path;
      const names=roles.filter(r=>sources.has(r.key)).map(r=>r.label);
      const origin=attachments.has(path)?"已有附件":names.join("、");
      const label=el("label",null,"wf-check");label.append(check,el("span",path+(origin?"（"+origin+"）":"")));scripts.append(label);return check;
    });
    const role=select(roles.map(r=>[r.key,r.label]),roles[0]?.key||"");
    const source=el("div",null,"wf-inputs"), roleChoice=field("其余脚本来自哪个项目",role);
    source.append(roleChoice);
    const projects=roles.map(r=>{
      const control=input(rec.bindings[r.key],"管理器所在系统的项目绝对路径");
      const item=field(roles.length===1?"读取脚本的项目目录":r.label,control);
      source.append(item);
      return {key:r.key,control,item};
    });
    const conflict=el("p",null,"advice");
    conflict.setAttribute("role","status");
    scripts.append(source,conflict);
    if(!checks.length)scripts.append(el("p","这份工作流没有列出脚本。可在「编辑步骤」选择项目脚本或填写所需文件。","muted"));
    function sources(paths) {
      const required=new Set();
      const ambiguous=[];
      let fallback=false;
      for(const path of paths.filter(p=>!attachments.has(p))) {
        const keys=owners.get(path);
        if(keys.size===1)required.add([...keys][0]);
        else if(keys.size>1)ambiguous.push(path);
        else {fallback=true;required.add(role.value);}
      }
      return {required,fallback,ambiguous};
    }
    function options(){
      scripts.hidden=mode.value!=="bundle";
      const {required,fallback,ambiguous}=sources(checks.filter(c=>c.checked).map(c=>c.value));
      conflict.hidden=!ambiguous.length;
      conflict.textContent=ambiguous.length ? "多个项目使用同一路径："+ambiguous.join("、")+"。请为不同文件使用不同的项目相对路径，或取消勾选。" : "";
      save.disabled=!scripts.hidden && ambiguous.length>0;
      source.hidden=!required.size;
      roleChoice.hidden=!fallback||roles.length<2;
      for(const project of projects)project.item.hidden=!required.has(project.key);
    }
    mode.addEventListener("change",options);scripts.addEventListener("change",options);
    form.append(scripts,commandList(doc),el("p","分享前请核对命令和脚本中手填的地址或口令。设备绑定、凭据配置和运行记录留在本机。","muted"));
    const save=el("button","下载工作流文件","primary");save.type="submit";form.append(save);space.append(form);options();
    form.addEventListener("submit",async event=>{
      event.preventDefault();if(busy||!live(token))return;message();
      const selected=mode.value==="bundle"?checks.filter(c=>c.checked).map(c=>c.value):[];
      if(mode.value==="bundle"&&!selected.length){message("请选择至少一个脚本，或改选「只分享工作流」。",true);return;}
      const {required,fallback,ambiguous}=sources(selected);
      if(ambiguous.length)return;
      const bindings={...rec.bindings};
      for(const key of required) {
        const value=projects.find(p=>p.key===key)?.control.value.trim();
        if(!value){message("请填写读取所选脚本的项目目录。",true);return;}
        bindings[key]=value;
      }
      const startedVisit=visit;busy=true;form.inert=true;
      try{
        if([...required].some(key=>bindings[key]!==rec.bindings[key])){
          const rebound=await api("bind",{id:rec.id,revision:version,bindings,expected_target_generations:rec.binding_generations,request_id:id()});
          version=rebound.revision;rec=rebound;
        }
        if(!live(token)||visit!==startedVisit)return;
        const result=await api("export",{id:rec.id,revision:version,scripts:selected,...(fallback?{workspace_role:role.value}:{})});
        const blob=await saveDownload(result);if(!live(token)||visit!==startedVisit)return;
        const url=URL.createObjectURL(blob),link=el("a");link.href=url;link.download=result.name;document.body.append(link);link.click();link.remove();
        setTimeout(()=>URL.revokeObjectURL(url),2000);message("已导出 "+result.name+"。");
      }catch(error){if(live(token))failure(error);}finally{busy=false;form.inert=false;}
    });
  }
  function beginImport() {
    const token=open("import");current=null;
    space.append(heading("导入同事的工作流",back()),el("p","选择 .rmg-flow.json 或包含脚本的 .rmg-flow.zip 文件。","muted"));
    const picker=el("input");picker.type="file";picker.accept=".json,.zip";picker.id="wf-import-file";space.append(field("工作流文件",picker));
    const preview=el("div",null,"wf-import-preview");space.append(preview);let ticket=0;
    picker.addEventListener("change",async()=>{
      const seq=++ticket,file=picker.files[0];preview.replaceChildren();message();if(!file)return;
      if(file.size>1048576){message("分享文件超过 1 MiB，请让制作者减少附带的脚本。",true);return;}
      const valid=()=>live(token)&&seq===ticket;
      try{
        const encoded=bytesToBase64(new Uint8Array(await file.arrayBuffer()));if(!valid())return;
        const result=await api("import-preview",{content_b64:encoded});if(!valid())return;
        const doc=result.definition;preview.append(el("h3",doc.name),el("p",doc.description),commandList(doc));
        if(doc.roles.length)preview.append(el("p","首次运行时选择："+doc.roles.map(r=>r.label).join("、")));
        if(result.scripts.length){
          const content=el("div");for(const s of result.scripts)content.append(details(s.path+" · "+s.size+" B",el("pre",s.content)));
          preview.append(details("查看随包的 "+result.scripts.length+" 个脚本",content));
        }
        if(result.missing.length)preview.append(el("p","接收方项目需自备："+result.missing.join("、"),"muted"));
        const requestKey="import:"+result.sha256, requestId=pending[requestKey]||id();
        const accept=button("导入为副本",async()=>{
          if(!valid()||accept.disabled)return;accept.disabled=true;picker.disabled=true;remember(requestKey,requestId);
          try{
            const saved=await api("import",{content_b64:encoded,sha256:result.sha256,request_id:requestId});
            remember(requestKey,null);if(valid()){await setup(saved.id);if(screen==="setup"&&current?.id===saved.id)message("工作流已导入。");}
          }catch(error){if(valid())failure(error);}
          finally{accept.disabled=false;picker.disabled=false;}
        },"primary");preview.append(accept);
      }catch(error){if(valid())failure(error);}
    });
  }
  document.addEventListener("rmg:view-changed",event=>{
    const visible=(event.detail?.view||event.detail)==="operations";if(visible!==active)visit++;active=visible;
    if(!active||!dashboard.hasToken())return;
    if(screen==="library")library();
    else if(screen==="history")history(current,historyOffset);
    else if(screen==="run"&&runId)refreshRun(generation);
    else if(screen==="setup"&&!current)library();
  });
  document.addEventListener("rmg:select-workflow-run",event=>{
    if (active && event.detail?.id) viewRun(event.detail.id,null);
  });
  window.addEventListener("focus",()=>{
    if(active && screen==="library" && dashboard.hasToken())library(libraryOffset);
  });
  document.addEventListener("rmg:before-navigate",event=>{
    if(event.detail?.from==="operations"&&draft?.dirty())event.detail.confirmations.push(dashboard.confirm("工作流尚未保存。离开后，本页草稿会保留到关闭网页。"));
  });
  setInterval(async()=>{
    if(polling||!active||document.hidden||!dashboard.hasToken())return;
    polling=true;
    try{
      if(screen==="run"&&runId&&(!displayedRun||["waiting","running"].includes(displayedRun.state)))await refreshRun(generation);
      if(screen==="history")await refreshHistory(generation);
    }finally{polling=false;}
  },3000);
  if(active&&dashboard.hasToken())library();
})();
