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
    if (handler) b.addEventListener("click", handler);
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
  function disclosure(title, content, id = "", expanded = false) {
    const root = el("div", null, "ac-disclosure");
    const toggle = button(title, null, "quiet ac-link ac-toggle", id);
    window.rmgDetailViews.disclosure(toggle, content, {expanded});
    root.append(toggle, content);
    return root;
  }
  function say(element, text, kind = "") {
    if (element.textContent === (text || "") && element.hidden === !text && element.dataset.tone === kind) return;
    element.hidden = !text;
    element.dataset.tone = kind;
    if (window.rmgMotion) window.rmgMotion.text(element, text || "", {animate:Boolean(text && element.isConnected)});
    else element.textContent = text || "";
  }
  function pending(control, value) {
    control.disabled = value;
    if (value) control.setAttribute("aria-busy", "true");
    else control.removeAttribute("aria-busy");
  }
  function modal(id, label) {
    const origin = document.activeElement;
    const profile = origin?.closest("[data-agent-profile]")?.dataset.agentProfile;
    const action = origin?.dataset.agentAction;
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
      if (!dialog.open || dialog.dataset.saving) return;
      if (dialog.dataset.dirty && !await dashboard.confirm(dialog.dataset.dirty, {
        title:"放弃修改？", acceptLabel:"放弃修改", cancelLabel:"继续填写"})) return;
      dialog.close();
    }
    dialog.addEventListener("cancel", event => { event.preventDefault(); dismiss(); });
    dashboard.onBackdropClick(dialog, dismiss);
    dialog.addEventListener("close", () => {
      dialog.remove();
      // Refreshing a profile can replace the button that opened this dialog.
      if (!profile || !action || origin.isConnected || document.activeElement !== document.body) return;
      const row = [...document.querySelectorAll("[data-agent-profile]")]
        .find(item => item.dataset.agentProfile === profile);
      row?.querySelector('[data-agent-action="' + action + '"]')?.focus({preventScroll:true});
    }, {once:true});
    dialog.append(header, body, note, footer);
    document.body.append(dialog);
    dialog.showModal();
    title.focus();
    return {dialog, title, close, body, footer, note};
  }
  const modeNames = {batch:"直接调用", interactive:"交互终端"};
  const post = (route, body) => dashboard.api(route, "POST", body);
  const fetchProfiles = () => dashboard.api("agent-cli");

  function editor(profile, onSaved, defaultId = "") {
    const {dialog, body, note, footer, close} = modal("agent-cli-editor", profile ? "编辑本机 Agent" : "添加本机 Agent");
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
    const inspected = el("div", null, "ac-box ac-detection");
    inspected.setAttribute("role", "status");
    const program = el("code"), env = el("strong"), resolution = el("p");
    inspected.append(env, program, resolution);
    inspected.id = "agent-cli-detection";
    inspected.tabIndex = -1;
    command.setAttribute("aria-describedby", inspected.id);
    function detecting(label) {
      program.hidden = env.hidden = true;
      say(resolution, label || "输入平时在本机终端使用的启动命令，系统会自动检测。不要填写密钥或口令。");
    }
    detecting();
    function option(id, text) {
      const control = input(id, "");
      control.type = "checkbox";
      const label = el("label", null, "ac-option");
      label.append(control, text);
      return {control, label};
    }
    const preferred = option("default", "用作默认 Agent");
    preferred.label.hidden = Boolean(profile);
    preferred.control.checked = !profile && defaultId === "";
    const shell = option("shell", "加载本机 Shell 配置");
    shell.label.hidden = true;
    const cwd = input("cwd", profile?.cwd || "", "留空使用独立临时目录，或填写绝对路径");
    const mode = select(Object.entries(modeNames), profile?.mode || "interactive");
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
    const probe = button("读取程序帮助并推荐设置", suggest, "quiet ac-link", "agent-cli-probe");
    const hint = el("p", null, "ac-hint");
    const target = el("code", null, "ac-target");
    target.hidden = true;
    const advanced = el("div", null, "ac-stack");
    advanced.append(field("显示名称", name), shell.label, target, field("工作目录", cwd),
      field("默认调用方式", mode), modeHint, argLabel, argsHint, retained, formatLabel,
      field("超时（秒）", timeout), field("额外传递的环境变量名", vars), probe, hint);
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
    const retry = button("重新检测", inspect, "quiet", "agent-cli-inspect");
    retry.hidden = true;
    const save = button("信任并保存", saveProfile, "primary", "agent-cli-save");
    save.disabled = probe.disabled = true;
    const caveat = el("p", "仅信任熟悉的命令。程序会以当前用户权限运行并继承本机运行环境。", "ac-caution");
    body.append(field("启动命令", command), inspected, preferred.label, extra, exposure);
    footer.append(caveat, retry, save);
    let info, busy = false, timer, generation = 0, shellChoice;
    function describe() {
      if (!info) return;
      const useShell = shell.control.checked;
      const allowed = Boolean(info.available || (info.shell_candidate && useShell));
      save.disabled = probe.disabled = !allowed || busy;
      retry.hidden = allowed;
      say(note);
      say(env, [info.environment, info.username, modeNames[mode.value]].filter(Boolean).join(" · "));
      const entry = info.launcher || info.path;
      say(program, entry ? (useShell ? "当前检测到 " : "启动入口 ") + entry : "");
      const real = info.target && info.target !== entry ? "实际文件 " + info.target : "";
      say(target, real);
      if (allowed) say(resolution, useShell ? "保存和启动时会加载 " + info.shell + " 配置。" : "");
      else say(resolution, info.reason || "找不到程序。请核对命令或填写完整路径。", "error");
    }
    shell.control.addEventListener("change", () => {
      shellChoice = shell.control.checked;
      describe();
    });
    mode.addEventListener("change", describe);
    command.addEventListener("input", event => {
      clearTimeout(timer);
      generation++;
      info = null;
      shell.label.hidden = target.hidden = retry.hidden = true;
      save.disabled = probe.disabled = true;
      detecting(command.value.trim() ? "正在检测命令…" : "");
      say(note);
      say(hint);
      if (command.value.trim() && !event.isComposing) timer = setTimeout(inspect, 280);
    });
    function fingerprint() {
      return JSON.stringify([command.value, name.value, cwd.value, mode.value, modeArgs, output.value,
        timeout.value, vars.value, preferred.control.checked, shellChoice ?? (profile?.use_shell ?? true)]);
    }
    const initial = fingerprint();
    function markEdited() {
      if (fingerprint() === initial) delete dialog.dataset.dirty;
      else dialog.dataset.dirty = "关闭后尚未保存的 Agent 配置将丢失。";
    }
    body.addEventListener("input", markEdited);
    body.addEventListener("change", markEdited);
    dialog.addEventListener("close", () => clearTimeout(timer), {once:true});
    command.focus();
    command.addEventListener("keydown", event => {
      if (event.key === "Enter" && !event.isComposing) {
        event.preventDefault();
        if (event.repeat) return;
        if (info && !save.disabled) inspected.focus();
        else inspect();
      }
    });
    if (profile) inspect();
    async function inspect() {
      clearTimeout(timer);
      if (!command.reportValidity() || !command.value.trim() || busy) return;
      const request = ++generation;
      const value = command.value.trim();
      say(note);
      detecting("正在检测命令…");
      retry.hidden = save.disabled = probe.disabled = true;
      try {
        const result = await post("agent-cli/inspect", {command:value});
        if (!dialog.open || !dashboard.hasToken() || request !== generation) return;
        info = result;
        name.placeholder = info.suggested_name || value;
        shell.label.hidden = !info.shell;
        const original = profile?.command === value && !profile.legacy_launch ? profile.use_shell : undefined;
        shell.control.checked = Boolean(info.shell && (shellChoice ?? original ?? true));
        describe();
      } catch (error) {
        if (!dialog.open || request !== generation) return;
        info = null;
        retry.hidden = false;
        say(resolution, error.message, "error");
      }
    }
    function launchOptions() {
      return {
        command:command.value.trim(), fingerprint:info.fingerprint, confirmed:true,
        use_shell:shell.control.checked, cwd:cwd.value.trim(),
        env_names:vars.value.split(/[,，\s]+/).filter(Boolean)
      };
    }
    async function guarded(action, fn) {
      if (busy || !info || save.disabled) return;
      busy = true;
      const controls = [...body.querySelectorAll("input,select,button"), retry, save];
      controls.forEach(control => control.disabled = true);
      pending(action, true);
      if (action === save) {
        dialog.dataset.saving = "true";
        close.disabled = true;
      }
      try {
        await fn();
      } catch (error) {
        if (!dialog.open) {
          if (action === save && dashboard.hasToken()) dashboard.notice("保存 Agent 配置未获确认，请在设置中重新检测。", "bad");
          return;
        }
        say(note, error.message, "error");
        retry.hidden = false;
        if (/名称已使用/.test(error.message)) {
          advanced.hidden = false;
          $("agent-cli-more").setAttribute("aria-expanded", "true");
          requestAnimationFrame(() => name.focus());
        }
      } finally {
        busy = false;
        pending(action, false);
        delete dialog.dataset.saving;
        close.disabled = false;
        controls.forEach(control => control.disabled = false);
      }
    }
    async function suggest() {
      const shellHint = shell.control.checked ? "会先加载 " + info.shell + " 配置。" : "";
      if (!await dashboard.confirm(shellHint + "将以当前用户权限运行上方程序并读取 --help。程序可能执行启动逻辑。", {
        title:"读取程序帮助？", acceptLabel:"运行并读取帮助"
      }) || !dialog.open) return;
      await guarded(probe, async () => {
        say(note, "正在读取程序帮助…");
        const result = await post("agent-cli/probe", launchOptions());
        if (!dialog.open || !dashboard.hasToken()) return;
        mode.value = result.mode;
        modeArgs[mode.value] = result.args || "";
        if (mode.value === "batch") output.value = result.output || "auto";
        refreshMode();
        describe();
        say(hint, (result.hints || []).join(" ") || "已填入推荐设置。请核对调用方式。");
        markEdited();
        say(note);
      });
    }
    async function saveProfile() {
      if (!timeout.checkValidity() || !args.checkValidity()) {
        if (advanced.hidden) $("agent-cli-more").click();
        if (args.reportValidity()) timeout.reportValidity();
        return;
      }
      await guarded(save, async () => {
        say(note, "正在保存配置…");
        // Bound the modal wait. A timed-out write must not be replayed.
        const deadline = new AbortController();
        const timer = setTimeout(() => deadline.abort(), 12000);
        let saved;
        try {
          const response = await dashboard.api("agent-cli/save", "POST", {
            ...(profile ? {id:profile.id} : {}), ...launchOptions(), set_default:preferred.control.checked,
            name:name.value.trim() || info.suggested_name || command.value.trim(),
            mode:mode.value, args:args.value, batch_args:modeArgs.batch, interactive_args:modeArgs.interactive,
            output:output.value, timeout:Number(timeout.value)
          }, {}, false, deadline.signal);
          saved = response.profile;
        } catch (error) {
          if (deadline.signal.aborted) throw new Error("保存结果未确认，填写的内容已保留。请先核对设置中的 Agent 列表。");
          throw error;
        } finally {
          clearTimeout(timer);
        }
        if (!dashboard.hasToken()) return;
        delete dialog.dataset.dirty;
        void refresh("已保存 " + saved.name + "。");
        if (!dialog.open || !dashboard.hasToken()) return;
        dialog.close();
        onSaved?.(saved);
      });
    }
  }

  const list = $("agent-cli-list"), feedback = $("agent-cli-feedback");
  const refreshButton = $("agent-cli-refresh");
  let generation = 0, defaultId, rendered, changing = false;
  function profileRow(item, isDefault, expanded = false, automatic = false) {
    const row = el("div", null, "ac-profile"), info = el("div"), ops = el("div", null, "actions");
    row.dataset.agentProfile = item.id;
    info.append(el("strong", item.name));
    if (isDefault || automatic) info.append(el("span", isDefault ? "默认" : "自动选用", "ac-pill"));
    const state = el("p");
    const checked = (item.verified_modes || []).map(mode => modeNames[mode]).join("、");
    if (!item.available) say(state, item.changed ? "程序已变更，请编辑并重新核对" : item.reason || "当前环境未找到程序");
    else if (checked) say(state, checked + " · 回传已验证", "good");
    else if (item.launched) say(state, "已确认启动", "good");
    else say(state, modeNames[item.mode]);
    info.append(state);
    const more = el("div", null, "actions");
    function add(group, key, label, fn) {
      const b = button(label, fn);
      b.dataset.agentAction = key;
      b.setAttribute("aria-label", label + " · " + item.name);
      group.append(b);
    }
    if (item.available) {
      if (!isDefault && !automatic) add(ops, "default", "设为默认", e => change("default", item, e.currentTarget));
      add(more, "launch", "测试启动", () => window.rmgAgentRuns.open({intent:"launch", profile:item}));
      add(more, "test", "验证回传", () => window.rmgAgentRuns.open({intent:"test", profile:item}));
    }
    if (!item.builtin) {
      add(item.available ? more : ops, "edit", "编辑", () => editor(item));
      add(more, "remove", "移除", e => change("remove", item, e.currentTarget));
    }
    row.append(info, ops);
    if (more.childElementCount) {
      const manage = button("管理", null, "quiet ac-link ac-toggle");
      manage.dataset.agentAction = "manage";
      window.rmgDetailViews.disclosure(manage, more, {expanded});
      manage.setAttribute("aria-label", "管理 " + item.name);
      more.classList.add("ac-management");
      ops.append(manage);
      row.append(more);
    }
    return row;
  }
  async function change(action, profile, trigger) {
    if (changing) return;
    if (action === "remove" && !await dashboard.confirm("将移除本机的「" + profile.name +
        "」调用设置。程序和常用任务会保留，若要再次使用需重新配置。", {title:"移除 Agent 配置？", acceptLabel:"移除配置"})) return;
    if (!trigger.isConnected || !dashboard.hasToken()) return;
    changing = true;
    pending(trigger, true);
    try {
      const data = await post("agent-cli/" + action, {id:profile.id});
      await refresh(action === "default" ? "已将 " + profile.name + " 设为默认。" : "已移除配置。", data);
      if (document.activeElement === document.body && !trigger.isConnected) {
        const row = [...list.children].find(item => item.dataset.agentProfile === profile.id);
        (row?.querySelector('[data-agent-action="manage"]') || $("agent-cli-add")).focus({preventScroll:true});
      }
    } catch (error) { if (dashboard.hasToken()) say(feedback, error.message, "error"); }
    finally { changing = false; pending(trigger, false); }
  }
  async function refresh(message = "", snapshot) {
    if (!dashboard.hasToken() || $("agent-cli").closest("[data-page]").hidden) return;
    const read = ++generation;
    pending(refreshButton, true);
    if (!rendered) say(feedback, "正在检测本机程序…");
    try {
      const data = snapshot || await fetchProfiles();
      if (!dashboard.hasToken() || generation !== read) return;
      $("agent-cli-environment").textContent = data.environment;
      defaultId = data.default_id;
      const key = JSON.stringify(data.profiles.map(p => [p.id, p.name, p.signature, p.available,
        p.launched, p.verified_modes, p.reason, p.id === defaultId, p.id === data.suggested_id]));
      say(feedback, message, "good");
      if (key === rendered) return;
      rendered = key;
      const expanded = new Set([...list.querySelectorAll(".ac-profile .ac-toggle[aria-expanded=true]")]
        .map(b => b.closest(".ac-profile").dataset.agentProfile));
      const showPresets = Boolean(list.querySelector(".ac-disclosure > .ac-toggle[aria-expanded=true]"));
      const visible = data.profiles.filter(p => p.available || !p.builtin || p.id === defaultId);
      const hidden = data.profiles.filter(p => !visible.includes(p));
      visible.sort((a,b) => Number(b.id === defaultId) - Number(a.id === defaultId));
      const previous = new Map([...list.children].map(row => [row.dataset.agentProfile, row]));
      const moved = snapshot && window.rmgMotion?.capture?.(visible.map(p => previous.get(p.id)));
      const rows = visible.map(p => profileRow(p, p.id === defaultId, expanded.has(p.id), !defaultId && p.id === data.suggested_id));
      list.replaceChildren(...rows);
      if (!visible.length) list.append(el("p", "还没有可用的 Agent。添加本机的启动命令即可使用。"));
      if (hidden.length) {
        const presets = el("div");
        presets.append(...hidden.map(p => profileRow(p, false)));
        list.append(disclosure("未检测到的预设程序（" + hidden.length + "）", presets, "", showPresets));
      }
      moved?.(rows);
    } catch (error) { if (generation === read) say(feedback, error.message, "error"); }
    finally { if (generation === read) pending(refreshButton, false); }
  }
  $("agent-cli").hidden = false;
  refreshButton.addEventListener("click", () => refresh("已重新检测本机 Agent。"));
  $("agent-cli-add").addEventListener("click", () => editor(null, null, defaultId ?? null));
  $("agent-cli-history").addEventListener("click", () => window.rmgAgentRuns.history());
  document.addEventListener("rmg:view-changed", event => {
    if (event.detail?.view === "settings" && (event.detail.changed || event.detail.section === "agent-cli")) refresh();
  });
  document.addEventListener("rmg:console-lock", () => {
    generation++;
    rendered = defaultId = undefined;
    pending(refreshButton, false);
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
  window.rmgAgentCLI = {el, field, button, modal, select, disclosure, say, post, fetchProfiles, modeNames, editor, refresh, pending};
})();
