"use strict";

// Local execution profiles are distinct from installing a Skill into an external client.
(() => {
  const dashboard = window.rmgDashboard;
  const $ = id => document.getElementById(id);
  if (!dashboard?.hasToken() || !document.querySelector?.("#agent-cli") || document.querySelector('meta[name="rmg-console-scope"]')) return;

  function el(tag, value = null, cls = "") {
    const item = document.createElement(tag);
    if (value != null) item.textContent = value;
    if (cls) item.className = cls;
    return item;
  }
  function button(label, handler, cls = "quiet", id = "") {
    const b = el("button", label, cls);
    b.type = "button";
    if (id) b.id = id;
    b.addEventListener("click", handler);
    return b;
  }
  function field(label, item) {
    const root = el("label", label, "ac-field");
    root.append(item);
    return root;
  }
  function select(options, value) {
    const control = el("select");
    for (const [id, label] of options) control.add(new Option(label, id));
    if (value) control.value = value;
    return control;
  }
  function disclosure(title, content, id = "") {
    const root = el("div", null, "ac-disclosure");
    const toggle = button(title, () => {
      content.hidden = !content.hidden;
      toggle.setAttribute("aria-expanded", String(!content.hidden));
    }, "quiet ac-link ac-toggle", id);
    toggle.setAttribute("aria-expanded", "false");
    content.hidden = true;
    root.append(toggle, content);
    return root;
  }
  function say(element, text, kind = "") {
    element.hidden = !text;
    element.textContent = text || "";
    element.dataset.tone = kind;
  }
  function modal(id, label) {
    const dialog = el("dialog", null, "ac-dialog");
    dialog.id = id;
    dialog.setAttribute("aria-labelledby", id + "-title");
    dialog.dataset.sensitive = "";
    const header = el("header"), title = el("h2", label);
    title.id = id + "-title";
    title.tabIndex = -1;
    const close = button("关闭", dismiss);
    header.append(title, close);
    const body = el("div", null, "ac-content"), footer = el("footer");
    const note = el("p", null, "ac-feedback");
    note.hidden = true;
    note.setAttribute("role", "status");
    async function dismiss() {
      if (dialog.dataset.dirty && !await dashboard.confirm("关闭后尚未保存的 Agent 配置将丢失。", {
        title:"放弃修改？", acceptLabel:"放弃修改", cancelLabel:"继续填写"})) return;
      dialog.close();
    }
    dialog.addEventListener("cancel", event => { event.preventDefault(); dismiss(); });
    dashboard.onBackdropClick(dialog, dismiss);
    dialog.addEventListener("close", () => dialog.remove(), {once:true});
    dialog.append(header, body, note, footer);
    document.body.append(dialog);
    dialog.showModal();
    title.focus();
    return {dialog, title, close, body, footer, note};
  }
  const modeNames = {batch:"直接调用", interactive:"交互终端"};
  const post = (route, body) => dashboard.api(route, "POST", body);
  const fetchProfiles = () => dashboard.api("agent-cli");

  async function editor(profile, onSaved) {
    const {dialog, body, note, footer} = modal("agent-cli-editor", profile ? "编辑本机 Agent" : "添加本机 Agent");
    function input(id, value, placeholder = "") {
      const item = el("input");
      item.id = "agent-cli-" + id;
      item.value = value;
      item.autocomplete = "off";
      item.spellcheck = false;
      item.placeholder = placeholder;
      return item;
    }
    const command = input("command", profile?.command || "", "例如 codeagent");
    command.required = true;
    const name = input("name", profile?.name || "", "默认使用程序名");
    name.maxLength = 60;
    const base = el("div", null, "ac-stack");
    base.append(field("启动命令", command), el("p", "填写程序和通用参数。请勿输入密钥或登录口令。", "ac-hint"), field("显示名称（可选）", name));
    const inspected = el("div", null, "ac-stack"), path = el("div", null, "ac-box");
    inspected.hidden = true;
    const program = el("code"), env = el("strong");
    path.append(env, program);
    const mode = select(Object.entries(modeNames), profile?.mode || "batch");
    mode.id = "agent-cli-mode";
    const modeHint = el("p", null, "ac-hint");
    const modeArgs = {
      batch:profile?.batch_args ?? (profile?.mode === "batch" ? profile.args : "") ?? "",
      interactive:profile?.interactive_args ?? (profile?.mode === "interactive" ? profile.args : "") ?? ""
    };
    const args = input("args", "", "例如 --prompt {prompt}");
    const argLabel = field("专用参数（可选）", args);
    const argsHint = el("p", null, "ac-hint");
    const retained = el("p", null, "ac-hint"), exposure = el("p", null, "ac-caution");
    const output = select([["auto","自动识别"], ["json","JSON"], ["text","纯文本"]], profile?.output);
    output.id = "agent-cli-output";
    const formatLabel = field("返回格式", output);
    const timeout = input("timeout", profile?.timeout || 300);
    timeout.type = "number"; timeout.required = true; timeout.min = 5; timeout.max = 3600;
    const vars = input("vars", (profile?.env_names || []).join(", "), "用逗号分隔，只填名称");
    const advanced = el("div", null, "ac-stack");
    advanced.append(argLabel, argsHint, formatLabel, field("超时（秒）", timeout), field("额外传递的环境变量名", vars));
    const extra = disclosure("高级设置", advanced, "agent-cli-more");
    function updateArgs() {
      modeArgs[mode.value] = args.value;
      const other = mode.value === "batch" ? "interactive" : "batch";
      say(retained, modeArgs[other] ? "已保留「" + modeNames[other] + "」参数，切换后可编辑。" : "");
      say(exposure, modeArgs.batch.includes("{prompt}") ?
        "直接调用会把需求和所选资料放进命令行参数，同一主机上的其他进程可能看见。程序支持时建议改用标准输入。" : "");
      args.setCustomValidity(mode.value === "interactive" && args.value.includes("{prompt}") ?
        "交互终端启动后才发送需求，请移除 {prompt}。" : "");
    }
    args.addEventListener("input", updateArgs);
    function refreshMode() {
      const tty = mode.value === "interactive";
      args.value = modeArgs[mode.value];
      argLabel.firstChild.nodeValue = modeNames[mode.value] + "专用参数（可选）";
      updateArgs();
      formatLabel.hidden = tty;
      args.placeholder = tty ? "例如 --interactive" : "例如 --prompt {prompt}";
      argsHint.textContent = tty ? "只填写启动时需要的额外参数，不填写任务内容。" :
        "用 {prompt} 表示任务内容。省略时通过标准输入发送。";
      modeHint.textContent = tty ? "在独立终端启动，确认就绪后再发送需求。" : "一次调用处理一个任务。只支持对话的程序请选择交互终端。";
    }
    refreshMode();
    mode.addEventListener("change", refreshMode);
    const check = button("核对命令", inspect, "primary", "agent-cli-inspect");
    const probe = button("读取帮助并推荐设置", suggest, "quiet ac-link", "agent-cli-probe");
    const hint = el("p", null, "ac-hint");
    const save = button("信任并保存", saveProfile, "primary", "agent-cli-save");
    const caveat = el("p", "保存后可从控制台以当前用户权限启动此程序。仅信任来源明确的程序。", "ac-caution");
    save.hidden = true;
    inspected.append(path, probe, hint, field("默认调用方式", mode), modeHint, retained, extra);
    body.append(base, inspected);
    const impact = el("div", null, "ac-impact");
    impact.append(exposure, caveat);
    impact.hidden = true;
    footer.append(impact, check, save);
    let fingerprint, defaultName, busy = false;
    command.addEventListener("input", () => {
      fingerprint = null;
      check.hidden = false;
      impact.hidden = save.hidden = inspected.hidden = true;
      say(note);
      say(hint);
    });
    body.addEventListener("input", () => {dialog.dataset.dirty = "true";});
    command.focus();
    command.addEventListener("keydown", event => {
      if (event.key === "Enter" && !event.isComposing && !check.hidden) {event.preventDefault(); inspect();}
    });
    async function guarded(fn) {
      if (busy) return;
      busy = true;
      const controls = [...body.querySelectorAll("input,select,button"), check, save];
      controls.forEach(control => control.disabled = true);
      say(note, "正在核对…");
      try {
        await fn();
      } catch (error) { say(note, error.message, "error"); }
      finally {
        busy = false;
        controls.forEach(control => control.disabled = false);
      }
    }
    async function inspect() {
      if (!command.reportValidity()) return;
      await guarded(async () => {
        const info = await post("agent-cli/inspect", {command:command.value.trim()});
        if (!info.available) throw new Error("当前环境未找到程序。请检查命令，或填写完整路径。");
        fingerprint = info.fingerprint;
        defaultName = info.suggested_name;
        name.placeholder = defaultName;
        env.textContent = info.environment + " · 将使用";
        program.textContent = [info.path, ...info.argv.slice(1)].join(" ");
        check.hidden = true;
        impact.hidden = save.hidden = inspected.hidden = false;
        say(note);
      });
      if (fingerprint && dialog.open) probe.focus();
    }
    async function suggest() {
      if (!await dashboard.confirm("将以当前用户权限运行上方程序并读取 --help。自定义程序可能执行其自身的启动逻辑。", {
        title:"读取程序帮助？", acceptLabel:"运行并读取帮助"
      }) || !dialog.open) return;
      await guarded(async () => {
        const result = await post("agent-cli/probe", {command:command.value.trim(), fingerprint, confirmed:true});
        mode.value = result.mode;
        modeArgs[mode.value] = result.args || "";
        if (mode.value === "batch") output.value = result.output || "auto";
        refreshMode();
        say(hint, (result.hints || []).join(" ") || "已填入推荐设置。请核对调用方式。");
        if (args.value && advanced.hidden) {
          advanced.hidden = false;
          $("agent-cli-more").setAttribute("aria-expanded", "true");
        }
        dialog.dataset.dirty = "true";
        say(note);
      });
    }
    async function saveProfile() {
      if (!timeout.checkValidity() || !args.checkValidity()) {
        if (advanced.hidden) $("agent-cli-more").click();
        if (args.reportValidity()) timeout.reportValidity();
        return;
      }
      await guarded(async () => {
        const {profile:saved} = await post("agent-cli/save", {
          ...(profile ? {id:profile.id} : {}), command:command.value.trim(), fingerprint, confirmed:true,
          name:name.value.trim() || defaultName,
          mode:mode.value, args:args.value, batch_args:modeArgs.batch, interactive_args:modeArgs.interactive,
          output:output.value, timeout:Number(timeout.value),
          env_names:vars.value.split(/[,，\s]+/).filter(Boolean)
        });
        if (!dashboard.hasToken()) return;
        dialog.close();
        onSaved?.(saved);
        refresh("已保存 " + saved.name + "。首次使用前可测试调用。");
      });
    }
  }

  const list = $("agent-cli-list"), feedback = $("agent-cli-feedback");
  let generation = 0;
  function profileRow(item, isDefault) {
    const row = el("div", null, "ac-profile"), info = el("div"), ops = el("div", null, "actions");
    row.dataset.agentProfile = item.id;
    const name = el("strong", item.name);
    info.append(name);
    if (isDefault) info.append(el("span", "默认", "ac-pill"));
    const state = el("p");
    const checked = (item.verified_modes || []).map(mode => modeNames[mode]).join("、");
    if (!item.available) say(state, item.changed ? "程序已变更，请编辑并重新核对" : "当前环境未找到程序");
    else if (checked) say(state, checked + "已验证", "good");
    else say(state, modeNames[item.mode] + " · 待验证");
    info.append(state);
    function add(key, label, fn) {
      const b = button(label, fn);
      b.dataset.agentAction = key;
      b.setAttribute("aria-label", label + " · " + item.name);
      ops.append(b);
    }
    if (item.available) {
      add("test", "测试调用", () => window.rmgAgentRuns.open({intent:"test", profile:item}));
      if (!isDefault) add("default", "设为默认", () => change("default", item));
    }
    if (!item.builtin) {
      add("edit", "编辑", () => editor(item));
      add("remove", "移除", () => change("remove", item));
    }
    row.append(info, ops);
    return row;
  }
  async function change(action, profile) {
    if (action === "remove" && !await dashboard.confirm("将移除本机的「" + profile.name +
        "」调用设置。程序和常用任务会保留，若要再次使用需重新配置。", {title:"移除 Agent 配置？", acceptLabel:"移除配置"})) return;
    try {
      await post("agent-cli/" + action, {id:profile.id});
      refresh(action === "default" ? "已将 " + profile.name + " 设为默认。" : "已移除配置。");
    } catch (error) { say(feedback, error.message, "error"); }
  }
  async function refresh(message = "") {
    if (!dashboard.hasToken() || $("agent-cli").closest("[data-page]").hidden) return;
    const read = ++generation;
    say(feedback, "正在检测本机程序…");
    try {
      const data = await fetchProfiles();
      if (!dashboard.hasToken() || generation !== read) return;
      $("agent-cli-environment").textContent = data.environment;
      list.replaceChildren(...data.profiles.map(p => profileRow(p, p.id === data.default_id)));
      say(feedback, message, "good");
    } catch (error) { if (generation === read) say(feedback, error.message, "error"); }
  }
  $("agent-cli").hidden = false;
  $("agent-cli-refresh").addEventListener("click", () => refresh());
  $("agent-cli-add").addEventListener("click", () => editor());
  $("agent-cli-history").addEventListener("click", () => window.rmgAgentRuns.history());
  document.addEventListener("rmg:view-changed", event => {
    if (event.detail?.view === "settings") refresh();
  });
  document.addEventListener("rmg:console-lock", () => {
    generation++;
    list.replaceChildren();
    say(feedback);
    for (const dialog of document.querySelectorAll("dialog.ac-dialog")) dialog.close();
  });
  document.addEventListener("rmg:check-console-lock", event => {
    if (document.querySelector("dialog.ac-dialog[data-dirty]")) event.detail.dirty = true;
  });
  window.addEventListener("beforeunload", event => {
    if (!dashboard.isLocking?.() && document.querySelector("dialog.ac-dialog[data-dirty]")) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
  window.rmgAgentCLI = {el, field, button, modal, select, disclosure, say, post, fetchProfiles, modeNames, editor, refresh};
})();
