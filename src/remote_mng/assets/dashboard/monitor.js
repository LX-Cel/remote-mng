"use strict";
/* The dialog reads local observations. Only the explicit refresh action requests a remote sample. */
(() => {
  const api = window.rmgDashboard;
  if (!api) return;
  const node = (tag, text, cls) => {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = String(text);
    if (cls) element.className = cls;
    return element;
  };
  const time = (value) => value ? new Date(value * 1000).toLocaleString() : "尚未采集";
  const size = (value) => Number.isFinite(value) ? value >= 1073741824 ? (value / 1073741824).toFixed(1) + " GiB" : (value / 1048576).toFixed(1) + " MiB" : "未提供";
  const percent = (value) => Number.isFinite(value) ? value.toFixed(1) + "%" : "未提供";
  const statuses = {online: "在线 · 采集成功", unreachable: "连接不可达", auth_required: "需要检查登录信息", unverified: "状态待核实", unknown: "尚未采集"};
  const busy = new Set();
  let selected = null;
  let revision = null;
  let generation = null;
  let fingerprint = null;
  let nextBefore = null;
  let requestSerial = 0;
  let timelineRequest = null;
  let viewingOlder = false;
  const endpoint = (target, suffix = "") => "targets/" + encodeURIComponent(target) + "/monitor" + suffix;
  function button(label, handler, cls = "quiet") {
    const result = node("button", label, cls); result.type = "button";
    result.addEventListener("click", handler);
    return result;
  }
  const dialog = node("dialog", undefined, "monitor-dialog");
  dialog.id = "monitor-dialog";
  dialog.setAttribute("aria-labelledby", "monitor-title");
  const heading = node("div", undefined, "dialog-heading");
  const title = node("h2", "设备状态"); title.id = "monitor-title";
  heading.append(title, button("关闭", dismiss)); dialog.append(heading);
  dialog.addEventListener("cancel", event => { event.preventDefault(); void dismiss(); });
  api.onBackdropClick?.(dialog, dismiss);
  const feedback = node("p", "", "inline-message"); feedback.setAttribute("role", "status"); feedback.hidden = true;
  dialog.append(feedback);
  const summary = node("div", undefined, "monitor-metrics"); dialog.append(summary);
  const controls = node("div", undefined, "actions");
  const refresh = button("立即采集", () => {
    const target = selected, serial = requestSerial;
    run(target, "正在采集设备状态…", async () => {
      const result = await api.api(endpoint(target, "/refresh"), "POST", expected());
      await api.refreshOverview();
      if (serial === requestSerial && dialog.open) await load();
      return result.snapshot?.error?.message || "采集完成。";
    });
  });
  controls.append(refresh); dialog.append(controls);
  const form = node("form", undefined, "monitor-settings");
  const settingsFeedback = node("p", "", "inline-message");
  settingsFeedback.setAttribute("role", "status");
  settingsFeedback.hidden = true;
  const enabled = node("input"); enabled.type = "checkbox";
  const enabledLabel = node("label", undefined, "check-line"); enabledLabel.append(enabled, node("span", "跟踪指定文件和日志"));
  const interval = node("select"); interval.setAttribute("aria-label", "状态刷新间隔");
  for (const seconds of [5, 15, 30, 60, 300]) { const option = node("option", `每 ${seconds} 秒`); option.value = String(seconds); interval.append(option); }
  const intervalLabel = node("label", "状态刷新间隔"); intervalLabel.append(interval);
  const watch = node("textarea"); watch.rows = 3; watch.setAttribute("aria-label", "监测内容变化的文件");
  const watchLabel = node("label", "监测内容变化的文件（每行一个完整路径）"); watchLabel.append(watch);
  const logs = node("textarea"); logs.rows = 4; logs.setAttribute("aria-label", "采集日志的文件");
  const logsLabel = node("label", "采集日志的文件（每行一个完整路径）"); logsLabel.append(logs);
  const paths = input => input.value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  const defaults = ["operation", "security", "app", "framework"].map(name => "/var/log/" + name + ".log");
  function missing() {
    const existing = new Set(paths(logs));
    return defaults.filter(path => !existing.has(path));
  }
  let presetBefore = null, saved = null;
  const preset = button("添加 openUBMC 常用日志", () => {
    if (presetBefore !== null) {
      logs.value = presetBefore;
      presetBefore = null;
    } else {
      const additions = missing();
      if (paths(logs).length + additions.length > 8) {
        showFeedback("最多采集 8 个日志文件。请先移除不需要的路径。");
        logs.focus();
        return;
      }
      presetBefore = logs.value;
      logs.value = [...paths(logs), ...additions].join("\n");
    }
    updateForm();
    window.rmgMotion?.reveal(logs, "status");
  });
  const save = node("button", "保存监测设置"); save.type = "submit";
  const reset = button("还原设置", () => {
    loadForm(saved);
    interval.focus();
    window.rmgMotion?.reveal(form, "status");
  });
  const tracking = node("div", undefined, "monitor-tracking");
  tracking.append(watchLabel, logsLabel, preset);
  const actions = node("div", undefined, "actions"); actions.append(save, reset);
  form.append(intervalLabel, enabledLabel, tracking, actions);
  const sources = node("div", undefined, "monitor-sources");
  const settingsView = window.rmgDetailViews.create("监测设置", settingsFeedback, form, sources);
  const settingsButton = window.rmgDetailViews.trigger(settingsView);
  const settings = () => ({enabled: enabled.checked, interval: Number(interval.value),
    watch_paths: paths(watch), log_paths: paths(logs)});
  const dirty = () => saved !== null && JSON.stringify(saved) !== JSON.stringify(settings());
  function updateForm() {
    const changed = dirty(), pending = busy.has(selected);
    tracking.hidden = !enabled.checked;
    preset.hidden = presetBefore === null && !missing().length;
    preset.textContent = presetBefore === null ? "添加 openUBMC 常用日志" : "撤销添加";
    reset.hidden = !changed;
    save.disabled = !changed || refresh.disabled || pending;
    settingsButton.disabled = !saved;
    settingsButton.textContent = changed ? "监测设置 · 未保存" : "监测设置";
    for (const input of [enabled, interval, watch, logs, preset, reset]) input.disabled = pending;
  }
  function loadForm(data) {
    enabled.checked = data.enabled;
    interval.value = String(data.interval);
    if (!interval.value) {
      const option = node("option", `每 ${data.interval} 秒`);
      option.value = String(data.interval); interval.append(option); interval.value = option.value;
    }
    watch.value = data.watch_paths.join("\n");
    logs.value = data.log_paths.join("\n");
    presetBefore = null;
    saved = settings();
    updateForm();
  }
  form.addEventListener("input", event => {
    if (event.target === logs) presetBefore = null;
    updateForm();
    if (event.target === enabled && enabled.checked) window.rmgMotion?.reveal(tracking);
  });
  async function dismiss() {
    const serial = requestSerial;
    if (dirty() && !await api.confirm("关闭后会丢失 " + selected +
      " 的监测设置草稿。已保存的设置保持不变。", {title:"放弃监测设置？", acceptLabel:"放弃修改", cancelLabel:"继续编辑"})) {
      if (serial === requestSerial && dialog.open) window.rmgDetailViews.setOpen(settingsView, true);
      return;
    }
    if (serial === requestSerial && dialog.open) dialog.close();
  }
  document.addEventListener("rmg:check-console-lock", event => { event.detail.dirty ||= dialog.open && dirty(); });
  window.addEventListener("beforeunload", event => {
    if (dialog.open && dirty() && !api.isLocking?.()) { event.preventDefault(); event.returnValue = ""; }
  });
  dialog.append(settingsView);
  const sessionTitle = node("h3", "系统登录记录"); dialog.append(sessionTitle);
  const sessionNote = node("p", "", "small"); dialog.append(sessionNote);
  const sessions = node("div", undefined, "monitor-table-wrap"); dialog.append(sessions);
  dialog.append(node("h3", "环境变化与日志时间线"));
  const timeline = node("div", undefined, "monitor-timeline"); dialog.append(timeline);
  const older = button("加载更早记录", () => loadEvents(true)); older.hidden = true; dialog.append(older);
  const latest = button("回到最新记录", () => loadEvents(false, true)); latest.hidden = true; dialog.append(latest);
  const download = button("导出当前已加载记录", () => {
    const text = JSON.stringify({target: selected, exported_at: new Date().toISOString(), events: renderedEvents}, null, 2);
    const url = URL.createObjectURL(new Blob([text], {type: "application/json"}));
    const link = node("a"); link.href = url; link.download = "device-events.json"; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }); dialog.append(download);
  document.body.append(dialog);
  let renderedEvents = [];

  function showFeedback(message) {
    const active = window.rmgDetailViews.isOpen(settingsView) ? settingsFeedback : feedback;
    for (const output of [feedback, settingsFeedback]) {
      const text = output === active ? message : "";
      if (output.textContent === text) continue;
      output.hidden = !text;
      output.textContent = text;
      if (text) window.rmgMotion?.reveal(output, "status");
    }
  }
  async function run(target, progress, action) {
    if (!target || busy.has(target)) return;
    const serial = requestSerial;
    const current = () => requestSerial === serial && dialog.open;
    busy.add(target); refresh.disabled = true; updateForm();
    showFeedback(progress);
    try { const message = await action(); if (current()) showFeedback(message || "监测设置已保存。"); }
    catch (error) { if (current()) showFeedback(error.message || "操作未完成，请重试。"); }
    finally {
      busy.delete(target);
      if (current()) { refresh.disabled = false; updateForm(); }
      else if (selected === target && dialog.open) void load(!dirty());
    }
  }
  function label(status) {
    const snapshot = status?.snapshot || {};
    if (!snapshot.observed_at) return "尚未采集";
    if (snapshot.state === "online" && status.stale) return "数据已过期";
    return statuses[snapshot.state] || "状态待核实";
  }
  let sessionKey = "", sourcesKey = "";
  function metric(name, value) { const item = node("div"); item.append(node("span", name, "small"), node("strong", value)); summary.append(item); }
  function renderDetails(status) {
    if (!status) return;
    const last = status.snapshot || {}, snapshot = status.system_sample || last, m = snapshot.metrics || {};
    let count = 0;
    function updateMetric(name, value) {
      const item = summary.children[count++];
      if (!item) return metric(name, value);
      const [key, data] = item.children;
      if (key.textContent !== name) key.textContent = name;
      if (data.textContent === value) return;
      data.textContent = value;
      if (["CPU", "内存使用", "根目录可用空间", "采集状态"].includes(name)) window.rmgMotion?.reveal(data, "status");
    }
    updateMetric("采集状态", last.error?.message || label(status));
    for (const [channel, title] of [["terminal", "终端入口"], ["file", "文件入口"]]) {
      const route = status.summary?.channels?.[channel];
      if (route?.last_confirmed_at || route?.error) updateMetric(title, [route.error?.message || (route.state === "online" ? "可用" : "确认已过期"), time(route.last_confirmed_at)].join(" · "));
    }
    if (status.summary?.collection_deferred?.reason === "test_resource_busy") updateMetric("采集暂缓", "测试占用");
    if (status.schedule?.state === "queued") updateMetric("排队", Math.floor(status.schedule.wait_seconds) + " 秒");
    if (status.schedule?.state === "running") updateMetric("正在采集", time(status.schedule.started_at));
    if (status.schedule?.last_scheduled_at) updateMetric("最后调度", time(status.schedule.last_scheduled_at));
    if (status.schedule?.overdue_seconds >= 1) updateMetric("调度滞后", Math.floor(status.schedule.overdue_seconds) + " 秒");
    if (status.schedule?.last_error) updateMetric("采集器异常", status.schedule.last_error.code + " · " + time(status.schedule.last_error.at));
    if (snapshot.metrics_unavailable) updateMetric("系统指标", snapshot.metrics_unavailable);
    else {
      updateMetric("CPU", percent(m.cpu_percent)); updateMetric("内存使用", percent(m.memory_percent)); updateMetric("根目录可用空间", size(m.root_free_bytes));
      updateMetric("运行时长", Number.isFinite(m.uptime_seconds) ? (m.uptime_seconds / 3600).toFixed(1) + " 小时" : "未提供");
    }
    updateMetric("最后采集", time(last.observed_at));
    if (snapshot.observed_at && snapshot.observed_at !== last.observed_at) updateMetric("系统样本时间", time(snapshot.observed_at));

    while (summary.children.length > count) summary.children[count].remove();
    const note = status.local_sessions ? `本工具终端 ${status.local_sessions} 个，可能也出现在系统登录记录中。` : "";
    if (sessionNote.textContent !== note) sessionNote.textContent = note;
    sessionNote.hidden = !note;
    const sourcesSignature = JSON.stringify([snapshot.files, snapshot.log_sources]);
    if (sourcesSignature !== sourcesKey) {
      sourcesKey = sourcesSignature;
      renderSources(snapshot);
    }
    const key = JSON.stringify(snapshot.sessions || {});
    if (sessionKey === key) return;
    sessionKey = key;
    sessions.replaceChildren();
    const table = node("table"); const tr = node("tr"); for (const name of ["账号", "来源", "终端", "登录时间 / 标识"]) tr.append(node("th", name)); const thead = node("thead"); thead.append(tr); table.append(thead);
    const body = node("tbody");
    for (const entry of snapshot.sessions?.rows || []) { const row = node("tr"); for (const value of [entry.username, entry.source || "系统未提供", entry.terminal, entry.login_time + (entry.monitor_connection ? " · 本次监测连接" : "")]) row.append(node("td", value)); body.append(row); }
    if (body.children.length) { table.append(body); sessions.append(table); }
    if (!body.children.length) sessions.append(node("p", snapshot.sessions?.count === 0 ? "系统返回 0 条登录记录，统计覆盖可能不完整。" : "设备尚未提供可用的登录记录。", "empty"));
  }
  function renderSources(snapshot) {
    sources.replaceChildren();
    for (const file of snapshot.files || []) sources.append(node("p", `${file.path} · ${file.state === "available" ? "已建立内容对照" : "不可读、不支持或超出大小限制"}`, "small"));
    for (const log of snapshot.log_sources || []) sources.append(node("p", `${log.path} · ${log.state === "ok" ? "采集中" : log.state === "changed_during_read" ? "读取期间变化，下次重试" : "不可读或命令不支持"}`, "small"));
  }
  function expected() {
    return generation && fingerprint ? {expected_generation: generation, expected_config_fingerprint: fingerprint} : {};
  }
  function matches(status) {
    return (!status.target || status.target === selected) && (!generation || status.target_generation === generation) &&
      (!fingerprint || status.target_config_fingerprint === fingerprint);
  }
  function acceptBinding(result) {
    if (matches(result)) return true;
    dialog.close(); api.notice("设备配置已变化，请从设备列表重新打开。", "bad"); return false;
  }
  function clearTimeline() {
    nextBefore = null; viewingOlder = false; renderedEvents = []; timeline.replaceChildren();
    older.hidden = latest.hidden = download.hidden = download.disabled = true;
    timeline.scrollTop = 0;
  }
  async function open(item) {
    selected = item.name; requestSerial++; revision = null; generation = item.target_generation; fingerprint = item.target_config_fingerprint;
    clearTimeline();
    saved = null;
    sessionKey = sourcesKey = "";
    for (const section of [summary, sessions, sources]) section.replaceChildren();
    sessionNote.textContent = ""; refresh.disabled = true; updateForm();
    window.rmgDetailViews.setOpen(settingsView, false);
    title.textContent = selected + " · 设备状态"; showFeedback("正在读取设备状态…");
    dialog.showModal(); await load(true);
  }
  async function load(withSettings = false) {
    const target = selected, serial = requestSerial;
    try {
      const status = await api.api(endpoint(target));
      if (serial !== requestSerial || target !== selected || !dialog.open) return;
      if (!acceptBinding(status)) return;
      renderDetails(status);
      refresh.disabled = busy.has(target);
      if (withSettings && !dirty()) {
        revision = status.revision; generation = status.target_generation; fingerprint = status.target_config_fingerprint;
        loadForm(status.settings);
        showFeedback("");
      } else updateForm();
      if (!viewingOlder) await loadEvents();
    } catch (error) { if (serial === requestSerial && target === selected) showFeedback(error.message); }
  }
  async function loadEvents(more = false, jump = false) {
    if (timelineRequest === requestSerial || !selected || !dialog.open) return;
    const target = selected, serial = requestSerial; timelineRequest = serial;
    older.disabled = latest.disabled = true;
    if (more || jump) timeline.setAttribute("aria-busy","true");
    try {
      const result = await api.api(endpoint(target, "/events") + (more && nextBefore ? "?before=" + nextBefore : ""));
      if (serial !== requestSerial || target !== selected || !dialog.open) return;
      if (!acceptBinding(result)) return;
      if (!more && !jump && timeline.children.length) {
        if (JSON.stringify(result.events) === JSON.stringify(renderedEvents)) return;
        // Do not replace the text underneath someone reading older records.
        const selection = window.getSelection?.();
        if (timeline.scrollTop > 0 || selection && !selection.isCollapsed && timeline.contains(selection.anchorNode)) {
          latest.hidden = false;
          return;
        }
      }
      renderedEvents = more ? [...renderedEvents, ...result.events] : result.events;
      viewingOlder = more;
      nextBefore = result.next_before; older.hidden = !nextBefore; latest.hidden = !more;
      download.hidden = download.disabled = !renderedEvents.length;
      if (!more) { timeline.replaceChildren(); timeline.scrollTop = 0; }
      const first = timeline.children.length;
      for (const event of result.events) {
        const item = node("article"); const types = {log: "设备日志", log_gap: "采集范围", environment: "环境变化", session: "登录记录", connection: "连接状态", monitor: "监测设置"};
        item.append(node("span", `${time(event.observed_at)} · ${types[event.kind] || event.kind}`, "small"), node("p", event.title));
        if (event.path) item.append(node("code", event.path));
        if (event.session) item.append(node("p", `${event.session.username} · ${event.session.source || "来源未提供"} · ${event.session.terminal}`, "small"));
        if (event.kind === "environment") item.append(node("p", "检测到变化，修改者与故障因果尚未确定。", "small"));
        timeline.append(item);
      }
      if (!renderedEvents.length) timeline.append(node("p", "暂无变化记录。", "empty"));
      if (result.events.length) {
        const item = timeline.children[first];
        if (more || jump) { item.tabIndex = -1; item.focus(); }
        window.rmgMotion?.reveal(item, "status");
      }
    } catch (error) { if (serial === requestSerial && target === selected) showFeedback(error.message); }
    finally {
      if (timelineRequest === serial) {
        timelineRequest = null;
        older.disabled = latest.disabled = false;
        timeline.removeAttribute("aria-busy");
      }
    }
  }
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (save.disabled || !dialog.open) return;
    const target = selected, serial = requestSerial;
    run(target, "正在保存监测设置…", async () => {
      const result = await api.api(endpoint(target, "/configure"), "POST", {
        settings: settings(), expected_revision: revision, expected_generation: generation, ...expected(),
      });
      if (serial === requestSerial && dialog.open && acceptBinding(result)) {
        revision = result.revision;
        loadForm(result.settings);
        window.rmgDetailViews.setOpen(settingsView, false);
      }
      await api.refreshOverview();
    });
  });
  document.addEventListener("rmg:overview", (event) => {
    if (!selected || !dialog.open) return;
    const current = (event.detail.targets || []).find(target => target.name === selected);
    if (!current || !matches(current)) { dialog.close(); return; }
    if (current.monitor?.snapshot && matches(current.monitor)) {
      renderDetails(current.monitor);
      if (revision !== null && !busy.has(selected) && refresh.disabled) { refresh.disabled = false; updateForm(); }
    }
    if (!current.monitor?.snapshot) load();
    else if (!viewingOlder) loadEvents();
  });
  document.addEventListener("rmg:overview-unavailable", () => {
    if (!selected || !dialog.open) return;
    summary.replaceChildren(); metric("采集状态", "管理器连接中断");
    sessionNote.textContent = "以下为上次取得的系统登录记录。";
    sessionNote.hidden = false;
    refresh.disabled = true; save.disabled = true;
  });
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    window.rmgDetailViews.setOpen(settingsView, false);
    selected = saved = presetBefore = null;
    watch.value = logs.value = "";
    requestSerial++; clearTimeline();
  });
  window.rmgMonitor = {open};
})();
