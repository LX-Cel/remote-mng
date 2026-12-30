"use strict";

(() => {
  const kinds = {local: "本机构建或命令", remote: "设备命令", transfer: "上传文件", job: "后台作业", session: "交互终端", test: "交互测试", confirm: "人工确认", report: "汇总结果"};
  const conditions = {success: "前面的步骤全部成功", settled: "前面的步骤都已结束", failure: "前面有步骤失败"};
  const workspaceKinds = new Set(["local"]);
  const deviceKinds = new Set(["remote", "transfer", "job", "session", "test"]);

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

  let choiceNumber = 0;
  function choiceGroup(label, options, selected, change = () => {}) {
    const box = el("fieldset", null, "wf-choices");
    const name = "wf-choice-" + (++choiceNumber);
    const row = el("div", null, "wf-choice-options");
    box.append(el("legend", label));
    const entries = options.map(([value, text]) => {
      const radio = el("input");
      radio.type = "radio"; radio.name = name; radio.value = value;
      radio.checked = value === selected;
      const item = el("label", null, "wf-choice");
      const caption = el("span", text);
      item.append(radio, caption); row.append(item);
      radio.addEventListener("change", async () => {
        if (!radio.checked || radio.value === selected) return;
        const before = selected;
        box.disabled = true;
        let accepted;
        try { accepted = await change(value); }
        finally {box.disabled = false;}
        if (!box.isConnected) return;
        selected = accepted === false ? before : value;
        const chosen = entries.find(entry => entry.radio.value === selected);
        if (chosen) chosen.radio.checked = true;
        if (accepted === false) chosen?.radio.focus({preventScroll:true});
      });
      return {radio, item, caption};
    });
    if (entries.length > 8) {
      const search = input("", "搜索选项");
      search.type = "search"; search.setAttribute("aria-label", "搜索" + label);
      const empty = el("small", "没有匹配的选项", "muted");
      empty.hidden = true;
      search.addEventListener("input", () => {
        const query = search.value.trim().toLocaleLowerCase();
        for (const entry of entries) entry.item.hidden = !entry.radio.checked &&
          !entry.caption.textContent.toLocaleLowerCase().includes(query);
        empty.hidden = entries.some(entry => !entry.item.hidden);
      });
      box.append(search, row, empty);
    } else box.append(row);
    const active = () => entries.find(entry => entry.radio.checked)?.radio;
    Object.defineProperty(box, "value", {get:() => active()?.value || ""});
    box.focus = options => (active() || entries[0]?.radio)?.focus(options);
    return box;
  }

  function editorLayout(list, add, inspector) {
    const layout = el("div", null, "wf-editor-layout");
    const plan = el("section", null, "wf-editor-plan");
    plan.setAttribute("aria-label", "执行步骤");
    inspector.setAttribute("aria-label", "配置步骤");
    plan.append(el("h3", "执行步骤"), list, add);
    layout.append(plan, inspector);
    return layout;
  }

  // Removals are draft edits only. Keep the original dependency edges until
  // the next edit, so undo never rewrites a later change to the graph.
  function stepEdits(form, list, inspector, doc, redraw) {
    const removed = [];
    const bar = el("div", null, "wf-step-undo");
    const notice = el("span");
    notice.setAttribute("role", "status");
    const undo = button("撤销移除", () => {
      const {index, step, edges, clean} = removed.pop();
      doc.steps.splice(index, 0, step);
      for (const [next, needs] of edges) next.needs = needs;
      redraw(step.id, clean===null || clean!==JSON.stringify(doc));
      const row = list.children[index];
      window.rmgMotion?.reveal(row);
      row.querySelector("[data-wf-step]").focus();
    });
    bar.append(notice, undo);
    function feedback() {
      if (!removed.length) { bar.remove(); return; }
      const {index, step} = removed.at(-1);
      notice.textContent = "已移除第 " + (index + 1) + " 步「" + (step.label || kinds[step.kind]) + "」";
      inspector.append(bar);
    }
    function clear() {
      removed.length = 0;
      bar.remove();
    }
    form.addEventListener("input", event => {
      if (removed.length && event.target.type !== "search") clear();
    }, true);
    function remove(step, dirty) {
      const index = doc.steps.indexOf(step);
      const clean = dirty ? null : JSON.stringify(doc);
      const edges = new Map();
      doc.steps.splice(index, 1);
      for (const next of doc.steps) {
        if (!next.needs.includes(step.id)) continue;
        edges.set(next, next.needs);
        next.needs = [...new Set(next.needs.flatMap(id => id === step.id ? step.needs : [id]))];
      }
      removed.push({index, step, edges, clean});
      redraw((doc.steps[index] || doc.steps.at(-1))?.id, true);
      undo.focus();
      window.rmgMotion?.reveal(bar, "status");
    }
    function moved(index, delta) {
      clear();
      const follow = window.rmgMotion?.capture?.([list.children[index], list.children[index + delta]]);
      redraw(doc.steps[index + delta].id, true);
      const row = list.children[index + delta];
      follow?.([row, list.children[index]]);
      row.querySelector("[data-wf-step]").focus();
    }
    return {clear, remove, moved, feedback};
  }

  function field(label, control) {
    const wrapper = el("label", label, "wf-field");
    if (control.tagName === "SELECT" && !control.hasAttribute("aria-label")) control.setAttribute("aria-label",label);
    wrapper.append(control);
    return wrapper;
  }

  function details(label, ...children) {
    const section = window.rmgDetailViews.create(label, ...children);
    section.classList.add("wf-details");
    return section;
  }

  function focusField(control, message, line) {
    if (!control) return;
    const views = [];
    for (let parent = control.parentElement; parent; parent = parent.parentElement) {
      if (parent.hasAttribute("data-detail-view")) views.unshift(parent);
    }
    for (const view of views) window.rmgDetailViews.setOpen(view,true);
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

  function versionField(doc,step,sources,error,changed) {
    const choices=[["","不核验"],["capture","记录本次版本号"]];
    for(const item of sources.filter(s=>s.capture_version && s!==step)){
      choices.push(["match:"+item.id,"与第 "+(doc.steps.indexOf(item)+1)+" 步一致 · "+item.label]);
    }
    const current=step.capture_version?"capture":step.verify_version_from?"match:"+step.verify_version_from:"";
    if(!choices.some(([value])=>value===current))choices.push([current,"版本来源不可用，请重新选择"]);
    const picker=select(choices,current);
    picker.dataset.wfField="verify_version_from";
    picker.addEventListener("change",()=>{
      const blocked=step.capture_version && doc.steps.some(other=>other.verify_version_from===step.id);
      if(blocked || step.produces || step.artifact || step.when!=="success"){
        picker.value=current;
        error(blocked?"后面的步骤正在核对这个版本。请先修改那一步的版本来源。":
          step.when!=="success"?"请先把执行条件改为前置步骤全部成功。":"请单独用一步读取版本，先清空本步生成的文件。");
        return;
      }
      delete step.capture_version;
      delete step.verify_version_from;
      if(picker.value==="capture")step.capture_version=true;
      else if(picker.value)step.verify_version_from=picker.value.slice(6);
      if(picker.value)doc.version=2;
      changed();
    });
    const box=el("div",null,"wf-inputs");
    box.append(field("版本核验",picker));
    if(current)box.append(el("small","请用一行命令只输出公开的版本号或构建 ID。结果会保存在运行记录中。","muted"));
    return box;
  }

  function usableTest(test) {
    return test.enabled && ["device","simulator"].includes(test.validation) && test.risk !== "high" &&
      (test.runnable_targets === undefined || test.runnable_targets.length > 0);
  }

  // Saved steps may omit every optional value. Show defaults without writing
  // them back until the user actually changes a control.
  function testParameter(name, schema, value = schema.default) {
    const options = schema.enum || (schema.type === "boolean" ? [false, true] : null);
    const numeric = ["integer", "number"].includes(schema.type);
    const serialize = v => v === undefined ? "" : options ? JSON.stringify(v) : String(v);
    const control = options ? select([["", "请选择"], ...options.map(v => [serialize(v), String(v)])], serialize(value))
      : input(serialize(value));
    if (numeric && !options) {
      control.type = "number";
      control.step = schema.type === "integer" ? "1" : "any";
      if (schema.minimum != null) control.min = schema.type === "integer" ? Math.ceil(schema.minimum) : schema.minimum;
      if (schema.maximum != null) control.max = schema.type === "integer" ? Math.floor(schema.maximum) : schema.maximum;
    }
    control.required = schema.default === undefined;
    control.dataset.wfTestParam = name;
    const label = field(name, control);
    if (schema.description) label.append(el("small", schema.description, "muted"));
    return {label, control, event:options ? "change" : "input", serialize, read:() =>
      control.value === "" ? undefined : options ? JSON.parse(control.value) : numeric ? Number(control.value) : control.value};
  }

  function testFields(step, target, changed, initial = false) {
    const box=el("div",null,"wf-checklist-paths"), params=el("div",null,"wf-checklist-paths");
    const picker=select([["","请选择测试"]],"");
    picker.dataset.wfField="test";
    picker.required=true;
    const hint=el("small","正在读取测试目录…","muted");
    box.append(field("测试名称",picker),hint,params);
    const load=async()=>{
      let catalog;
      try {catalog=await window.rmgDashboard.api("testing/catalog"+(target?"?target="+encodeURIComponent(target):""));}
      catch(error){
        if(box.isConnected)hint.replaceChildren(el("span","读取测试目录失败。"),button("重试",load));
        return;
      }
      if(!box.isConnected)return;
      const tests=catalog.tests.filter(t => usableTest(t) && (!target || !t.runnable_targets || t.runnable_targets.includes(target)));
      const options=tests.map(test=>[test.name,test.name+(test.validation==="simulator"?" · 模拟":"")]);
      if(step.test && !tests.some(t=>t.name===step.test))options.push([step.test,step.test+" · 当前不可用"]);
      for(const [value,label] of options){
        const option=el("option",label);option.value=value;picker.append(option);
      }
      if(initial && !step.test && tests.length===1)step.test=tests[0].name;
      picker.value=step.test||"";
      function paint() {
        params.replaceChildren();
        const selected=tests.find(t=>t.name===step.test);
        hint.textContent=selected?.description || (selected?"":step.test?"此处无法运行原测试，请核对设备和定义。":
          tests.length?"":"没有可用测试，请检查设备与已验证的测试定义。");
        hint.hidden=!hint.textContent;
        if(!selected)return;
        for(const [name,schema] of Object.entries(selected.parameters||{})){
          const existing=Object.hasOwn(step.parameters||{},name)?step.parameters[name]:schema.default;
          const {control, label, event, read} = testParameter(name, schema, existing);
          control.addEventListener(event,()=>{
            const values=Object.assign(Object.create(null),step.parameters);
            const value = read();
            if(value===undefined)delete values[name];
            else values[name]=value;
            step.parameters=values;changed();
          });
          params.append(label);
        }
      }
      picker.addEventListener("change",()=>{step.test=picker.value;step.parameters={};changed();paint();});
      paint();
    };
    void load();
    return box;
  }

  function workflowActions() {
    return window.rmgExtensions?.actions("workflow.steps").filter(row => row.workflow?.available) || [];
  }

  function eligible(doc, action, steps) {
    const device = key => doc.roles.some(r => r.key === key && r.kind === "device");
    return steps.filter(s => action.workflow.sources.includes(s.kind) &&
      (s.kind !== "transfer" || device(s.role) || device(s.from_role)));
  }

  function addExtensionButtons(doc, add, append, before = null) {
    for (const item of add.querySelectorAll("[data-wf-extension]")) item.remove();
    if (!window.rmgExtensions) return;
    const rows = workflowActions().filter(action =>
      !action.workflow.sources.length || eligible(doc,action,doc.steps).length);
    for (const action of window.rmgExtensions.shortcuts("workflow.steps",append,rows)) {
      const item = button(action.title,action.run);
      item.setAttribute("aria-label",action.title);
      item.dataset.wfExtension = action.id;
      add.insertBefore(item,before);
    }
  }

  function extensionDefaults(doc, step, action, device) {
    doc.version = 2;
    // An untouched required checkbox is already an explicit UI choice. Leave
    // enumerations unselected until the author chooses an option.
    const input = {};
    for (const key of action.input.required || []) {
      const field = action.input.properties[key];
      if (field.type === "boolean" && !field.enum) input[key] = field.default ?? false;
    }
    Object.assign(step,{capability:action.action,label:action.title,input,role:""});
    const options = eligible(doc,action,doc.steps);
    const prior = options.length === 1 || options.at(-1) === doc.steps.at(-1) ? options.at(-1) : null;
    if (prior) step.evidence_from = prior.id;
    if (action.permissions.includes("target.read") && (!action.workflow.sources.length || prior?.kind === "local"))
      step.role = device();
  }

  function ancestors(doc, step) {
    const parents = new Set(step.needs);
    for (const key of parents) for (const id of doc.steps.find(s=>s.id===key)?.needs || []) parents.add(id);
    return doc.steps.filter(s => parents.has(s.id));
  }

  function extensionIssue(doc) {
    const actions = new Map(workflowActions().map(row => [row.action, row]));
    for (const [index, step] of doc.steps.entries()) {
      if (step.kind !== "extension") continue;
      const action = actions.get(step.capability);
      if (!action) continue;
      const issue = (field, title) => ({step_id: step.id, field, message: "请填写第 " + (index+1) + " 步的" + title + "。"});
      if (action.workflow.sources.length && !step.evidence_from) return issue("evidence_from", "证据来源");
      for (const key of action.input.required || []) {
        const field = action.input.properties[key];
        const value = step.input?.[key] ?? field.default;
        if (value == null || value === "" || field.enum && !field.enum.includes(value))
          return issue("input." + key, field.title || key);
      }
    }
  }

  function extensionFields(fields, doc, step, parents, roleField, changed) {
    const available = workflowActions();
    const action = available.find(row => row.action === step.capability);
    const label = action ? window.rmgExtensions.actionLabels(available).title(action) : step.capability;
    fields.append(el("small", label + " · " + (action?.version || "当前不可用")));
    if (!action) return;
    const context = el("div",null,"wf-inputs");
    fields.append(context);
    const refresh = () => {
      context.replaceChildren();
      const options = eligible(doc,action,parents());
      const selected = options.find(s => s.id === step.evidence_from);
      if (action.workflow.sources.length) {
        const source = select([["","选择上游步骤"], ...options.map(s=>[s.id,s.label])],selected?.id || "");
        source.dataset.wfField = "evidence_from";
        source.required = true;
        source.addEventListener("change", () => {
          if (source.value) step.evidence_from = source.value; else delete step.evidence_from;
          step.role = "";
          changed();
          refresh();
          context.querySelector("select").focus();
        });
        context.append(field("证据来源", source));
      }
      if (selected?.kind === "transfer" && selected.from_role && selected.role !== selected.from_role &&
          [selected.from_role,selected.role].every(key=>doc.roles.some(r=>r.key===key && r.kind==="device"))) {
        const endpoint = select([["","上传到目标设备"],[selected.from_role,"从来源设备下载"]],
          step.role === selected.from_role ? step.role : "");
        endpoint.addEventListener("change", () => {step.role = endpoint.value;changed();});
        context.append(field("传输回执",endpoint));
      } else if (step.role || action.permissions.includes("target.read") &&
          (!action.workflow.sources.length || selected?.kind === "local")) context.append(roleField());
    };
    refresh();
    window.rmgExtensions.formFields(fields,action.input,step.input || {},input => {step.input = input;changed();});
    return refresh;
  }

  function detailedEditor(host, definition, {save, cancel, error, confirm, initialIssue, initialStepId, places, fromHistory}, expandedStep = null) {
    const doc = JSON.parse(JSON.stringify(definition));
    const createdRoles = new Set();
    let expanded = initialIssue?.step_id || expandedStep || initialStepId || doc.steps[0]?.id, busy = false, dirty = Boolean(fromHistory);
    const title = input(doc.name, "例如：收集设备日志");
    const description = input(doc.description);
    const requires = input(doc.requires.join("\n"), "每行一个项目相对路径，如 scripts/build.sh", true);
    const list = el("ol", null, "wf-editor-list");
    const inspector = el("section", null, "wf-editor-inspector");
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

    function appendStep(kind, extension) {
      if (busy) return;
      edits.clear();
      if (kind === "test" || extension) doc.version=2;
      const step = {id: unique("step", doc.steps.map(s => s.id)), label: kinds[kind], kind,
        role: "", action: "", when: "success", needs: doc.steps.length ? [doc.steps.at(-1).id] : []};
      if (extension) {
        extensionDefaults(doc,step,extension,()=>doc.roles.find(r=>r.kind==="device")?.key || addRole("device"));
        if (step.evidence_from && !ancestors(doc,step).some(row => row.id === step.evidence_from))
          step.needs.push(step.evidence_from);
      } else if(kind==="test"){
        step.role=doc.steps.find(other=>other.kind==="test")?.role||addRole("device");
      }else defaultRole(step);
      doc.steps.push(step); expanded = step.id; dirty = true;
      renderSteps();
      inspector.querySelector("[data-wf-step-name]")?.focus();
    }

    function changeField(step, key, value) {
      if (busy) return;
      if(step.from_role && ["source","destination_dir","role","from_role"].includes(key) && value!==step[key]){
        delete step.overwrite;
        const overwrite=inspector.querySelector("[data-wf-overwrite]");if(overwrite)overwrite.checked=false;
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
          const caption=list.children[index]?.querySelector(".wf-editor-step-title");
          if(caption)caption.textContent=control.value || kinds[step.kind];
        }
      });
      return field(label, control);
    }

    function roleField(step, key, kind, label) {
      const choices = doc.roles.filter(r => !kind || r.kind === kind);
      const values = choices.map(r => [r.key, [r.label,places?.bindings?.[r.key]].filter(Boolean).join(" · ")]);
      for(const type of kind ? [kind] : ["workspace","device"])values.push(["+"+type,type==="workspace"?"＋ 另一个项目目录":"＋ 另一台设备"]);
      const control = choiceGroup(label,values,step[key] || "",async value => {
        const previous=step[key] || "";
        if(key==="role" && stepReference(step.id)){
          error("后续步骤正在使用这里的输出或会话，请先修改引用。");return false;
        }
        const fields=step.kind==="test"?["test","parameters"]:step.kind==="transfer"
          ? key==="role"?["destination_dir","destination"]:["source"]
          : key==="workspace"?["script"]:["script","action","cwd","expect","artifact","produces","session_from"];
        if(previous && fields.some(field=>step[field])){
          if(!await confirm("更换「"+label+"」？请在新环境重新填写这一步的命令或路径。") || !control.isConnected)return false;
          for(const field of fields)delete step[field];
          delete step.overwrite;
        }
        changeField(step,key,value.startsWith("+")?addRole(value.slice(1)):value);
        renderSteps();
      });
      control.dataset.wfField = key;
      return control;
    }

    function simpleSequence() {
      return doc.steps.every((s,i) => s.when === "success" && (i ? s.needs.length === 1 && s.needs[0] === doc.steps[i-1].id : !s.needs.length));
    }

    function sequence() { doc.steps.forEach((s,i) => { s.needs = i ? [doc.steps[i-1].id] : []; }); }

    function stepReference(id) {
      return doc.steps.some(s => s.verify_version_from===id || s.session_from === id || s.evidence_from === id || Object.values(s).some(v => typeof v === "string" && v.includes("{{steps." + id + ".")));
    }

    function move(i, delta) {
      if (!simpleSequence()) { error("此工作流含分支，请在「顺序与条件」中修改前置步骤。"); return; }
      const before = [...doc.steps];
      [doc.steps[i], doc.steps[i+delta]] = [doc.steps[i+delta], doc.steps[i]];
      const seen = new Set();
      for (const s of doc.steps) {
        const refs = Object.values(s).filter(v => typeof v === "string").flatMap(v => Array.from(v.matchAll(/\{\{steps\.([\w-]+)\.output\}\}/g), m => m[1]));
        if (s.session_from) refs.push(s.session_from);
        if (s.evidence_from) refs.push(s.evidence_from);
        if (s.verify_version_from) refs.push(s.verify_version_from);
        if (refs.some(id => !seen.has(id))) {
          doc.steps = before; error("这一步引用了前面的输出或会话，请先调整引用。"); return;
        }
        seen.add(s.id);
      }
      sequence(); edits.moved(i, delta);
    }

    function removeStep(step) {
      if (stepReference(step.id)) { error("后续步骤还引用它的输出或会话，请先修改引用。"); return; }
      edits.remove(step, dirty);
    }

    function advanced(step,refreshSources) {
      const box = el("div", null, "wf-inputs");
      for (const other of doc.steps.filter(s => s !== step)) {
        const check = el("input"); check.type = "checkbox"; check.checked = step.needs.includes(other.id);
        check.addEventListener("change", () => {
          step.needs = check.checked ? [...step.needs, other.id] : step.needs.filter(id => id !== other.id); dirty = true;
          refreshSources?.();
        });
        const label = el("label", null, "wf-check"); label.append(check, el("span", other.label)); box.append(label);
      }
      box.append(step.kind==="test" || step.verify_version_from || step.capture_version ? el("small","前置步骤全部成功后执行。"):
        choiceGroup("何时执行",Object.entries(conditions),step.when,value=>changeField(step,"when",value)),
        el("small", "步骤编号：" + step.id));
      if (["local","remote","job","session"].includes(step.kind)) {
        const timeout = input(step.timeout,"沿用默认值");
        timeout.type = "number"; timeout.min = "1"; timeout.max = step.kind === "session" ? "60" : "86400";
        timeout.addEventListener("input", () => changeField(step,"timeout",timeout.value ? Number(timeout.value) : ""));
        box.append(field("超时秒数（可选）",timeout));
      }
      return details("顺序与条件", box);
    }

    function stepForm(step, i) {
      const fields = el("div", null, "wf-inputs wf-checklist-body");
      let refreshSources;
      fields.append(stepField(step,"label","这一步做什么"));
      if (step.kind === "local") fields.append(roleField(step, "role", "workspace", "项目目录"));
      if (deviceKinds.has(step.kind) && !step.from_role) fields.append(roleField(step, "role", "device", "运行设备"));
      if (step.kind === "extension") {
        refreshSources = extensionFields(fields,doc,step,()=>ancestors(doc,step),
          ()=>roleField(step,"role","device","运行设备"),()=>{dirty=true;});
      } else if(step.kind==="test"){
        fields.append(testFields(step,places?.bindings?.[step.role],()=>{dirty=true;}));
      }else if(step.kind==="transfer" && step.from_role){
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
          const initial = options.some(([v])=>v===step.source) ? step.source : "";
          pathField.hidden=Boolean(initial);
          const source=choiceGroup("文件来源",[["","使用项目中的文件"],...options],initial,value=>{
            pathField.hidden=Boolean(value);
            changeField(step,"source",value);
            pathField.querySelector("input").value=value;
          });
          fields.append(source);
        }
        fields.append(pathField,stepField(step,"destination","传到设备哪里","设备上的绝对路径，含文件名"));
      } else {
        const scriptable = ["local","remote","job"].includes(step.kind);
        if (scriptable) {
          const sourceBox = el("div", null, "wf-inputs");
          function sourceFields(value) {
            refreshSources=undefined;
            sourceBox.replaceChildren(value === "script" ? stepField(step,"script","项目脚本","如 scripts/build.sh") : stepField(step,"action","执行命令","填写已核对的命令",true));
            if (value === "command" && ["local","remote"].includes(step.kind)) {
              const mode=choiceGroup("命令执行方式",[["checked","逐行执行，失败时停止"],["","整段 Shell 脚本"]],step.command_mode || "",
                choice=>changeField(step,"command_mode",choice));
              sourceBox.append(mode);
              const version=el("div");
              sourceBox.append(version);
              refreshSources=()=>{
                version.replaceChildren(versionField(doc,step,ancestors(doc,step),error,()=>{
                  dirty=true;renderSteps();inspector.querySelector('[data-wf-field="verify_version_from"]')?.focus();
                }));
              };
              refreshSources();
            }
            if (value === "script" && step.kind !== "local") sourceBox.append(roleField(step,"workspace","workspace","脚本所在的项目目录"));
          }
          const initial = Object.hasOwn(step,"script") ? "script" : "command";
          const source = choiceGroup("执行内容",[["command","填写命令"],["script","使用项目脚本"]],initial,value => {
            delete step.script; delete step.workspace; delete step.command_mode; step.action = "";
            if (value === "script") {
              step.script = "";
              if (step.kind !== "local") step.workspace=doc.roles.find(r=>r.kind==="workspace")?.key || addRole("workspace");
            }
            dirty = true; sourceFields(value);
          });
          if(!step.capture_version && !step.verify_version_from)fields.append(source);
          fields.append(sourceBox); sourceFields(initial);
        } else fields.append(stepField(step,"action", step.kind === "session" ? "发送到终端的一行命令" : "说明","",step.kind !== "session"));
      }
      if (step.kind === "session") {
        const previous = doc.steps.slice(0,i).filter(s=>s.kind === "session");
        fields.append(choiceGroup("使用哪个终端",[["","新建终端"], ...previous.map(s=>[s.id,s.label])],step.session_from || "",
          value=>changeField(step,"session_from",value)),
          stepField(step,"expect","本次输出中要等到的文字","如 CTP>"));
      }
      if((step.kind==="local" || step.kind==="remote") && !step.capture_version && !step.verify_version_from){
        if(doc.version>=2 && !step.artifact)fields.append(stepField(step,"produces","本步生成的文件（可选）","例如 /opt/ctp-*.tar.gz"));
        else if(step.kind==="local")fields.append(stepField(step,"artifact","本步生成的文件（可选）","项目内相对路径，如 build/package.tar.gz"));
      }
      if (["local","remote","job"].includes(step.kind)) fields.append(details("工作目录（可选）",stepField(step,"cwd","在哪个目录执行",step.kind === "local" ? "项目内相对路径" : "设备上的绝对路径")));
      fields.append(advanced(step,()=>refreshSources?.()));
      const tools = el("div", null, "actions"); const up = button("上移",()=>move(i,-1)), down = button("下移",()=>move(i,1));
      up.disabled = !i; down.disabled = i === doc.steps.length-1;
      if (doc.steps.length > 1 && simpleSequence()) tools.append(up, down);
      tools.append(button("移除这一步",()=>removeStep(step),"quiet danger-text"));
      fields.append(tools);return fields;
    }

    function renderSteps() {
      addExtensionButtons(doc,add,action=>appendStep("extension",action));
      list.replaceChildren(); inspector.replaceChildren();
      for (const [i,step] of doc.steps.entries()) {
        const item = el("li",null,"wf-checklist-row");
        item.dataset.wfRow = step.id; item.classList.toggle("is-open",expanded === step.id);
        const toggle = button("", () => {
          expanded = step.id; renderSteps();
          inspector.querySelector("[data-wf-step-name]")?.focus();
        }, "wf-checklist-toggle");
        toggle.setAttribute("aria-pressed", String(expanded === step.id));
        toggle.dataset.wfStep = step.id;
        const caption = el("span",null,"wf-editor-step-caption");
        caption.append(el("strong",step.label,"wf-editor-step-title"));
        if (step.role) {
          const name = key => window.rmgWorkflowEditor.locationName(doc,key,places?.bindings || {});
          caption.append(el("small",step.from_role ? name(step.from_role) + " → " + name(step.role) : name(step.role),"wf-checklist-place"));
        }
        toggle.append(el("span",String(i+1),"wf-checklist-number"),caption,el("span",step.kind === "extension" ? "扩展" : kinds[step.kind],"wf-checklist-kind"));
        item.append(toggle);
        if (expanded === step.id) inspector.append(el("h3","配置第 " + (i+1) + " 步"), stepForm(step,i));
        list.append(item);
      }
      if (!inspector.children.length) inspector.append(el("p","添加第一步，填写执行内容。","muted"));
      edits.feedback();
    }
    const form = el("form",null,"wf-editor"); const buttons = el("div",null,"actions wf-checklist-footer");
    const edits = stepEdits(form, list, inspector, doc, (step, modified) => {
      expanded = step; dirty = modified; renderSteps();
    });
    const submit = el("button","保存工作流");submit.type = "submit";
    buttons.append(submit, button("取消编辑", cancel));
    const add = el("div",null,"actions wf-checklist-add");
    for (const [key,label] of Object.entries(kinds)) add.append(button(label,()=>appendStep(key)));
    const meta = el("div",null,"wf-editor-meta");
    meta.append(field("工作流名称",title),field("用途（可选）",description));
    form.append(meta,editorLayout(list,add,inspector),
      details("另需哪些项目文件",field("每行一个相对路径；步骤中选用的脚本会自动列入。",requires)),buttons);
    form.addEventListener("submit",async event=>{
      event.preventDefault(); if (busy) return;
      if (!doc.steps.length) { error("请先添加一步。"); return; }
      const missing = extensionIssue(doc);
      if (missing) { showIssue(missing, missing.message); return; }
      const copy = JSON.parse(JSON.stringify(doc));
      copy.requires = [...new Set([...doc.requires, ...doc.steps.map(s=>s.script).filter(Boolean)])];
      copy.roles = doc.roles.filter(r => !createdRoles.has(r.key) || copy.steps.some(s =>
        s.role===r.key || s.workspace===r.key || s.from_role===r.key || Object.values(s).some(v =>
          typeof v==="string" && [...v.matchAll(/\{\{\s*roles\.([\w-]+)\s*\}\}/g)].some(match=>match[1]===r.key))));
      if (copy.requires.length && !copy.roles.some(r=>r.kind==="workspace") && !definition.requires.length) {
        copy.roles.push({key:unique("workspace",copy.roles.map(r=>r.key)),label:"项目目录",kind:"workspace"});
      }
      busy = true;form.inert = true;submit.setAttribute("aria-busy","true");
      let problem;
      try { problem = await save(copy); }
      finally {busy=false;form.inert=false;submit.removeAttribute("aria-busy");}
      if (problem?.details?.step_id) showIssue(problem.details, problem.message);
    });
    host.append(form);renderSteps();
    function showIssue(issue, message) {
      const step = doc.steps.find(s => s.id === issue.step_id);
      if (!step) return;
      expanded = step.id; renderSteps();
      const target = [...inspector.querySelectorAll("[data-wf-field]")].find(c => c.dataset.wfField === issue.field);
      if(target)focusField(target,message,issue.line_number);
      else{
        if(message)error(message);
        list.querySelector('[aria-pressed="true"][data-wf-step]')?.focus();
      }
    }
    if (initialIssue) showIssue(initialIssue, initialIssue.message);
    else if (expandedStep || initialStepId) (inspector.querySelector("textarea") || inspector.querySelector("[data-wf-step-name]") || title).focus();
    else title.focus();
    return {dirty:()=>dirty,showIssue};
  }
  window.rmgWorkflowEditor = {addExtensionButtons,extensionDefaults,extensionFields,extensionIssue,el,button,input,select,details,field,choiceGroup,editorLayout,stepEdits,kinds,conditions,blank,detailedEditor,outputField,focusField,testFields,testParameter,usableTest,versionField};
})();
