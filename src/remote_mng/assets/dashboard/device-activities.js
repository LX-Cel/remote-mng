"use strict";

window.rmgDeviceActivities = function ({dashboard, node, button, targets, selectedTarget, navigate, timestamp}) {
  const $ = id => document.getElementById(id);
  const panel = $("device-activities"), list = $("activity-list"), picker = $("activity-target");
  const opener = $("open-device-activities"), limit = 25;
  const names = {command: "命令", job: "后台作业", session: "终端", transfer: "文件传输", test: "测试", workflow: "工作流"};
  const groups = {active: "进行中", attention: "需核实或处理", finished: "已结束"};
  const states = {superseded: "已有更新的作业记录", pending: "待执行", queued: "已排队", running: "执行中", open: "已连接", closed: "已关闭",
    disconnected: "已断开", failed: "失败", succeeded: "成功", completed: "已完成", cancelled: "已取消",
    unknown: "结果待核实", needs_attention: "需要处理", submitted: "已提交", observed: "已取得结果",
    rejected: "未执行", waiting: "等待确认", stopped: "已停止", skipped: "已跳过", partial: "部分完成"};
  const sourceKinds = {agent: "Agent", console: "控制台", cli: "本机终端", unknown: "来源未知"};
  const targetValue = item => JSON.stringify([item.name, item.target_generation]);
  let pickerSignature = "", origin = opener, offset = 0, page = null, rendered = "", request = null, debounce = null;
  let view = "overview", host = "devices";
  const taskOpener = $("task-activities");
  const sessionOpener = $("session-activities");
  const fileCache = $("activity-file-cache");

  function updateTargets(selected = picker.value) {
    const available = new Map(targets().filter(item => item.target_generation).map(item => [targetValue(item), item.name]));
    if (selected && !available.has(selected)) {
      const [name, generation] = JSON.parse(selected);
      available.set(selected, name + (generation ? "（历史设备）" : "（含同名历史）"));
    }
    const signature = JSON.stringify([...available]);
    if (signature !== pickerSignature) {
      pickerSignature = signature;
      picker.replaceChildren(new Option("全部设备（含历史）", ""));
      for (const [key, label] of available) picker.add(new Option(label, key));
    }
    picker.value = selected;
  }

  function renderRow(item) {
    const row = node("article", null, "activity-row");
    row.dataset.activityId = item.id;
    row.dataset.activityKind = item.kind;
    const kind = item.kind === "transfer" ? ({upload: "上传", download: "下载"}[item.direction] || names.transfer)
      : names[item.kind] || item.kind;
    const info = node("div"), name = item.label ? kind + " · " + item.label : kind;
    const device = item.targets?.length ? [...new Set(item.targets.map(entry => entry.target))].join("、") : item.target;
    info.append(node("strong", [device, name].filter(Boolean).join(" · ")));
    const source = item.source || {}, type = sourceKinds[source.kind] || "来源未知";
    const identity = source.name && source.name !== type ? source.name : source.id;
    const sourceName = identity ? type + " · " + identity : type;
    const time = item.kind === "job" && item.observed_at ? "作业确认于 " + timestamp(item.observed_at)
      : timestamp(item.updated_at || item.created_at);
    const state = item.kind === "job" && item.status_group === "attention" && !item.observed_at && ["running", "pending"].includes(item.state)
      ? "远端状态待确认" : states[item.state] || item.state || groups[item.status_group];
    info.append(node("p", [state, sourceName, time].join(" · ")));
    const detail = node("details");
    detail.append(node("summary", "记录编号"));
    for (const [label, value] of [["操作", item.id], ["请求", item.request_id], ["来源", source.id],
      ["作业", item.job_id], ["关联终端", item.session_id !== item.id && item.session_id],
      ["设备标识", item.target_generation]]) {
      if (value) detail.append(node("p", label + " · " + value));
    }
    info.append(detail);
    row.append(info);
    if (item.kind === "session") row.append(button("查看终端", () =>
      document.dispatchEvent(new CustomEvent("rmg:select-session", {detail: {id: item.session_id || item.id}}))));
    if (item.kind === "command") row.append(button("查看输出", async () => {
      if (await navigate("tasks")) await dashboard.selectOperation(item.id, [device, name].filter(Boolean).join(" · "));
    }));
    if (item.kind === "job" && item.job_id && item.target_generation) row.append(button("读取作业日志", async () => {
      if (await navigate("tasks")) await dashboard.selectJob(item.target, item.job_id, item.target_generation);
    }));
    if (item.kind === "transfer") {
      const trigger = button("查看传输详情", () => {
        const detail = {id: item.id, target: item.target, trigger, restoreFocus: () => {
          if (view !== host || panel.hidden) return $("page-heading");
          const current = [...list.children].find(row => row.dataset.activityKind === "transfer" && row.dataset.activityId === item.id);
          return current?.querySelector('button[aria-haspopup="dialog"]') || $("activity-heading");
        }};
        if (item.record_kind === "console_file_request") detail.request_id = item.request_id;
        document.dispatchEvent(new CustomEvent("rmg:transfer-history", {detail}));
      });
      trigger.setAttribute("aria-haspopup", "dialog");
      row.append(trigger);
    }
    if (item.kind === "test" || item.kind === "workflow") row.append(button("查看运行", async () => {
      const test = item.kind === "test";
      if (await navigate(test ? "testing" : "operations"))
        document.dispatchEvent(new CustomEvent(test ? "rmg:select-test" : "rmg:select-workflow-run", {detail: {id: item.id}}));
    }));
    return row;
  }

  function showPage(result) {
    page = result;
    const rows = result.items;
    $("activity-count").textContent = result.total ? "共 " + result.total + " 条操作" : "没有匹配的操作记录";
    const signature = JSON.stringify(rows);
    if (signature !== rendered) {
      const keyOf = (kind, id) => JSON.stringify([kind, id]);
      const old = new Map([...list.children].map(row => [keyOf(row.dataset.activityKind, row.dataset.activityId), row]));
      // Keep expanded identifiers and keyboard focus as other Agents update their records.
      for (const [index, item] of rows.entries()) {
        const recordKey = keyOf(item.kind, item.id);
        let row = old.get(recordKey);
        const key = JSON.stringify(item);
        if (!row || row.dataset.content !== key) {
          const next = renderRow(item);
          next.dataset.content = key;
          if (row) {
            next.querySelector("details").open = row.querySelector("details").open;
            const focus = row.contains(document.activeElement) ? document.activeElement.tagName : "";
            row.replaceWith(next);
            if (focus) next.querySelector(focus)?.focus({preventScroll: true});
          }
          row = next;
        }
        if (list.children[index] !== row) list.insertBefore(row, list.children[index] || null);
        old.delete(recordKey);
      }
      for (const row of old.values()) row.remove();
      rendered = signature;
    }
    $("activity-pager").hidden = result.total <= limit;
    $("activity-page").textContent = Math.floor(offset / limit) + 1 + " / " + Math.max(1, Math.ceil(result.total / limit));
    $("activity-prev").disabled = offset === 0;
    $("activity-next").disabled = result.next_offset == null;
  }

  function cancelRead() {
    clearTimeout(debounce); debounce = null;
    request?.abort(); request = null;
  }

  async function refresh() {
    if (view !== host || panel.hidden || request || debounce || document.hidden || !dashboard.hasToken()) return;
    const controller = new AbortController();
    request = controller;
    const timeout = setTimeout(() => controller.abort(), 5000);
    const query = new URLSearchParams({offset, limit});
    const period = Number($("activity-period").value);
    if (period > 0) query.set("since", Math.floor(Date.now() / 1000) - period);
    if (picker.value) {
      const [name, generation] = JSON.parse(picker.value);
      query.set("target", name);
      if (generation) query.set("target_generation", generation);
    }
    for (const key of ["source", "state", "kind", "query"]) {
      const value = $("activity-" + key).value.trim();
      if (value) query.set(key, value);
    }
    try {
      const result = await dashboard.api("activities?" + query, "GET", {}, {}, false, controller.signal);
      if (request !== controller || !dashboard.hasToken()) return;
      $("activity-error").hidden = true;
      if (offset && offset >= result.total) {
        offset = Math.max(0, Math.floor((result.total - 1) / limit) * limit);
        reload();
      } else showPage(result);
    } catch (error) {
      if (request !== controller || !dashboard.hasToken()) return;
      $("activity-count").textContent = page ? "上次读取共 " + page.total + " 条操作" : "操作记录待确认";
      $("activity-error").textContent = controller.signal.aborted ? "读取超时，可刷新重试。" : "读取失败，可刷新重试。";
      $("activity-error").hidden = false;
    } finally {
      clearTimeout(timeout);
      if (request === controller) request = null;
    }
  }

  function reload(delay = 0) {
    cancelRead();
    page = null; rendered = ""; list.replaceChildren();
    const transfers = $("activity-kind").value === "transfer";
    fileCache.hidden = !transfers;
    $("activity-query").placeholder = transfers ? "文件名、远端路径或编号" : "设备名、操作或请求编号";
    $("activity-error").hidden = true; $("activity-pager").hidden = true;
    $("activity-count").textContent = "正在查找操作…";
    if (delay) debounce = setTimeout(() => { debounce = null; refresh(); }, delay);
    else refresh();
  }

  function open(item, kind, trigger = opener, state = kind ? "active" : "") {
    origin = trigger;
    host = view === "tasks" || view === "sessions" ? view : "devices";
    $({tasks: "task-activity-position", sessions: "session-activity-position", devices: "device-activity-position"}[host]).after(panel);
    panel.hidden = false;
    opener.setAttribute("aria-expanded", String(host === "devices"));
    taskOpener.setAttribute("aria-expanded", String(host === "tasks"));
    sessionOpener.setAttribute("aria-expanded", String(host === "sessions"));
    updateTargets(item ? targetValue(item) : "");
    $("activity-kind").value = kind || ""; $("activity-state").value = state;
    $("activity-source").value = ""; $("activity-query").value = ""; $("activity-period").value = "";
    offset = 0; reload(); $("activity-heading").focus();
  }
  opener.addEventListener("click", () => {
    const item = selectedTarget?.();
    open(item?.target_generation ? item : null);
  });
  taskOpener.addEventListener("click", () => open(null, "", taskOpener));
  fileCache.addEventListener("click", () =>
    document.dispatchEvent(new CustomEvent("rmg:file-cache-maintenance", {detail: {trigger: fileCache}})));
  function close() {
    cancelRead(); panel.hidden = true; opener.setAttribute("aria-expanded", "false");
    taskOpener.setAttribute("aria-expanded", "false");
    sessionOpener.setAttribute("aria-expanded", "false");
  }
  $("close-device-activities").addEventListener("click", () => {
    close();
    const fallback = {tasks: taskOpener, sessions: sessionOpener, devices: opener}[host];
    (origin.isConnected && origin.closest("[data-page]")?.hidden === false ? origin : fallback).focus();
  });
  for (const key of ["target", "state", "kind", "source", "query", "period"]) {
    const text = ["source", "query"].includes(key);
    $("activity-" + key).addEventListener(text ? "input" : "change", () => { offset = 0; reload(text ? 180 : 0); });
  }
  $("activity-refresh").addEventListener("click", () => { cancelRead(); refresh(); });
  $("activity-prev").addEventListener("click", () => { offset = Math.max(0, offset - limit); reload(); });
  $("activity-next").addEventListener("click", () => { if (page?.next_offset != null) { offset = page.next_offset; reload(); } });
  document.addEventListener("rmg:view-changed", event => {
    view = event.detail.view;
    if (view === host) refresh(); else cancelRead();
  });
  document.addEventListener("rmg:overview", () => {
    if (view === host && !panel.hidden) { updateTargets(); refresh(); }
  });
  return {open, hideSession() { if (host === "sessions") close(); }};
};
