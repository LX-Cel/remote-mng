"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const detailViews = window.rmgDetailViews;
  const logs = globalThis.RmgLogPage;
  const webIDE = document.querySelector?.('meta[name="rmg-console-scope"]')?.content === "web_ide_console";
  const storageKey = webIDE ? "remote-mng.web-ide-token" : "remote-mng.ui-token";
  const webRecovery = "请在 Web IDE 终端重新运行刚才的打开命令（rmg ui 或 rmg ui --web-ide），打开新链接。";
  const lockedAdvice = webIDE ? webRecovery : "重新打开控制台启动器，或让 Agent 重新打开原终端。";
  const browserConnection = webIDE ? {credentials: "same-origin", redirect: "error"} : {credentials: "omit"};
  const fragment = location.hash.slice(1);
  const localLink = fragment.startsWith("token=") || /^[A-Za-z0-9_-]{64}$/.test(fragment);
  const launch = webIDE ? new URLSearchParams(fragment).get("launch") : null;
  // A single launch can select a view, never a connection or an input action.
  // Read it before removing the private fragment. Do not store it alongside the token.
  const linkFields = localLink || launch !== null ? new URLSearchParams(fragment) : null;
  const destination = linkFields?.has("device") ? Object.freeze({
    device: linkFields.get("device"), session: linkFields.get("session"),
    generation: linkFields.get("generation"), fingerprint: linkFields.get("fingerprint"),
  }) : null;
  let token = "";
  // Remove credentials before opening a connection. A new Web IDE launch must
  // never quietly fall back to a previous console session.
  if (launch !== null || localLink) history.replaceState(null, "", location.pathname + location.search);
  try {
    if (launch !== null) {
      sessionStorage.removeItem(storageKey);
    } else if (!webIDE && localLink) {
      token = fragment.startsWith("token=") ? new URLSearchParams(fragment).get("token") : decodeURIComponent(fragment);
      sessionStorage.setItem(storageKey, token || "");
    } else {
      token = sessionStorage.getItem(storageKey) || "";
    }
  } catch { /* The console can stay open in memory if session storage is disabled. */ }

  let snapshot = null;
  let selectedTask = null;
  let displayedTaskId = null;
  let taskPage = "", taskRequest = 0;
  let selectedLog = null;
  let offset = 0;
  let overviewRead = null;
  let updateBusy = false;
  let updateRead = null, updateGeneration = 0;
  let updateSnapshot = null;
  let updatePlan = null;
  let acceptedUpdate = null;
  let logBusy = false;
  let logGeneration = 0;
  let logOutput = null;
  let connectionError = "";
  // app.js starts the overview read before console.js binds workspace navigation.
  const initialNavigation = Object.freeze({view: "sessions", pane: "", revision: 0});
  const navigationState = () => globalThis.window?.rmgNavigation ?? initialNavigation;
  let noticeKind = "", noticePage = null;
  let lockPending = false, locking = false;
  let diagnosticRenderer = null;
  const rendered = new Map();
  const stateNames = {
    running: "进行中", pending: "排队中", open: "已连接", succeeded: "已完成",
    failed: "失败", cancelled: "已取消", unknown: "结果未知", needs_attention: "待处理",
    ready: "检查通过", disconnected: "连接已断开", closed: "已关闭", observed: "已观察到结果",
    dispatching: "正在提交", cancel_requested: "已请求取消",
    not_checked: "尚未检查", completed: "已完成", submitted: "已提交", uncertain: "结果待确认",
    up_to_date: "已是所选最新版本", blocked: "等待处理", queued: "准备更新", downloading: "正在下载",
    preparing: "验证候选版本", quiescing: "等待管理器停止", activating: "切换版本",
    handoff: "正在交接更新进程",
    verifying: "验证更新结果", recovering: "正在恢复", rolled_back: "已回退", interrupted: "更新中断",
  };
  const stateName = (state) => stateNames[state] || state || "尚未确认";
  const tone = (state) => ["ready", "succeeded", "observed", "completed"].includes(state) ? "good"
    : ["failed"].includes(state) ? "bad"
      : ["unknown", "needs_attention", "disconnected", "uncertain"].includes(state) ? "warn" : "";
  const stamp = (value) => {
    if (!value) return "尚无观测时间";
    const date = new Date(typeof value === "number" ? value * 1000 : value);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString("zh-CN", {hour12: false});
  };
  const short = (value) => String(value || "—").slice(0, 12);
  const el = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (className) node.className = className;
    return node;
  };
  const badge = (state, label) => el("span", label || stateName(state), "badge " + tone(state));
  const empty = (text) => el("p", text, "empty");
  const button = (text, action, className = "quiet") => {
    const node = el("button", text, className);
    node.type = "button";
    node.addEventListener("click", action);
    return node;
  };
  const changed = (key, value) => {
    const encoded = JSON.stringify(value);
    if (rendered.get(key) === encoded) return false;
    rendered.set(key, encoded);
    return true;
  };
  const visibleText = (element, value) => {
    if (!element || element.textContent === String(value)) return;
    if (globalThis.window?.rmgMotion) return window.rmgMotion.text(element, value);
    element.textContent = value;
  };
  let deviceSuccessTimer;
  const dismissSuccess = () => { if (noticeKind === "success") notice(); };
  const notice = (message = "", kind = "", action) => {
    const box = $("notice"), update = $("device-update");
    const updated = box.textContent !== message || noticeKind !== kind;
    noticeKind = kind; noticePage = navigationState().view;
    if (deviceSuccessTimer) clearTimeout(deviceSuccessTimer);
    if (update && kind === "success" && noticePage === "devices") {
      box.hidden = true;
      box.textContent = "";
      const label = document.createElement("span");
      label.textContent = message;
      update.replaceChildren(label);
      if (action) update.append(action);
      else deviceSuccessTimer = setTimeout(dismissSuccess, 3600);
      update.hidden = false;
      globalThis.window?.rmgMotion?.reveal(update, "status");
      return;
    }
    if (update && !update.hidden) {
      update.hidden = true;
      update.replaceChildren();
    }
    if (updated) box.textContent = message;
    box.hidden = !message;
    box.className = "notice" + (kind === "bad" ? " bad" : kind === "success" ? " good" : "");
    if (updated && message) globalThis.window?.rmgMotion?.reveal(box, "status");
  };

  let confirmation = null;
  function finishConfirmation(accepted) {
    if (!confirmation) return;
    const {resolve, origin} = confirmation;
    confirmation = null;
    if ($("action-dialog").open) $("action-dialog").close();
    if (origin?.isConnected && !origin.disabled) origin.focus({preventScroll: true});
    resolve(accepted);
  }
  function confirmAction(message, {title = "确认操作", acceptLabel = "确认继续", cancelLabel = "取消"} = {}) {
    if (confirmation || typeof $("action-dialog")?.showModal !== "function") return Promise.resolve(false);
    $("action-title").textContent = title;
    $("action-description").textContent = message;
    $("action-confirm").textContent = acceptLabel;
    $("action-cancel").textContent = cancelLabel;
    return new Promise((resolve) => {
      confirmation = {resolve, origin: document.activeElement};
      $("action-dialog").showModal();
      $("action-cancel").focus();
    });
  }
  $("action-confirm")?.addEventListener("click", () => finishConfirmation(true));
  $("action-cancel")?.addEventListener("click", () => finishConfirmation(false));
  $("action-dialog")?.addEventListener("cancel", (event) => { event.preventDefault(); finishConfirmation(false); });
  $("action-dialog")?.addEventListener("close", () => { if (!$("action-dialog").open) finishConfirmation(false); });
  if ($("action-dialog")) onBackdropClick($("action-dialog"), () => finishConfirmation(false));

  function onBackdropClick(dialog, dismiss) {
    const outside = event => {
      if (event.target !== dialog) return false;
      const {left, right, top, bottom} = dialog.getBoundingClientRect();
      return event.clientX < left || event.clientX >= right || event.clientY < top || event.clientY >= bottom;
    };
    let pressed = false;
    dialog.addEventListener("pointerdown", event => {
      if (event.isPrimary) pressed = event.button === 0 && outside(event);
    });
    dialog.addEventListener("pointercancel", event => { if (event.isPrimary) pressed = false; });
    dialog.addEventListener("click", event => {
      const complete = pressed && outside(event);
      pressed = false;
      if (complete && dialog.open) dismiss();
    });
    dialog.addEventListener("close", () => { if (!dialog.open) pressed = false; });
  }

  if (!webIDE && $("editor-access") && $("editor-access-dialog")) {
    const dialog = $("editor-access-dialog"), list = $("editor-access-list"), note = $("editor-access-note");
    const launchPairing = $("editor-access");
    let revision = 0, renderedRevision = -1, deciding = false;
    function updateAccess(pending, paired) {
      launchPairing.hidden = !pending && !paired;
      launchPairing.classList.toggle("waiting", pending > 0);
      const caption = pending ? "编辑器配对，" + pending + " 个待核对申请" : "编辑器配对，已配对 " + paired + " 个窗口";
      launchPairing.title = caption;
      launchPairing.setAttribute("aria-label", caption);
      $("editor-access-label").textContent = pending ? "编辑器配对" : "已配对";
    }
    document.addEventListener("rmg:overview", event => {
      const access = event.detail?.editor_access;
      if (!access || deciding || access.revision < renderedRevision) return;
      updateAccess(access.pending, access.paired);
      if (dialog.open && access.revision !== renderedRevision) void showChannels();
    });
    async function showChannels(feedback = "") {
      const current = ++revision;
      list.replaceChildren();
      note.textContent = "正在读取本机申请…";
      try {
        const {channels,revision: version} = await api("editor-channels");
        if (!dialog.open || current !== revision) return;
        renderedRevision = version;
        const pending = channels.filter(c => c.state === "pending").length;
        updateAccess(pending, channels.length - pending);
        note.textContent = feedback || (channels.length ? "请与原窗口核对标识。仅允许你本人刚发起的申请。" : "没有待处理申请或已配对窗口。");
        for (const item of channels) {
          const row = el("section"), actions = el("div", undefined, "actions");
          const address = item.host_kind.toUpperCase() + " · " + item.host + " · 窗口 " + item.window;
          row.append(el("h3", item.target + " · " + (item.state === "paired" ? "已配对" : "核对 " + item.code)),
            el("p", address), el("p", "终端 " + item.session));
          async function decide(action, label) {
            if (deciding || current !== revision || !dialog.open) return;
            deciding = true;
            try {
              if (action === "approve" && !await confirmAction(
                address + "\n核对标识 " + item.code + "\n此窗口将能接管、输入、中断和断开 " + item.target + " 的终端 " + item.session + "。仅本次连接有效，可在此撤销。",
                {title: "允许此窗口操作终端？", acceptLabel: label})) return;
              if (current !== revision || !dialog.open) return;
              await api("editor-channels", "POST", {id: item.id, action});
              await showChannels(action === "approve" ? "已配对。请在编辑器中接管。" :
                action === "revoke" ? "已撤销。终端不会自动归还给 Agent。" : "已拒绝。");
              $("editor-access-reload").focus();
            } catch (error) {
              if (error.code === "editor_expired") await showChannels("申请已过期，请在编辑器重新申请。");
              else note.textContent = error.message;
            } finally { deciding = false; }
          }
          const control = (key, label, style) => button(label, () => decide(key, label), style);
          if (item.state === "paired") actions.append(control("revoke", "撤销配对"));
          else actions.append(control("reject", "拒绝申请"), control("approve", "允许此窗口", ""));
          row.append(actions);
          list.append(row);
        }
      } catch (error) { note.textContent = error.message; }
    }
    launchPairing.addEventListener("click", () => { dialog.showModal(); void showChannels(); });
    $("editor-access-close")?.addEventListener("click", () => dialog.close());
    $("editor-access-reload")?.addEventListener("click", () => void showChannels());
    dialog.addEventListener("close", () => {
      revision++;
      list.replaceChildren();
      (launchPairing.hidden ? $("refresh-workspace") : launchPairing).focus({preventScroll:true});
    });
    onBackdropClick(dialog, () => dialog.close());
  }

  async function request(path, options) {
    try { return await fetch(path, options); }
    catch (cause) {
      const error = new Error(webIDE
        ? "暂时无法访问管理器。请在 Web IDE 的「端口」面板检查私有转发；已提交的操作请先查看原记录。"
        : "连接不到本机管理器。请重新打开控制台启动器，连接恢复后刷新页面；已提交的操作请先查看原记录。");
      error.code = "manager_unreachable";
      error.cause = cause;
      throw error;
    }
  }

  async function api(path, method = "GET", body = {}, extraHeaders = {}, keepalive = false, signal) {
    if (!token) throw new Error("控制台已锁定。" + lockedAdvice);
    const response = await request("/ui/api/" + path, {
      method, cache: "no-store", ...browserConnection, keepalive, signal,
      headers: {Authorization: "Bearer " + token, ...extraHeaders, ...(method === "POST" ? {"Content-Type": "application/json"} : {})},
      ...(method === "POST" ? {body: JSON.stringify(body)} : {}),
    });
    if (response.status === 401) throw new Error("访问链接已失效。" + lockedAdvice);
    const payload = await response.json();
    if (!response.ok || !payload.ok) {
      const error = new Error(payload.error?.message || "暂时无法读取状态，请稍后重试。");
      error.code = payload.error?.code;
      error.details = payload.error?.details;
      throw error;
    }
    return payload.result;
  }

  async function upload(path, file, progress, signal) {
    if (!token) throw new Error(webIDE ? webRecovery : "控制台已锁定，请重新打开本机控制台链接。");
    // A File is streamed as multipart data. The token stays inside this closure.
    const currentToken = token;
    return new Promise((resolve, reject) => {
      if (signal?.aborted) { reject(signal.reason); return; }
      const xhr = new XMLHttpRequest();
      const abort = () => xhr.abort();
      xhr.open("POST", "/ui/api/" + path);
      xhr.setRequestHeader("Authorization", "Bearer " + currentToken);
      xhr.responseType = "json";
      xhr.upload.addEventListener("progress", (event) => {
        if (token === currentToken && progress) progress(event.loaded, event.lengthComputable ? event.total : null);
      });
      xhr.addEventListener("load", () => {
        const payload = xhr.response;
        if (xhr.status >= 200 && xhr.status < 300 && payload?.ok) return resolve(payload.result);
        const error = new Error(xhr.status === 401 ? (webIDE ? webRecovery : "访问链接已失效，请重新打开控制台。")
          : payload?.error?.message || (webIDE ? "文件暂存失败，请检查管理器所在机器的可用空间后重试。"
            : "文件暂存失败，请检查本机空间后重试。"));
        error.code = payload?.error?.code;
        reject(error);
      });
      xhr.addEventListener("error", () => {
        const error = new Error(webIDE ? "文件尚未提交到设备，请检查 Web IDE 的私有端口转发后重试。"
          : "文件尚未提交到设备：连接不到本机管理器，请恢复连接后重试。");
        error.code = "manager_unreachable";
        reject(error);
      });
      xhr.addEventListener("abort", () => reject(new Error("文件暂存已中止，尚未提交到设备。")));
      xhr.addEventListener("loadend", () => signal?.removeEventListener("abort", abort));
      signal?.addEventListener("abort", abort, {once: true});
      const body = new FormData(); body.append("file", file, file.name); xhr.send(body);
    });
  }

  async function download(path, body = {}) {
    if (!token) throw new Error(webIDE ? webRecovery : "控制台尚未解锁，请使用本机控制台链接重新打开。");
    const response = await request("/ui/api/" + path, {
      method: "POST", cache: "no-store", ...browserConnection,
      headers: {Authorization: "Bearer " + token, "Content-Type": "application/json"},
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      const payload = await response.json();
      const error = new Error(payload.error?.message || "证据包导出失败，请查看任务状态后重试。");
      error.code = payload.error?.code;
      throw error;
    }
    return response.blob();
  }

  function localUpdateUrl(value, path) {
    const url = new URL(value, location.href);
    if (url.protocol !== "http:" || url.hostname !== "127.0.0.1" || url.pathname !== path
        || url.username || url.password || !url.hash.startsWith("#token=")) {
      throw new Error("更新已受理，但没有返回有效的本地进度链接。请让 Agent 查询更新记录。");
    }
    return url.href;
  }

  function updateMessage(value) {
    if (!value) return "";
    const raw = typeof value === "string" ? value : value.message || value.advice || value.code || value.reason || JSON.stringify(value);
    const code = typeof value === "string" ? value : value.code;
    const quantity = (unit) => Number.isInteger(value.count) && value.count > 0 ? `${value.count} ${unit}` : "";
    const blockers = {
      active_sessions: `仍有${quantity("个")}终端会话连接中或正在打开。完成操作后，在“终端”关闭连接，再更新。`,
      active_operations: `仍有${quantity("项")}本地操作正在执行。等待完成后再更新。`,
      interactive_tests: `仍有${quantity("个")}测试未结束或结果待确认。请先在“执行记录 → 测试”处理原记录，再更新。`,
    };
    if (blockers[code]) return blockers[code];
    const explanations = {
      "Remote helpers are unchanged. Run target inspect on a selected target before new durable jobs; query existing IDs first.": "更新本机工具不会更新远端 Helper。新建后台任务前先检查设备；已有作业请按原编号查询。",
      "This Python installation is identified correctly; use its source update workflow or explicitly install the standalone distribution.": "当前使用 Python 或源码安装。请按对应安装方式更新，或另行安装独立版本。",
    };
    return explanations[raw] || raw;
  }

  function renderUpdates(value) {
    updateSnapshot = value;
    const offline = value.delivery === "offline" || value.latest_plan?.delivery === "offline";
    updatePlan = offline ? null : value.latest_plan || null;
    const installation = value.installation || {};
    const components = value.components || {};
    const types = {managed: "独立安装包", standalone: "独立安装包", distribution: "独立安装包", source: "源码安装", source_checkout: "源码工作区", python_environment: "Python 环境安装", uv: "uv 工具安装", uv_tool: "uv 工具安装", unknown: "安装方式待确认"};
    const kind = installation.kind || installation.type || value.installation_type;
    const facts = $("update-components");
    const data = el("dl", null, "facts");
    addFact(data, "安装方式", types[kind] || kind || "待确认");
    addFact(data, "更新方式", offline ? "离线安装包" : "联网下载");
    addFact(data, "更新通道", value.channel === "preview" ? "预览版（已记住）" : "正式版");
    const source = installation.repository || installation.source?.repository || installation.origin?.repository;
    addFact(data, "更新来源", offline ? "本地离线安装包" : typeof source === "string" && /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(source) ? source : "尚未记录 GitHub 发布来源");
    for (const [name, label] of [["cli", "CLI"], ["daemon", "运行中的管理器"], ["skill", "Claude Skill"]]) {
      const part = components[name];
      const version = typeof part === "string" ? part : part?.version;
      const fallback = name === "cli" ? installation.current_version || value.current_version : name === "daemon" ? snapshot?.server?.version : null;
      addFact(data, label, version || fallback || "尚未确认");
      if (part?.advice) addFact(data, label + " 提示", updateMessage(part.advice));
    }
    if (components.helper?.advice) addFact(data, "远端 Helper", updateMessage(components.helper.advice));
    if (changed("update-facts", [kind, offline, value.channel, source, installation.current_version, value.current_version, snapshot?.server?.version, components])) facts.replaceChildren(data);
    const plan = $("update-plan");
    const summary = acceptedUpdate ? `更新 ${acceptedUpdate.id} · ${stateName(acceptedUpdate.state)}`
      : offline ? "通过新版离线安装包更新" : updatePlan ? stateName(updatePlan.state) : "尚未检查新版";
    if (!updateBusy) visibleText($("update-summary"), summary);
    const monitor = $("update-open-receipt");
    if (monitor) {
      monitor.hidden = !acceptedUpdate?.monitor_url;
      if (acceptedUpdate?.monitor_url) {
        try { monitor.href = localUpdateUrl(acceptedUpdate.monitor_url, "/update/"); }
        catch { monitor.hidden = true; monitor.removeAttribute("href"); }
      } else monitor.removeAttribute("href");
    }
    if (changed("update-plan", [updatePlan, value.pending_recovery, value.blockers, value.advice])) {
      detailViews.closeWithin(plan);
      plan.replaceChildren();
      if (value.pending_recovery) {
        plan.append(el("p", `更新 ${value.pending_recovery.id} 需要恢复。${updateMessage(value.pending_recovery.advice) || "可在最近更新记录中恢复此更新。"}`, "advice"));
        plan.append(button("查看恢复记录", () => detailViews.setOpen($("update-history"), true)));
      }
      if (!updatePlan) for (const blocker of value.blockers || []) plan.append(el("p", updateMessage(blocker), "advice"));
      if (updatePlan) {
        const info = el("div", null, "update-release");
        info.append(el("h3", `${updatePlan.current_version || installation.current_version || "当前版本"} → ${updatePlan.target_version || "待确认"}`));
        if (updatePlan.checked_at || updatePlan.created_at) info.append(el("p", "检查时间 · " + stamp(updatePlan.checked_at || updatePlan.created_at), "small"));
        if (updatePlan.release?.notes) {
          info.append(detailViews.create("版本说明", el("pre", updatePlan.release.notes, "release-notes")));
        }
        const blockers = [...(updatePlan.blockers || updatePlan.readiness?.blockers || []), ...(value.blockers || [])];
        for (const item of new Set(blockers.map(updateMessage))) info.append(el("p", item, "advice"));
        for (const item of [updatePlan.advice, updatePlan.compatibility?.advice, value.advice]) {
          if (item) info.append(el("p", updateMessage(item), "small"));
        }
        if (updatePlan.state === "ready") info.append(el("p", "自动结束当前会话，更新程序和 Skill，并启动新版管理器。", "small"));
        plan.append(info);
      }
    }
    $("install-update").hidden = updatePlan?.state !== "ready" || !updatePlan?.id;
    $("install-update").disabled = updateBusy;
    $("check-update").hidden = offline;
    $("check-update").disabled = updateBusy;
    $("rollback-update").hidden = !installation.previous_version;
    $("rollback-update").disabled = updateBusy;
    $("rollback-update").textContent = installation.previous_version ? "回退到 " + installation.previous_version : "回退上一版本";
    const historyList = $("update-history-list");
    const records = value.history || [];
    if (!changed("update-history", records)) return;
    historyList.replaceChildren();
    if (!records.length) historyList.append(empty("还没有更新记录。"));
    for (const record of records.slice(0, 10)) {
      const row = el("div", null, "activity-row");
      const info = el("div");
      info.append(el("strong", `${(record.action || record.plan?.action) === "rollback" ? "回退" : "更新"} · ${record.target_version || record.plan?.target_version || "版本待确认"}`), el("p", `${record.id || ""} · ${stamp(record.updated_at || record.created_at)}`));
      if (record.error) info.append(el("p", updateMessage(record.error), "advice"));
      if (record.advice) info.append(el("p", updateMessage(record.advice), "small"));
      if (record.monitor_url) info.append(button("打开独立进度页", () => {
        try { location.assign(localUpdateUrl(record.monitor_url, "/update/")); }
        catch (error) { notice(error.message + " 更新 ID：" + record.id); }
      }));
      if (record.can_recover) {
        const recover = button("恢复此更新", async () => {
          if (updateBusy) return;
          if (!await confirmAction(`确认恢复更新 ${record.id} 之前的 ${record.plan.current_version} 版本？将核对恢复记录，并可能停止和重启本地管理器。保留配置与远端任务 ID，不回退数据库或远端部署，也不重发业务命令。`, {title: "恢复此更新", acceptLabel: "恢复版本"})) return;
          runUpdateAction("recover", {update_id: record.id});
        });
        info.append(recover);
      }
      row.append(info, badge(record.state));
      historyList.append(row);
    }
  }

  function refreshUpdates() {
    if (webIDE || updateBusy || !token) return;
    if (!updateRead) updateRead = readUpdates(updateGeneration).finally(() => { updateRead = null; });
    return updateRead;
  }
  async function readUpdates(generation) {
    try {
      const value = await readState("update");
      if (generation !== updateGeneration) return;
      if (acceptedUpdate) {
        const observed = (value.history || []).find((record) => record.id === acceptedUpdate.id);
        if (observed) {
          const needsMonitor = !acceptedUpdate.monitor_url && observed.monitor_url;
          acceptedUpdate = observed;
          if (needsMonitor && navigationState().view === "settings") location.assign(localUpdateUrl(observed.monitor_url, "/update/"));
        }
      }
      renderUpdates(value);
    }
    catch (error) { if (generation === updateGeneration) visibleText($("update-summary"), error.message); }
  }

  async function runUpdateAction(action, body) {
    if (webIDE || updateBusy) return;
    if (["check", "start"].includes(action) && (updateSnapshot?.delivery === "offline" || updateSnapshot?.latest_plan?.delivery === "offline")) {
      notice("通过新版离线安装包更新。本机不联网检查新版。");
      return;
    }
    updateBusy = true;
    updateGeneration += 1;
    if (updateSnapshot) renderUpdates(updateSnapshot);
    visibleText($("update-summary"), action === "check" ? "正在检查新版…" : "正在提交更新…");
    try {
      const value = await api("update/" + action, "POST", body);
      if (action === "check") {
        acceptedUpdate = null;
        renderUpdates({...updateSnapshot, latest_plan: value});
        notice();
      } else {
        acceptedUpdate = value;
        if (value.monitor_url) {
          if (navigationState().view === "settings") {
            visibleText($("update-summary"), "正在打开更新进度…");
            location.assign(localUpdateUrl(value.monitor_url, "/update/"));
          }
        } else if (value.action === "unchanged") {
          notice("当前已是所选版本，无需安装。检查记录 ID：" + value.id);
        } else {
          const done = ["succeeded", "failed", "rolled_back", "blocked", "interrupted", "cancelled"].includes(value.state);
          notice(`更新 ID：${value.id} · ${stateName(value.state)}。${done ? updateMessage(value.error) || updateMessage(value.advice) || "结果已记录，可让 Agent 查询此 ID。" : "请求已受理，独立进度页仍在准备。此页会继续查询原记录，请勿重复启动。"}`);
        }
      }
    } catch (error) { notice(error.message); }
    finally { updateBusy = false; if (updateSnapshot) renderUpdates(updateSnapshot); }
  }
  const stageNames = {dns: "解析地址", tcp: "连接端口", proxy: "连接代理", jump: "连接跳板",
    host_key: "核验主机身份", authentication: "认证", login: "登录流程", login_flow: "登录流程",
    shell: "确认 Shell", sftp: "建立文件通道", transfer: "传输文件"};
  const decisionNames = {confirm: "等待确认", conflict: "等待选择如何处理同名文件", select_file: "等待选择文件"};
  function renderAttention(items) {
    const total = snapshot?.counts?.attention ?? items.length;
    const indicator = $("workspace-pending-count");
    if (indicator) {
      visibleText(indicator, total ? String(total) : "");
      indicator.hidden = !total;
    }
    const toggle = $("workspace-pending-toggle");
    if (toggle) {
      const hadFocus = document.activeElement === toggle;
      toggle.hidden = !total;
      toggle.setAttribute("aria-label", total ? `待处理 ${total} 项` : "待处理");
      if (!total && hadFocus) $("page-heading")?.focus({preventScroll: true});
    }
    const container = $("attention");
    if (!container) return;
    const selection = globalThis.window?.getSelection?.();
    if (container.contains?.(document.activeElement) || (selection && !selection.isCollapsed && container.contains?.(selection.anchorNode))) return;
    if (!changed("attention", [items, total])) return;
    container.replaceChildren();
    const none = !items.length && !total;
    $("workspace-pending")?.classList?.toggle("empty-records", none);
    visibleText($("workspace-pending-heading"), none ? "暂无待处理事项" : "待处理事项");
    if (!items.length && total) container.append(empty("正在核对待处理事项…"));
    for (const item of items) {
      const deviceIssue = !item.task_id && !item.workflow_run_id;
      const target = deviceIssue && snapshot?.targets.find((target) => target.name === item.target);
      const checks = (target?.inspection || target?.last_check)?.checks;
      const check = Array.isArray(checks) && checks.find((check) => ["fail", "warning", "warn"].includes(check.state) && check.message === item.message && JSON.stringify(check.diagnostic || null) === JSON.stringify(item.evidence || null));
      const explanation = item.decision ? {message: [item.decision.label, decisionNames[item.decision.kind]].filter(Boolean).join(" · ")} :
        item.device_summary ? {message: item.device_summary.state_label, advice: ""} :
        deviceIssue && diagnosticRenderer ? diagnosticRenderer.explainCheck(check || {state: "fail", message: item.message, advice: item.advice, diagnostic: item.evidence}) : item;
      const card = el("article", null, "target-card pending-row");
      const top = el("div", null, "row-top");
      const title = item.workflow_name || (item.task_id ? item.message || short(item.task_id) : target?.display_name || item.target) || "本地任务";
      top.append(el("h3", title), badge(item.state));
      card.append(top);
      if (explanation.message && explanation.message !== title) card.append(el("p", explanation.message));
      const context = [!deviceIssue && (item.target_display_name || item.target), item.observed_at && stamp(item.observed_at)].filter(Boolean);
      if (context.length) card.append(el("p", context.join(" · "), "small"));
      if (item.evidence?.stage) {
        const sent = {not_sent: "业务命令尚未发送", sent: "业务输入已经发送，请先查询原记录", unknown: "是否执行仍待确认"};
        card.append(el("p", `失败位置：${stageNames[item.evidence.stage] || item.evidence.stage} · ${sent[item.evidence.business_input] || "检查原记录"}`, "advice"));
      }
      if (explanation.advice) card.append(el("p", explanation.advice, "advice"));
      if (deviceIssue && !item.device_summary && (item.evidence || explanation.message !== item.message || explanation.advice !== item.advice)) {
        card.append(detailViews.create("技术详情", el("pre", JSON.stringify(check || item, null, 2))));
      }
      if (item.task_id) card.append(button("查看任务", async () => {
        if (typeof CustomEvent !== "undefined") document.dispatchEvent(new CustomEvent("rmg:navigate", {detail: "tasks"}));
        await selectTask(item.task_id);
        $("task-detail").scrollIntoView({block: "nearest"});
      }));
      else if (item.workflow_run_id) card.append(button(({confirm:"核对并继续",conflict:"处理同名文件",select_file:"选择文件"})[item.decision?.kind]||"查看运行", () => {
        if (typeof CustomEvent === "undefined") return;
        document.dispatchEvent(new CustomEvent("rmg:navigate", {detail: "operations"}));
        document.dispatchEvent(new CustomEvent("rmg:select-workflow-run", {
          detail: {id: item.workflow_run_id, stepId: item.decision?.step_id},
        }));
      }));
      else if (item.target) {
        const action=item.device_summary?.recovery?.action;
        const name=action==="verify_identity"?"核对 SSH 指纹":action==="provide_credentials"?
          (item.device_summary.recovery.channel==="file"?"更新文件登录":"更新登录方式"):
          item.device_summary?.alerts?.length?"查看资源占用":"查看设备";
        card.append(button(name,()=>{
          if(typeof CustomEvent==="undefined")return;
          const detail=target?.target_generation?{name:item.target,target_generation:target.target_generation,
            target_config_fingerprint:target.target_config_fingerprint,resolve:action||"",metrics:Boolean(item.device_summary?.alerts?.length)}:item.target;
          document.dispatchEvent(new CustomEvent("rmg:show-target",{detail}));
        }));
      }
      container.append(card);
    }
    if (total > items.length) {
      container.append(el("p", `显示 ${items.length} / ${total} 项`, "small"));
      container.append(button("查看全部设备", () => document.dispatchEvent(new CustomEvent("rmg:navigate", {detail: "devices"}))));
      container.append(button("查看任务异常与失败", () => {
        $("task-state").value = "attention"; $("task-search").value = ""; taskOffset = 0;
        globalThis.window?.rmgWorkViews?.sync("task-state");
        document.dispatchEvent(new CustomEvent("rmg:navigate", {detail: "tasks"})); loadTaskPage(0);
      }));
      container.append(button("查看工作流", () => document.dispatchEvent(new CustomEvent("rmg:navigate", {detail: "operations"}))));
    }
  }

  function taskStatus(id, text = "", error = false) {
    const output = $(id);
    if (!output || (output.textContent === text && output.hidden === !text)) return;
    output.textContent = text;
    output.hidden = !text;
    output.setAttribute("role", error ? "alert" : "status");
    if (text) globalThis.window?.rmgMotion?.reveal(output, "status");
  }

  async function selectTask(id, opener = null) {
    const {view: page, revision} = navigationState();
    const focus = document.activeElement;
    globalThis.window?.rmgWorkViews?.showScreen("task-workspace", "detail", opener);
    $("task-workspace")?.removeAttribute("data-work-output-only");
    if (selectedTask !== id) { clearTaskLog(); taskPage = ""; taskStatus("task-action-status"); }
    selectedTask = id;
    if (displayedTaskId !== id) {
      displayedTaskId = null;
      rendered.delete("detail");
      $("task-title").textContent = "正在读取任务…";
      $("task-subtitle").textContent = id;
      detailViews.closeWithin($("task-detail"));
      $("task-detail").replaceChildren(empty("正在读取执行记录…"));
      $("refresh-task").hidden = true;
      $("cancel-task").hidden = true;
    }
    renderTasks();
    await refreshTask();
    const visible = navigationState();
    if (selectedTask !== id || visible.view !== page || visible.revision !== revision || !token) return false;
    const active = document.activeElement;
    if (active === focus || active === document.body || active?.dataset?.workFocusKey === id) {
      $("task-title")?.focus?.({preventScroll: true});
      $("task-title")?.scrollIntoView({block: "nearest"});
    }
    return true;
  }

  let taskOffset = 0, taskSearchPage = null, taskSearchRequest = null;
  const taskRemoteReads = new Set();
  function taskFilters() {
    return {query: ($("task-search")?.value || "").trim(), state: $("task-state")?.value || "all"};
  }

  async function loadTaskPage(offset = taskOffset) {
    if (!token) return;
    const {query, state} = taskFilters();
    const key = new URLSearchParams({query, state, offset: String(offset)}).toString();
    if (taskSearchRequest?.key === key) return taskSearchRequest.promise;
    taskSearchRequest?.controller?.abort();
    taskOffset = offset;
    const request = {key, controller: typeof AbortController !== "undefined" ? new AbortController() : null};
    taskSearchRequest = request;
    $("task-list-retry").hidden = true;
    if (!taskSearchPage) taskStatus("task-list-message", "正在读取任务…");
    else if (taskSearchPage.key !== key) taskStatus("task-list-message", "正在搜索，暂时显示上一组结果");
    request.promise = (async () => {
      try {
        const timeout = globalThis.AbortSignal?.timeout?.(12000);
        const signal = request.controller && timeout && globalThis.AbortSignal?.any
          ? AbortSignal.any([request.controller.signal, timeout]) : timeout || request.controller?.signal;
        const page = await api("tasks?" + key, "GET", {}, {}, false, signal);
        if (taskSearchRequest !== request || !token) return;
        if (!page.items.length && offset > 0 && offset >= page.total) {
          return loadTaskPage(Math.max(0, Math.floor((page.total - 1) / page.limit) * page.limit));
        }
        taskSearchPage = {...page, key};
        taskStatus("task-list-message");
        renderTasks();
        return true;
      } catch (error) {
        if (taskSearchRequest !== request || !token) return;
        taskStatus("task-list-message", (taskSearchPage ? "任务列表更新失败，仍显示上次结果。" : "无法读取任务列表。") + " " + error.message, true);
        $("task-list-retry").hidden = false;
        return false;
      } finally {
        if (taskSearchRequest === request) taskSearchRequest = null;
      }
    })();
    return request.promise;
  }

  function showArchiveState() {
    const workspace = $("task-workspace");
    if (!taskSearchPage) return false;
    const {query, state} = taskFilters();
    const none = !taskSearchPage.total && !query && state === "all" && !selectedTask;
    // Command and Helper logs exist independently of archived tasks.
    const output = none && workspace?.hasAttribute?.("data-work-output-only") && workspace.dataset.workScreen === "detail";
    workspace?.classList?.toggle("standalone-output", Boolean(output));
    workspace?.classList?.toggle("empty-records", none && !output);
    return none;
  }
  $("task-workspace")?.addEventListener("rmg:work-screen", showArchiveState);
  $("log-return")?.addEventListener("click", () => {
    globalThis.window?.rmgWorkViews?.showScreen("task-workspace", "list");
  });

  function renderTasks() {
    if (!taskSearchPage) return;
    const none = showArchiveState();
    const {query, state} = taskFilters();
    const {items: matches, offset, total} = taskSearchPage;
    if (!changed("tasks", [matches, selectedTask, query, state, offset, total])) return;
    const container = $("tasks");
    const focus = container.contains?.(document.activeElement) ? document.activeElement?.dataset?.workFocusKey : null;
    const scroll = container.scrollTop || 0;
    container.replaceChildren();
    if ($("task-filter-count")) $("task-filter-count").textContent = total ? `${offset+1}–${offset+matches.length} / ${total} 条` : "0 条";
    if ($("task-clear-filters")) $("task-clear-filters").hidden = !query && state === "all";
    if ($("task-selection-note")) $("task-selection-note").hidden = !selectedTask || matches.some((task) => task.id === selectedTask);
    visibleText($("task-list-title"), none ? "还没有归档任务" : "任务列表");
    if (!matches.length && !none) container.append(empty(query || state !== "all" ? "没有匹配的任务" : "暂无任务"));
    for (const task of matches) {
      const row = button("", () => selectTask(task.id, row), "task-row" + (selectedTask === task.id ? " selected" : ""));
      row.dataset ||= {};
      row.dataset.workFocusKey = task.id;
      row.setAttribute("aria-pressed", String(selectedTask === task.id));
      const top = el("div", null, "row-top");
      top.append(el("strong", task.title || short(task.id)), badge(task.state));
      row.append(top, el("p", `${task.target || "未指定设备"} · ${task.step_count ?? task.steps?.length ?? 0} 个步骤 · ${short(task.id)}`, "small"));
      row.append(el("p", stamp(task.updated_at || task.created_at), "small"));
      container.append(row);
      if (focus === task.id) row.focus({preventScroll: true});
    }
    container.scrollTop = scroll;
    if (offset) container.append(button("上一页任务", () => loadTaskPage(Math.max(0, offset - taskSearchPage.limit))));
    if (taskSearchPage?.next_offset != null) container.append(button("下一页任务", () => loadTaskPage(taskSearchPage.next_offset)));
  }

  function addFact(container, title, value) {
    if (value === undefined || value === null || value === "") return;
    container.append(el("dt", title), el("dd", typeof value === "object" ? JSON.stringify(value) : value));
  }
  const sourceName = (value) => value === "developer_console" ? "控制台" : value;

  function logReference(resource) {
    if (!resource) return null;
    if (resource.kind === "job") return {kind: "job", target: resource.target, id: resource.job_id || resource.id};
    if (["operation", "session"].includes(resource.kind)) return {kind: resource.kind, id: resource.id};
    return null;
  }

  function renderTask(task) {
    const container = $("task-detail");
    const sameTask = displayedTaskId === task.id;
    const detailSections = () => Array.from(container.querySelectorAll?.("[data-disclosure]") || []);
    if (sameTask && detailSections().some(detail => detailViews.isOpen(detail))) return;
    if (!changed("detail", task)) return;
    $("task-title").textContent = task.title || "任务详情";
    $("task-subtitle").textContent = task.id;
    const previousScroll = sameTask ? container.scrollTop : 0;
    const focusedSection = sameTask && detailSections().find(item => detailViews.trigger(item) === document.activeElement)?.getAttribute("data-disclosure");
    const focusedAction = sameTask && container.contains?.(document.activeElement) ? document.activeElement?.dataset?.taskFocusKey : null;
    const disclosure = (key, label, ...children) => {
      const item = detailViews.create(label, ...children); item.setAttribute("data-disclosure", key); return item;
    };
    const taskButton = (key, title, action) => {
      const item = button(title, action); item.dataset ||= {}; item.dataset.taskFocusKey = key; return item;
    };
    displayedTaskId = task.id;
    detailViews.closeWithin(container);
    container.replaceChildren();
    const facts = el("dl", null, "facts");
    addFact(facts, "任务状态", stateName(task.state));
    addFact(facts, "目标设备", task.target);
    addFact(facts, "产物", task.artifact);
    addFact(facts, "记录更新", stamp(task.updated_at));
    container.append(facts);
    if (window.rmgExtensions) container.append(window.rmgExtensions.slot("task.actions", () => ({task_id: task.id})));
    const metadataFacts = el("dl", null, "facts");
    addFact(metadataFacts, "任务编号", task.id);
    addFact(metadataFacts, "提交来源", sourceName(task.source));
    if (task.source === "developer_console") addFact(metadataFacts, "来源标识", task.source);
    addFact(metadataFacts, "配置版本", task.config_revision);
    addFact(metadataFacts, "步骤提交", task.sealed ? "已结束" : "可继续添加");
    container.append(disclosure("metadata", "记录信息", metadataFacts));
    if (task.plan?.length) {
      container.append(disclosure("plan", "提交时的计划", el("p", "实际执行以下方步骤为准。", "small"), el("pre", JSON.stringify(task.plan, null, 2))));
    }
    if (["unknown", "needs_attention", "uncertain"].includes(task.state)) container.append(el("p", "结果尚未确认。先查询原任务，再决定下一步。", "advice"));
    function goToPage(query) {
      if (selectedTask !== task.id) return;
      taskPage = query;
      return refreshTask();
    }
    if (task.step_count > (task.steps || []).length || task.offset > 0) {
      const pager = el("div", null, "actions");
      pager.append(el("span", `步骤 ${task.offset + 1}–${task.offset + task.steps.length} / ${task.step_count}`));
      if (task.offset > 0) pager.append(taskButton("previous", "上一页步骤", () => goToPage("?offset=" + Math.max(0, task.offset - 200))));
      if (task.next_offset != null) pager.append(taskButton("next", "下一页步骤", () => goToPage("?offset=" + task.next_offset)));
      if (task.decisive_step_id) pager.append(taskButton("decisive", "定位异常步骤 " + task.decisive_step_id, () => goToPage("?step_id=" + encodeURIComponent(task.decisive_step_id))));
      container.append(pager);
    }
    const timeline = el("ol", null, "timeline");
    for (const [index, step] of (task.steps || []).entries()) {
      const stepKey = "step:" + (step.id || index);
      const item = el("li", null, "step " + tone(step.state));
      const top = el("div", null, "row-top");
      top.append(el("h3", step.label || step.id), badge(step.state));
      item.append(top, el("p", step.method || ""), el("p", "观测时间 · " + stamp(step.observed_at)));
      if (step.last_confirmed_state && ["unknown", "needs_attention"].includes(step.state)) {
        item.append(el("p", "最后确认的状态：" + stateName(step.last_confirmed_state) + "；当前远端结果待确认。"));
      }
      if (step.error) item.append(el("pre", `${step.error.code || "错误"}: ${step.error.message || JSON.stringify(step.error)}`));
      if (step.error?.details?.diagnostic) item.append(disclosure(stepKey + ":evidence", "故障证据与恢复建议", el("pre", JSON.stringify(step.error.details.diagnostic, null, 2))));
      const parameters = step.parameters || step.params;
      if (parameters) {
        item.append(disclosure(stepKey + ":parameters", "实际提交参数与命令", el("pre", JSON.stringify(parameters, null, 2))));
      }
      if (step.source) item.append(el("p", "提交来源 · " + (typeof step.source === "string" ? sourceName(step.source) : JSON.stringify(step.source)), "small"));
      if (step.source === "developer_console") item.append(disclosure(stepKey + ":source", "提交来源详情", el("pre", JSON.stringify({source: step.source}, null, 2))));
      if (step.outcome || step.phase) item.append(el("p", `执行阶段 · ${step.outcome || step.phase}`, "small"));
      const details = step.result || step.observation;
      if (details?.logs_draining || details?.result?.logs_draining) {
        const status = details.result || details;
        item.append(el("p", `脚本已退出（${status.script_exit_code ?? "待确认"}），后台进程仍占用输出管道。先核对原作业和启动脚本的输出重定向，不重复部署。`, "advice"));
      }
      if (details) {
        item.append(disclosure(stepKey + ":result", "查看操作结果", el("pre", JSON.stringify(details, null, 2))));
      }
      const ref = logReference(step.resource);
      if (ref) item.append(taskButton(stepKey + ":logs", "查看日志", () => chooseLog(ref, `任务 ${task.id} · ${step.label || step.id}`, task.id)));
      timeline.append(item);
    }
    container.append(timeline.children.length ? timeline : empty("任务已创建，等待执行步骤。"));
    const hasJob = (task.steps || []).some((step) => step.resource?.kind === "job");
    const canCancel = (task.steps || []).some((step) => step.resource?.kind === "job" && !["succeeded", "failed", "cancelled"].includes(step.state));
    $("refresh-task").hidden = !hasJob;
    $("refresh-task").disabled = taskRemoteReads.has(task.id);
    $("cancel-task").hidden = !canCancel;
    if (hasJob) {
      const cleanup = el("div");
      const relevant = () => selectedTask === task.id && navigationState().view === "tasks" && cleanup.isConnected && token;
      const preview = taskButton("cleanup", "预览日志清理", async () => {
        preview.disabled = true;
        preview.setAttribute("aria-busy", "true");
        try {
          const plan = await api("tasks/" + encodeURIComponent(task.id) + "/cleanup", "POST");
          if (!relevant()) return;
          const eligible = (plan.jobs || []).filter((job) => job.eligible).length;
          cleanup.replaceChildren(el("p", `${eligible} / ${plan.jobs?.length || 0} 个作业符合清理条件。只清理日志，保留作业 ID 与退出结果。`));
          const jobs = el("ul");
          for (const job of plan.jobs || []) jobs.append(el("li", `${job.job_id} · ${stateName(job.state)} · ${job.eligible ? "可清理" : "不可清理"}${job.exit_code !== undefined ? " · 退出码 " + job.exit_code : ""}`));
          const full = detailViews.create("查看完整清理计划", el("pre", JSON.stringify(plan, null, 2)));
          cleanup.append(jobs, full);
          const actions = el("div", null, "actions");
          const resultText = el("p", null, "work-inline-state");
          resultText.setAttribute("role", "status");
          const dismiss = button("保留日志", () => {
            if (!relevant() || dismiss.disabled) return;
            cleanup.replaceChildren(preview); preview.focus({preventScroll: true});
          });
          const apply = button("永久清理日志", async () => {
            if (!relevant() || apply.disabled) return;
            apply.disabled = true;
            dismiss.disabled = true;
            resultText.textContent = "正在清理日志…";
            try {
              const result = await api("tasks/" + encodeURIComponent(task.id) + "/cleanup", "POST", {apply: true, expected_plan: plan.plan_id});
              if (!relevant()) return;
              const details = detailViews.create("清理记录", el("pre", JSON.stringify(result, null, 2)));
              cleanup.replaceChildren(details);
              taskStatus("task-action-status", "日志清理完成，作业编号和执行结果已保留。");
            } catch (error) {
              if (!relevant()) return;
              resultText.textContent = "无法确认清理结果。请重新预览，再决定是否清理。" + error.message;
              dismiss.disabled = false;
            }
          }, "danger");
          if (plan.plan_id && plan.jobs?.length && eligible === plan.jobs.length) {
            cleanup.append(el("p", "以下作业的日志会永久删除，无法恢复。", "advice"));
            actions.append(apply);
          }
          actions.append(dismiss);
          cleanup.append(actions, resultText);
          dismiss.focus({preventScroll: true});
          globalThis.window?.rmgMotion?.reveal(actions, "content");
        } catch (error) { if (relevant()) taskStatus("task-action-status", "无法预览日志清理。 " + error.message, true); }
        finally { preview.disabled = false; preview.removeAttribute("aria-busy"); }
      });
      cleanup.append(preview);
      container.append(disclosure("maintenance", "日志维护", cleanup));
    }
    container.scrollTop = previousScroll;
    if (focusedSection) {
      const section = detailSections().find(item => item.getAttribute("data-disclosure") === focusedSection);
      if (section) detailViews.trigger(section).focus({preventScroll: true});
    }
    if (focusedAction) Array.from(container.querySelectorAll?.("button[data-task-focus-key]") || []).find((item) => item.dataset.taskFocusKey === focusedAction)?.focus({preventScroll: true});
  }

  async function refreshTask(remote = false) {
    if (!selectedTask) return;
    const requested = selectedTask, sequence = ++taskRequest;
    try {
      const path = "tasks/" + encodeURIComponent(requested);
      let task = await api(path + (remote ? "/refresh" : taskPage), remote ? "POST" : "GET");
      if (remote && taskPage && selectedTask === requested && sequence === taskRequest) task = await api(path + taskPage);
      if (selectedTask === requested && sequence === taskRequest) {
        renderTask(task);
        if ($("task-action-status").textContent.startsWith("无法读取任务状态。")) taskStatus("task-action-status");
        return true;
      }
    } catch (error) {
      if (selectedTask !== requested || sequence !== taskRequest) return false;
      if (selectedTask === requested && displayedTaskId !== requested) {
        $("task-title").textContent = "无法读取任务";
        detailViews.closeWithin($("task-detail"));
        $("task-detail").replaceChildren(empty("暂时无法读取该任务。"), button("重新读取任务详情", () => selectTask(requested)));
      }
      taskStatus("task-action-status", "无法读取任务状态。 " + error.message, true);
    }
    return false;
  }

  function refreshOverview() {
    if (!token) return;
    if (!overviewRead) overviewRead = readOverview().finally(() => { overviewRead = null; });
    return overviewRead;
  }
  async function readState(path) {
    if (typeof AbortController !== "function" || typeof setTimeout !== "function") return api(path);
    const deadline = new AbortController();
    const timer = setTimeout(() => deadline.abort(), 8000);
    try { return await api(path, "GET", {}, {}, false, deadline.signal); }
    catch (error) {
      if (!deadline.signal.aborted) throw error;
      throw Object.assign(new Error("读取管理器状态超时，可重新刷新。"), {code: "state_read_timeout"});
    } finally { clearTimeout(timer); }
  }
  async function readOverview() {
    let received = false;
    try {
      snapshot = await readState("overview?scope=workspace");
      received = true;
      visibleText($("connection-state"), "管理器已连接");
      $("connection-dot").className = "dot online";
      $("server-version").textContent = "v" + (snapshot.server.version || "—");
      $("last-update").textContent = "刷新于 " + new Date().toLocaleTimeString("zh-CN", {hour12: false});
      if (connectionError && $("notice").textContent === connectionError) notice();
      connectionError = "";
      renderAttention(snapshot.attention || []);
      if (typeof CustomEvent !== "undefined") document.dispatchEvent(new CustomEvent("rmg:overview", {detail: snapshot}));
      const {view, pane} = navigationState();
      if (view === "tasks" && !pane) {
        if (!taskRemoteReads.has(selectedTask)) refreshTask();
        loadTaskPage();
      }
      if (view === "settings" || acceptedUpdate) refreshUpdates();
      return true;
    } catch (error) {
      if (received) { notice("部分状态未能读取，可刷新重试。", "bad"); return; }
      if (typeof CustomEvent !== "undefined") document.dispatchEvent(new CustomEvent("rmg:overview-unavailable", {detail: {}}));
      visibleText($("connection-state"), error.code === "state_read_timeout" ? "管理器响应超时" : snapshot ? "暂时断开，保留记录" : "无法连接管理器");
      $("connection-dot").className = "dot offline";
      if (!snapshot) for (const id of ["attention", "tasks"]) $(id)?.replaceChildren(empty("暂时无法读取。检查管理器后点击刷新。"));
      connectionError = error.message;
      notice(error.message, "bad");
    }
  }

  function logDisplay() {
    if (!logOutput) logOutput = globalThis.RmgTerminalText.createView($("log-output"));
    return logOutput;
  }
  function clearTaskLog() {
    selectedLog = null; offset = 0; logGeneration += 1;
    if (logOutput) logOutput.reset("尚未选择此任务的输出。");
    else $("log-output").textContent = "尚未选择此任务的输出。";
    $("log-description").textContent = "";
    $("log-note").textContent = "";
    $("follow-log").checked = false; $("load-log").disabled = true;
    $("load-log").textContent = "读取下一页"; $("log-stream").value = "stdout"; $("log-stream").disabled = false;
    globalThis.window?.rmgWorkViews?.sync("log-stream");
  }
  async function chooseLog(reference, label, taskId = null) {
    if (taskId && selectedTask !== taskId) return;
    if (typeof CustomEvent !== "undefined") document.dispatchEvent(new CustomEvent("rmg:navigate", {detail: "tasks"}));
    if (!taskId) {
      selectedTask = displayedTaskId = null; taskRequest += 1;
      $("task-workspace")?.setAttribute("data-work-output-only", "");
      renderTasks();
    }
    globalThis.window?.rmgWorkViews?.showScreen("task-workspace", "detail");
    const {kind, id} = reference;
    selectedLog = reference;
    offset = 0;
    logGeneration += 1;
    const generation = logGeneration;
    logDisplay().reset();
    const kinds = {job: "作业", operation: "操作", session: "会话"};
    $("log-description").textContent = `${label} · ${kinds[kind] || kind} ${id}`;
    visibleText($("task-output-title"), taskId ? "任务输出" : kind === "job" ? "作业日志" : "操作输出");
    $("log-stream").value = "stdout";
    $("log-stream").disabled = kind === "session";
    globalThis.window?.rmgWorkViews?.sync("log-stream");
    $("follow-log").checked = false;
    $("load-log").disabled = false;
    $("log-note").textContent = kind === "job" ? "正在读取远端日志…" : "正在读取已保存的输出…";
    await loadLog();
    const output = $("log-output");
    if (generation === logGeneration && navigationState().view === "tasks" && output.getClientRects?.().length !== 0)
      output.scrollIntoView({block: "nearest"});
  }

  async function loadLog() {
    if (!selectedLog || logBusy) return;
    logBusy = true;
    const generation = logGeneration;
    $("load-log").disabled = true;
    try {
      const requestedOffset = offset;
      const result = await api(logs.path(selectedLog, {offset: requestedOffset, limit: 32768, stream: $("log-stream").value}));
      if (generation !== logGeneration) return;
      const log = logs.describe(result, requestedOffset);
      let prefix = "";
      if (log.skipped) {
        prefix = `\n[日志已轮转：请求位置 ${requestedOffset}，可用输出从 ${log.earliest ?? "较新位置"} 开始；中间内容未保留。]\n`;
      } else if (log.truncated && requestedOffset === 0) {
        prefix = "\n[此记录的日志曾触及容量限制，历史输出可能不完整。]\n";
      }
      if (log.deleted) prefix += "\n[日志已按清理计划删除；作业 ID 与退出结果仍可查询。]\n";
      if (log.incomplete) prefix += "\n[远端记录日志时发生存储错误；输出不完整，请勿据此判断业务成功。]\n";
      const output = $("log-output");
      if (prefix) logDisplay().breakStream(prefix.trim());
      logDisplay().write(log.text);
      offset = log.nextOffset ?? requestedOffset;
      $("load-log").textContent = log.eof ? "检查新输出" : "读取下一页";
      $("log-note").textContent = log.eof ? "已显示当前收到的输出" : "还有输出可读取";
      if ($("follow-log").checked) output.scrollTop = output.scrollHeight;
    } catch (error) { if (generation === logGeneration) { $("log-note").textContent = "读取输出失败。 " + error.message; $("follow-log").checked = false; } }
    finally {
      logBusy = false;
      $("load-log").disabled = !selectedLog;
      if (generation !== logGeneration && selectedLog) queueMicrotask(loadLog);
    }
  }

  $("check-update").addEventListener("click", () => runUpdateAction("check", {}));
  $("install-update").addEventListener("click", () => {
    if (updatePlan?.state !== "ready" || !updatePlan.id) return;
    runUpdateAction("start", {plan_id: updatePlan.id});
  });
  $("rollback-update").addEventListener("click", async () => {
    const version = updateSnapshot?.installation?.previous_version;
    if (!version || !await confirmAction(`确认回退到 ${version}？将自动结束当前会话，安装兼容版本并启动管理器。数据库和远端部署保留现状。`, {title: "回退版本", acceptLabel: "回退版本"})) return;
    runUpdateAction("rollback", {version});
  });
  $("refresh-task").addEventListener("click", async () => {
    const id = selectedTask, control = $("refresh-task");
    if (!id || taskRemoteReads.has(id)) return;
    taskRemoteReads.add(id); control.disabled = true; control.setAttribute("aria-busy", "true");
    taskStatus("task-action-status", "正在查询远端状态…");
    try {
      if (await refreshTask(true) && selectedTask === id) taskStatus("task-action-status", "已更新远端状态");
      await loadTaskPage();
    } finally {
      taskRemoteReads.delete(id);
      if (selectedTask === id) { control.disabled = false; control.removeAttribute("aria-busy"); }
    }
  });
  $("cancel-task").addEventListener("click", async () => {
    const taskId = selectedTask, revision = navigationState().revision, control = $("cancel-task");
    if (!taskId || control.disabled || !await confirmAction("此操作会请求停止本任务中仍在运行的远端作业。已部署的文件和其他终端中的程序会保留。", {title: "取消当前任务", acceptLabel: "请求停止任务", cancelLabel: "保留任务"})) return;
    if (selectedTask !== taskId || revision !== navigationState().revision || control.disabled || !token) return;
    control.disabled = true; control.setAttribute("aria-busy", "true");
    taskStatus("task-action-status", "正在提交取消请求…");
    try {
      await api("tasks/" + encodeURIComponent(taskId) + "/cancel", "POST");
      if (selectedTask === taskId) taskStatus("task-action-status", "已提交取消请求，结束状态以任务记录为准。");
      await refreshOverview();
    } catch (error) { if (selectedTask === taskId) taskStatus("task-action-status", "取消结果待确认。请查询原任务。 " + error.message, true); }
    finally { control.disabled = false; control.removeAttribute("aria-busy"); }
  });
  $("load-log").addEventListener("click", loadLog);
  $("log-stream").addEventListener("change", async () => {
    offset = 0; logGeneration += 1; logDisplay().reset(); await loadLog();
  });
  $("logout").addEventListener("click", async () => {
    if (lockPending || locking) return;
    finishConfirmation(false);
    lockPending = true;
    try {
      const review = {dirty: false};
      if (typeof CustomEvent !== "undefined") document.dispatchEvent(new CustomEvent("rmg:check-console-lock", {detail: review}));
      if (review.dirty && !await confirmAction("锁定会关闭此标签页的操作界面，未保存的草稿会丢失。", {
        title: "锁定控制台", acceptLabel: "丢弃草稿并锁定", cancelLabel: "继续编辑",
      })) return;
      locking = true;
      window.addEventListener("pagehide", () => {
        if (typeof CustomEvent !== "undefined") document.dispatchEvent(new CustomEvent("rmg:console-lock"));
        try { sessionStorage.removeItem(storageKey); } catch { /* The reloaded page has no token fragment. */ }
        token = "";
      }, {once: true});
      location.reload();
    } finally { lockPending = false; }
  });

  const resetTaskFilters = () => {
    if ($("task-search")) $("task-search").value = "";
    if ($("task-state")) $("task-state").value = "all";
    globalThis.window?.rmgWorkViews?.sync("task-state");
    return loadTaskPage(0);
  };
  $("task-search")?.addEventListener("input", () => loadTaskPage(0));
  $("task-state")?.addEventListener("change", () => loadTaskPage(0));
  $("task-clear-filters")?.addEventListener("click", resetTaskFilters);
  $("task-list-retry")?.addEventListener("click", () => loadTaskPage());
  let refreshReset, refreshGeneration = 0;
  function settleRefresh() {
    const control = $("refresh-workspace");
    if (!control) return;
    control.disabled = false;
    control.removeAttribute("aria-busy");
  }
  $("refresh-workspace")?.addEventListener("click", async () => {
    const refresh = $("refresh-workspace");
    if (refresh.disabled) return;
    const generation = ++refreshGeneration;
    const dashboard = globalThis.window?.rmgDashboard;
    const {view, pane} = navigationState();
    const read = view === "sessions" ? dashboard?.refreshSessions
      : view === "operations" ? dashboard?.refreshWorkflows
      : view === "tasks" && pane === "activity" ? dashboard?.refreshActivities : null;
    if (refreshReset) clearTimeout(refreshReset);
    refresh.removeAttribute("data-complete");
    if ($("refresh-result")) $("refresh-result").textContent = "";
    // The current list can retry a stalled read independently of manager
    // status. Only the most recent click can settle the toolbar indicator.
    refresh.disabled = !read;
    refresh.setAttribute("aria-busy", "true");
    try {
      const overview = refreshOverview(), admin = dashboard?.refreshAdmin?.();
      if (read) {
        if (!await read()) return;
      } else {
        const [loaded, ...updates] = await Promise.all([overview, admin, globalThis.window?.rmgTesting?.refresh?.(),
          view === "tasks" && !pane ? loadTaskPage() : undefined]);
        if (!loaded || updates.includes(false)) return;
      }
      if (generation !== refreshGeneration || !token || typeof setTimeout !== "function") return;
      refresh.setAttribute("data-complete", "");
      if ($("refresh-result")) $("refresh-result").textContent = !read ? "管理器状态已刷新" :
        view === "sessions" ? "会话已刷新" : view === "operations" ? "常用任务已刷新" : "执行记录已刷新";
      refreshReset = setTimeout(() => { refresh.removeAttribute("data-complete"); refreshReset = null; }, 1200);
      refreshReset?.unref?.();
    } finally { if (generation === refreshGeneration) settleRefresh(); }
  });
  $("workspace-pending-toggle")?.addEventListener("click", () => {
    if (typeof CustomEvent !== "undefined") document.dispatchEvent(new CustomEvent("rmg:open-pending"));
    if (token) refreshOverview();
  });
  document.addEventListener?.("rmg:view-changed", (event) => {
    const {view, pane, changed} = event.detail;
    if (changed) {
      refreshGeneration++;
      settleRefresh();
      $("refresh-workspace")?.removeAttribute("data-complete");
      if (noticeKind === "success" && noticePage !== view) notice();
    }
    if (view === "tasks" && !pane) loadTaskPage();
    if (token && !document.hidden && view === "settings") refreshUpdates();
  });
  document.addEventListener?.("keydown", (event) => {
    if (event.key === "Tab" && !event.defaultPrevented && !event.isComposing && !event.ctrlKey && !event.altKey && !event.metaKey) {
      // A browser can finish native Tab navigation with just part of the next control in view.
      const previous = document.activeElement;
      window.requestAnimationFrame?.(() => {
        const focused = document.activeElement;
        if (focused === previous || !focused?.matches?.("#workspace-stage :focus-visible") ||
            focused.closest("dialog, .xterm, [hidden]")) return;
        const rect = focused.getBoundingClientRect();
        if (rect.height && rect.height < innerHeight && (rect.top < 0 || rect.bottom > innerHeight)) {
          focused.scrollIntoView({block: "nearest", inline: "nearest", behavior: "instant"});
        }
      });
      return;
    }
    if (event.key === "Enter" && event.repeat && !event.isComposing &&
        (event.target?.tagName === "BUTTON" || event.target?.tagName === "INPUT" && event.target.form)) {
      event.preventDefault();
      return;
    }
    if (event.key !== "/" || event.defaultPrevented || event.isComposing || event.ctrlKey || event.metaKey || event.altKey ||
        ["INPUT", "TEXTAREA", "SELECT"].includes(event.target?.tagName) || event.target?.isContentEditable || event.target?.closest?.("dialog[open]")) return;
    const {view} = navigationState();
    const id = view === "tasks" && $("activity-query")?.getClientRects?.().length ? "activity-query"
      : {devices: "device-search", tasks: "task-search", sessions: "session-search"}[view];
    const search = id && $(id);
    if (search && !search.disabled && !search.closest?.("[hidden]") && search.getClientRects?.().length !== 0) {
      event.preventDefault();
      search.focus();
    }
  });

  function openTerminalWindow(id) {
    if (!token || !/^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}$/.test(id)) return false;
    // Start with a fresh tab identity. No controller, draft or previous Agent
    // receipt from the opener should become a capability in a copied tab.
    const child = window.open("about:blank", "_blank", "popup,width=1180,height=800");
    if (!child) return false;
    try {
      child.opener = null;
      const storage = child.sessionStorage;
      for (const key of Object.keys(storage)) {
        if (/^(?:rmg\.|remote-mng\.)/.test(key)) storage.removeItem(key);
      }
      storage.setItem(storageKey, token);
      storage.setItem("rmg.terminal.receipts", JSON.stringify({selected:id}));
      storage.setItem("rmg.terminal.detached", "yes");
      child.location.replace(location.origin + location.pathname + "?view=sessions");
      return true;
    } catch {
      child.close();
      return false;
    }
  }
  if (typeof window !== "undefined") window.rmgDashboard = {api, openTerminalWindow, readState, download, upload, notice, dismissSuccess, confirm: confirmAction, onBackdropClick, refreshOverview, chooseLog, hasToken: () => Boolean(token), isLocking: () => locking,
    destination,
    setDiagnosticRenderer: (renderer) => {
      diagnosticRenderer = renderer;
      rendered.delete("attention");
      if (snapshot) renderAttention(snapshot.attention || []);
    },
    selectTask, selectOperation: (id, label) => chooseLog({kind: "operation", id}, label),
    selectJob: (target, id, generation) => chooseLog({kind: "job", target, id, generation}, target + " · 远端作业")};
  function startConsole() {
    refreshOverview();
    setInterval(async () => {
      if (document.hidden) return;
      await refreshOverview();
      const {view} = navigationState();
      if (connectionError && (view === "settings" || acceptedUpdate)) await refreshUpdates();
      const follow = $("follow-log");
      if (view === "tasks" && follow?.checked && !follow.closest?.("[hidden]") && follow.getClientRects?.().length !== 0) await loadLog();
    }, 3000);
  }

  async function exchangeLaunch() {
    const invalid = "打开链接已失效。" + webRecovery;
    const unavailable = "暂时无法验证链接。请在 Web IDE 的「端口」面板核对私有转发。" + webRecovery;
    if (!launch) throw new Error(invalid);
    if (location.protocol !== "https:") throw new Error(unavailable);
    const response = await fetch("/ui/api/launch", {
      method: "POST", cache: "no-store", ...browserConnection,
      signal: globalThis.AbortSignal?.timeout?.(10000),
      headers: {"Content-Type": "application/json"}, body: JSON.stringify({launch}),
    }).catch(() => null);
    if (response?.status === 401) throw new Error(invalid);
    if (response?.ok) {
      const payload = await response.json().catch(() => null);
      const bearer = payload?.result?.token;
      if (payload?.ok && typeof bearer === "string" && /^[A-Za-z0-9_-]+$/.test(bearer)) return bearer;
    }
    throw new Error(unavailable);
  }

  function showLocked(advice = lockedAdvice) {
    visibleText($("connection-state"), "控制台已锁定");
    notice(advice, launch === null ? "" : "bad");
  }

  if (webIDE) {
    visibleText($("update-summary"), "请在 Web IDE 终端运行 rmg update 管理软件更新。");
    for (const id of ["check-update", "update-history"]) $(id).hidden = true;
    document.querySelector(".installation-details").hidden = true;
  }
  if (launch !== null) {
    visibleText($("connection-state"), "正在验证控制台链接…");
    exchangeLaunch().then((bearer) => {
      if (locking) return;
      token = bearer;
      try { sessionStorage.setItem(storageKey, token); } catch { /* Keep the console open in memory. */ }
      if (typeof CustomEvent !== "undefined") document.dispatchEvent(new CustomEvent("rmg:console-unlocked"));
      startConsole();
    }, (error) => { if (!locking) showLocked(error.message); });
  } else if (token) startConsole();
  else showLocked();
})();
