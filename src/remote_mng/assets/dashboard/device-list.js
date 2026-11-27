"use strict";

window.rmgDeviceRow = function ({item, observation, node, button, openDetails, buildDetails, openActivity, test, terminal, files, repair, recoverLogin, ownedTest}) {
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
  function cell(field, label, ...content) {
    const cell = node("div", null, "device-cell");
    cell.dataset.field = field;
    cell.append(node("span", label, "device-cell-label"), ...content);
    return cell;
  }
  const actions = node("div", null, "device-row-actions");
  const main = button("测试连接", () => {
    if (action === "repair") return repair(lastReport);
    if (action === "file") return files();
    return action === "terminal" ? terminal() : test();
  }, "device-primary");
  const secondary = button("传文件", () => action === "file" ? test() : files(), "quiet");
  actions.append(main, secondary);
  line.append(identity, cell("connection", "连接状态", state, warnings, owned), cell("confirmed", "最近确认", time),
    cell("activity", "工具活动", activity), cell("logins", "系统登录记录", logins), actions);
  const loginResult = node("div", null, "device-login-result");
  loginResult.setAttribute("role", "status");
  loginResult.hidden = true;
  line.append(loginResult);
  const details = node("div", null, "device-details");
  details.id = "device-details-" + encodeURIComponent(item.name);
  details.hidden = true;
  name.setAttribute("aria-controls", details.id);
  name.setAttribute("aria-expanded", "false");
  root.append(line, details);
  let expanded = false, action = "test", lastReport, detailActions, lastLogin;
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
  function update(summary, login, counts) {
    const testing = login?.pending;
    if (lastLogin !== login) {
      lastLogin = login;
      loginResult.replaceChildren();
      loginResult.hidden = !login;
      if (login) {
        loginResult.append(node("span", login.pending ? "正在测试登录…" : "上次登录测试 · " + login.outcome + " · " + login.observed));
        if (login.reason) loginResult.append(node("span", login.reason));
        if (login.actionLabel) loginResult.append(button(login.actionLabel, () => recoverLogin(login)));
      }
    }
    const currentState = summary?.state || "unknown";
    lastReport = summary;
    state.textContent = (login ? "监测 · " : "") + (summary?.state_label || "状态待确认");
    state.className = "device-state " + (summary?.needs_attention ? "warn" : currentState === "online" || currentState === "file_only" ? "ok" : "neutral");
    const confirmed = summary?.last_confirmed_at;
    if (Number.isFinite(confirmed)) {
      const date = new Date(confirmed * 1000);
      const seconds = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
      time.textContent = seconds < 60 ? seconds + " 秒前" : seconds < 3600 ? Math.floor(seconds / 60) + " 分钟前" :
        seconds < 86400 ? Math.floor(seconds / 3600) + " 小时前" : date.toLocaleDateString();
      time.dateTime = date.toISOString(); time.title = date.toLocaleString();
    } else { time.textContent = "尚无记录"; time.removeAttribute("datetime"); time.removeAttribute("title"); }
    categories.forEach(([kind, label, key], index) => {
      const link = links[index];
      const count = counts?.[key];
      const value = Number.isInteger(count) ? String(count) : "—";
      link.classList.toggle("has-activity", Number.isInteger(count) && count > 0);
      link.textContent = label + " " + value;
      link.title = kind === "job" ? (counts?.jobs_observed_at
        ? "上次确认作业状态于 " + new Date(counts.jobs_observed_at * 1000).toLocaleString()
        : "尚无远端运行状态的确认记录") : "查看" + item.name + "的" + label;
      link.setAttribute("aria-label", item.name + " · " + label + " " + (value === "—" ? "数量待确认" : value));
    });
    logins.textContent = Number.isInteger(summary?.system_logins) ? summary.system_logins + " 条" : "—";
    logins.title = Number.isInteger(summary?.system_logins) ? "设备当前提供的系统登录记录" : "尚无有效的系统登录记录数据";
    const alerts = (summary?.alerts || []).filter(a => ["cpu", "memory"].includes(a.metric) && Number.isFinite(a.percent));
    const notes = alerts.map(a => (a.metric === "cpu" ? "CPU " : "内存 ") + Math.round(a.percent) + "%");
    if (summary?.collection_deferred?.reason === "test_resource_busy") notes.unshift("测试占用，采集暂缓");
    owned.hidden = !summary?.collection_deferred?.runs?.length;
    warnings.textContent = notes.join(" · ");
    warnings.hidden = notes.length === 0;
    action = summary?.primary_action || "test";
    const checkTrust = action === "repair" && currentState === "trust_required" && summary?.channel !== "file";
    if (checkTrust) action = "test";
    if (login?.connected && login.completedAt >= (summary?.channels?.terminal?.observed_at || 0)) action = "terminal";
    main.hidden = action === "test" && login?.recovery === "retry";
    main.textContent = action === "file" ? "传文件" : action === "repair" ? "处理异常" : action === "terminal" ? "打开终端" : testing ? "正在连接…" : checkTrust ? "重新测试连接" : "测试连接";
    if (!main.getAttribute("aria-busy")) main.disabled = Boolean(testing && action === "test");
    secondary.textContent = action === "file" ? "测试连接" : "传文件";
    if (!secondary.getAttribute("aria-busy")) secondary.disabled = Boolean(testing && action === "file");
    syncActions();
  }
  return {root, name, expand, update};
};
