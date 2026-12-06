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
  heading.append(title, button("关闭", () => dialog.close())); dialog.append(heading);
  const feedback = node("p", "", "inline-message"); feedback.setAttribute("role", "status"); feedback.hidden = true;
  dialog.append(feedback);
  const summary = node("div", undefined, "monitor-metrics"); dialog.append(summary);
  const controls = node("div", undefined, "actions");
  const refresh = button("立即采集", () => {
    const target = selected;
    run(target, async () => { const result = await api.api(endpoint(target, "/refresh"), "POST", expected()); await api.refreshOverview(); if (selected === target) { viewingOlder = false; await load(); } return result.snapshot?.error?.message || "采集完成，已更新状态与时间线。"; });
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
  const preset = button("填入 openUBMC 常用日志", () => { logs.value = "/var/log/operation.log\n/var/log/security.log\n/var/log/app.log\n/var/log/framework.log"; });
  const save = node("button", "保存监测设置"); save.type = "submit";
  form.append(intervalLabel, enabledLabel, watchLabel, logsLabel, preset, save);
  const sources = node("div", undefined, "monitor-sources");
  const settingsView = window.rmgDetailViews.create("监测设置", settingsFeedback, form, sources);
  dialog.append(settingsView);
  const sessionTitle = node("h3", "系统登录记录"); dialog.append(sessionTitle);
  const sessionNote = node("p", "", "small"); dialog.append(sessionNote);
  const sessions = node("div", undefined, "monitor-table-wrap"); dialog.append(sessions);
  dialog.append(node("h3", "环境变化与日志时间线"));
  const timeline = node("div", undefined, "monitor-timeline"); dialog.append(timeline);
  const older = button("加载更早记录", () => loadEvents(true)); older.hidden = true; dialog.append(older);
  const download = button("导出当前已加载记录", () => {
    const text = JSON.stringify({target: selected, exported_at: new Date().toISOString(), events: renderedEvents}, null, 2);
    const url = URL.createObjectURL(new Blob([text], {type: "application/json"}));
    const link = node("a"); link.href = url; link.download = "device-events.json"; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }); dialog.append(download);
  document.body.append(dialog);
  let renderedEvents = [];

  function showFeedback(message) {
    for (const output of [feedback, settingsFeedback]) {
      output.hidden = !message;
      output.textContent = message;
    }
  }
  async function run(target, action) {
    if (!target || busy.has(target)) return;
    busy.add(target); refresh.disabled = true; save.disabled = true;
    showFeedback("正在处理，请稍候…");
    try { const message = await action(); if (selected === target) showFeedback(message || "设置已保存。"); }
    catch (error) { if (selected === target) { const message = error.message || "操作未完成，请重试。"; showFeedback(message); api.notice(message, "bad"); } }
    finally { busy.delete(target); if (selected === target) { refresh.disabled = false; save.disabled = false; } }
  }
  function label(status) {
    const snapshot = status?.snapshot || {};
    if (!snapshot.observed_at) return "尚未采集";
    if (snapshot.state === "online" && status.stale) return "数据已过期";
    return statuses[snapshot.state] || "状态待核实";
  }
  function metric(name, value) { const item = node("div"); item.append(node("span", name, "small"), node("strong", value)); summary.append(item); }
  function renderDetails(status) {
    if (!status) return;
    const last = status.snapshot || {}, snapshot = status.system_sample || last, m = snapshot.metrics || {};
    summary.replaceChildren(); metric("采集状态", last.error?.message || label(status));
    for (const [channel, title] of [["terminal", "终端入口"], ["file", "文件入口"]]) {
      const route = status.summary?.channels?.[channel];
      if (route?.last_confirmed_at || route?.error) metric(title, [route.error?.message || (route.state === "online" ? "可用" : "确认已过期"), time(route.last_confirmed_at)].join(" · "));
    }
    if (status.summary?.collection_deferred?.reason === "test_resource_busy") metric("采集暂缓", "测试占用");
    if (status.schedule?.state === "queued") metric("排队", Math.floor(status.schedule.wait_seconds) + " 秒");
    if (status.schedule?.state === "running") metric("正在采集", time(status.schedule.started_at));
    if (status.schedule?.last_scheduled_at) metric("最后调度", time(status.schedule.last_scheduled_at));
    if (status.schedule?.overdue_seconds >= 1) metric("调度滞后", Math.floor(status.schedule.overdue_seconds) + " 秒");
    if (status.schedule?.last_error) metric("采集器异常", status.schedule.last_error.code + " · " + time(status.schedule.last_error.at));
    if (snapshot.metrics_unavailable) metric("系统指标", snapshot.metrics_unavailable);
    else {
      metric("CPU", percent(m.cpu_percent)); metric("内存使用", percent(m.memory_percent)); metric("根目录可用空间", size(m.root_free_bytes));
      metric("运行时长", Number.isFinite(m.uptime_seconds) ? (m.uptime_seconds / 3600).toFixed(1) + " 小时" : "未提供");
    }
    metric("最后采集", time(last.observed_at));
    if (snapshot.observed_at && snapshot.observed_at !== last.observed_at) metric("系统样本时间", time(snapshot.observed_at));

    sessionNote.textContent = `本工具终端 ${status.local_sessions} 个，可能也出现在系统登录记录中。`;
    sessions.replaceChildren();
    const table = node("table"); const tr = node("tr"); for (const name of ["账号", "来源", "终端", "登录时间 / 标识"]) tr.append(node("th", name)); const thead = node("thead"); thead.append(tr); table.append(thead);
    const body = node("tbody");
    for (const entry of snapshot.sessions?.rows || []) { const row = node("tr"); for (const value of [entry.username, entry.source || "系统未提供", entry.terminal, entry.login_time + (entry.monitor_connection ? " · 本次监测连接" : "")]) row.append(node("td", value)); body.append(row); }
    table.append(body); sessions.append(table);
    if (!body.children.length) sessions.append(node("p", snapshot.sessions?.count === 0 ? "系统返回 0 条登录记录，统计覆盖可能不完整。" : "设备尚未提供可用的登录记录。", "empty"));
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
    older.hidden = true; download.disabled = true;
  }
  async function open(item) {
    selected = item.name; requestSerial++; revision = null; generation = item.target_generation; fingerprint = item.target_config_fingerprint;
    clearTimeline();
    for (const section of [summary, sessions, sources]) section.replaceChildren();
    sessionNote.textContent = ""; refresh.disabled = true; save.disabled = true;
    window.rmgDetailViews.setOpen(settingsView, false);
    title.textContent = selected + " · 设备状态"; showFeedback("");
    dialog.showModal(); await load(true);
  }
  async function load(settings = false) {
    const target = selected, serial = requestSerial;
    try {
      const status = await api.api(endpoint(target));
      if (serial !== requestSerial || target !== selected || !dialog.open) return;
      if (!acceptBinding(status)) return;
      renderDetails(status);
      refresh.disabled = busy.has(target); save.disabled = busy.has(target);
      if (settings) { revision = status.revision; generation = status.target_generation; fingerprint = status.target_config_fingerprint; enabled.checked = status.settings.enabled; interval.value = String(status.settings.interval); if (!interval.value) { const option = node("option", `每 ${status.settings.interval} 秒`); option.value = String(status.settings.interval); interval.append(option); interval.value = option.value; } watch.value = status.settings.watch_paths.join("\n"); logs.value = status.settings.log_paths.join("\n"); }
      if (settings || !viewingOlder) await loadEvents();
    } catch (error) { if (serial === requestSerial && target === selected) showFeedback(error.message); }
  }
  async function loadEvents(more = false) {
    if (timelineRequest === requestSerial || !selected || !dialog.open) return;
    const target = selected, serial = requestSerial; timelineRequest = serial; older.disabled = true;
    try {
      const result = await api.api(endpoint(target, "/events") + (more && nextBefore ? "?before=" + nextBefore : ""));
      if (serial !== requestSerial || target !== selected || !dialog.open) return;
      if (!acceptBinding(result)) return;
      renderedEvents = more ? [...renderedEvents, ...result.events] : result.events;
      viewingOlder = more;
      nextBefore = result.next_before; older.hidden = !nextBefore; download.disabled = !renderedEvents.length;
      timeline.replaceChildren();
      for (const event of renderedEvents) {
        const item = node("article"); const types = {log: "设备日志", log_gap: "采集范围", environment: "环境变化", session: "登录记录", connection: "连接状态", monitor: "监测设置"};
        item.append(node("span", `${time(event.observed_at)} · ${types[event.kind] || event.kind}`, "small"), node("p", event.title));
        if (event.path) item.append(node("code", event.path));
        if (event.session) item.append(node("p", `${event.session.username} · ${event.session.source || "来源未提供"} · ${event.session.terminal}`, "small"));
        if (event.kind === "environment") item.append(node("p", "检测到变化，修改者与故障因果尚未确定。", "small"));
        timeline.append(item);
      }
      if (!renderedEvents.length) timeline.append(node("p", "暂无变化记录。", "empty"));
    } catch (error) { if (serial === requestSerial && target === selected) showFeedback(error.message); }
    finally { if (timelineRequest === serial) { timelineRequest = null; older.disabled = false; } }
  }
  form.addEventListener("submit", (event) => {
    event.preventDefault(); const target = selected;
    run(target, async () => {
      const paths = (input) => input.value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
      await api.api(endpoint(target, "/configure"), "POST", {settings: {enabled: enabled.checked, interval: Number(interval.value), watch_paths: paths(watch), log_paths: paths(logs)}, expected_revision: revision, expected_generation: generation, ...expected()});
      await api.refreshOverview(); await load(true);
      if (selected === target) window.rmgDetailViews.setOpen(settingsView, false);
    });
  });
  document.addEventListener("rmg:overview", (event) => {
    if (!selected || !dialog.open) return;
    const current = (event.detail.targets || []).find(target => target.name === selected);
    if (!current || !matches(current)) { dialog.close(); return; }
    if (current.monitor?.snapshot && matches(current.monitor)) {
      renderDetails(current.monitor);
      if (revision !== null && !busy.has(selected)) { refresh.disabled = false; save.disabled = false; }
    }
    if (!current.monitor?.snapshot) load();
    else if (!viewingOlder) loadEvents();
  });
  document.addEventListener("rmg:overview-unavailable", () => {
    if (!selected || !dialog.open) return;
    summary.replaceChildren(); metric("采集状态", "管理器连接中断");
    sessionNote.textContent = "以下为上次取得的系统登录记录。";
    refresh.disabled = true; save.disabled = true;
  });
  dialog.addEventListener("close", () => {
    window.rmgDetailViews.setOpen(settingsView, false);
    selected = null; requestSerial++; clearTimeline();
  });
  window.rmgMonitor = {open};
})();
