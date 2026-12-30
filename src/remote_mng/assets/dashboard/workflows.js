"use strict";

(() => {
  const dashboard = window.rmgDashboard, ui = window.rmgWorkflowEditor;
  const workbench = document.getElementById("workflow-space");
  if (!dashboard || !ui || !workbench) return;
  const {el, button, field, input, details} = ui;
  const detailViews = window.rmgDetailViews;
  const page = workbench.closest("[data-page]");
  const notice = document.getElementById("workflow-notice");
  const shortcutToggle = document.getElementById("toggle-shortcut-commands");
  const directory = el("aside", null, "wf-directory");
  directory.setAttribute("aria-label", "任务列表");
  const workarea = el("section", null, "wf-workarea");
  const workhead = el("header", null, "wf-workhead"), tabs = el("div", null, "wf-tabs");
  const space = el("div", null, "wf-stage");
  const deletionRecovery = el("div", null, "wf-deletion-recovery"), deletionIssue = el("div", null, "wf-deletion-recovery");
  const libraryResults = el("div", null, "wf-directory-list"), libraryStatus = el("p", null, "muted");
  libraryResults.id = "wf-library-results";
  libraryStatus.id = "wf-library-status";
  libraryStatus.setAttribute("role", "status");
  const directoryDialog = el("dialog", null, "detail-view-dialog");
  const directoryContent = el("div",null,"detail-view-content");
  directoryDialog.id = "wf-directory-dialog";
  directoryDialog.setAttribute("aria-labelledby", "wf-directory-dialog-title");
  const directoryToggle = button("切换任务", () => {
    directoryContent.append(libraryPane);
    directoryDialog.showModal();
    librarySearch.focus();
  }, "quiet wf-directory-toggle");
  directoryToggle.setAttribute("aria-haspopup", "dialog");
  directoryToggle.setAttribute("aria-controls", directoryDialog.id);
  const librarySearch = input("", "搜索任务、环境、设备或分组");
  librarySearch.type = "search";
  librarySearch.maxLength = 160;
  librarySearch.classList.add("wf-directory-search");
  librarySearch.setAttribute("aria-label", "搜索任务、环境、设备或分组");
  const libraryTitle = el("div", null, "wf-directory-head");
  const libraryTools = el("div", null, "wf-directory-tools");
  const libraryCount = el("small", null, "muted");
  const manageGroups = button("管理分组", () => openWorkflowGroups(manageGroups));
  libraryTitle.append(el("h2", "任务列表"), libraryCount, manageGroups);
  const libraryPane = el("div",null,"wf-directory-pane"), directoryHeader = el("div",null,"dialog-heading detail-view-heading");
  const directoryHeading = el("h2","任务列表");
  directoryHeading.id = "wf-directory-dialog-title";
  directoryHeader.append(directoryHeading,button("返回",collapseDirectory));
  directoryDialog.append(directoryHeader,directoryContent);
  libraryTools.append(librarySearch);
  libraryPane.append(libraryTitle,libraryTools,libraryResults,libraryStatus);
  const modes = el("div",null,"wf-mode-switch");
  modes.setAttribute("data-segments","");
  modes.setAttribute("role","group");
  modes.setAttribute("aria-label","任务详情");
  for (const [key,label] of [["steps","步骤"],["history","运行记录"]]) {
    const control = el("button",label,"quiet");
    control.type = "button";
    control.dataset.wfTab = key;
    modes.append(control);
  }
  const stepsTab = modes.firstElementChild;
  tabs.append(modes,directoryToggle);
  directory.append(directoryDialog,libraryPane);
  directoryDialog.addEventListener("close", () => {
    if (directoryDialog.open) return;
    directory.append(libraryPane);
    updateLibraryHeader();
    if (directoryToggle.hidden && document.activeElement === document.body && active)
      workhead.querySelector("h2")?.focus({preventScroll:true});
  });
  dashboard.onBackdropClick?.(directoryDialog,collapseDirectory);
  window.matchMedia?.("(max-width: 700px)")?.addEventListener?.("change", event => {
    if (!event.matches) collapseDirectory();
  });
  workarea.append(workhead, tabs, deletionRecovery, deletionIssue, space);
  workbench.replaceChildren(directory, workarea);
  const api = (action, body = {}) => dashboard.api("workflows/" + action,"POST",body);
  const states = {pending:"待执行",queued:"排队中",running:"进行中",waiting:"需要确认",succeeded:"已完成",partial:"部分完成",failed:"失败",unknown:"结果待核实",skipped:"已跳过",stopped:"已停止"};
  const recoveryKey = "remote-mng.workflow.pending.v1";
  const groupRequestKey = "groups:change";
  const selectionKey = "remote-mng.workflow.selected.v1";
  const pageSize = 25;
  let pending = {}, screen = "library", active = !page.hidden, generation = 0, visit = 0, current = null, runId = null, draft = null, libraryOffset = 0;
  let polling = false, progressUntil = 0, runSignature = "", displayedRun = null, historySignature = "", historyOffset = 0, runRead = 0, historyRead = 0;
  let setupId = null, refreshLocations = null;
  let refreshRunConfig = null, runConfigDialog = null, groupWriting = false;
  let stopLog = null;
  let libraryRead = 0, librarySignature = "", libraryQuery = "", searchTimer;
  const libraryCards = new Map();
  let selectedFlowId = null, selectedStepId = null, runStepId = null, runInspector = null;
  let runStepReveal = null;
  let historyFilter = null, runFromRecords = false;
  let libraryReady = false, libraryTotal = 0, hasGroups = false, onlyFlowId = null;
  const runWrites = new Set(), deletionWrites = new Set();
  const agentNotes = new Map();
  const home=ui.taskHome({
    add:newFlow,agent:()=>agentHandoff(),
    open:(row,environment,review)=>setup(row.id,false,null,null,null,review,{environment,revision:row.revision}),
    relocate:(row,environment,trigger)=>changeLocations(row,environment,trigger),
    status:state=>statusMark(state,states[state]||state),viewRun:run=>viewRun(run,null),
    recover:flow=>Boolean(pending[flow])
  });
  libraryPane.prepend(home.box);
  const listTitle=libraryTitle.querySelector("h2");
  function updateLibraryHeader() {
    const compact=workbench.classList.contains("task-home");
    libraryTitle.hidden=compact;
    const searching=libraryQuery || document.activeElement===librarySearch;
    const simple=libraryTotal<2 && !hasGroups && !searching;
    const onlyCurrent=simple && onlyFlowId && selectedFlowId===onlyFlowId;
    workbench.classList.toggle("single-task",Boolean(onlyCurrent) && !directoryDialog.open);
    directoryToggle.hidden=!directoryDialog.open && simple && (!libraryTotal || Boolean(onlyCurrent));
    librarySearch.hidden=simple;
    manageGroups.hidden=compact && !searching && !hasGroups && libraryTotal<2 && document.activeElement!==manageGroups;
    libraryTools.hidden=compact && librarySearch.hidden && manageGroups.hidden;
    const parent=compact?libraryTools:libraryTitle;
    if(manageGroups.parentNode!==parent)parent.append(manageGroups);
  }
  function modeHome(enabled) {
    workbench.classList.toggle("task-home",enabled);
    home.box.hidden=!enabled;
    listTitle.textContent=enabled?"已保存":"任务列表";
    updateLibraryHeader();
    if(enabled) {
      collapseDirectory();
      libraryPane.insertBefore(deletionRecovery,libraryTitle);
      libraryPane.insertBefore(deletionIssue,libraryTitle);
      if(shortcutToggle)home.box.querySelector(".actions").prepend(shortcutToggle);
    } else {
      workarea.insertBefore(deletionRecovery,space);
      workarea.insertBefore(deletionIssue,space);
    }
  }
  try {
    const stored = JSON.parse(sessionStorage.getItem(recoveryKey) || "{}");
    if (stored && typeof stored === "object" && !Array.isArray(stored)) pending = stored;
  } catch { /* Private browsing retains current requests in memory. */ }
  try { selectedFlowId=sessionStorage.getItem(selectionKey); } catch { /* Selection is still available within this page. */ }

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
  function repeatableWrite(action, firstRequestId = null) {
    let prior, requestId;
    return body=>{
      const intent=JSON.stringify(body);
      if(intent!==prior){prior=intent;requestId=firstRequestId||id();firstRequestId=null;}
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
    const restoreFocus = workbench.contains(document.activeElement);
    closeLog();
    detailViews.closeWithin(workbench);
    workbench.dataset.taskScreen=name;
    modeHome(name==="library");
    runConfigDialog?.close();
    refreshRunConfig = null;
    setupId = null; refreshLocations = null; historyFilter = null;
    screen = name; draft = null; runId = null; runFromRecords = false; displayedRun = null; runSignature = ""; historySignature = "";
    const token = ++generation;
    message(); space.replaceChildren(); deletionIssue.replaceChildren();
    runInspector = null; runStepReveal = null;
    if (changed) queueMicrotask(() => {
      if (!live(token)) return;
      const title = screen === "library" ? home.title : space.querySelector(".wf-heading h2") || workhead.querySelector("h2");
      const target = space.querySelector(".wf-history-back") || title;
      if (screen !== "history") window.rmgMotion?.reveal(target, screen === "library" ? "back" : "forward");
      if (restoreFocus && document.activeElement === document.body && target) {
        if (target===title) title.tabIndex = -1;
        target.focus({preventScroll: true});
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
  function back(label = "返回步骤", handler = () => returnToSteps()) { return button(label,handler); }
  function returnToSteps() {
    if (current?.workflow_deleted) history(current);
    else if (current?.id) setup(current.id);
    else showLibrary();
  }
  async function allowSelection() {
    return !draft?.dirty() || await dashboard.confirm("尚未保存的步骤和设置将丢失，无法撤销。", {
      title:"放弃本次任务修改？",acceptLabel:"放弃修改",cancelLabel:"继续编辑"
    });
  }
  function markSelection() {
    for (const row of libraryResults.querySelectorAll("[data-wf-use]")) {
      row.setAttribute("aria-pressed", String(row.dataset.wfUse === selectedFlowId));
    }
  }
  function selectFlowId(value) {
    if (selectedFlowId !== value) selectedStepId = null;
    selectedFlowId = value;
    try {
      if (value) sessionStorage.setItem(selectionKey,value);
      else sessionStorage.removeItem(selectionKey);
    } catch { /* Keep the in-page selection. */ }
    markSelection();
    updateLibraryHeader();
  }
  function collapseDirectory() {
    if (directoryDialog.open) directoryDialog.close();
  }
  function present(rec, actions = [], mode = "steps", fallbackTitle = "选择一个工作流") {
    const name = rec?.name || fallbackTitle;
    const copy = el("div",null,"wf-workhead-copy"), title = el("h2",name);
    title.id = "wf-current-title";
    title.tabIndex = -1;
    copy.append(title);
    if (rec?.definition) {
      const places = [...new Set(rec.definition.roles.map(role => rec.device_display_names?.[role.key] || rec.bindings?.[role.key] || role.label))];
      const stats = el("div",null,"wf-flow-route");
      if (places.length && !["setup","history","run"].includes(screen)) stats.append(el("span",places.join(" → ")));
      stats.append(el("small",rec.definition.steps.length+" 步","muted"));
      if (rec.workflow_deleted) stats.append(statusMark(null,"工作流已删除 · 只读"));
      copy.append(stats);
    }
    const buttons = el("div",null,"actions wf-workhead-actions");
    if(shortcutToggle)buttons.append(shortcutToggle);
    if(!["agent","new","edit"].includes(screen))buttons.append(button("添加任务",newFlow,rec ? "quiet wf-add-another" : "primary"));
    buttons.append(...actions);
    if (runFromRecords) buttons.prepend(button("返回执行记录",()=>document.dispatchEvent(new CustomEvent(
      "rmg:navigate",{detail:{view:"tasks",pane:"activity"}}
    )),"quiet"));
    const homeLink=button("全部任务",async()=>{
      const token=generation;
      if(await allowSelection()&&live(token)){
        const previous = selectedFlowId;
        showLibrary();void library(libraryOffset);
        const source = [...libraryResults.querySelectorAll("[data-wf-use]")].find(item => item.dataset.wfUse === previous);
        (source || home.title).focus();
      }
    },"quiet task-back");
    homeLink.setAttribute("aria-label","全部任务");
    workhead.replaceChildren(homeLink,copy);
    tabs.querySelector(".wf-workhead-actions")?.remove();
    tabs.hidden = !rec?.id;
    if (rec?.id) {
      if (rec.workflow_deleted) {
        stepsTab.onclick=null;
        stepsTab.remove();
      } else if (!stepsTab.parentElement) modes.prepend(stepsTab);
      for (const control of modes.children) {
        const key=control.dataset.wfTab;
        control.setAttribute("aria-pressed",String(key===mode));
        control.onclick=async()=>{
          if(key===mode && (screen==="history" || (screen==="setup" && !space.querySelector(".wf-run-preview:not(:empty)")))) return;
          const token = generation;
          if(await allowSelection() && live(token)) {
            if(key==="steps") setup(rec.id);
            else history(rec);
          }
        };
      }
      tabs.append(buttons);
      window.rmgMotion?.segment(modes);
    } else workhead.append(buttons);
    markSelection();
  }
  function showLibrary() {
    open("library");
    current = null;
    selectFlowId(null);
    void home.refresh();
  }
  async function newFlow() {
    if(!await allowSelection() || !active || !dashboard.hasToken())return;
    return showEditor(null,ui.blank(),null,null,null,"command");
  }
  function chooseTemplate(token,key) {
    const choices=[...ui.workflowTemplates.map(t=>[t.key,t.label]),["manual","手动创建完整步骤"],["import","导入工作流"]];
    const picker=ui.select(choices,key);
    picker.addEventListener("change",async()=>{
      const next=picker.value;
      picker.value=key;
      if(live(token)&&next==="manual"&&draft?.expand?.())return;
      if(!live(token)||!await allowSelection()||!live(token))return;
      if(next==="import")beginImport();
      else void showEditor(null,ui.blank(),null,null,null,next==="manual"?null:next);
    });
    return field("任务类型",picker);
  }
  function retry(token, fn, error) {
    if (live(token)) {failure(error);space.append(button("重新读取",fn));}
  }
  function formatted(value) { return typeof value === "string" ? value : JSON.stringify(value,null,2); }
  // A rename changes presentation only. Keep open reviews, their original
  // inputs, selection and focus intact. Never associate a replacement by alias.
  const nameFields = new WeakMap(), latestNames = new WeakMap();
  function locationText(element, record, describe, label) {
    const settings = record?.run_settings || record;
    const generations = settings?.expected_target_generations || record?.binding_generations;
    const names = Object.assign(Object.create(null),latestNames.get(record) || record?.device_display_names);
    const update = () => {
      const text = describe(names);
      if (element.textContent !== text) element.textContent = text;
      label?.(text);
    };
    update();
    if (generations && Object.keys(generations).length) {
      element.dataset.wfDeviceLabel = "";
      nameFields.set(element, current => {
        let changed = false;
        for (const [role,generation] of Object.entries(generations)) {
          if (!current.has(generation) || (names[role] || "") === current.get(generation)) continue;
          names[role] = current.get(generation);
          changed = true;
        }
        if (changed) {
          latestNames.set(record,names);
          update();
        }
      });
    }
    return element;
  }
  let previousNames;
  document.addEventListener("rmg:device-names", event => {
    for (const element of workbench.querySelectorAll("[data-wf-device-label]")) nameFields.get(element)?.(event.detail);
    const renamed=previousNames && [...event.detail].some(([id,name])=>previousNames.has(id)&&previousNames.get(id)!==name);
    previousNames=event.detail;
    if(renamed && active && libraryReady && (screen==="library"||directoryDialog.open)) void library(libraryOffset);
  });
  function stepLocation(doc,step,bindings,names) {
    function place(key, actual) {
      if (names?.[key]) return names[key]+" · "+(actual||bindings[key]);
      return actual || (key ? ui.locationName(doc,key,bindings) : "");
    }
    const target = place(step.role,step.location);
    return step.kind==="transfer" ? place(step.from_role||step.workspace,step.source_location)+" → "+target : target;
  }
  function stepKind(kind) {
    return {local:"运行命令",remote:"运行命令",transfer:"传文件",extension:"扩展"}[kind] || ui.kinds[kind];
  }
  function effectiveStepLabel(saved, actual) {
    const route=step=>Array.from([step.source,step.destination_dir||step.destination].filter(Boolean)
      .join(" → ").trim().split(/\r?\n/,1)[0]||"传文件").slice(0,120).join("");
    return saved.kind==="transfer"&&saved.label===route(saved)?route(actual):actual.label;
  }
  function extensionSummary(doc, step) {
    const info = step.extension || {};
    const source = doc.steps.findIndex(item => item.id === step.evidence_from);
    const values = Object.entries(step.input || {});
    return [
      [info.action || step.capability, info.version].filter(Boolean).join(" · "),
      source >= 0 ? "证据来自第 " + (source+1) + " 步 · " + doc.steps[source].label : "",
      ...values.map(([key, value]) => key + " = " + JSON.stringify(value)),
    ].filter(Boolean).join("\n");
  }
  function commandList(doc, visible = false, bindings = {}, plan = null, priorRun = null, stepId = null, locations = plan) {
    const list=el("ol",null,stepId?"wf-command-list wf-command-single":"wf-command-list");
    const reviewed = new Map((plan?.steps || []).map(row => [row.id,row]));
    const replaced=doc.steps.flatMap(step=>["cwd","destination_dir","produces","source"].flatMap(field=>{
      const old=step[field], next=reviewed.get(step.id)?.[field];
      if(!old||!next||old===next||old.length<2||!(/^(?:\/|[a-z]:[\\/])/i.test(old)))return [];
      return [{role:field==="source"?step.from_role:step.role,old}];
    }));
    for(const spec of doc.steps.filter(step=>!stepId||step.id===stepId)) {
      const step = {...spec,...reviewed.get(spec.id)};
      const line=el("li");
      const action=stepKind(step.kind);
      const multiline=step.action?.includes("\n")&&["local","remote"].includes(step.kind);
      const context=names=>[action,stepLocation(doc,step,bindings,names),
        ...(multiline?[step.command_mode==="checked"?"逐行检查":"整段 Shell 脚本"]:[])].filter(Boolean).join(" · ");
      const content=[
        step.kind==="extension" ? extensionSummary(doc,step) :
          step.script?"项目脚本："+step.script:ui.readable(doc,step.action),
        step.capture_version?"记录本次公开版本号":step.verify_version_from?
          "核验运行版本，须与第 "+(doc.steps.findIndex(s=>s.id===step.verify_version_from)+1)+" 步记录的版本一致":"",
        step.kind==="test" ? [step.test, JSON.stringify(step.test_preview?.parameters||step.parameters||{}),
          step.test_preview?.blocked_by?.length?"测试资源当前被占用，提交后将排队。":"",
          step.test_preview?.command_preview,step.test_preview?.validation==="simulator"?"仅回环模拟":""
        ].filter(Boolean).join("\n") : "",
        step.kind==="transfer" ? ui.readable(doc,step.source)+" → "+(step.destination_dir || step.destination || "未指定目的路径") : "",
        step.kind==="transfer"?(step.overwrite?"每次运行都允许覆盖同名文件":"同名文件内容不同时，暂停并询问"):"",
        step.produces||step.artifact?"输出文件："+(step.produces||step.artifact):"",step.cwd?"工作目录："+step.cwd:"",step.expect?"等待："+step.expect:""
      ].filter(Boolean).join("\n");
      const first = content.split("\n")[0];
      const label=ui.readable(doc,effectiveStepLabel(spec,step));
      if (label && !stepId && ![first,step.action,step.script,ui.kinds[step.kind],action].includes(label)) {
        line.append(el("strong",label),locationText(el("small",null,"muted"),locations,names=>" · "+context(names)));
      } else line.append(locationText(el("small",null,"muted"),locations,context));
      if(content)line.append(el("pre",content));
      const literal=replaced.find(item=>item.role===step.role&&step.action?.includes(item.old));
      if(literal)line.append(el("small","命令里仍包含原路径 "+literal.old+"。请确认它在目标设备上仍然有效。","wf-replay-note"));
      const before=priorRun?.steps.find(s=>s.id===step.id);
      if(before && ["succeeded","failed","unknown"].includes(before.state)){
        const repeat = step.needs.length ? "本次满足执行条件时会重新执行。" : "本次会重新执行。";
        line.append(el("small","上次"+states[before.state]+"，"+repeat,"wf-replay-note"));
      }
      list.append(line);
    }
    return visible ? list : details("查看 "+doc.steps.length+" 个步骤与命令",list);
  }
  function stepRow(number,stepId,label,location,tag,selected,onPick,state) {
    const row=button(label,onPick,"quiet wf-step-row");
    row.dataset.wfSelectStep=stepId;
    row.setAttribute("aria-pressed",String(selected));
    const copy=el("span",null,"wf-step-copy");
    copy.append(el("strong",label));
    if(location)copy.append(typeof location==="string"?el("small",location,"muted"):location);
    row.replaceChildren(el("span",String(number),"wf-step-number"),copy,statusMark(state,tag));
    const line=el("li");
    if(state)line.dataset.state=state;
    line.append(row);
    return line;
  }
  function revealInspector(inspector, focus = false) {
    if (!matchMedia("(max-width: 700px)").matches) return;
    if (focus) {
      inspector.tabIndex = -1;
      inspector.focus({preventScroll: true});
    }
    inspector.scrollIntoView({block:focus ? "center" : "start"});
  }
  function configuredSteps(rec,priorRun,doc=rec.definition,locations=rec) {
    const {bindings}=locations;
    const layout=el("div",null,"wf-step-layout"), list=el("ol",null,"wf-config-steps");
    const inspector=el("section",null,"wf-step-details wf-command-inspect");
    inspector.setAttribute("aria-label","选中步骤");
    function paint() {
      if(!doc.steps.some(step=>step.id===selectedStepId))selectedStepId=doc.steps[0]?.id;
      const selected=doc.steps.find(step=>step.id===selectedStepId);
      if(!list.childElementCount){
        for(const [i,step] of doc.steps.entries()){
          const where=locationText(el("small",null,"muted"),locations,names=>stepLocation(doc,step,bindings,names));
          list.append(stepRow(i+1,step.id,ui.readable(doc,step.label),where.textContent?where:null,
            stepKind(step.kind),step===selected,()=>{
              if(selectedStepId!==step.id){
                selectedStepId=step.id;
                list.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed","false");
                list.children[i].firstElementChild.setAttribute("aria-pressed","true");
                paint();
                window.rmgMotion?.reveal(inspector.querySelector("h3"),"status");
              }
              revealInspector(inspector);
            }));
        }
      }
      inspector.replaceChildren();
      if(!selected)return;
      const title=ui.readable(doc,selected.label);
      inspector.append(el("h3",title),locationText(el("p",null,"muted"),locations,names=>
        [stepKind(selected.kind),stepLocation(doc,selected,bindings,names)].filter(Boolean).join(" · ")));
      if(["confirm","report"].includes(selected.kind)){
        const description=ui.readable(doc,selected.action);
        if(description&&description!==title)inspector.append(el("p",description));
      }else{
        const label=selected.kind==="extension"?"查看扩展和参数":selected.kind==="transfer"?"查看传输路径":"查看命令和路径";
        inspector.append(details(label,commandList(doc,true,bindings,null,priorRun,selected.id,locations)));
      }
      inspector.append(button("编辑这一步",()=>showEditor(rec,rec.definition,null,priorRun)));
    }
    layout.append(list,inspector);
    paint();
    return layout;
  }
  async function showEditor(rec, definition, initialIssue = null, priorRun = null, seed = null, templateKey = null) {
    const token=open("edit");
    if (rec) {
      current=rec;
      selectFlowId(rec.id);
    }
    const write=repeatableWrite("save",seed?.agentRequestId), writeBinding=repeatableWrite("bind");
    const leave=async()=>{if(await allowSelection() && live(token)) rec ? setup(rec.id,false,priorRun) : returnToSteps();};
    const reload=button("查看最新版本",leave);
    reload.hidden=true;
    const places={bindings:rec?.bindings||seed?.bindings||{},generations:rec?.binding_generations||seed?.binding_generations||{}};
    const handlers={places,template:templateKey?chooseTemplate(token,templateKey):null,initialIssue,initialStepId:selectedStepId,fromHistory:Boolean(seed),confirm:dashboard.confirm,
      advanced:(doc,locations)=>showEditor(null,doc,null,null,{bindings:locations.bindings,binding_generations:locations.expected_target_generations}),
      cancel:leave,error:text=>message(text,true),save:async (doc,locations,review=false)=>{
      try {
        if(doc.path_links?.length)ui.syncPathLinks(doc,definition);
        const body = {definition:doc,...(rec?{id:rec.id,revision:rec.revision}:locations||{})};
        const saved=await write(body);
        if(live(token)) {
          let boundError;
          const conflict=saved.duplicate && saved.revision!==saved.request_revision;
          if(rec && locations && !conflict && (Object.entries(locations.bindings).some(([k,v])=>saved.bindings[k]!==v) ||
              Object.keys(saved.bindings).some(k=>!locations.bindings[k]) ||
              Object.entries(locations.expected_target_generations).some(([k,v])=>saved.binding_generations[k]!==v))) {
            try {currentBinding(await writeBinding({id:saved.id,revision:saved.revision,...locations}));}
            catch(error){boundError=error;}
          }
          if(!live(token))return;
          void library(0);
          if(boundError){
            await setup(saved.id,true,priorRun,{details:boundError.details,attempted:locations,
              message:"任务已保存。请核对运行位置后再运行："+boundError.message});
          }else{
            await setup(saved.id,false,priorRun,null,null,review&&!conflict);
            if(screen==="setup"&&current?.id===saved.id)message(conflict?"原保存请求已完成，现已显示最新版本。":"任务已保存。");
          }
        }
      } catch(error) {
        if(live(token)){
          failure(error);
          if(error.code==="workflow_revision_conflict")reload.hidden=false;
        }
        return error;
      }
    }};
    if(seed?.saveNow){
      // A reviewed receipt already carries its bindings. Avoid fetching the
      // whole device catalog or flashing the editor during a direct save.
      present(null,[],"steps","保存常用任务");
      space.append(waiting("正在保存「"+definition.name+"」…"));
      const error=await handlers.save(definition,{bindings:places.bindings,expected_target_generations:places.generations});
      if(!error||!live(token))return;
      space.replaceChildren();
    }
    present(rec,[],"steps",rec?rec.name:"添加任务");
    const loading=waiting("正在读取执行环境…");
    if(rec)space.append(heading("编辑步骤"));
    space.append(loading);
    const controller=new AbortController(), timer=setTimeout(()=>controller.abort(),5000);
    const read=path=>dashboard.api(path,"GET",{}, {},false,controller.signal);
    const [admin,authoring]=await Promise.allSettled([read("admin"),read("workflows/authoring")]);
    clearTimeout(timer);
    if(token!==generation)return;
    loading.remove();
    if(admin.status==="rejected"&&!seed?.saveNow)message(templateKey?"未取得已配置设备，请点「重新读取设备」。":"未取得已配置设备。仍可使用待绑定的环境保存工作流。",true);
    places.targets=admin.value?.targets||[];
    places.unavailable=admin.status==="rejected";
    places.system=authoring.value?.system;
    draft=templateKey?ui.templateEditor(space,templateKey,handlers):ui.editor(space,definition,handlers);
    space.append(reload);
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
    const host=libraryResults, status=libraryStatus, read=++libraryRead, origin=visit;
    const wanted = () => active && dashboard.hasToken() && origin===visit && read===libraryRead;
    if (!libraryReady || offset !== libraryOffset) status.textContent = "正在读取工作流…";
    libraryOffset = offset;
    try {
      const result=await api("list",{offset,limit:pageSize,summary:true,query:libraryQuery});if(!wanted())return;
      if (!result.workflows.length && offset > 0 && offset >= result.total) {
        return library(Math.max(0, Math.floor((result.total - 1) / pageSize) * pageSize));
      }
      status.textContent = "";
      const signature = JSON.stringify([libraryQuery, offset, result.total,
        result.workflows.map(row=>[row.id,row.group_id,row.group_name])]);
      const sameLayout = signature === librarySignature;
      if (libraryCount.textContent !== result.total+" 个") libraryCount.textContent=result.total+" 个";
      if(!libraryQuery){
        libraryTotal=result.total;
        onlyFlowId=result.total===1 ? result.workflows[0]?.id : null;
        hasGroups=result.workflows.some(row=>row.group_id);
      }
      home.setEmpty(!result.total && !libraryQuery);
      const caption=libraryQuery ? "搜索结果 "+result.total : result.total ? "已保存的任务 "+result.total : "还没有保存的任务";
      if (home.title.textContent !== caption) {
        home.title.textContent=caption;
        if (libraryReady) window.rmgMotion?.reveal(home.title,"status");
      }
      updateLibraryHeader();
      const focus = host.contains(document.activeElement) ? document.activeElement : null;
      const activeId = focus?.closest(".task-card")?.querySelector("[data-wf-use]")?.dataset.wfUse;
      if(!sameLayout) { host.replaceChildren();libraryCards.clear(); }
      if (!sameLayout && !result.workflows.length && libraryQuery) {
        host.append(el("p","没有匹配的任务。","empty"),button("清除搜索",()=>{
          clearTimeout(searchTimer);
          libraryQuery=librarySearch.value="";
          librarySearch.focus();
          void library(0);
        }));
      }
      const list=el("div",null,"wf-directory-groups"), sections=new Map();
      for(const row of result.workflows) {
        // A progress poll for another task must not close a picker or remove
        // the button a user is pressing. Only rebuild changed entries.
        const version=JSON.stringify([row,pending[row.id]]);
        const old=libraryCards.get(row.id);
        if(old?.version===version)continue;
        const use=button(row.name,async()=>{
          const origin=generation;
          if(await allowSelection() && live(origin)) {
            const fromHome=screen==="library" || directoryDialog.open;
            collapseDirectory();
            const env=screen==="library"?use.closest(".task-card").querySelector("select")?.value||"":undefined;
            await setup(row.id,false,null,null,null,false,env===undefined?null:{environment:env,revision:row.revision});
            if(fromHome && current?.id===row.id && document.activeElement===document.body)
              workhead.querySelector("h2")?.focus({preventScroll:true});
          }
        },"quiet wf-directory-row");
        use.replaceChildren(el("strong",row.name));
        const last=row.latest_run?.state;
        if(last)use.append(statusMark(last,states[last]||last));
        use.dataset.wfUse=row.id;
        use.setAttribute("aria-pressed",String(selectedFlowId===row.id));
        const card=home.card(row,use);
        libraryCards.set(row.id,{card,version});
        if(old){
          old.card.replaceWith(card);
          window.rmgMotion?.reveal(card.querySelector(".task-last"),"status");
          continue;
        }
        const groupId=row.group_id??null;
        if(!sections.has(groupId)){
          const name=row.group_name||"未分组";
          const section=el("section",null,"wf-directory-group"), items=el("div",null,"wf-directory-items");
          section.setAttribute("aria-label",name);
          section.append(el("h3",name),items);
          sections.set(groupId,items);
          list.append(section);
        }
        sections.get(groupId).append(card);
      }
      const restoreFocus=()=>{
        if(!activeId||focus.isConnected)return;
        const card=libraryCards.get(activeId)?.card;
        const action=card && [...card.querySelectorAll("[data-task-action]")].find(node=>
          node.dataset.taskAction===focus.dataset.taskAction&&!node.disabled&&!node.hidden);
        (action || card?.querySelector("[data-wf-use]") || (screen==="library" ? home.title : librarySearch))
          .focus({preventScroll:true});
      };
      if(sameLayout){restoreFocus();return true;}
      host.append(list);
      librarySignature=signature;
      paginate(host,offset,result.total,library);
      host.append(button("全部运行记录",async()=>{
        const token=generation;
        if(await allowSelection()&&live(token))
          document.dispatchEvent(new CustomEvent("rmg:open-activity-records",{detail:{kind:"workflow"}}));
      },"quiet wf-all-runs"));
      restoreFocus();
      if (!libraryReady) {
        libraryReady=true;
        if(screen==="library" && !libraryQuery) {
          showLibrary();
        }
      }
      return true;
    } catch(error) {
      if (wanted()) status.replaceChildren(el("p", "无法读取工作流。 " + error.message), button("重新读取工作流", () => library(offset)));
      return false;
    }
  }
  function search(event){
    clearTimeout(searchTimer);
    libraryRead++;
    if(event.isComposing)return;
    libraryQuery=librarySearch.value.trim();
    searchTimer=setTimeout(()=>library(0),160);
  }
  librarySearch.addEventListener("input",search);
  librarySearch.addEventListener("compositionend",search);
  function statusMark(state,text) {
    const mark=el("small",text,"wf-state");
    if(state)mark.dataset.state=state;
    return mark;
  }
  async function agentHandoff(rec = null) {
    const token=open("agent");
    if(rec)current=rec;
    present(rec,[],"steps","让 Agent 创建任务");
    if(rec)space.append(heading("让 Agent 修改任务",back()));
    const form=el("form",null,"wf-bind-form");
    const noteKey = rec ? rec.id + ":" + rec.revision : "create";
    const goal=input(agentNotes.get(noteKey)||"",rec?"例如：在最后加一步查看设备剩余空间。":"例如：收集项目的版本信息，再到设备上检查磁盘空间。",true);
    goal.autocomplete="off";
    goal.addEventListener("input",()=>{
      if(goal.value.trim())agentNotes.set(noteKey,goal.value);
      else agentNotes.delete(noteKey);
      fallback.hidden=true;message();
    });
    goal.required=true;
    const agents=window.rmgAgentRuns;
    const copy=el("button","复制给 Agent",agents?"quiet":"primary");copy.type="button";copy.disabled=true;
    const fallback=el("div");fallback.hidden=true;
    form.append(field(rec?"要改什么":"想把什么操作保存为常用任务？",goal));
    let primary=copy;
    if(agents){
      const panel=el("div",null,"ac-stack");
      form.append(panel);
      const request=rec?{intent:"edit",refs:{id:rec.id,revision:rec.revision},label:rec.name}:{intent:"create"};
      request.onAdopt=()=>agentNotes.delete(noteKey);
      primary=agents.mount(panel,goal,request,copy);
    }else form.append(copy);
    form.append(fallback);
    space.append(form);goal.focus();
    let context;
    try {
      context=await dashboard.api("workflows/authoring");
      if(token!==generation)return;
      copy.disabled=false;
    } catch(error) {
      if(token===generation){failure(error);copy.disabled=false;}
    }
    form.addEventListener("submit",event=>{event.preventDefault();primary.click();});
    copy.addEventListener("click",async ()=>{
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
        "请根据需求起草一份可复用的 remote-mng 工作流。";
      const argv=[...context.argv,"--home",context.home,"--json"];
      const prompt=[target,"我的需求：",task,"","管理器终端："+context.system,"每次调用使用以下起始参数（JSON 数组，后接 workflow 子命令）：",
        JSON.stringify(argv),"工作流格式和保存示例见本机文件 "+JSON.stringify(context.guide),
        "复用刚才的操作时先读取成功回执，按原编号用 workflow draft 起草。核对独立目录、产物与前后依赖，明确后用 path_links 关联同一位置下的路径。不要重放历史命令。",
        "根据授权核对项目命令和脚本。先给我核对草稿，未经确认不要保存或运行。确认保存后用 workflow save 保存，再用 workflow get 读回名称、编号和步骤给我。"].join("\n");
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
  async function setup(workflowId, configure = false, priorRun = null, issue = null, savedRunSettings = null, review=false,choice=null) {
    const token=open(configure?"locations":"setup");
    const known=current?.id===workflowId?current:null;
    current=null;setupId=workflowId;
    selectFlowId(workflowId);
    present(known,[],"steps","读取工作流");
    space.append(waiting());
    try {
      const rec=await api("get",{id:workflowId});
      if(!live(token))return;
      if(choice&&choice.revision!==rec.revision){
        showDetails(rec);
        message("任务已被修改，请重新核对当前设备与步骤。",true);
        void library(libraryOffset);return;
      }
      if(!configure || !rec.definition.roles.length){showDetails(rec,review,priorRun,savedRunSettings,choice?.environment);return;}
      const needsDevice=rec.definition.roles.some(role=>role.kind==="device");
      const [context,admin]=await Promise.all([
        dashboard.api("workflows/authoring"),needsDevice?dashboard.api("admin"):Promise.resolve({})
      ]);
      if(live(token)){current=rec;showLocations(token,rec,context,admin.targets || [],priorRun,issue);}
    } catch(error){
      if(live(token) && error.code==="workflow_not_found"){
        showLibrary();
        failure(error);
        void library(libraryOffset);
      }else retry(token,()=>setup(workflowId,configure,priorRun,issue,savedRunSettings,review,choice),error);
    }
  }

  function paintDeletionRecovery() {
    const remove = workarea.querySelector("[data-wf-delete-current]");
    if (remove) remove.disabled = Boolean(pending["delete:"+remove.dataset.wfDeleteCurrent]);
    deletionRecovery.replaceChildren();
    for (const [key,intent] of Object.entries(pending)) {
      if (!key.startsWith("delete:")) continue;
      const busy = deletionWrites.has(key);
      const row = el("div",null,"actions");
      const status = el("p",busy ? `正在删除「${intent.name}」…` : `「${intent.name}」的删除结果待确认。`);
      status.setAttribute("role","status");
      row.append(status);
      if (!busy) {
        const retry = button("重试原删除请求",()=>submitDeletion(key,intent),"quiet");
        retry.dataset.wfDeleteRetry = key;
        row.append(retry);
      }
      deletionRecovery.append(row);
    }
  }

  async function submitDeletion(key,intent) {
    if (!active || !dashboard.hasToken() || deletionWrites.has(key)) return;
    const origin = generation;
    const {name,...body} = intent;
    const fromWorkbench = workarea.contains(document.activeElement);
    deletionWrites.add(key);
    remember(key,intent);
    deletionIssue.replaceChildren();
    paintDeletionRecovery();
    message();
    try {
      await api("delete",body);
      remember(key,null);
      if (selectedFlowId===body.id) selectFlowId(null);
      const replaceCurrent = screen==="setup" && (current?.id===body.id || setupId===body.id);
      if (replaceCurrent) showLibrary();
      const cleared = generation;
      await library(libraryOffset);
      if (!live(cleared)) return;
      if (replaceCurrent) {
        const next = [...libraryResults.querySelectorAll("[data-wf-use]")].find(row=>row.dataset.wfUse!==body.id);
        if (next) {
          await setup(next.dataset.wfUse);
          if (!active || screen!=="setup" || current?.id!==next.dataset.wfUse) return;
        }
      } else if (screen==="run" && runId) await refreshRun(generation);
      else if (screen==="history") await refreshHistory(generation);
      if (active) {
        message(`已删除「${name}」。可在执行记录中查看历史与日志。`);
        if (fromWorkbench && document.activeElement===document.body)
          (screen==="library"?home.title:workhead.querySelector("h2"))?.focus({preventScroll:true});
      }
    } catch (error) {
      const {run_id, state} = error.details || {};
      if (["workflow_in_use","workflow_not_found","workflow_revision_conflict","request_conflict","invalid_request_id"].includes(error.code))
        remember(key,null);
      if (!live(origin) && !(active && screen==="setup" && current?.id===body.id)) return;
      if (error.code==="workflow_in_use" && run_id) {
        message(`「${name}」有一条${states[state]||"尚未结束"}的运行。处理完这次运行后即可删除。`,true);
        deletionIssue.append(button("查看阻止删除的运行",()=>viewRun(run_id,current?.id===body.id?current:null),"quiet"));
      } else if (error.code==="workflow_revision_conflict") {
        failure(error);
        deletionIssue.append(button("查看最新版本",()=>setup(body.id),"quiet"));
      } else if (pending[key]) {
        message("未收到删除结果。连接恢复后可重试原删除请求。",true);
      } else {
        failure(error);
        if (error.code==="workflow_not_found") void library(libraryOffset);
      }
    } finally {
      deletionWrites.delete(key);
      paintDeletionRecovery();
      if (live(origin) && fromWorkbench && document.activeElement===document.body) {
        const retry = [...deletionRecovery.querySelectorAll("[data-wf-delete-retry]")].find(control=>control.dataset.wfDeleteRetry===key);
        const remove = workarea.querySelector("[data-wf-delete-current]");
        const menu=remove?.closest("[data-detail-view]");
        const deleteControl=menu&&!detailViews.isOpen(menu) ? detailViews.trigger(menu) : remove;
        (deletionIssue.querySelector("button") || retry || deleteControl)?.focus({preventScroll:true});
      }
    }
  }

  function runPicker(title, trigger) {
    if (runConfigDialog?.open) return null;
    const dialog=el("dialog",null,"wf-run-picker"), header=el("header",null,"dialog-heading");
    const name=el("h2",title), body=el("div",null,"wf-run-picker-body");
    name.id="wf-run-picker-title";
    dialog.setAttribute("aria-labelledby",name.id);
    header.append(name,button("关闭",()=>dialog.close()));
    dialog.append(header,body);
    document.body.append(dialog);
    runConfigDialog=dialog;
    let backdrop=false;
    dialog.addEventListener("pointerdown",event=>{backdrop=event.target===dialog;});
    dialog.addEventListener("click",event=>{
      if(backdrop&&event.target===dialog)dialog.close();
      backdrop=false;
    });
    dialog.addEventListener("keydown",event=>{
      if(event.key==="Escape"){event.preventDefault();dialog.close();}
    });
    dialog.addEventListener("close",()=>{
      dialog.remove();
      if(runConfigDialog===dialog)runConfigDialog=null;
      if(trigger.isConnected)trigger.focus({preventScroll:true});
    },{once:true});
    return {dialog,body,name};
  }

  function openWorkflowGroups(trigger, workflow = null) {
    if(!active||!dashboard.hasToken())return;
    if(groupWriting){message("正在保存分组，请稍后再打开。");return;}
    const title=workflow?"移动到分组":"管理分组";
    const picker=runPicker(title,trigger);
    if(!picker)return;
    const {dialog,body,name}=picker;
    dialog.classList.add("wf-group-dialog");
    const content=el("div"), status=el("p",null,"muted"), retry=el("div",null,"actions");
    status.setAttribute("role","status");
    if(workflow) body.append(el("p",workflow.name,"wf-group-workflow"));
    body.append(content,status,retry);
    dialog.showModal();
    let data, focusedWorkflow=null;
    const gone=()=>!dialog.open||!active||!dashboard.hasToken();
    function show(titleText, ...nodes){
      name.textContent=titleText;
      content.replaceChildren(...nodes);
      status.textContent="";
      retry.replaceChildren();
    }
    function report(error, reload=false){
      status.textContent=error.message||String(error);
      retry.replaceChildren();
      if(reload)retry.append(button("重新读取分组",load));
    }
    async function load(){
      if(pending[groupRequestKey]){recoverGroup();return;}
      show(title,waiting("正在读取分组…"));
      try{
        data=await api("groups");
        if(gone())return;
        focusedWorkflow=workflow&&await api("get",{id:workflow.id});
        if(!gone())render();
      }catch(error){
        if(!gone()){content.replaceChildren();report(error,true);}
      }
    }
    function recoverGroup(){
      const original=pending[groupRequestKey];
      const retryWrite=button("重试原分组操作",()=>submit(original),"primary");
      show(title,el("p","未收到上次分组操作的结果。重试会使用原请求编号。"),retryWrite);
      retryWrite.focus();
    }
    async function submit(command){
      if(groupWriting||gone())return;
      const previousFocus=document.activeElement;
      groupWriting=true;
      remember(groupRequestKey,command);
      content.inert=true;
      retry.replaceChildren();
      status.textContent="正在保存分组…";
      try{
        data=await api(command.action,command.body);
        remember(groupRequestKey,null);
        if(active&&dashboard.hasToken())void library(libraryOffset);
        if(gone())return;
        if(workflow&&command.body.workflow_id===workflow.id)dialog.close();
        else if(workflow)void load();
        else {
          render();
          status.textContent=command.action==="group-dissolve"?"已解散分组。":"分组已保存。";
        }
      }catch(error){
        const decided=["group_conflict","group_not_found","group_name_exists","invalid_group_name","invalid_params",
          "workflow_not_found","request_conflict","invalid_request_id","update_in_progress"].includes(error.code);
        if(decided)remember(groupRequestKey,null);
        if(!gone()){
          if(decided)report(error,["group_conflict","group_not_found","workflow_not_found"].includes(error.code));
          else {recoverGroup();status.textContent=error.message||"暂时无法读取结果。";}
        }
      }finally{
        groupWriting=false;content.inert=false;
        if(!gone()&&!content.contains(document.activeElement))
          (content.contains(previousFocus)?previousFocus:content.querySelector("input:not([disabled]), button:not([disabled])"))
            ?.focus({preventScroll:true});
      }
    }
    function change(action, values){
      return submit({action,body:{...values,expected_revision:data.revision,request_id:id()}});
    }
    function editGroup(group=null){
      const move=Boolean(workflow)&&!group;
      const label=group?"重命名分组":move?"新建并移入":"新建分组";
      const form=el("form",null,"wf-bind-form"), value=input(group?.name||"","例如：发布与交付");
      value.required=true;value.maxLength=80;
      const buttons=el("div",null,"actions");
      const save=el("button",move?"新建并移入":"保存分组","primary");save.type="submit";
      buttons.append(save,button("返回",render));
      form.append(field("分组名称",value),buttons);show(label,form);value.focus();
      form.addEventListener("submit",event=>{
        event.preventDefault();
        const entered=value.value.trim();
        if(!entered){status.textContent="请输入分组名称。";value.focus();return;}
        void change(group?"group-rename":"group-create",{name:entered,
          ...(group?{group_id:group.id}:move?{workflow_id:workflow.id}:{})});
      });
    }
    function dissolve(group){
      const explanation=group.count?`${group.count} 个工作流将移至「未分组」。工作流和运行记录保留。`:"此空分组将被移除。";
      const buttons=el("div",null,"actions"), cancel=button("返回",render);
      buttons.append(button("解散分组",()=>change("group-dissolve",{group_id:group.id}),"danger"),cancel);
      show("解散分组",el("p",group.name,"wf-group-workflow"),el("p",explanation),buttons);cancel.focus();
    }
    function render(){
      if(pending[groupRequestKey]){recoverGroup();return;}
      if(focusedWorkflow){renderMove();return;}
      const add=button("新建分组",()=>editGroup(),"primary"), groups=el("div",null,"wf-group-list");
      for(const group of data.groups){
        const row=el("div",null,"wf-group-row"), label=el("div");
        label.append(el("strong",group.name),el("small",group.count+" 个工作流","muted"));
        const actions=el("div",null,"actions");
        const rename=button("重命名",()=>editGroup(group)), remove=button("解散",()=>dissolve(group));
        rename.setAttribute("aria-label","重命名 "+group.name);
        remove.setAttribute("aria-label","解散 "+group.name);
        actions.append(rename,remove);row.append(label,actions);groups.append(row);
      }
      if(!data.groups.length)groups.append(el("p","还没有分组。","muted"));
      show(title,add,groups);add.focus();
    }
    function renderMove(){
      if(!data.groups.length){
        const add=button("新建并移入",()=>editGroup(),"primary");
        show(title,el("p","还没有分组。","muted"),add);add.focus();
        return;
      }
      const source=focusedWorkflow.group_id??null;
      let selected=source;
      const filter=input("","搜索分组"), choices=el("div",null,"wf-run-options"), actions=el("div",null,"actions wf-group-actions");
      filter.type="search";filter.setAttribute("aria-label","搜索分组");
      const move=button("移动到所选分组",()=>change("group-move",{workflow_id:workflow.id,group_id:selected}),"primary");
      move.disabled=true;
      const options=[...data.groups,{id:null,name:"未分组"}].map(group=>{
        const choice=button(group.name,()=>{
          selected=group.id;move.disabled=selected===source;
          for(const entry of options)entry.choice.setAttribute("aria-pressed",String(entry.id===selected));
        },"quiet wf-run-option");
        choice.setAttribute("aria-label",group.name);
        choice.setAttribute("aria-pressed",String(group.id===source));
        choices.append(choice);
        return {...group,choice};
      });
      const empty=el("p","没有匹配的分组。","muted");empty.hidden=true;
      filter.addEventListener("input",()=>{
        const query=filter.value.trim().toLocaleLowerCase();
        for(const item of options)item.choice.hidden=!item.name.toLocaleLowerCase().includes(query);
        empty.hidden=options.some(item=>!item.choice.hidden);
        move.disabled=selected===source||options.find(item=>item.id===selected)?.choice.hidden;
      });
      const add=button("新建并移入",()=>editGroup());
      actions.append(move,add);
      show(title,filter,choices,empty,actions);
      filter.focus();
    }
    void load();
  }

  function editRunBinding(rec, role, currentValue, trigger, select) {
    const picker=runPicker("选择"+role.label,trigger);
    if(!picker)return;
    const {dialog,body}=picker;
    if(role.kind!=="device"){
      const form=el("form",null,"wf-bind-form"), path=input(currentValue,"输入或粘贴项目目录");
      const save=el("button","使用此目录","primary");
      const status=el("p",null,"muted");status.setAttribute("role","alert");
      path.required=true;path.maxLength=4096;save.type="submit";
      form.append(field(role.label,path),save,status);
      form.addEventListener("submit",async event=>{
        event.preventDefault();
        if(!path.value.trim()||save.disabled)return;
        save.disabled=true;
        try{
          const error=await select(path.value.trim());
          if(!dialog.open)return;
          if(error){status.textContent=error.message;path.focus();}
          else dialog.close();
        }finally{save.disabled=false;}
      });
      body.append(form);dialog.showModal();path.focus();
      return;
    }
    const search=input("","搜索名称或地址"), list=el("div",null,"wf-run-options");
    const status=waiting("正在读取设备…");
    status.setAttribute("role","status");
    search.type="search";search.setAttribute("aria-label","搜索设备");
    body.append(search,status,list);dialog.showModal();search.focus();
    let devices=[], busy=false;
    function paint(){
      const query=search.value.trim().toLocaleLowerCase();
      const matches=devices.filter(item=>[item.display_name,item.name,item.config?.host].join(" ").toLocaleLowerCase().includes(query));
      list.replaceChildren();
      status.textContent=matches.length?"":devices.length?"未找到匹配设备。":"暂无可用于这些步骤的设备。";
      for(const device of matches){
        const item=button(device.display_name||device.name,async ()=>{
          if(busy)return;
          busy=true;list.inert=true;
          try{
            const error=await select(device.name,device.target_generation);
            if(!dialog.open)return;
            if(error)status.textContent=error.message;
            else dialog.close();
          }
          finally{busy=false;list.inert=false;}
        },"quiet wf-run-option");
        item.setAttribute("aria-pressed",String(device.name===currentValue));
        item.append(el("small",[device.display_name && device.name,device.config?.host].filter(Boolean).join(" · "),"muted"));
        list.append(item);
      }
      if(!devices.length)list.append(button("去设备页",()=>{
        dialog.close();
        document.dispatchEvent(new CustomEvent("rmg:navigate",{detail:"devices"}));
      }));
    }
    search.addEventListener("input",paint);
    dashboard.api("admin").then(admin=>{
      if(!dialog.open)return;
      devices=ui.roleDevices(admin.targets||[],rec,role);paint();
    }).catch(error=>{if(dialog.open)status.textContent=error.message;});
  }

  function editRunPath(pathField, target, trigger, apply) {
    const title=["更改"+pathField.label,target].filter(Boolean).join(" · ");
    const picker=runPicker(title,trigger);
    if(!picker)return;
    const {dialog,body}=picker;
    const form=el("form",null,"wf-bind-form");
    const value=input(pathField.value,"输入或粘贴路径");
    value.required=true;value.maxLength=4096;
    const choices=el("div",null,"wf-run-options"), status=el("p",null,"muted");
    status.setAttribute("role","status");
    const actions=el("div",null,"actions");
    const submit=el("button","使用此路径","primary");submit.type="submit";
    actions.append(submit);
    let browseRead=0, saving=false;
    async function browse(path, requested=false){
      const read=++browseRead;
      choices.replaceChildren();status.textContent="正在读取目录…";
      try{
        const result=await dashboard.api("files/list","POST",{target,path});
        if(!dialog.open||read!==browseRead)return;
        value.value=result.path;
        status.textContent="";
        if(result.parent)choices.append(button("上一级",()=>browse(result.parent),"quiet wf-run-option"));
        for(const entry of result.entries.filter(item=>item.kind==="directory")){
          choices.append(button(entry.name,()=>browse(entry.path),"quiet wf-run-option"));
        }
        if(!choices.children.length)status.textContent="此目录下没有子目录。";
        if(!requested)value.focus({preventScroll:true});
      }catch(error){
        if(dialog.open&&read===browseRead)status.textContent=error.message || "无法打开目录，可以直接填写路径。";
      }
    }
    if(target&&["cwd","destination_dir"].includes(pathField.field))actions.prepend(button("浏览目录",()=>browse(value.value.trim()||"/",true)));
    value.addEventListener("input",()=>{++browseRead;status.textContent="";choices.replaceChildren();});
    form.append(field(pathField.label,value),actions,status,choices);
    form.addEventListener("submit",async event=>{
      event.preventDefault();
      const path=value.value.trim();
      if(saving||!path)return;
      ++browseRead;saving=true;submit.disabled=true;
      try{
        const error=await apply(path);
        if(!dialog.open)return;
        if(error){status.textContent=error.message;value.focus();}
        else dialog.close();
      }finally{saving=false;submit.disabled=false;}
    });
    body.append(form);dialog.showModal();value.focus();
  }

  function changeLocations(row,environment,trigger,seed=null,priorRun=null){
    const token=generation;
    if(pending[row.id]){void setup(row.id);return;}
    return ui.changeLocations({row,environment,trigger,seed,api,picker:runPicker,write:repeatableWrite,
      apply:(settings,saved,review)=>{
        if(!live(token))return;
        if(saved)void library(libraryOffset);
        void setup(row.id,false,priorRun,null,saved?null:settings,review,{environment:saved,revision:row.revision});
      }});
  }

  function showDetails(rec, runAfterBind = false, priorRun = null, restoredSettings = null, chosenEnvironment) {
    const token=open("setup");current=rec;
    selectFlowId(rec.id);
    const doc=rec.definition;
    const launch=button("核对运行",()=>start(),"primary");
    const edit=button("编辑步骤",()=>showEditor(rec,doc,null,priorRun));
    const deleteKey = "delete:"+rec.id;
    const remove = button("删除工作流", async () => {
      const accepted = await dashboard.confirm("工作流的步骤、设备与目录绑定、随工作流保存的脚本副本将永久删除。本任务的本机运行环境也将删除，无法撤销。历史运行与日志保留，可继续查看。",
        {title:`删除「${rec.name}」？`,acceptLabel:"永久删除工作流"});
      if (accepted && live(token) && !pending[deleteKey]) {
        detailViews.setOpen(more,false);
        await submitDeletion(deleteKey,{id:rec.id,revision:rec.revision,request_id:id(),name:rec.name});
      }
    },"danger wf-delete");
    remove.dataset.wfDeleteCurrent = rec.id;
    remove.disabled = Boolean(pending[deleteKey]);
    const controls=el("div",null,"actions wf-detail-tools");
    controls.id="wf-detail-tools";
    const more=details("更多操作",controls);
    const group=button("移动到分组",()=>{
      detailViews.setOpen(more,false);
      openWorkflowGroups(detailViews.trigger(more),rec);
    });
    present(rec,[more,edit,launch]);
    const groups=button("管理分组",()=>{
      detailViews.setOpen(more,false);
      openWorkflowGroups(detailViews.trigger(more));
    },"quiet wf-single-groups");
    if (window.rmgTerminalGuide) controls.append(button("操作手册",()=>{
      detailViews.setOpen(more,false);
      detailViews.trigger(more)?.focus({preventScroll:true});
      window.rmgTerminalGuide({workflow_id:rec.id});
    }));
    controls.append(group,groups,button("导出分享",()=>exportFlow(rec)),button("让 Agent 修改",()=>agentHandoff(rec)),remove);
    const setupBody=el("div");
    if(doc.description)setupBody.append(el("p",doc.description,"muted wf-description"));
    const recent=el("div",null,"wf-recent");
    const configPanel=el("section",null,"wf-run-config");
    configPanel.setAttribute("aria-label","本次运行配置");
    const configBody=el("div"), stepPreview=el("div");
    const original=button("更改默认位置",()=>{
      detailViews.setOpen(more,false);
      setup(rec.id,true,priorRun);
    });
    const relocate=button("换设备或目录",()=>changeLocations(rec,environments.named(draftSettings),relocate,draftSettings,priorRun));
    relocate.disabled=true;
    if(doc.roles.length){
      controls.insertBefore(original,group);
      configPanel.append(configBody);setupBody.append(configPanel);
    }
    setupBody.append(recent,stepPreview);
    stepPreview.append(configuredSteps(rec,priorRun));
    api("runs",{id:rec.id,limit:1}).then(({runs})=>{
      if(!live(token)||!runs.length)return;
      const run=runs[0];
      const summary=el("span","最近运行");
      summary.append(statusMark(run.state,states[run.state]||run.state));
      recent.append(summary,button("查看这次运行",()=>viewRun(run.id,rec),"quiet"));
    }).catch(()=>{ /* Run history remains available from its tab. */ });
    const recover=el("div",null,"wf-recovery"), review=el("div",null,"wf-run-preview");
    space.append(recover,review,setupBody);
    let submitting=false, readingConfig=false, config=null;
    let draftSettings=restoredSettings||{};
    let changing=false;
    const environments=doc.roles.length?ui.taskEnvironments(rec,configPanel,{api,picker:runPicker,write:repeatableWrite,
      live:()=>live(token),load:loadRunConfig,fail:failure,notify:message,
      listChanged:hasEntries=>{
        original.textContent=hasEntries?"编辑原始位置":"更改默认位置";
      },
      busy:value=>{changing=value;configBody.inert=value;recovery();}}):null;
    const hasSettings=()=>Object.keys(draftSettings).length>0;
    const readiness=()=>Boolean(config && !config.missing_roles.length && !config.missing_paths.length);
    const baseRequest=()=>{
      const environment=environments?.named(draftSettings);
      return {id:rec.id,revision:rec.revision,...(environment?{environment_id:environment}:hasSettings()?{run_settings:draftSettings}:{})};
    };
    const triggerKey=trigger=>trigger.dataset.wfRunInput;
    const restoreInput=key=>[...configBody.querySelectorAll("[data-wf-run-input]")].find(item=>item.dataset.wfRunInput===key);
    async function loadRunConfig(next=draftSettings,focusKey){
      if(readingConfig||submitting||setupBody.hidden||!live(token))return Error("任务正在核对或更新，请稍后再试。");
      const dialog=focusKey?runConfigDialog:null;
      readingConfig=true;configBody.inert=true;recovery();
      try{
        const loaded=await api("run-config",{id:rec.id,revision:rec.revision,run_settings:next});
        if(!live(token))return Error("当前工作流已切换。");
        if(dialog&&!dialog.open)return Error("已取消本次选择。");
        config=loaded;draftSettings=next;
        paintConfig(focusKey);
        return null;
      }catch(error){
        if(live(token)&&!config){
          const actions=el("div",null,"actions");
          actions.append(hasSettings()?button("恢复默认",()=>loadRunConfig({})):
            button("重新读取运行配置",()=>loadRunConfig()));
          actions.append(button("核对默认位置",()=>setup(rec.id,true,priorRun,error)));
          configBody.replaceChildren(el("p",error.message,"muted"),actions);
        }
        return error;
      }finally{
        readingConfig=false;configBody.inert=false;recovery();
        if(focusKey&&!runConfigDialog?.open)restoreInput(focusKey)?.focus({preventScroll:true});
      }
    }
    function paintConfig(focusKey) {
      environments.paint(config,draftSettings);
      const title=el("h3","本次运行配置"), header=el("header",null,"wf-run-config-heading");
      const reset=button(configPanel.dataset.hasEnvironments==="true"?"撤销本次调整":"恢复默认",async ()=>{
        const error=await loadRunConfig(environments.reset());
        if(!live(token))return;
        if(error)failure(error);
        else {
          const feedback=configBody.querySelector(".wf-run-config-note");
          if (readiness()) {
            feedback.hidden=false;
            feedback.textContent=environments.named(draftSettings)?"已恢复所选环境。":
              configPanel.dataset.hasEnvironments==="true"?"已恢复原始位置。":"使用默认设备和目录。";
            launch.focus({preventScroll:true});
          } else configBody.querySelector("[data-wf-missing]:enabled")?.focus();
          window.rmgMotion?.reveal(feedback,"status");
        }
      });
      reset.hidden=!environments.changed(draftSettings);
      header.append(title,reset,relocate,environments.controls);
      const cards=el("div",null,"wf-run-config-cards");
      for(const role of doc.roles){
        const actual=config.bindings[role.key], card=el("div",null,"wf-run-config-role");
        const changeBinding=button(null,()=>{
          editRunBinding(rec,role,actual,changeBinding,async (selected,identity)=>{
            const bindings={...draftSettings.bindings}, paths={...draftSettings.paths};
            const expected_target_generations={...draftSettings.expected_target_generations};
            bindings[role.key]=selected;
            if(identity)expected_target_generations[role.key]=identity;
            if(selected!==actual){
              for(const item of config.fields.filter(item=>item.role===role.key)){
                if(!paths[item.step_id]?.[item.field])continue;
                const {...remaining}=paths[item.step_id];
                delete remaining[item.field];
                if(Object.keys(remaining).length)paths[item.step_id]=remaining;
                else delete paths[item.step_id];
              }
            }
            const next={...draftSettings,bindings,paths};
            if(Object.keys(expected_target_generations).length)next.expected_target_generations=expected_target_generations;
            return loadRunConfig(next,triggerKey(changeBinding));
          });
        });
        const name=el("span");
        if(actual){
          const action=role.kind==="device"?"更换设备":"更换目录";
          const text=locationText(el(role.kind==="device"?"strong":"code"),config,
            names=>names[role.key] ? names[role.key]+" · "+actual : actual,
            location=>changeBinding.setAttribute("aria-label",[action,role.label,location].join(" · ")));
          name.append(el("small",role.label,"muted"),text);
        }else{
          name.textContent="选择"+role.label;
          name.className="wf-select-role";
          changeBinding.dataset.wfMissing="";
        }
        changeBinding.append(name);
        changeBinding.classList.add("wf-run-config-value");
        changeBinding.dataset.wfRunInput="role:"+role.key;
        card.append(changeBinding);
        const fields=config.fields.filter(item=>item.role===role.key);
        for(const item of fields.filter(row=>!row.linked_to)){
          const line=el("div",null,"wf-run-config-path");
          const pathLabel=fields.filter(other=>other.label===item.label).length>1?
            [item.step_label,item.label].filter(Boolean).join(" · "):item.label;
          const text=el("span");
          text.append(el("small",pathLabel,"muted"),el("code",item.value||"待填写"));
          const linked=fields.filter(row=>row.linked_to===item.step_id+"."+item.field);
          if(linked.length){
            const list=el("details",null,"wf-env-linked");
            list.append(el("summary","同步调整 "+linked.length+" 处路径"));
            for(const row of linked)list.append(el("small",row.step_label+" · "+(row.value||"待填写")));
            line.append(list);
          }
          const change=button(null,()=>{
            editRunPath(item,role.kind==="device"?actual:null,change,async path=>{
              const paths={...draftSettings.paths,[item.step_id]:{...draftSettings.paths?.[item.step_id],[item.field]:path}};
              return loadRunConfig({...draftSettings,paths},triggerKey(change));
            });
          });
          change.append(text);
          change.classList.add("wf-run-config-value");
          change.setAttribute("aria-label",[item.value?"更换":"填写",role.label,item.step_label,item.label,item.value||"待填写"].filter(Boolean).join(" · "));
          change.dataset.wfRunInput="path:"+item.step_id+":"+item.field;
          if(!item.value)change.dataset.wfMissing="";
          change.disabled=!actual;line.prepend(change);card.append(line);
        }
        cards.append(card);
      }
      const note=el("p",readiness()?(environments.changed(draftSettings)?"调整仅用于本次运行。":""):
        config.missing_roles.length?"请先选择尚未配置的运行位置。":"请填写尚未确认的路径。","muted wf-run-config-note");
      note.setAttribute("role","status");
      note.hidden=!note.textContent;
      configBody.replaceChildren(header,cards,note);
      const effective=new Map(config.fields.map(item=>[item.step_id+":"+item.field,item.value]));
      const previewDoc={...doc,steps:doc.steps.map(step=>{
        const view={...step};
        const mapped=config.fields.find(f=>f.step_id===step.id&&f.field==="command_dir");
        if(mapped)view.action=mapped.command||"待填写命令目录";
        if(step.argument)view.action+=" "+(draftSettings.arguments?.[step.id]??step.argument.default_option);
        if(step.kind==="test")view.parameters={...step.parameters,...draftSettings.test_parameters?.[step.id]};
        for(const key of Object.keys(step))
          if(effective.has(step.id+":"+key))view[key]=effective.get(step.id+":"+key)??"待填写";
        view.label=effectiveStepLabel(step,view);
        return view;
      })};
      stepPreview.replaceChildren(configuredSteps(rec,priorRun,previewDoc,config));
      if(focusKey&&runConfigDialog?.open){
        const dialog=runConfigDialog;
        dialog.addEventListener("close",()=>restoreInput(focusKey)?.focus({preventScroll:true}),{once:true});
      }
    }
    function issue(error){
      failure(error);review.replaceChildren();setupBody.hidden=false;launch.hidden=false;edit.hidden=false;more.hidden=false;
      const problem=error.details||{};
      const inputKey=problem.step_id&&problem.field?
        "path:"+problem.step_id+":"+problem.field:problem.role?"role:"+problem.role:null;
      const inputControl=inputKey&&restoreInput(inputKey);
      if(inputControl&&!inputControl.disabled){
        review.append(button("调整本次配置",()=>inputControl.click()));
      }else if(problem.field==="workspace" && problem.role){
        review.append(button("修改项目目录",()=>setup(rec.id,true,priorRun,error)));
      }else if(doc.steps.some(s=>s.id===problem.step_id)){
        const edit=button("修改第 "+(doc.steps.findIndex(s=>s.id===problem.step_id)+1)+" 步",
          ()=>showEditor(rec,doc,{...problem,message:error.message},priorRun));
        edit.dataset.wfEditStep=problem.step_id;review.append(edit);
      }
    }
    const lookingUp=new Set();
    async function findReceipt(rid){
      if(!rid||lookingUp.has(rid)||pending[rec.id]!==rid)return;
      lookingUp.add(rid);
      try{
        for(const delay of [0,350,1200,3000]){
          if(delay)await new Promise(resolve=>setTimeout(resolve,delay));
          if(!live(token)||pending[rec.id]!==rid||!active)return;
          try{
            const run=await api("request-get",{id:rec.id,request_id:rid});
            if(!live(token)||pending[rec.id]!==rid||!active)return;
            if(run.workflow_id!==rec.id||run.request_id!==rid||!run.id)break;
            remember(rec.id,null);viewRun(run.id,rec,run);return;
          }catch{/* The original write may still be in flight. Never resend it. */}
        }
      }finally{
        lookingUp.delete(rid);
        if(live(token)&&pending[rec.id]===rid)recovery();
      }
    }
    function recovery(){
      const rid=pending[rec.id];
      if(submitting)launch.setAttribute("aria-busy","true");
      else launch.removeAttribute("aria-busy");
      relocate.disabled=changing||submitting||Boolean(rid)||readingConfig||!config;
      launch.disabled=changing||submitting||Boolean(rid)||(doc.roles.length>0&&(readingConfig||!readiness()));recover.replaceChildren();
      configPanel.inert=submitting||readingConfig||changing;
      if(!rid)return;
      if(submitting||lookingUp.has(rid)){
        recover.append(waiting(submitting?"正在提交…":"正在查找运行记录…"));return;
      }
      recover.append(el("p","尚未找到运行记录，已暂停重复提交。"));
      recover.append(button("查询本次提交",()=>{void findReceipt(rid);recovery();}),button("结束这次查询",async()=>{
        if(await dashboard.confirm("结束查询会保留已有运行记录。准备重新运行前，请先核对这次是否已经执行。")&&live(token)&&pending[rec.id]===rid){remember(rec.id,null);recovery();}
      }));
    }
    async function start(reviewed=null){
      if(!live(token)||changing||readingConfig||submitting||pending[rec.id])return;
      if(doc.roles.length&&!readiness())return;
      if(!reviewed&&typeof runAfterBind==="string"){
        const source=runAfterBind;runAfterBind=false;
        const request=baseRequest();
        if(!request.environment_id&&!request.run_settings)reviewed={...request,repeat_from:source};
      }
      if(!reviewed){
        const startedVisit=visit;
        submitting=true;recovery();launch.textContent="正在核对…";message();
        try{
          // Confirm exactly the configuration that produced this preview.
          const request=structuredClone(baseRequest());
          const plan=await api("preflight",request);
          if(!live(token)||startedVisit!==visit)return;
          if(!/^[0-9a-f]{64}$/.test(plan.review_token))throw Error("缺少有效的核对结果，请重新核对运行。");
          const rows=commandList(doc,true,config?.bindings||rec.bindings,plan,priorRun);
          const dismiss=()=>{review.replaceChildren();launch.hidden=false;edit.hidden=false;more.hidden=false;setupBody.hidden=false;};
          const cancel=()=>{dismiss();launch.focus();window.rmgMotion?.reveal(launch,"status");};
          const confirm=button("确认并运行",()=>{
            if(!review.contains(confirm))return;
            dismiss();start({...request,review_token:plan.review_token});
          },"primary");
          const title=priorRun?"用当前版本开始新运行":"核对本次运行";
          const heading=el("h3",title);
          heading.tabIndex=-1;
          review.replaceChildren(heading,rows,confirm,button("取消运行",cancel));
          setupBody.hidden=true;launch.hidden=true;edit.hidden=true;more.hidden=true;
          // Repeated Enter on the preflight button must never start the run.
          if(document.activeElement===document.body||workarea.contains(document.activeElement))heading.focus();
          review.onkeydown=event=>{
            if(event.key==="Escape"&&!event.defaultPrevented&&!event.isComposing&&review.contains(confirm)){
              event.preventDefault();cancel();
            }
          };
          window.rmgMotion?.reveal(heading,"forward");
        }catch(error){if(live(token))issue(error);}
        finally{submitting=false;launch.textContent="核对运行";recovery();}
        return;
      }
      const rid=id(),startedVisit=visit;
      let recheck=false;
      submitting=true;recovery();launch.textContent="正在提交…";message();
      remember(rec.id,rid);
      try {
        const run=await api("run",{...reviewed,request_id:rid});
        if(pending[rec.id]===rid)remember(rec.id,null);
        if(live(token)&&visit===startedVisit)viewRun(run.id,rec,run);
      } catch(error) {
        const rejected=["target_binding_changed","workflow_conflict","workflow_binding_required","workflow_workspace_required",
          "workflow_revision_conflict","invalid_workflow_package","invalid_workflow_step","invalid_workflow",
          "workflow_review_required","workflow_review_changed","workflow_run_paths_required","invalid_params"];
        if((rejected.includes(error.code)||error.details?.business_input==="not_sent")&&pending[rec.id]===rid)remember(rec.id,null);
        if(live(token)&&pending[rec.id]===rid){void findReceipt(rid);return;}
        if(live(token)&&reviewed.repeat_from&&error.code==="workflow_review_changed"){
          recheck=true;return;
        }
        if(live(token)){
          issue(error);
          if(["workflow_conflict","workflow_revision_conflict"].includes(error.code))recover.before(button("查看最新版本",()=>setup(rec.id,false,priorRun)));
        }
      } finally {
        submitting=false;launch.textContent="核对运行";recovery();
        if(recheck&&live(token)&&visit===startedVisit)void start();
      }
    }
    if(pending[rec.id])void findReceipt(pending[rec.id]);
    recovery();
    if(doc.roles.length){
      configBody.append(waiting("正在读取运行配置…"));
      let initializing=false;
      const initialize=async()=>{
        if(initializing||!live(token))return;
        initializing=true;
        try{
          const initial=await environments.init(restoredSettings,chosenEnvironment);
          if(!live(token))return;
          const error=await loadRunConfig(initial);
          if(!error&&runAfterBind)void start();
        }catch(error){
          if(live(token))configBody.replaceChildren(el("p",error.message+" 未选择其他设备。可核对原始位置，再点「需更新」查看旧配置。","muted"),button("重新读取环境",initialize),
            button("核对原始位置",()=>setup(rec.id,false,priorRun,null,{})));
        }finally{initializing=false;}
      };
      refreshRunConfig=()=>{if(!config&&!readingConfig&&configBody.querySelector("p:only-child"))void initialize();};
      void initialize();
    }else if(runAfterBind)start();
  }

  function showLocations(token,rec,context,targets,priorRun,issue) {
    const doc=rec.definition, choices=new Map();
    const devices=doc.roles.filter(role=>role.kind==="device");
    const reselect=new Set();
    const write=repeatableWrite("bind");
    let busy=false, reading=false, read=0;
    present(rec);
    const layout=el("div",null,"wf-bind-layout"), preview=el("div",null,"wf-binding-preview");
    const previewTitle=el("h3","执行步骤");
    const form=el("form",null,"wf-bind-form");
    form.noValidate=true;
    form.append(el("h3","选择运行位置"));
    const deviceControl=(role,rows,selected)=>{
      const options=rows.map(t=>[t.name,[t.display_name||t.name,t.config?.host].filter(Boolean).join(" · ")]);
      if(!reselect.has(role.key))options.unshift(["","暂不绑定"]);
      const control=ui.choiceGroup(role.label,options,selected);
      if(!options.length)control.append(el("small","暂无可用于此步骤的设备，已保留原位置。","muted"));
      return control;
    };
    for(const role of doc.roles){
      const saved=(issue?.attempted?.bindings||rec.bindings)[role.key]||"";
      let control;
      if(role.kind==="device"){
        const candidates=ui.roleDevices(targets,rec,role);
        const current=candidates.find(item=>item.name===saved);
        const generation=(issue?.attempted?.expected_target_generations||rec.binding_generations)[role.key];
        if(saved&&(!current||generation!==current.target_generation))reselect.add(role.key);
        const selected=reselect.has(role.key)?"":saved || (candidates.length===1?candidates[0].name:"");
        control=deviceControl(role,candidates,selected);
      } else {
        control=input(saved,context.home.startsWith("/")?"例如 /home/me/project":"例如 D:\\projects\\app");
      }
      control.dataset.wfRole=role.key;choices.set(role.key,control);
      if(role.kind==="device")form.append(control);
      else form.append(field(role.label,control),el("small","管理器 · "+context.system,"muted"));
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
    const unresolved=()=>devices.find(({key})=>reselect.has(key)&&!choices.get(key).value);
    async function bind(){
      const bindings=values(),generations={};
      for(const role of doc.roles.filter(r=>r.kind==="device"&&bindings[r.key])){
        const alias=bindings[role.key], target=targets.find(t=>t.name===alias);
        const generation=reselect.has(role.key)||rec.bindings[role.key]!==alias?target?.target_generation:rec.binding_generations[role.key];
        if(!generation)throw Error("设备列表已变化，请重新读取并选择设备。");
        generations[role.key]=generation;
      }
      const body={id:rec.id,revision:rec.revision,bindings,expected_target_generations:generations};
      return currentBinding(await write(body));
    }

    const save=el("button","保存默认位置","primary");save.type="submit";
    const update=()=>{
      save.hidden=!changed();
      const pending=unresolved();
      save.disabled=reading||Boolean(pending);
      if(reselect.size)message(pending?"「"+pending.label+"」的原设备已变化或不可用。请重新选择，其他位置已保留。":"");
      preview.replaceChildren(previewTitle,commandList(doc,true,values()));
    };
    update();
    form.addEventListener("input",update);form.addEventListener("change",update);
    if(devices.length)refreshLocations=async()=>{
      const attempt=++read, origin=visit;
      reading=true;save.disabled=true;
      try {
        const admin=await dashboard.api("admin");
        if(!live(token)||origin!==visit||attempt!==read)return;
        const next=admin.targets;
        for(const role of devices){
          const control=choices.get(role.key), alias=control.value;
          const candidates=ui.roleDevices(next,rec,role);
          const before=targets.find(item=>item.name===alias), after=candidates.find(item=>item.name===alias);
          const changedDevice=Boolean(alias)&&(!after||before?.target_generation!==after.target_generation);
          if(changedDevice)reselect.add(role.key);
          const selected=changedDevice?"":alias;
          const replacement=deviceControl(role,candidates,selected);
          replacement.dataset.wfRole=role.key;
          const focused=control.contains(document.activeElement);
          control.replaceWith(replacement);
          choices.set(role.key,replacement);
          if(focused)replacement.focus();
        }
        targets=next;noDevices.hidden=Boolean(next.length);retryDevices.hidden=true;reading=false;
        message();update();
      } catch(error) {
        if(live(token)&&origin===visit&&attempt===read){
          failure(error);
          retryDevices.hidden=false;
        }
      }
    };
    const retryDevices=button("重试读取设备",()=>{retryDevices.hidden=true;refreshLocations();});
    retryDevices.hidden=true;form.append(retryDevices);
    const actions=el("div",null,"actions");actions.append(save,button("取消选择",()=>setup(rec.id,false,priorRun)));
    async function apply(){
      if(!live(token)||busy||reading||unresolved())return;
      const startedVisit=visit;
      busy=true;form.inert=true;message();
      try{
        const saved=changed()?await bind():rec;
        if(!live(token)||startedVisit!==visit)return;
        showDetails(saved,false,priorRun);
        message("已保存默认位置。");
      }catch(error){
        if(live(token)) {
          if(error.code==="workflow_revision_conflict")retry(token,()=>setup(rec.id,true,priorRun),error);
          else if(["target_binding_changed","target_not_found"].includes(error.code)&&refreshLocations){
            await refreshLocations();
            if(live(token)&&startedVisit===visit){
              form.inert=false;
              choices.get(error.details?.role)?.focus();
            }
          } else {
            failure(error);form.inert=false;
            choices.get(error.details?.role)?.focus();
          }
        }
      }finally{busy=false;form.inert=false;}
    }
    form.addEventListener("submit",event=>{event.preventDefault();apply();});
    form.append(actions);layout.append(preview,form);space.append(layout);
    const focus=[...choices.values()].find(control=>!control.value)||choices.values().next().value;
    if(issue?.message){
      message(issue.message,true);(choices.get(issue.details?.role)||focus)?.focus();
    }else focus?.focus();
  }
  function markLoading(container) {
    container.setAttribute("aria-busy","true");
    setTimeout(()=>{
      if (!container.isConnected || container.hasChildNodes() || !container.hasAttribute("aria-busy")) return;
      const note=el("div","正在读取运行记录…","wf-reading muted");
      note.setAttribute("role","status");
      container.append(note);
    },180);
  }
  function finishLoading(container) {
    if (!container?.hasAttribute("aria-busy")) return;
    container.removeAttribute("aria-busy");
    container.querySelector(".wf-reading")?.remove();
  }
  async function history(rec) {
    const returning = screen === "run" && rec.id === historyFilter?.id ? runId : null;
    if (!returning) historyOffset=0;
    const token=open("history");
    historyFilter=rec;
    current=rec;
    selectFlowId(rec.workflow_deleted ? null : rec.id);
    present(rec,[],"history");
    const list=el("div",null,"wf-library wf-history-list");
    list.id="wf-history";
    markLoading(list);
    space.append(list);
    const origin=document.activeElement, openedVisit=visit;
    if (!await refreshHistory(token) || !live(token) || openedVisit!==visit) return;
    const row = [...list.querySelectorAll("[data-wf-history-run]")].find(item=>item.dataset.wfHistoryRun===returning);
    window.rmgMotion?.reveal(row?.closest("article") || list.firstElementChild, returning ? "back" : "content");
    if (row && (document.activeElement===origin || document.activeElement===workhead.querySelector("h2"))) {
      row.focus({preventScroll:true});
      row.scrollIntoView({block:"nearest"});
    }
  }
  async function refreshHistory(token) {
    const list=space.querySelector("#wf-history");
    if(!list || !historyFilter)return;
    const read=++historyRead;
    try{
      const result=await api("runs",{id:historyFilter.id,offset:historyOffset,limit:pageSize});
      if(!live(token)||read!==historyRead)return;
      const signature=JSON.stringify([historyOffset,result.total,result.runs]);
      if(signature===historySignature)return true;
      historySignature=signature;
      const focus=list.contains(document.activeElement)?document.activeElement.dataset.wfHistoryRun:null;
      list.replaceChildren();
      for(const run of result.runs){
        const row=el("article",null,"wf-row"),summary=el("div");
        row.dataset.state=run.state;
        row.dataset.wfHistoryRecord=run.id;
        summary.append(el("strong",states[run.state]||run.state)," ",el("span",new Date(run.created_at*1000).toLocaleString(),"muted"));
        if(run.name!==historyFilter.name)summary.append(el("p",run.name));
        if(run.workflow_deleted)summary.append(" ",statusMark(null,"工作流已删除"));
        const bindings=run.bindings||{};
        const roleOrder=new Set([...historyFilter.definition.roles.map(role=>role.key),...Object.keys(bindings)]);
        const locations=[...new Set([...roleOrder].map(role=>bindings[role]).filter(Boolean))];
        if(locations.length)summary.append(el("p",locations.join(" · "),"wf-history-route"));
        if(run.issue){
          const issue=run.issue;
          summary.append(el("p",["第 "+issue.step_number+" 步",issue.label,issue.location,issue.reason].filter(Boolean).join(" · "),"wf-history-issue"));
        }
        if(run.conflict){
          summary.append(el("p",["第 "+run.conflict.step_number+" 步","等待选择是否覆盖",
            run.conflict.destination_location,run.conflict.destination_path].filter(Boolean).join(" · "),"wf-history-issue"));
        }
        const openRun=button(run.conflict?"处理同名文件":"查看",()=>viewRun(run.id,historyFilter));
        openRun.dataset.wfHistoryRun=run.id;
        summary.id="wf-record-"+run.id;
        openRun.setAttribute("aria-describedby",summary.id);
        row.append(summary,openRun);list.append(row);
      }
      if(!result.runs.length)list.append(el("p","暂无运行记录。","empty"));
      paginate(list,historyOffset,result.total,n=>{historyOffset=n;refreshHistory(token);});
      if(focus)[...list.querySelectorAll("[data-wf-history-run]")].find(row=>row.dataset.wfHistoryRun===focus)?.focus({preventScroll:true});
      return true;
    }catch(error){if(live(token)&&read===historyRead)failure(error);return false;}
    finally{if(read===historyRead)finishLoading(list);}
  }
  function viewRun(rid,rec,loaded=null,stepId=null,fromRecords=false) {
    const fromHistory=rec && screen==="history" && rec===historyFilter;
    const token=open("run");current=rec;runId=rid;runStepId=stepId;runFromRecords=fromRecords;
    if (stepId) runStepReveal = {stepId, visit, focus: document.activeElement};
    if(rec)selectFlowId(rec.workflow_deleted ? null : rec.id);
    if (fromHistory) historyFilter=rec;
    present(rec,[],fromHistory?"history":"steps","读取运行记录");
    if (fromHistory) {
      const back=button("返回运行列表",()=>history(historyFilter),"quiet wf-history-back");
      back.setAttribute("aria-label","返回运行列表");
      space.append(back);
      back.scrollIntoView({block:"nearest"});
    }
    const box=el("div",null,"wf-run");
    markLoading(box);
    space.append(box);
    if(loaded&&loaded.id===rid)paintRun(token,loaded);
    refreshRun(token);
  }
  async function refreshRun(token) {
    const wanted=runId,read=++runRead;try{
      const run=await api("status",{run_id:wanted});
      if(live(token)&&read===runRead&&runId===wanted&&run.id===wanted){paintRun(token,run);return run;}
    }catch(error){if(live(token)&&read===runRead)failure(error);}
    finally{if(live(token)&&read===runRead)finishLoading(space.querySelector(".wf-run"));}
  }
  function closeLog() {
    stopLog?.();
    stopLog=null;
    if(!runInspector)return;
    const previous=runInspector.openLog;
    runInspector.openLog=null;
    if(previous?.open)previous.close();
    runInspector.log.replaceChildren();
  }
  function logToggle(run,step,reference) {
    const key=JSON.stringify([reference.kind,reference.id,reference.purpose]);
    const control=button("查看原日志",()=>openLog(run,step,reference,key));
    control.dataset.wfLog=step.id;
    control.dataset.wfLogKey=key;
    control.setAttribute("aria-controls","wf-original-log");
    control.setAttribute("aria-haspopup","dialog");
    return control;
  }
  function openLog(run,step,reference,key) {
    if(runId!==run.id || !runInspector?.log) return;
    closeLog();
    const token=generation, host=el("div",null,"detail-view-content wf-log");
    const dialog=el("dialog",null,"detail-view-dialog wf-log-dialog"), header=el("div",null,"dialog-heading");
    const title=el("h2","原日志");
    dialog.id="wf-original-log";
    title.id="wf-original-log-title";
    title.tabIndex=-1;
    dialog.setAttribute("aria-labelledby",title.id);
    const close=()=>dialog.close();
    header.classList.add("detail-view-heading");
    header.append(title,button("返回",close));
    dialog.append(header,host);
    runInspector.openLog=dialog;
    runInspector.log.append(dialog);
    dialog.addEventListener("close",()=>{
      if(runInspector?.openLog!==dialog)return;
      closeLog();
      [...runInspector.body.querySelectorAll("[data-wf-log]")].find(control=>control.dataset.wfLogKey===key)
        ?.focus({preventScroll:true});
    });
    dashboard.onBackdropClick?.(dialog,close);
    dialog.showModal();
    title.focus({preventScroll:true});
    const stream=step.diagnostic?.stream_sizes?.stderr>0 || step.evidence?.stderr || reference.kind==="job" ? "stderr" : "stdout";
    stopLog=ui.logViewer(host,reference,stream,()=>live(token)&&host.isConnected);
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
        links.append(logToggle(run,step,ref));
      }
    }
    if(!run.workflow_deleted && !unknown && run.state!=="unknown" && !run.revision_changed){
      if(run.retryable_step?.id===step.id){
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
    if (!previous || previous.state!==run.state || run.steps.some((step,i)=>step.state!==previous.steps[i]?.state))
      progressUntil=performance.now()+8000;
    // A retry, confirmation or file decision can change the state between
    // polls. Only the server knows whether this run is still the latest one.
    if (previous?.state !== run.state) {
      void library(libraryOffset);
    }
    const box=space.querySelector(".wf-run");
    if(!current?.id || (run.workflow_deleted && !current.workflow_deleted)){
      current={id:run.workflow_id,name:run.name,definition:run.definition,bindings:run.bindings,workflow_deleted:run.workflow_deleted};
      selectFlowId(run.workflow_deleted ? null : run.workflow_id);
      if(historyFilter?.id===run.workflow_id) historyFilter=current;
      present(current,[],run.workflow_deleted || historyFilter ? "history" : "steps");
    }else if(!previous){
      present({...current,definition:run.definition,bindings:run.bindings},[],historyFilter?"history":"steps");
    }
    const waitingOnFile = run.state==="waiting" && run.steps.some(step=>step.state==="waiting" && step.conflict && !step.conflict_resolution);
    if(!runInspector){
      const runStatus=el("p",null,"wf-run-status"), toolbar=el("div",null,"actions wf-run-actions");
      runStatus.setAttribute("role","status");
      runStatus.append(el("strong"),el("span",null,"muted"));
      const list=el("ol",null,"wf-run-steps"), layout=el("div",null,"wf-step-layout");
      const inspector=el("section",null,"wf-step-details wf-run-inspector");
      inspector.setAttribute("aria-label","选中步骤的运行记录");
      const body=el("div"),log=el("div"), notes=el("div",null,"wf-run-notes");
      inspector.append(body,log);
      layout.append(list,inspector);
      box.dataset.wfRunId=run.id;
      if(historyFilter && run.created_at) {
        const time = el("time",new Date(run.created_at*1000).toLocaleString(),"wf-history-time muted");
        time.dateTime = new Date(run.created_at*1000).toISOString();
        box.before(time);
      }
      const reason=el("div",null,"wf-run-reason");
      finishLoading(box);
      box.append(runStatus,reason,toolbar,layout,notes,details("查看运行编号",el("code",run.id)));
      runInspector={runStatus,reason,toolbar,list,inspector,body,log,notes};
    }
    const {runStatus,reason,toolbar,list,inspector,body,notes}=runInspector;
    const complete=run.steps.filter(step=>step.state==="succeeded").length;
    const updateLabel=(element,value)=>{
      if(element.textContent===value)return;
      element.textContent=value;
      if(previous)window.rmgMotion?.reveal(element,"status");
    };
    const problem=run.steps.find(step=>["failed","unknown","waiting"].includes(step.state));
    const stateLabel=waitingOnFile?"等待选择是否覆盖":states[run.state]||run.state;
    updateLabel(runStatus.firstElementChild,problem ? stateLabel+" · 第 "+(run.steps.indexOf(problem)+1)+" 步" : stateLabel);
    const first = run.definition?.steps?.[0];
    const simple = run.steps.length===1 && ["remote","local"].includes(run.steps[0].kind) &&
      !first?.capture_version && !first?.verify_version_from && !first?.produces && !run.verification &&
      !run.steps[0].evidence?.version_id && !run.steps[0].evidence?.produced_file &&
      ["queued","running","succeeded"].includes(run.state) && !problem;
    list.hidden=simple;list.parentElement.classList.toggle("wf-single-result",simple);
    updateLabel(runStatus.lastElementChild,simple?"":complete+" / "+run.steps.length+" 步完成");
    if (runStatus.dataset.state!==run.state) runStatus.dataset.state=run.state;
    updateLabel(reason,problem?.diagnostic?.reason || "");
    async function mutate(action, extra, trigger) {
      if(!live(token)||runId!==run.id||displayedRun?.workflow_deleted||trigger.disabled||runWrites.has(run.id))return;
      runWrites.add(run.id);trigger.disabled=true;trigger.setAttribute("aria-busy","true");
      message("正在提交本次操作…");
      try{
        await api(action,{run_id:run.id,...extra});
        if(live(token)&&runId===run.id){message();await refreshRun(token);}
      }
      catch(error){
        if(live(token)&&runId===run.id){
          if((["retry","select-file","resolve-conflict"].includes(action)||extra.test_run_id)&&(!error.code||error.code==="manager_unreachable")){
            message("回执未收到，正在查询这次运行。");
            const observed=await refreshRun(token);
            if(observed)message((action==="retry" && observed.retryable_step?.request_id===extra.expected_request_id) ||
              (extra.test_run_id && !observed.steps.some(s=>s.id===extra.step_id&&s.result_applied_at)) ||
              (action==="select-file" && observed.steps.some(s=>s.id===extra.step_id&&s.state==="waiting")) ||
              (action==="resolve-conflict" && observed.steps.some(s=>s.id===extra.step_id && s.state==="waiting" &&
                s.conflict?.id===extra.conflict_id && !s.conflict_resolution))
              ?"暂未查到新的执行记录，可刷新状态。":"");
          }else{
            if(action==="retry" || action==="resolve-conflict" || extra.test_run_id)await refreshRun(token);
            if(live(token))failure(error);
          }
        }
      }
      finally{runWrites.delete(run.id);trigger.disabled=false;trigger.removeAttribute("aria-busy");}
    }
    const spec=new Map((run.definition?.steps||[]).map(step=>[step.id,step]));
    const attention=run.steps.find(step=>step.state==="waiting")||run.steps.find(step=>step.diagnostic);
    const verification=run.steps.find(step=>step.kind==="test" && step.state==="running") ||
      [...run.steps].reverse().find(step=>step.state==="succeeded" && (step.kind==="test" || step.evidence?.version_matched));
    const reading=runInspector.openLog||inspector.contains(document.activeElement);
    const selected=run.steps.find(step=>step.id===runStepId)||(reading&&run.steps.find(step=>step.id===runInspector.stepId))||
      attention||run.steps.find(step=>step.state==="running")||verification||
      run.steps.find(step=>step.id===runInspector.stepId)||run.steps[0];
    const pick=step=>{
      if(!live(token))return;
      runStepId=step.id;
      if(runInspector.stepId!==step.id){runSignature="";paintRun(token,displayedRun);}
      revealInspector(inspector);
    };
    const namesChanged=JSON.stringify(previous?.device_display_names)!==JSON.stringify(run.device_display_names);
    // A run's step definitions are fixed. Polls only change its state, result
    // and current step. Retain each button and keep keyboard focus in place.
    for(const [i,step] of run.steps.entries()){
      const result=step.kind==="test"?
        (step.state==="succeeded"?"通过":step.evidence?.verdict==="fail"?"未通过":
          step.state==="running" && step.resource?.test_state==="queued"?"排队中":""):
        step.evidence?.version_matched?"版本一致":step.evidence?.reason==="version_mismatch"?"版本不符":"";
      const label=result||states[step.state]||step.state;
      const line=list.children[i], row=line?.firstElementChild;
      if(row?.dataset.wfSelectStep!==step.id){
        const definition=spec.get(step.id);
        const next=stepRow(i+1,step.id,definition?ui.readable(run.definition,step.label):step.label,
          definition?stepLocation(run.definition,definition,run.bindings,run.device_display_names):"",label,step===selected,()=>pick(step),step.state);
        if(line)line.replaceWith(next);else list.append(next);
        continue;
      }
      if(namesChanged){
        const place=row.querySelector(".wf-step-copy small"), definition=spec.get(step.id);
        if(place && definition)updateLabel(place,stepLocation(run.definition,definition,run.bindings,run.device_display_names));
      }
      const mark=row.lastElementChild;
      if(line.dataset.state!==step.state)line.dataset.state=mark.dataset.state=step.state;
      if(row.getAttribute("aria-pressed")!==String(step===selected))row.setAttribute("aria-pressed",String(step===selected));
      updateLabel(mark,label);
    }
    while(list.childElementCount>run.steps.length)list.lastElementChild.remove();
    const toolbarFocus=toolbar.contains(document.activeElement)?document.activeElement.dataset.wfRunAction:null;
    toolbar.replaceChildren();
    const runAction=(key,label,handler)=>{
      const control=button(label,handler);
      control.dataset.wfRunAction=key;
      toolbar.append(control);
    };
    if(attention && attention!==selected) runAction("attention","定位第 "+(run.steps.indexOf(attention)+1)+" 步",()=>pick(attention));
    if(!run.workflow_deleted && ["running","waiting","queued"].includes(run.state) && !waitingOnFile) runAction("stop","停止后续步骤",async e=>{
      const trigger=e.currentTarget;
      if(await dashboard.confirm("已启动的操作会继续，仍需按运行记录核实。", {
        title:"停止「"+run.name+"」的后续步骤？",acceptLabel:"停止后续步骤",cancelLabel:"保持运行"
      }))await mutate("stop",{},trigger);
    });
    const newerRevision=!run.workflow_deleted && run.revision_changed && run.steps.some(s=>s.state==="failed")
      && !run.steps.some(s=>s.state==="unknown") && !["running","waiting","queued","unknown"].includes(run.state);
    if(!run.workflow_deleted && !newerRevision && run.run_settings && !["running","waiting","queued","unknown"].includes(run.state)){
      if(run.repeatable)runAction("repeat","再次运行",()=>setup(run.workflow_id,false,null,null,null,run.id,{environment:"",revision:run.revision}));
      else runAction("reuse","用这次配置运行",()=>setup(run.workflow_id,false,run,null,run.run_settings));
    }
    if(run.state==="unknown")runAction("refresh","重新查询",async event=>{
      const control=event.currentTarget;
      if(control.hasAttribute("aria-busy"))return;
      control.setAttribute("aria-busy","true");
      try{
        const result=await refreshRun(token);
        if(result&&control.isConnected)window.rmgMotion?.reveal(runStatus,"status");
      }finally{control.removeAttribute("aria-busy");}
    });
    notes.replaceChildren();
    if(run.skipped_steps?.length){
      const skipped=run.skipped_steps.map(s=>"第 "+s.step_number+" 步「"+s.label+"」");
      notes.append(el("div","本次未执行："+skipped.join("、"),"wf-skipped"));
    }
    if(!run.workflow_deleted && run.retry_blocked_reason){
      notes.append(el("p",run.retry_blocked_reason,"wf-replay-note"),
        button("核对运行位置",()=>setup(run.workflow_id,true,run)));
    }
    if(newerRevision){
      const restart=button("核对当前版本并重新运行",async()=>{
        restart.disabled=true;
        try{
          const rec=await api("get",{id:run.workflow_id});
          if(live(token)&&restart.isConnected)showDetails(rec,true,run);
        }catch(error){if(live(token))failure(error);}finally{restart.disabled=false;}
      },"primary");
      restart.dataset.wfRestart="";
      restart.dataset.wfRunAction="restart";
      toolbar.prepend(restart);
      notes.append(el("div","这次运行使用修订 "+run.revision+"，当前工作流已更新到修订 "+run.current_revision+"。","wf-replay-note"));
    }
    for(const step of run.steps.filter(item=>item.state==="succeeded"&&item.conflict_resolution?.decision==="overwrite")){
      notes.append(el("small","第 "+(run.steps.indexOf(step)+1)+" 步 · 已按本次选择覆盖接收端文件。","muted"));
    }
    if (!simple) document.dispatchEvent(new CustomEvent("rmg:workflow-run-actions",{detail:{run,toolbar,notes}}));
    if(toolbarFocus)toolbar.querySelector('[data-wf-run-action="'+toolbarFocus+'"]')?.focus({preventScroll:true});
    if(!selected)return;
    const step=selected, definition=spec.get(step.id), number=run.steps.indexOf(step)+1;
    const selectionChanged=runInspector.stepId!==step.id;
    if(selectionChanged){
      closeLog();detailViews.closeWithin(body);runInspector.stepId=step.id;
    }
    const inspectorSignature=JSON.stringify([step,run.device_display_names,run.state,run.stop_requested,run.workflow_deleted,run.revision_changed,run.retryable_step,
      run.steps.some(item=>item.state==="unknown")]);
    if(runInspector.signature===inspectorSignature)return;
    const openDetail=body.querySelector("dialog[open]");
    if(!selectionChanged&&openDetail){
      if(runInspector.deferredDetail!==openDetail){
        runInspector.deferredDetail=openDetail;
        openDetail.addEventListener("close",()=>{
          if(!live(token)||runInspector?.deferredDetail!==openDetail)return;
          runInspector.deferredDetail=null;
          runSignature="";paintRun(token,displayedRun);
        },{once:true});
      }
      return;
    }
    runInspector.signature=inspectorSignature;
    const oldChoice=body.querySelector("[data-file-attempt]");
    const remembered=oldChoice?.value;
    const focusedFile=oldChoice?.contains(document.activeElement);
    const focusedDetail=body.contains(document.activeElement)?
      document.activeElement.closest("[data-detail-view]")?.dataset.step:null;
    const focusedLog=body.contains(document.activeElement)?document.activeElement.dataset.wfLogKey:null;
    if(step.diagnostic && !step.can_apply_test_result && !step.test_resume_blocked) {
      body.replaceChildren(diagnosticCard(run,step,definition,{token,mutate,refresh:()=>refreshRun(token)}));
    } else {
      body.replaceChildren(...(simple?[]:[el("p","第 "+number+" 步 · "+(stepKind(step.kind)||""),"muted")]),
        el("h3",definition?ui.readable(run.definition,step.label):step.label));
      if(definition)body.append(el("p",stepLocation(run.definition,definition,run.bindings,run.device_display_names),"muted"));
    }
    if(selectionChanged && previous)window.rmgMotion?.reveal(body.querySelector("h3"),"status");
    if(step.state==="succeeded" && step.evidence?.version_id){
      const source=run.steps.findIndex(s=>s.id===step.evidence.version_source);
      body.append(el("p",(step.evidence.version_matched?"与第 "+(source+1)+" 步版本一致 · ":"本次版本 · ")+step.evidence.version_id));
    }
    if(step.kind==="test"){
      const testId=step.resource?.test_run_id;
      const proof=step.test_receipt||step.evidence;
      const observed=proof?.test_state||step.resource?.test_state;
      const verdict=observed==="completed" && !proof?.log_incomplete ? proof?.verdict : null;
      const result=({pass:"通过",fail:"未通过"})[verdict] ||
        ({queued:"测试排队中",running:"测试进行中",cancelled:"测试已取消",rejected:"测试被拒绝",needs_attention:"待核实",completed:"结论未知"})[observed];
      body.append(el("p",[definition?.test,result].filter(Boolean).join(" · ")));
      if(step.test_resume_blocked)body.append(el("p",step.test_resume_blocked));
      if(testId)body.append(button("查看原测试与报告",()=>{
        document.dispatchEvent(new CustomEvent("rmg:open-testing",{detail:{tab:"run",id:testId}}));
      }));
      if(step.can_apply_test_result && testId){
        const proceed=verdict==="pass" && number<run.steps.length;
        body.append(button(proceed?"按原测试结果继续":"采纳原测试结果",async event=>{
          const trigger=event.currentTarget;
          if(proceed && !await dashboard.confirm("原测试已通过。继续运行第 "+(number+1)+" 步及后续步骤？已执行的命令和测试不会重发。"))return;
          if(trigger.isConnected)await mutate("approve",{step_id:step.id,test_run_id:testId},trigger);
        },"primary"));
      }
    }
    if(!run.workflow_deleted && ["running","waiting"].includes(run.state) && !run.stop_requested && step.state==="waiting" && step.conflict && !step.conflict_resolution){
      body.append(conflictCard(step,definition,run,mutate));
    }
    if(step.instruction && !step.conflict)body.append(el("p",step.instruction));
    if(step.reason==="file_conflict_kept" && step.conflict_resolution?.decision==="keep"){
      body.append(el("p","已保留接收端现有文件，本次运行已停止。"));
    }
    if(!step.diagnostic && definition && ["local","remote","session","job"].includes(definition.kind)){
      const action=definition.script || ui.readable(run.definition,definition.action);
      if(action)body.append(el("code",action,"wf-log-command"));
      const reference=runLogReference(run,step,definition);
      const output=step.evidence?.command_output||step.output||step.evidence?.stderr;
      if(output && !step.evidence?.version_id)body.append(el("pre",formatted(output),"wf-run-output"));
      if(step.evidence?.exit_code!=null && step.evidence.exit_code!==0)
        body.append(el("small","退出码 "+step.evidence.exit_code,"muted"));
      if(reference)body.append(logToggle(run,step,reference));
    }
    if(step.evidence?.produced_file)body.append(el("p","生成文件："+step.evidence.produced_file));
    if(step.evidence?.delivered_file)body.append(el("p","收到文件："+step.evidence.delivered_file));
    if(step.kind==="transfer" && step.state==="succeeded"){
      const saved=el("dl",null,"wf-evidence");
      for(const [label,value] of [["源文件",step.resource?.source_path],["目标文件",step.resource?.destination_path],
        ["文件大小（字节）",step.evidence?.bytes]]) {
        if(value!=null)saved.append(el("dt",label),el("dd",String(value)));
      }
      if(saved.childNodes.length)body.append(saved);
    }
    const evidence=[step.output,step.evidence,step.error,step.reason,step.resource].filter(v=>v!=null&&v!=="").map(formatted).join("\n");
    if(evidence){const section=details(step.diagnostic?"技术详情":"查看输出与依据",el("pre",evidence));section.dataset.step=step.id;body.append(section);}
    if(step.attempts?.length){
      const key="previous:"+step.id, section=details("之前的执行记录（"+step.attempts.length+"）",el("pre",formatted(step.attempts)));
      section.dataset.step=key;body.append(section);
    }
    if(!run.workflow_deleted && step.state==="waiting"&&step.candidates?.length){
        const attempt=step.resource.request_id;
        const choice=ui.choiceGroup("本次生成了多个文件",step.candidates.map(path=>[path,path]),
          oldChoice?.dataset.fileAttempt===attempt&&step.candidates.includes(remembered)?remembered:"");
        choice.dataset.fileAttempt=attempt;
        const accept=button("使用所选文件并继续",async e=>{
          choice.disabled=true;
          try{await mutate("select-file",{step_id:step.id,path:choice.value,expected_request_id:attempt},e.currentTarget);}
          finally{choice.disabled=false;}
        },"primary");
        accept.disabled=!choice.value;choice.addEventListener("change",()=>{accept.disabled=!choice.value;});
        body.append(choice,accept);if(focusedFile)choice.focus();
    }else if(!run.workflow_deleted && step.state==="waiting" && !step.conflict)body.append(button("确认并继续",e=>mutate("approve",{step_id:step.id},e.currentTarget),"primary"));
    if(step.resource?.session_id)body.append(button(run.workflow_deleted?"查看原终端":"打开此终端",
      ()=>document.dispatchEvent(new CustomEvent("rmg:select-session",{detail:{id:step.resource.session_id}}))));
    if(!selectionChanged&&focusedLog)[...body.querySelectorAll("[data-wf-log]")].find(control=>
      control.dataset.wfLogKey===focusedLog)?.focus({preventScroll:true});
    if(!selectionChanged&&focusedDetail)for(const detail of body.querySelectorAll("[data-detail-view][data-step]"))
      if(detail.dataset.step===focusedDetail)detailViews.trigger(detail)?.focus({preventScroll:true});
    const reveal=runStepReveal;
    runStepReveal=null;
    if (reveal?.stepId===step.id && reveal.visit===visit && reveal.focus===document.activeElement) {
      revealInspector(inspector,true);
    }
  }
  function runLogReference(run,step,definition) {
    const resource=step.resource||{};
    if(resource.session_id)return {kind:"session",id:resource.session_id};
    if(resource.job_id)return {kind:"job",id:resource.job_id,target:run.bindings?.[definition.role],
      generation:run.target_bindings?.[definition.role]?.target_generation};
    if(resource.operation_id)return {kind:"operation",id:resource.operation_id};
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
    present(rec);
    space.append(heading("导出分享",back()));
    const form=el("form",null,"wf-bind-form"), writeBinding=repeatableWrite("bind");
    let busy=false,version=rec.revision;
    const mode=ui.choiceGroup("分享内容",[["flow","只分享工作流"],["bundle","同时打包脚本"]],"flow");mode.id="wf-export-mode";
    form.append(mode);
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
    const roleChoice=ui.choiceGroup("其余脚本来自哪个项目",roles.map(r=>[r.key,r.label]),roles[0]?.key||"");
    const source=el("div",null,"wf-inputs");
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
        else {fallback=true;required.add(roleChoice.value);}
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
        const result=await api("export",{id:rec.id,revision:version,scripts:selected,...(fallback?{workspace_role:roleChoice.value}:{})});
        const blob=await saveDownload(result);if(!live(token)||visit!==startedVisit)return;
        const url=URL.createObjectURL(blob),link=el("a");link.href=url;link.download=result.name;document.body.append(link);link.click();link.remove();
        setTimeout(()=>URL.revokeObjectURL(url),2000);message("已导出 "+result.name+"。");
      }catch(error){if(live(token))failure(error);}finally{busy=false;form.inert=false;}
    });
  }
  libraryPane.addEventListener("dragover",event=>{
    if(active&&screen==="library"&&event.dataTransfer?.types.includes("Files"))event.preventDefault();
  });
  libraryPane.addEventListener("drop",event=>{
    if(!active||screen!=="library"||!event.dataTransfer?.files.length)return;
    event.preventDefault();
    const files=event.dataTransfer.files;
    if(files.length!==1||!/[.](json|zip)$/i.test(files[0].name)){message("请拖入一个任务文件（JSON 或 ZIP）。",true);return;}
    beginImport(files);
  });
  function beginImport(files=null) {
    const token=open("import");present(current);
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
            remember(requestKey,null);if(valid()){void library(0);await setup(saved.id);if(screen==="setup"&&current?.id===saved.id)message("工作流已导入。");}
          }catch(error){if(valid())failure(error);}
          finally{accept.disabled=false;picker.disabled=false;}
        },"primary");preview.append(accept);
      }catch(error){if(valid())failure(error);}
    });
    if(files){picker.files=files;picker.dispatchEvent(new Event("change"));}
    else picker.focus();
  }
  function openLinkedRun(){
    if(!active || !dashboard.hasToken() || !window.location?.href)return;
    const url=new URL(window.location.href), linked=url.searchParams.get("run");
    if(url.searchParams.get("view")!=="operations" || !/^[a-f0-9]{32}$/.test(linked || ""))return;
    url.searchParams.delete("run");
    window.history.replaceState(window.history.state,"",url.href);
    viewRun(linked,null);
  }
  document.addEventListener("rmg:view-changed",event=>{
    const visible=(event.detail?.view||event.detail)==="operations", returning=visible&&!active;
    if(visible!==active)visit++;active=visible;
    if(!active){runConfigDialog?.close();closeLog();collapseDirectory();detailViews.closeWithin(workbench);}
    if(!active||!dashboard.hasToken())return;
    if(returning)draft?.refreshDevices?.();
    void library(libraryOffset);
    if(screen==="library"&&libraryReady)void home.refresh();
    openLinkedRun();
    if(screen==="history")refreshHistory(generation);
    if(screen==="run"&&runId)refreshRun(generation);
    if(screen==="locations"&&refreshLocations)refreshLocations();
    else if(screen==="setup"&&refreshRunConfig)refreshRunConfig();
    else if(["setup","locations"].includes(screen)&&!current&&setupId)setup(setupId,screen==="locations");
  });
  document.addEventListener("rmg:agent-draft",async event=>{
    const origin=generation, openedVisit=visit;
    if(!active || !dashboard.hasToken() || !event.detail?.definition)return;
    const {rec,definition,bindings,binding_generations}=structuredClone(event.detail);
    const save=event.saveRequestId;
    if(save && !/^agent-save-[0-9a-f]{32}$/.test(save))return;
    if(!await allowSelection() || !live(origin) || visit!==openedVisit)return;
    event.acceptDraft?.();
    current=rec||null;selectFlowId(rec?.id||null);collapseDirectory();
    // Only the explicit save button can request a write. Never accept save flags from the draft.
    const seed=save?{agentRequestId:save,saveNow:true}:rec?null:{bindings,binding_generations};
    await showEditor(current,definition,null,null,seed);
  });
  document.addEventListener("rmg:draft-workflow",async event=>{
    const origin=generation, openedVisit=visit;
    if(!active || !dashboard.hasToken() || !event.detail?.definition)return;
    const seed=structuredClone(event.detail);
    if(!await allowSelection() || !live(origin) || visit!==openedVisit)return;
    event.acceptDraft?.();
    current=null;selectFlowId(null);collapseDirectory();
    await showEditor(null,seed.definition,null,null,seed);
  });
  document.addEventListener("rmg:select-workflow",async event=>{
    const {id,revision}=event.detail || {};
    if (!id || !dashboard.hasToken()) return;
    if (!active && !await window.rmgNavigation?.navigate?.("operations")) return;
    const origin=generation, openedVisit=visit;
    if (active && await allowSelection() && live(origin) && visit===openedVisit)
      await setup(id,false,null,null,null,false,{revision});
  });
  document.addEventListener("rmg:select-workflow-run",async event=>{
    if (!active && !await window.rmgNavigation?.navigate?.("operations")) return;
    const id=event.detail?.id, stepId=event.detail?.stepId, origin=generation, openedVisit=visit;
    if (active && id && await allowSelection() && live(origin) && visit===openedVisit)
      viewRun(id,null,null,stepId,event.detail.fromRecords === true);
  });
  async function refreshSaved() {
    if(!active||!dashboard.hasToken())return;
    if(screen==="library")void home.refresh();
    if(screen==="edit")await draft?.refreshDevices?.();
    const token=generation;
    const loaded=await library(libraryOffset);
    if (!live(token)) return false;
    if(screen==="run"&&runId)return Boolean(await refreshRun(token)) && loaded;
    if(screen==="history")return await refreshHistory(token) && loaded;
    if(screen!=="setup"||!current||pending[current.id])return loaded;
    const reviewed=current;
    const editing=()=>runConfigDialog?.open || workarea.querySelector("dialog[open],.wf-run-preview:not(:empty)");
    if(editing())return loaded;
    try{
      const latest=await api("get",{id:reviewed.id});
      if(live(token)&&current===reviewed&&!pending[reviewed.id]&&!editing()&&latest.revision!==reviewed.revision)showDetails(latest);
      return loaded;
    }catch(error){
      if(!live(token)||editing())return;
      if(error.code==="workflow_not_found"){
        showLibrary();
        void library(libraryOffset);
      }
      failure(error);
      return false;
    }
  }
  window.addEventListener("focus",refreshSaved);
  dashboard.refreshWorkflows=refreshSaved;
  document.addEventListener("rmg:check-console-lock", event => { event.detail.dirty ||= Boolean(draft?.dirty() || agentNotes.size); });
  document.addEventListener("rmg:console-lock",()=>{
    previousNames=null;
    agentNotes.clear();libraryCards.clear();
    if(screen==="agent")space.replaceChildren();
    home.clear();librarySignature="";libraryTotal=0;hasGroups=false;onlyFlowId=null;runConfigDialog?.close();closeLog();collapseDirectory();detailViews.closeWithin(workbench);
  });
  window.addEventListener("beforeunload", event => {
    if (!dashboard.isLocking?.() && draft?.dirty()) { event.preventDefault(); event.returnValue = ""; }
  });
  // Read once a second just after a step changes. Long-running commands,
  // human input and library summaries keep the usual three-second cadence.
  let summaryTick = 0;
  setInterval(async()=>{
    if (polling || !active || document.hidden || !dashboard.hasToken()) return;
    const summaryDue = summaryTick++ % 3 === 0;
    const running = screen==="run" && runId && (!displayedRun || ["queued","running"].includes(displayedRun.state));
    if (!summaryDue && (!running || performance.now() >= progressUntil)) return;
    polling = true;
    try {
      if (screen==="library" && libraryResults.querySelector('[data-state="running"],[data-state="queued"],[data-state="waiting"]'))
        await library(libraryOffset);
      const before = displayedRun?.state;
      if (running || (screen==="run" && runId && before==="waiting")) await refreshRun(generation);
      if (summaryDue && screen==="history") await refreshHistory(generation);
    } finally { polling=false; }
  },1000);
  present(null);
  modeHome(true);
  paintDeletionRecovery();
  if(active&&dashboard.hasToken())library();
  openLinkedRun();
})();
