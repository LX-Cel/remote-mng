"use strict";

// Templates build ordinary definitions. Saving and preflight use the same path as the full editor.
(() => {
  const ui = window.rmgWorkflowEditor;
  const {el, button, field, input, select, outputReference, focusField} = ui;
  const local = "@local"; // Outside the set of legal device names.

  ui.workflowTemplates = [
    {key:"command", label:"常用命令", description:"在设备或本机项目中运行"},
    {key:"build", label:"远程编译", description:"编译并找出本次生成的包"},
    {key:"transfer", label:"传输文件", description:"在本机与设备之间或设备间传输"},
    {key:"deploy", label:"部署已有包", description:"传包、解压或直接安装"},
    {key:"build-deploy", label:"编译并部署", description:"传输本次产物，可核验版本和测试"},
    {key:"job", label:"后台作业", description:"在设备上运行后台任务"},
    {key:"test", label:"交互测试", description:"使用设备已有的测试和参数"},
  ];

  ui.templateEditor = function templateEditor(host, key, handlers) {
    const builds = key === "build" || key === "build-deploy";
    const deploys = key === "deploy" || key === "build-deploy";
    const ships = key === "transfer" || deploys;
    const {system} = handlers.places;
    let targets = handlers.places.targets;
    const form = el("form", null, "wf-template");
    form.dataset.wfTemplate = key;
    form.autocomplete = "off";
    const controls = new Map();
    const value = id => controls.get(id).value.trim();
    const checked = id => controls.get(id)?.checked;
    let dirty = false, busy = false;
    const mark = () => { dirty = true; };
    form.addEventListener("input",event=>{if(!handlers.template.contains(event.target))mark();});
    form.addEventListener("change",event=>{if(!handlers.template.contains(event.target))mark();});
    host.append(form);

    function section(title) {
      const block = el("fieldset", null, "wf-template-block");
      block.append(el("legend", title));
      form.append(block);
      return block;
    }
    function row(parent) {
      const group = el("div", null, "wf-template-row");
      parent.append(group);
      return group;
    }
    function entry(parent, id, label, control, required = true) {
      control.dataset.wfTemplateField = id;
      control.required = required;
      controls.set(id, control);
      parent.append(field(label, control));
      return control;
    }
    function text(parent, id, label, example, required = true, multiline = false) {
      const control = input("", example, multiline);
      control.maxLength = multiline ? 9600 : 4096;
      control.spellcheck = false;
      return entry(parent, id, label, control, required);
    }
    function toggle(parent, id, label, initial) {
      const item = el("input"), caption = el("label", null, "wf-check");
      item.type = "checkbox";
      item.checked = initial;
      item.dataset.wfTemplateField = id;
      controls.set(id, item);
      caption.append(item, el("span", label));
      parent.append(caption);
      return item;
    }
    function visibleWhen(control, element, predicate) {
      const update = () => {
        const wasHidden = element.hidden;
        element.hidden = !predicate();
        if (element.tagName === "FIELDSET") element.disabled = element.hidden;
        else element.querySelectorAll("input,select,textarea").forEach(c => { c.disabled = element.hidden; });
        if (wasHidden && !element.hidden) window.rmgMotion?.reveal(element,"surface");
      };
      control.addEventListener("change", update);
      update();
    }
    const pickers = [];
    function updateDevices(picker, devices) {
      const name = picker.value;
      const generation = picker.selectedOptions[0]?.dataset.generation;
      for (const option of picker.querySelectorAll("option[data-generation]")) option.remove();
      for (const target of devices) {
        const option = el("option", [target.display_name||target.name, target.config?.host].filter(Boolean).join(" · "));
        option.value = target.name;
        option.dataset.generation = target.target_generation || "";
        picker.append(option);
      }
      // A reused alias can identify a different device. Never bind it silently.
      picker.value = name;
      if (!name || name === local || (generation && picker.selectedOptions[0]?.dataset.generation === generation)) return true;
      picker.value = "";
      return false;
    }
    function location(parent, id, label, allowLocal = false, initial = "") {
      const options = [["", allowLocal ? "请选择本机或设备" : "请选择设备"]];
      if (allowLocal) options.push([local, "本机项目" + (system ? " · " + system : "")]);
      const picker = entry(parent, id, label, select(options, initial));
      const required = {
        target:key === "job" ? ["job"] : ["exec"],
        dev:["exec","download"], origin:["download"], dest:deploys ? ["upload","exec"] : ["upload"],
      }[id];
      const candidates = ui.workflowDevices(targets, required);
      updateDevices(picker, candidates);
      if (!candidates.length && targets.length) {
        picker.options[0].textContent = allowLocal ? "暂无可用设备，可选择本机项目" : "暂无可用于此步骤的设备";
      }
      // Only suggest a device when first composing a task. Never rebind on refresh.
      if (!initial && (!allowLocal || key === "command") && candidates.length === 1)
        picker.value = candidates[0].name;
      if (!initial && key === "command" && !targets.length && !handlers.places.unavailable) picker.value = local;
      pickers.push({picker, required});
      if (allowLocal) {
        const root = text(parent, id+"Root", "本机项目目录", system?.includes("Windows") ? "D:\\projects\\app" : "/home/me/app");
        visibleWhen(picker, root.parentElement, () => picker.value === local);
      }
      return picker;
    }

    const header = row(form);
    header.append(handlers.template);
    const simple = key==="command" || key==="job";
    const title = text(header, "name", "任务名称（可选）", simple?"根据命令自动命名":"根据步骤自动命名",false);
    title.maxLength = 100;
    const devices = el("div", null, "actions");
    const status = el("span", targets.length ? "" : "尚未配置设备。", "muted");
    status.setAttribute("role", "status");
    const configure = button("去设备页", () =>
      document.dispatchEvent(new CustomEvent("rmg:navigate", {detail:"devices"})));
    configure.hidden = Boolean(targets.length);
    const refresh = button("重新读取设备", reloadDevices);
    async function reloadDevices() {
      if (busy) return;
      busy = refresh.disabled = true;
      refresh.setAttribute("aria-busy","true");
      status.textContent = "正在读取设备…";
      try {
        const admin = await window.rmgDashboard.api("admin");
        if (!form.isConnected) return;
        targets = admin.targets;
        configure.hidden = Boolean(targets.length);
        const kept = pickers.map(({picker, required}) => updateDevices(picker, ui.workflowDevices(targets, required)));
        if (readTests) kept.push(await readTests());
        status.textContent = !targets.length ? "尚未配置设备。" : kept.includes(false)
          ? "设备身份或可用测试已变化，请重新选择。" : "";
        devices.hidden=!status.textContent;
        refresh.hidden=true;
      } catch (error) {
        if (form.isConnected) {
          status.textContent = "读取设备失败。" + error.message;
          devices.hidden=refresh.hidden=false;
        }
      } finally { busy = refresh.disabled = false; refresh.removeAttribute("aria-busy"); }
    }
    refresh.hidden=!handlers.places.unavailable;
    devices.hidden=Boolean(targets.length)&&refresh.hidden;
    devices.append(refresh, configure, status);
    form.append(devices);
    const commandSpec = {};
    if (simple) {
      const command = section("执行位置与内容");
      const where = row(command);
      location(where, "target", "在哪里运行", key==="command");
      const action=text(command, "action", "命令", key==="job"?"后台运行的命令":"每行一条命令，失败时停止", true, true);
      const settings=el("div",null,"wf-command-options");
      const toggle=el("button",key==="job"?"工作目录":"工作目录和参数","quiet link wf-command-toggle");
      toggle.type="button";
      window.rmgDetailViews.disclosure(toggle,settings);
      text(settings, "cwd", "工作目录（可选）", "留空使用默认目录", false);
      if(key==="command")ui.addArgument(commandSpec, settings, mark);
      command.append(toggle,settings);
      const suggest=()=>{
        const word=value("action").split(/\s+/,1)[0];
        title.placeholder=/^[a-zA-Z][\w.-]{0,39}$/.test(word)?word:key==="job"?"后台作业":"常用命令";
      };
      action.addEventListener("input",suggest);
    }
    if (builds) {
      const build = section("编译");
      const where = row(build);
      location(where, "dev", "开发机");
      text(where, "buildDir", "编译目录", "/work/app");
      text(build, "buildCmd", "编译命令", "./build.sh", true, true);
      const output = row(build);
      const file = text(output, "output", "本次产物路径", "/opt/app-*.tar.gz");
      const relative = toggle(output, "relativeOutput", "相对编译目录", false);
      relative.addEventListener("change", () => {
        file.placeholder = relative.checked ? "out/app-*.tar.gz" : "/opt/app-*.tar.gz";
        file.dispatchEvent(new Event("input"));
      });
    }
    if (ships) {
      const ship = section(builds ? "传输本次编译的包" : "传输文件");
      if (!builds) {
        location(row(ship), "origin", "从哪里取", true, local);
        text(ship, "file", deploys ? "已有包路径" : "源文件路径", "填写完整文件名，如 /opt/app.tar.gz");
      }
      const dest = row(ship);
      location(dest, "dest", deploys ? "部署设备" : "传到哪里", !deploys);
      text(dest, "receive", "接收目录", "/data/incoming");
    }

    if (deploys) {
      const deploy = section("部署");
      const unpack = toggle(deploy, "unpack", "先解压收到的包", true);
      const pathNote = el("p", null, "wf-template-path-note");
      pathNote.id = "wf-template-package-path";
      deploy.append(pathNote);
      const unpackSettings = el("fieldset", null, "wf-template-options");
      deploy.append(unpackSettings);
      const unpackLine = row(unpackSettings);
      const prefix = text(unpackLine, "unpackCmd", "解压命令", "tar -xf");
      prefix.value = "tar -xf";
      function packageToken(control) {
        const tag = el("span", "＋ 本次收到的包", "wf-template-file");
        tag.id = "wf-file-for-" + control.dataset.wfTemplateField;
        control.setAttribute("aria-describedby", tag.id + " " + pathNote.id);
        return tag;
      }
      unpackLine.append(packageToken(prefix));
      const same = toggle(unpackSettings, "sameDir", "在接收目录解压", true);
      const unpackDir = text(unpackSettings, "unpackDir", "独立解压目录", "/data/work");
      visibleWhen(same, unpackDir.parentElement, () => !same.checked);
      visibleWhen(unpack, unpackSettings, () => unpack.checked);

      const relative = toggle(deploy, "relativeLoad", "加载目录随解压目录变化", true);
      const loadLine = row(deploy);
      const loadDir = text(loadLine, "loadDir", "加载子目录（可选）", "例如 app，留空使用解压目录", false);
      const loadCmd = text(loadLine, "loadCmd", "加载命令", "./load.sh");
      const packageArg = packageToken(loadCmd);
      loadLine.append(packageArg);
      function deployMode() {
        pathNote.textContent = (unpack.checked ? "解压" : "安装") +
          "命令使用文件通道返回的实际包路径。更改工作目录不会转换包路径。若 Shell 中的路径不同，请勿直接运行，先用「编辑完整步骤」指定 Shell 中的实际包路径。";
        const base = unpack.checked ? "解压目录" : "接收目录";
        const operation = unpack.checked ? "加载" : "安装";
        relative.nextElementSibling.textContent = operation + "目录随" + base + "变化";
        loadDir.parentElement.firstChild.textContent = operation + (relative.checked ? "子目录（可选）" : "目录");
        loadDir.placeholder = relative.checked ? "例如 app，留空使用" + base : "/srv/app";
        loadDir.required = !relative.checked;
        loadDir.dispatchEvent(new Event("input"));
        loadCmd.parentElement.firstChild.textContent = unpack.checked ? "加载命令" : "安装命令";
        loadCmd.placeholder = unpack.checked ? "./load.sh" : "./install.sh";
        packageArg.hidden = unpack.checked;
        if (unpack.checked) loadCmd.removeAttribute("aria-describedby");
        else loadCmd.setAttribute("aria-describedby", packageArg.id + " " + pathNote.id);
      }
      unpack.addEventListener("change", deployMode);
      relative.addEventListener("change", deployMode);
      deployMode();

      const verify = toggle(deploy, "verify", "核对运行版本与安装包版本", false);
      const version = el("fieldset", null, "wf-template-options");
      deploy.append(version);
      const commands = row(version);
      text(commands, "expected", builds ? "开发机读取构建版本" : "来源环境读取包版本", "只输出本次构建 ID");
      text(commands, "actual", "部署设备读取运行版本", "从运行中的服务读取版本");
      visibleWhen(verify, version, () => verify.checked);
    }

    let test = {}, readTests;
    if (deploys || key === "test") {
      const block = section("交互测试");
      const enabled = deploys && toggle(block, "test", "部署成功后执行测试", false);
      const fields = el("fieldset", null, "wf-template-options");
      block.append(fields);
      const picker = entry(fields, "board", "测试设备", select([["","请选择测试设备"]], ""));
      const params = el("div", null, "wf-template-tests"), hint = el("small", "", "muted");
      hint.setAttribute("role", "status");
      fields.append(hint, params);
      function showTests(keep, initial = false) {
        if (!keep) test = {};
        params.replaceChildren();
        if (picker.value) params.append(ui.testFields(test, picker.value, mark, initial));
      }
      picker.addEventListener("change", () => showTests(false));
      let reading = 0;
      readTests = async () => {
        if (enabled && !enabled.checked && !reading) return true;
        const current = ++reading;
        picker.disabled = true;
        hint.hidden = false;
        hint.textContent = "正在读取测试设备…";
        try {
          const catalog = await window.rmgDashboard.api("testing/catalog");
          if (!form.isConnected || current !== reading) return;
          const tests = catalog.tests.filter(ui.usableTest);
          const allowed = new Set(tests.flatMap(t => t.runnable_targets ?? t.allowed_targets));
          const devices = catalog.devices.filter(d => d.enabled !== false && allowed.has(d.target));
          const kept = updateDevices(picker, targets.filter(t => devices.some(d => d.target === t.name))) &&
            (!test.test || tests.some(t => t.name === test.test && (t.runnable_targets ?? t.allowed_targets).includes(picker.value)));
          picker.setCustomValidity("");
          const only = picker.options[1];
          if (current === 1 && picker.options.length === 2 && only.dataset.generation)
            picker.value = only.value;
          showTests(kept, current === 1);
          hint.textContent = picker.options.length > 1 ? "" : "暂无可用测试。请检查设备和测试定义。";
          hint.hidden = !hint.textContent;
          return kept;
        } catch {
          if (current === reading) {
            picker.setCustomValidity("请重新读取测试目录。");
            hint.replaceChildren(el("span", "测试目录读取失败。"), button("重试", readTests));
          }
        } finally { if (current === reading) picker.disabled = false; }
      };
      if (enabled) {
        visibleWhen(enabled, fields, () => enabled.checked);
        enabled.addEventListener("change", readTests, {once:true});
      } else void readTests();
    }

    function checkFields() {
      if (!form.reportValidity()) return false;
      for (const control of form.querySelectorAll("[required]:enabled")) {
        if (!control.value.trim()) {
          focusField(control, "请填写此项。");
          return false;
        }
      }
      if (checked("test") || key === "test") {
        if (controls.get("board").disabled) {
          handlers.error("正在读取测试目录，请稍后再试。");
          return false;
        }
        if (!test.test || !value("board")) {
          focusField(controls.get("board"), "请选择已配置的设备和测试。");
          return false;
        }
      }
      if (ships && !builds && /[*?]/.test(value("file"))) {
        focusField(controls.get("file"), "请选择一个已有文件，路径中不能包含 * 或 ?。");
        return false;
      }
      for (const [id, linked] of [["output", checked("relativeOutput")], ["loadDir", checked("relativeLoad")]]) {
        if (!linked || !value(id)) continue;
        if (/[\\:]/.test(value(id)) || value(id).split("/").some(part => ["", ".", ".."].includes(part))) {
          focusField(controls.get(id), "请填写相对路径，如 app 或 out/app.tar.gz。");
          return false;
        }
      }
      return true;
    }

    function buildDefinition() {
      const doc = {...ui.blank(), version:2, name:value("name") || (simple ? title.placeholder : ui.workflowTemplates.find(t=>t.key===key).label)};
      const locations = {bindings:{}, expected_target_generations:{}};
      const links = [];
      function bind(role, label) {
        const selection = value(role);
        const workspace = selection === local;
        doc.roles.push({key:role, kind:workspace ? "workspace" : "device", label});
        locations.bindings[role] = workspace ? value(role+"Root") : selection;
        if (!workspace) {
          const device = targets.find(t => t.name === selection);
          locations.expected_target_generations[role] = device.target_generation;
        }
      }
      function add(id, label, role, kind, options) {
        const needs = doc.steps.length ? [doc.steps.at(-1).id] : [];
        const step = {id, label, role, kind, needs, when:"success", ...options};
        doc.steps.push(step);
        return step;
      }
      function command(id, label, role, action, cwd, options = {}) {
        const kind = value(role) === local ? "local" : "remote";
        return add(id, label, role, kind, {action, timeout:3600, ...(cwd ? {cwd} : {}),
          ...(action.includes("\n") ? {command_mode:"checked"} : {}), ...options});
      }
      function linked(base, path, target, suffix = "") {
        links.push({source:base, target, suffix});
        return suffix ? path.replace(/\/+$/, "") + "/" + suffix : path;
      }

      if (key === "job") {
        bind("target", "执行环境");
        add("run","后台作业","target","job",{action:value("action"),...(value("cwd")?{cwd:value("cwd")}:{})});
      } else if (key === "command") {
        bind("target", "执行环境");
        command("run", "运行命令", "target", value("action"), value("cwd"), commandSpec);
      }
      if (builds) {
        bind("dev", "开发机");
        const dir = value("buildDir");
        const produces = checked("relativeOutput") ? linked("build.cwd", dir, "build.produces", value("output")) : value("output");
        command("build", "编译", "dev", value("buildCmd"), dir, {produces});
      }
      if (ships) {
        const origin = builds ? "dev" : "origin";
        if (!builds) bind(origin, "文件来源");
        bind("dest", deploys ? "部署设备" : "接收环境");
        const source = builds ? outputReference(doc.steps[0]) : value("file");
        if (checked("verify")) {
          const cwd = builds ? linked("build.cwd", value("buildDir"), "expected.cwd") : "";
          command("expected", "读取包版本", origin, value("expected"), cwd, {capture_version:true});
        }
        const ship = add("ship", "传输文件", "dest", "transfer",
          {source, from_role:origin, destination_dir:value("receive")});
        if (deploys) {
          const unpack = checked("unpack");
          const separate = unpack && !checked("sameDir");
          const base = separate ? "unpack.cwd" : "ship.destination_dir";
          const dir = separate ? value("unpackDir") : value("receive");
          const packageArg = " " + outputReference(ship);
          if (unpack) {
            const cwd = separate ? dir : linked(base, dir, "unpack.cwd");
            command("unpack", "解压收到的包", "dest", value("unpackCmd") + packageArg, cwd);
          }
          const suffix = value("loadDir");
          const cwd = checked("relativeLoad") ? linked(base, dir, "load.cwd", suffix) : suffix;
          command("load", unpack ? "加载" : "安装收到的包", "dest", value("loadCmd") + (unpack ? "" : packageArg), cwd);
          if (checked("verify")) {
            const actual = checked("relativeLoad") ? linked(base, dir, "actual.cwd", suffix) : linked("load.cwd", cwd, "actual.cwd");
            command("actual", "核验运行版本", "dest", value("actual"), actual, {verify_version_from:"expected"});
          }
        }
      }
      if (key === "test" || checked("test")) {
        bind("board", "测试设备");
        add("test", "交互测试", "board", "test", test);
      }
      if (links.length) doc.path_links = links;
      return {doc, locations};
    }

    function showIssue(issue, message) {
      const byStep = {
        run:{action:"action", cwd:"cwd"}, build:{action:"buildCmd", cwd:"buildDir", produces:"output"},
        expected:{action:"expected"}, ship:{source:"file", destination_dir:"receive"},
        unpack:{action:"unpackCmd", cwd:checked("sameDir") ? "receive" : "unpackDir"},
        load:{action:"loadCmd", cwd:"loadDir"}, actual:{action:"actual"}, test:{test:"board"},
      };
      const control = controls.get(byStep[issue.step_id]?.[issue.field]);
      if (control) focusField(control, message, issue.line_number);
    }

    const actions = el("div", null, "wf-template-actions");
    const save = el("button", "保存任务", "primary");
    save.type = "submit";
    save.setAttribute("aria-keyshortcuts","Control+Enter Meta+Enter");
    function openSteps() {
      if (busy || !checkFields()) return;
      const {doc, locations} = buildDefinition();
      return handlers.advanced(doc, locations);
    }
    // For a command the existing task-type picker can carry the draft
    // straight into the full editor without a second entry or a discard.
    function expand() {
      if (!simple || !value("action")) return false;
      void openSteps();
      return true;
    }
    if (!simple) actions.append(button("编辑完整步骤", openSteps));
    actions.append(save);
    form.append(actions);
    form.addEventListener("keydown", event => {
      if (event.key !== "Enter" || !(event.metaKey || event.ctrlKey) || event.isComposing) return;
      event.preventDefault();
      if (!busy && !event.repeat) form.requestSubmit(save);
    });
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (busy || !checkFields()) return;
      const {doc, locations} = buildDefinition();
      busy = true;
      form.inert = true;
      event.submitter?.setAttribute("aria-busy","true");
      let problem;
      if (!value("name")) delete doc.name;
      try { problem = await handlers.save(doc, locations, true); }
      finally { busy = false; form.inert = false; event.submitter?.removeAttribute("aria-busy"); }
      if (problem?.details?.step_id) showIssue(problem.details, problem.message);
    });
    (simple?controls.get("action"):title).focus();
    return {dirty:() => dirty, expand, showIssue, refreshDevices:reloadDevices};
  };
})();
