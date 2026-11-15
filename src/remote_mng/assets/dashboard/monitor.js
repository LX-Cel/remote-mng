"use strict";
/* Device text is evidence, never HTML. This module performs no remote read until opted in. */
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
  const cards = new Map();
  const snapshots = new Map();
  const busy = new Set();
  let selected = null;
  let revision = null;
  let generation = null;
  let nextBefore = null;
  let requestSerial = 0;
  let timelineBusy = false;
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
  dialog.append(node("p", "查看设备状态、登录来源和变化记录。数据只反映采集时的观察，不用于自动判定故障责任。", "muted"));
  const feedback = node("p", "", "inline-message"); feedback.setAttribute("role", "status"); feedback.hidden = true;
  dialog.append(feedback);
  const summary = node("div", undefined, "monitor-metrics"); dialog.append(summary);
  const controls = node("div", undefined, "actions");
  const refresh = button("立即采集", () => {
    const target = selected;
    run(target, async () => { const result = await api.api(endpoint(target, "/refresh"), "POST", {}); await api.refreshOverview(); if (selected === target) { viewingOlder = false; await load(); } return result.snapshot?.error?.message || "采集完成，已更新状态与时间线。"; });
  });
  controls.append(refresh); dialog.append(controls);
  const form = node("form", undefined, "monitor-settings");
  const settingsDetails = node("details"); settingsDetails.append(node("summary", "监测设置 · 刷新频率与文件范围"));
  const enabled = node("input"); enabled.type = "checkbox";
  const enabledLabel = node("label", undefined, "check-line"); enabledLabel.append(enabled, node("span", "后台自动监测（本地管理器运行时生效）"));
  const interval = node("select"); interval.setAttribute("aria-label", "状态刷新间隔");
  for (const seconds of [5, 15, 30, 60, 300]) { const option = node("option", `每 ${seconds} 秒`); option.value = String(seconds); interval.append(option); }
  const intervalLabel = node("label", "状态刷新间隔"); intervalLabel.append(interval);
  const watch = node("textarea"); watch.rows = 3; watch.setAttribute("aria-label", "监测内容变化的文件");
  const watchLabel = node("label", "监测内容变化的文件（每行一个完整路径）"); watchLabel.append(watch);
  const logs = node("textarea"); logs.rows = 4; logs.setAttribute("aria-label", "采集日志的文件");
  const logsLabel = node("label", "采集日志的文件（每行一个完整路径）"); logsLabel.append(logs);
  const preset = button("填入 openUBMC 常用日志", () => { logs.value = "/var/log/operation.log\n/var/log/security.log\n/var/log/app.log\n/var/log/framework.log"; });
  const save = node("button", "保存监测设置"); save.type = "submit";
  form.append(enabledLabel, intervalLabel, watchLabel, logsLabel, preset,
    node("p", "每类最多 8 个普通文件。变化检测支持最大 16 MiB 的文件；日志每次最多读取每个文件的最近 8 KiB。无权限或不支持会显示具体状态。", "small"), save);
  settingsDetails.append(form); dialog.append(settingsDetails);
  const sessionTitle = node("h3", "当前登录与来源"); dialog.append(sessionTitle);
  const sessionNote = node("p", "", "small"); dialog.append(sessionNote);
  const sessions = node("div", undefined, "monitor-table-wrap"); dialog.append(sessions);
  dialog.append(node("h3", "文件与日志采集范围"));
  const sources = node("div", undefined, "monitor-sources"); dialog.append(sources);
  dialog.append(node("h3", "环境变化与日志时间线"));
  dialog.append(node("p", "按本机采集时间倒序排列，原始日志保留设备时间文字。最多保留 7 天、每台 1000 条、全部设备合计 10000 条；日志轮转或采集间断会标明。", "small"));
  const timeline = node("div", undefined, "monitor-timeline"); dialog.append(timeline);
  const older = button("加载更早记录", () => loadEvents(true)); older.hidden = true; dialog.append(older);
  const download = button("导出当前已加载记录", () => {
    const text = JSON.stringify({target: selected, exported_at: new Date().toISOString(), events: renderedEvents}, null, 2);
    const url = URL.createObjectURL(new Blob([text], {type: "application/json"}));
    const link = node("a"); link.href = url; link.download = "device-events.json"; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }); dialog.append(download);
  document.body.append(dialog);
  let renderedEvents = [];

  async function run(target, action) {
    if (!target || busy.has(target)) return;
    busy.add(target); renderCard(target); refresh.disabled = true; save.disabled = true;
    feedback.hidden = false; feedback.textContent = "正在处理，请稍候…";
    try { const message = await action(); if (selected === target) feedback.textContent = message || "设置已保存。"; }
    catch (error) { feedback.textContent = error.message || "操作未完成，请重试。"; api.notice(feedback.textContent, "bad"); }
    finally { busy.delete(target); renderCard(target); refresh.disabled = false; save.disabled = false; }
  }
  function label(status) {
    const snapshot = status?.snapshot || {};
    if (!snapshot.observed_at) return "尚未采集";
    if (snapshot.state === "online" && status.stale) return "数据已过期";
    return statuses[snapshot.state] || "状态待核实";
  }
  function renderCard(target) {
    const card = cards.get(target); if (!card) return;
    const status = snapshots.get(target); const snapshot = status?.snapshot || {};
    card.badge.textContent = label(status);
    card.badge.className = "badge " + (snapshot.state === "online" && !status.stale ? "ok" : "neutral");
    card.note.textContent = snapshot.error?.message || (snapshot.observed_at ? time(snapshot.observed_at) : "");
    card.note.hidden = !card.note.textContent;
    const count = snapshot.sessions?.count;
    card.detail.textContent = `系统登录记录：${Number.isInteger(count) ? count + " 条（可能不完整）" : "暂不可用"} · 本工具终端：${status?.local_sessions || 0} 个`;
    card.toggle.textContent = busy.has(target) ? "处理中…" : status?.settings?.enabled ? "暂停监测" : "开启监测";
    card.toggle.disabled = busy.has(target) || !status;
    if (selected === target && dialog.open) renderDetails(status);
  }
  function card(target) {
    if (!cards.has(target)) {
      const root = node("section", undefined, "device-monitor");
      const row = node("div", undefined, "row-top"); const badge = node("span", "尚未采集", "badge");
      row.append(node("strong", "实时状态"), badge);
      const note = node("p", "", "small"); const detail = node("p", "", "small");
      const actions = node("div", undefined, "actions");
      const toggle = button("开启监测", () => run(target, async () => {
        const current = await api.api(endpoint(target));
        await api.api(endpoint(target, "/configure"), "POST", {settings: {enabled: !current.settings.enabled}, expected_revision: current.revision, expected_generation: current.target_generation});
        await api.refreshOverview();
      }));
      actions.append(toggle, button("状态、来源与时间线", () => open(target)));
      root.append(row, note, detail, actions); cards.set(target, {root, badge, note, detail, toggle});
    }
    renderCard(target); return cards.get(target).root;
  }
  function metric(name, value) { const item = node("div"); item.append(node("span", name, "small"), node("strong", value)); summary.append(item); }
  function renderDetails(status) {
    if (!status) return;
    const snapshot = status.snapshot || {}; const m = snapshot.metrics || {};
    summary.replaceChildren(); metric("采集状态", label(status)); metric("CPU", percent(m.cpu_percent));
    metric("内存使用", percent(m.memory_percent)); metric("根目录可用空间", size(m.root_free_bytes));
    metric("运行时长", Number.isFinite(m.uptime_seconds) ? (m.uptime_seconds / 3600).toFixed(1) + " 小时" : "未提供");
    metric("最后采集", time(snapshot.observed_at));
    if (snapshot.error) { feedback.hidden = false; feedback.textContent = snapshot.error.message; }
    sessionNote.textContent = `本工具终端 ${status.local_sessions} 个（可能与下表重叠）。系统记录可能遗漏无终端连接，0 条记录不证明无人使用；共用 root 无法可靠识别真实人数。`;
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
  async function open(target) {
    selected = target; requestSerial++; revision = null; generation = null; nextBefore = null; viewingOlder = false; renderedEvents = []; timeline.replaceChildren();
    settingsDetails.open = false; title.textContent = target + " · 设备状态"; feedback.hidden = true;
    dialog.showModal(); await load(true);
  }
  async function load(settings = false) {
    const target = selected, serial = requestSerial;
    try {
      const status = await api.api(endpoint(target));
      if (serial !== requestSerial || target !== selected || !dialog.open) return;
      snapshots.set(target, status); renderDetails(status);
      if (settings) { revision = status.revision; generation = status.target_generation; enabled.checked = status.settings.enabled; interval.value = String(status.settings.interval); if (!interval.value) { const option = node("option", `每 ${status.settings.interval} 秒`); option.value = String(status.settings.interval); interval.append(option); interval.value = option.value; } watch.value = status.settings.watch_paths.join("\n"); logs.value = status.settings.log_paths.join("\n"); }
      await loadEvents();
    } catch (error) { feedback.hidden = false; feedback.textContent = error.message; }
  }
  async function loadEvents(more = false) {
    if (timelineBusy || !selected || !dialog.open) return;
    const target = selected, serial = requestSerial; timelineBusy = true; older.disabled = true;
    try {
      const result = await api.api(endpoint(target, "/events") + (more && nextBefore ? "?before=" + nextBefore : ""));
      if (serial !== requestSerial || target !== selected || !dialog.open) return;
      renderedEvents = more ? [...renderedEvents, ...result.events] : result.events;
      viewingOlder = more;
      nextBefore = result.next_before; older.hidden = !nextBefore;
      timeline.replaceChildren();
      for (const event of renderedEvents) {
        const item = node("article"); const types = {log: "设备日志", log_gap: "采集范围", environment: "环境变化", session: "登录记录", connection: "连接状态", monitor: "监测设置"};
        item.append(node("span", `${time(event.observed_at)} · ${types[event.kind] || event.kind}`, "small"), node("p", event.title));
        if (event.path) item.append(node("code", event.path));
        if (event.session) item.append(node("p", `${event.session.username} · ${event.session.source || "来源未提供"} · ${event.session.terminal}`, "small"));
        if (event.kind === "environment") item.append(node("p", "检测到变化，修改者与故障因果尚未确定。", "small"));
        timeline.append(item);
      }
      if (!renderedEvents.length) timeline.append(node("p", "暂无记录。开启监测或点击“立即采集”建立首次观察。", "empty"));
    } catch (error) { feedback.hidden = false; feedback.textContent = error.message; }
    finally { timelineBusy = false; older.disabled = false; }
  }
  form.addEventListener("submit", (event) => {
    event.preventDefault(); const target = selected;
    run(target, async () => {
      const paths = (input) => input.value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
      await api.api(endpoint(target, "/configure"), "POST", {settings: {enabled: enabled.checked, interval: Number(interval.value), watch_paths: paths(watch), log_paths: paths(logs)}, expected_revision: revision, expected_generation: generation});
      await api.refreshOverview(); await load(true); settingsDetails.open = false;
    });
  });
  document.addEventListener("rmg:overview", (event) => {
    const names = new Set();
    for (const target of event.detail.targets || []) { names.add(target.name); if (target.monitor) snapshots.set(target.name, target.monitor); renderCard(target.name); }
    for (const target of cards.keys()) if (!names.has(target)) { cards.delete(target); snapshots.delete(target); }
    if (selected && !names.has(selected)) dialog.close();
    if (selected && dialog.open && !viewingOlder) loadEvents();
  });
  dialog.addEventListener("close", () => { selected = null; requestSerial++; });
  window.rmgMonitor = {card, open};
})();
