"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const storageKey = "remote-mng.update-token";
  let token = "";
  try {
    const fragment = location.hash.slice(1);
    if (fragment) {
      token = new URLSearchParams(fragment).get("token") || "";
      sessionStorage.setItem(storageKey, token);
      history.replaceState(null, "", location.pathname + location.search);
    } else token = sessionStorage.getItem(storageKey) || "";
  } catch {
    history.replaceState(null, "", location.pathname);
  }
  const names = {queued: "准备更新", downloading: "下载发布包", preparing: "验证候选版本", handoff: "正在交接更新进程", quiescing: "正在结束当前会话", activating: "安装新版程序与 Skill", verifying: "验证更新结果", recovering: "恢复原有版本", succeeded: "更新完成", failed: "更新失败", rolled_back: "已回退", blocked: "等待处理", interrupted: "更新中断", cancelled: "已取消更新"};
  const terminal = new Set(["succeeded", "failed", "rolled_back", "blocked", "interrupted", "cancelled"]);
  let finished = false;
  let reading = null;
  let previousFacts = "", previousEvents = "";
  let recoveryPrompt = "";
  const initialMonitor = new URL("/update/", location.href);
  initialMonitor.hash = new URLSearchParams({token}).toString();
  const el = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (className) node.className = className;
    return node;
  };
  const stamp = (value) => {
    if (!value) return "尚未记录";
    const date = new Date(typeof value === "number" ? value * 1000 : value);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString("zh-CN", {hour12: false});
  };
  function message(value) {
    if (typeof value === "string") return value;
    return value?.message || value?.advice || value?.code || "";
  }
  function notice(value) {
    const box = $("monitor-notice");
    box.hidden = !value;
    text(box, value || "");
  }
  function text(element, value) {
    if (globalThis.window?.rmgMotion) return window.rmgMotion.text(element, value);
    if (element.textContent !== value) element.textContent = value;
  }
  function consoleLink(value) {
    if (!value) return null;
    const url = new URL(value, location.href);
    return url.protocol === "http:" && url.hostname === "127.0.0.1" && url.pathname === "/ui/"
      && !url.username && !url.password && url.hash.startsWith("#token=") ? url.href : null;
  }
  function monitorLink(value) {
    if (!value) return null;
    try {
      const url = new URL(value);
      const fragment = new URLSearchParams(url.hash.slice(1));
      return url.protocol === "http:" && url.hostname === "127.0.0.1" && url.pathname === "/update/"
        && !url.username && !url.password && !url.search && fragment.size === 1 && fragment.get("token")
        ? url.href : null;
    } catch { return null; }
  }
  function render(record) {
    const nextMonitor = monitorLink(record.monitor_url);
    if (nextMonitor && nextMonitor !== initialMonitor.href) {
      finished = true;
      $("monitor-title").textContent = "正在交接到新版更新进程…";
      location.assign(nextMonitor);
      return;
    }
    const state = record.state || "queued";
    const successful = ["succeeded", "rolled_back"].includes(state);
    finished = terminal.has(state);
    text($("monitor-title"), names[state] || state);
    $("monitor-title").className = state === "failed" ? "bad" : successful ? "good" : finished ? "warn" : "";
    text($("monitor-connection"), finished ? "已读取最终记录" : "独立更新进程已连接");
    $("monitor-dot").className = "dot online";
    $("monitor-observed").textContent = "本地读取 · " + new Date().toLocaleTimeString("zh-CN", {hour12: false});
    const fields = [["更新 ID", record.id], ["操作", (record.action || record.plan?.action) === "rollback" ? "兼容回退" : "安装更新"], ["原版本", record.current_version || record.previous_version || record.plan?.current_version], ["目标版本", record.target_version || record.plan?.target_version], ["开始时间", stamp(record.started_at || record.created_at)], ["记录更新", stamp(record.updated_at)]];
    if (record.shutdown) {
      const sessions = record.shutdown.sessions || [];
      const closed = sessions.filter(item => item.state === "closed").length;
      fields.push(["会话收尾", `已结束 ${closed} / ${sessions.length} 个会话`]);
    }
    const factKey = JSON.stringify(fields);
    if (previousFacts !== factKey) {
      previousFacts = factKey;
      $("monitor-facts").replaceChildren(...fields.filter(([, value]) => value != null).flatMap(([label, value]) => [el("dt", label), el("dd", value)]));
    }
    const timeline = $("monitor-events");
    const events = (record.events || record.steps || []).slice(-100);
    const eventKey = JSON.stringify([events, events.length ? "" : record.message]);
    if (eventKey !== previousEvents) {
      const continuing = Boolean(previousEvents);
      previousEvents = eventKey;
      timeline.replaceChildren();
      for (const event of events) {
        const phase = event.state || event.phase || event.stage;
        const item = el("li", null, "step" + (phase === "failed" ? " bad" : ""));
        item.append(el("h3", names[phase] || event.label || phase || "进度记录"));
        if (message(event)) item.append(el("p", message(event)));
        if (event.at || event.time || event.created_at) item.append(el("p", stamp(event.at || event.time || event.created_at), "small"));
        timeline.append(item);
      }
      if (!timeline.children.length) timeline.append(el("li", record.message || "更新进程已记录当前阶段。", "step"));
      if (continuing) globalThis.window?.rmgMotion?.reveal(timeline.lastElementChild, "status");
    }
    const resultAppeared = finished && $("monitor-result-panel").hidden;
    $("monitor-result-panel").hidden = !finished;
    const defaults = {succeeded: "程序与托管 Skill 已更新，验证结果已记录。", rolled_back: "兼容版本回退已完成。", blocked: "此次更新未能继续。处理下方阻碍后，让 Agent 重新检查更新计划。", interrupted: "更新记录表明流程中断。请让 Agent 查询此更新 ID 并核对当前版本，避免直接重复更新。", failed: "此次更新没有完成。请保留更新 ID，按恢复建议核对安装与管理器状态。"};
    $("monitor-result").textContent = message(record.error) || record.message || defaults[state] || "";
    const advice = message(record.advice) || message(record.recovery?.advice) || (record.recovery?.state ? "恢复状态：" + record.recovery.state : "");
    $("monitor-advice").textContent = advice;
    $("monitor-advice").hidden = !advice;
    $("monitor-agent").hidden = !successful;
    const recoverable = record.can_recover === true && /^[0-9a-f]{32}$/.test(record.id || "");
    $("monitor-recovery").hidden = !recoverable;
    if (recoverable) {
      const command = "rmg update recover --id " + record.id;
      $("monitor-recovery-command").textContent = command;
      recoveryPrompt = `请使用 remote-mng 查询更新 ${record.id}，核对原版本 ${record.plan.current_version} 和本地恢复记录，然后执行 ${command} 恢复此更新。${record.plan.home ? "使用原状态目录：" + record.plan.home + "。" : "使用此更新原有的状态目录。"}保留配置与远端任务 ID，不重发业务命令，报告恢复结果。`;
    } else {
      $("monitor-recovery-command").textContent = "";
      recoveryPrompt = "";
    }
    const link = consoleLink(record.console_url);
    $("monitor-console").hidden = !link;
    if (link) $("monitor-console").href = link;
    else $("monitor-console").removeAttribute("href");
    if (resultAppeared) globalThis.window?.rmgMotion?.reveal($("monitor-result-title"), "content");
  }
  function refresh() {
    if (!token) return;
    if (!reading) reading = read().finally(() => { reading = null; });
    return reading;
  }
  async function read() {
    const deadline = new AbortController();
    const timer = setTimeout(() => deadline.abort(), 8000);
    try {
      const response = await fetch("/update/api/status", {cache: "no-store", credentials: "omit",
        headers: {Authorization: "Bearer " + token}, signal: deadline.signal});
      const payload = await response.json();
      if (!response.ok || !payload.ok) throw new Error(response.status === 401 ? "更新进度链接已失效。请让 Agent 查询原更新 ID 获取状态。" : payload.error?.message || "暂时无法读取更新记录。");
      render(payload.result);
      notice();
    } catch (error) {
      $("monitor-dot").className = "dot offline";
      text($("monitor-connection"), "连接中断，保留已读取记录");
      const reason = deadline.signal.aborted ? "读取更新进度超时，可再次刷新。" : error.message;
      notice(reason + " 更新可能仍在进行；请勿重复启动。可让 Agent 查询原更新 ID。");
    } finally { clearTimeout(timer); }
  }
  $("monitor-refresh").addEventListener("click", async () => {
    const button = $("monitor-refresh");
    if (button.disabled || !token) return;
    button.disabled = true; button.setAttribute("aria-busy", "true");
    try { await refresh(); }
    finally { button.disabled = false; button.removeAttribute("aria-busy"); }
  });
  $("monitor-copy-recovery").addEventListener("click", async () => {
    if (!recoveryPrompt) return;
    try { await navigator.clipboard.writeText(recoveryPrompt); notice("已复制恢复请求，可交给当前 Agent 继续处理。"); }
    catch { notice(recoveryPrompt); }
  });
  if (!token) {
    $("monitor-connection").textContent = "缺少此更新的访问凭据";
    notice("请使用 Agent 或控制台返回的完整本地进度链接打开此页面。");
  } else {
    refresh();
    setInterval(() => { if (!finished && !document.hidden) refresh(); }, 1500);
    document.addEventListener("visibilitychange", () => { if (!finished && !document.hidden) refresh(); });
  }
})();
