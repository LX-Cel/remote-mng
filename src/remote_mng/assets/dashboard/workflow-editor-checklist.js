"use strict";

(() => {
  const ui = window.rmgWorkflowEditor;
  const {el, button, input, select, field, choiceGroup, editorLayout, kinds, detailedEditor} = ui;
  const quickKinds = {local: "运行命令", remote: "运行命令", transfer: "传文件"};
  const quickTitle = step => step.kind==="extension"?"扩展":step.capture_version?"记录版本":step.verify_version_from?"核验版本":quickKinds[step.kind] || kinds[step.kind];
  const noteKinds = new Set(["confirm", "report"]);

  function fitsChecklist(doc) {
    if (doc.requires.some(path => !doc.steps.some(step => step.script === path))) return false;
    return doc.steps.every((step, i) => {
      if (step.session_from) return false;
      if (step.kind === "transfer" && (!(step.workspace && step.destination || step.from_role && step.destination_dir) || !step.source || step.action)) return false;
      if (step.kind === "remote" && step.workspace && !step.script) return false;
      return step.when === "success" && (i ? step.needs.length === 1 && step.needs[0] === doc.steps[i-1].id : !step.needs.length);
    });
  }

  function stepContent(step) {
    if (step.kind === "extension") return step.capability;
    if (step.kind === "test") return step.test || "";
    if (step.kind === "transfer") return [step.source, step.destination_dir || step.destination].filter(Boolean).join(" → ");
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
      !doc.steps.some(step => step.role === role.key || step.workspace === role.key || step.from_role === role.key)).map(role => role.key));
    const custom = new Set(doc.steps.filter(s => s.label !== autoLabel(s) && s.label !== kinds[s.kind] && s.label !== quickTitle(s)).map(s => s.id));
    const alternates = new Map();
    const usedIds = new Set(doc.steps.map(step => step.id));
    const requestedStep = handlers.initialIssue?.step_id || handlers.initialStepId;
    let opened = doc.steps.find(step => step.id === requestedStep)?.id || doc.steps[0]?.id;
    let dirty = Boolean(handlers.fromHistory), busy = false, full = null;
    const locations = ui.places(doc,handlers.places,()=>{dirty=true;});
    const form = el("form", null, "wf-checklist"), list = el("ol", null, "wf-checklist-steps");
    const inspector = el("section", null, "wf-editor-inspector");
    const edits = ui.stepEdits(form, list, inspector, doc, (step, modified) => {
      opened = step; dirty = modified; render();
    });
    const title = input(doc.name, "例如：检查设备空间");
    title.dataset.wfTitle = ""; title.required = true; title.maxLength = 100;
    title.addEventListener("input", () => { dirty = true; });
    const description = input(doc.description);
    description.maxLength = 1600;
    description.addEventListener("input", () => { doc.description = description.value; dirty = true; });
    const meta = el("div", null, "wf-editor-meta");
    meta.append(field("工作流名称", title), field("用途（可选）", description));
    const add = el("div", null, "wf-checklist-add");
    const footer = el("div", null, "wf-checklist-footer");
    const submit = el("button", "保存工作流");
    submit.type = "submit"; submit.dataset.wfSave = "";
    footer.append(submit, button("取消", handlers.cancel));
    form.append(meta, editorLayout(list, add, inspector), footer);
    host.append(form);

    function nextStepId() {
      let n = doc.steps.length + 1;
      while (usedIds.has("step_" + n)) n++;
      const id = "step_" + n;
      usedIds.add(id);
      return id;
    }

    function addStep(kind, extension) {
      edits.clear();
      const previous = doc.steps.at(-1);
      let place = [...doc.steps].reverse().find(step => step.role)?.role;
      if (kind === "command") {
        place ||= locations.first("workspace");
        kind = locations.role(place).kind === "workspace" ? "local" : "remote";
      }
      if (kind === "job" || kind === "session") {
        if (locations.role(place)?.kind !== "device") place = locations.first("device");
      }
      if (kind === "test") {
        doc.version = 2;
        place = doc.steps.find(s=>s.kind==="test")?.role || locations.add("device","测试前台");
      }
      if (kind === "transfer") place ||= locations.first("workspace");
      const step = {id:nextStepId(),kind,label:quickKinds[kind] || kinds[kind],when:"success",needs:[],
        role:noteKinds.has(kind) ? "" : place};
      if (kind === "transfer") {
        Object.assign(step,{role:locations.first("device",place),from_role:place,destination_dir:"",
          source:previous && fileOutput(previous) ? ui.outputReference(previous) : ""});
      } else {
        step.action = "";
        if (kind === "local" || kind === "remote") Object.assign(step,{command_mode:"checked",timeout:3600});
      }
      if (kind === "transfer" || kind === "local" || kind === "remote") doc.version=2;
      if (extension) {
        ui.extensionDefaults(doc,step,extension,()=>locations.first("device"));
        custom.add(step.id);
      }
      doc.steps.push(step); opened = step.id; dirty = true;
      render(kind === "transfer" ? "source" : kind === "test" ? "test" : "action");
    }

    for (const [kind, label] of [["command","运行命令"],["transfer","传文件"],["test","交互测试"],["confirm","添加人工确认"],
      ["job","添加后台作业"],["session","交互终端"],["report","汇总结果"]]) {
      const item = button(label, () => addStep(kind), "quiet");
      item.setAttribute("aria-label", label);
      item.dataset.wfAdd = kind; add.append(item);
    }
    add.append(button("编辑依赖与条件", () => {
      const current = currentDefinition();
      const {bindings,expected_target_generations:generations} = locations.binding(current);
      form.remove();
      full = detailedEditor(host, current, {...handlers,places:{...handlers.places,bindings,generations},
        save:saved=>handlers.save(saved,locations.binding(saved))}, opened);
    }, "quiet wf-advanced-editor"));

    function control(step, key, hint, multiline = false) {
      const item = input(step[key], hint, multiline);
      item.dataset.wfField = key; item.autocomplete = "off";
      if (key !== "label") item.spellcheck = false;
      item.addEventListener("input", () => {
        key=ui.outputField(doc,step,key,item.value);
        if (["cwd","produces","artifact"].includes(key) && !item.value) delete step[key];
        else step[key] = item.value;
        if (key === "produces" && item.value || key === "cwd" && step.kind === "local" && /^(?:\/|[a-z]:[\\/]|\\\\)/i.test(item.value)) doc.version=2;
        if (["source","destination_dir"].includes(key)) {
          delete step.overwrite;
          const check=inspector.querySelector("[data-wf-overwrite]"); if(check)check.checked=false;
        }
        dirty = true;
        if (key === "label") {
          if (item.value.trim()) custom.add(step.id);
          else custom.delete(step.id);
        }
        if (!custom.has(step.id)) step.label = autoLabel(step);
        const caption = [...list.querySelectorAll("[data-wf-step]")].find(entry => entry.dataset.wfStep === step.id)
          ?.querySelector(".wf-editor-step-title");
        if (caption) caption.textContent = step.label;
      });
      return item;
    }

    function move(i, delta) {
      const step = doc.steps[i];
      const neighbour=doc.steps[i+delta];
      if (delta<0 ? references(step,neighbour.id) : references(neighbour,step.id)) {
        handlers.error("此处引用了前一步的输出，请先更改来源。");return;
      }
      doc.steps.splice(i, 1); doc.steps.splice(i + delta, 0, step);
      edits.moved(i, delta);
    }

    function tools(step, i) {
      const options = el("div", null, "wf-step-tools actions");
      const up = button("上移", () => move(i,-1)), down = button("下移", () => move(i,1));
      up.disabled = i === 0; down.disabled = i === doc.steps.length - 1;
      const remove = button("移除这一步", () => {
        if(doc.steps.some(other=>references(other,step.id))){handlers.error("后面的步骤正在使用这一步的输出，请先更改来源。");return;}
        edits.remove(step, dirty);
      });
      remove.classList.add("danger-text");
      if (doc.steps.length > 1) options.append(up, down);
      options.append(remove);
      return options;
    }

    function setScript(step, enabled) {
      const previous = alternates.get(step.id) || {};
      if (enabled) {
        previous.action = step.action;
        previous.mode = step.command_mode;
        delete step.command_mode;
        step.script = previous.script || ""; step.action = "";
        if (step.kind === "remote" || step.kind === "job") step.workspace = locations.first("workspace");
      } else {
        previous.script = step.script;
        delete step.script; delete step.workspace; step.action = previous.action || "";
        if (step.kind !== "job" && (previous.mode || !Object.hasOwn(previous,"mode"))) step.command_mode = "checked";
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

    function fileOutput(step) {return step.kind==="transfer" || Boolean(step.produces || step.artifact);}
    function references(step, id) {
      return step.evidence_from===id || step.verify_version_from===id || [step.action,step.source,step.destination,step.cwd].some(value=>
        [...(value || "").matchAll(/\{\{\s*steps\.([\w-]+)\.output\s*\}\}/g)].some(match=>match[1]===id));
    }
    function previousFiles(step, role) {
      return doc.steps.slice(0,doc.steps.indexOf(step)).filter(s=>s.role===role && fileOutput(s));
    }
    function refChoices(steps) {
      return steps.map(s=>[ui.outputReference(s),ui.outputLabel(doc,s.id)+" · "+(s.produces||s.artifact||s.destination_dir||s.destination)]);
    }
    async function changePlace(step, key, next) {
      if(step[key]===next)return true;
      if(key==="role"){
        const dependant=doc.steps.find(s=>references(s,step.id));
        if(dependant){handlers.error("第 "+(doc.steps.indexOf(dependant)+1)+" 步引用此处的输出。请先修改那一步的来源。");return false;}
      }
      const destination=key==="role" && step.kind==="transfer";
      const clear=step.kind==="test"?["test","parameters"]:step.kind!=="transfer"?["action","script","workspace","cwd","produces","artifact","expect"]:
        destination?["destination_dir","destination"]:["source"];
      if(clear.some(field=>Boolean(step[field]))){
        const confirmed=await handlers.confirm("将此步从「"+locations.summary(step[key])+"」切换到「"+locations.summary(next)+"」？请为新位置重新填写"+
          (step.kind==="transfer"?"路径。":step.kind==="test"?"测试和参数。":"命令和目录。"));
        if(!confirmed || !form.isConnected)return false;
      }
      for(const field of clear)delete step[field];
      delete step.overwrite;
      if(step.kind==="transfer"){
        if(destination)step.destination_dir="";
        else step.source="";
      }else{
        if (step.kind === "local" || step.kind === "remote") {
          step.kind=locations.role(next).kind==="workspace"?"local":"remote";
          step.command_mode="checked";
        }
        step.action="";
        if (step.kind === "session") step.expect="";
        alternates.delete(step.id);
      }
      step[key]=next;doc.version=2;dirty=true;
      if(!custom.has(step.id))step.label=autoLabel(step);
      render();return true;
    }

    function stepPlace(step,key,label) {
      const allowed=["job","session","test"].includes(step.kind)?["device"]:undefined;
      return locations.picker(label,step[key],next=>changePlace(step,key,next),allowed);
    }
    function pathField(label, role, entry) {
      const place = locations.summary(role);
      entry.setAttribute("aria-label",label);
      entry.setAttribute("aria-description",place);
      return field(label,entry);
    }
    function transferFields(step,body) {
      // Preserve the exact destination filename on v1 imports, including deliberate renames.
      if (!step.from_role) {
        const old=el("div",null,"wf-checklist-paths");
        old.append(field("项目中的文件",control(step,"source","build/package.tar.gz")),
          field("设备上的目标文件",control(step,"destination","/tmp/package.tar.gz")));
        body.append(old,button("更改传输环境",async()=>{
          if(!await handlers.confirm("改为选择源环境和接收目录？新步骤在接收目录使用源文件名。") || !form.isConnected)return;
          step.from_role=step.workspace;delete step.workspace;
          step.destination_dir=step.destination.slice(0,step.destination.lastIndexOf("/"))||"/";
          delete step.destination;doc.version=2;dirty=true;render();
        }));return;
      }
      const sources=doc.steps.slice(0,doc.steps.indexOf(step)).filter(s=>s.role===step.from_role &&
        (fileOutput(s) || ["local","remote"].includes(s.kind) && !s.capture_version && !s.verify_version_from));
      const upstream=sources.find(s=>ui.outputReference(s)===step.source);
      const from=el("div",null,"wf-checklist-paths");
      from.append(stepPlace(step,"from_role","从哪里取"));
      if(sources.length){
        const options=sources.map(s=>[ui.outputReference(s), "使用第 "+(doc.steps.indexOf(s)+1)+" 步"+
          (s.kind==="transfer"?"收到":"生成")+"的文件"]);
        const choice=choiceGroup("要传哪个文件",[["","指定已有文件"],...options],upstream?step.source:"",value=>{
          const selected=sources.find(s=>ui.outputReference(s)===value);
          if (selected && !fileOutput(selected) && /[*?]/.test(step.source)) selected.produces=step.source;
          step.source=value;delete step.overwrite;doc.version=2;dirty=true;render();
          (inspector.querySelector("[data-wf-inline-produces]") || inspector.querySelector('[data-wf-field="source"]'))?.focus();
        });
        choice.dataset.wfFileSource = step.id;
        if(upstream)choice.querySelector("input:checked").dataset.wfField="source";
        from.append(choice);
      }
      if(!upstream){
        from.append(pathField("源文件",step.from_role,control(step,"source",locations.role(step.from_role).kind==="workspace"?"项目内路径或本机绝对路径":"源设备上的绝对路径")));
      }else if(upstream.kind!=="transfer"){
        const entry=control(upstream,upstream.artifact?"artifact":"produces","如 /opt/ctp-*.tar.gz");
        entry.dataset.wfInlineProduces=upstream.id;
        entry.addEventListener("input",()=>{delete step.overwrite;const box=inspector.querySelector("[data-wf-overwrite]");if(box)box.checked=false;});
        from.append(pathField("第 "+(doc.steps.indexOf(upstream)+1)+" 步生成的文件",step.from_role,entry));
      }
      body.append(from);
      const to=el("div",null,"wf-checklist-paths");
      to.append(stepPlace(step,"role","传到哪里"),pathField("接收目录",step.role,control(step,"destination_dir","目标环境中已有的目录")));
      body.append(to);
      for(const key of new Set([step.from_role,step.role]))if(locations.role(key).kind==="workspace")body.append(locations.project(key));
      const overwrite=el("input");overwrite.type="checkbox";overwrite.checked=Boolean(step.overwrite);overwrite.dataset.wfOverwrite="";
      overwrite.addEventListener("change",()=>{if(overwrite.checked)step.overwrite=true;else delete step.overwrite;dirty=true;});
      const check=el("label",null,"wf-check");check.append(overwrite,el("span","每次运行都允许覆盖同名文件"));
      const names=[check,locations.name(step.from_role,"来源环境名称")];
      if(step.role!==step.from_role)names.push(locations.name(step.role,"接收环境名称"));
      body.append(ui.details("传输选项",...names));
    }
    function editStep(step) {
      const body = el("div", null, "wf-checklist-body");
      const name = control(step, "label", autoLabel(step));
      name.maxLength = 120;
      if (!custom.has(step.id)) name.value = "";
      body.append(field("这一步做什么", name));
      if (step.kind === "extension") {
        ui.extensionFields(body,doc,step,()=>doc.steps.slice(0,doc.steps.indexOf(step)),
          ()=>locations.picker("运行设备",step.role,key=>{
            step.role=key;dirty=true;render();return true;
          },["device"]),()=>{dirty=true;});
      } else if (step.kind === "transfer") {
        transferFields(step,body);
      } else if (step.kind === "test") {
        const target=locations.binding(doc).bindings[step.role];
        body.append(stepPlace(step,"role","测试设备"),ui.testFields(step,target,()=>{
          dirty=true;
          if(!custom.has(step.id)) {
            step.label=autoLabel(step);
            name.placeholder=step.label;
            const caption=list.querySelector(".is-open .wf-editor-step-title");
            if(caption)caption.textContent=step.label;
          }
        }),locations.name(step.role));
      } else if (noteKinds.has(step.kind)) {
        body.append(field("说明",control(step,"action",step.kind === "confirm" ? "继续前需要确认什么" : "要在记录中汇总哪些内容",true)));
      } else {
        const row=el("div",null,"wf-checklist-paths");
        row.append(stepPlace(step,"role","在哪里运行"));
        if(step.kind==="local")row.append(locations.project(step.role));
        else if(step.kind!=="session")row.append(pathField("工作目录",step.role,control(step,"cwd","此设备上的绝对路径")));
        body.append(row);
        const scriptMode = Object.hasOwn(step, "script");
        if(scriptMode && ["job","remote"].includes(step.kind)){
          const source=step.workspace || locations.first("workspace");
          body.append(locations.picker("脚本所在项目",source,async key=>{
            if(step.script && !await handlers.confirm("更换脚本项目？请重新选择该项目中的脚本。"))return false;
            if(!form.isConnected)return false;
            step.workspace=key;step.script="";dirty=true;render("script");return true;
          },["workspace"]),locations.project(source));
        }
        const entry = control(step, scriptMode ? "script" : "action",
          scriptMode ? "scripts/build.sh" : step.kind === "session" ? "输入一行命令" : step.command_mode === "checked" ? "每行一条命令，失败时停止" : "输入或粘贴 Shell 命令", !scriptMode && step.kind !== "session");
        entry.setAttribute("aria-label", scriptMode ? "项目脚本的相对路径" : "命令");
        body.append(field(scriptMode ? "项目脚本" : "命令", entry));
        if (scriptMode && typeof window.showDirectoryPicker === "function") body.append(projectPicker(entry));
        if (scriptMode && doc.requires.length) {
          const choices = el("datalist"); choices.id = "wf-known-script-" + step.id;
          for (const path of doc.requires) {const option = el("option"); option.value = path; choices.append(option);}
          entry.setAttribute("list", choices.id); body.append(choices);
        }
        if (step.kind === "session") body.append(field("等到设备输出", control(step, "expect", "例如：Ready")));
        const versioned=step.capture_version || step.verify_version_from;
        if (!scriptMode && step.kind!=="session" && !versioned) {
          const received=previousFiles(step,step.role);
          if(received.length){
            const ref=el("div",null,"actions wf-artifact-actions");
            ref.setAttribute("aria-label","插入文件参数");
            ref.setAttribute("role","group");
            for (const [value,label] of refChoices(received)) ref.append(button("插入"+label,()=>{
              const start=entry.selectionStart,end=entry.selectionEnd;
              const pad=start && !/\s/.test(entry.value[start-1])?" ":"";
              const tail=end<entry.value.length&&!/\s/.test(entry.value[end])?" ":"";
              entry.setRangeText(pad+value+tail,start,end,"end");entry.dispatchEvent(new Event("input"));entry.focus();
            }));
            body.append(ref);
          }
        }
        if(step.kind!=="session"){
          const optional=[];
          if(["local","remote"].includes(step.kind) && !scriptMode && !versioned){
            const args=el("div");
            ui.addArgument(step,args,()=>{doc.version=2;dirty=true;});
            optional.push(args);
          }
          if(step.kind==="local")optional.push(pathField("工作目录",step.role,control(step,"cwd","相对项目的目录或本机绝对路径")));
          const limit=control(step,"timeout","沿用默认值");limit.type="number";limit.min=1;limit.max=86400;
          limit.addEventListener("input",()=>{if(limit.value)step.timeout=Number(limit.value);else delete step.timeout;});
          body.append(ui.details("更多命令设置",...optional,field("最长等待（秒）",limit),locations.name(step.role)));
          if(step.kind!=="job" && !scriptMode)body.append(ui.versionField(doc,step,doc.steps.slice(0,doc.steps.indexOf(step)),handlers.error,()=>{
            dirty=true;render("verify_version_from");
          }));
          if (step.kind !== "job" && !versioned) {
            const key=step.artifact?"artifact":"produces";
            body.append(pathField("本步生成的文件（可选）",step.role,control(step,key,key==="artifact"?"项目内的文件":"例如 /opt/ctp-*.tar.gz")));
          }
        } else if (step.timeout) {
          const limit=control(step,"timeout","沿用默认值");limit.type="number";limit.min=1;limit.max=60;
          limit.addEventListener("input",()=>{if(limit.value)step.timeout=Number(limit.value);else delete step.timeout;});
          body.append(field("最长等待（秒）",limit));
        }
        const extras = el("div", null, "wf-checklist-extras");
        if (step.kind !== "session" && !versioned) {
          extras.append(button(scriptMode ? "改为填写命令" : "用项目脚本", () => setScript(step, !scriptMode), "quiet"));
        }
        if (!scriptMode && !versioned && (step.kind === "session" || step.kind === "remote")) {
          const waiting = step.kind === "session";
          extras.append(button(waiting ? "取消等待输出" : "等待指定输出", () => {
            if (!waiting && (step.produces||step.artifact)) {handlers.error("这一步需要生成文件，请先清空输出文件。");return;}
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
              previous.timeout=step.timeout;delete step.timeout;
              alternates.set(step.id,previous);delete step.command_mode;
            }
            if(waiting && previous.timeout)step.timeout=previous.timeout;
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
      ui.addExtensionButtons(doc,add,action=>addStep("extension",action),add.querySelector(".wf-advanced-editor"));
      list.replaceChildren(); list.hidden = !doc.steps.length;
      inspector.replaceChildren();
      for (const [i, step] of doc.steps.entries()) {
        const row = el("li", null, "wf-checklist-row");
        row.dataset.wfRow = step.id; const open = opened === step.id;
        const toggle = button("", () => {
          opened = step.id;
          render(step.kind === "transfer" ? "source" : step.kind==="test" ? "test" : Object.hasOwn(step, "script") ? "script" : "action");
        }, "wf-checklist-toggle");
        toggle.dataset.wfStep = step.id; toggle.setAttribute("aria-pressed", String(open));
        const caption = el("span", null, "wf-editor-step-caption");
        const place = locations.summary(step.role);
        const environment = step.kind === "transfer" ? locations.summary(step.from_role||step.workspace)+" → "+place : place;
        caption.append(el("strong", ui.readable(doc,step.label), "wf-editor-step-title"));
        if (step.role) caption.append(el("small", environment, "wf-checklist-place"));
        toggle.append(el("span", String(i+1), "wf-checklist-number"), caption, el("span", quickTitle(step), "wf-checklist-kind"));
        const head = el("div", null, "wf-checklist-head");
        head.append(toggle); row.append(head); row.classList.toggle("is-open", open);
        if (open) inspector.append(el("h3", "配置第 " + (i+1) + " 步"), editStep(step), tools(step, i));
        list.append(row);
      }
      if (!inspector.children.length) inspector.append(el("p", doc.steps.length ? "选择一步查看配置。" : "添加第一步，填写执行内容。", "muted"));
      edits.feedback();
      if (focusKey) inspector.querySelector('[data-wf-field="' + focusKey + '"]')?.focus();
    }

    function showIssue(issue, message) {
      if (!doc.steps.some(step => step.id === issue.step_id)) return;
      opened=issue.step_id; render();
      const entry=[...inspector.querySelectorAll("[data-wf-field]")].find(c=>c.dataset.wfField===issue.field);
      if(entry)ui.focusField(entry,message,issue.line_number);
      else{
        if(message)handlers.error(message);
        list.querySelector(".is-open [data-wf-step]")?.focus();
      }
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
        if(step.from_role)usedRoles.add(step.from_role);
        if (step.workspace) usedRoles.add(step.workspace);
        if (["job","remote"].includes(step.kind) && step.script && !step.workspace) {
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
      if (!title.value.trim()) {
        const message = "请填写工作流名称。";
        handlers.error(message); ui.focusField(title,message); return;
      }
      if (!doc.steps.length) { handlers.error("先选一个操作添加到清单。"); add.firstChild.focus(); return; }
      const missing = ui.extensionIssue(doc);
      if (missing) { showIssue(missing, missing.message); return; }
      for (const [i, s] of doc.steps.entries()) {
        const required = s.kind === "transfer" ? ["source",s.from_role?"destination_dir":"destination"] : Object.hasOwn(s,"script") ? ["script"] :
          s.kind === "session" ? ["action","expect"] : s.kind==="test" ? ["test"] : noteKinds.has(s.kind) || s.kind === "extension" ? [] : ["action"];
        const key = required.find(k => !s[k]?.trim());
        if (key) {
          const labels = {source:"源文件",destination_dir:"接收目录",destination:"设备上的目标文件",script:"项目脚本的路径",action:"命令",expect:"等待的输出",test:"交互测试"};
          const message="请填写第 " + (i+1) + " 步的" + labels[key] + "。";
          handlers.error(message);showIssue({step_id:s.id,field:key},message); return;
        }
        if (s.kind==="transfer" && s.from_role) {
          const upstream = doc.steps.find(p => ui.outputReference(p)===s.source);
          if (upstream && !fileOutput(upstream)) {
            opened=s.id;render();
            const message="请填写第 "+(doc.steps.indexOf(upstream)+1)+" 步生成的文件。";
            handlers.error(message);ui.focusField(inspector.querySelector("[data-wf-inline-produces]"),message);return;
          }
          if (!upstream && /[*?]/.test(s.source)) {
            const message="已有文件需要确切路径。要按文件名匹配本次产物，请选择生成它的命令步骤。";
            handlers.error(message);showIssue({step_id:s.id,field:"source"},message);return;
          }
        }
      }
      busy = true; form.inert = true; submit.setAttribute("aria-busy","true");
      let problem;
      try { const saved=currentDefinition();problem=await handlers.save(saved,locations.binding(saved)); }
      finally { busy = false; form.inert = false; submit.removeAttribute("aria-busy"); }
      if (problem?.details?.step_id) showIssue(problem.details, problem.message);
    });
    if(handlers.initialIssue?.step_id===opened && opened)showIssue(handlers.initialIssue,handlers.initialIssue.message);
    else{
      render();
      if (handlers.initialStepId) (inspector.querySelector("[data-wf-field]") || title).focus();
      else title.focus();
    }
    return {dirty: () => dirty || Boolean(full?.dirty()),showIssue:(issue,message) =>
      full ? full.showIssue(issue,message) : showIssue(issue,message)};
  }

  ui.editor = editor;
})();
