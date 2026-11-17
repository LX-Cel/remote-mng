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
    wrapper.append(control);
    return wrapper;
  }

  function details(label, ...children) {
    const section = el("details", null, "wf-details");
    section.append(el("summary", label), ...children);
    return section;
  }

  function blank() {
    return {format: "remote-mng.workflow", version: 1, name: "", description: "", roles: [], requires: [], steps: []};
  }

  function sample() {
    return {...blank(), name: "查看设备系统信息", description: "读取设备的操作系统信息，供人和 Agent 查看。",
      roles: [{key: "device", label: "目标设备", kind: "device"}],
      steps: [{id: "inspect", kind: "remote", label: "读取系统信息", role: "device", action: "uname -a", needs: [], when: "success"}]};
  }

  function detailedEditor(host, definition, {save, cancel, error}, expandedStep = null) {
    const doc = JSON.parse(JSON.stringify(definition));
    const createdRoles = new Set();
    let expanded = expandedStep, busy = false, dirty = false;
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
      if (value === "" && !["action", "label", "role"].includes(key)) delete step[key];
      else step[key] = value;
      dirty = true;
    }

    function stepField(step, key, label, placeholder = "", multiline = false) {
      const control = input(step[key], placeholder, multiline);
      if (key === "label") control.dataset.wfStepName = step.id;
      control.addEventListener("input", () => {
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
      const choices = doc.roles.filter(r => r.kind === kind);
      const values = choices.map(r => [r.key, r.label]);
      values.unshift(["", "请选择"]); values.push(["+", kind === "workspace" ? "＋ 另一个项目目录" : "＋ 另一台设备"]);
      const control = select(values, step[key] || "");
      control.addEventListener("change", () => {
        changeField(step, key, control.value === "+" ? addRole(kind) : control.value);
        if (control.value === "+") renderSteps();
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
      if (deviceKinds.has(step.kind)) fields.append(roleField(step, "role", "device", "运行设备"));
      if (step.kind === "transfer") {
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
            if (source.value === "script" && step.kind !== "local") sourceBox.append(roleField(step,"workspace","workspace","脚本所在的项目目录"));
          }
          source.addEventListener("change", () => {
            delete step.script; delete step.workspace; step.action = "";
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
      if (step.kind === "local") fields.append(stepField(step,"artifact","本步生成的文件（可选）","项目内相对路径，如 build/package.tar.gz"));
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
        s.role===r.key || s.workspace===r.key || Object.values(s).some(v =>
          typeof v==="string" && [...v.matchAll(/\{\{\s*roles\.([\w-]+)\s*\}\}/g)].some(match=>match[1]===r.key))));
      if (copy.requires.length && !copy.roles.some(r=>r.kind==="workspace") && !definition.requires.length) {
        copy.roles.push({key:unique("workspace",copy.roles.map(r=>r.key)),label:"项目目录",kind:"workspace"});
      }
      busy = true;form.inert = true;
      try { await save(copy); }
      finally {busy=false;form.inert=false;}
    });
    host.append(form);renderSteps();
    if (expandedStep) (list.querySelector("textarea") || list.querySelector("[data-wf-step-name]") || title).focus();
    else title.focus();
    return {dirty:()=>dirty};
  }
  const quickKinds = {local: "在项目里执行", remote: "在设备上执行", transfer: "传文件到设备"};
  const quickTitle = step => quickKinds[step.kind === "session" ? "remote" : step.kind];

  function fitsChecklist(doc) {
    if (new Set(doc.roles.map(role => role.kind)).size !== doc.roles.length) return false;
    if (doc.requires.some(path => !doc.steps.some(step => step.script === path))) return false;
    return doc.steps.every((step, i) => {
      if (!(step.kind in quickKinds || step.kind === "session") || step.cwd || step.artifact ||
          step.timeout || step.session_from || Object.values(step).some(v => typeof v === "string" && v.includes("{{"))) return false;
      if (step.kind === "transfer" && (!step.workspace || !step.source || !step.destination || step.action)) return false;
      return step.when === "success" && (i ? step.needs.length === 1 && step.needs[0] === doc.steps[i-1].id : !step.needs.length);
    });
  }

  function stepContent(step) {
    if (step.kind === "transfer") return [step.source, step.destination].filter(Boolean).join(" → ");
    return step.script || step.action || "";
  }

  function autoLabel(step) {
    return (stepContent(step).trim().split(/\r?\n/)[0].trim() || quickTitle(step)).slice(0, 118);
  }

  function editor(host, definition, handlers) {
    if (!fitsChecklist(definition)) return detailedEditor(host, definition, handlers);
    const doc = JSON.parse(JSON.stringify(definition));
    const originalRoles = new Set(doc.roles.map(role => role.key));
    const custom = new Set(doc.steps.filter(s => s.label !== autoLabel(s) && s.label !== kinds[s.kind] && s.label !== quickTitle(s)).map(s => s.id));
    const originalLabels = new Map(doc.steps.map(step => [step.id, step.label]));
    const touched = new Set(), alternates = new Map();
    let opened = null, dirty = false, busy = false, naming = null, full = null;
    const form = el("form", null, "wf-checklist"), list = el("ol", null, "wf-checklist-steps");
    const title = input(doc.name, "例如：检查设备空间");
    title.dataset.wfTitle = ""; title.required = true; title.maxLength = 100;
    title.addEventListener("input", () => { dirty = true; });
    const add = el("div", null, "wf-checklist-add");
    const footer = el("div", null, "wf-checklist-footer");
    const submit = el("button", "保存工作流");
    submit.type = "submit"; submit.dataset.wfSave = "";
    footer.append(submit, button("取消", handlers.cancel));
    form.append(field("工作流名称", title), list, add, footer);
    host.append(form);

    function roleKey(kind) {
      const existing = doc.roles.find(r => r.kind === kind);
      if (existing) return existing.key;
      let key = kind, n = 1;
      while (doc.roles.some(r => r.key === key)) key = kind + ++n;
      doc.roles.push({key, kind, label: kind === "workspace" ? "项目目录" : "目标设备"});
      return key;
    }

    function addStep(kind) {
      let n = doc.steps.length + 1;
      while (doc.steps.some(s => s.id === "step_" + n)) n++;
      const step = {id: "step_" + n, kind, label: quickKinds[kind], when: "success", needs: [],
        role: roleKey(kind === "local" ? "workspace" : "device")};
      if (kind === "transfer") Object.assign(step, {workspace: roleKey("workspace"), source: "", destination: ""});
      else step.action = "";
      doc.steps.push(step); opened = step.id; naming = null; dirty = true;
      render(kind === "transfer" ? "source" : "action");
    }

    for (const [kind, label] of Object.entries(quickKinds)) {
      const item = button(label, () => addStep(kind), "quiet");
      item.dataset.wfAdd = kind; add.append(item);
    }
    function openFull(kind) {
      const current = currentDefinition();
      let newStep = null;
      if (kind) {
        let n = current.steps.length + 1;
        while (current.steps.some(s => s.id === "step_" + n)) n++;
        newStep = "step_" + n;
        const role = kind === "job" ? roleKey("device") : "";
        if (role && !current.roles.some(r => r.key === role)) current.roles.push(doc.roles.find(r => r.key === role));
        current.steps.push({id:newStep, kind, label:kinds[kind], role, action:"", when:"success",
          needs:current.steps.length ? [current.steps.at(-1).id] : []});
        dirty = true;
      }
      form.remove(); full = detailedEditor(host, current, handlers, newStep);
    }
    const more = el("details", null, "wf-checklist-more");
    more.append(el("summary", "更多操作"));
    const choices = el("div", null, "wf-checklist-options");
    choices.append(button("添加人工确认", () => openFull("confirm")), button("添加后台作业", () => openFull("job")),
      button("完整编辑器", () => openFull(null)));
    more.append(choices); add.append(more);

    function control(step, key, hint, multiline = false) {
      const item = input(step[key], hint, multiline);
      item.dataset.wfField = key; item.autocomplete = "off";
      if (key !== "label") item.spellcheck = false;
      item.addEventListener("input", () => {
        step[key] = item.value; dirty = true; touched.add(step.id);
        if (key === "label") {
          if (item.value.trim()) custom.add(step.id);
          else custom.delete(step.id);
        }
      });
      return item;
    }

    function move(i, delta) {
      const step = doc.steps[i];
      doc.steps.splice(i, 1); doc.steps.splice(i + delta, 0, step); dirty = true;
      render(); list.children[i + delta]?.querySelector("[data-wf-step]")?.focus();
    }

    function tools(step, i) {
      const menu = el("details", null, "wf-checklist-tools"), trigger = el("summary", "•••");
      trigger.setAttribute("aria-label", "第 " + (i+1) + " 步的操作"); trigger.title = "步骤操作";
      const options = el("div", null, "wf-checklist-options");
      const rename = button("重命名", () => { opened = naming = step.id; render("label"); });
      const up = button("上移", () => move(i,-1)), down = button("下移", () => move(i,1));
      up.disabled = i === 0; down.disabled = i === doc.steps.length - 1;
      const remove = button("删除这一步", () => {
        doc.steps.splice(i,1); dirty = true;
        if (opened === step.id) opened = null;
        render(); (list.children[Math.min(i, doc.steps.length-1)]?.querySelector("[data-wf-step]") || add.firstChild).focus();
      });
      remove.classList.add("danger-text");
      options.append(rename, up, down, remove);
      menu.append(trigger, options); return menu;
    }

    function setScript(step, enabled) {
      const previous = alternates.get(step.id) || {};
      if (enabled) {
        previous.action = step.action;
        step.script = previous.script || ""; step.action = "";
        if (step.kind === "remote") step.workspace = roleKey("workspace");
      } else {
        previous.script = step.script;
        delete step.script; delete step.workspace; step.action = previous.action || "";
      }
      alternates.set(step.id, previous); touched.add(step.id); dirty = true;
      render(enabled ? "script" : "action");
    }

    function projectPicker(entry) {
      const box = el("div", null, "wf-project-picker");
      // Only read the selected directory's entry names. The definition stores a portable path.
      const pick = button("从项目目录选择", async () => {
        try {
          const root = await window.showDirectoryPicker({mode:"read"});
          const location = [root];
          async function browse() {
            const directory = location.at(-1), options = [["", directory.name + " /"]];
            if (location.length > 1) options.push(["..", "↑ 上一级"]);
            const entries = new Map();
            for await (const [name, handle] of directory.entries()) entries.set(name, handle);
            for (const [name, handle] of [...entries].sort(([a,x],[b,y]) =>
              x.kind === y.kind ? a.localeCompare(b) : x.kind === "directory" ? -1 : 1)) {
              options.push([name, handle.kind === "directory" ? name + " /" : name]);
            }
            const choice = select(options, "");
            choice.setAttribute("aria-label", "在 " + directory.name + " 中选择脚本");
            choice.addEventListener("change", async () => {
              if (!choice.value) return;
              const target = entries.get(choice.value);
              if (choice.value === "..") location.pop();
              else if (target.kind === "directory") location.push(target);
              else {
                entry.value = [...location.slice(1).map(item => item.name), target.name].join("/");
                entry.dispatchEvent(new Event("input", {bubbles:true}));
                box.replaceChildren(pick); entry.focus(); return;
              }
              try { await browse(); } catch { handlers.error("无法读取这个目录，可以直接填写脚本的项目相对路径。"); }
            });
            box.replaceChildren(choice, button("取消选择", () => {box.replaceChildren(pick); entry.focus();}));
            if (choice.isConnected) choice.focus();
          }
          await browse();
        } catch (e) {
          if (e.name !== "AbortError") handlers.error("无法读取这个目录，可以直接填写脚本的项目相对路径。");
        }
      }, "quiet");
      box.append(pick); return box;
    }

    function editStep(step) {
      const body = el("div", null, "wf-checklist-body");
      if (naming === step.id) {
        const name = control(step, "label", autoLabel(step));
        name.maxLength = 120;
        if (!custom.has(step.id)) name.value = "";
        body.append(field("步骤名称", name));
      }
      if (step.kind === "transfer") {
        const paths = el("div", null, "wf-checklist-paths");
        paths.append(field("项目中的文件", control(step, "source", "build/package.tar.gz")),
          field("设备上的目标文件", control(step, "destination", "/tmp/package.tar.gz")));
        body.append(paths);
      } else {
        const scriptMode = Object.hasOwn(step, "script");
        const entry = control(step, scriptMode ? "script" : "action",
          scriptMode ? "scripts/build.sh" : step.kind === "session" ? "输入一行命令" : "输入或粘贴命令", !scriptMode && step.kind !== "session");
        entry.setAttribute("aria-label", scriptMode ? "项目脚本的相对路径" : "命令");
        body.append(scriptMode ? field("项目脚本", entry) : entry);
        if (scriptMode && typeof window.showDirectoryPicker === "function") body.append(projectPicker(entry));
        if (scriptMode && doc.requires.length) {
          const choices = el("datalist"); choices.id = "wf-known-script-" + step.id;
          for (const path of doc.requires) {const option = el("option"); option.value = path; choices.append(option);}
          entry.setAttribute("list", choices.id); body.append(choices);
        }
        if (step.kind === "session") body.append(field("等到设备输出", control(step, "expect", "例如：Ready")));
        const extras = el("div", null, "wf-checklist-extras");
        if (step.kind !== "session") {
          extras.append(button(scriptMode ? "改为填写命令" : "用项目脚本", () => setScript(step, !scriptMode), "quiet"));
        }
        if (!scriptMode && (step.kind === "session" || step.kind === "remote")) {
          const waiting = step.kind === "session";
          extras.append(button(waiting ? "取消等待输出" : "等待指定输出", () => {
            if (!waiting && /[\r\n]/.test(step.action || "")) {
              handlers.error("等待设备提示时需要一行命令。请先把要发送的命令单独放在这一步。"); return;
            }
            step.kind = waiting ? "remote" : "session";
            if (waiting) delete step.expect; else step.expect = "";
            touched.add(step.id); dirty = true; render(waiting ? "action" : "expect");
          }, "quiet"));
        }
        body.append(extras);
      }
      return body;
    }

    function render(focusKey) {
      list.replaceChildren(); list.hidden = !doc.steps.length;
      for (const [i, step] of doc.steps.entries()) {
        const row = el("li", null, "wf-checklist-row");
        row.dataset.wfRow = step.id; const open = opened === step.id;
        const toggle = button("", () => {
          opened = open ? null : step.id; naming = null;
          render(open ? undefined : step.kind === "transfer" ? "source" : Object.hasOwn(step, "script") ? "script" : "action");
          if (open) list.children[i].querySelector("[data-wf-step]").focus();
        }, "wf-checklist-toggle");
        toggle.dataset.wfStep = step.id; toggle.setAttribute("aria-expanded", String(open));
        toggle.append(el("span", String(i+1), "wf-checklist-number"), el("span", quickTitle(step), "wf-checklist-kind"));
        if (custom.has(step.id)) toggle.append(el("span", step.label, "wf-checklist-custom"));
        if (!open && stepContent(step).trim()) toggle.append(el("code", autoLabel(step), "wf-checklist-summary"));
        const head = el("div", null, "wf-checklist-head");
        head.append(toggle, tools(step, i)); row.append(head); row.classList.toggle("is-open", open);
        if (open) row.append(editStep(step)); list.append(row);
      }
      if (focusKey) list.querySelector('[data-wf-field="' + focusKey + '"]')?.focus();
    }

    function currentDefinition() {
      const copy = JSON.parse(JSON.stringify(doc));
      copy.name = title.value.trim();
      copy.steps.forEach((s,i) => {
        s.needs = i ? [copy.steps[i-1].id] : [];
        if (!custom.has(s.id)) s.label = !touched.has(s.id) && originalLabels.has(s.id) ? originalLabels.get(s.id) : autoLabel(s);
      });
      const scripts = copy.steps.map(s => s.script).filter(Boolean);
      copy.requires = [...new Set([...doc.requires.filter(path => scripts.includes(path)), ...scripts])];
      copy.roles = copy.roles.filter(r => (originalRoles.has(r.key) && !definition.steps.some(s => s.role === r.key || s.workspace === r.key))
        || copy.steps.some(s => s.role === r.key || s.workspace === r.key || Object.values(s).some(v => typeof v === "string" && v.includes("{{") && v.includes(r.key))));
      return copy;
    }

    form.addEventListener("submit", async event => {
      event.preventDefault(); if (busy) return;
      if (!doc.steps.length) { handlers.error("先选一个操作添加到清单。"); add.firstChild.focus(); return; }
      for (const [i, s] of doc.steps.entries()) {
        const required = s.kind === "transfer" ? ["source","destination"] : Object.hasOwn(s,"script") ? ["script"] :
          s.kind === "session" ? ["action","expect"] : ["action"];
        const key = required.find(k => !s[k]?.trim());
        if (key) {
          opened = s.id; naming = null; render(key);
          const labels = {source:"项目中的文件",destination:"设备上的目标文件",script:"项目脚本的路径",action:"命令",expect:"等待的输出"};
          handlers.error("请填写第 " + (i+1) + " 步的" + labels[key] + "。"); return;
        }
      }
      busy = true; form.inert = true;
      try { await handlers.save(currentDefinition()); }
      finally { busy = false; form.inert = false; }
    });
    render(); title.focus();
    return {dirty: () => dirty || Boolean(full?.dirty())};
  }

  window.rmgWorkflowEditor = {el,button,input,select,details,field,kinds,conditions,blank,sample,editor};
})();
