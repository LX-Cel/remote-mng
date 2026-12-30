"use strict";

window.rmgDeviceActivities = function ({dashboard, node, button, targets, selectedTarget, navigate, timestamp, sessionTitle}) {
  const $ = id => document.getElementById(id);
  const panel = $("device-activities"), list = $("activity-list"), picker = $("activity-target");
  const context = $("activity-context-dialog"), detailViews = window.rmgDetailViews;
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
  let view = "sessions", pane = "", host = "devices", contextTarget = "", recordFilters = null, recordsDestination = null;
  const taskOpener = $("task-activities");
  const sessionOpener = $("session-activities");
  opener.setAttribute("aria-haspopup", "dialog");
  sessionOpener.setAttribute("aria-haspopup", "dialog");
  const closeButton = $("close-device-activities");
  const fileCache = $("activity-file-cache");
  const archive = $("task-archive"), pending = $("workspace-pending");
  const switches = [...document.querySelectorAll("[data-workspace-switch]")];
  const stage = $("workspace-stage");
  const filterKeys = ["target", "state", "kind", "source", "query", "period"];
  const advancedKeys = ["target", "state", "source", "period"];
  const more = $("activity-more-filters");
  const refreshButton = $("activity-refresh");
  const count = $("activity-count");
  const toolbar = $("activity-kinds").parentElement;
  const choose = $("draft-choose");
  let resultMotion = null;
  const setFiltersExpanded = detailViews.disclosure(more, $("activity-advanced-filters"));
  const clear = $("activity-clear-filters"), kindChoices = [...document.querySelectorAll("#activity-kinds > button")];
  const kindPicker = $("activity-kind");
  for (const choice of kindChoices) {
    const kind = choice.dataset.activityFilterKind;
    kindPicker.add(new Option(kind ? choice.textContent : "全部类型", kind));
  }
  let restoredScroll = null;
  const drafts = window.rmgWorkbench?.drafts({dashboard, navigate, list, openRecords: async () => {
    if (!await navigate("tasks", {pane:"activity"})) return false;
    // A capture may span several devices. Previous filters can hide the selected command.
    if (offset || filterKeys.some(key => $("activity-" + key).value)) open(null, "", taskOpener, "");
    return true;
  }});

  const identityFacts = node("dl", null, "console-detail-facts");
  const identityView = detailViews.create("记录编号", identityFacts);
  detailViews.trigger(identityView).hidden = true;
  panel.append(identityView);
  let identitySelection = null;
  identityView.addEventListener("rmg:detail-close", () => {
    if (!identitySelection) return;
    const {kind, id} = identitySelection;
    identitySelection = null;
    if (panel.hidden || host !== view) return;
    const row = [...list.children].find(item => item.dataset.activityKind === kind && item.dataset.activityId === id);
    (row?.querySelector("[data-activity-identity]") || $("activity-heading")).focus({preventScroll: true});
  });

  function updateAdvanced() {
    const count = advancedKeys.filter(key => $("activity-" + key).value.trim()).length;
    more.textContent = "更多筛选" + (count ? "（" + count + "）" : "");
  }

  function updateTargets(selected = picker.value) {
    const available = new Map(targets().filter(item => item.target_generation).map(item => [targetValue(item), item.display_name||item.name]));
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
    updateHeading();
  }

  function updateHeading() {
    const name = picker.value && (picker.selectedOptions?.[0]?.textContent || JSON.parse(picker.value)[0]);
    $("activity-heading").textContent = name ? name + " · 执行记录" : "执行记录";
  }

  function renderRow(item) {
    const row = node("article", null, "activity-row");
    row.dataset.activityId = item.id;
    row.dataset.activityKind = item.kind;
    const kind = item.kind === "transfer" ? ({upload: "上传", download: "下载", relay: "设备互传"}[item.direction] || names.transfer)
      : names[item.kind] || item.kind;
    const info = node("div"), name = item.label ? kind + " · " + item.label : kind;
    const terminal = item.kind === "session" && sessionTitle?.(item);
    const device = terminal || (item.targets?.length
      ? [...new Set(item.targets.map(entry => entry.target_display_name || entry.target))].join(item.direction === "relay" ? " → " : "、") : item.target_display_name || item.target);
    info.append(node("strong", [device, name].filter(Boolean).join(" · ")));
    const source = item.source || {}, type = source.kind === "unknown" ? "" : sourceKinds[source.kind];
    const identity = source.name && source.name !== source.id && source.name !== type ? source.name : "";
    const sourceName = [type, identity].filter(Boolean).join(" · ");
    const time = item.kind === "job" && item.observed_at ? "作业确认于 " + timestamp(item.observed_at)
      : item.kind === "session" && item.state === "open" && item.created_at ? "连接于 " + timestamp(item.created_at)
      : timestamp(item.updated_at || item.created_at);
    const state = item.kind === "job" && item.status_group === "attention" && !item.observed_at && ["running", "pending"].includes(item.state)
      ? "远端状态待确认" : states[item.state] || item.state || groups[item.status_group];
    // Keep an execution result distinct from the test verdict and any
    // outstanding receipt. Never infer a passing test from "completed".
    const meta = node("p", null, "activity-meta");
    const tone = item.state === "failed" ? "bad" : item.status_group === "attention" ? "warn" :
      item.state === "succeeded" ? "good" : item.status_group === "active" ? "active" : "";
    const result = node("span", state, "badge" + (tone ? " " + tone : ""));
    const verdict = {pass: "测试通过", fail: "测试未通过"}[item.verdict];
    meta.append(result);
    if (item.kind === "test" && verdict) meta.append(node("span", verdict, item.verdict === "pass" ? "activity-pass" : "danger-text"));
    if(item.operation_count>1)meta.append(node("span",item.operation_count+" 项操作"));
    if (sourceName) meta.append(node("span", sourceName));
    if (time) meta.append(node("span", time));
    info.append(meta);
    if (item.kind === "workflow") {
      if (item.workflow_deleted) info.append(node("p", "工作流已删除", "small"));
      const step = item.workflow_conflict || item.workflow_issue;
      if (step) {
        const status = item.workflow_conflict ? "等待选择是否覆盖" : states[step.state];
        info.append(node("p", ["第 " + step.step_number + " 步", status].filter(Boolean).join(" · "), "activity-issue"));
      }
    }
    const detail = button("记录编号", () => {
      const facts = [];
      for (const [label, value] of [["操作", item.id], ["请求", item.request_id], ["来源", source.id],
        ["作业", item.job_id], ["关联终端", item.session_id !== item.id && item.session_id],
        ["设备标识", item.target_generation]]) {
        if (!value) continue;
        const fact = node("div"); fact.append(node("dt", label), node("dd", value)); facts.push(fact);
      }
      identityFacts.replaceChildren(...facts);
      identitySelection = {kind: item.kind, id: item.id};
      detailViews.setOpen(identityView, true, {trigger: detail});
    });
    detail.setAttribute("aria-haspopup", "dialog");
    detail.setAttribute("data-activity-identity", "");
    detail.setAttribute("aria-label", "记录编号");
    detail.title = "查看记录编号";
    const icon = node("span", null, "info-symbol");
    icon.setAttribute("aria-hidden", "true");
    detail.replaceChildren(icon);
    row.append(info, detail);
    drafts?.attach(row, item);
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
          return current?.querySelector('[data-activity-receipt]') || $("activity-heading");
        }};
        if (item.record_kind === "console_file_request") detail.request_id = item.request_id;
        document.dispatchEvent(new CustomEvent("rmg:transfer-history", {detail}));
      });
      trigger.setAttribute("aria-haspopup", "dialog");
      trigger.setAttribute("data-activity-receipt", "");
      row.append(trigger);
    }
    if (item.kind === "test" || item.kind === "workflow") row.append(button(item.workflow_conflict ? "处理同名文件" : "查看运行", async () => {
      if (item.kind === "test") {
        document.dispatchEvent(new CustomEvent("rmg:open-testing", {detail: {tab: "run", id: item.id}}));
      } else {
        const fromRecords = view === "tasks" && pane === "activity";
        if (await navigate("operations")) document.dispatchEvent(new CustomEvent("rmg:select-workflow-run", {
          detail: {id: item.id, fromRecords, stepId: item.workflow_conflict?.step_id},
        }));
      }
    }));
    return row;
  }

  function showPage(result) {
    page = result;
    const rows = result.items;
    const filtered = filterKeys.some(key => $("activity-" + key).value.trim());
    const empty = !result.total && !filtered;
    // A filtered miss must always leave the search controls within reach.
    // Never remove a control under a person editing filters or a draft.
    if (toolbar) toolbar.hidden = empty && !toolbar.contains(document.activeElement);
    panel.classList.toggle("empty-history", Boolean(empty && toolbar?.hidden && closeButton.hidden));
    if (choose) choose.hidden = !result.total && choose.getAttribute("aria-pressed") !== "true";
    const caption = result.total ? "共 " + result.total + " 条操作"
      : filtered ? "没有匹配的操作记录" : "还没有执行记录";
    if (count.textContent !== caption) {
      count.textContent = caption;
      window.rmgMotion?.reveal(count, "status");
    }
    const signature = JSON.stringify(rows);
    if (signature !== rendered) {
      const keyOf = (kind, id) => JSON.stringify([kind, id]);
      const active = document.activeElement;
      const focusedRow = list.contains(active) && active.closest("[data-activity-id]");
      const focusedKey = focusedRow && keyOf(focusedRow.dataset.activityKind, focusedRow.dataset.activityId);
      const old = new Map([...list.children].map(row => [keyOf(row.dataset.activityKind, row.dataset.activityId), row]));
      let focusAfter;
      // Preserve keyboard focus as other Agents update their records.
      for (const [index, item] of rows.entries()) {
        const recordKey = keyOf(item.kind, item.id);
        let row = old.get(recordKey);
        const key = JSON.stringify(item);
        if (!row || row.dataset.content !== key) {
          const next = renderRow(item);
          next.dataset.content = key;
          if (row) row.replaceWith(next);
          row = next;
        }
        if (list.children[index] !== row) list.insertBefore(row, list.children[index] || null);
        if (recordKey === focusedKey) {
          focusAfter = row.contains(active) ? active :
            [...row.querySelectorAll(active.tagName)].find(item => item.textContent === active.textContent);
        }
        old.delete(recordKey);
      }
      for (const row of old.values()) row.remove();
      drafts?.checkPage();
      if (focusAfter && document.activeElement !== focusAfter) focusAfter.focus({preventScroll: true});
      rendered = signature;
      if (resultMotion && rows.length) window.rmgMotion?.reveal(list, resultMotion);
    }
    $("activity-pager").hidden = result.total <= limit;
    $("activity-page").textContent = Math.floor(offset / limit) + 1 + " / " + Math.max(1, Math.ceil(result.total / limit));
    $("activity-prev").disabled = offset === 0;
    $("activity-next").disabled = result.next_offset == null;
    if (restoredScroll !== null) {
      const {workspace, page} = restoredScroll;
      if (stage && getComputedStyle(stage).overflowY === "auto") stage.scrollTop = workspace || page;
      else window.scrollTo({top: page || workspace, left: 0, behavior: "instant"});
      restoredScroll = null;
    }
  }

  function finishRead() {
    list.inert = false;
    list.removeAttribute("aria-busy");
    refreshButton.removeAttribute("aria-busy");
    resultMotion = null;
  }
  function cancelRead() {
    clearTimeout(debounce); debounce = null;
    request?.abort(); request = null;
    finishRead();
  }

  async function refresh() {
    if (view !== host || panel.hidden || request || debounce || document.hidden || !dashboard.hasToken()) return;
    const controller = new AbortController();
    request = controller;
    const timeout = setTimeout(() => controller.abort(), 5000);
    const query = new URLSearchParams({offset, limit, grouped:"1"});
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
        return reload();
      }
      showPage(result);
      return true;
    } catch (error) {
      if (request !== controller || !dashboard.hasToken()) return;
      panel.classList.remove("empty-history");
      if (!page) { list.replaceChildren(); rendered = ""; }
      count.textContent = page ? "上次读取共 " + page.total + " 条操作" : "操作记录待确认";
      $("activity-error").textContent = controller.signal.aborted ? "读取超时，可刷新重试。" : "读取失败，可刷新重试。";
      $("activity-error").hidden = false;
      window.rmgMotion?.reveal($("activity-error"), "status");
    } finally {
      clearTimeout(timeout);
      if (request === controller) { request = null; finishRead(); }
    }
  }

  function applyPendingFilter() {
    if (debounce === null) return;
    clearTimeout(debounce);
    debounce = null;
    refresh();
  }

  function reload(delay = 0, motion = "surface") {
    cancelRead();
    // Keep the previous results in place during text entry. They must not
    // accept clicks for a query the user can no longer see.
    page = null; resultMotion = motion;
    panel.classList.remove("empty-history");
    if (!delay && !list.children.length) rendered = "";
    list.inert = true;
    list.setAttribute("aria-busy","true");
    const kind = $("activity-kind").value;
    updateHeading();
    // The full page already names this section. Keep the focus target for keyboard users.
    $("activity-header").className = closeButton.hidden && !picker.value ? "sr-only" : "panel-heading";
    for (const choice of kindChoices) choice.setAttribute("aria-pressed", String(choice.dataset.activityFilterKind === kind));
    clear.hidden = !filterKeys.some(key => $("activity-" + key).value.trim());
    if (toolbar && !clear.hidden) toolbar.hidden = false;
    updateAdvanced();
    fileCache.hidden = kind !== "transfer";
    $("activity-query").placeholder = kind === "transfer" ? "搜索文件名或路径"
      : kind === "workflow" ? "搜索工作流或设备" : "搜索记录或设备";
    $("activity-error").hidden = true; $("activity-pager").hidden = true;
    count.textContent = "正在查找操作…";
    if (delay) debounce = setTimeout(applyPendingFilter, delay);
    else return refresh();
  }

  function open(item, kind, trigger = opener, state = kind ? "active" : "", {restore = null, focus = true} = {}) {
    origin = trigger;
    // A new device or page must not show results from a previous context.
    rendered = ""; list.replaceChildren();
    host = view === "tasks" || view === "sessions" ? view : "devices";
    contextTarget = item ? targetValue(item) : "";
    const fullPage = host === "tasks" && pane === "activity";
    if (fullPage) $("task-activity-position").after(panel);
    else if (!context.open) {
      const position = $({tasks: "task-activity-position", sessions: "session-activity-position", devices: "device-activity-position"}[host]);
      position.after(context);
      context.append(panel);
    }
    panel.hidden = false;
    if (toolbar) toolbar.hidden = false;
    closeButton.hidden = refreshButton.hidden = fullPage;
    opener.setAttribute("aria-expanded", String(host === "devices"));
    sessionOpener.setAttribute("aria-expanded", String(host === "sessions"));
    updateTargets(restore?.values.target || contextTarget);
    $("activity-kind").value = kind || ""; $("activity-state").value = state;
    $("activity-source").value = ""; $("activity-query").value = ""; $("activity-period").value = "";
    if (restore) for (const key of filterKeys) $("activity-" + key).value = restore.values[key];
    setFiltersExpanded(false);
    offset = restore?.offset || 0;
    restoredScroll = restore?.scroll ?? null;
    reload();
    if (!fullPage && !context.open) context.showModal();
    if (focus) $("activity-heading").focus();
  }
  opener.addEventListener("click", () => {
    const item = selectedTarget?.();
    toggle(item?.target_generation ? item : null);
  });
  fileCache.addEventListener("click", () =>
    document.dispatchEvent(new CustomEvent("rmg:file-cache-maintenance", {detail: {trigger: fileCache}})));
  function close() {
    cancelRead(); panel.hidden = true;
    detailViews.closeWithin(panel);
    if (context.open) context.close();
    opener.setAttribute("aria-expanded", "false");
    sessionOpener.setAttribute("aria-expanded", "false");
  }
  function closeAndRestore() {
    close();
    const fallback = {tasks: taskOpener, sessions: sessionOpener, devices: opener}[host];
    (origin.isConnected && origin.closest("[data-page]")?.hidden === false ? origin : fallback).focus();
  }
  function toggle(item, kind, trigger = opener) {
    if (!panel.hidden && view === host && origin === trigger && contextTarget === (item ? targetValue(item) : "")) closeAndRestore();
    else open(item, kind, trigger);
  }
  closeButton.addEventListener("click", closeAndRestore);
  context.addEventListener("cancel", event => { event.preventDefault(); closeAndRestore(); });
  context.addEventListener("close", () => { if (!context.open && !panel.hidden && context.contains(panel)) closeAndRestore(); });
  dashboard.onBackdropClick?.(context, closeAndRestore);
  clear.addEventListener("click", () => {
    for (const key of filterKeys) $("activity-" + key).value = "";
    offset = 0;
    reload();
    $("activity-query").focus();
  });
  for (const choice of kindChoices) choice.addEventListener("click", () => {
    const kind = choice.dataset.activityFilterKind;
    if ($("activity-kind").value === kind) return applyPendingFilter();
    $("activity-kind").value = kind;
    offset = 0;
    reload();
  });
  for (const key of filterKeys) {
    const text = ["source", "query"].includes(key);
    const input = $("activity-" + key);
    const filter = event => {
      if (event.isComposing) return;
      offset = 0;
      reload(text ? 180 : 0);
    };
    input.addEventListener(text ? "input" : "change", filter);
    if (text) {
      input.addEventListener("compositionend", filter);
      input.addEventListener("keydown", event => {
        if (event.key === "Enter" && !event.isComposing) applyPendingFilter();
      });
    }
  }
  function refreshActivities() {
    cancelRead();
    if (!page) return reload();
    if (!refreshButton.hidden) refreshButton.setAttribute("aria-busy","true");
    return refresh();
  }
  refreshButton.addEventListener("click", refreshActivities);
  dashboard.refreshActivities = refreshActivities;
  $("activity-prev").addEventListener("click", () => { offset = Math.max(0, offset - limit); reload(0,"back"); });
  $("activity-next").addEventListener("click", () => { if (page?.next_offset != null) { offset = page.next_offset; reload(0,"forward"); } });
  document.addEventListener("rmg:before-view-change", ({detail}) => {
    if (context.open) close();
    if (detail.view !== "tasks" || detail.pane !== "activity" || panel.hidden) return;
    recordFilters = {values: Object.fromEntries(filterKeys.map(key => [key, $("activity-" + key).value])),
      offset, scroll: {workspace: stage?.scrollTop || 0, page: window.scrollY}};
  });
  document.addEventListener("rmg:console-lock", close);
  document.addEventListener("rmg:open-activity-records", async ({detail}) => {
    if (!Object.hasOwn(names, detail?.kind)) return;
    const destination = {kind: detail.kind};
    recordsDestination = destination;
    try { await navigate("tasks", {pane: "activity"}); }
    finally { if (recordsDestination === destination) recordsDestination = null; }
  });
  document.addEventListener("rmg:view-changed", event => {
    const detail = event.detail;
    const wasRecords = view === "tasks" && pane === "activity";
    const isRecords = detail.view === "tasks" && detail.pane === "activity";
    if (wasRecords && !isRecords && !panel.hidden) close();
    view = detail.view;
    pane = detail.pane || "";
    for (const bar of switches) {
      bar.hidden = bar.dataset.workspaceSwitch !== (detail.parentView || view);
      if (bar.hidden) continue;
      for (const button of bar.querySelectorAll("button")) {
        const selected = button.dataset.openTesting ? view === "testing"
          : view !== "testing" && (button.dataset.pane === "archive" ? !pane : (button.dataset.pane || "") === pane);
        if (selected) button.setAttribute("aria-current", "page");
        else button.removeAttribute("aria-current");
      }
      window.rmgMotion?.segment?.(bar);
    }
    if (archive) archive.hidden = view !== "tasks" || Boolean(pane);
    if (pending) pending.hidden = view !== "tasks" || pane !== "pending";
    if (isRecords && (recordsDestination || !wasRecords || panel.hidden)) {
      const kind = recordsDestination?.kind;
      const restore = kind ? null : recordFilters;
      recordsDestination = null;
      open(null, kind || "", taskOpener, "", {restore, focus: false});
    } else if (view === host) refresh();
    else cancelRead();
  });
  document.addEventListener("rmg:overview", () => {
    if (view === host && !panel.hidden) { updateTargets(); refresh(); }
  });
  function attach(status) {
    if (status && opener.parentElement !== status) status.append(opener);
    opener.hidden = !status;
  }
  return {open, toggle, attach, capture: drafts?.capture, manual: drafts?.manual, hideSession() { if (host === "sessions") close(); }};
};
