"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const logs = globalThis.RmgLogPage;
  const storageKey = "remote-mng.ui-token";
  let token = "";
  try {
    const fragment = location.hash.slice(1);
    if (fragment.startsWith("token=") || /^[A-Za-z0-9_-]{64}$/.test(fragment)) {
      token = fragment.startsWith("token=") ? new URLSearchParams(fragment).get("token") : decodeURIComponent(fragment);
      sessionStorage.setItem(storageKey, token || "");
      history.replaceState(null, "", location.pathname + location.search);
    } else {
      token = sessionStorage.getItem(storageKey) || "";
    }
  } catch {
    history.replaceState(null, "", location.pathname);
  }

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
  const initialNavigation = Object.freeze({view: "overview", revision: 0});
  const navigationState = () => globalThis.window?.rmgNavigation ?? initialNavigation;
  let noticeKind = "", noticePage = null;
  let lockPending = false, locking = false;
  let diagnosticRenderer = null;
  const rendered = new Map();
  const busyTargets = new Set();
  const targetCards = new Map();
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
  const notice = (message = "", kind = "") => {
    const box = $("notice");
    const updated = box.textContent !== message || noticeKind !== kind;
    noticeKind = kind; noticePage = navigationState().view;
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
    if (origin?.isConnected && !origin.disabled) origin.focus();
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

  async function request(path, options) {
    try { return await fetch(path, options); }
    catch (cause) {
      const error = new Error("连接不到本机管理器。请重新打开控制台启动器，连接恢复后刷新页面；已提交的操作请先查看原记录。");
      error.code = "manager_unreachable";
      error.cause = cause;
      throw error;
    }
  }

  async function api(path, method = "GET", body = {}, extraHeaders = {}, keepalive = false, signal) {
    if (!token) throw new Error("控制台已锁定。重新打开控制台启动器，或让 Agent 提供新的本地链接。");
    const response = await request("/ui/api/" + path, {
      method, cache: "no-store", credentials: "omit", keepalive, signal,
      headers: {Authorization: "Bearer " + token, ...extraHeaders, ...(method === "POST" ? {"Content-Type": "application/json"} : {})},
      ...(method === "POST" ? {body: JSON.stringify(body)} : {}),
    });
    const payload = await response.json();
    if (!response.ok || !payload.ok) {
      if (response.status === 401) throw new Error("访问链接已失效。重新打开控制台启动器，或让 Agent 提供新链接。");
      const error = new Error(payload.error?.message || "暂时无法读取状态，请稍后重试。");
      error.code = payload.error?.code;
      error.details = payload.error?.details;
      throw error;
    }
    return payload.result;
  }

  async function upload(path, file, progress, signal) {
    if (!token) throw new Error("控制台已锁定，请重新打开本机控制台链接。");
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
        const error = new Error(xhr.status === 401 ? "访问链接已失效，请重新打开控制台。" : payload?.error?.message || "文件暂存失败，请检查本机空间后重试。");
        error.code = payload?.error?.code;
        reject(error);
      });
      xhr.addEventListener("error", () => { const error = new Error("文件尚未提交到设备：连接不到本机管理器，请恢复连接后重试。"); error.code = "manager_unreachable"; reject(error); });
      xhr.addEventListener("abort", () => reject(new Error("文件暂存已中止，尚未提交到设备。")));
      xhr.addEventListener("loadend", () => signal?.removeEventListener("abort", abort));
      signal?.addEventListener("abort", abort, {once: true});
      const body = new FormData(); body.append("file", file, file.name); xhr.send(body);
    });
  }

  async function download(path, body = {}) {
    if (!token) throw new Error("控制台尚未解锁，请使用本机控制台链接重新打开。");
    const response = await request("/ui/api/" + path, {
      method: "POST", cache: "no-store", credentials: "omit",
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

  const bytes = (value) => typeof value !== "number" ? "尚未测量"
    : value < 1024 ? value + " B" : value < 1048576 ? (value / 1024).toFixed(1) + " KiB"
      : value < 1073741824 ? (value / 1048576).toFixed(1) + " MiB" : (value / 1073741824).toFixed(1) + " GiB";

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
      interactive_tests: `仍有${quantity("个")}测试未结束或结果待确认。先在“测试”查看并处理原记录，再更新。`,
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
      plan.replaceChildren();
      if (value.pending_recovery) {
        plan.append(el("p", `更新 ${value.pending_recovery.id} 需要恢复。${updateMessage(value.pending_recovery.advice) || "可在最近更新记录中恢复此更新。"}`, "advice"));
        if (changed("update-recovery", value.pending_recovery.id)) $("update-history").open = true;
      }
      if (!updatePlan) for (const blocker of value.blockers || []) plan.append(el("p", updateMessage(blocker), "advice"));
      if (updatePlan) {
        const info = el("div", null, "update-release");
        info.append(el("h3", `${updatePlan.current_version || installation.current_version || "当前版本"} → ${updatePlan.target_version || "待确认"}`));
        if (updatePlan.checked_at || updatePlan.created_at) info.append(el("p", "检查时间 · " + stamp(updatePlan.checked_at || updatePlan.created_at), "small"));
        if (updatePlan.release?.notes) {
          const details = el("details");
          details.append(el("summary", "版本说明"), el("pre", updatePlan.release.notes, "release-notes"));
          info.append(details);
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
    if (updateBusy || !token) return;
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
    if (updateBusy) return;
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
  function evidence(value) {
    const details = el("details");
    details.append(el("summary", "故障证据与恢复建议", "small"), el("pre", JSON.stringify(value, null, 2)));
    return details;
  }

  function renderAttention(items) {
    const total = snapshot?.counts?.attention ?? items.length;
    const container = $("attention");
    const selection = globalThis.window?.getSelection?.();
    if (container.contains?.(document.activeElement) || (selection && !selection.isCollapsed && container.contains?.(selection.anchorNode))) return;
    if (!changed("attention", [items, total])) return;
    container.replaceChildren();
    if (!items.length) container.append(empty("暂无待处理事项"));
    for (const item of items) {
      const target = !item.task_id && snapshot?.targets.find((target) => target.name === item.target);
      const checks = (target?.inspection || target?.last_check)?.checks;
      const check = Array.isArray(checks) && checks.find((check) => ["fail", "warning", "warn"].includes(check.state) && check.message === item.message && JSON.stringify(check.diagnostic || null) === JSON.stringify(item.evidence || null));
      const explanation = item.device_summary ? {message: item.device_summary.state_label, advice: ""} :
        !item.task_id && diagnosticRenderer ? diagnosticRenderer.explainCheck(check || {state: "fail", message: item.message, advice: item.advice, diagnostic: item.evidence}) : item;
      const card = el("article", null, "target-card");
      const top = el("div", null, "row-top");
      top.append(el("h3", item.target || "本地任务"), badge(item.state));
      card.append(top, el("p", explanation.message), el("p", stamp(item.observed_at), "small"));
      if (item.evidence?.stage) {
        const sent = {not_sent: "业务命令尚未发送", sent: "业务输入已经发送，请先查询原记录", unknown: "是否执行仍待确认"};
        card.append(el("p", `失败位置：${stageNames[item.evidence.stage] || item.evidence.stage} · ${sent[item.evidence.business_input] || "检查原记录"}`, "advice"));
      }
      if (explanation.advice) card.append(el("p", explanation.advice, "advice"));
      if (!item.device_summary && (item.evidence || explanation.message !== item.message || explanation.advice !== item.advice)) {
        const details = el("details");
        details.append(el("summary", "技术详情", "small"), el("pre", JSON.stringify(check || item, null, 2)));
        card.append(details);
      }
      if (item.task_id) card.append(button("查看任务", async () => {
        if (typeof CustomEvent !== "undefined") document.dispatchEvent(new CustomEvent("rmg:navigate", {detail: "tasks"}));
        await selectTask(item.task_id);
        $("task-detail").scrollIntoView({block: "nearest"});
      }));
      else if (item.target) card.append(button("查看设备", () => {
        if (typeof CustomEvent !== "undefined") document.dispatchEvent(new CustomEvent("rmg:show-target", {detail: item.target}));
      }));
      const prompt = `请使用 remote-mng 检查${item.task_id ? "任务 " + item.task_id : "设备 " + item.target}的最新状态。先读取故障阶段与证据，结果未知时查询原任务，不重发业务命令。说明修复依据并继续已授权的工作。`;
      const handoff = el("details");
      handoff.append(el("summary", "交给 Agent 排查"), button("复制排查请求", async () => {
        try { await navigator.clipboard.writeText(prompt); notice("已复制排查请求。", "success"); }
        catch { notice(prompt); }
      }));
      card.append(handoff);
      container.append(card);
    }
    if (total > items.length) {
      container.append(el("p", `显示 ${items.length} / ${total} 项`, "small"));
      container.append(button("查看全部设备", () => document.dispatchEvent(new CustomEvent("rmg:navigate", {detail: "devices"}))));
      container.append(button("查看待处理任务", () => {
        $("task-state").value = "attention"; $("task-search").value = ""; taskOffset = 0;
        globalThis.window?.rmgWorkViews?.sync("task-state");
        document.dispatchEvent(new CustomEvent("rmg:navigate", {detail: "tasks"})); loadTaskPage(0);
      }));
    }
  }

  function renderTargets(targets) {
    if (!changed("targets", [targets, [...busyTargets]])) return;
    const container = $("targets");
    for (const placeholder of container.querySelectorAll?.(":scope > .empty") || []) placeholder.remove();
    const configured = new Set(targets.map(target => target.name));
    for (const [name, entry] of targetCards) if (!configured.has(name)) {
      entry.card.remove();
      targetCards.delete(name);
    }
    if ($("overview-onboarding")) $("overview-onboarding").hidden = Boolean(targets.length);
    if ($("overview-devices-panel")) $("overview-devices-panel").hidden = !targets.length;
    for (const target of targets) {
      const check = target.inspection;
      const current = target.monitor?.summary;
      const row = targetCards.get(target.name);
      const signature = JSON.stringify([target.target_generation, target.target_config_fingerprint, target.protocol, target.host, target.port,
        current?.state, current?.state_label, current?.needs_attention, current?.primary_action, check, target.storage, busyTargets.has(target.name)]);
      const confirmed = current?.last_confirmed_at ? "最近确认 · " + stamp(current.last_confirmed_at) : "";
      const terminalLabel = current?.state === "online" ? window.rmgDashboard?.terminalShortcutLabel?.(target) || "打开终端" : "";
      if (row?.signature === signature) {
        if (row.confirmed.textContent !== confirmed) row.confirmed.textContent = confirmed;
        row.confirmed.hidden = !confirmed;
        if (terminalLabel && row.terminalButton.textContent !== terminalLabel) row.terminalButton.textContent = terminalLabel;
        continue;
      }
      const card = el("article", null, "target-card");
      const identity = el("div", null, "overview-device-info");
      const top = el("div", null, "row-top");
      const tone = current?.needs_attention ? "warn" : ["online", "file_only"].includes(current?.state) ? "good" : "";
      const status = el("span", current?.state_label || "尚未检查", "overview-device-status " + tone);
      top.append(el("h3", target.name), status);
      const address = `${(target.protocol || "").toUpperCase()} · ${target.host || "—"}${target.port ? ":" + target.port : ""}`;
      identity.append(top, el("p", address, "device-address"));
      const confirmation = el("p", confirmed, "small");
      confirmation.hidden = !confirmed;
      identity.append(confirmation);
      if (check?.checks) {
        const details = el("details");
        details.append(el("summary", "查看检查结果", "small"));
        const checks = Array.isArray(check.checks) ? check.checks : Object.entries(check.checks).map(([name, value]) => ({name, ...(typeof value === "object" ? value : {message: value})}));
        if (diagnosticRenderer) {
          diagnosticRenderer.appendChecks(details, checks);
          const raw = el("details"); raw.append(el("summary", "原始检查结果", "small"), el("pre", JSON.stringify(checks, null, 2))); details.append(raw);
        } else for (const item of checks) {
            const line = el("p", `${item.label || item.name || item.code || "检查"}：${item.message || item.summary || stateName(item.state || item.status)}`, "small");
            details.append(line);
            if (item.advice) details.append(el("p", item.advice, "advice"));
            if (item.diagnostic) details.append(evidence(item.diagnostic));
        }
        identity.append(details);
      }
      const bottom = el("div", null, "row-bottom");
      if (Number.isFinite(target.storage?.free_bytes)) {
        identity.append(el("p", `Helper 存储：已用 ${bytes(target.storage.used_bytes)} · 可用 ${bytes(target.storage.free_bytes)} · 每流上限 ${bytes(target.storage.max_log_bytes)}`, "small"));
        identity.append(el("p", "存储观测 · " + stamp(target.storage.checked_at), "small"));
      }
      const showDevice = () => document.dispatchEvent(new CustomEvent("rmg:show-target", {detail: target.name}));
      const showButton = button("查看设备", showDevice);
      const terminalButton = button(terminalLabel, () => { if (typeof CustomEvent !== "undefined") document.dispatchEvent(new CustomEvent("rmg:terminal-target", {detail: target})); });
      const filesButton = button("传文件", () => {
        if (typeof CustomEvent !== "undefined") document.dispatchEvent(new CustomEvent("rmg:files-target", {
          detail: {target: target.name, trigger: filesButton, target_generation: target.target_generation,
            target_config_fingerprint: target.target_config_fingerprint},
        }));
      });
      filesButton.setAttribute("aria-haspopup", "dialog");
      const checkButton = button(busyTargets.has(target.name) ? "检查中…" : "测试连接", async () => {
        if (typeof CustomEvent !== "undefined") { document.dispatchEvent(new CustomEvent("rmg:test-target", {detail: target})); return; }
        busyTargets.add(target.name);
        renderTargets(snapshot.targets);
        try {
          const binding = target.target_generation && target.target_config_fingerprint ? {
            expected_target_generation: target.target_generation, expected_target_config_fingerprint: target.target_config_fingerprint} : {};
          const login = await api("targets/" + encodeURIComponent(target.name) + "/connection-test", "POST", binding);
          notice(target.name + (login.connected ? " 连接成功。" : " 登录结果待确认。"));
        } catch (error) { notice(error.message); }
        finally { busyTargets.delete(target.name); await refreshOverview(); }
      });
      checkButton.disabled = busyTargets.has(target.name);
      if (check) bottom.append(el("span", "上次完整诊断 · " + stamp(check.checked_at || check.observed_at), "small"));
      if (current?.state === "online") bottom.append(terminalButton);
      else if (current?.state === "file_only") bottom.append(filesButton);
      else if (current?.primary_action === "repair") {
        bottom.append(button(current.state === "trust_required" ? "查看指纹问题" : "查看连接问题", showDevice));
      } else bottom.append(checkButton);
      if (current?.primary_action !== "repair") bottom.append(showButton);
      card.append(identity, bottom);
      targetCards.set(target.name, {card, signature, confirmed: confirmation, terminalButton});
      if (row) {
        const wasFocused = row.card.contains?.(document.activeElement);
        const label = wasFocused ? document.activeElement.textContent : null;
        const opened = new Set(Array.from(row.card.querySelectorAll?.("details[open]") || [], details => details.firstElementChild?.textContent));
        for (const details of card.querySelectorAll?.("details") || []) if (opened.has(details.firstElementChild?.textContent)) details.open = true;
        if (typeof row.card.replaceWith === "function") row.card.replaceWith(card);
        else { row.card.remove?.(); container.append(card); }
        if (wasFocused) {
          const match = Array.from(card.querySelectorAll?.("button, summary") || []).find(item => item.textContent === label);
          (match || bottom.querySelector?.("button"))?.focus?.({preventScroll: true});
        }
        globalThis.window?.rmgMotion?.reveal(status, "status");
      } else container.append(card);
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
      $("task-detail").replaceChildren(empty("正在读取执行记录…"));
      $("refresh-task").hidden = true;
      $("cancel-task").hidden = true;
    }
    if (snapshot) renderTasks(snapshot.tasks);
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
      } catch (error) {
        if (taskSearchRequest !== request || !token) return;
        taskStatus("task-list-message", (taskSearchPage ? "任务列表更新失败，仍显示上次结果。" : "无法读取任务列表。") + " " + error.message, true);
        $("task-list-retry").hidden = false;
      } finally {
        if (taskSearchRequest === request) taskSearchRequest = null;
      }
    })();
    return request.promise;
  }

  function renderTasks(preview = []) {
    const {query, state} = taskFilters();
    if (!taskSearchPage && (navigationState().view === "tasks" || taskSearchRequest)) return;
    const matches = taskSearchPage?.items || preview;
    const offset = taskSearchPage?.offset || 0, total = taskSearchPage?.total ?? matches.length;
    if (!changed("tasks", [matches, selectedTask, query, state, offset, total])) return;
    const container = $("tasks");
    const focus = container.contains?.(document.activeElement) ? document.activeElement?.dataset?.workFocusKey : null;
    const scroll = container.scrollTop || 0;
    container.replaceChildren();
    if ($("task-filter-count")) $("task-filter-count").textContent = total ? `${offset+1}–${offset+matches.length} / ${total} 条` : "0 条";
    if ($("task-clear-filters")) $("task-clear-filters").hidden = !query && state === "all";
    if ($("task-selection-note")) $("task-selection-note").hidden = !selectedTask || matches.some((task) => task.id === selectedTask);
    if (!matches.length) container.append(empty(query || state !== "all" ? "没有匹配的任务" : "暂无任务"));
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

  function renderRecentTasks(tasks) {
    const container = $("recent-tasks");
    if (!container || !changed("recent-tasks", tasks)) return;
    container.replaceChildren();
    if (!tasks.length) {
      container.append(empty("暂无执行记录"));
      return;
    }
    for (const task of tasks.slice(0, 5)) {
      const row = button("", async () => {
        if (typeof CustomEvent !== "undefined") document.dispatchEvent(new CustomEvent("rmg:navigate", {detail: "tasks"}));
        await selectTask(task.id);
      }, "task-row");
      const top = el("div", null, "row-top");
      top.append(el("strong", task.title || short(task.id)), badge(task.state));
      row.append(top, el("p", `${task.target || "未指定设备"} · ${stamp(task.updated_at || task.created_at)}`, "small"));
      container.append(row);
    }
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
    if (!changed("detail", task)) return;
    $("task-title").textContent = task.title || "任务详情";
    $("task-subtitle").textContent = task.id;
    const container = $("task-detail");
    const sameTask = displayedTaskId === task.id;
    const openSections = new Set(sameTask ? Array.from(container.querySelectorAll?.("details[data-disclosure]") || []).filter((item) => item.open).map((item) => item.getAttribute("data-disclosure")) : []);
    const previousScroll = sameTask ? container.scrollTop : 0;
    const focusedSection = sameTask && document.activeElement?.tagName === "SUMMARY" ? document.activeElement.parentElement?.getAttribute("data-disclosure") : null;
    const focusedAction = sameTask && container.contains?.(document.activeElement) ? document.activeElement?.dataset?.taskFocusKey : null;
    const disclosure = (key, ...children) => {
      const item = el("details"); item.setAttribute("data-disclosure", key); item.open = openSections.has(key); item.append(...children); return item;
    };
    const taskButton = (key, title, action) => {
      const item = button(title, action); item.dataset ||= {}; item.dataset.taskFocusKey = key; return item;
    };
    displayedTaskId = task.id;
    container.replaceChildren();
    const facts = el("dl", null, "facts");
    addFact(facts, "任务状态", stateName(task.state));
    addFact(facts, "目标设备", task.target);
    addFact(facts, "产物", task.artifact);
    addFact(facts, "记录更新", stamp(task.updated_at));
    container.append(facts);
    const metadata = disclosure("metadata");
    const metadataFacts = el("dl", null, "facts");
    addFact(metadataFacts, "任务编号", task.id);
    addFact(metadataFacts, "提交来源", sourceName(task.source));
    if (task.source === "developer_console") addFact(metadataFacts, "来源标识", task.source);
    addFact(metadataFacts, "配置版本", task.config_revision);
    addFact(metadataFacts, "步骤提交", task.sealed ? "已结束" : "可继续添加");
    metadata.append(el("summary", "记录信息"), metadataFacts);
    container.append(metadata);
    if (task.plan?.length) {
      const plan = disclosure("plan");
      plan.append(el("summary", "提交时的计划", "small"), el("p", "实际执行以下方步骤为准。", "small"), el("pre", JSON.stringify(task.plan, null, 2)));
      container.append(plan);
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
      if (step.error?.details?.diagnostic) item.append(disclosure(stepKey + ":evidence", el("summary", "故障证据与恢复建议", "small"), el("pre", JSON.stringify(step.error.details.diagnostic, null, 2))));
      const parameters = step.parameters || step.params;
      if (parameters) {
        const plan = disclosure(stepKey + ":parameters");
        plan.append(el("summary", "实际提交参数与命令", "small"), el("pre", JSON.stringify(parameters, null, 2)));
        item.append(plan);
      }
      if (step.source) item.append(el("p", "提交来源 · " + (typeof step.source === "string" ? sourceName(step.source) : JSON.stringify(step.source)), "small"));
      if (step.source === "developer_console") item.append(disclosure(stepKey + ":source", el("summary", "提交来源详情", "small"), el("pre", JSON.stringify({source: step.source}, null, 2))));
      if (step.outcome || step.phase) item.append(el("p", `执行阶段 · ${step.outcome || step.phase}`, "small"));
      const details = step.result || step.observation;
      if (details?.logs_draining || details?.result?.logs_draining) {
        const status = details.result || details;
        item.append(el("p", `脚本已退出（${status.script_exit_code ?? "待确认"}），后台进程仍占用输出管道。先核对原作业和启动脚本的输出重定向，不重复部署。`, "advice"));
      }
      if (details) {
        item.append(disclosure(stepKey + ":result", el("summary", "查看操作结果", "small"), el("pre", JSON.stringify(details, null, 2))));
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
          const full = el("details");
          full.append(el("summary", "查看完整清理计划"), el("pre", JSON.stringify(plan, null, 2)));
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
              const details = el("details");
              details.append(el("summary", "清理记录"), el("pre", JSON.stringify(result, null, 2)));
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
      container.append(disclosure("maintenance", el("summary", "日志维护"), cleanup));
    }
    container.scrollTop = previousScroll;
    if (focusedSection) Array.from(container.querySelectorAll?.("details[data-disclosure]") || []).find((item) => item.getAttribute("data-disclosure") === focusedSection)?.querySelector("summary")?.focus({preventScroll: true});
    if (focusedAction) Array.from(container.querySelectorAll?.("button[data-task-focus-key]") || []).find((item) => item.dataset.taskFocusKey === focusedAction)?.focus({preventScroll: true});
  }

  function renderActivities(records, containerId, kind) {
    if (!changed(containerId, records)) return;
    const container = $(containerId);
    container.replaceChildren();
    const visible = records.filter((item) => !["task", "target_inspection", "storage_health"].includes(item.kind)).slice(0, 30);
    if (!visible.length) container.append(empty(kind === "session" ? "暂无终端会话。" : "暂无操作记录。"));
    for (const record of visible) {
      const row = el("div", null, "activity-row");
      const info = el("div");
      const names = {exec: "执行命令", upload: "上传", download: "下载", transfer: "文件传输", operation: "操作", session: "终端", session_step: "交互输入", job_reference: "后台任务"};
      info.append(el("strong", `${record.target || "本地"} · ${names[record.kind || kind] || record.kind || kind}`), el("p", `${short(record.id)} · ${stamp(record.updated_at || record.created_at)}`));
      if (record.progress) {
        const p = record.progress;
        info.append(el("p", `传输进度 · ${p.completed_files ?? 0} / ${p.total_files ?? "—"} 个文件 · ${bytes(p.bytes_transferred)} / ${bytes(p.total_bytes)}`, "small"));
        if (p.path) info.append(el("p", "当前文件 · " + p.path, "small"));
      }
      if (record.shell) info.append(el("p", record.shell.state === "unconfirmed" ? "尚未确认的 Shell" : "Shell · " + stateName(record.shell.state), "small"));
      if (record.kind === "session_step" || record.shell?.state === "unconfirmed") {
        const raw = el("details"); raw.append(el("summary", "记录详情", "small"), el("pre", JSON.stringify({kind: record.kind, shell: record.shell}, null, 2))); info.append(raw);
      }
      if (record.error?.details?.diagnostic) info.append(evidence(record.error.details.diagnostic));
      const status = el("div", null, "activity-status");
      status.append(badge(record.state, record.kind === "job_reference" && record.state === "succeeded" ? "提交已记录" : undefined));
      if (record.kind !== "job_reference") status.append(button("日志", () => chooseLog({kind, id: record.id}, `${record.target || ""} / ${short(record.id)}`)));
      row.append(info, status);
      container.append(row);
    }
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
      snapshot = await readState("overview");
      received = true;
      visibleText($("connection-state"), "管理器已连接");
      $("connection-dot").className = "dot online";
      $("server-version").textContent = "v" + (snapshot.server.version || "—");
      $("last-update").textContent = "刷新于 " + new Date().toLocaleTimeString("zh-CN", {hour12: false});
      visibleText($("count-targets"), snapshot.targets.length);
      visibleText($("count-running"), snapshot.counts?.active_tasks ?? snapshot.tasks.filter((task) => task.state === "running").length);
      const attentionCount = snapshot.counts?.attention ?? (snapshot.attention || []).length;
      visibleText($("count-attention"), attentionCount);
      $("count-attention").className = attentionCount > 0 ? "needs-attention" : "";
      visibleText($("count-sessions"), snapshot.counts?.active_sessions ?? snapshot.sessions.filter((session) => session.state === "open").length);
      $("activity-scope").textContent = `操作 ${Math.min(30, snapshot.operations.length)} / ${snapshot.counts?.operations_total ?? snapshot.operations.length} · 会话 ${Math.min(30, snapshot.sessions.length)} / ${snapshot.counts?.sessions_total ?? snapshot.sessions.length}`;
      if (connectionError && $("notice").textContent === connectionError) notice();
      connectionError = "";
      renderTargets(snapshot.targets);
      renderAttention(snapshot.attention || []);
      renderTasks(snapshot.tasks);
      renderRecentTasks(snapshot.tasks);
      renderActivities(snapshot.operations, "operations", "operation");
      renderActivities(snapshot.sessions, "sessions", "session");
      if (typeof CustomEvent !== "undefined") document.dispatchEvent(new CustomEvent("rmg:overview", {detail: snapshot}));
      if (navigationState().view === "tasks") {
        if (!taskRemoteReads.has(selectedTask)) refreshTask();
        loadTaskPage();
      }
      if (navigationState().view === "settings" || acceptedUpdate) refreshUpdates();
    } catch (error) {
      if (received) { notice("部分状态未能读取，可刷新重试。", "bad"); return; }
      if (typeof CustomEvent !== "undefined") document.dispatchEvent(new CustomEvent("rmg:overview-unavailable", {detail: {}}));
      visibleText($("connection-state"), error.code === "state_read_timeout" ? "管理器响应超时" : snapshot ? "暂时断开，保留记录" : "无法连接管理器");
      $("connection-dot").className = "dot offline";
      if (!snapshot) for (const id of ["targets", "attention", "tasks", "recent-tasks"]) $(id)?.replaceChildren(empty("暂时无法读取。检查管理器后点击刷新。"));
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
      if (snapshot) renderTasks(snapshot.tasks);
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
    $("log-stream").value = "stdout";
    $("log-stream").disabled = kind === "session";
    globalThis.window?.rmgWorkViews?.sync("log-stream");
    $("follow-log").checked = false;
    $("load-log").disabled = false;
    $("log-note").textContent = kind === "job" ? "正在读取远端日志…" : "正在读取已保存的输出…";
    await loadLog();
    if (generation === logGeneration && navigationState().view === "tasks") $("log-output").scrollIntoView({block: "nearest"});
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

  $("refresh-overview").addEventListener("click", async () => {
    const refresh = $("refresh-overview");
    if (refresh.disabled) return;
    refresh.disabled = true; refresh.setAttribute("aria-busy", "true");
    try { await Promise.all([refreshOverview(), loadTaskPage()]); }
    finally { refresh.disabled = false; refresh.removeAttribute("aria-busy"); }
  });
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
  $("refresh-workspace")?.addEventListener("click", async () => {
    const refresh = $("refresh-workspace");
    refresh.disabled = true; refresh.setAttribute("aria-busy", "true");
    try { await Promise.all([refreshOverview(), globalThis.window?.rmgDashboard?.refreshAdmin?.()]); }
    finally { refresh.disabled = false; refresh.removeAttribute("aria-busy"); }
  });
  for (const metric of document.querySelectorAll?.("[data-task-filter]") || []) {
    metric.addEventListener("click", () => {
      $("task-search").value = ""; $("task-state").value = metric.dataset.taskFilter;
      globalThis.window?.rmgWorkViews?.sync("task-state");
      return loadTaskPage(0);
    });
  }
  for (const metric of document.querySelectorAll?.("[data-overview-attention]") || []) {
    metric.addEventListener("click", () => {
      $("attention-heading")?.scrollIntoView({block: "center"});
      $("attention-heading")?.focus({preventScroll: true});
    });
  }
  let menuOpen = false;
  const narrowNav = globalThis.window?.matchMedia?.("(max-width: 760px)");
  const setMenu = (open) => {
    menuOpen = open;
    document.querySelector?.(".shell")?.classList.toggle("navigation-open", open);
    $("navigation-toggle")?.setAttribute("aria-expanded", String(open));
    $("navigation-toggle")?.setAttribute("aria-label", open ? "关闭导航" : "打开导航");
    if ($("workspace-navigation")) $("workspace-navigation").inert = Boolean(narrowNav?.matches && !open);
    if (open) document.querySelector?.(".workspace-nav [aria-current='page']")?.focus();
  };
  narrowNav?.addEventListener?.("change", () => {
    const hadFocus = $("workspace-navigation")?.contains(document.activeElement);
    setMenu(false);
    if (narrowNav.matches && hadFocus) $("navigation-toggle")?.focus({preventScroll: true});
  });
  setMenu(false);
  $("navigation-toggle")?.addEventListener("click", () => setMenu(!menuOpen));
  document.addEventListener?.("click", (event) => {
    if (menuOpen && event.target?.closest && !event.target.closest("#workspace-navigation, #navigation-toggle")) setMenu(false);
  });
  document.addEventListener?.("rmg:view-changed", (event) => {
    const wasMenuOpen = menuOpen;
    const {view, changed} = event.detail;
    if (changed && noticeKind === "success" && noticePage !== view) notice();
    if (view === "tasks") loadTaskPage();
    if (token && !document.hidden && view === "settings") refreshUpdates();
    setMenu(false);
    if (wasMenuOpen) $("page-heading")?.focus({preventScroll: true});
  });
  document.addEventListener?.("keydown", (event) => {
    if (event.key === "Escape" && menuOpen) { setMenu(false); $("navigation-toggle")?.focus(); }
    if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey || ["INPUT", "TEXTAREA", "SELECT"].includes(event.target?.tagName) || event.target?.isContentEditable) return;
    const id = {devices: "device-search", tasks: "task-search", sessions: "session-search"}[navigationState().view];
    const search = id && $(id);
    if (search && !search.disabled) { event.preventDefault(); search.focus(); }
  });

  if (typeof window !== "undefined") window.rmgDashboard = {api, readState, download, upload, notice, confirm: confirmAction, refreshOverview, chooseLog, hasToken: () => Boolean(token), isLocking: () => locking,
    setDiagnosticRenderer: (renderer) => {
      diagnosticRenderer = renderer;
      rendered.delete("attention"); rendered.delete("targets");
      for (const entry of targetCards.values()) entry.signature = null;
      if (snapshot) { renderAttention(snapshot.attention || []); renderTargets(snapshot.targets); }
    },
    selectTask, selectOperation: (id, label) => chooseLog({kind: "operation", id}, label),
    selectJob: (target, id, generation) => chooseLog({kind: "job", target, id, generation}, target + " · 远端作业")};
  if (!token) {
    $("connection-state").textContent = "控制台已锁定";
    notice("重新打开控制台启动器，或让 Agent 提供新的本地链接。");
  } else {
    refreshOverview();
    setInterval(async () => {
      if (document.hidden) return;
      const {view} = navigationState();
      if (["overview", "tasks", "devices", "sessions"].includes(view)) await refreshOverview();
      else if (view === "settings" || acceptedUpdate) await refreshUpdates();
      if (navigationState().view === "tasks" && $("follow-log").checked) await loadLog();
    }, 3000);
  }
})();
