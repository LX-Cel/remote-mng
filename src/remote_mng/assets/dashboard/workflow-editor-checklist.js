"use strict";

(() => {
  const ui = window.rmgWorkflowEditor;
  const {el, button, input, select, field, kinds, detailedEditor} = ui;
  const quickKinds = {local: "在项目里执行", remote: "在设备上执行", transfer: "传文件到设备"};
  const quickTitle = step => quickKinds[step.kind === "session" ? "remote" : step.kind];

  function fitsChecklist(doc) {
    if (new Set(doc.roles.map(role => role.kind)).size !== doc.roles.length) return false;
    if (doc.requires.some(path => !doc.steps.some(step => step.script === path))) return false;
    return doc.steps.every((step, i) => {
      if (!(step.kind in quickKinds || step.kind === "session") || (step.cwd && !["local","remote"].includes(step.kind)) || step.artifact ||
          step.timeout || step.session_from || Object.values(step).some(v => typeof v === "string" && v.includes("{{"))) return false;
      if (step.kind === "transfer" && (!step.workspace || !step.source || !step.destination || step.action)) return false;
      if (step.kind === "remote" && step.workspace && !step.script) return false;
      return step.when === "success" && (i ? step.needs.length === 1 && step.needs[0] === doc.steps[i-1].id : !step.needs.length);
    });
  }

  function stepContent(step) {
    if (step.kind === "transfer") return [step.source, step.destination].filter(Boolean).join(" → ");
    return step.script || step.action || "";
  }

  function autoLabel(step) {
    const firstLine = stepContent(step).trim().split(/\r?\n/, 1)[0] || quickTitle(step);
    return Array.from(firstLine).slice(0, 120).join("");
  }

  function editor(host, definition, handlers) {
    if (!fitsChecklist(definition)) return detailedEditor(host, definition, handlers);
    const doc = JSON.parse(JSON.stringify(definition));
    // Keep independently declared roles and script sources when editing an existing definition.
    const declaredRoles = new Set(doc.roles.filter(role =>
      !doc.steps.some(step => step.role === role.key || step.workspace === role.key)).map(role => role.key));
    const custom = new Set(doc.steps.filter(s => s.label !== autoLabel(s) && s.label !== kinds[s.kind] && s.label !== quickTitle(s)).map(s => s.id));
    const alternates = new Map();
    const usedIds = new Set(doc.steps.map(step => step.id));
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

    function nextStepId() {
      let n = doc.steps.length + 1;
      while (usedIds.has("step_" + n)) n++;
      const id = "step_" + n;
      usedIds.add(id);
      return id;
    }

    function addStep(kind) {
      const step = {id: nextStepId(), kind, label: quickKinds[kind], when: "success", needs: [],
        role: roleKey(kind === "local" ? "workspace" : "device")};
      if (kind === "transfer") Object.assign(step, {workspace: roleKey("workspace"), source: "", destination: ""});
      else Object.assign(step, {action:"",command_mode:"checked"});
      doc.steps.push(step); opened = step.id; naming = null; dirty = true;
      render(kind === "transfer" ? "source" : "action");
    }

    for (const [kind, label] of Object.entries(quickKinds)) {
      const item = button(label, () => addStep(kind), "quiet");
      item.setAttribute("aria-label", label);
      item.dataset.wfAdd = kind; add.append(item);
    }
    function openFull(kind) {
      const current = currentDefinition();
      let newStep = null;
      if (kind) {
        newStep = nextStepId();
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
        if (key === "cwd" && !item.value) delete step.cwd;
        else step[key] = item.value;
        dirty = true;
        if (key === "label") {
          if (item.value.trim()) custom.add(step.id);
          else custom.delete(step.id);
        }
        if (!custom.has(step.id)) step.label = autoLabel(step);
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
        previous.mode = step.command_mode;
        delete step.command_mode;
        step.script = previous.script || ""; step.action = "";
        if (step.kind === "remote") step.workspace = roleKey("workspace");
      } else {
        previous.script = step.script;
        delete step.script; delete step.workspace; step.action = previous.action || "";
        if (previous.mode || !Object.hasOwn(previous,"mode")) step.command_mode = "checked";
      }
      alternates.set(step.id, previous);
      if (!custom.has(step.id)) step.label = autoLabel(step);
      dirty = true;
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
              if (!choice.value || !entry.isConnected) return;
              choice.disabled = true;
              const target = entries.get(choice.value);
              if (choice.value === "..") location.pop();
              else if (target.kind === "directory") location.push(target);
              else {
                entry.value = [...location.slice(1).map(item => item.name), target.name].join("/");
                entry.dispatchEvent(new Event("input", {bubbles:true}));
                box.replaceChildren(pick); entry.focus(); return;
              }
              try { await browse(); }
              catch { if (entry.isConnected) handlers.error("无法读取这个目录，可以直接填写脚本的项目相对路径。"); }
            });
            box.replaceChildren(choice, button("取消选择", () => {box.replaceChildren(pick); entry.focus();}));
            if (choice.isConnected) choice.focus();
          }
          await browse();
        } catch (e) {
          if (entry.isConnected && e.name !== "AbortError") handlers.error("无法读取这个目录，可以直接填写脚本的项目相对路径。");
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
          scriptMode ? "scripts/build.sh" : step.kind === "session" ? "输入一行命令" : step.command_mode === "checked" ? "每行一条命令，失败时停止" : "输入或粘贴 Shell 命令", !scriptMode && step.kind !== "session");
        entry.setAttribute("aria-label", scriptMode ? "项目脚本的相对路径" : "命令");
        body.append(scriptMode ? field("项目脚本", entry) : entry);
        if (scriptMode && typeof window.showDirectoryPicker === "function") body.append(projectPicker(entry));
        if (scriptMode && doc.requires.length) {
          const choices = el("datalist"); choices.id = "wf-known-script-" + step.id;
          for (const path of doc.requires) {const option = el("option"); option.value = path; choices.append(option);}
          entry.setAttribute("list", choices.id); body.append(choices);
        }
        if (step.kind === "session") body.append(field("等到设备输出", control(step, "expect", "例如：Ready")));
        else body.append(field("运行目录（可选）", control(step, "cwd", step.kind === "local" ? "项目内的目录，留空使用项目根目录" : "设备上的绝对路径，留空使用默认目录")));
        const extras = el("div", null, "wf-checklist-extras");
        if (step.kind !== "session") {
          extras.append(button(scriptMode ? "改为填写命令" : "用项目脚本", () => setScript(step, !scriptMode), "quiet"));
        }
        if (!scriptMode && (step.kind === "session" || step.kind === "remote")) {
          const waiting = step.kind === "session";
          extras.append(button(waiting ? "取消等待输出" : "等待指定输出", () => {
            if (!waiting && step.cwd) {
              handlers.error("交互终端使用会话自身的目录。请先在命令中指定目录，再清空运行目录。"); return;
            }
            if (!waiting && /[\r\n]/.test(step.action || "")) {
              handlers.error("等待设备提示时需要一行命令。请先把要发送的命令单独放在这一步。"); return;
            }
            const previous = alternates.get(step.id) || {};
            step.kind = waiting ? "remote" : "session";
            if (waiting) {
              if (previous.waitMode || !Object.hasOwn(previous,"waitMode")) step.command_mode = "checked";
            } else {
              previous.waitMode = step.command_mode;
              alternates.set(step.id,previous);delete step.command_mode;
            }
            if (waiting) delete step.expect; else step.expect = "";
            if (!custom.has(step.id)) step.label = autoLabel(step);
            dirty = true; render(waiting ? "action" : "expect");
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
      });
      const scripts = copy.steps.map(s => s.script).filter(Boolean);
      copy.requires = [...new Set([...doc.requires.filter(path => scripts.includes(path)), ...scripts])];
      const usedRoles = new Set(declaredRoles);
      for (const step of copy.steps) {
        usedRoles.add(step.role);
        if (step.workspace) usedRoles.add(step.workspace);
        if (step.kind === "remote" && step.script && !step.workspace) {
          usedRoles.add(copy.roles.find(role => role.kind === "workspace")?.key);
        }
        for (const value of [step.action, step.source, step.destination]) {
          for (const match of (value || "").matchAll(/\{\{\s*roles\.([\w-]+)\s*\}\}/g)) usedRoles.add(match[1]);
        }
      }
      copy.roles = copy.roles.filter(role => usedRoles.has(role.key));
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

  ui.editor = editor;
})();
