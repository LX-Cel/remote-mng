"use strict";
(() => {
  const cli = window.rmgAgentCLI;
  if (!cli) return;
  const {el, field, select, button, disclosure, modal, say, post, fetchProfiles, modeNames} = cli;
  const dashboard = window.rmgDashboard;
  const titles = {create:"创建常用任务", edit:"修改常用任务", reuse:"整理所选记录", failure:"分析运行记录",
    terminal:"分析终端输出", test:"验证回传", launch:"测试启动"};
  const defaults = {
    reuse:"把这些成功操作整理成一项可复用的常用任务，核对产物来源和路径关联。",
    failure:"分析异常原因，区分已确认的事实和待核实的推测，给出下一步建议。",
    terminal:"解释这段终端输出，指出异常和建议的核对方法。",
    test:"测试是否能接收任务并返回结果。"
  };
  const states = {starting:"正在启动", running:"处理中", succeeded:"已完成", cancelled:"已停止", failed:"未完成"};
  const active = run => ["starting","running"].includes(run.state);
  const identifier = () => crypto.randomUUID().replaceAll("-", "");
  const runPath = id => "agent-runs/" + encodeURIComponent(id);
  const owners = new Map();
  const pendingKey = "rmg.agent.unconfirmed";
  const pending = new Set();
  try {
    for (const id of JSON.parse(sessionStorage.getItem(pendingKey) || "[]")) {
      if (/^[a-f0-9]{32}$/.test(id)) pending.add(id);
    }
  } catch { /* No recoverable requests. */ }
  function markPending(ticket, value) {
    if (value) pending.add(ticket); else pending.delete(ticket);
    try { sessionStorage.setItem(pendingKey, JSON.stringify([...pending])); }
    catch { /* Keep pending records in memory. */ }
  }
  // Store only this tab's control capability. Task content and terminal output stay out of browser storage.
  const ownerKey = id => "rmg.agent.owner." + id;
  function ownerOf(id) {
    if (owners.has(id)) return owners.get(id);
    try { return sessionStorage.getItem(ownerKey(id)); } catch { return null; }
  }
  function remember(id, value) {
    if (value) owners.set(id, value); else owners.delete(id);
    try {
      if (value) sessionStorage.setItem(ownerKey(id), value);
      else sessionStorage.removeItem(ownerKey(id));
    } catch { /* Keep control in memory when storage is disabled. */ }
    if (value) markPending(value, false);
  }
  async function recoverOwner(request_id) {
    const run = await post("agent-runs/lookup", {request_id});
    if (dashboard.hasToken()) remember(run.id, request_id);
    return run;
  }
  function titleOf(spec) { return titles[spec.intent] + (spec.label ? " · " + spec.label : ""); }

  function terminalScope(box, spec, update) {
    if (spec.refs.ids) {
      box.append(el("p", "仅引用选中的 " + spec.refs.ids.length + " 条命令及其输出，发送前可核对。", "ac-hint"));
      return () => spec.refs;
    }
    const selection = spec.selection || spec.refs.selection || "";
    const ranges = [[10,"最近 10 行"], [20,"最近 20 行"], [40,"最近 40 行"], [100,"最近 100 行"]];
    if (selection) ranges.unshift(["selection", "仅选中内容"]);
    const lines = select(ranges, String(spec.refs.lines || (selection ? "selection" : 40)));
    lines.dataset.agentScope = "";
    const hint = el("p", null, "ac-hint");
    hint.setAttribute("role", "status");
    const tooLong = selection.length > 8192 || Array.from(selection).length > 4096;
    const message = tooLong ? "选中内容超过 4096 个字符，请缩短选区或改用最近几行。" :
      !selection.trim() ? "请选中可见文字或改用最近几行。" : "";
    function scope() {
      const session_id = spec.refs.session_id;
      if (lines.value !== "selection") return {session_id, lines:Number(lines.value)};
      return message ? null : {session_id, selection};
    }
    function render() { say(hint, lines.value === "selection" ? message : "", "error"); }
    lines.addEventListener("change", () => { render(); update(); });
    render();
    box.append(field("只读快照范围", lines), hint);
    return scope;
  }

  // A confirmed one-off choice stays in this view until a default is configured.
  let lastProfile = "";
  function composer(box, goal, spec, submit, fallback) {
    const picker = select([]), mode = select([]);
    picker.dataset.agentSelect = mode.dataset.agentMode = "";
    const choose = button("添加 Agent", () => cli.editor(null, saved => load(saved.id), data?.default_id ?? null), "quiet ac-link");
    const grid = el("div", null, "ac-grid");
    const selector = el("div", null, "ac-selector");
    const label = el("label", "本机 Agent", "ac-field");
    picker.id = "ac-picker-" + identifier();
    label.htmlFor = picker.id;
    selector.append(label, choose, picker);
    const modeField = field("调用方式", mode);
    grid.append(selector, modeField);
    const summary = el("div", null, "ac-current");
    const selection = el("strong");
    const edit = button("更改", null, "quiet ac-link ac-toggle");
    window.rmgDetailViews.disclosure(edit, grid, {onToggle: open => {
      if (open) picker.focus();
    }});
    edit.dataset.agentChange = "";
    edit.setAttribute("aria-label", "更改 Agent 或调用方式");
    summary.append(selection, edit);
    grid.hidden = summary.hidden = true;
    const recent = select([["","仅使用上面的需求"]]);
    const source = field("参考记录（可选）", recent);
    const include = button("引用操作记录", null, "quiet ac-link ac-toggle");
    window.rmgDetailViews.disclosure(include, source, {onToggle: open => {
      if (open) recent.focus();
      else recent.value = "";
    }});
    source.hidden = include.hidden = true;
    if (spec.intent === "create" && spec.refs?.ids?.length) {
      recent.add(new Option("沿用上次选择的 " + spec.refs.ids.length + " 条记录", "previous"));
      recent.value = "previous";
      source.hidden = include.hidden = false;
    }
    include.setAttribute("aria-expanded", String(!source.hidden));
    const status = el("p", null, "ac-hint");
    status.setAttribute("role", "status");
    const actions = el("div", null, "actions");
    const next = button("预览发送内容", () => {
      if (goal && !goal.value.trim()) {
        goal.value = "";
        goal.reportValidity(); goal.focus();
        return;
      }
      const refs = scope ? scope() : {...spec.refs};
      if (!refs) return;
      if (spec.intent === "create" && recent.value !== "previous") {
        if (groups[recent.value]) refs.ids = groups[recent.value].ids;
        else delete refs.ids;
      }
      submit({...spec, refs, profile:current(), mode:mode.value, goal:goal?.value.trim() || defaults[spec.intent]});
    }, "primary");
    next.dataset.agentPreview = "";
    next.disabled = true;
    actions.append(next);
    if (fallback) actions.append(fallback);
    actions.append(button("最近的 Agent 任务", history, "quiet ac-link"));
    const scope = spec.intent === "terminal" ? terminalScope(box, spec, update) : null;
    const retry = button("重新检测", () => load(spec.profile?.id || spec.profile_id));
    retry.hidden = true;
    actions.prepend(retry);
    box.append(summary, grid, include, source, status, actions);
    let data, generation = 0, groups = [];
    function current() { return data?.profiles.find(item => item.id === picker.value); }
    function update() {
      const item = current();
      next.disabled = !item?.available || !mode.value || Boolean(scope && !scope());
      next.hidden = picker.hidden;
      summary.hidden = !item;
      if (!item) grid.hidden = false;
      edit.setAttribute("aria-expanded", String(!grid.hidden));
      say(selection, item ? [item.name, modeNames[mode.value]].join(" · ") : "");
      say(status, picker.hidden ? "未找到可用程序，请添加本机 Agent。" : "");
    }
    function updateMode(preferred) {
      const item = current();
      const modes = item?.modes || [];
      mode.replaceChildren(...modes.map(key => new Option(modeNames[key], key)));
      mode.value = modes.includes(preferred) ? preferred : item?.mode || "";
      modeField.hidden = modes.length < 2;
      update();
    }
    picker.addEventListener("change", () => updateMode());
    mode.addEventListener("change", update);
    async function load(id) {
      const request = ++generation;
      retry.hidden = true;
      next.disabled = picker.disabled = mode.disabled = true;
      say(status, "正在查找本机程序…");
      try {
        const result = await fetchProfiles();
        if (!box.isConnected || !dashboard.hasToken() || generation !== request) return;
        data = result;
        const choices = data.profiles.filter(item => item.available);
        picker.replaceChildren(...choices.map(item => new Option(item.name + (item.id === data.default_id ? "（默认）" : ""), item.id)));
        const requested = id || data.default_id || lastProfile || (choices.length === 1 && choices[0].id);
        if (requested && choices.some(item => item.id === requested)) picker.value = requested;
        else {
          picker.prepend(new Option(requested ? "此前的 Agent 不可用，请选择" : "请选择 Agent", ""));
          picker.value = "";
        }
        grid.hidden = Boolean(picker.value);
        picker.hidden = label.hidden = !choices.length;
        picker.disabled = mode.disabled = false;
        updateMode(spec.mode);
      } catch (error) {
        if (generation !== request || !box.isConnected || !dashboard.hasToken()) return;
        next.hidden = true;
        retry.hidden = false;
        say(status, error.message, "error");
      }
    }
    load(spec.profile?.id || spec.profile_id);
    if (spec.intent === "create") window.rmgWorkbench?.recent?.().then(rows => {
      if (!box.isConnected || !dashboard.hasToken() || !rows?.length) return;
      groups = rows;
      rows.forEach((row, i) => {
        recent.add(new Option([row.detail, row.label].filter(Boolean).join(" · "), String(i)));
        if (recent.value === "previous" && JSON.stringify(row.ids) === JSON.stringify(spec.refs.ids)) {
          recent.querySelector('[value="previous"]').remove();
          recent.value = String(i);
        }
      });
      include.hidden = false;
    }).catch(() => {});
    return next;
  }

  function open(spec) {
    const view = modal("agent-run-dialog", titleOf(spec));
    if (spec.intent === "launch" || spec.intent === "test") {
      const mode = spec.intent === "launch" ? "interactive" : spec.profile.mode;
      preview(view, {...spec, goal:defaults[spec.intent] || "", mode});
    } else composeView(view, spec);
  }
  function composeView(view, spec, direction) {
    const {body, footer, title, close, note} = view;
    title.textContent = titleOf(spec);
    body.replaceChildren();
    footer.replaceChildren();
    say(note);
    close.textContent = "关闭";
    const goal = el("textarea");
    goal.rows = 3;
    goal.maxLength = 3000;
    goal.required = true;
    goal.value = spec.goal || defaults[spec.intent] || "";
    const original = view.originalGoal ??= goal.value;
    goal.addEventListener("input", () => {
      if (goal.value.trim() && goal.value !== original) {
        view.dialog.dataset.dirty = "关闭后会丢失本次尚未发送的需求。";
      } else delete view.dialog.dataset.dirty;
    });
    if (spec.question) {
      const question = el("div", null, "ac-box");
      question.id = "ac-question";
      question.append(el("strong", "Agent 的问题"), el("p", spec.question, "ac-text"));
      goal.setAttribute("aria-describedby", question.id);
      body.append(question);
    }
    body.append(field("需求", goal));
    composer(body, goal, spec, options => preview(view, options));
    if (direction) window.rmgMotion?.reveal(body, direction);
    goal.focus();
  }

  async function preview(view, spec) {
    const {body, footer, note, dialog, title} = view;
    const {profile, intent, goal, mode, refs} = spec;
    const launch = intent === "launch", testing = intent === "test";
    const check = launch || testing;
    title.textContent = check ? titles[intent] + " · " + profile.name : "核对本次调用";
    body.replaceChildren(el("p", launch ? "正在启动本机终端…" : "正在整理发送内容…"));
    say(note);
    footer.replaceChildren();
    const back = check ? button("取消", () => dialog.close()) : button("返回修改", () => {
      if (!view.sourceGoal?.isConnected) return composeView(view, spec, "back");
      dialog.close();
      view.sourceGoal.focus();
    });
    function failed(error) {
      if (!dialog.open || !dashboard.hasToken()) return;
      say(note, error.message, "error");
      back.disabled = false;
      footer.replaceChildren(back);
      if (launch) return;
      const retry = button("重新预览", async () => {
        cli.pending(retry, true);
        back.disabled = true;
        try {
          const {profiles} = await fetchProfiles();
          if (!dialog.open || !dashboard.hasToken()) return;
          const current = profiles.find(item => item.id === profile.id && item.available);
          if (!current) throw new Error("原程序不可用，请先检查本机 Agent 设置。");
          await preview(view, {...spec, profile:current});
        } catch (refreshError) { failed(refreshError); }
      }, "primary");
      footer.append(retry);
    }
    try {
      const data = await post("agent-runs/preview", {profile_id:profile.id, intent, goal, mode, refs:refs || {}});
      if (!dialog.open || !dashboard.hasToken()) return;
      if (data.signature && profile.signature !== data.signature) {
        throw new Error("Agent 配置已更新，请重新核对后再试。");
      }
      const path = el("div", null, "ac-box");
      const heading = el("div", null, "ac-flex");
      heading.append(el("strong", [data.name, data.environment, modeNames[mode]].join(" · ")));
      if (testing && profile.modes?.length > 1) {
        const other = mode === "interactive" ? "batch" : "interactive";
        const change = button("改用" + modeNames[other], () => preview(view, {...spec, mode:other}), "quiet ac-link");
        change.dataset.agentSwitch = other;
        heading.append(change);
      }
      path.append(heading, el("code", "启动命令  " + data.command));
      const entry = data.launcher || data.path;
      if (entry && entry !== data.command) path.append(el("code", "启动入口  " + entry));
      if (data.cwd) path.append(el("p", "工作目录 · " + data.cwd));
      if (data.use_shell) path.append(el("p", "将加载本机 Shell 配置"));
      if (data.env_names?.length) path.append(el("p", "额外传递的变量名 · " + data.env_names.join("、")));
      body.replaceChildren(path);
      if (testing) body.append(el("p", "发送一条示例需求，检查能否收到回答。不会附带设备或项目资料。"));
      else if (!launch) body.append(el("strong", titleOf(spec)), el("p", goal, "ac-text"));
      const blockIds = intent === "terminal" && refs?.ids;
      if (data.context || refs?.selection || blockIds) {
        const text = typeof data.context === "string" ? data.context : JSON.stringify(data.context, null, 2);
        const raw = el("pre", text);
        raw.tabIndex = 0;
        let evidence;
        try { evidence = JSON.parse(text); } catch { /* Preserve the exact preview. */ }
        const snapshot = evidence?.["输出快照"];
        const source = evidence?.["原任务"] || evidence?.["已选回执生成的草稿"];
        if (refs?.selection && (!snapshot?.selection_only || !snapshot.text)) {
          throw new Error("无法核对选中内容，请返回重选或改用最近几行。");
        }
        if (blockIds) {
          const blocks = evidence?.blocks;
          if (!Array.isArray(blocks) || blocks.length !== blockIds.length ||
              blocks.some((row,index) => row.id !== blockIds[index] || !row.command)) {
            throw new Error("无法核对所选命令，请返回重新选择。");
          }
          body.append(el("strong","仅发送所选的 " + blocks.length + " 条命令记录"));
          const preview = el("pre");
          preview.tabIndex = 0;
          preview.dataset.agentBlocks = "";
          preview.textContent = blocks.map(row => {
            const marker = [window.rmgTerminalKit.status(row), (row.incomplete || row.command_truncated) && "不完整"].filter(Boolean);
            return [row.command + "  ·  " + marker.join(" · "),row.output || "暂无可见输出"].join("\n");
          }).join("\n\n");
          body.append(preview);
        } else if (snapshot) {
          const marker = [snapshot.selection_only ? "仅选中内容" : snapshot.truncated && "已截取末尾",
            snapshot.gap && "记录有缺口", snapshot.redacted && "已遮蔽敏感值"].filter(Boolean);
          const output = el("pre", snapshot.text || "暂无可见输出");
          output.tabIndex = 0;
          body.append(el("strong", ["终端输出快照", ...marker].join(" · ")), output);
        } else if (source?.steps) {
          body.append(el("strong", source.name + " · " + source.steps.length + " 步"),
            el("p", source.steps.map(step => step.label || step.kind).join(" → ")));
        } else if (evidence?.["运行回执"]) {
          const timeline = evidence["运行回执"].timeline || [];
          body.append(el("strong", "本次运行回执"), el("p", timeline.map(step => step.label || step.kind).join(" → ")));
        }
        body.append(disclosure("查看随需求发送的完整资料", raw));
      }
      if (!launch) {
        const all = el("div", null, "ac-stack");
        all.append(el("pre", JSON.stringify(data.argv)), el("pre", data.prompt));
        body.append(disclosure("查看完整启动参数和提示词", all));
        const warning = el("div", null, "ac-caution");
        warning.append(el("p", "程序以本机用户权限运行，发送给模型服务的内容可能产生费用。"));
        if (data.argv.includes("{prompt}")) warning.append(el("p", "使用命令行参数传递需求，其他本机进程可能看到资料。"));
        if (["create","edit","reuse"].includes(intent)) warning.append(el("p", "只生成草稿，保存与运行需另行确认。"));
        if (mode === "interactive") warning.append(el("p", "终端就绪后，由你确认发送。"));
        footer.append(warning);
      }
      const request_id = identifier();
      const confirm = button(mode === "interactive" ? "启动交互终端" : testing ? "发送示例需求" :
        ["failure", "terminal"].includes(intent) ? "确认分析" : "确认生成草稿", start, "primary", "agent-confirm");
      async function start() {
        if (confirm.disabled) return;
        cli.pending(confirm, true);
        back.disabled = true;
        const change = heading.querySelector("[data-agent-switch]");
        if (change) change.disabled = true;
        say(note, "正在启动 " + data.name + "…");
        markPending(request_id, true);
        try {
          const run = await post("agent-runs", {request_id, preview_id:data.preview_id, confirmed:true});
          if (!dashboard.hasToken()) return;
          remember(run.id, request_id);
          if (!check) lastProfile = profile.id;
          if (dialog.open) watch(view, run, spec);
        } catch (error) {
          if (!dashboard.hasToken()) return;
          if (!error.code || ["manager_unreachable","internal_error"].includes(error.code)) {
            // A lost response is not a failed start. Resolve the same ticket once
            // automatically. Subsequent clicks only read it, never repeat the POST.
            if (!dialog.open) return;
            const lookup = button("查询原任务", recover, "primary");
            async function recover() {
              if (lookup.disabled) return;
              cli.pending(lookup, true);
              say(note, "正在核对原任务，不会重复启动。");
              try {
                const run = await recoverOwner(request_id);
                if (!dashboard.hasToken()) return;
                if (!check) lastProfile = profile.id;
                if (dialog.open) watch(view, run, spec);
              } catch (lookupError) {
                if (!dashboard.hasToken() || !dialog.open) return;
                say(note, "提交状态未知。请勿重复发起。" + lookupError.message, "error");
                cli.pending(lookup, false);
                footer.replaceChildren(lookup);
              }
            }
            await recover();
          } else {
            markPending(request_id, false);
            failed(error);
          }
        }
      }
      if (launch) return await start();
      footer.append(back, confirm);
      window.rmgMotion?.reveal(body, check ? "surface" : "forward");
    } catch (error) {
      body.replaceChildren();
      if (check) cli.refresh();
      failed(error);
    }
    body.scrollTop = 0;
    title.focus();
  }

  function history() {
    const view = modal("agent-history", "最近的 Agent 任务");
    const {dialog, body, note} = view;
    const refresh = button("刷新任务", read);
    async function read() {
      if (refresh.disabled) return;
      cli.pending(refresh, true);
      say(note, "正在读取任务…");
      try {
        for (const ticket of pending) {
          try { await recoverOwner(ticket); }
          catch (error) {
            if (error.code === "not_found") markPending(ticket, false);
            else throw error;
          }
        }
        const {runs} = await dashboard.api("agent-runs");
        if (!dialog.open || !dashboard.hasToken()) return;
        body.replaceChildren();
        say(note, runs.length ? "" : "这里暂时没有任务。");
        for (const run of runs) {
          if (!active(run)) remember(run.id, null);
          const row = el("div", null, "ac-profile"), info = el("div");
          const time = new Date(run.started_at*1000).toLocaleString("zh-CN", {hour12:false});
          info.append(el("strong", [titles[run.intent], run.name].join(" · ")),
            el("p", [states[run.state], modeNames[run.mode],time].join(" · ")), el("p", run.goal?.slice(0,80)));
          const inspect = button(active(run) ? "查看进度" : "查看结果", async () => {
            if (body.hasAttribute("aria-busy")) return;
            body.setAttribute("aria-busy", "true");
            cli.pending(inspect, true);
            try {
              const data = await dashboard.api(runPath(run.id));
              if (!dialog.open || !dashboard.hasToken()) return;
              const prior = document.getElementById("agent-run-dialog");
              if (prior?.dataset.dirty && !await dashboard.confirm("查看历史任务会替换当前尚未发送的需求。", {
                title:"放弃当前需求？", acceptLabel:"放弃并查看", cancelLabel:"保留需求"
              })) return;
              if (!dialog.open || !dashboard.hasToken()) return;
              dialog.close();
              prior?.close();
              watch(modal("agent-run-dialog", titles[run.intent]), data, data);
            } catch (error) { say(note, error.message, "error"); }
            finally {
              body.removeAttribute("aria-busy");
              cli.pending(inspect, false);
            }
          });
          row.append(info, inspect);
          body.append(row);
        }
        window.rmgMotion?.reveal(body, "surface");
      } catch (error) { say(note, error.message, "error"); }
      finally { cli.pending(refresh, false); }
    }
    view.footer.append(refresh);
    read();
  }

  function terminal(view, writable, act, send) {
    const {dialog, body, note} = view;
    const root = el("div", null, "ac-tty");
    root.id = "agent-terminal";
    body.append(root);
    const term = new window.Terminal({
      cols:100, rows:28, fontFamily:"Consolas, 'DejaVu Sans Mono', monospace", fontSize:14,
      theme:rmgTerminalTheme, reflowCursorLine:true, scrollback:3000, disableStdin:!writable, logLevel:"off",
      screenReaderMode:Boolean(document.getElementById("session-screen-reader")?.checked),
      linkHandler:{activate(){},allowNonHttpProtocols:false}
    });
    const fit = new window.FitAddon.FitAddon();
    term.loadAddon(fit);
    term.open(root);
    term.textarea.setAttribute("aria-label", "本地 Agent 终端，Shift+Esc 移出焦点");
    const hint = el("p", writable ? "本地 Agent 终端 · Shift+Esc 移出焦点" : "本地终端回放 · 只读", "ac-hint");
    body.append(hint);
    let disposed = false, sizeTimer, lastSize, inputTimer, pending = "", sending = false, interrupted = false;
    let tail = Promise.resolve();
    function scheduleFit() {
      clearTimeout(sizeTimer);
      sizeTimer = setTimeout(() => {
        if (disposed || !dialog.open) return;
        const size = fit.proposeDimensions();
        if (!size) return;
        const cols = Math.min(240, Math.max(20,size.cols)), rows = Math.min(80, Math.max(5,size.rows));
        if (lastSize === cols + "/" + rows) return;
        term.resize(cols, rows);
        lastSize = cols + "/" + rows;
        if (writable) tail = tail.then(() => !disposed && act("resize", {cols, rows})).catch(() => {
          if (!disposed) say(note, "本地终端尺寸尚未同步，可调整窗口重试。", "error");
        });
      }, 120);
    }
    const observer = new ResizeObserver(scheduleFit);
    observer.observe(root);
    window.addEventListener("resize", scheduleFit);
    scheduleFit();
    async function flush() {
      if (interrupted || disposed || sending || !pending) return;
      sending = true;
      const data = pending;
      pending = "";
      try {
        await act("input", {data,request_id:identifier()});
      } catch (error) {
        if (disposed) return;
        // A queued Enter must not run against a partially delivered line.
        interrupted = true;
        pending = "";
        term.options.disableStdin = true;
        if (error.code === "agent_line_limit") {
          say(note, error.message + " 已暂停输入，请核对后从原任务重新进入。", "error");
          return;
        }
        say(note, "无法确认刚才的输入，已暂停输入。请核对终端输出后从原任务重新进入，切勿重复发送。", "error");
      } finally {
        sending = false;
        if (pending && !interrupted) flush();
      }
    }
    function queue(text) {
      if (disposed || !writable || interrupted || !dialog.open) return;
      if (new TextEncoder().encode(pending + text).length > 16384) {
        pending = "";
        interrupted = true;
        term.options.disableStdin = true;
        say(note, "输入超过 16 KiB，本段未发送。请核对后从原任务重新进入。", "error");
        return;
      }
      pending += text;
      clearTimeout(inputTimer);
      inputTimer = setTimeout(flush, 18);
    }
    term.attachCustomKeyEventHandler(event => {
      if (event.shiftKey && event.key === "Escape") {
        event.preventDefault();
        (send.hidden ? view.close : send).focus();
        return false;
      }
      return true;
    });
    // Use trusted keyboard events only. xterm onData can also originate from device status queries.
    term.onKey(({key, domEvent}) => {
      if (domEvent.isTrusted && !domEvent.isComposing) queue(key);
    });
    term.textarea.addEventListener("compositionend", event => {
      if (event.isTrusted && event.data) queue(event.data);
    });
    root.addEventListener("paste", async event => {
      if (!event.isTrusted || !writable) return;
      event.preventDefault();
      event.stopPropagation();
      const data = event.clipboardData.getData("text/plain");
      if (/[\r\n\u0000-\u001f]/.test(data) && !await dashboard.confirm("粘贴内容包含换行或控制字符，可能立即提交给本机 Agent。", {
        title:"粘贴到本地终端？", acceptLabel:"确认粘贴"
      })) return;
      queue(data);
    }, true);
    return {
      write: value => term.write(value),
      selection: () => term.getSelection(),
      pending: () => Boolean(sending || pending || interrupted),
      dispose() {
        if (disposed) return;
        disposed = true;
        clearTimeout(inputTimer); clearTimeout(sizeTimer);
        observer.disconnect();
        window.removeEventListener("resize", scheduleFit);
        term.dispose();
      }
    };
  }

  function watch(view, initial, spec) {
    const {body, footer, title, note, close, dialog} = view;
    delete dialog.dataset.dirty;
    delete view.originalGoal;
    delete view.sourceGoal;
    const {id} = initial, owner = ownerOf(id), tty = initial.mode === "interactive";
    const launch = initial.intent === "launch";
    const path = runPath(id);
    const act = (action, args = {}) => post(path + "/" + action, {...args, owner});
    let timer, stopped = false, sending = false, sent = initial.sent, stream, cursor = 0, failedReads = 0;
    let readSequence = 0, uncertainAt = null, stopping = false, hasOutput = false;
    let complete = false;
    title.textContent = titles[initial.intent] + " · " + initial.name;
    close.textContent = "收起";
    say(note);
    const info = el("div", null, "ac-flex"), state = el("span", null, "ac-pill");
    state.setAttribute("role", "status");
    info.append(el("strong", modeNames[initial.mode]), state);
    const explain = el("p", null, "ac-hint");
    body.replaceChildren(info, explain);
    footer.replaceChildren();
    const output = el("pre", null, "ac-output");
    output.tabIndex = 0;
    const cancel = button(launch ? "结束测试" : "停止调用", async () => {
      if (!launch && !await dashboard.confirm("将结束本次 Agent 进程，尚未返回的回答可能丢失。已产生的费用或外部操作无法撤销。", {
        title:"停止本次调用？",acceptLabel:"停止调用",cancelLabel:"继续等待"
      })) return;
      if (stopped || !dialog.open) return;
      stopping = true;
      cli.pending(cancel, true);
      send.disabled = finish.disabled = true;
      say(note, launch ? "正在结束测试…" : "正在停止调用…");
      try { await act("cancel"); }
      catch (error) {
        if (stopped) return;
        stopping = false;
        cli.pending(cancel, false);
        if (!finish.hasAttribute("aria-busy")) finish.disabled = false;
        say(note, error.message, "error");
      }
    }, "quiet", "agent-cancel");
    const send = button(launch ? "已正常启动" : "已就绪，发送需求", async () => {
      if (sending || sent || stopped || stopping) return;
      if (stream.pending()) {say(note, "请先等待终端输入确认。"); return;}
      sending = true;
      cli.pending(send, true);
      if (launch) {
        cancel.disabled = true;
        say(note, "正在结束测试…");
        try { await act("finish"); }
        catch (error) {
          if (stopped || !dialog.open) return;
          sending = cancel.disabled = false;
          cli.pending(send, false);
          say(note, error.message, "error");
        }
        return;
      }
      try {
        await act("send");
        if (stopped) return;
        sent = true;
        send.hidden = true;
        say(note);
      } catch (error) {
        if (stopped) return;
        if (error.code === "agent_line_limit") {
          sent = send.hidden = true;
          say(note, error.message + " 请先停止本次调用。", "error");
          return;
        }
        uncertainAt = readSequence;
        say(note, "发送结果待核实，正在查询原任务。请勿重复发送。", "error");
      }
    }, "primary", launch ? "agent-launched" : "agent-send");
    send.hidden = !tty || sent;
    const answer = el("textarea");
    answer.rows = 4;
    const finish = button("校验回答并结束本次调用", async () => {
      if (!answer.value.trim()) { answer.focus(); return; }
      cli.pending(finish, true);
      try { await act("finish", {text:answer.value.trim()}); }
      catch (error) {
        if (stopped) return;
        cli.pending(finish, false);
        say(note, error.message, "error");
      }
    }, "primary");
    const manual = el("div", null, "ac-stack");
    manual.append(field("终端中的完整回答", answer),
      button("填入终端选区", () => {
        const text = stream.selection();
        if (text) answer.value = text;
        else say(note, "先选中终端中的完整回答，再点击填入。");
      }), el("p", "校验通过后会关闭本次专用终端，草稿仍需你核对保存。", "ac-hint"), finish);
    const fallback = disclosure("手动取回回答", manual);
    fallback.hidden = !initial.delivered;
    function stop() {
      stopped = true;
      clearTimeout(timer);
      stream?.dispose();
      dialog.classList.remove("ac-live");
    }
    dialog.addEventListener("close", stop, {once:true});
    if (active(initial)) {
      if (tty) {
        dialog.classList.add("ac-live");
        stream = terminal(view, Boolean(owner), act, send);
        if (owner && initial.intent !== "test" && !launch) body.append(fallback);
      } else {
        body.append(output);
        output.hidden = true;
      }
      if (owner) footer.append(cancel, send);
      title.focus();
      window.rmgMotion?.reveal(info, "surface");
    }
    function render(run, sequence = 0) {
      if (stopped || !dialog.open || !dashboard.hasToken()) return;
      cursor = run.cursor;
      sent ||= run.sent;
      // An in-flight poll can predate an ambiguous write. Wait for a read
      // that actually started afterwards before exposing the send button.
      if (uncertainAt !== null && sequence > uncertainAt) {
        uncertainAt = null;
        sending = false;
        send.removeAttribute("aria-busy");
        if (run.delivered) say(note, "已确认派发，未再次发送。");
        else if (sent) say(note, "已尝试发送，未确认写入。请核对本地终端。", "error");
        else say(note, "尚未查到派发记录。核对终端后，可再次点击发送。");
      }
      if (!active(run)) {
        stop();
        complete = true;
        remember(run.id, null);
        result(view, run, spec);
        cli.refresh();
        return;
      }
      hasOutput ||= Boolean(run.output?.trim());
      let label = states[run.state];
      if (stopping) label = "正在停止";
      else if (run.state === "running") {
        if (launch) label = hasOutput ? "等待确认" : "等待启动画面";
        else label = tty && !sent ? "等待发送" : "等待回答";
      }
      say(state, owner ? label : "只读");
      if (send.hidden !== (!tty || sent)) send.hidden = !tty || sent;
      const disabled = sending || stopping || run.state !== "running" || (launch && !hasOutput);
      if (send.disabled !== disabled) send.disabled = disabled;
      if (fallback.hidden !== !run.delivered) fallback.hidden = !run.delivered;
      if (run.output) {
        if (stream) stream.write(run.output);
        else {
          const follow = output.hidden || output.scrollHeight - output.scrollTop - output.clientHeight < 8;
          output.hidden = false;
          output.append(document.createTextNode(run.output));
          if (follow) output.scrollTop = output.scrollHeight;
        }
      }
      if (!owner) say(explain, "请在发起调用的标签页继续操作。");
      else if (launch) say(explain, "看到程序就绪后，点击「已正常启动」结束测试。此次不发送需求。");
      else if (tty && !sent) say(explain, "先完成程序的启动提示，看到输入框后再发送需求。");
      else if (tty && !run.delivered) say(explain, "正在核对发送状态，请勿重复发送。");
      else say(explain, "收起后可在「设置 → 本机 Agent → 查看 Agent 任务」继续查看。");
      timer = setTimeout(read, tty ? 200 : 650);
    }
    async function read() {
      if (stopped || !dialog.open || !dashboard.hasToken()) return;
      const sequence = ++readSequence;
      try {
        const run = await dashboard.api(path + "?after=" + cursor);
        if (failedReads) {failedReads = 0; say(note);}
        render(run, sequence);
      } catch (error) {
        if (stopped) return;
        if (error.code === "not_found") {
          stop();
          body.replaceChildren();
          footer.replaceChildren();
          close.textContent = "关闭";
          say(note, error.message, "error");
          return;
        }
        failedReads++;
        say(note, "暂时无法获取进度，正在查询原任务。未重复启动。 " + error.message, "error");
        timer = setTimeout(read, Math.min(failedReads * 1000, 5000));
      }
    }
    dialog.addEventListener("close", () => {
      if (!complete && dashboard.hasToken()) dashboard.notice("Agent 任务已收起。可从「设置 → 本机 Agent → 查看 Agent 任务」继续查看。");
    }, {once:true});
    render(initial);
  }

  const fields = {
    name:"名称", description:"说明", roles:"位置", path_links:"目录关联", action:"命令或指令", label:"步骤名称",
    when:"执行条件", needs:"前置步骤", cwd:"工作目录", timeout:"超时", command_mode:"执行方式", role:"执行位置",
    produces:"产物", from_role:"来源位置", source:"来源路径", destination:"接收路径", destination_dir:"接收目录",
    parameters:"参数", expect:"完成判据", script:"脚本", overwrite:"同名文件处理", test:"交互测试"
  };
  // Object order can differ between a model and the workflow store. Array order remains significant.
  function ordered(value) {
    return JSON.stringify(value, (_, item) => item && typeof item === "object" && !Array.isArray(item)
      ? Object.fromEntries(Object.keys(item).sort().map(key => [key,item[key]])) : item);
  }
  function changedKeys(before, after) {
    return [...new Set([...Object.keys(before), ...Object.keys(after)])]
      .filter(key => ordered(before[key]) !== ordered(after[key]));
  }
  function presentDraft(body, draft, original) {
    const doc = draft.definition, old = original?.definition;
    const heading = el("div", null, "ac-flex");
    heading.append(el("strong", doc.name), el("span", "Agent 草稿", "ac-pill"));
    body.append(heading);
    if (old && old.name !== doc.name) body.append(el("p", "改名 · " + old.name + " → " + doc.name));
    if (doc.description) body.append(el("p", doc.description));
    const changed = [];
    const steps = el("ol", null, "ac-steps");
    for (const step of doc.steps) {
      const row = el("li"), item = el("div"), prior = old?.steps.find(candidate => candidate.id === step.id);
      const kind = window.rmgWorkflowEditor.kinds[step.kind];
      const keys = prior ? changedKeys(prior, step) : [];
      const comparison = prior ? keys.length ? "已修改" : "" : old ? "新增" : "";
      if (comparison) changed.push(comparison);
      if (comparison) item.append(el("span", comparison, "ac-pill"));
      item.append(el("strong", step.label || kind));
      const location = key => original?.bindings?.[key] || draft.bindings?.[key] || doc.roles.find(role => role.key === key)?.label || key;
      const places = [step.from_role || step.workspace, step.role].filter(Boolean).map(location).join(" → ");
      item.append(el("p", [kind, places, step.cwd, step.when !== "success" && window.rmgWorkflowEditor.conditions[step.when]].filter(Boolean).join(" · ")));
      if (step.action || step.script) item.append(el("code", step.action || step.script));
      if (step.expect) item.append(el("p", "等待 · " + step.expect));
      if (step.test) item.append(el("code", step.test + " " + JSON.stringify(step.parameters || {})));
      if (step.kind === "transfer") {
        const source = window.rmgWorkflowEditor.readable(doc, step.source || step.artifact);
        item.append(el("code", source + " → " + (step.destination || step.destination_dir || "")));
        if (step.overwrite) item.append(el("p", "运行时会覆盖同名文件。", "ac-caution"));
      }
      if (step.produces) item.append(el("p", "生成产物 · " + step.produces));
      if (step.capture_version) item.append(el("p", "记录本次版本号"));
      if (step.verify_version_from) item.append(el("p", "与第 " +
        (doc.steps.findIndex(s => s.id === step.verify_version_from) + 1) + " 步记录的版本核对"));
      if (comparison && prior) {
        const changes = el("div", null, "ac-stack");
        for (const key of keys) {
          changes.append(el("code", (fields[key] || key) + " · " + JSON.stringify(prior[key] ?? null) + " → " + JSON.stringify(step[key] ?? null)));
        }
        item.append(disclosure("对照修改 · " + keys.map(key => fields[key] || key).join("、"), changes));
      }
      row.append(item);
      steps.append(row);
    }
    if (old) {
      const props = changedKeys(old, doc).filter(k => k !== "steps" && k !== "name");
      const added = changed.filter(k => k === "新增").length, modified = changed.length - added;
      const removed = old.steps.filter(s => !doc.steps.some(other => other.id === s.id));
      const reordered = old.steps.map(s => s.id).join(" ") !==
        doc.steps.filter(s => old.steps.some(before => before.id === s.id)).map(s => s.id).join(" ");
      const summary = [added && "新增 " + added + " 步", modified && "修改 " + modified + " 步",
        removed.length && "移除 " + removed.length + " 步", reordered && "步骤顺序调整"].filter(Boolean);
      body.append(el("p", summary.join(" · ") || "原有 " + old.steps.length + " 个步骤均未改动。"));
      const diff = el("div", null, "ac-stack");
      for (const key of props) {
        diff.append(el("code", (fields[key] || key) + " · " + JSON.stringify(old[key] ?? null) + " → " + JSON.stringify(doc[key] ?? null)));
      }
      if (diff.childElementCount) body.append(disclosure("对照修改 · " + props.map(key => fields[key] || key).join("、"), diff));
    }
    body.append(steps);
    for (const warning of draft.warnings || []) body.append(el("p", warning, "ac-caution"));
    body.append(disclosure("查看完整草稿", el("pre", JSON.stringify(doc, null, 2))));
  }

  async function result(view, run, spec) {
    const {dialog, body, title, footer, note, close} = view;
    const revision = Symbol();
    view.resultRevision = revision;
    const currentResult = () => view.resultRevision === revision && body.id === "agent-result" &&
      dialog.open && dashboard.hasToken();
    title.textContent = titles[run.intent] + " · " + run.name;
    body.id = "agent-result";
    body.replaceChildren();
    body.scrollTop = 0;
    title.focus();
    footer.replaceChildren();
    close.textContent = "关闭";
    say(note);
    const draft = run.result;
    window.rmgMotion?.reveal(body, "surface");
    function reviseGoal(profile) {
      if (!currentResult()) return;
      body.removeAttribute("id");
      composeView(view, {...spec, profile, profile_id:run.profile_id, refs:run.refs || spec.refs,
        mode:run.mode, goal:run.goal || spec.goal, question:draft?.kind === "needs_input" ? draft.text : ""}, "back");
    }
    const revise = button("调整需求", () => reviseGoal(spec.profile));
    const check = run.intent === "test" || run.intent === "launch";
    if (!check) footer.append(revise);
    if (run.state !== "succeeded") {
      body.append(el("strong", states[run.state]), el("p", run.error || "已停止本次调用，不会自动重新发送。"));
      if (run.diagnosis) {
        const {hint, evidence, ...details} = run.diagnosis;
        if (evidence) body.append(el("code", evidence, "ac-box"));
        if (hint && !run.error?.includes(hint)) body.append(el("p", hint, "ac-text"));
        const items = el("div", null, "ac-box");
        const labels = {stage:"阶段", code:"退出码", entry:"启动入口", target:"实际程序", username:"用户",
          environment:"环境", cwd:"工作目录", shell:"Shell", detail:"详情"};
        for (const [key, label] of Object.entries(labels)) {
          if (key === "target" && details.target === details.entry) continue;
          if (key === "detail" && details.detail === run.error) continue;
          if (details[key] != null && details[key] !== "") items.append(el("code", label + " · " + details[key]));
        }
        if (items.childElementCount) body.append(disclosure("查看启动详情", items));
      }
      if (run.state === "failed") {
        let profile = spec.profile;
        if (!profile) {
          try {
            const current = await fetchProfiles();
            if (!currentResult()) return;
            profile = current.profiles.find(item => item.id === run.profile_id);
          } catch { return; }
        }
        if (profile && !profile.builtin) {
          const edit = button("编辑启动命令", () => cli.editor(profile,
            saved => check ? dialog.close() : reviseGoal(saved)));
          footer.append(edit);
        }
        if (check && profile?.available && profile.name === run.name) {
          footer.append(button(run.intent === "launch" ? "重新测试启动" : "重新核对", () => {
            body.removeAttribute("id");
            preview(view, {...spec, profile});
          }));
        }
      }
      return;
    }
    if (run.intent === "launch") {
      body.append(el("strong", "已确认启动", "ac-success"), el("p", "测试终端已关闭，未发送需求。"));
      if (spec.profile?.available && !spec.profile.verified) {
        footer.append(button("验证回传", () => {
          body.removeAttribute("id");
          preview(view, {profile:spec.profile, intent:"test", mode:spec.profile.mode, goal:defaults.test});
        }, "primary"));
      }
      return;
    }
    if (run.intent === "test") {
      body.append(el("strong", modeNames[run.mode] + "回传验证通过", "ac-success"));
      return;
    }
    if (run.manual) body.append(el("p", "来自手动提交的终端回答，已通过格式校验。", "ac-caution"));
    if (draft?.kind !== "draft") {
      if (draft?.kind === "needs_input") {
        body.append(el("strong", "还需要你补充"));
        revise.textContent = "补充需求";
      }
      body.append(el("div", draft?.text || "未收到可展示的回答。", "ac-text"));
      return;
    }
    let original;
    if (run.intent === "edit") {
      say(note, "正在核对原任务版本…");
      try {
        original = await post("workflows/get", {id:run.refs.id});
        if (!currentResult()) return;
        if (original.revision !== run.refs.revision || original.id !== run.refs.id) {
          throw new Error("原任务已被修改。请打开最新版后重新生成，当前草稿不能覆盖它。");
        }
        say(note);
      } catch (error) {
        if (!currentResult()) return;
        say(note, error.message, "error");
        presentDraft(body, draft);
        revise.hidden = true;
        return;
      }
    }
    presentDraft(body, draft, original);
    function handoff(save) {
      if (!currentResult()) return;
      document.dispatchEvent(new CustomEvent("rmg:navigate", {detail:"operations"}));
      const detail = {
        rec:original, definition:draft.definition, bindings:draft.bindings || {},
        binding_generations:draft.binding_generations || {}
      };
      const request = new CustomEvent("rmg:agent-draft", {detail});
      if (save) request.saveRequestId = "agent-save-" + run.id;
      request.acceptDraft = () => { dialog.close(); spec.onAdopt?.(); };
      document.dispatchEvent(request);
    }
    const reviewFirst = run.intent === "reuse" || Boolean(run.refs?.ids?.length);
    footer.append(button("核对并编辑步骤", () => handoff(false), reviewFirst ? "primary" : "quiet", "agent-adopt"));
    if (reviewFirst) {
      body.append(el("p", "请先核对原记录的设备、目录和关联，再保存常用任务。", "ac-hint"));
    } else {
      say(note, original ? "将更新「" + original.name + "」第 " + original.revision +
        " 版，原运行记录保留。不会启动任务。" : "仅保存到常用任务，首次运行前再核对设备和目录。");
      footer.append(button(original ? "保存修改" : "保存为常用任务", () => handoff(true), "primary", "agent-save"));
    }
  }

  function mount(box, goal, spec, fallback) {
    goal.maxLength = 3000;
    return composer(box, goal, spec, options => {
      const view = modal("agent-run-dialog", titleOf(options));
      view.sourceGoal = goal;
      preview(view, options);
    }, fallback);
  }
  document.addEventListener("rmg:console-lock", () => {
    owners.clear();
    pending.clear();
    lastProfile = "";
    try {
      sessionStorage.removeItem(pendingKey);
      for (const key of Object.keys(sessionStorage)) if (key.startsWith("rmg.agent.owner.")) sessionStorage.removeItem(key);
    } catch { /* No session storage. */ }
  });
  window.rmgAgentRuns = {open, mount, history};
})();
