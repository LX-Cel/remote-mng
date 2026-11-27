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
  const states = {queued:"排队中",running:"进行中",waiting:"需要确认",succeeded:"已完成",partial:"部分完成",failed:"失败",unknown:"结果待核实",skipped:"已跳过",stopped:"已停止"};
  const recoveryKey = "remote-mng.workflow.pending.v1";
  const pageSize = 25;
  let pending = {}, screen = "library", active = !page.hidden, generation = 0, visit = 0, current = null, runId = null, draft = null, libraryOffset = 0;
  let polling = false, runSignature = "", displayedRun = null, historySignature = "", historyOffset = 0, runRead = 0, historyRead = 0;
  let setupId = null, refreshLocations = null;
  let stopLog = null;
  let libraryRead = 0, librarySignature = "", runReturnOffset = 0;
  const runWrites = new Set();
  try {
    const stored = JSON.parse(sessionStorage.getItem(recoveryKey) || "{}");
    if (stored && typeof stored === "object" && !Array.isArray(stored)) pending = stored;
  } catch { /* Private browsing retains current requests in memory. */ }

  function message(value = "", bad = false) {
    if (notice.textContent === value && notice.hidden === !value && notice.classList.contains("bad") === bad) return;
    notice.textContent = value;
    notice.hidden = !value;
    notice.className = "notice" + (bad ? " bad" : "");
    notice.setAttribute("role", bad ? "alert" : "status");
    if (value) window.rmgMotion?.reveal(notice, "status");
  }
  function failure(error) { message(error.message || String(error),true); }
  function remember(key, value) {
    if (value) pending[key]=value; else delete pending[key];
    try { sessionStorage.setItem(recoveryKey,JSON.stringify(pending)); } catch { /* Continue with in-memory receipts. */ }
  }
  function id() {
    return "ui-workflow-" + (typeof crypto.randomUUID === "function" ? crypto.randomUUID() : Array.from(crypto.getRandomValues(new Uint8Array(18)),v=>v.toString(16).padStart(2,"0")).join(""));
  }
  function repeatableWrite(action) {
    let prior, requestId;
    return body=>{
      const intent=JSON.stringify(body);
      if(intent!==prior){prior=intent;requestId=id();}
      return api(action,{...body,request_id:requestId});
    };
  }
  function currentBinding(saved) {
    if(saved.duplicate&&saved.revision!==saved.request_revision)
      throw Object.assign(Error("位置已保存，之后有人修改了工作流。请查看最新版本。"),{code:"workflow_revision_conflict"});
    return saved;
  }
  function open(name) {
    const changed = screen !== name;
    const restoreFocus = space.contains(document.activeElement);
    if (stopLog) {stopLog();stopLog=null;}
    setupId = null; refreshLocations = null;
    screen = name; draft = null; runId = null; displayedRun = null; runSignature = ""; historySignature = "";
    const token = ++generation;
    message(); space.replaceChildren(); legacy.hidden = name !== "library";
    if (changed) queueMicrotask(() => {
      if (!live(token)) return;
      const title = space.querySelector(".wf-heading h2");
      window.rmgMotion?.reveal(title, "content");
      if (restoreFocus && document.activeElement === document.body && title) {
        title.tabIndex = -1;
        title.focus({preventScroll: true});
      }
    });
    return token;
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
  function commandList(doc, visible = false, bindings = {}, plan = null, priorRun = null) {
    const list=el("ol",null,"wf-command-list");
    const reviewed = new Map((plan?.steps || []).map(row => [row.id,row]));
    for(const spec of doc.steps) {
      const step = {...spec,...reviewed.get(spec.id)};
      const line=el("li");
      const action={local:"运行命令",remote:"运行命令",transfer:"传文件"}[step.kind] || ui.kinds[step.kind];
      const place=k=>ui.locationName(doc,k,bindings);
      const location=step.kind==="transfer"?(step.source_location||place(step.from_role||step.workspace))+" → "+(step.location||place(step.role)):step.location||(step.role?place(step.role):"");
      const multiline=step.action?.includes("\n")&&["local","remote"].includes(step.kind);
      const context=[action,location,...(multiline?[step.command_mode==="checked"?"逐行检查":"整段 Shell 脚本"]:[])].filter(Boolean).join(" · ");
      const content=[
        step.script?"项目脚本："+step.script:ui.readable(doc,step.action),
        step.kind==="transfer" ? ui.readable(doc,step.source)+" → "+(step.destination_dir || step.destination || "未指定目的路径") : "",
        step.kind==="transfer"?(step.overwrite?"每次运行都允许覆盖同名文件":"同名文件内容不同时，暂停并询问"):"",
        step.produces||step.artifact?"输出文件："+(step.produces||step.artifact):"",step.cwd?"工作目录："+step.cwd:"",step.expect?"等待："+step.expect:""
      ].filter(Boolean).join("\n");
      const first = content.split("\n")[0];
      if (step.label && ![first,step.action,step.script,ui.kinds[step.kind],action].includes(ui.readable(doc,step.label))) {
        line.append(el("strong",ui.readable(doc,step.label)),el("small"," · "+context,"muted"));
      } else line.append(el("small",context,"muted"));
      if(content)line.append(el("pre",content));
      const before=priorRun?.steps.find(s=>s.id===step.id);
      if(before && ["succeeded","failed","unknown"].includes(before.state)){
        const repeat = step.needs.length ? "本次满足执行条件时会重新执行。" : "本次会重新执行。";
        line.append(el("small","上次"+states[before.state]+"，"+repeat,"wf-replay-note"));
      }
      list.append(line);
    }
    return visible ? list : details("查看 "+doc.steps.length+" 个步骤与命令",list);
  }
  async function showEditor(rec, definition, initialIssue = null, priorRun = null) {
    const token=open("edit");
    const write=repeatableWrite("save"), writeBinding=repeatableWrite("bind");
    const leave=async()=>{if(!draft?.dirty() || await dashboard.confirm("放弃尚未保存的工作流修改？")) {if(live(token)) rec ? setup(rec.id,false,priorRun) : library();}};
    const loading=waiting("正在读取执行环境…");
    space.append(heading(rec?"编辑工作流":"新建工作流"),loading);
    const controller=new AbortController(), timer=setTimeout(()=>controller.abort(),5000);
    const read=path=>dashboard.api(path,"GET",{}, {},false,controller.signal);
    const [admin,authoring]=await Promise.allSettled([read("admin"),read("workflows/authoring")]);
    clearTimeout(timer);
    if(token!==generation)return;
    loading.remove();
    if(admin.status==="rejected")message("未取得已配置设备。仍可使用待绑定的环境保存工作流。",true);
    const places={bindings:rec?.bindings||{},generations:rec?.binding_generations||{},
      targets:admin.value?.targets||[],system:authoring.value?.system};
    draft=ui.editor(space,definition,{places,initialIssue,confirm:dashboard.confirm,cancel:leave,error:text=>message(text,true),save:async (doc,locations)=>{
      try {
        const body = {definition:doc,...(rec?{id:rec.id,revision:rec.revision}:{})};
        const saved=await write(body);
        if(live(token)) {
          let boundError;
          const conflict=saved.duplicate && saved.revision!==saved.request_revision;
          if(locations && !conflict && (Object.entries(locations.bindings).some(([k,v])=>saved.bindings[k]!==v) ||
              Object.keys(saved.bindings).some(k=>!locations.bindings[k]) ||
              Object.entries(locations.expected_target_generations).some(([k,v])=>saved.binding_generations[k]!==v))) {
            try {currentBinding(await writeBinding({id:saved.id,revision:saved.revision,...locations}));}
            catch(error){boundError=error;}
          }
          if(!live(token))return;
          if(boundError){
            await setup(saved.id,true,priorRun,{details:boundError.details,attempted:locations,
              message:"工作流已保存。请核对运行位置后再运行："+boundError.message});
          }else{
            await setup(saved.id,false,priorRun);
            if(screen==="setup"&&current?.id===saved.id)message(conflict?"原保存请求已完成，现已显示最新版本。":"工作流已保存。");
          }
        }
      } catch(error) {
        if(live(token)){
          failure(error);
          if(error.code==="workflow_revision_conflict")reload.hidden=false;
        }
        return error;
      }
    }});
    const reload=button("查看最新版本",leave);
    reload.hidden=true;space.append(reload);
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
    let host = space.querySelector("#wf-library-results");
    let status = space.querySelector("#wf-library-status");
    const mounted = screen === "library" && Boolean(host);
    if (!mounted) {
      open("library"); current = null; librarySignature = "";
      host = el("div"); host.id = "wf-library-results";
      status = el("div", null, "wf-library-status"); status.id = "wf-library-status";
      status.setAttribute("role", "status");
      space.append(heading("我的工作流",button("新建工作流",()=>showEditor(null,ui.blank()),"primary"),button("让 Agent 创建",()=>agentHandoff()),button("导入工作流",beginImport)),host,status);
    }
    const token = generation, read = ++libraryRead;
    const wanted = () => live(token) && read === libraryRead;
    if (!mounted || offset !== libraryOffset) status.textContent = "正在读取工作流…";
    libraryOffset = offset;
    try {
      const result=await api("list",{offset,limit:pageSize});if(!wanted())return;
      if (!result.workflows.length && offset > 0 && offset >= result.total) {
        return library(Math.max(0, Math.floor((result.total - 1) / pageSize) * pageSize));
      }
      status.textContent = "";
      const signature = JSON.stringify([offset, result.total, result.workflows]);
      if (signature === librarySignature) return;
      librarySignature = signature;
      const focus = host.contains(document.activeElement) ? document.activeElement.dataset.wfUse : null;
      if (!result.workflows.length) {
        host.replaceChildren(el("p","还没有保存的工作流。","empty"));
      } else {
        host.replaceChildren();
      }
      const list=el("div",null,"wf-library");
      for(const row of result.workflows) {
        const card=el("article",null,"wf-row"),summary=el("div");
        summary.append(el("h3",row.name));if(row.description)summary.append(el("p",row.description));
        summary.append(el("small",row.step_count+" 步","muted"));const use=button("打开",()=>setup(row.id));
        use.dataset.wfUse=row.id;card.append(summary,use);list.append(card);
      }
      host.append(list);
      paginate(host,offset,result.total,library);
      host.append(button("查看运行记录",()=>history(null)));
      if (focus) [...list.querySelectorAll("[data-wf-use]")].find(control => control.dataset.wfUse === focus)?.focus({preventScroll: true});
    } catch(error) {
      if (wanted()) status.replaceChildren(el("p", "无法读取工作流。 " + error.message), button("重新读取工作流", () => library(offset)));
    }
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
    let context;
    try {
      context=await dashboard.api("workflows/authoring");
      if(token!==generation)return;
      copy.disabled=false;
    } catch(error) {
      if(token===generation){failure(error);copy.disabled=false;}
    }
    goal.addEventListener("input",()=>{fallback.hidden=true;message();});
    form.addEventListener("submit",async event=>{
      event.preventDefault();
      const task=goal.value.trim();
      if(!task){goal.focus();return;}
      if(!live(token) || copy.disabled)return;
      copy.disabled=true;
      try {
        if(!context)context=await dashboard.api("workflows/authoring");
      } catch(error) {
        if(live(token))failure(error);
        copy.disabled=false;return;
      }
      if(!live(token)){copy.disabled=false;return;}
      const target=rec ? "请修改现有工作流 "+JSON.stringify(rec.name)+"（ID "+rec.id+"）。先用 workflow get 读取当前修订号，保存时带上原 ID 和已读取的修订号。" :
        "请根据需求制作一份可复用的 remote-mng 工作流，并保存到工作流库。";
      const argv=[...context.argv,"--home",context.home,"--json"];
      const prompt=[target,"我的需求：",task,"","管理器终端："+context.system,"每次调用使用以下起始参数（JSON 数组，后接 workflow 子命令）：",
        JSON.stringify(argv),"工作流格式和保存示例见本机文件 "+JSON.stringify(context.guide),
        "根据授权核对项目命令和脚本。用 workflow save 保存，再用 workflow get 读回名称、编号和步骤给我。本次只制作和保存，设备与项目可以等我首次运行时再选。"].join("\n");
      try {
        await navigator.clipboard.writeText(prompt);
        if(live(token)){fallback.hidden=true;message("已复制。粘贴到你平时使用的 Agent 对话即可。");}
      } catch {
        if(!live(token))return;
        const text=input(prompt,"",true);text.readOnly=true;text.rows=6;
        fallback.replaceChildren(field("复制到 Agent 对话",text));fallback.hidden=false;text.focus();text.select();
        message("浏览器未允许自动复制，请复制已选中的请求。");
      } finally {copy.disabled=false;}
    });
  }
  async function setup(workflowId, configure = false, priorRun = null, issue = null) {
    const token=open(configure?"locations":"setup");current=null;setupId=workflowId;
    space.append(heading(panels.setup,back()),waiting());
    try {
      const rec=await api("get",{id:workflowId});
      if(!live(token))return;
      if(!configure || !rec.definition.roles.length){showDetails(rec,false,priorRun);return;}
      const needsDevice=rec.definition.roles.some(role=>role.kind==="device");
      const [context,admin]=await Promise.all([
        dashboard.api("workflows/authoring"),needsDevice?dashboard.api("admin"):Promise.resolve({})
      ]);
      if(live(token)){current=rec;showLocations(token,rec,context,admin.targets || [],priorRun,issue);}
    } catch(error){retry(token,()=>setup(workflowId,configure,priorRun,issue),error);}
  }

  function showDetails(rec, runAfterBind = false, priorRun = null) {
    const token=open("setup");current=rec;
    const doc=rec.definition;
    space.append(heading(rec.name,back(),button("编辑步骤",()=>showEditor(rec,doc,null,priorRun)),button("导出分享",()=>exportFlow(rec))));
    if(doc.description)space.append(el("p",doc.description,"muted"));
    const commands=commandList(doc,true,rec.bindings,null,priorRun);
    space.append(commands);
    const bound=doc.roles.filter(role=>rec.bindings[role.key]);

    const actions=el("div",null,"actions");
    const launch=button("运行工作流",()=>start(),"primary");
    actions.append(launch);
    if(doc.roles.length)actions.append(button(bound.length?"更改运行位置":"选择运行位置",()=>setup(rec.id,true,priorRun)));
    actions.append(button("查看运行记录",()=>history(rec)),button("让 Agent 修改",()=>agentHandoff(rec)));
    const recover=el("div",null,"wf-recovery"), review=el("div",null,"wf-run-preview");
    space.append(actions,review,recover);
    let submitting=false;
    function issue(error){
      failure(error);review.replaceChildren();
      const problem=error.details||{};
      if(problem.field==="workspace" && problem.role){
        review.append(button("修改项目目录",()=>setup(rec.id,true,priorRun,error)));
      }else if(doc.steps.some(s=>s.id===problem.step_id)){
        const edit=button("修改第 "+(doc.steps.findIndex(s=>s.id===problem.step_id)+1)+" 步",
          ()=>showEditor(rec,doc,{...problem,message:error.message},priorRun));
        edit.dataset.wfEditStep=problem.step_id;review.append(edit);
      }
    }
    function recovery(){
      const rid=pending[rec.id];
      launch.disabled=submitting||Boolean(rid);recover.replaceChildren();
      if(!rid)return;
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
    async function start(reviewed=false){
      if(!live(token)||submitting||pending[rec.id])return;
      if(doc.roles.some(role=>!rec.bindings[role.key])){await setup(rec.id,true,priorRun);return;}
      if((doc.version>=2||priorRun)&&!reviewed){
        const startedVisit=visit;
        submitting=true;launch.disabled=true;message();
        try{
          const plan=await api("preflight",{id:rec.id,revision:rec.revision});
          if(!live(token)||startedVisit!==visit)return;
          const rows=commandList(doc,true,rec.bindings,plan,priorRun);
          const dismiss=()=>{review.replaceChildren();launch.hidden=false;commands.hidden=false;};
          const confirm=button("确认并运行",()=>{dismiss();start(true);},"primary");
          const title=priorRun?"用当前版本开始新运行":"核对本次运行";
          review.replaceChildren(el("h3",title),rows,confirm,button("取消运行",()=>{dismiss();launch.focus();}));
          commands.hidden=true;launch.hidden=true;confirm.focus();
        }catch(error){if(live(token))issue(error);}
        finally{submitting=false;recovery();}
        return;
      }
      const rid=id(),startedVisit=visit;
      submitting=true;launch.disabled=true;launch.textContent="正在提交…";message();
      remember(rec.id,rid);
      try {
        const run=await api("run",{id:rec.id,revision:rec.revision,request_id:rid});
        if(pending[rec.id]===rid)remember(rec.id,null);
        if(live(token)&&visit===startedVisit)viewRun(run.id,rec,run);
      } catch(error) {
        const rejected=["target_binding_changed","workflow_conflict","workflow_binding_required","workflow_workspace_required",
          "workflow_revision_conflict","invalid_workflow_package","invalid_workflow_step","invalid_workflow"];
        if((rejected.includes(error.code)||error.details?.business_input==="not_sent")&&pending[rec.id]===rid)remember(rec.id,null);
        if(live(token)){
          issue(error);
          if(["workflow_conflict","workflow_revision_conflict"].includes(error.code))recover.before(button("查看最新版本",()=>setup(rec.id,false,priorRun)));
        }
      } finally {
        submitting=false;launch.textContent="运行工作流";recovery();
      }
    }
    recovery();
    if(runAfterBind)start();
  }

  function showLocations(token,rec,context,targets,priorRun,issue) {
    const doc=rec.definition, choices=new Map();
    const devices=doc.roles.filter(role=>role.kind==="device");
    const reselect=new Set();
    const write=repeatableWrite("bind");
    let busy=false, reading=false, read=0;
    const preview=el("div");
    space.replaceChildren(heading(rec.name,back()),preview);
    const form=el("form",null,"wf-bind-form");
    form.noValidate=true;
    form.append(el("h3","选择运行位置"));
    const deviceOptions=rows=>[["","请选择已配置设备"],...rows.map(t=>[t.name,[t.name,t.config?.host].filter(Boolean).join(" · ")])];
    for(const role of doc.roles){
      const saved=(issue?.attempted?.bindings||rec.bindings)[role.key]||"";
      let control;
      if(role.kind==="device"){
        const current=targets.find(item=>item.name===saved);
        const generation=(issue?.attempted?.expected_target_generations||rec.binding_generations)[role.key];
        if(saved&&(!current||generation!==current.target_generation))reselect.add(role.key);
        const selected=reselect.has(role.key)?"":saved;
        control=select(deviceOptions(targets),selected);
      } else {
        control=input(saved,context.home.startsWith("/")?"例如 /home/me/project":"例如 D:\\projects\\app");
      }
      control.required=true;control.dataset.wfRole=role.key;choices.set(role.key,control);
      form.append(field(role.label,control));
      if(role.kind==="workspace")form.append(el("small","管理器 · "+context.system,"muted"));
    }
    const addDevice=button("去设备页",()=>document.dispatchEvent(new CustomEvent("rmg:navigate",{detail:"devices"})));
    const noDevices=el("div");
    noDevices.append(el("p","还没有配置设备。","muted"),addDevice);
    noDevices.hidden=!devices.length||Boolean(targets.length);form.append(noDevices);
    const attached=new Set((rec.attachments||[]).map(a=>a.path));
    const needed=doc.requires.filter(path=>!attached.has(path));
    if(needed.length)form.append(el("p","项目需准备："+needed.join("、"),"muted"));
    const values=()=>Object.fromEntries([...choices].map(([key,control])=>[key,control.value.trim()]));
    const changed=()=>Object.entries(values()).some(([key,value])=>(rec.bindings[key]||"")!==value||reselect.has(key)&&value);
    async function bind(reviewDevice){
      const bindings=values(),generations={};
      for(const role of doc.roles.filter(r=>r.kind==="device"&&bindings[r.key])){
        const alias=bindings[role.key], target=targets.find(t=>t.name===alias);
        const generation=reviewDevice||reselect.has(role.key)||rec.bindings[role.key]!==alias?target?.target_generation:rec.binding_generations[role.key];
        if(!generation)throw Error("设备列表已变化，请重新读取并选择设备。");
        generations[role.key]=generation;
      }
      const body={id:rec.id,revision:rec.revision,bindings,expected_target_generations:generations};
      return currentBinding(await write(body));
    }

    const launch=el("button",doc.version>=2?"核对本次运行":"确认并运行","primary");launch.type="submit";
    const save=button("仅保存绑定",()=>apply("save"));
    save.hidden=!changed();
    const update=()=>{save.hidden=!changed();preview.replaceChildren(commandList(doc,true,values()));};
    update();
    form.addEventListener("input",update);form.addEventListener("change",update);
    if(devices.length)refreshLocations=async()=>{
      const attempt=++read, origin=visit;
      reading=true;launch.disabled=true;save.disabled=true;
      try {
        const admin=await dashboard.api("admin");
        if(!live(token)||origin!==visit||attempt!==read)return;
        const next=admin.targets;
        let invalid=false;
        for(const role of devices){
          const control=choices.get(role.key), alias=control.value;
          const before=targets.find(item=>item.name===alias), after=next.find(item=>item.name===alias);
          const changedDevice=Boolean(alias)&&(!after||before?.target_generation!==after.target_generation);
          if(changedDevice)reselect.add(role.key);
          const selected=changedDevice?"":alias;
          const options=select(deviceOptions(next),selected);
          control.replaceChildren(...options.children);control.value=selected;
          invalid ||= changedDevice;
        }
        targets=next;noDevices.hidden=Boolean(next.length);retryDevices.hidden=true;reading=false;
        launch.disabled=false;save.disabled=false;update();
        message(invalid?"设备地址或身份已变化，请重新选择运行设备。":"");
      } catch(error) {
        if(live(token)&&origin===visit&&attempt===read){
          failure(error);
          retryDevices.hidden=false;
        }
      }
    };
    const retryDevices=button("重试读取设备",()=>{retryDevices.hidden=true;refreshLocations();});
    retryDevices.hidden=true;form.append(retryDevices);
    if(doc.roles.some(role=>role.kind==="device"&&rec.bindings[role.key])){
      form.append(details("设备地址或身份已变更？",button("重新绑定当前选择",()=>apply("review")),
        button("重新读取设备列表",()=>refreshLocations())));
    }
    const actions=el("div",null,"actions");actions.append(launch,save,button("取消选择",()=>setup(rec.id,false,priorRun)));
    async function apply(mode){
      if(!live(token)||busy||reading || (mode!=="save"&&!form.reportValidity()))return;
      const startedVisit=visit;
      busy=true;form.inert=true;message();
      try{
        if(mode==="review"&&!await dashboard.confirm("核对设备名称和地址后，将本工作流重新绑定到当前选择？"))return;
        if(!live(token)||startedVisit!==visit)return;
        const saved=(changed()||mode==="review")?await bind(mode==="review"):rec;
        if(!live(token)||startedVisit!==visit)return;
        showDetails(saved,mode==="run",priorRun);
        if(mode!=="run")message(mode==="review"?"已重新绑定。":"已保存运行位置。");
      }catch(error){
        if(live(token)) {
          if(error.code==="workflow_revision_conflict")retry(token,()=>setup(rec.id,true,priorRun),error);
          else {
            failure(error);form.inert=false;
            ui.focusField(choices.get(error.details?.role),error.message);
          }
        }
      }finally{busy=false;form.inert=false;}
    }
    form.addEventListener("submit",event=>{event.preventDefault();apply("run");});
    form.append(actions);space.append(form);
    if(reselect.size)message("设备地址或身份已变化，请重新选择运行设备。");
    const focus=[...choices.values()].find(control=>!control.value)||choices.values().next().value;
    if(issue?.message){
      message(issue.message,true);ui.focusField(choices.get(issue.details?.role)||focus,issue.details?.role?issue.message:null);
    }else focus?.focus();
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
        row.dataset.state=run.state;
        summary.append(el("strong",run.name),el("p",(states[run.state]||run.state)+" · "+new Date(run.created_at*1000).toLocaleString()+" · "+run.id,"muted"));
        if(run.issue){
          const issue=run.issue;
          summary.append(el("p",["第 "+issue.step_number+" 步",issue.label,issue.location,issue.reason].filter(Boolean).join(" · "),"wf-history-issue"));
        }
        if(run.conflict){
          summary.append(el("p",["第 "+run.conflict.step_number+" 步","等待选择是否覆盖",
            run.conflict.destination_location,run.conflict.destination_path].filter(Boolean).join(" · "),"wf-history-issue"));
        }
        row.append(summary,button(run.conflict?"处理同名文件":"查看",()=>viewRun(run.id,current)));list.append(row);
      }
      if(!result.runs.length)list.append(el("p","暂无运行记录。","empty"));
      paginate(list,historyOffset,result.total,n=>history(current,n));
    }catch(error){if(live(token)&&read===historyRead)failure(error);}
  }
  function viewRun(rid,rec,loaded=null) {
    runReturnOffset = screen === "history" ? historyOffset : screen === "log" ? runReturnOffset : 0;
    const offset = runReturnOffset;
    const token=open("run");current=rec;runId=rid;
    space.append(heading("运行记录",back("返回记录",()=>history(rec,offset))),el("div",null,"wf-run"));
    if(loaded&&loaded.id===rid)paintRun(token,loaded);
    refreshRun(token);
  }
  async function refreshRun(token) {
    const wanted=runId,read=++runRead;try{
      const run=await api("status",{run_id:wanted});
      if(live(token)&&read===runRead&&runId===wanted&&run.id===wanted){paintRun(token,run);return run;}
    }catch(error){if(live(token)&&read===runRead)failure(error);}
  }
  function openLog(run,step,reference) {
    const rec=current,token=open("log");
    const diag=step.diagnostic,host=el("div",null,"wf-log");
    space.append(heading("第 "+diag.step_number+" 步的原日志",back("返回这次运行",()=>viewRun(run.id,rec))),
      el("p",[run.name,diag.location].filter(Boolean).join(" · "),"muted"),host);
    const stream=diag.stream_sizes?.stderr>0 || step.evidence?.stderr || reference.kind==="job" ? "stderr" : "stdout";
    stopLog=ui.logViewer(host,reference,stream,()=>live(token));
  }
  function diagnosticCard(run,step,spec,actions) {
    const d=step.diagnostic,n=d.step_number,card=el("section",null,"wf-diagnostic");
    const unknown=step.state==="unknown", links=el("div",null,"actions"), output=el("div");
    card.dataset.wfDiagnostic=step.id;
    card.dataset.state=step.state;
    const title=spec?.action?.includes("\n") && step.label===spec.action.split("\n")[0] ? "运行命令" : step.label;
    card.append(el("h3","第 "+n+" 步 · "+title+" · "+(unknown?"结果待核实":"失败")),el("p",d.reason));
    const meta=el("dl",null,"wf-evidence");
    function fact(label,value){if(value!=null && value!=="")meta.append(el("dt",label),el("dd",String(value)));}
    function place(key,actual){
      const role=run.definition?.roles.find(r=>r.key===key)?.label;
      return [...new Set([role,actual].filter(Boolean))].join(" · ");
    }
    if(d.stage==="transfer"){
      fact("发送端",[place(spec?.from_role||spec?.workspace,d.source_location),d.source_path].filter(Boolean).join(" · "));
      fact("接收端",[place(spec?.role,d.location),d.destination_path].filter(Boolean).join(" · "));
    }else{
      fact("运行位置",place(spec?.role,d.location));fact("工作目录",d.cwd);
    }
    if(d.command)fact(d.line_number?"第 "+d.line_number+" 行命令":spec?.script?"执行脚本":"执行命令",d.command);
    if(d.exit_code!=null && !d.reason?.includes("退出码 "+d.exit_code))fact("退出码",d.exit_code);
    if(meta.childNodes.length)card.append(meta);
    if(d.excerpt && d.excerpt!==d.reason)card.append(el("pre",d.excerpt,"wf-error-excerpt"));
    if(d.stdout_truncated||d.stderr_truncated)card.append(el("small",
      [d.stdout_truncated?"标准输出":"",d.stderr_truncated?"错误输出":""].filter(Boolean).join("、")+"仅显示摘录，可查看原日志。","muted"));
    for(const receipt of d.receipts||[]){
      const found=receipt.status==="confirmed";
      card.append(el("p",(found?"已查到原操作":"尚未查到完成凭据")+" · "+receipt.request_id+
        (found?" · "+(states[receipt.observed_state]||receipt.observed_state||"已记录"):""),"muted"));
    }
    if(unknown){
      const inspect=button("核对原请求",async()=>{
        inspect.disabled=true;
        try {
          const observed=await actions.refresh();
          if(observed?.id===run.id && live(actions.token)){
            const latest=observed.steps.find(s=>s.id===step.id);
            message(latest?.state==="unknown"?"已核对原请求，工作流的最终结果仍待核实。":"已读取原请求的最新记录。");
          }
        }finally{inspect.disabled=false;}
      },"primary");
      inspect.dataset.wfInspect=step.id;links.append(inspect);
    }
    for(const ref of d.logs||[]){
      if(["upload","download"].includes(ref.purpose)){
        const read=button("查看"+(ref.purpose==="upload"?"上传":"下载")+"记录",async()=>{
          read.disabled=true;
          try{
            const record=await dashboard.api("files/transfers/"+encodeURIComponent(ref.id));
            if(!card.isConnected)return;
            const entry=record.transfer||record;
            output.replaceChildren(el("p",[states[entry.state]||entry.state,entry.target,entry.remote_path,
              entry.size!=null?entry.size+" 字节":"",entry.error?.message].filter(Boolean).join(" · ")),
              details("传输编号与校验记录",el("pre",formatted(entry))));
          }catch(error){if(card.isConnected)output.textContent=error.message;}
          finally{read.disabled=false;}
        });links.append(read);
      }else{
        const log=button("查看原日志",()=>openLog(run,step,ref));log.dataset.wfLog=step.id;links.append(log);
      }
    }
    if(!unknown && run.state!=="unknown"){
      if(run.retryable_step?.id===step.id && !run.revision_changed){
        const retry=button("重新执行第 "+n+" 步",async()=>{
          let scope="这一步可能已部分执行，将从本步开头重新执行。";
          const lines=spec?.action?.trimEnd().split("\n").length;
          if(lines>1)scope="本步共 "+lines+" 行命令，将从第一行重新执行。";
          if(await dashboard.confirm(scope+"此前成功的步骤保留，成功后继续后续步骤。")&&retry.isConnected)
            await actions.mutate("retry",{step_id:step.id,expected_request_id:run.retryable_step.request_id},retry);
        },"primary");retry.dataset.wfRetry=step.id;links.append(retry);
      }
      const edit=button("修改第 "+n+" 步",async()=>{
        edit.disabled=true;
        try{
          const rec=await api("get",{id:run.workflow_id});
          if(!edit.isConnected || !live(actions.token))return;
          const currentStep=rec.definition.steps.find(s=>s.id===step.id);
          if(!currentStep){
            showDetails(rec,false,run);message("当前版本已移除这一步。可查看现有步骤再运行。");return;
          }
          const sameField=d.field && currentStep.kind===spec?.kind && currentStep[d.field]===spec[d.field];
          const issue={step_id:step.id,message:rec.revision===run.revision?d.reason:"上次运行："+d.reason};
          if(sameField){issue.field=d.field;issue.line_number=d.line_number;}
          showEditor(rec,rec.definition,issue,run);
        }catch(error){if(edit.isConnected)failure(error);}finally{edit.disabled=false;}
      });edit.dataset.wfEditStep=step.id;links.append(edit);
    }
    card.append(links,output);return card;
  }
  function conflictCard(step,spec,run,mutate) {
    const conflict=step.conflict;
    const card=el("section",null,"wf-diagnostic wf-file-conflict");
    card.dataset.wfConflict=step.id;
    const number=run.steps.indexOf(step)+1;
    const canOverwrite=!run.revision_changed && !run.steps.some(s=>s.state==="unknown");
    const fileState=step.previous_conflicts?.length?"接收端文件已变化，请重新核对。":"接收端文件与本次文件的内容不同。";
    card.append(el("h3","第 "+number+" 步 · "+step.label+" · 目标已有同名文件"),
      el("p",canOverwrite?fileState:run.revision_changed?"工作流版本已变化，无法覆盖。":"其他步骤的结果待核实，无法覆盖。"));
    const files=el("dl",null,"wf-file-pair");
    function file(label,role,location,path,bytes){
      const roleName=run.definition?.roles.find(r=>r.key===role)?.label;
      const place=[...new Set([roleName,location].filter(Boolean))].join(" · ");
      const group=el("div"), value=el("dd");
      value.append(el("strong",place),el("code",path),el("small",Number(bytes).toLocaleString()+" 字节","muted"));
      group.append(el("dt",label),value);
      files.append(group);
    }
    file("本次文件",spec?.from_role||spec?.workspace,conflict.source_location,conflict.source_path,conflict.source_bytes);
    file("现有文件",spec?.role,conflict.destination_location,conflict.destination_path,conflict.destination_bytes);
    const hashes=el("dl",null,"wf-evidence");
    hashes.append(el("dt","本次文件"),el("dd",conflict.source_sha256),el("dt","现有文件"),el("dd",conflict.destination_sha256));
    const actions=el("fieldset",null,"actions wf-conflict-actions");
    actions.setAttribute("aria-label","本次文件处理方式");
    // A lost response is recovered from this run. Either decision is tied to the
    // exact pair of files reviewed here, including across two open consoles.
    const choices=[["keep","保留现有文件并停止"]];
    if(canOverwrite)choices.push(["overwrite","仅覆盖这一次并继续"]);
    for(const [value,label] of choices){
      const choice=button(label,async()=>{
        actions.disabled=true;
        try {
          await mutate("resolve-conflict",{step_id:step.id,expected_request_id:step.resource.request_id,
            conflict_id:conflict.id,decision:value},choice);
        } finally {actions.disabled=false;}
      });
      choice.dataset.wfDecision=value;
      actions.append(choice);
    }
    card.append(files,details("核对文件 SHA-256",hashes),actions);
    return card;
  }
  function paintRun(token,run) {
    const signature=JSON.stringify(run);if(signature===runSignature)return;
    const previous = displayedRun?.id === run.id ? displayedRun : null;
    runSignature=signature;displayedRun=run;
    const box=space.querySelector(".wf-run"), opened=new Set([...box.querySelectorAll("details[open]")].map(d=>d.dataset.step));
    const choices=new Map([...box.querySelectorAll("[data-file-attempt]")].map(control=>[control.dataset.fileAttempt,control.value]));
    const focused = box.contains(document.activeElement) ? document.activeElement : null;
    const focusedFile = focused?.dataset.fileAttempt;
    const focusedStep = focused?.tagName === "SUMMARY" ? focused.parentElement?.dataset.step : null;
    const waitingOnFile = run.state==="waiting" && run.steps.some(step=>step.state==="waiting" && step.conflict && !step.conflict_resolution);
    const runStatus=el("p",null,"wf-run-status");
    runStatus.append(el("strong",waitingOnFile?"等待选择是否覆盖":states[run.state]||run.state)," ",el("code",run.id));
    box.replaceChildren(el("h3",run.name),runStatus);
    if (previous && previous.state !== run.state) window.rmgMotion?.reveal(runStatus.querySelector("strong"), "status");
    async function mutate(action, extra, trigger) {
      if(!live(token)||runId!==run.id||trigger.disabled||runWrites.has(run.id))return;
      runWrites.add(run.id);trigger.disabled=true;trigger.setAttribute("aria-busy","true");
      message("正在提交本次操作…");
      try{
        await api(action,{run_id:run.id,...extra});
        if(live(token)&&runId===run.id){message();await refreshRun(token);}
      }
      catch(error){
        if(live(token)&&runId===run.id){
          if(["retry","select-file","resolve-conflict"].includes(action)&&(!error.code||error.code==="manager_unreachable")){
            message("回执未收到，正在查询这次运行。");
            const observed=await refreshRun(token);
            if(observed)message((action==="retry" && observed.retryable_step?.request_id===extra.expected_request_id) ||
              (action==="select-file" && observed.steps.some(s=>s.id===extra.step_id&&s.state==="waiting")) ||
              (action==="resolve-conflict" && observed.steps.some(s=>s.id===extra.step_id && s.state==="waiting" &&
                s.conflict?.id===extra.conflict_id && !s.conflict_resolution))
              ?"暂未查到新的执行记录，可刷新状态。":"");
          }else{
            if(action==="retry" || action==="resolve-conflict")await refreshRun(token);
            if(live(token))failure(error);
          }
        }
      }
      finally{runWrites.delete(run.id);trigger.disabled=false;trigger.removeAttribute("aria-busy");}
    }
    const list=el("ol",null,"wf-editor-list wf-run-steps");
    const spec=new Map((run.definition?.steps||[]).map(step=>[step.id,step]));
    for(const step of run.steps||[]){
      if(["running","waiting"].includes(run.state) && !run.stop_requested && step.state==="waiting" && step.conflict && !step.conflict_resolution){
        box.append(conflictCard(step, spec.get(step.id), run, mutate));
      }
      if(step.diagnostic)box.append(diagnosticCard(run,step,spec.get(step.id),{token,mutate,refresh:()=>refreshRun(token)}));
    }
    if(run.skipped_steps?.length){
      const skipped=run.skipped_steps.map(s=>"第 "+s.step_number+" 步「"+s.label+"」");
      box.append(el("div","本次未执行："+skipped.join("、"),"wf-skipped"));
    }
    if(run.retry_blocked_reason){
      box.append(el("p",run.retry_blocked_reason,"wf-replay-note"),
        button("核对运行位置",()=>setup(run.workflow_id,true,run)));
    }
    if(run.revision_changed && run.steps.some(s=>s.state==="failed") && !run.steps.some(s=>s.state==="unknown")){
      const restart=button("核对当前版本并重新运行",async()=>{
        restart.disabled=true;
        try{
          const rec=await api("get",{id:run.workflow_id});
          if(live(token)&&restart.isConnected)showDetails(rec,true,run);
        }catch(error){if(live(token))failure(error);}finally{restart.disabled=false;}
      },"primary");
      restart.dataset.wfRestart="";
      box.append(el("div","这次运行使用修订 "+run.revision+"，当前工作流已更新到修订 "+run.current_revision+"。","wf-replay-note"),restart);
    }
    for(const step of run.steps||[]){
      const item=el("li"), definition=spec.get(step.id);
      item.dataset.state=step.state;
      item.append(el("strong",definition?ui.readable(run.definition,step.label):step.label),el("small"," · "+(states[step.state]||step.state),"muted"));
      if(definition?.role && run.definition.version>=2){
        const where=key=>ui.locationName(run.definition,key,run.bindings);
        item.append(el("p",(definition.kind==="transfer"?where(definition.from_role||definition.workspace)+" → ":"")+where(definition.role),"muted"));
        if(step.evidence?.produced_file)item.append(el("p","生成文件："+step.evidence.produced_file));
        if(step.evidence?.delivered_file)item.append(el("p","收到文件："+step.evidence.delivered_file));
      }
      if(step.instruction && !step.conflict)item.append(el("p",step.instruction));
      if(step.reason==="file_conflict_kept" && step.conflict_resolution?.decision==="keep"){
        item.append(el("p","已保留接收端现有文件，本次运行已停止。"));
      }else if(step.state==="succeeded" && step.conflict_resolution?.decision==="overwrite"){
        item.append(el("p","已按本次选择覆盖接收端文件。"));
      }
      const evidence=[step.output,step.evidence,step.error,step.reason,step.resource].filter(v=>v!=null&&v!=="").map(formatted).join("\n");
      if(evidence){const section=details(step.diagnostic?"技术详情":"查看输出与依据",el("pre",evidence));section.dataset.step=step.id;section.open=opened.has(step.id);item.append(section);}
      if(step.attempts?.length){
        const key="previous:"+step.id, section=details("之前的执行记录（"+step.attempts.length+"）",el("pre",formatted(step.attempts)));
        section.dataset.step=key;section.open=opened.has(key);item.append(section);
      }
      if(step.state==="waiting"&&step.candidates?.length){
        const attempt=step.resource.request_id, remembered=choices.get(attempt);
        const choice=select([["","选择这一步的文件"],...step.candidates.map(path=>[path,path])],step.candidates.includes(remembered)?remembered:"");
        choice.dataset.fileAttempt=attempt;
        const accept=button("使用所选文件并继续",async e=>{
          choice.disabled=true;
          try{await mutate("select-file",{step_id:step.id,path:choice.value,expected_request_id:attempt},e.currentTarget);}
          finally{choice.disabled=false;}
        },"primary");
        accept.disabled=!choice.value;choice.addEventListener("change",()=>{accept.disabled=!choice.value;});
        item.append(field("本次生成了多个文件",choice),accept);
      }else if(step.state==="waiting" && !step.conflict)item.append(button("确认并继续",e=>mutate("approve",{step_id:step.id},e.currentTarget),"primary"));
      if(step.resource?.session_id)item.append(button("打开此终端",()=>document.dispatchEvent(new CustomEvent("rmg:select-session",{detail:{id:step.resource.session_id}}))));
      list.append(item);
    }
    box.append(list);
    if(["running","waiting"].includes(run.state) && !run.steps.some(s=>s.state==="waiting" && s.conflict))box.append(button("停止后续步骤",async e=>{
      const trigger=e.currentTarget;
      if(await dashboard.confirm("停止派发后续步骤？已启动的操作仍需按其运行记录核实。"))await mutate("stop",{},trigger);
    }));
    box.append(button("刷新状态",()=>refreshRun(token)));
    if (focusedFile) [...box.querySelectorAll("[data-file-attempt]")].find(control => control.dataset.fileAttempt === focusedFile)?.focus({preventScroll: true});
    if (focusedStep) [...box.querySelectorAll("details[data-step]")].find(detail => detail.dataset.step === focusedStep)?.querySelector("summary")?.focus({preventScroll: true});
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
    const form=el("form",null,"wf-bind-form"), writeBinding=repeatableWrite("bind");
    let busy=false,version=rec.revision;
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
          const key=step.from_role||step.workspace;
          if(roles.some(r=>r.key===key))sources.add(key);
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
    if(!checks.length)scripts.append(el("p","没有可打包的脚本。请改选「只分享工作流」。","muted"));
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
          const rebound=currentBinding(await writeBinding({id:rec.id,revision:version,bindings,expected_target_generations:rec.binding_generations}));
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
    space.append(heading("导入工作流",back()));
    const picker=el("input");picker.type="file";picker.accept=".json,.zip";picker.id="wf-import-file";space.append(field("工作流文件（.rmg-flow.json 或 .rmg-flow.zip）",picker));
    const preview=el("div",null,"wf-import-preview");space.append(preview);let ticket=0;
    picker.addEventListener("change",async()=>{
      const seq=++ticket,file=picker.files[0];preview.replaceChildren();message();if(!file)return;
      if(file.size>1048576){message("分享文件超过 1 MiB，请让制作者减少附带的脚本。",true);return;}
      const valid=()=>live(token)&&seq===ticket;
      try{
        const encoded=bytesToBase64(new Uint8Array(await file.arrayBuffer()));if(!valid())return;
        const result=await api("import-preview",{content_b64:encoded});if(!valid())return;
        const doc=result.definition;preview.append(el("h3",doc.name));
        if(doc.description)preview.append(el("p",doc.description));
        preview.append(commandList(doc));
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
    if(!active)stopLog?.();
    if(!active||!dashboard.hasToken())return;
    if(screen==="library")library(libraryOffset);
    else if(screen==="history")refreshHistory(generation);
    else if(screen==="run"&&runId)refreshRun(generation);
    else if(screen==="locations"&&refreshLocations)refreshLocations();
    else if(["setup","locations"].includes(screen)&&!current&&setupId)setup(setupId,screen==="locations");
  });
  document.addEventListener("rmg:select-workflow-run",event=>{
    if (active && event.detail?.id) viewRun(event.detail.id,null);
  });
  async function refreshSaved() {
    if(!active||!dashboard.hasToken())return;
    if(screen==="run"&&runId){await refreshRun(generation);return;}
    if(screen==="library"){await library(libraryOffset);return;}
    if(screen!=="setup"||!current||pending[current.id])return;
    const token=generation,reviewed=current;
    try{
      const latest=await api("get",{id:reviewed.id});
      if(live(token)&&current===reviewed&&!pending[reviewed.id]&&latest.revision!==reviewed.revision)showDetails(latest);
    }catch(error){if(live(token))failure(error);}
  }
  window.addEventListener("focus",refreshSaved);
  document.getElementById("refresh-workspace")?.addEventListener("click",refreshSaved);
  document.addEventListener("rmg:check-console-lock", event => { event.detail.dirty ||= Boolean(draft?.dirty()); });
  window.addEventListener("beforeunload", event => {
    if (!dashboard.isLocking?.() && draft?.dirty()) { event.preventDefault(); event.returnValue = ""; }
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
