"use strict";

(() => {
  const kinds = {local: "本机构建或命令", remote: "设备命令", transfer: "上传文件", job: "后台作业", session: "交互终端", confirm: "人工确认", report: "汇总结果"};
  const conditions = {success: "前面的步骤全部成功", settled: "前面的步骤都已结束", failure: "前面有步骤失败"};
  const workspaceKinds = new Set(["local"]);
  const deviceKinds = new Set(["remote", "transfer", "job", "session"]);

  function el(tag, value, style) {
    const element = document.createElement(tag);
    if (value != null) element.textContent = value;
    if (style) element.className = style;
    return element;
  }

  function button(label, handler, style = "quiet") {
    const item = el("button", label, style);
    item.type = "button";
    item.addEventListener("click", handler);
    return item;
  }

  function input(value, placeholder = "", multiline = false) {
    const item = el(multiline ? "textarea" : "input");
    item.value = value || "";
    item.placeholder = placeholder;
    if (multiline) item.rows = 3;
    return item;
  }

  function select(values, selected) {
    const item = el("select");
    for (const [value, label] of values) {
      const option = el("option", label);
      option.value = value;
      item.append(option);
    }
    item.value = selected;
    return item;
  }

  function field(label, control) {
    const wrapper = el("label", label, "wf-field");
    if (control.tagName === "SELECT" && !control.hasAttribute("aria-label")) control.setAttribute("aria-label",label);
    wrapper.append(control);
    return wrapper;
  }

  function details(label, ...children) {
    const section = el("details", null, "wf-details");
    section.append(el("summary", label), ...children);
    return section;
  }

  function focusField(control, message, line) {
    if (!control) return;
    for (let parent = control.parentElement; parent; parent = parent.parentElement) {
      if (parent.tagName === "DETAILS") parent.open = true;
    }
    if (message) {
      const hint = el("span", message, "wf-field-error");
      hint.id = "wf-current-field-error";
      const old=document.getElementById(hint.id);
      if(old){
        const field=document.querySelector('[aria-errormessage="'+hint.id+'"]');
        field?.removeAttribute("aria-invalid");field?.removeAttribute("aria-errormessage");old.remove();
      }
      control.setAttribute("aria-invalid", "true");
      control.setAttribute("aria-errormessage", hint.id);
      control.after(hint);
      control.addEventListener("input", () => {
        control.removeAttribute("aria-invalid"); control.removeAttribute("aria-errormessage"); hint.remove();
      }, {once:true});
    }
    control.focus();
    if(control.tagName==="TEXTAREA" && Number.isInteger(line) && line>0){
      const lines=control.value.split("\n");
      if(line<=lines.length){
        const start=lines.slice(0,line-1).reduce((total,s)=>total+s.length+1,0);
        control.setSelectionRange(start,start+lines[line-1].length);
      }
    }
  }

  function blank() {
    return {format: "remote-mng.workflow", version: 1, name: "", description: "", roles: [], requires: [], steps: []};
  }

  function outputField(doc, step, key, value) {
    if (key === "artifact" && /^(?:[a-z]:[\\/]|[\\/])|[*?]/i.test(value)) {
      delete step.artifact;
      doc.version = 2;
      return "produces";
    }
    return key;
  }

  function detailedEditor(host, definition, {save, cancel, error, confirm, initialIssue}, expandedStep = null) {
    const doc = JSON.parse(JSON.stringify(definition));
    const createdRoles = new Set();
    let expanded = expandedStep || initialIssue?.step_id, busy = false, dirty = false;
    const title = input(doc.name, "例如：收集设备日志");
    const description = input(doc.description, "用一句话说明这份工作流的用途（可选）");
    const requires = input(doc.requires.join("\n"), "每行一个项目相对路径，如 scripts/build.sh", true);
    const list = el("ol", null, "wf-editor-list");
    const addKind = select(Object.entries(kinds), "remote");
    title.addEventListener("input", () => { doc.name = title.value.trim(); dirty = true; });
    description.addEventListener("input", () => { doc.description = description.value; dirty = true; });
    requires.addEventListener("input", () => { doc.requires = requires.value.split(/\r?\n/).map(p => p.trim()).filter(Boolean); dirty = true; });
    title.required = true;

    function unique(prefix, ids) {
      let key = prefix, n = 1;
      while (ids.includes(key)) key = prefix + "_" + (++n);
      return key;
    }

    function addRole(kind) {
      const peers = doc.roles.filter(r => r.kind === kind);
      const label = kind === "workspace" ? "项目目录" : "目标设备";
      const role = {key: unique(kind, doc.roles.map(r => r.key)), label: label + (peers.length ? " " + (peers.length + 1) : ""), kind};
      doc.roles.push(role);
      createdRoles.add(role.key);
      return role.key;
    }

    function defaultRole(step) {
      const kind = workspaceKinds.has(step.kind) ? "workspace" : deviceKinds.has(step.kind) ? "device" : "";
      step.role = kind ? doc.roles.find(r => r.kind === kind)?.key || addRole(kind) : "";
      if (step.kind === "transfer") step.workspace = doc.roles.find(r => r.kind === "workspace")?.key || addRole("workspace");
    }

    function appendStep() {
      if (busy) return;
      const step = {id: unique("step", doc.steps.map(s => s.id)), label: kinds[addKind.value], kind: addKind.value,
        role: "", action: "", when: "success", needs: doc.steps.length ? [doc.steps.at(-1).id] : []};
      defaultRole(step); doc.steps.push(step); expanded = step.id; dirty = true;
      renderSteps();
      list.querySelector("[data-wf-step-name]")?.focus();
    }

    function changeField(step, key, value) {
      if (busy) return;
      if(step.from_role && ["source","destination_dir","role","from_role"].includes(key) && value!==step[key]){
        delete step.overwrite;
        const overwrite=list.querySelector("[data-wf-overwrite]");if(overwrite)overwrite.checked=false;
      }
      if (value === "" && !["action", "label", "role"].includes(key)) delete step[key];
      else step[key] = value;
      dirty = true;
    }

    function stepField(step, key, label, placeholder = "", multiline = false) {
      const control = input(step[key], placeholder, multiline);
      control.dataset.wfField = key;
      if (key === "label") control.dataset.wfStepName = step.id;
      control.addEventListener("input", () => {
        key = outputField(doc,step,key,control.value);
        changeField(step, key, control.value);
        if(key==="label") {
          const index=doc.steps.indexOf(step);
          const toggle=list.children[index]?.querySelector("[data-wf-step]");
          if(toggle)toggle.textContent=(index+1)+". "+(control.value || kinds[step.kind]);
        }
      });
      return field(label, control);
    }

    function roleField(step, key, kind, label) {
      const choices = doc.roles.filter(r => !kind || r.kind === kind);
      const values = choices.map(r => [r.key, r.label]);
      values.unshift(["", "请选择"]);
      for(const type of kind ? [kind] : ["workspace","device"])values.push(["+"+type,type==="workspace"?"＋ 另一个项目目录":"＋ 另一台设备"]);
      const control = select(values, step[key] || "");
      control.dataset.wfField = key;
      control.addEventListener("change", async () => {
        const value=control.value, previous=step[key] || "";
        if(value===previous)return;
        control.value=previous;
        if(!value)return;
        if(key==="role" && stepReference(step.id)){
          error("后续步骤正在使用这里的输出或会话，请先修改引用。");return;
        }
        const fields=step.kind==="transfer"
          ? key==="role"?["destination_dir","destination"]:["source"]
          : key==="workspace"?["script"]:["script","action","cwd","expect","artifact","produces","session_from"];
        if(previous && fields.some(field=>step[field])){
          if(!await confirm("更换「"+label+"」？请在新环境重新填写这一步的命令或路径。") || !control.isConnected)return;
          for(const field of fields)delete step[field];
          delete step.overwrite;
        }
        changeField(step,key,value.startsWith("+")?addRole(value.slice(1)):value);
        renderSteps();
      });
      return field(label, control);
    }

    function simpleSequence() {
      return doc.steps.every((s,i) => s.when === "success" && (i ? s.needs.length === 1 && s.needs[0] === doc.steps[i-1].id : !s.needs.length));
    }

    function sequence() { doc.steps.forEach((s,i) => { s.needs = i ? [doc.steps[i-1].id] : []; }); }

    function stepReference(id) {
      return doc.steps.some(s => s.session_from === id || Object.values(s).some(v => typeof v === "string" && v.includes("{{steps." + id + ".")));
    }

    function move(i, delta) {
      if (!simpleSequence()) { error("此工作流含分支，请在「顺序与条件」中修改前置步骤。"); return; }
      const before = [...doc.steps];
      [doc.steps[i], doc.steps[i+delta]] = [doc.steps[i+delta], doc.steps[i]];
      const seen = new Set();
      for (const s of doc.steps) {
        const refs = Object.values(s).filter(v => typeof v === "string").flatMap(v => Array.from(v.matchAll(/\{\{steps\.([\w-]+)\.output\}\}/g), m => m[1]));
        if (s.session_from) refs.push(s.session_from);
        if (refs.some(id => !seen.has(id))) {
          doc.steps = before; error("这一步引用了前面的输出或会话，请先调整引用。"); return;
        }
        seen.add(s.id);
      }
      sequence(); dirty = true; renderSteps();
    }

    function removeStep(step) {
      if (stepReference(step.id)) { error("后续步骤还引用它的输出或会话，请先修改引用。"); return; }
      doc.steps = doc.steps.filter(s => s !== step);
      for (const s of doc.steps) if (s.needs.includes(step.id)) s.needs = [...new Set(s.needs.flatMap(id => id === step.id ? step.needs : [id]))];
      expanded = null; dirty = true; renderSteps();
    }

    function advanced(step) {
      const box = el("div", null, "wf-inputs");
      for (const other of doc.steps.filter(s => s !== step)) {
        const check = el("input"); check.type = "checkbox"; check.checked = step.needs.includes(other.id);
        check.addEventListener("change", () => {
          step.needs = check.checked ? [...step.needs, other.id] : step.needs.filter(id => id !== other.id); dirty = true;
        });
        const label = el("label", null, "wf-check"); label.append(check, el("span", other.label)); box.append(label);
      }
      const cond = select(Object.entries(conditions), step.when);
      cond.addEventListener("change", () => changeField(step, "when", cond.value));
      box.append(field("何时执行", cond), el("small", "步骤编号：" + step.id));
      if (["local","remote","job","session"].includes(step.kind)) {
        const timeout = input(step.timeout,"沿用默认值");
        timeout.type = "number"; timeout.min = "1"; timeout.max = "86400";
        timeout.addEventListener("input", () => changeField(step,"timeout",timeout.value ? Number(timeout.value) : ""));
        box.append(field("超时秒数（可选）",timeout));
      }
      return details("顺序与条件", box);
    }

    function stepForm(step, i) {
      const fields = el("div", null, "wf-inputs");
      fields.append(stepField(step,"label","这一步做什么"));
      if (step.kind === "local") fields.append(roleField(step, "role", "workspace", "项目目录"));
      if (deviceKinds.has(step.kind) && !step.from_role) fields.append(roleField(step, "role", "device", "运行设备"));
      if(step.kind==="transfer" && step.from_role){
        fields.append(roleField(step,"from_role",null,"从哪里取"),stepField(step,"source","源文件"),
          roleField(step,"role",null,"传到哪里"),stepField(step,"destination_dir","接收目录"));
        const overwrite=el("input");overwrite.type="checkbox";overwrite.checked=Boolean(step.overwrite);overwrite.dataset.wfOverwrite="";
        overwrite.addEventListener("change",()=>{if(overwrite.checked)step.overwrite=true;else delete step.overwrite;dirty=true;});
        const label=el("label",null,"wf-check");label.append(overwrite,el("span","每次运行都允许覆盖同名文件"));fields.append(label);
      }else if (step.kind === "transfer") {
        fields.append(roleField(step, "workspace", "workspace", "取文件的项目目录"));
        const pathField=stepField(step,"source","上传哪个文件","项目相对路径，如 build/package.tar.gz");
        const artifacts=doc.steps.slice(0,i).filter(s=>s.kind==="local" && s.artifact && s.role===step.workspace);
        if (artifacts.length) {
          const options=artifacts.map(s=>["{{steps."+s.id+".output}}","本次「"+s.label+"」生成的文件"]);
          const source=select([["","使用项目中的文件"],...options],options.some(([v])=>v===step.source)?step.source:"");
          pathField.hidden=Boolean(source.value);
          source.addEventListener("change",()=>{
            pathField.hidden=Boolean(source.value);
            changeField(step,"source",source.value);
            pathField.querySelector("input").value=source.value;
          });
          fields.append(field("文件来源",source));
        }
        fields.append(pathField,stepField(step,"destination","传到设备哪里","设备上的绝对路径，含文件名"));
      } else {
        const scriptable = ["local","remote","job"].includes(step.kind);
        if (scriptable) {
          const source = select([["command","填写命令"],["script","使用项目脚本"]], step.script ? "script" : "command");
          const sourceBox = el("div", null, "wf-inputs");
          function sourceFields() {
            sourceBox.replaceChildren(source.value === "script" ? stepField(step,"script","项目脚本","如 scripts/build.sh") : stepField(step,"action","执行命令","填写已核对的命令",true));
            if (source.value === "command" && ["local","remote"].includes(step.kind)) {
              const mode=select([["checked","逐行执行，失败时停止"],["","整段 Shell 脚本"]],step.command_mode || "");
              mode.addEventListener("change",()=>changeField(step,"command_mode",mode.value));
              sourceBox.append(field("命令执行方式",mode));
            }
            if (source.value === "script" && step.kind !== "local") sourceBox.append(roleField(step,"workspace","workspace","脚本所在的项目目录"));
          }
          source.addEventListener("change", () => {
            delete step.script; delete step.workspace; delete step.command_mode; step.action = "";
            if (source.value==="script" && step.kind!=="local") step.workspace=doc.roles.find(r=>r.kind==="workspace")?.key || addRole("workspace");
            dirty = true; sourceFields();
          });
          fields.append(field("执行内容", source), sourceBox); sourceFields();
        } else fields.append(stepField(step,"action", step.kind === "session" ? "发送到终端的一行命令" : "说明","",step.kind !== "session"));
      }
      if (step.kind === "session") {
        const previous = doc.steps.slice(0,i).filter(s=>s.kind === "session");
        const from = select([["","新建终端"], ...previous.map(s=>[s.id,s.label])], step.session_from || "");
        from.addEventListener("change",()=>changeField(step,"session_from",from.value));
        fields.append(field("使用哪个终端",from), stepField(step,"expect","本次输出中要等到的文字","如 CTP>"));
      }
      if(step.kind==="local" || step.kind==="remote"){
        if(doc.version>=2 && !step.artifact)fields.append(stepField(step,"produces","本步生成的文件（可选）","例如 /opt/ctp-*.tar.gz"));
        else if(step.kind==="local")fields.append(stepField(step,"artifact","本步生成的文件（可选）","项目内相对路径，如 build/package.tar.gz"));
      }
      if (["local","remote","job"].includes(step.kind)) fields.append(details("工作目录（可选）",stepField(step,"cwd","在哪个目录执行",step.kind === "local" ? "项目内相对路径" : "设备上的绝对路径")));
      fields.append(advanced(step));
      const tools = el("div", null, "actions"); const up = button("上移",()=>move(i,-1)), down = button("下移",()=>move(i,1));
      up.disabled = !i; down.disabled = i === doc.steps.length-1;
      tools.append(up,down,button("移除这一步",()=>removeStep(step),"danger"));
      fields.append(tools);return fields;
    }

    function renderSteps() {
      list.replaceChildren();
      for (const [i,step] of doc.steps.entries()) {
        const item = el("li");
        const toggle = button((i+1) + ". " + step.label, () => {expanded = expanded === step.id ? null : step.id; renderSteps();}, "wf-step-toggle");
        toggle.setAttribute("aria-expanded", String(expanded === step.id));
        toggle.dataset.wfStep = step.id;
        item.append(toggle);
        if(step.label!==kinds[step.kind])item.append(el("small", kinds[step.kind], "muted"));
        if (expanded === step.id) item.append(stepForm(step,i));
        list.append(item);
      }
    }
    const form = el("form",null,"wf-editor"); const buttons = el("div",null,"actions");
    const submit = el("button","保存工作流");submit.type = "submit";
    buttons.append(submit, button("取消编辑", cancel));
    const add = el("div",null,"actions wf-add"); addKind.setAttribute("aria-label","添加的步骤类型");
    add.append(addKind,button("＋ 添加一步",appendStep));
    form.append(field("工作流名称",title),field("用途",description),el("h3","按顺序做什么"),list,add,
      details("另需哪些项目文件",field("每行一个相对路径；步骤中选用的脚本会自动列入。",requires)),buttons);
    form.addEventListener("submit",async event=>{
      event.preventDefault(); if (busy) return;
      if (!doc.steps.length) { error("请先添加一步。"); return; }
      const copy = JSON.parse(JSON.stringify(doc));
      copy.requires = [...new Set([...doc.requires, ...doc.steps.map(s=>s.script).filter(Boolean)])];
      copy.roles = doc.roles.filter(r => !createdRoles.has(r.key) || copy.steps.some(s =>
        s.role===r.key || s.workspace===r.key || s.from_role===r.key || Object.values(s).some(v =>
          typeof v==="string" && [...v.matchAll(/\{\{\s*roles\.([\w-]+)\s*\}\}/g)].some(match=>match[1]===r.key))));
      if (copy.requires.length && !copy.roles.some(r=>r.kind==="workspace") && !definition.requires.length) {
        copy.roles.push({key:unique("workspace",copy.roles.map(r=>r.key)),label:"项目目录",kind:"workspace"});
      }
      busy = true;form.inert = true;
      let problem;
      try { problem = await save(copy); }
      finally {busy=false;form.inert=false;}
      if (problem?.details?.step_id) showIssue(problem.details, problem.message);
    });
    host.append(form);renderSteps();
    function showIssue(issue, message) {
      const step = doc.steps.find(s => s.id === issue.step_id);
      if (!step) return;
      expanded = step.id; renderSteps();
      const target = [...list.querySelectorAll("[data-wf-field]")].find(c => c.dataset.wfField === issue.field);
      if(target)focusField(target,message,issue.line_number);
      else{
        if(message)error(message);
        list.querySelector('[aria-expanded="true"][data-wf-step]')?.focus();
      }
    }
    if (initialIssue) showIssue(initialIssue, initialIssue.message);
    else if (expandedStep) (list.querySelector("textarea") || list.querySelector("[data-wf-step-name]") || title).focus();
    else title.focus();
    return {dirty:()=>dirty};
  }
  window.rmgWorkflowEditor = {el,button,input,select,details,field,kinds,conditions,blank,detailedEditor,outputField,focusField};
})();
