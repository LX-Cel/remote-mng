"use strict";

window.rmgDeviceEndpoint = function ({host, protocol, port}) {
  const address = host.includes(":") && !host.startsWith("[") ? "[" + host + "]" : host;
  return address + ":" + (port || (protocol?.toLowerCase() === "telnet" ? 23 : 22));
};

window.rmgDeviceRow = function ({item, groupLabel, node, button, openDetails, buildDetails, openActivity, test, terminal, terminalLabel, files, repair, recoverLogin, openLoginDetails, ownedTest}) {
  const root = node("article", null, "device-row");
  root.dataset.deviceName = item.name;
  const name = button(null, () => openDetails(), "device-summary device-name");
  const heading = node("h3", null, "device-row-title");
  heading.setAttribute("aria-label", item.name);
  heading.append(name);
  const identity = node("span", item.name, "device-row-name");
  const protocol = (item.config.protocol || "ssh").toUpperCase();
  const endpoint = window.rmgDeviceEndpoint(item.config);
  const allowed = action => item.config.allowed_actions?.includes(action) ?? true;
  const key = encodeURIComponent(item.name);
  const listEndpoint = node("span", null, "device-endpoint");
  listEndpoint.append(node("span", protocol + " ·", "device-row-protocol"), node("span", endpoint, "device-row-address"));
  const state = node("span", null, "device-state");
  const meta = node("span", null, "device-row-meta");
  meta.append(identity, state);
  name.append(meta, listEndpoint);
  name.setAttribute("aria-controls", "device-workspace-detail");
  root.append(heading);
  let selected = false, detail;
  const directoryConnectionLabels = {
    online: "终端可用", file_only: "仅文件可用", unreachable: "连接不可达",
    auth_required: "需要登录凭据", trust_required: "需核对指纹",
    stale: "确认已过期", unknown: "状态待确认", never_connected: "待首次连接",
  };
  const directoryRecoveryLabels = {host_key: "需核对指纹", unlock: "密码待解锁"};
  const setText = (element, value, animate = false) => {
    if (element.textContent === value) return;
    const feedback = animate && selected && element.isConnected && element.textContent && !element.hidden;
    element.textContent = value;
    if (feedback) window.rmgMotion?.reveal(element, "status");
  };
  function select(value) {
    if (selected === value) return;
    selected = value;
    if (selected) {
      name.setAttribute("aria-current", "true");
      detail ??= createDetail();
    } else name.removeAttribute("aria-current");
  }
  function update(summary, login, counts, observed) {
    const testing = Boolean(login?.pending);
    const latest = login && !testing && login.completedAt >= (summary?.channels?.terminal?.observed_at || 0);
    const currentState = summary?.state || "unknown";
    const label = latest ? (login.connected ? "终端可连接" : login.outcome) : summary?.state_label || "状态待确认";
    const appearance = latest ? (login.connected ? "ok" : "warn") :
      summary?.needs_attention ? "warn" : currentState === "online" || currentState === "file_only" ? "ok" : "neutral";
    const compactLabel = latest ? directoryRecoveryLabels[login.recovery] :
      (currentState === "file_only" || label.includes(" · ")) ? directoryConnectionLabels[currentState] : null;
    setText(state, compactLabel || label);
    const tooltip = [item.name, protocol + " · " + endpoint, label].join("\n");
    if (name.title !== tooltip) name.title = tooltip;
    if (state.className !== "device-state " + appearance) state.className = "device-state " + appearance;
    if (selected) detail.refresh({summary, login, counts, observed, testing, latest, currentState, appearance, label});
  }

  // A long directory needs one summary per device, but only a visited device
  // needs connection actions, diagnostics or a running inspection.
  function createDetail() {
    let lastReport, lastLogin;
    const detailState = node("span", null, "device-state");
    const warnings = node("div", null, "device-warnings");
    const owned = button("查看占用测试", () => {
      const id = lastReport?.collection_deferred?.runs?.[0];
      if (id) ownedTest(id);
    }, "quiet");
    owned.hidden = true;
    const time = node("time");
    const logins = node("span");
    const activity = node("div", null, "device-activity-counts");
    const categories = [["command", "执行中命令", "commands"], ["job", "已知后台作业", "jobs"], ["session", "可接管终端", "sessions"]];
    const links = categories.map(([kind, label]) => {
      const link = button(label, () => openActivity(item, kind, link), "device-activity-link");
      link.dataset.activityKind = kind;
      activity.append(link);
      return link;
    });
    const activityFacts = node("div", null, "device-workspace-activity");
    activityFacts.append(node("h3", "正在进行"), activity);
    activityFacts.hidden = true;
    const system = node("div", null, "device-system-logins");
    system.append(node("span", "系统登录记录"), logins);
    activityFacts.append(system);
    const actions = node("div", null, "device-row-actions");
    // An overview can arrive between pointerdown and click. Promote the
    // recommended action by styling it, never by rebinding a focused button.
    const transfer = button("传文件", () => files(transfer));
    transfer.setAttribute("aria-haspopup", "dialog");
    transfer.hidden = !allowed("transfer");
    const controls = {
      terminal: button("打开终端", terminal),
      file: transfer,
      test: button("重新测试连接", test),
      repair: button("处理异常", () => repair(lastReport)),
      recover: button(null, () => recoverLogin(lastLogin)),
    };
    const buttons = Object.values(controls);
    actions.append(...buttons);
    const loginResult = node("div", null, "device-login-result");
    loginResult.setAttribute("role", "status");
    loginResult.hidden = true;
    const details = node("div", null, "device-details");
    details.id = "device-details-" + key;
    const header = node("header", null, "device-workspace-heading");
    const title = node("h2", item.name);
    title.tabIndex = -1;
    const address = node("div", null, "device-workspace-identity");
    address.append(title, node("p", [protocol, endpoint, groupLabel].filter(Boolean).join(" · "), "device-endpoint"));
    const status = node("div", null, "device-workspace-status");
    const confirmed = node("p", null, "small"), confirmationSource = node("span", "最近确认 ");
    confirmed.append(confirmationSource, time);
    status.append(detailState, confirmed);
    header.append(address, status);
    const connection = node("section", null, "device-workspace-section");
    connection.setAttribute("aria-label", "设备连接");
    connection.append(warnings, owned, actions, loginResult);
    const detailActions = buildDetails(details, {header, connection, actions, activityFacts,
      testConnection: allowed("check") ? test : null});
    function syncActions(action, testing, checkTrust, verifiedRoute) {
      controls.terminal.hidden = !allowed("session") || action === "recover" || action === "repair";
      const onlyTest = !allowed("session") && !allowed("transfer");
      controls.test.hidden = !allowed("check") || action === "recover" || !(checkTrust || onlyTest);
      controls.repair.hidden = action !== "repair";
      controls.recover.hidden = action !== "recover";
      if (!controls.terminal.hidden) setText(controls.terminal, terminalLabel());
      setText(controls.test, testing ? "正在连接…" : checkTrust ? "重新测试连接" : "测试连接", true);
      if (!controls.test.getAttribute("aria-busy")) controls.test.disabled = testing;
      if (!controls.repair.hidden) setText(controls.repair, verifiedRoute ? "核对 SSH 指纹" : "处理异常");
      if (!controls.recover.hidden) setText(controls.recover, lastLogin.actionLabel);
      const preferred = controls[action];
      const primary = preferred && !preferred.hidden ? preferred : buttons.find(button => !button.hidden);
      for (const control of buttons) {
        control.classList.toggle("device-primary", control === primary);
        control.classList.toggle("quiet", control !== primary);
      }
    }
    function refresh({summary, login, counts, observed, testing, latest, currentState, appearance, label}) {
      lastReport = summary;
      setText(detailState, label, true);
      detailState.className = state.className;
      if (lastLogin !== login) {
        const changed = Boolean(lastLogin || login);
        lastLogin = login;
        loginResult.replaceChildren();
        loginResult.hidden = !login;
        if (login) {
          loginResult.append(node("span", testing ? "正在验证终端登录…" : "上次登录测试 · " + login.outcome + " · " + login.observed));
          if (login.reason) loginResult.append(node("span", login.reason));
          if (!login.pending && !login.connected) loginResult.append(button("查看检查详情", () => openLoginDetails(login)));
          if (changed && selected && loginResult.isConnected)
            window.rmgMotion?.reveal(loginResult, "status");
        }
      }
      const confirmedAt = latest ? login.completedAt : summary?.last_confirmed_at;
      setText(confirmationSource, latest ? "登录测试 " : "最近确认 ");
      if (Number.isFinite(confirmedAt)) {
        const date = new Date(confirmedAt * 1000);
        const seconds = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
        setText(time, seconds < 60 ? seconds + " 秒前" : seconds < 3600 ? Math.floor(seconds / 60) + " 分钟前" :
          seconds < 86400 ? Math.floor(seconds / 3600) + " 小时前" : date.toLocaleDateString());
        time.dateTime = date.toISOString(); time.title = date.toLocaleString();
      } else { setText(time, "尚无记录"); time.removeAttribute("datetime"); time.removeAttribute("title"); }
      confirmed.hidden = !Number.isFinite(confirmedAt) || appearance === "ok";
      categories.forEach(([kind, label, key], index) => {
        const link = links[index];
        const count = counts?.[key];
        const value = Number.isInteger(count) ? String(count) : "—";
        const hasActivity = Number.isInteger(count) && count > 0;
        link.hidden = !hasActivity;
        link.classList.toggle("has-activity", hasActivity);
        setText(link, label + " " + value, hasActivity);
        link.title = kind === "job" ? (counts?.jobs_observed_at
          ? "上次确认作业状态于 " + new Date(counts.jobs_observed_at * 1000).toLocaleString()
          : "尚无远端运行状态的确认记录") : "查看" + item.name + "的" + label;
        link.setAttribute("aria-label", item.name + " · " + label + " " + (value === "—" ? "数量待确认" : value));
      });
      setText(logins, Number.isInteger(summary?.system_logins) ? summary.system_logins + " 条" : "—", true);
      logins.title = Number.isInteger(summary?.system_logins) ? "设备当前提供的系统登录记录" : "尚无有效的系统登录记录数据";
      system.hidden = !Number.isInteger(summary?.system_logins) || summary.system_logins <= 0;
      activityFacts.hidden = system.hidden && links.every(link => link.hidden);
      const alerts = (summary?.alerts || []).filter(a => ["cpu", "memory"].includes(a.metric) && Number.isFinite(a.percent));
      const notes = alerts.map(a => (a.metric === "cpu" ? "CPU " : "内存 ") + Math.round(a.percent) + "%");
      if (summary?.collection_deferred?.reason === "test_resource_busy") notes.unshift("测试占用，采集暂缓");
      owned.hidden = !summary?.collection_deferred?.runs?.length;
      setText(warnings, notes.join(" · "), true);
      warnings.hidden = notes.length === 0;
      let action = summary?.primary_action || "test";
      const verifiedRoute = currentState === "trust_required" && (summary?.channel === "file" || summary?.channels?.terminal?.error?.route);
      const checkTrust = action === "repair" && currentState === "trust_required" && !verifiedRoute;
      if (checkTrust) action = "test";
      if (latest && login.connected) action = "terminal";
      else if (latest && login.actionLabel) action = "recover";
      if (testing) action = action === "file" ? "file" : "test";
      syncActions(action, testing, checkTrust, verifiedRoute);
      if (selected) detailActions?.observe(observed);
    }
    return {details, title, header, refresh, openTools: () => detailActions?.openTools()};
  }
  return {
    root, name, select, update, openTools: () => detail?.openTools(),
    get details() { return detail?.details; },
    get header() { return detail?.header; },
    get title() { return detail?.title; },
  };
};
