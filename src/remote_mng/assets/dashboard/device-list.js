"use strict";

window.rmgDeviceRow = function ({item, observation, node, button, openDetails, buildDetails, test, terminal, files, repair}) {
  const labels = {never_connected: "待首次连接", online: "可连接", file_only: "仅文件入口可连接", unreachable: "连接不可达",
    auth_required: "需要登录凭据", trust_required: "需要核对身份", stale: "确认已过期", unknown: "状态待确认"};
  const root = node("article", null, "device-row");
  root.dataset.deviceName = item.name;
  const line = node("div", null, "device-summary");
  const name = button(item.name, () => openDetails(!expanded), "device-name");
  const heading = node("h3");
  heading.append(name);
  const identity = node("div", null, "device-identity");
  identity.append(heading);
  const env = observation?.inspection?.environment;
  const platform = [env?.platform?.value, env?.chip?.value, env?.os?.value].filter(Boolean);
  const protocol = (item.config.protocol || "ssh").toUpperCase();
  const endpoint = item.config.host + ":" + (item.config.port || (protocol === "SSH" ? 22 : 23));
  identity.append(node("span", [protocol, endpoint, ...platform].join(" · "), "device-endpoint"));
  const state = node("span", null, "device-state");
  const warnings = node("div", null, "device-warnings");
  const time = node("time");
  const sessions = node("span"), logins = node("span");
  function cell(label, ...content) {
    const cell = node("div", null, "device-cell");
    cell.append(node("span", label, "device-cell-label"), ...content);
    return cell;
  }
  const actions = node("div", null, "device-row-actions");
  const main = button("测试连接", () => {
    if (action === "repair") return repair(lastReport);
    if (action === "file") return files();
    return action === "terminal" ? terminal() : test();
  }, "device-primary");
  const secondary = button("传文件", () => action === "file" ? test() : files());
  actions.append(main, secondary);
  line.append(identity, cell("连接状态", state, warnings), cell("最近确认", time),
    cell("本工具终端", sessions), cell("系统登录记录", logins), actions);
  const details = node("div", null, "device-details");
  details.id = "device-details-" + encodeURIComponent(item.name);
  details.hidden = true;
  name.setAttribute("aria-controls", details.id);
  name.setAttribute("aria-expanded", "false");
  root.append(line, details);
  let expanded = false, action = "test", lastReport, detailActions;
  function syncActions() {
    if (!detailActions) return;
    detailActions.test.hidden = action === "test" || action === "file";
    detailActions.terminal.hidden = action === "terminal";
  }
  function expand(value) {
    if (value && !details.children.length) { detailActions = buildDetails(details); syncActions(); }
    expanded = value;
    name.setAttribute("aria-expanded", String(value));
    details.hidden = !value;
  }
  function update(summary, testing) {
    const currentState = summary?.state || "unknown";
    lastReport = summary;
    state.textContent = labels[currentState] || labels.unknown;
    state.className = "device-state " + (currentState === "online" || currentState === "file_only" ? "ok" : summary?.needs_attention ? "warn" : "neutral");
    const confirmed = summary?.last_confirmed_at;
    if (Number.isFinite(confirmed)) {
      const date = new Date(confirmed * 1000);
      const seconds = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
      time.textContent = seconds < 60 ? seconds + " 秒前" : seconds < 3600 ? Math.floor(seconds / 60) + " 分钟前" :
        seconds < 86400 ? Math.floor(seconds / 3600) + " 小时前" : date.toLocaleDateString();
      time.dateTime = date.toISOString(); time.title = date.toLocaleString();
    } else { time.textContent = "尚无记录"; time.removeAttribute("datetime"); time.removeAttribute("title"); }
    sessions.textContent = Number.isInteger(summary?.local_sessions) ? String(summary.local_sessions) : "—";
    logins.textContent = Number.isInteger(summary?.system_logins) ? summary.system_logins + " 条" : "—";
    logins.title = Number.isInteger(summary?.system_logins) ? "设备当前提供的系统登录记录" : "尚无有效的系统登录记录数据";
    const alerts = (summary?.alerts || []).filter(a => ["cpu", "memory"].includes(a.metric) && Number.isFinite(a.percent));
    warnings.textContent = alerts.map(a => (a.metric === "cpu" ? "CPU " : "内存 ") + Math.round(a.percent) + "%").join(" · ");
    warnings.hidden = alerts.length === 0;
    action = currentState === "file_only" ? "file" : currentState === "auth_required" || currentState === "trust_required" ? "repair" :
      currentState === "online" || (summary?.enrolled && ["stale", "unknown"].includes(currentState)) ? "terminal" : "test";
    main.textContent = action === "file" ? "传文件" : action === "repair" ? "处理异常" : action === "terminal" ? "打开终端" : testing ? "正在连接…" : "测试连接";
    if (!main.getAttribute("aria-busy")) main.disabled = Boolean(testing && action === "test");
    secondary.textContent = action === "file" ? "测试连接" : "传文件";
    if (!secondary.getAttribute("aria-busy")) secondary.disabled = Boolean(testing && action === "file");
    syncActions();
  }
  return {root, name, expand, update};
};
