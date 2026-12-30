"use strict";

/* Developer controls share the daemon's configuration and execution records. */
(() => {
  const $ = (id) => document.getElementById(id);
  const dashboard = window.rmgDashboard;
  if (!dashboard) return;
  const logs = globalThis.RmgLogPage;
  const confirmAction = dashboard.confirm;
  const node = (tag, text, className) => {
    const item = document.createElement(tag);
    if (text !== undefined && text !== null) item.textContent = String(text);
    if (className) item.className = className;
    return item;
  };
  const headings = {devices: "设备", tasks: "执行记录", sessions: "共享终端", operations: "常用任务", settings: "设置"};
  const testParents = new Map([["run", "tasks"], ["devices", "devices"]]);
  const testTabs = new Map([...testParents].map(([tab, view]) => [view, tab]));
  const actionButton = (label, callback, className = "quiet") => {
    const item = node("button", label, className);
    item.type = "button";
    item.addEventListener("click", () => runButton(item, callback));
    return item;
  };
  const stringify = (value) => JSON.stringify(value, null, 2);
  const identifier = () => typeof crypto.randomUUID === "function" ? crypto.randomUUID()
    : Array.from(crypto.getRandomValues(new Uint8Array(24)), (v) => v.toString(16).padStart(2, "0")).join("");
  const controllerId = identifier();
  const controllerName = "developer:" + controllerId;
  let admin = null;
  let overview = null;
  let overviewAvailable = false;
  let adminRefresh = null;
  let groupWrites = 0;
  let deviceCheckGeneration = 0;
  let hostKeyReview = null;
  let deviceContext = null;
  let deviceContextBinding = null;
  let maintenanceMode = null, maintenanceGeneration = 0, helperCleanupGeneration = 0;
  let activeDeviceTools = null;
  const loginResults = new Map();
  const deviceRows = new Map();
  const deviceRowKeys = new Map();
  let selectedDevice = null, deviceDetailActivated = false, deviceListScroll = 0, devicePageScroll = 0;
  const deviceDetails = new Map(), pendingDetails = new Map();
  let currentView = "overview";
  let currentPane = "", currentTesting = null;
  let sessionListReturn = null, sessionScreenRevision = 0;
  // Renew pending console intents on every navigation, including a reselected view.
  let navigationGeneration = 0;
  // Page-level work survives reselecting its current view.
  let viewRevision = 0;
  window.rmgNavigation = Object.freeze({
    navigate,
    get view() { return currentView; },
    get pane() { return currentPane; },
    get testing() { return currentTesting; },
    get revision() { return viewRevision; },
  });
  let interactionGeneration = 0;
  let configGeneration = 0;
  let editingDevice = null, editingBinding = {};
  let suggestedDeviceName = null;
  let deviceEditorOpener = null;
  let deviceShellSelected = false;
  let deviceOriginal = {};
  let deviceRevision = null;
  let deviceGroupRevision = null;
  let editingProfile = null;
  let profileRevision = null;
  let editingTemplate = null, templateEditEpoch = 0;
  let templateRevision = null;
  let pendingChange = null;
  let changeGeneration = 0;
  let passwordTarget = null;
  let passwordDialogGeneration = 0;
  let vaultRequest = null;
  let vaultDialogGeneration = 0;
  let activeSession = null;
  let launchDestination = dashboard.destination;
  let unavailableSelection = false;
  let viewRevisionNumber = 0, reportedTerminal = null;
  let sessionRecord = null;
  let terminalWorkspace;
  let linkedSession = null;
  let sessionOffset = 0;
  let sessionBusy = false;
  let observation = null, observeTimer, eventOffset = 0;
  let loadedPrepareRequest = null;
  let sessionPage = null;
  let sessionHistoryOffset = 0;
  const sessionListInterval = 3000, sessionListTimeout = 5000;
  let sessionListPath = "", sessionListError = "", sessionListCheckedAt = 0;
  let sessionListRequest = null;
  const pendingInputs = new Map();
  const sessionDrafts = new Map();
  const pendingPreparations = new Map();
  let prepareViewRevision = 0;
  let prepareReportSignature = "";
  let prepareReport = null;
  let heartbeat = null;
  let pendingOpen = null;
  let terminalTarget = null;
  let terminalNeedsSelection = false;
  const terminalChoiceSignatures = new Map();
  let terminalOpeningRevision = 0;
  // Recovery stores read-only locators, never the control identity, input or opening command.
  const receiptStorageKey = "rmg.terminal.receipts";
  try {
    const saved = JSON.parse(sessionStorage.getItem(receiptStorageKey) || "{}");
    if (/^console-open-[a-f0-9]{40}$/.test(saved.open)) pendingOpen = {locator: saved.open, checkWhenOnline:true};
    const valid = value => typeof value === "string" && /^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}$/.test(value);
    for (const [sid, rid] of saved.inputs || []) if (valid(sid) && valid(rid)) pendingInputs.set(sid, rid);
    // A targeted launch must never briefly display or report the tab's previous terminal.
    if (launchDestination?.session == null) {
      if (valid(saved.selected)) activeSession = saved.selected;
      else if (pendingInputs.size) activeSession = pendingInputs.keys().next().value;
    }
    if (saved.scope === "disconnected") $("session-state").value = saved.scope;
    if (Number.isSafeInteger(saved.offset) && saved.offset >= 0) sessionHistoryOffset = saved.offset;
  } catch { /* Storage can be unavailable in a private browser context. */ }
  function showSessionSelection() {
    $("session-view").classList.toggle("session-unselected", !activeSession);
    $("session-controls").hidden = !activeSession;
  }
  showSessionSelection();
  function saveReceipts() {
    try {
      if (pendingInputs.size || pendingOpen || activeSession) {
        sessionStorage.setItem(receiptStorageKey, JSON.stringify({inputs: [...pendingInputs], open: pendingOpen?.locator,
          selected: unavailableSelection ? null : activeSession, scope: $("session-state").value, offset: sessionHistoryOffset}));
      } else sessionStorage.removeItem(receiptStorageKey);
    } catch { /* In-memory locators still work in this tab until it reloads. */ }
  }
  let terminalOutput = null;
  let renderedDevices = null, renderedSessions = "", renderedTemplates = "";
  const pendingProfileTests = new Map();
  const helperStates = new Map();
  const helperPanels = new Map();
  const templateTargets = new Map();
  const viewNames = new Set(Object.keys(headings));
  const drafts = new Map();
  let addressOnly = false;
  function watchDraft(name, view, fields, panel) {
    const draft = {view, fields, panel, baseline: null, observed: null, revision: 0}; drafts.set(name, draft);
    for (const id of fields) for (const event of ["input", "change"]) $(id)?.addEventListener(event, () => {
      if (name === "设备配置" && id !== "device-host") addressOnly = false;
      if (id === "device-host" && event === "input") {
        suggestNameFromHost();
        updatePortHint();
      }
      const value = draftValue(draft);
      if (event === "input" || value !== draft.observed) {
        interactionGeneration += 1;
        draft.revision += 1;
        if (name === "设备配置" && !$("device-error").hidden) message("device-error");
      }
      draft.observed = value; updateDraftStatus();
    });
  }
  function draftValue(draft) {
    return JSON.stringify(draft.fields.map((id) => { const field = $(id); return id === "device-password" || field?.type === "password" ? Boolean(field?.value) : [field?.value, Boolean(field?.checked)]; }));
  }
  function rememberDraft(name) { const draft = drafts.get(name); if (draft) draft.baseline = draft.observed = draftValue(draft); updateDraftStatus(); }
  function isDirty(name) { const draft = drafts.get(name); return Boolean(draft?.baseline !== null && (!draft.panel || !$(draft.panel).hidden) && draftValue(draft) !== draft.baseline); }
  function updateDraftStatus() {
    const status = $("device-draft-status"); if (!status) return;
    status.textContent = isDirty("设备配置") ? "未保存" : ""; status.hidden = !status.textContent;
    const adapters = $("device-adapters");
    if (adapters) adapters.hidden = Boolean(editingDevice || !status.hidden || $("device-host").value);
  }
  async function discardDraft(name) {
    const draft = drafts.get(name), baseline = draft.baseline, value = draftValue(draft);
    if (isDirty(name) && !await confirmAction(name + "尚未保存。放弃后无法恢复这次修改。", {
      title: "放弃" + name + "的修改？", acceptLabel: "放弃修改", cancelLabel: "继续编辑",
    })) return false;
    if (draft.baseline !== baseline || draftValue(draft) !== value || !dashboard.hasToken()) return false;
    draft.baseline = null; updateDraftStatus(); return true;
  }
  const endpointFields = ["host", "port", "user", "auth", "password", "keys", "ref", "known-hosts"];
  const deviceOptionFields = ["device-term-type", "device-cols", "device-rows", "device-transfer-timeout", "device-known-hosts", "device-ssh-config-mode", "device-ssh-config-files", "device-passphrase-mode", "device-route", "device-proxy-host", "device-proxy-port", "device-proxy-auth", "device-proxy-user", "device-proxy-password", "device-transfer-mode", "device-helper-log", "device-helper-free", ...["jump", "transfer"].flatMap((prefix) => endpointFields.map((field) => `device-${prefix}-${field}`))];
  watchDraft("设备配置", "devices", ["device-name", "device-group", "device-protocol", "device-host", "device-port", "device-username", "device-auth", "device-password", "device-remember-password", "device-transfer-remember-password", "device-keys", "device-credential", "device-passphrase", "device-encoding", "device-timeout", "device-shell", "device-helper", "device-transfer-host", "device-transfer-user", "device-transfer-port", "device-transfer-ref", "telnet-login-mode", "telnet-user-prompt", "telnet-password-prompt", ...deviceOptionFields], "device-editor-panel");
  watchDraft("前台模板", "sessions", ["profile-name", "profile-label", "profile-enter", "profile-prompt", "profile-exit", "profile-exit-prompt", "profile-timeout"], "profile-form");
  watchDraft("快捷命令", "operations", ["template-name", "template-kind", "template-description", "template-command", "template-cwd", "template-timeout"], "template-form");
  const settingsDraft = globalThis.RmgSettingsDraft.create({
    field: $, latest: () => readAdmin(), active: dashboard.hasToken,
    visible: () => currentView === "settings" && !$("preferences-execution")?.hidden && !document.hidden,
    confirm: confirmAction, label: (key) => configFieldLabel("settings." + key), errorText,
    feedback: value => message("settings-feedback", value),
    error: (value) => { if (value) message("settings-feedback"); message("settings-error", value, Boolean(value)); },
    apply: async (patch, revision) => {
      const result = await adminCall("settings.patch", {patch, expected_revision: revision, dry_run: false});
      refreshAdmin();
      return result;
    },
  });
  const namedStates = {open: "已连接", disconnected: "连接断开", closed: "已关闭", unknown: "结果待确认", ready: "检查通过", missing: "缺少登录信息", failed: "检查失败", succeeded: "已完成", not_checked: "尚未测试", needs_attention: "需要处理", warning: "需要处理", developer_hold: "等待开发者归还", unclaimed: "无人控制", owned: "已取得控制权"};
  const stateLabel = (value) => namedStates[value] || value || "未确认";
  const environmentLabel = (value) => ({unclassified: "终端环境未识别", unknown: "终端环境未识别", shell: "Shell", application: "应用前台", frontend: "应用前台", disconnected: "连接断开"})[value] || value || "默认终端";
  const sessionStateLabel = state => ({pending: "正在连接", closing: "正在关闭", close_failed: "关闭失败"})[state] || stateLabel(state);
  function sessionStatus(record) {
    if (record.unverified) return "正在恢复连接";
    if (record.state === "open" && record.disconnect) return "连接断开";
    return sessionStateLabel(record.state) + (record.state_label && !["unclassified", "unknown"].includes(record.state_label) ? " · " + environmentLabel(record.state_label) : "");
  }
  const sourceLabel = (source) => {
    const label = {agent: "Agent", cli: "本机终端", console: "控制台", unknown: "来源未知"}[source?.kind] || "来源未知";
    if (source?.name) return `${source.name}${source.id ? " · " + source.id.slice(0, 8) : ""}`;
    return source?.id ? `${label} · ${source.id.slice(0, 8)}` : label;
  };
  const disconnectLabel = (record) => {
    const code = record?.disconnect?.code || record?.reason_code || record?.reason;
    return {update_shutdown: "因版本更新关闭", version_update: "因版本更新关闭", local_manager_restarted: "管理器重启后断开",
      terminal_unresponsive: "SSH 连接无响应", remote_closed: "远端关闭连接", user_closed: "已主动关闭",
      timeout: "连接读取超时", transport_timeout: "连接读取超时",
      transport_error: "连接异常", connection_lost: "连接丢失"}[code] || record?.disconnect?.message || record?.reason
      || (["closed", "disconnected"].includes(record?.state) ? "断开原因未记录" : "");
  };
  const timestamp = (value) => value ? new Date(typeof value === "number" ? value * 1000 : value).toLocaleString("zh-CN", {hour12: false}) : "未记录";
  const deviceActivities = window.rmgDeviceActivities?.({dashboard, node, button: actionButton, navigate, timestamp,
    sessionTitle: item => terminalWorkspace?.sessionTitle(item),
    targets: () => admin?.targets || [], selectedTarget: () => deviceByName(selectedDevice)});
  const deviceGroups = window.rmgDeviceGroups?.({field: $, node, state: () => admin,
    saveView: (groups, folded) => dashboard.api("device-groups/view", "POST", {groups, folded}, {}, true,
      globalThis.AbortSignal?.timeout?.(3000)),
    refresh: refreshAdmin, edit: groupId => editDevice(null, false, groupId),
    revealTarget: item => {
      const current = deviceByName(item.name);
      if (!helperIdentityMatches(item, current) || selectedDevice !== item.name) return null;
      deviceGroups.reveal(deviceGroups.member(item.name));
      const row = deviceRows.get(item.name);
      return row?.details?.querySelector?.(".device-group-move") || row?.name;
    },
    active: () => dashboard.hasToken() && currentView === "devices", errorText,
    feedback: value => message("device-feedback", value), deviceResult, mutateGroup});
  const devicePackages = window.rmgDevicePackages?.create({field: $, node, state: () => admin, api: dashboard.api,
    active: () => dashboard.hasToken() && currentView === "devices", refresh: refreshAdmin, identifier, errorText,
    feedback: value => message("device-package-feedback", value),
    download: (value, filename) => {
      const link = node("a");
      link.href = URL.createObjectURL(new Blob([JSON.stringify(value)], {type: "application/json"}));
      link.download = filename; link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    }});

  $("session-activities")?.addEventListener("click", () => {
    if (!sessionRecord) return;
    const item = {name: sessionRecord.target, target_generation: sessionRecord.target_generation};
    deviceActivities?.toggle(item, "", $("session-activities"));
  });

  function updateText(target, value) {
    if (target.textContent === value) return;
    if (window.rmgMotion) window.rmgMotion.text(target, value);
    else target.textContent = value;
  }
  function message(id, value = "", error = false) {
    if (id === "device-feedback" && value && currentView === "devices") dashboard.dismissSuccess?.();
    const target = $(id);
    const changed = target.textContent !== value || target.classList.contains("error-message") !== error;
    if (changed) target.textContent = value;
    target.hidden = !value;
    target.classList.toggle("error-message", error);
    target.setAttribute("role", error ? "alert" : "status");
    if (changed && value) globalThis.window?.rmgMotion?.reveal(target, "status");
  }
  const deviceUndoChecks = new WeakMap();
  function deviceResult(text, action, canUndo) {
    message("device-feedback");
    if (action && canUndo) deviceUndoChecks.set(action,canUndo);
    dashboard.notice(text, "success", action);
  }
  function sessionNotice(value = "", error = false) {
    message("session-feedback", value, error);
    if ($("session-options").open) message("session-options-feedback", value, error);
  }
  function errorText(error) {
    const advice = {config_conflict: "配置已被更新，请刷新后核对本次修改。", target_exists: "设备名称已存在。请换一个名称，或编辑已有设备。", target_in_use: "设备仍有正在执行或结果待核实的工作，请查看列出的项目。历史记录不会阻止删除。", target_binding_changed: "这条记录属于已删除或已更换的旧设备，已阻止向当前同名设备发送操作。", credential_missing: "此密码当前不可用。点击设备上的“更新密码”补填并记住即可。", credential_locked: "已保存的密码需要解锁，无需逐台重新输入。", vault_locked: "请先解锁已保存的密码。", vault_unconfigured: "请先设置一次凭据库密码，然后继续保存。", vault_unavailable: "本机密码保护暂不可用。可稍后重试，或取消“在本机记住密码”仅本次使用。", vault_corrupt: "凭据库无法读取，已保留原文件。请检查本机存储或恢复备份。", invalid_passphrase: "凭据库密码不正确，请重试。", invalid_target: "请检查设备地址、端口和高级配置。", authentication_failed: "设备未接受登录信息。可直接更新密码后重试。", host_key_untrusted: "服务器身份未确认。请核对并保存主机指纹后重试。", session_disconnected: "连接已断开。可以查看历史输出；继续操作需要新建连接。", control_expired: "输入控制权已过期，请重新接管。", developer_control: "会话已被其他页面接管，请先查看当前控制者。"};
    Object.assign(advice, {credential_setup_required: "请先设置一次凭据库密码，然后继续保存。", credential_store_unavailable: "系统密码保护暂不可用，已有密码会保留。首次启用时可改用凭据库密码。", credential_store_corrupt: advice.vault_corrupt, credential_unlock_failed: "凭据库密码不正确，或密钥文件需要恢复。原文件已保留，请核对密码后重试。", invalid_vault_passphrase: "请设置 8–1024 个字符的凭据库密码。", credential_store_permissions: "凭据目录的访问权限需要修复；已有密码已保留。", credential_conflict: "密码库已被其他操作更新，请刷新后重新保存。", credential_storage_failed: "密码暂未保存成功，已有密码已保留。请检查本机存储后重试。"});
    const hostKeyAdvice = {host_key_probe_expired: "指纹已过期，请重新读取并核对。", host_key_conflict: "已信任的公钥记录已变化，请重新读取并核对。",
      host_key_fingerprint_mismatch: "输入的指纹与端点提供的指纹不一致。", host_key_changed: "端点的公钥与原记录不同，请重新核对后明确确认替换。"};
    return advice[error.code] || hostKeyAdvice[error.code] || error.message || String(error);
  }
  async function runButton(button, callback) {
    if (button.disabled || button.getAttribute("aria-busy") === "true") return;
    interactionGeneration += 1;
    // Keep the trigger focusable so native dialogs can restore focus. Only
    // the view knows whether this action is still valid after the request.
    button.setAttribute("aria-busy", "true");
    try { await callback(); }
    catch (error) { dashboard.notice(errorText(error), "bad"); }
    finally { button.removeAttribute("aria-busy"); }
  }
  function showResult(id, title, result) {
    const container = $(id);
    container.replaceChildren(node("h3", title));
    if (typeof result === "string") container.append(node("p", result, "result-message"));
    else {
      if (result.message || result.advice) container.append(node("p", result.message || result.advice, "small"));
      container.append(window.rmgDetailViews.create("技术详情", node("pre", stringify(result))));
    }
  }
  function appendChecks(container, checks) {
    const labels = {tool: "本地程序", skill: "Claude Code Skill", daemon: "本地管理器", connection: "认证与连接", posix_shell: "POSIX Shell", job_dependencies: "持久作业运行条件", helper: "远端 Helper", helper_storage: "Helper 存储", helper_directory: "Helper 目录", directory: "部署目录", sftp: "SSH 文件通道", scp: "旧版 SCP", shell_probe: "Shell 能力探测"};
    const states = {pass: "通过", fail: "失败", warning: "需要处理", not_checked: "未检查"};
    for (const check of checks || []) {
      const row = node("div", null, "diagnostic-row");
      const top = node("div", null, "row-top");
      const label = labels[check.name] || (check.name?.startsWith("saved_credential_") ? "已保存的登录信息" : check.name?.startsWith("credential_") ? "环境变量凭据" : check.name?.startsWith("temporary_credential_") ? "临时凭据" : check.name?.startsWith("key_file_") ? "私钥文件" : check.name);
      top.append(node("strong", label || "检查"), node("span", states[check.state] || stateLabel(check.state), "badge " + (check.state === "pass" ? "good" : check.state === "fail" ? "bad" : "warn")));
      const explanation = explainCheck(check);
      row.append(top, node("p", explanation.message, "small"));
      if (check.diagnostic?.stage) {
        const stages = {dns: "解析地址", tcp: "连接端口", proxy: "代理连接", jump: "跳板连接", host_key: "核对主机身份", authentication: "用户认证", login: "交互登录", login_flow: "交互登录", shell: "确认 Shell", sftp: "建立文件通道"};
        row.append(node("p", "失败阶段 · " + (stages[check.diagnostic.stage] || check.diagnostic.stage), "advice"));
      }
      if (explanation.advice) row.append(node("p", explanation.advice, "small"));
      container.append(row);
    }
  }
  function explainCheck(check) {
    const passed = check.state === "pass";
    const name = check.name || "";
    const descriptions = {
      tool: ["本机工具已就绪。", "本机工具需要检查。"],
      skill: ["Claude Code Skill 已安装，且与当前工具版本一致。", "Skill 版本不匹配或文件已修改，请检查安装。"],
      daemon: ["本机管理器正在运行。", "管理器不可用或版本不匹配，请先检查运行状态。"],
      connection: ["已成功连接设备并完成认证。", "连接未通过，请查看失败阶段。"],
      posix_shell: ["已确认可执行标准 Shell 命令。", check.state === "not_checked" ? "此设备配置为菜单或应用终端，未发送 Shell 探测命令。" : "未确认标准 Shell 可用，请检查设备的终端类型和 Shell 配置。"],
      job_dependencies: ["后台长任务需要的 Linux 环境和命令已就绪。", "后台长任务的运行条件尚未满足。" + (check.missing_tools?.length ? " 缺少命令：" + check.missing_tools.join("、") : " 请检查 Linux /proc 与所需命令。")],
      helper: ["后台任务组件已安装，协议检查通过。", check.message === "Durable-job helper is not installed" ? "需要断线后查询长任务时，在快速访问中打开“后台任务 Helper”安装组件。" : "未确认后台任务组件可用，请查看详情。"],
      helper_storage: ["后台任务日志存储检查通过。", "日志存储检查未通过，请查看详情。"],
      helper_directory: ["后台任务目录可写。", "目录未就绪，安装组件后可再次检查。"],
      directory: ["部署目录存在且可写。", "部署目录不存在或当前账号不可写，请检查路径与权限。"],
      sftp: ["SSH 文件传输通道可用。", check.state === "not_checked" ? "未配置 SSH 文件传输通道。Telnet 设备需要单独配置传包连接。" : "尚未验证 SSH 文件传输通道，请检查目标机的 SFTP 服务或独立传包连接。"],
      scp: ["旧版 SCP 检查通过。", "本次诊断未执行旧版 SCP 传输。"],
      shell_probe: ["远端能力检查通过。", "远端能力检查未完成，请检查 Shell 兼容性与连接稳定性。"],
    };
    if (name.startsWith("temporary_credential_")) return {message: passed ? "当前临时登录信息可用。" : "临时登录信息已失效，点击“更新密码”补填一次并记住。"};
    if (name.startsWith("saved_credential_")) return {message: passed ? "已加密保存的登录信息可用。" : check.locked || check.code === "credential_locked" || check.message === "Credential vault is locked" ? "密码已保存，解锁一次凭据库即可继续。" : "已保存的登录信息暂不可用。请检查凭据库或点击“更新密码”。"};
    if (name.startsWith("credential_")) return {message: passed ? "管理器可读取配置的环境变量凭据。" : "管理器无法读取配置的环境变量。请检查启动环境，或改为直接输入密码。"};
    if (name.startsWith("key_file_")) return {message: passed ? "本机私钥文件存在。实际登录仍需通过连接测试。" : "未找到本机私钥文件，请编辑设备检查文件路径。"};
    const stage = check.diagnostic?.stage;
    const failures = {host_key: "服务器身份尚未验证。请从可信来源核对指纹，再保存服务器身份。", authentication: "设备未接受登录认证。请检查用户名及所选密码、私钥或 SSH Agent。", dns: "设备地址解析失败。请核对主机名、DNS 或改用正确的 IP 地址。", tcp: "网络连接未建立。请检查设备地址、端口、网络路由与服务是否可达。", proxy: "代理连接未完成。请检查代理地址、端口和认证配置。", jump: "跳板连接未完成。请检查跳板配置，并在技术详情核对失败端点。", login: "交互登录未完成。请检查登录提示符与自动输入规则。", login_flow: "交互登录流程未完成。请检查提示符、步骤与跳转规则。"};
    const codeStages = {host_key_untrusted: "host_key", authentication_failed: "authentication", dns_failed: "dns"};
    const failure = !passed && (stage === "host_key" && check.code !== "host_key_untrusted"
      ? "SSH 握手未完成。请检查端口、网络和 SSH 服务。" : failures[codeStages[check.code] || stage]);
    return {message: failure || descriptions[name]?.[passed ? 0 : 1] || check.message || "检查已有记录。", advice: descriptions[name] || failure ? undefined : check.advice};
  }
  function showReport(container, result) {
    const actionable = (result.checks || []).filter((check) => ["fail", "warning"].includes(check.state));
    appendChecks(container, actionable);
    const checks = node("div");
    appendChecks(checks, result.checks);
    const actions = node("div", null, "actions");
    actions.append(window.rmgDetailViews.create(`全部检查（${result.checks?.length || 0} 项）`, checks),
      window.rmgDetailViews.create("原始检查结果", node("pre", stringify(result))));
    container.append(actions);
  }
  dashboard.setDiagnosticRenderer?.({explainCheck, appendChecks});
  const deviceByName = name => admin?.targets?.find(item => item.name === name);
  const deviceTitle = (name, generation) => {
    const device = deviceByName(name);
    return device?.display_name && (!generation || generation === device.target_generation) ? device.display_name : name;
  };
  dashboard.deviceTitle = deviceTitle;
  function publishDeviceNames() {
    const names = new Map(admin.targets.filter(t => t.target_generation)
      .map(t => [t.target_generation, t.display_name === t.name ? "" : t.display_name || ""]));
    document.dispatchEvent(new CustomEvent("rmg:device-names", {detail:names}));
  }
  async function renameDevice(item, value, focus, undo = false, previous = item.display_name || item.name) {
    const params = {name:item.name, display_name:value, expected_display_name:previous,
      expected_target_generation:item.target_generation};
    let saved;
    try {
      saved = await adminCall("target.rename", params);
    } catch (error) {
      if (undo && error.code === "display_name_changed") {
        await refreshAdmin();
        if (currentView === "devices" && selectedDevice === item.name) deviceResult("设备已再次改名，保留最新名称。");
        return;
      }
      if (error.code !== "manager_unreachable") throw error;
      const actual = await adminCall("target.get", {name:item.name});
      if (actual.target_generation !== item.target_generation || (actual.display_name || actual.name) !== value) throw error;
      saved = {...actual, display_name:value};
    }
    if (!dashboard.hasToken() || saved.target_generation !== item.target_generation || saved.name !== item.name) return;
    groupWrites++;
    const current = deviceByName(item.name);
    if (current?.target_generation !== item.target_generation) return;
    current.display_name = saved.display_name;
    publishDeviceNames();
    renderDevices();
    refreshTerminalTargets();
    if (currentView !== "devices" || selectedDevice !== item.name) return;
    if (focus) deviceRows.get(item.name)?.title?.querySelector(".device-rename")?.focus({preventScroll:true});
    deviceResult(undo ? "已撤销改名" : "已改名为 " + saved.display_name,
      undo || saved.changed === false ? null : actionButton("撤销改名", () => renameDevice(saved, previous, true, true), "quiet link"),
      () => {
        const actual = deviceByName(saved.name);
        return actual?.target_generation === saved.target_generation && (actual.display_name || actual.name) === saved.display_name;
      });
  }
  function reviewedDevice(subject) {
    const item = deviceByName(typeof subject === "string" ? subject : subject?.name);
    if (!helperIdentity(item) || subject?.binding_state === "unavailable") return null;
    if (subject && typeof subject === "object" &&
        ("target_generation" in subject || "target_config_fingerprint" in subject) && !helperIdentityMatches(subject,item)) {
      message("device-feedback", "设备配置已变更。请核对当前设备卡后重试。", true);
      return null;
    }
    return item;
  }
  function expectedBinding(item) {
    return helperIdentity(item) ? {expected_target_generation: item.target_generation,
      expected_target_config_fingerprint: item.target_config_fingerprint} : {};
  }
  const inspections = window.rmgInspectionPanels?.({dashboard, node, button: actionButton, identifier,
    identity: helperIdentity, expectedBinding, lookup: deviceByName, visible: () => currentView === "devices" && !document.hidden, showReport});
  async function startInspection(subject) {
    const item = reviewedDevice(subject);
    if (!item || item.authentication?.state === "locked" && !await openVaultDialog("unlock")) return;
    const current = reviewedDevice(item);
    if (current && loginBinding(item) === loginBinding(current)) {
      revealDeviceCard(current);
      selectDevice(current, true);
      await inspections?.start(current);
    }
  }
  function fillSelect(id, values, placeholder) {
    const select = $(id);
    const before = select.value;
    select.replaceChildren();
    if (placeholder !== undefined) {
      const option = node("option", placeholder); option.value = ""; select.append(option);
    }
    for (const item of values) {
      const option = node("option", typeof item === "string" ? item : item.label);
      option.value = typeof item === "string" ? item : item.value;
      select.append(option);
    }
    if ([...select.options].some((item) => item.value === before)) select.value = before;
    select.disabled = !values.length && placeholder === undefined;
  }
  function targetName() {
    const value = $("manage-target").value;
    if (!value) throw new Error("请先添加并保存一台设备。");
    return value;
  }
  // Keep forms mounted when switching categories. This preserves drafts, pending
  // receipts and the original target of a confirmation across size changes.
  const settingsButtons = Array.from(document.querySelectorAll("[data-setting]"));
  const settingsNarrow = window.matchMedia?.("(max-width: 930px)");
  let selectedSetting = "";
  function displaySettings(section, {focus = false, animate = false} = {}) {
    if (!settingsButtons.length) return;
    const previous = selectedSetting;
    const available = settingsButtons.filter(button => !button.hidden);
    const chosen = available.find(button => button.dataset.setting === section) ||
      (settingsNarrow?.matches ? null : available[0]);
    selectedSetting = chosen?.dataset.setting || "";
    const list = $("settings-sections");
    list.hidden = Boolean(settingsNarrow?.matches && chosen);
    $("settings-detail").hidden = !chosen;
    for (const button of settingsButtons) {
      if (button === chosen) button.setAttribute("aria-current", "true");
      else button.removeAttribute("aria-current");
      $("preferences-" + button.dataset.setting).hidden = button !== chosen;
    }
    const panel = chosen ? $("preferences-" + selectedSetting) : list;
    if (animate && previous !== selectedSetting) {
      window.rmgMotion?.reveal(panel, settingsNarrow?.matches ? chosen ? "forward" : "back" : "surface");
    }
    if (focus) {
      const destination = chosen ? panel.querySelector("h2") || panel :
        available.find(button => button.dataset.setting === previous) || available[0];
      if (destination?.tagName === "H2") destination.tabIndex = -1;
      destination?.focus({preventScroll: true});
    }
  }
  for (const button of settingsButtons) {
    if (button.dataset.setting === "agent-cli" && $("agent-cli").hidden) button.hidden = true;
    button.addEventListener("click", () => navigate("settings", {section: button.dataset.setting}));
  }
  function leaveSetting() {
    if (window.history?.state?.fromSettingsList) window.history.back();
    else navigate("settings", {section: "", historyMode: "replace"});
  }
  $("settings-back")?.addEventListener("click", leaveSetting);
  $("settings-detail")?.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.repeat || event.defaultPrevented || event.isComposing ||
        !settingsNarrow?.matches || event.target.closest("dialog[open]")) return;
    event.preventDefault();
    leaveSetting();
  });
  settingsNarrow?.addEventListener?.("change", () => {
    if (currentView !== "settings") return;
    const active = document.activeElement;
    const retain = $("settings-detail").contains(active) && active !== $("settings-back");
    const section = new URL(window.location.href).searchParams.get("section");
    displaySettings(section || (retain ? selectedSetting : ""), {focus: active === $("settings-back")});
    if (active.closest?.("[hidden]")) $("page-heading").focus({preventScroll: true});
  });

  async function navigate(view, {pane = "", section = "", testing = null, historyMode = "push", focusHeading = true} = {}) {
    const legacyFiles = view === "files";
    if (legacyFiles) { view = "tasks"; pane = "activity"; }
    if (view === "overview") {
      if (!admin && !overviewAvailable && dashboard.hasToken()) {
        const navigation = navigationGeneration, address = window.location?.href;
        await refreshAdmin();
        if (navigation !== navigationGeneration || address !== window.location?.href) return false;
      }
      const targets = admin?.targets ?? (overviewAvailable ? overview?.targets : null);
      const empty = targets?.length === 0;
      view = empty ? "devices" : "tasks";
      pane = empty ? "" : "pending";
    }
    if (view === "testing") { view = "tasks"; pane = "tests"; }
    if (!viewNames.has(view)) return false;
    const testTab = pane === "tests" ? testTabs.get(view) : null;
    if (!testTab && (view !== "tasks" || !["activity", "pending"].includes(pane))) pane = "";
    const activePage = testTab ? "testing" : view;
    const testContext = testTab ? Object.freeze({tab: testTab,
      target: typeof testing?.target === "string" ? testing.target : "",
      id: testTab === "run" && typeof testing?.id === "string" ? testing.id : "",
    }) : null;
    navigationGeneration += 1;
    const withinSettings = activePage === "settings" && currentView === "settings";
    const fromSettingsList = Boolean(withinSettings && !selectedSetting && section);
    const changed = activePage !== currentView || pane !== currentPane || testContext?.tab !== currentTesting?.tab;
    if (withinSettings && selectedSetting !== section) viewRevision += 1;
    if (changed) document.dispatchEvent(new CustomEvent("rmg:before-view-change", {detail: {view: currentView, pane: currentPane}}));
    if (activePage !== "devices") {
      activeDeviceTools?.close();
      setDeviceManagement(false);
    }
    if (currentView === "sessions" && activePage !== "sessions") stopObservation();
    currentView = activePage; currentPane = pane; currentTesting = testContext;
    if (changed) viewRevision += 1;
    if (changed && activeSession) {
      renderSession();
      if (activePage === "sessions") { pollSession(); directTerminal?.scheduleFit(); }
    }
    for (const page of document.querySelectorAll("[data-page]")) page.hidden = page.dataset.page !== activePage;
    for (const tab of document.querySelectorAll("[data-view]")) {
      if (tab.dataset.view === view) tab.setAttribute("aria-current", "page");
      else tab.removeAttribute("aria-current");
    }
    const back = $("test-parent-view");
    if (back && testTab) {
      // The active record switcher already offers a direct route back.
      // A device-specific test still needs its return to that device.
      back.hidden = view === "tasks";
      back.dataset.goView = view;
      back.dataset.pane = view === "tasks" ? "activity" : "";
      back.textContent = "返回" + headings[view];
    }
    $("page-heading").textContent = headings[view];
    if (changed) {
      if (focusHeading && pane !== "pending") $("page-heading").focus({preventScroll: true});
      globalThis.window?.rmgMotion?.reveal($("page-heading"), "status");
      // Align the workspace, not its heading: long pages otherwise scroll the
      // non-sticky desktop topbar partly out of view.
      window.scrollTo({top: 0, left: 0, behavior: "instant"});
      const stage = $("workspace-stage");
      if (stage) stage.scrollTop = 0;
    }
    if (["devices", "settings", "sessions", "operations"].includes(activePage)) refreshAdmin();
    if (activePage === "sessions") refreshSessionList();
    if (activePage === "devices") inspections?.poll();
    if (window.location && typeof window.history?.pushState === "function" && typeof window.history?.replaceState === "function") {
      const url = new URL(window.location.href); url.searchParams.set("view", view);
      if (pane) url.searchParams.set("pane", pane);
      else url.searchParams.delete("pane");
      for (const [key, value] of [["test", testContext?.id], ["target", testContext?.target]]) {
        if (value) url.searchParams.set(key, value);
        else url.searchParams.delete(key);
      }
      if (view === "settings" && section) url.searchParams.set("section", section);
      else url.searchParams.delete("section");
      if (historyMode === "replace") {
        window.history.replaceState({view, pane, fromSettingsList: Boolean(section && window.history.state?.fromSettingsList)}, "", url);
      } else if (url.href !== window.location.href) window.history.pushState({view, pane, fromSettingsList}, "", url);
    }
    if (activePage === "settings") {
      if (withinSettings) {
        window.scrollTo({top: 0, left: 0, behavior: "instant"});
        $("workspace-stage").scrollTop = 0;
      }
      displaySettings(section, {focus: withinSettings || Boolean(section), animate: withinSettings});
    }
    document.dispatchEvent(new CustomEvent("rmg:view-changed", {detail: {view: activePage, pane, parentView: view,
      section: activePage === "settings" ? selectedSetting : "", testing: testContext, changed}}));
    if (focusHeading && pane === "pending") ($("workspace-pending-heading") || $("page-heading")).focus({preventScroll: true});
    if (view === "settings" && selectedSetting === "agent-integrations") refreshAgentIntegrations();
    if (legacyFiles) deviceActivities?.open(null, "transfer", $("task-activities"), "");
    return true;
  }
  function navigateLocation(options) {
    const query = new URL(window.location.href).searchParams;
    const view = query.get("view");
    const known = viewNames.has(view) || ["files", "overview", "testing"].includes(view);
    return navigate(known ? view : "sessions", {...options, section: query.get("section") || "", pane: query.get("pane") || "",
      testing: {id: query.get("test"), target: query.get("target")}});
  }
  function openTesting(detail) {
    const view = testParents.get(detail?.tab);
    if (view) return navigate(view, {pane: "tests", testing: detail});
  }
  async function openTestRecord(id) {
    if (!await openTesting({tab: "run", id})) return;
    document.dispatchEvent(new CustomEvent("rmg:select-test", {detail: {id}}));
  }
  for (const tab of document.querySelectorAll("[data-view]")) tab.addEventListener("click", () => navigate(tab.dataset.view, {pane: tab.dataset.pane}));
  for (const entry of document.querySelectorAll("[data-go-view]")) entry.addEventListener("click", () => navigate(entry.dataset.goView, {pane: entry.dataset.pane}));
  for (const entry of document.querySelectorAll("[data-open-testing]")) entry.addEventListener("click", () => openTesting({tab: entry.dataset.openTesting}));
  for (const entry of document.querySelectorAll("[data-add-device]")) entry.addEventListener("click", async () => {
    if (entry.disabled) return;
    closeTerminalPicker();
    if (!await navigate("devices")) return;
    const generation = navigationGeneration, opener = document.activeElement;
    if (!await refreshAdmin() || generation !== navigationGeneration || document.activeElement !== opener) return;
    await editDevice(null, false, "", entry.hasAttribute("data-manual"));
  });
  document.addEventListener("rmg:navigate", (event) => {
    const request = event.detail;
    return typeof request === "string" ? navigate(request) : navigate(request?.view, {pane: request?.pane});
  });
  document.addEventListener("rmg:open-testing", (event) => openTesting(event.detail));
  document.addEventListener("rmg:open-pending", () => navigate("tasks", {pane: "pending"}));
  document.addEventListener("rmg:edit-target", async (event) => {
    const selected = deviceByName(event.detail);
    if (selected && !helperIdentity(selected)) return;
    if (!await navigate("devices") || !await refreshAdmin()) return;
    const item = reviewedDevice(selected || event.detail);
    if (item || event.detail === null) editDevice(item);
  });
  document.addEventListener("rmg:overview", (event) => {
    overview = event.detail;
    if (!overviewAvailable && passwordTarget?.pending) void saveDevicePassword();
    overviewAvailable = true;
    if (admin) {
      renderDevices();
      if ($("session-opening").open) renderTerminalDevices();
      const current = new Map((overview.targets || []).map(target => [target.name, target]));
      const changed = currentView === "devices" && (current.size !== admin.targets.length || admin.targets.some(item => {
        const target = current.get(item.name);
        return !target || (helperIdentity(target) && !helperIdentityMatches(item, target));
      }));
      // Confirm a difference against the current snapshot. A slow overview
      // may still carry the name from just before our own rename or undo.
      const renamed = admin.targets.some(item => {
        const latest = current.get(item.name);
        return item.target_generation && item.target_generation === latest?.target_generation &&
          (item.display_name || item.name) !== (latest.display_name || latest.name);
      });
      const editingName = renamed && deviceRows.get(selectedDevice)?.title?.querySelector("input");
      if (changed || (renamed && !editingName)) void refreshAdmin();
    }
  });
  document.addEventListener("rmg:overview-unavailable", () => {
    overviewAvailable = false;
    if (admin) {
      renderDevices();
      if ($("session-opening").open) renderTerminalDevices();
    }
  });
  document.addEventListener("rmg:test-target", async (event) => {
    if (!await navigate("devices")) return;
    const navigation = navigationGeneration;
    if (await refreshAdmin() && navigation === navigationGeneration) await testDevice(event.detail);
  });
  document.addEventListener("rmg:inspect-target", async (event) => { if (!await navigate("devices")) return; await refreshAdmin(); await startInspection(event.detail); });
  document.addEventListener("rmg:terminal-target", (event) => prepareTerminal(event.detail));
  document.addEventListener("rmg:file-channel", async (event) => {
    const {target, code, route, resume, probe, target_generation, target_config_fingerprint} = event.detail || {};
    if (!target) return;
    const trust = ["host_key_untrusted", "host_key_changed", "host_key_mismatch"].includes(code);
    const login = ["vault_locked", "credential_locked","authentication_failed","credential_missing","login_required"].includes(code);
    if (!trust && !login && !await navigate("devices")) return;
    const navigation = navigationGeneration;
    if (!await refreshAdmin() || navigation !== navigationGeneration) return;
    const item = reviewedDevice({name: target, target_generation, target_config_fingerprint});
    if (!item) return;
    const done = latest => {
      if (navigation === navigationGeneration && dashboard.hasToken()) resume?.({...latest,revision:admin.revision});
    };
    if (login && resume && await repairLogin(item, "file", code, route, done)) return;
    if (code === "action_denied") return editDevice(item);
    if (event.detail.missingKey && !["jump","transfer.jump"].includes(route) &&
        !item.config.transfer?.client_keys?.length && item.config.client_keys?.length && item.config.protocol !== "telnet") {
      if (await editDevice(item)) $($("device-keys").disabled ? "device-auth" : "device-keys").focus();
      return;
    }
    if (code === "unsupported" || code === "transfer_endpoint_required") {
      if (!await editDevice(item)) return;
      openDeviceAdvanced("device-transfer-options");
      $(item.config.transfer ? "device-transfer-host" : "device-transfer-mode").focus();
      return;
    }
    if (trust) return beginHostKeyReview(item,"file",probe?.route || route, resume ? done : null,probe);
    await repairConnection(item, {
      state: "auth_required", channel: "file", channels: {file: {error: {route}}},
    });
  });
  document.addEventListener("rmg:select-session", async (event) => {
    const id = event.detail?.id;
    if (!id) return;
    const entering = navigate("sessions"), navigation = navigationGeneration;
    if (!await entering || navigation !== navigationGeneration) return;
    await selectLinkedSession(id);
  });
  document.addEventListener("rmg:manage-profiles", async () => {
    if (!await navigate("sessions")) return;
    await refreshAdmin();
    window.rmgDetailViews.setOpen($("session-profiles"), true);
    $("add-profile").focus();
  });
  window.addEventListener("popstate", async () => {
    await navigateLocation({historyMode: "replace"});
  });
  const hasDrafts = () => settingsDraft.isDirty() || [...drafts.keys()].some(isDirty);
  document.addEventListener("rmg:check-console-lock", (event) => { event.detail.dirty ||= hasDrafts(); });
  window.addEventListener("beforeunload", (event) => {
    if (!dashboard.isLocking?.() && hasDrafts()) { event.preventDefault(); event.returnValue = ""; }
  });

  async function adminCall(action, params = {}) {
    return dashboard.api("admin/" + action, "POST", params);
  }
  const readAdmin = () => (dashboard.readState || dashboard.api)("admin");
  async function mutateGroup(action, params) {
    const result = await adminCall("device_group." + action, params);
    if (dashboard.hasToken() && admin && result.revision >= (admin.device_groups?.revision ?? 0)) {
      groupWrites += 1;
      admin.device_groups = {revision: result.revision, groups: result.groups, members: result.members};
      renderDevices();
    }
    return result;
  }
  async function refreshAdmin() {
    if (!dashboard.hasToken()) return;
    if (adminRefresh) return adminRefresh;
    adminRefresh = (async () => { try {
      let fresh, writesBeforeRead;
      do {
        writesBeforeRead = groupWrites;
        fresh = await readAdmin();
      } while (writesBeforeRead !== groupWrites);
      admin = fresh;
      publishDeviceNames();
      renderDevices(); renderProfiles(); renderTemplates(); renderCredentials(); renderVault(); renderDiagnostics();
      refreshTerminalTargets();
      updateDeviceContext();
      if (!settingsDraft.isDirty() && document.activeElement !== $("settings-log-limit") && document.activeElement !== $("settings-timeout")) {
        settingsDraft.load(admin.settings);
      }
      return true;
    } catch (error) { dashboard.notice(errorText(error), "bad"); return false; }
    finally { adminRefresh = null; }
    })();
    return adminRefresh;
  }

  function deviceCanRunTest(item) {
    return deviceByName(item.name)?.has_runnable_tests === true;
  }

  const agentHosts = {"claude-code": "Claude Code", codex: "Codex", opencode: "OpenCode", hermes: "Hermes"};
  const agentStates = {not_connected: "未接入", configured: "Skill 已安装 · 待客户端验证", needs_attention: "需要处理"};
  const agentIssues = {
    local_files_changed: "接入文件有本地修改，请核对文件后刷新状态。",
    another_binding: "此 Agent 已绑定其他管理器，请在原管理器中取消接入后重试。",
    launcher_changed: "启动命令已变更，请修复接入。",
    refresh_available: "有新版接入指引可用。",
  };
  const agentRows = new Map();
  let agentIntegrations = null, agentBusy = false, agentNeedsRefresh = false, agentReadGeneration = 0;

  function agentLabel(agent) {
    return agent?.label || agentHosts[agent?.id] || "自定义目录";
  }

  function sharedAgentLabels(agent) {
    return (agent?.shared_with || []).filter(id => id !== agent.id).map(id =>
      agentLabel(agentIntegrations.agents.find(item => item.id === id) || {id}));
  }

  function createAgentRow(host) {
    const row = node("li", null, "agent-integration-row");
    row.dataset.agentHost = host;
    const info = node("div", null, "agent-integration-info");
    const title = node("h3");
    const status = node("p", null, "small agent-integration-state");
    const location = node("p", null, "small");
    const detail = node("p", null, "small");
    const actions = node("div", null, "actions");
    const connect = node("button", "接入");
    const disconnect = node("button", "取消接入", "quiet");
    connect.type = disconnect.type = "button";
    connect.disabled = disconnect.disabled = true;
    connect.dataset.agentAction = "connect";
    disconnect.dataset.agentAction = "disconnect";
    connect.addEventListener("click", () => changeAgentIntegration(host, "connect", connect));
    disconnect.addEventListener("click", () => changeAgentIntegration(host, "disconnect", disconnect));
    info.append(title, status, location, detail);
    actions.append(connect, disconnect);
    row.append(info, actions);
    $("agent-integrations-list").append(row);
    const controls = {row, title, status, location, detail, connect, disconnect, current: null};
    agentRows.set(host, controls);
    return controls;
  }

  function renderAgentIntegrations() {
    const available = Boolean(agentIntegrations);
    const agents = (agentIntegrations?.agents || []).filter(agent => !agent.location_id || agent.location_id === agent.id);
    const canApply = available && !agentBusy && !agentNeedsRefresh && dashboard.hasToken();
    $("agent-integrations-context").hidden = !available;
    $("agent-integrations-list").hidden = !agents.length;
    $("agent-integrations-other").hidden = !available;
    $("agent-integrations-refresh").disabled = agentBusy || !dashboard.hasToken();
    $("agent-custom-open").disabled = $("agent-custom-review").disabled = !canApply;
    $("agent-custom-dir").disabled = agentBusy;
    $("agent-integrations-environment").textContent = agentIntegrations?.environment || "未知";
    $("agent-integrations-home").textContent = agentIntegrations?.home || "未知";
    $("agent-copy-guide").disabled = !agentIntegrations?.instructions;
    $("agent-copy-mcp").disabled = !agentIntegrations?.mcp_config;
    $("agent-copy-compact").disabled = !agentIntegrations?.compact_mcp_config;
    $("agent-integrations-verify").hidden = !agents.some(agent => agent.state === "configured");
    const agentIds = new Set(agents.map(agent => agent.id));
    for (const [host, row] of agentRows) {
      if (agentIds.has(host)) continue;
      row.row.remove();
      agentRows.delete(host);
    }
    for (const agent of agents) {
      const host = agent.id;
      const row = agentRows.get(host) || createAgentRow(host);
      row.current = agent;
      const label = agent.location_label || agentLabel(agent);
      const shared = sharedAgentLabels(agent);
      const configured = agent.state === "configured";
      const repair = configured || agent.state === "needs_attention";
      const merged = shared.length && label !== agentLabel(agent);
      row.title.textContent = label;
      row.status.dataset.state = agent.state;
      updateText(row.status, [agentStates[agent.state] || "状态待确认", agent.version].filter(Boolean).join(" · "));
      row.location.textContent = agent.skill_dir ? "Skill 目录 " + agent.skill_dir : "";
      row.location.hidden = !row.location.textContent || (!repair && agent.kind !== "custom");
      row.detail.textContent = agent.detail || agentIssues[agent.reason] || "";
      if (agent.reason === "another_binding" && agent.bound_home) row.detail.textContent += " 原目录 " + agent.bound_home;
      if (shared.length && !merged) row.detail.textContent += (row.detail.textContent ? " " : "") + "与 " + shared.join("、") + " 共用 Skill。";
      if (agent.detected === false && !repair && !row.detail.textContent) row.detail.textContent = "未检测到客户端。";
      row.detail.hidden = !row.detail.textContent;
      row.connect.textContent = repair ? "修复接入" : "接入";
      row.connect.setAttribute("aria-label", repair ? "修复 " + label + " 接入" : "接入 " + label);
      row.disconnect.textContent = shared.length ? "取消共用接入" : "取消接入";
      row.disconnect.setAttribute("aria-label", "取消 " + [agentLabel(agent), ...shared].join("、") + " 接入");
      row.connect.classList.toggle("quiet", repair);
      row.connect.hidden = agent.manageable === false || configured;
      row.connect.disabled = !canApply || !Object.hasOwn(agentStates, agent.state);
      row.disconnect.hidden = agent.manageable === false || agent.can_disconnect === false ||
        !(configured || (repair && agent.manageable === true));
      row.disconnect.disabled = !canApply;
    }
  }
  function checkedAgentIntegrations(value) {
    if (!Array.isArray(value?.agents)) throw new Error("未收到有效的 Agent 接入状态，请刷新重试。");
    return value;
  }
  async function refreshAgentIntegrations() {
    if (!dashboard.hasToken() || agentBusy) return;
    const refresh = $("agent-integrations-refresh");
    const restoreFocus = document.activeElement === refresh;
    const revision = viewRevision;
    const generation = ++agentReadGeneration;
    agentBusy = true;
    if (!agentIntegrations) message("agent-integrations-feedback", "正在读取接入状态…");
    renderAgentIntegrations();
    try {
      const value = await dashboard.api("agent-integrations");
      if (generation !== agentReadGeneration || !dashboard.hasToken()) return;
      agentIntegrations = checkedAgentIntegrations(value);
      agentNeedsRefresh = false;
      message("agent-integrations-feedback");
    } catch (error) {
      if (generation === agentReadGeneration && dashboard.hasToken())
        message("agent-integrations-feedback", errorText(error), true);
    } finally {
      if (generation === agentReadGeneration) {
        agentBusy = false;
        renderAgentIntegrations();
        if (restoreFocus && document.activeElement === document.body && currentView === "settings" && revision === viewRevision) {
          refresh.focus({preventScroll: true});
        }
      }
    }
  }
  function showAgentCustomForm(open) {
    const view = $("agent-custom-view"), trigger = $("agent-custom-open");
    window.rmgDetailViews.setOpen(view, open, {trigger});
    if (open) $("agent-custom-dir").focus();
  }
  function clearAgentCustomForm() {
    $("agent-custom-dir").value = "";
    message("agent-custom-feedback");
  }

  async function changeAgentIntegration(host, action, button, newDirectory) {
    const row = agentRows.get(host), agent = row?.current;
    if ((!agent && !newDirectory) || agentBusy || button.disabled || button.hidden || !dashboard.hasToken()) return;
    const revision = viewRevision, generation = ++agentReadGeneration;
    const label = agentLabel(agent);
    const params = {host};
    let submitted = false, added = false;
    agentBusy = true;
    const active = () => generation === agentReadGeneration && dashboard.hasToken();
    const onSettings = () => active() && currentView === "settings" && revision === viewRevision;
    const customOpen = () => window.rmgDetailViews.isOpen($("agent-custom-view"));
    const feedback = () => newDirectory && customOpen() ? "agent-custom-feedback" : "agent-integrations-feedback";
    renderAgentIntegrations();
    try {
      if (newDirectory) {
        message(feedback(), "正在检查 Skill 目录…");
        const preview = await dashboard.api("agent-integrations/preview", "POST", {host, skill_dir: newDirectory});
        if (!onSettings() || !customOpen()) return;
        if (!preview?.skills_dir || !preview?.skill_file) throw new Error("未收到安装路径，请刷新状态后重试。");
        message(feedback());
        if (!await confirmAction("将安装到 " + preview.skill_file + "。", {
          title: "安装 remote-mng Skill", acceptLabel: "安装 Skill",
        })) return;
        params.skill_dir = preview.skills_dir;
      }
      if (action === "disconnect") {
        const affected = [label, ...sharedAgentLabels(agent)];
        let detail = "将移除由 remote-mng 管理的接入文件。之后可以重新接入。";
        if (affected.length > 1) detail += " 此 Skill 由 " + affected.join("、") + " 共用，取消接入会同时影响这些客户端。";
        if (agent.skill_dir) detail += " 文件目录 " + agent.skill_dir + "。";
        if (!await confirmAction(detail, {
          title: "取消 " + affected.join("、") + " 接入？",
          acceptLabel: affected.length > 1 ? "取消共用接入" : "取消接入", cancelLabel: "保留接入",
        })) return;
      }
      if (!onSettings() || newDirectory && !customOpen()) return;
      message(feedback(), action === "disconnect" ? "正在取消接入…" : "正在配置接入…");
      submitted = true;
      try {
        const value = await dashboard.api("agent-integrations/" + action, "POST", params);
        if (!active()) return;
        agentIntegrations = checkedAgentIntegrations(value);
      } catch (error) {
        if (!active()) return;
        // The write may have completed. Inspect the selected location once, never send a second write.
        const value = checkedAgentIntegrations(await dashboard.api("agent-integrations"));
        if (!active()) return;
        agentIntegrations = value;
        const current = value.agents.find(item => newDirectory
          ? item.kind === "custom" && item.skills_dir === params.skill_dir : item.id === host);
        const same = current && (newDirectory || current.skill_dir === agent.skill_dir);
        const reached = action === "connect"
          ? same && current.state === "configured" && current.manageable
          : (same && current.state === "not_connected") || (!current && agent.kind === "custom");
        if (!reached || error.code === "agent_binding_conflict") throw error;
      }
      const updated = agentIntegrations.agents.find(item => newDirectory
        ? item.kind === "custom" && item.skills_dir === params.skill_dir : item.id === host);
      added = Boolean(newDirectory && updated?.state === "configured");
      if (added) showAgentCustomForm(false);
      message("agent-integrations-feedback", action === "disconnect" ? "已移除所选 Skill。" :
        updated?.state === "configured" ? label + "的 Skill 已安装。" : "请核对更新后的接入状态。");
    } catch (error) {
      if (active()) {
        agentNeedsRefresh = submitted;
        let detail = errorText(error);
        if (submitted) detail = error.code === "agent_binding_conflict"
          ? "接入状态已变化，请刷新状态后核对。"
          : "未能确认接入变更结果，请刷新状态。 " + detail;
        message(feedback(), detail, true);
      }
    } finally {
      if (generation === agentReadGeneration) {
        agentBusy = false;
        renderAgentIntegrations();
        if (onSettings() && (document.activeElement === document.body || document.activeElement === button)) {
          const next = agentNeedsRefresh ? $("agent-integrations-refresh") :
            added || (row && !agentRows.has(host)) ? $("agent-custom-open") :
            button.hidden ? (row?.connect.hidden ? row?.disconnect : row?.connect) : button;
          next?.focus({preventScroll: true});
        }
      }
    }
  }
  async function copyAgentSetup(field, label) {
    const value = agentIntegrations?.[field];
    if (!value || !dashboard.hasToken()) return;
    const text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
    const revision = viewRevision, generation = agentReadGeneration;
    const active = () => currentView === "settings" && revision === viewRevision &&
      generation === agentReadGeneration && dashboard.hasToken();
    try {
      await navigator.clipboard.writeText(text);
      if (!active()) return;
      $("agent-copy-fallback").hidden = true;
      $("agent-copy-text").value = "";
      message("agent-copy-feedback", "已复制" + label + "。");
    } catch {
      if (!active()) return;
      $("agent-copy-label").textContent = "手动复制" + label;
      $("agent-copy-text").value = text;
      $("agent-copy-fallback").hidden = false;
      $("agent-copy-text").focus();
      $("agent-copy-text").select();
      message("agent-copy-feedback", "已选中内容，可手动复制。");
    }
  }
  $("agent-integrations-refresh").addEventListener("click", refreshAgentIntegrations);
  $("agent-custom-open").addEventListener("click", () => showAgentCustomForm(true));
  $("agent-custom-view").addEventListener("rmg:detail-close", clearAgentCustomForm);
  $("agent-custom-form").addEventListener("submit", event => {
    event.preventDefault();
    const directory = $("agent-custom-dir").value.trim();
    if (directory) return changeAgentIntegration("custom", "connect", $("agent-custom-review"), directory);
    $("agent-custom-dir").focus();
  });
  $("agent-copy-guide").addEventListener("click", () => copyAgentSetup("instructions", "接入指引"));
  $("agent-copy-mcp").addEventListener("click", () => copyAgentSetup("mcp_config", "本机 MCP 配置"));
  $("agent-copy-compact").addEventListener("click", () => copyAgentSetup("compact_mcp_config", "日常 MCP 配置"));
  document.addEventListener("rmg:console-lock", () => {
    agentReadGeneration += 1;
    agentBusy = false;
    agentNeedsRefresh = false;
    agentIntegrations = null;
    showAgentCustomForm(false);
    clearAgentCustomForm();
    $("agent-copy-text").value = "";
    $("agent-copy-fallback").hidden = true;
    window.rmgDetailViews.setOpen($("agent-integrations-other"), false);
    message("agent-integrations-feedback");
    message("agent-copy-feedback");
    renderAgentIntegrations();
  });

  async function previewChange(action, params, title, onApplied, applyLabel, validatePreview) {
    const generation = ++changeGeneration;
    const view = currentView, navigation = navigationGeneration, interaction = interactionGeneration;
    const opener = $("change-dialog").open ? pendingChange?.opener : document.activeElement;
    const isCurrent = () => view === currentView && navigation === navigationGeneration && interaction === interactionGeneration && dashboard.hasToken();
    if (action === "target.delete") {
      if (await refreshAdmin() === false || generation !== changeGeneration || !isCurrent() || (validatePreview && !validatePreview())) return;
      params = {...params, expected_revision: admin.revision};
    }
    let preview;
    try {
      preview = await adminCall(action, {...params, dry_run: true});
    } catch (error) {
      // A different device may have been saved while this form was open.
      // Rebase only a creation whose name is still unused. Never repeat a write.
      if (action !== "target.save" || params.mode !== "create" || error.code !== "config_conflict") throw error;
      const fresh = await readAdmin();
      if (!isCurrent() || generation !== changeGeneration) return;
      if (!fresh.revision || fresh.targets.some(item => item.name === params.name)) throw error;
      params = {...params, expected_revision:fresh.revision};
      preview = await adminCall(action, {...params, dry_run:true});
    }
    if (generation !== changeGeneration || !isCurrent() || (validatePreview && !validatePreview())) return;
    const revision = preview.revision || params.expected_revision;
    const applyParams = {...params, expected_revision: revision, dry_run: false};
    if (action === "target.save" && preview.config?.port) {
      // A change to a local SSH file must not redirect a reviewed port.
      applyParams.config = {...params.config, port: preview.config.port};
    }
    if (action === "target.delete") {
      if (preview.plan_id) applyParams.plan_id = preview.plan_id;
      if (preview.closeable_sessions?.length) applyParams.close_sessions = true;
    }
    const change = {action, params: applyParams, onApplied, isCurrent, validatePreview, opener};
    const ordinaryDevice = action === "target.save" && (params.mode === "create"
      || preview.changed_channels?.length === 0);
    if ((ordinaryDevice || action === "profile.create" || action === "hostkey.trust") && !preview.blockers?.length) {
      if (ordinaryDevice) $("device-save").textContent = "正在保存…";
      return applyChange(change, generation, false);
    }
    pendingChange = change;
    $("change-title").textContent = title;
    const saveDescription = "仅保存配置，暂不连接设备。";
    $("change-description").textContent = action === "target.delete" ? "永久删除本机设备配置和对应暂存，无法撤销。保留历史记录和远端业务文件。" : action === "template.run" ? "确认后执行以下命令，进度见任务列表。" : action === "target.save" ? saveDescription : "";
    $("change-description").hidden = !$("change-description").textContent;
    $("change-preview").textContent = stringify(preview);
    renderChangeSummary(action, params, preview);
    message("change-error");
    const blocked = Boolean(preview.blockers?.length) || (action === "target.delete" &&
      (preview.can_delete !== true || !preview.plan_id || (preview.name !== undefined && params.name !== preview.name)));
    $("change-apply").disabled = blocked;
    if (action === "target.delete" && !blocked && preview.unknown_records?.length) {
      const label = node("label", null, "check"), acknowledge = node("input");
      acknowledge.type = "checkbox";
      change.acknowledge = acknowledge;
      $("change-apply").disabled = true;
      acknowledge.addEventListener("change", () => {
        if (change === pendingChange && !acknowledge.disabled) $("change-apply").disabled = !acknowledge.checked;
      });
      label.append(acknowledge, node("span", "我已核对以上未决记录，了解远端程序可能继续运行"));
      $("change-summary").append(label);
    }
    $("change-apply").textContent = action === "target.delete" && preview.closeable_sessions?.length ? `关闭 ${preview.closeable_sessions.length} 个终端并删除` : applyLabel || (action === "template.run" ? "执行命令" : action.endsWith(".delete") ? "确认删除" : "确认保存");
    if (!$("change-dialog").open) $("change-dialog").showModal();
  }
  function renderChangeSummary(action, params, preview) {
    const summary = $("change-summary"); if (!summary) return;
    summary.replaceChildren();
    if (action === "target.delete") {
      summary.append(node("p", "设备：" + params.name));
      const counts = preview.history_counts || {};
      const total = Object.values(counts).filter((value) => typeof value === "number").reduce((sum, value) => sum + value, 0);
      summary.append(node("p", total ? `保留 ${total} 条本地历史记录。历史结果仍可查看，旧记录不会向以后同名的新设备发送操作。` : "已有历史结果会保留，删除不会清理设备上的安装包或日志。", "small"));
      if (preview.closeable_sessions?.length) {
        summary.append(node("p", `将关闭 ${preview.closeable_sessions.length} 个终端，前台程序可能随连接结束。`, "advice"));
        const list = node("ul");
        for (const session of preview.closeable_sessions) list.append(node("li", session.id, "monospace"));
        summary.append(list);
      }
      const cleanup = preview.cleanup_preview;
      if (cleanup) {
        const files = cleanup.files || {};
        summary.append(node("p", `将关闭 ${(cleanup.connections || preview.closeable_sessions || []).length} 个本地连接，并清理 ${files.eligible_count || 0} 个此设备专属的临时文件（${((files.eligible_bytes || 0) / 1024).toFixed(1)} KiB）。`, "advice"));
        const retained = node("ul");
        for (const item of cleanup.retained || []) if (item.message) retained.append(node("li", item.message));
        for (const item of files.retained || []) if (item.message) retained.append(node("li", item.message));
        if (retained.children.length) summary.append(node("p", "以下内容保留，避免丢失结果或影响其他设备：", "small"), retained);
        if (cleanup.retained?.some((item) => item.kind === "remote_services")) summary.append(node("p", "Helper 按需运行，并非常驻连接服务；删除设备不卸载其共享文件，也不终止独立业务进程。", "small"));
      }
      if (preview.unknown_records?.length) {
        summary.append(node("p", `有 ${preview.unknown_records.length} 条普通操作的远端结果未确认。确认删除仅移除本地设备配置，保留这些未知记录，不会停止远端程序。`, "advice"));
        for (const record of preview.unknown_records) {
          const row = node("div", null, "delete-blocker");
          row.append(node("strong", record.title || "结果未确认的操作"), node("p", "记录编号：" + record.id, "small monospace"), actionButton("查看相关记录", () => openDeleteBlocker(record, params.name)));
          summary.append(row);
        }
      }
      const effects = preview.testing_effects;
      if (effects) {
        const list = node("ul");
        if (effects.device_binding) list.append(node("li", "移除此设备的测试绑定"));
        for (const item of effects.definitions || []) list.append(node("li", item.action === "remove_definition" ? `永久删除仅用于此设备的测试定义：${item.name}` : `测试 ${item.name} 将保留其他设备，移除当前设备的关联`));
        if (list.children.length) summary.append(node("p", "同时处理以下本地配置：", "small"), list);
      }
      for (const blocker of preview.blockers || []) {
        const row = node("div", null, "delete-blocker");
        const labels = {remote_operation: "设备操作正在进行", opening_session: "终端正在连接", session: "终端仍在使用", task: "任务仍在进行", operation: "操作仍在进行或结果未确认", job_reference: "远端作业仍在运行或结果未确认", test: "交互测试仍在运行或占用设备", test_run: "交互测试仍在运行或占用设备"};
        row.append(node("strong", blocker.title || labels[blocker.kind] || "这项工作需要先处理"), node("p", blocker.message && /[\u4e00-\u9fff]/.test(blocker.message) ? blocker.message : `状态：${stateLabel(blocker.state)}。先查看结果或结束相关工作，再回到这里删除。`));
        if (blocker.id) row.append(node("p", "记录编号：" + blocker.id, "small monospace"));
        if (blocker.kind === "remote_operation") row.append(node("p", "等待当前操作结束，再点击“重新检查删除条件”。无需清理历史任务。", "small"));
        else if (blocker.kind === "workflow") row.append(actionButton("查看工作流记录", () => openDeleteBlocker(blocker, params.name)));
        else row.append(actionButton(blocker.view === "files" ? "查看传输记录" : blocker.view === "testing" ? "查看这项测试" : blocker.view === "sessions" || blocker.kind === "session" ? "查看终端" : blocker.kind === "job_reference" && !blocker.task_id ? "查看作业日志" : "查看相关任务", () => openDeleteBlocker(blocker, params.name)));
        summary.append(row);
      }
      if (preview.blockers?.length) summary.append(actionButton("重新检查删除条件", () => previewChange(action, params, "删除设备 " + params.name, pendingChange?.onApplied)));
    } else if (action === "target.save") {
      const cfg = preview.config || params.config;
      const directTelnet = cfg.protocol === "telnet" && !cfg.login_flow && !cfg.login_steps?.length;
      const facts = node("dl", null, "facts");
      const address = ({host, port, protocol}) => (host.includes(":") ? "[" + host + "]" : host) + ":" +
        (port || (protocol === "telnet" ? 23 : 22));
      const login = directTelnet ? "无需登录（直接进入终端）" : cfg.password_ref ? "密码登录" :
        cfg.password_env ? "环境变量密码" : cfg.client_keys?.length ? "私钥文件" : "系统 SSH 密钥 / 无自动登录";
      for (const [label, value] of [["设备", params.name], ["连接地址", address(cfg)], ["协议", cfg.protocol.toUpperCase()],
        ["用户名", directTelnet ? "无需填写" : cfg.username || "未填写"], ["登录方式", login]]) {
        facts.append(node("dt", label), node("dd", value));
      }
      if (cfg.protocol === "ssh") {
        const route = cfg.jump ? "SSH 跳板 " + (cfg.jump.username ? cfg.jump.username + "@" : "") + address(cfg.jump) :
          cfg.proxy ? cfg.proxy.type + " · " + address(cfg.proxy) :
            cfg.ssh_config?.length === 0 ? "直连" : "按本机 SSH 配置";
        facts.append(node("dt", "连接路径"), node("dd", route));
        if (cfg.client_keys?.length) facts.append(node("dt", "密钥路径"), node("dd", cfg.client_keys.join("、")));
        if (cfg.known_hosts) facts.append(node("dt", "指纹文件"), node("dd", cfg.known_hosts));
        if (cfg.jump?.client_keys?.length) facts.append(node("dt", "跳板密钥路径"), node("dd", cfg.jump.client_keys.join("、")));
        if (cfg.jump?.known_hosts) facts.append(node("dt", "跳板指纹文件"), node("dd", cfg.jump.known_hosts));
      }
      if (preview.changed_channels?.includes("file") && (cfg.transfer || deviceOriginal.transfer)) {
        const file = preview.file_endpoint?.available ? preview.file_endpoint : null;
        facts.append(node("dt","文件通道"),node("dd",file ? (file.username ? file.username+"@" : "")+address(file) : "停用"));
      }
      summary.append(facts);
      if (params.password || Object.keys(params.connection_passwords || {}).length ||
        params.remember_password && cfg.password_ref?.startsWith("memory:")) {
        summary.append(node("p", params.remember_password ? "密码将加密保存在本机，配置导出中不含密码。" : "密码仅本次有效，管理器重启后需补填。", "small"));
      } else if (directTelnet) summary.append(node("p", "只连接终端，不发送登录信息。独立 SSH 传包通道按其单独配置认证。", "small"));
      else if (cfg.password_ref) summary.append(node("p", "保留当前密码，不需要重新输入。", "small"));
    } else if (action === "hostkey.trust") {
      summary.append(node("p", "设备：" + (preview.name || "当前所选设备")), node("p", "将保存你已独立核对的服务器身份。"), node("pre", params.fingerprint));
      if (params.replace) summary.append(node("p", "本次会替换该端点原来保存的服务器身份。", "advice"));
    } else if (action === "template.run") {
      summary.append(node("p", "设备：" + params.target), node("p", "快捷命令：" + params.name));
      const template = admin?.operation_templates?.find((item) => item.name === params.name);
      if (template) summary.append(node("pre", template.config.command));
    } else if (action === "template.delete") {
      summary.append(node("p", `将移除快捷命令“${params.name}”。已有任务和运行记录会保留。`));
    } else {
      const changes = preview.diff || [];
      summary.append(node("p", changes.length ? `共 ${changes.length} 项配置变更` : "配置内容未变化。"));
      const list = node("ul");
      for (const change of changes.slice(0, 12)) list.append(node("li", configFieldLabel(change.field) + (change.before === undefined || change.before === null ? " · 新增" : change.after === undefined || change.after === null ? " · 移除" : " · 更新")));
      summary.append(list);
    }
    if (action !== "target.delete") for (const blocker of preview.blockers || []) summary.append(node("p", typeof blocker === "string" ? blocker : blocker.message || stringify(blocker), "advice"));
  }
  async function openDeleteBlocker(blocker, target) {
    closeChange();
    const view = blocker.view || (blocker.kind?.startsWith("test") ? "testing" : blocker.kind === "session" ? "sessions" : "tasks");
    if (view === "files" || ["transfer", "console_file_request"].includes(blocker.kind)) {
      if (!await navigate("devices")) return;
      const item = deviceByName(target);
      if (item) deviceActivities?.open(item, "transfer", $("open-device-activities"), "");
      return;
    }
    if (view === "testing" && blocker.id) return openTestRecord(blocker.id);
    if (!await navigate(view)) return;
    if (view === "sessions" && blocker.id) document.dispatchEvent(new CustomEvent("rmg:select-session", {detail: {id: blocker.id}}));
    else if (view === "operations" && blocker.kind === "workflow" && blocker.id) document.dispatchEvent(new CustomEvent("rmg:select-workflow-run", {detail:{id:blocker.id}}));
    else if (view === "tasks" && (blocker.task_id || blocker.kind === "task")) await dashboard.selectTask?.(blocker.task_id || blocker.id);
    else if (view === "tasks" && blocker.kind === "job_reference" && blocker.job_id) await dashboard.selectJob?.(target, blocker.job_id);
    else if (view === "tasks" && (blocker.operation_id || blocker.id) && ["exec", "session_step", "session_exec"].includes(blocker.kind)) await dashboard.selectOperation?.(blocker.operation_id || blocker.id, target + " · " + (blocker.title || "相关操作"));
    else if (view === "tasks") { $("task-search").value = target; $("task-search").dispatchEvent?.(new CustomEvent("input", {bubbles: true})); $("task-search").focus(); }
  }
  function configFieldLabel(field) {
    const groups = {targets: "设备", profiles: "前台模板", operation_templates: "快捷命令", settings: "本地设置", testing: "测试配置"};
    const fields = {local_log_max_bytes: "本地日志上限", default_timeout: "默认超时", host: "设备地址", port: "端口", protocol: "连接协议", username: "用户名", encoding: "终端编码", connect_timeout: "连接超时", shell: "终端类型", helper_dir: "后台任务组件目录", client_keys: "私钥文件", password_ref: "密码引用", password_env: "密码环境变量", passphrase_ref: "私钥口令引用", transfer: "文件传输", jump: "跳板连接", proxy: "代理连接", login_steps: "登录步骤", login_flow: "登录流程", name: "显示名称", enter: "进入命令", prompt: "就绪提示符", exit: "退出命令", exit_prompt: "退出提示符", timeout: "超时", kind: "任务类型", description: "说明", command: "执行命令", cwd: "工作目录"};
    const parts = String(field || "配置").split(".");
    if (!groups[parts[0]]) return String(field || "配置");
    return parts.map((part, index) => index === 0 ? groups[part] : index === 1 && ["targets", "profiles", "operation_templates"].includes(parts[0]) ? part : fields[part] || part).join(" / ");
  }
  function closeChange() {
    const change = pendingChange;
    changeGeneration += 1; $("change-dialog").close(); pendingChange = null;
    message("change-error");
    if (change?.isCurrent()) {
      const opener = change.opener;
      const available = opener?.isConnected !== false && opener?.tagName !== "BODY" && !opener?.disabled && !opener?.hidden && !opener?.closest?.("[hidden], #change-dialog");
      (available && opener ? opener : $("page-heading"))?.focus({preventScroll: true});
    }
  }
  $("change-cancel").addEventListener("click", closeChange);
  $("change-dismiss").addEventListener("click", closeChange);
  $("change-dialog").addEventListener("cancel", (event) => { event.preventDefault(); closeChange(); });
  $("change-apply").addEventListener("click", async () => {
    if (!pendingChange || $("change-apply").disabled) return;
    if (!pendingChange.isCurrent() || (pendingChange.validatePreview && !pendingChange.validatePreview())) { closeChange(); return; }
    if (pendingChange.acknowledge) {
      if (!pendingChange.acknowledge.checked) return;
      pendingChange.acknowledge.disabled = true;
      pendingChange.params.acknowledge_unknown = true;
    }
    $("change-apply").disabled = true;
    return applyChange(pendingChange, changeGeneration, true);
  });
  async function applyChange(change, generation, reviewed) {
    const valid = () => generation === changeGeneration && dashboard.hasToken() &&
      (reviewed ? pendingChange === change : change.isCurrent());
    let committed = false;
    try {
      const result = await adminCall(change.action, change.params);
      if (!valid()) return;
      committed = true;
      if (reviewed) closeChange();
      if (change.action === "template.run") {
        if (change.isCurrent()) change.onApplied?.(result);
        await dashboard.refreshOverview();
        return;
      }
      const completionGeneration = changeGeneration;
      const refreshed = await refreshAdmin(); await dashboard.refreshOverview();
      if (completionGeneration !== changeGeneration || !change.isCurrent()) return;
      // An acknowledged save carries the device generation required to finish
      // its grouping even when the subsequent local catalog read fails.
      if (refreshed === false && change.action !== "target.save" && change.action !== "hostkey.trust") return;
      if (change.onApplied) await change.onApplied(result, refreshed !== false);
      else dashboard.notice(change.action.endsWith(".delete") ? "已删除。" : "已保存。", "success");
    } catch (error) {
      if (committed) {
        const outcome = change.action.endsWith(".delete") ? "删除已完成" : change.action === "template.run" ? "操作已提交" : "配置已保存";
        if (dashboard.hasToken()) dashboard.notice(outcome + "，但后续状态未确认：" + errorText(error), "bad"); return;
      }
      if (!valid()) return;
      if (!reviewed) throw error;
      if (change.action === "target.delete" && error.code === "target_cleanup_incomplete") {
        const cleanup = error.details?.cleanup || {}, files = cleanup.files || {};
        message("change-error", `设备尚未删除：本地资源清理未完成。已关闭 ${cleanup.closed_connections?.length || 0} 个连接、已清理 ${files.deleted_count || 0} 个临时文件，已完成的部分不会重复执行。`, true);
        for (const item of error.details?.errors || []) $("change-error").append(node("p", item.message && /[\u4e00-\u9fff]/.test(item.message) ? item.message : "部分本地连接或文件暂时无法释放，请关闭占用后重试。", "small"));
        $("change-error").append(actionButton("重新检查并继续删除", () => previewChange("target.delete", {name: change.params.name}, "删除设备 " + change.params.name, change.onApplied, undefined, change.validatePreview)));
        pendingChange = null; return;
      }
      if (change.action === "target.delete" && ["target_in_use", "target_delete_plan_changed", "target_delete_confirmation_required", "config_conflict"].includes(error.code)) {
        await previewChange(change.action, {name: change.params.name}, "删除设备 " + change.params.name, change.onApplied, undefined, change.validatePreview);
        if (change.validatePreview && !change.validatePreview()) { closeChange(); return; }
        message("change-error", "设备活动已有变化，已重新检查。请核对当前内容后再确认。", true); return;
      }
      message("change-error", errorText(error) + "\n请关闭窗口并刷新，核对原操作结果，不要重复提交。", true);
      pendingChange = null;
      offerVaultFallback("change-error", error, async () => previewChange(change.action, change.params, "保存设备 " + change.params.name, change.onApplied));
    }
  }

  function helperIdentity(item) {
    return item?.binding_state !== "unavailable" && typeof item?.target_generation === "string" && item.target_generation &&
      typeof item.target_config_fingerprint === "string" && item.target_config_fingerprint
      ? [item.target_generation, item.target_config_fingerprint] : null;
  }
  function helperIdentityMatches(left, right) {
    const expected = helperIdentity(left), actual = helperIdentity(right);
    return Boolean(expected && actual && expected[0] === actual[0] && expected[1] === actual[1]);
  }
  function helperBinding(item, target = overview?.targets?.find((entry) => entry.name === item.name)) {
    const observed = helperIdentity(target);
    return stringify([item.config, helperIdentity(item), observed && !helperIdentityMatches(item, target) ? observed : null]);
  }
  function detailKey(target) {
    return JSON.stringify([helperIdentity(target), target.inspection?.checked_at, target.storage?.checked_at]);
  }
  function fullObservation(item, target) {
    if (!helperIdentityMatches(item, target)) return null;
    const cached = deviceDetails.get(item.name);
    return cached?.key === detailKey(target) ? {...target, ...cached.value} : target;
  }
  async function loadDeviceDetails(item, target) {
    if (!target?.details_available || !helperIdentityMatches(item, target)) return;
    const key = detailKey(target), name = item.name;
    if (deviceDetails.get(name)?.key === key || pendingDetails.get(name) === key) return;
    pendingDetails.set(name, key);
    try {
      const query = new URLSearchParams({generation: item.target_generation, fingerprint: item.target_config_fingerprint});
      const result = await dashboard.api("targets/" + encodeURIComponent(name) + "/observations?" + query);
      const current = overview?.targets?.find(entry => entry.name === name);
      if (!dashboard.hasToken() || !helperIdentityMatches(item, current) || !helperIdentityMatches(item, result) || detailKey(current) !== key) return;
      deviceDetails.set(name, {key, value: result});
      if (selectedDevice === name) renderDevices();
    } catch (error) {
      if (selectedDevice === name && reviewedDevice(item)) message("device-feedback", error.message, "warn");
    } finally {
      if (pendingDetails.get(name) === key) pendingDetails.delete(name);
    }
  }
  function helperState(item) {
    const binding = helperBinding(item);
    let state = helperStates.get(item.name);
    if (!state || state.binding !== binding) {
      state = {binding, status: "unchecked", pending: null, message: ""};
      helperStates.set(item.name, state);
    }
    const target = fullObservation(item, overview?.targets?.find(entry => entry.name === item.name));
    if (target?.details_available && deviceDetails.get(item.name)?.key !== detailKey(target)) return state;
    const stored = target?.storage;
    if (!state.pending && !state.ignoreCache && stored?.checked_at && stored.checked_at > (state.checkedAt || 0)) {
      state.checkedAt = stored.checked_at; state.cached = true; state.storage = null;
      state.error = stored.error || null; state.title = "上次状态与存储检查";
      state.detail = "这是保存的检查结果。需要确认当前状态时，点击“检查状态与存储”。";
      if (stored.error) {
        state.status = stored.error.code === "helper_not_installed" ? "missing" : "error";
        state.message = helperProblem(stored.error);
        if (state.status === "missing") {
          state.error = null; state.title = "上次检查：Helper 尚未安装";
          state.message = "上次已确认 Linux Shell，未找到 Helper。需要后台任务时点击“安装 Helper”。";
          state.detail = "这是保存的检查结果；可以重新检查当前状态。普通终端和文件传输不需要安装 Helper。";
        }
      } else if (stored.protocol === 1 && stored.supported === true && Number.isFinite(stored.free_bytes) && stored.free_bytes >= 0 && Number.isFinite(stored.used_bytes) && stored.used_bytes >= 0) {
        state.storage = stored;
        state.status = stored.storage_protocol !== 1 ? "outdated" : stored.space_ready === false ? "space_low" : "ready";
        state.message = state.status === "ready" ? "上次检查确认 Helper 可读取，存储空间充足。" : state.status === "outdated" ? "上次检查的 Helper 版本较旧，请更新后再提交后台任务。" : "上次检查的可用空间不足，请释放空间后重新检查。";
      } else { state.status = "unchecked"; state.message = "保存的检查结果不完整，请重新检查状态。"; }
    }
    const inspection = target?.inspection || target?.last_check;
    const checkedAt = inspection?.checked_at || inspection?.observed_at || 0;
    const check = inspection?.checks?.filter((entry) => entry.name === "helper").at(-1);
    if (!state.pending && !state.ignoreCache && check && (checkedAt > (state.checkedAt || 0) || !state.localResult && !state.inspectionRead && !state.checkedAt)) {
      state.inspectionRead = true; state.checkedAt = checkedAt; state.cached = true;
      state.storage = null; state.error = null; state.title = ""; state.detail = "";
      if (check.state === "pass") {
        const storageCheck = inspection.checks?.find((entry) => entry.name === "helper_storage");
        if (storageCheck?.protocol === 1 && storageCheck.supported === true && Number.isFinite(storageCheck.free_bytes) && Number.isFinite(storageCheck.used_bytes)) {
          state.storage = storageCheck;
          state.status = storageCheck.storage_protocol !== 1 ? "outdated" : storageCheck.state === "pass" ? "ready" : "space_low";
        } else { state.status = storageCheck ? "outdated" : "unverified"; }
        state.message = {ready: "上次完整诊断确认 Helper 可用。点击“检查状态与存储”可重新核对。", space_low: "Helper 可读取，但上次检查的剩余空间不足。请释放空间后重新检查。", outdated: "Helper 已安装，但存储协议检查未通过。请更新后重新检查。", unverified: "Helper 脚本可读取，尚未完成存储检查。点击“检查状态与存储”可确认是否就绪。"}[state.status];
      } else if (check.code === "helper_not_installed" || check.message === "Durable-job helper is not installed") {
        state.status = "missing"; state.message = "尚未安装 Helper。安装后可保存后台长任务的状态和日志。";
      } else if (check.state === "fail" || check.state === "warning") {
        state.status = "error";
        state.error = check.code ? {code: check.code, message: check.message, ...(check.advice ? {advice: check.advice} : {})} : null;
        state.message = state.error ? helperProblem(state.error) : "上次检查未能确认 Helper 可用。请检查状态，查看具体原因。";
      } else {
        state.status = "unchecked"; state.message = "尚未取得 Helper 的检查结果。点击“检查状态与存储”可主动检查。";
      }
    }
    return state;
  }
  function helperBytes(value) {
    if (!Number.isFinite(value) || value < 0) return "未取得";
    const units = ["B", "KiB", "MiB", "GiB", "TiB"];
    let unit = 0; while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1; }
    return `${Number(value.toFixed(1))} ${units[unit]}`;
  }
  function helperProblem(error) {
    const messages = {
      helper_not_installed: "未找到可读取的 Helper。请核对安装目录与登录账号，再点击“安装 / 更新”。",
      helper_path_conflict: "安装路径被其他文件或目录占用。请编辑设备的 Helper 目录，选择专用的可写目录；不要删除不明文件。",
      helper_install_failed: "Helper 未能安装完成。请核对远端目录权限、可用空间和所需命令。",
      helper_install_verification_failed: "脚本已传送，但安装结果未验证通过。请先检查状态，不要连续重复安装。",
      helper_install_unverified: "脚本发布后未能读取，安装结果尚未确认。请核对安装目录与权限后重新检查状态。",
      helper_upgrade_required: "Helper 版本较旧，请更新后重新检查。已有任务记录会保留。",
      helper_protocol_error: "Helper 返回的状态不完整或不兼容。请核对远端 Shell 环境，必要时更新 Helper。",
      helper_command_failed: "Helper 未能完成检查。请查看错误详情，核对远端目录与 Shell 环境。",
      helper_shell_required: "当前配置尚未启用 Shell 检测，这不代表设备是受限命令行。若登录后可以使用 Linux 命令，请点击“自动识别并检查”，或编辑设备的“登录后的命令环境”。",
      shell_not_confirmed: "本次连接未确认进入 Linux Shell，未发送 Helper 操作命令。请检查登录步骤是否已到达 Shell；专用前台应保持“不执行 Shell”。",
      login_required: "设备仍在等待用户名或密码，未发送 Helper 操作命令。请编辑这台设备，选择正确的登录方式并配置实际提示符，再重新检查。",
      helper_refresh_failed: "自动识别模式已保存，但最新设备信息未能刷新。请刷新设备列表后检查状态，本次未自动继续远端操作。",
      helper_home_unavailable: "设备没有可用的主目录。点击“检查可用目录”，按当前 Helper 执行账号选择保存位置。",
      helper_directory_unwritable: "当前 Helper 目录不可写。点击“检查可用目录”查看原因和其他位置；文件传输账号的权限与此无关。",
      helper_storage_plan_expired: "目录检查结果已过期。请重新点击“检查可用目录”，再选择安装位置。",
      helper_storage_relocation_blocked: "原目录已有 Helper 或任务记录，不能切换目录。请继续使用原目录；不会搬迁或删除旧数据。",
      helper_storage_change_blocked: "暂不能安全切换保存目录。请核对原目录的数据状态及正在进行的设备操作；不会搬迁或删除旧数据。",
      helper_storage_plan_used: "这次目录安装已经尝试过。请先检查 Helper 状态，不要重复提交同一安装。",
      helper_storage_busy: "此设备正在安装 Helper。请等待安装结果，再检查可用目录；不要重复提交。",
      helper_storage_identity_changed: "本次连接的执行账号、主目录或实际保存位置与确认时不同，已停止安装。请重新检查可用目录，核对身份后再选择。",
      helper_storage_unverified: "目录的权限或可写性尚未确认。请重新检查可用目录，再选择安装位置。",
      helper_directory_unsafe: "该目录不适合作为私有 Helper 目录。请检查可用目录，选择当前执行账号自己的专用位置。",
      helper_storage_refresh_failed: "目录和安装结果尚未完成页面复查。请刷新设备信息，再检查 Helper 状态；不会重复安装。",
      unsupported_tool: "设备上的命令功能不完整，无法可靠运行后台任务。打开「检查详情」确认缺少的功能，可使用设备已提供的完整 BusyBox。",
      unsupported_tool_features: "设备上的命令功能不完整，无法可靠运行后台任务。打开「检查详情」确认缺少的功能，可使用设备已提供的完整 BusyBox。",
      unsupported_shell_arithmetic: "设备 Shell 的数值运算能力不足，无法安全管理任务和日志。请使用支持所需运算的 Shell 环境。",
      missing_dependency: "远端缺少运行 Helper 所需的命令。请运行完整诊断，查看缺少项。",
      unsupported_host: "此设备的 Linux 环境不满足 Helper 的运行要求。普通终端和文件传输仍可使用。",
      storage_unknown: "未能读取远端存储信息。请检查 Helper 目录是否存在且当前账号有访问权限。",
      insufficient_space: "远端可用空间不足。请释放空间，或调整设备的后台任务存储设置后重新检查。",
      manager_unreachable: "连接不到本机管理器。恢复连接后先检查 Helper 状态，确认上一操作结果。",
      timeout: "等待超时，操作结果尚未确认。请先检查状态，不要连续重复安装。",
      connection_timeout: "连接设备超时。请检查网络和设备地址，恢复后重新检查状态。",
      config_conflict: "设备配置已变化，本次操作已停止。请刷新设备列表，核对地址和保存目录后重试。",
      helper_binding_unverified: "未能核实结果对应的设备。请核对刷新后的设备信息，再重新检查。",
      target_binding_changed: "设备配置已变化，旧检查结果已失效。请核对刷新后的地址和保存目录，再重新检查。",
    };
    const reason = error.details?.storage_reason;
    const text = (messages[error.code] || errorText(error)) + (reason ? " " + helperStorageReason(reason) : "");
    return /[\u4e00-\u9fff]/.test(text) ? text : "操作未能完成。请检查连接，或打开「检查详情」查看错误原因。";
  }
  function helperStorageReason(reason) {
    return {writable: "临时写入与清理均通过。", read_only_filesystem: "目录所在文件系统为只读；即使是 root 也不能直接写入。", insufficient_space: "空间或配额不足。", permission_denied: "当前 Helper 执行账号没有写入权限。", path_conflict: "路径被普通文件或其他不兼容内容占用。", unsafe_symlink: "路径含符号链接，未继续写入。", unsafe_owner: "目录属于其他账号，不会自动接管或更改所有者。", unsafe_permissions: "目录允许其他账号写入，不适合作为私有 Helper 目录。", home_unavailable: "当前连接没有可解析的主目录。", capability_unavailable: "设备缺少安全检查所需的命令能力，未确认可用。", cleanup_failed: "临时写测的清理未完成，请查看检查详情中的测试路径。", write_probe_failed: "临时写入检查未通过，请查看检查详情。"}[reason] || String(reason);
  }
  function updateHelperPanel(item) {
    const state = helperState(item), panel = helperPanels.get(item.name);
    if (!panel || panel.binding !== state.binding) return;
    const key = JSON.stringify([state, state.directoryPlan?.expires_at <= Date.now() / 1000]);
    if (panel.viewKey === key) return;
    panel.viewKey = key;
    const previousFeedback = panel.title.textContent;
    const labels = {unchecked: "尚未检查", missing: "未安装", unverified: "已安装 · 待检查", ready: "已安装 · 可用", space_low: "已安装 · 空间不足", outdated: "已安装 · 需要更新", error: "检查未通过"};
    panel.badge.textContent = state.pending ? "处理中" : state.cached && state.status === "ready" ? "上次检查可用" : labels[state.status];
    panel.badge.className = "badge " + (state.pending ? "" : state.status === "ready" ? "good" : ["error", "space_low", "outdated"].includes(state.status) ? "warn" : "");
    panel.message.textContent = state.message;
    panel.message.hidden = !state.message;
    const shell = item.config.shell || (item.config.protocol === "telnet" ? "auto" : "posix");
    panel.shellNote.textContent = shell === "unknown" ? "当前配置尚未启用 Shell 检测，这不代表设备是受限命令行。自动识别会保存检测设置，使用本连接的登录步骤做只读验证并检查 Helper，不会安装组件或切换账号。" : shell === "auto" ? "Shell 自动识别" : "Linux Shell";
    panel.shellNote.hidden = shell !== "unknown";
    const execution = state.execution || state.storage?.execution || state.installResult?.execution;
    panel.identity.textContent = helperExecutionLabel(item, execution);
    const transfer = item.config.transfer, transferUser = transfer && Object.hasOwn(transfer, "username") ? transfer.username : item.config.username;
    panel.transferIdentity.textContent = item.config.protocol === "telnet" && !transfer ? "文件传输：尚未配置独立 SSH 通道；不影响通过 Telnet 安装 Helper。" : `文件传输：SSH · ${transferUser || "系统默认账号"}（配置值）`;
    panel.auto.hidden = !(item.config.protocol === "telnet" && shell === "unknown");
    panel.auto.textContent = state.pending === "configure" ? "正在启用自动识别…" : "自动识别并检查";
    const directory = state.storage?.resolved_helper_dir || state.installResult?.resolved_helper_dir || state.installResult?.helper_dir || item.config.helper_dir || "~/.local/share/remote-mng";
    panel.directory.textContent = "保存目录：" + directory;
    const facts = state.storage || state.installResult || {};
    const volatile = facts.storage_persistence === "volatile" || /^\/(tmp|run|var\/run|var\/tmp|dev\/shm)(\/|$)/.test(directory);
    panel.environment.textContent = [facts.busybox_path ? "命令兼容：使用 " + facts.busybox_path : "", volatile ? "易失存储：任务可在断线后继续运行，但系统重启或临时目录清理可能丢失记录。" : directory.startsWith("/opt/bmc/pram/") || directory === "/opt/bmc/pram" ? "PRAM 存储：掉电后可能丢失记录，请按设备固件确认保存周期。" : ""].filter(Boolean).join(" ");
    panel.environment.hidden = !panel.environment.textContent;
    panel.feedback.hidden = !state.title;
    panel.feedback.setAttribute("role", state.error ? "alert" : "status");
    panel.feedback.className = "helper-feedback" + (state.error ? " error-message" : "");
    panel.title.textContent = state.title || "";
    panel.detail.textContent = state.detail || "";
    if (!panel.feedback.hidden && previousFeedback !== panel.title.textContent && (state.pending || state.localResult)) {
      window.rmgMotion?.reveal(panel.feedback, "status");
    }
    panel.checked.textContent = state.checkedAt ? "检查于 " + timestamp(state.checkedAt) : "";
    panel.install.textContent = state.pending === "install" ? "正在安装…" : state.pending === "verify" ? "正在验证…" : ["ready", "space_low", "outdated", "unverified"].includes(state.status) ? "更新 Helper" : state.status === "missing" ? "安装 Helper" : "安装 / 更新";
    panel.check.textContent = state.pending === "health" ? "正在检查…" : "检查状态与存储";
    const blockedDirectory = ["helper_home_unavailable", "helper_directory_unwritable"].includes(state.error?.code);
    panel.directories.textContent = state.pending === "directories" ? "正在检查可用目录…" : blockedDirectory ? "选择保存目录" : "检查可用目录";
    for (const control of [panel.check, panel.install, panel.directories]) control.hidden = shell === "unknown";
    const primary = !panel.auto.hidden ? panel.auto : shell === "unknown" ? panel.settings : blockedDirectory ? panel.directories :
      ["missing", "outdated"].includes(state.status) ? panel.install : panel.check;
    if (panel.primary.firstChild !== primary) {
      const active = document.activeElement;
      const previous = panel.primary.firstChild;
      if (previous) panel.additional.append(previous);
      panel.primary.replaceChildren(primary);
      if (active === previous || active === primary) primary.focus({preventScroll: true});
    }
    panel.more.hidden = shell === "unknown" && primary === panel.settings;
    if (panel.more.hidden) window.rmgDetailViews.setOpen(panel.more, false);
    for (const control of [panel.auto, panel.check, panel.install, panel.directories, panel.settings]) {
      control.className = control === primary ? "quiet" : "quiet device-utility";
    }
    panel.directoryStatus.textContent = state.pending === "directories" || state.directoryPlan || state.error ? [state.title, state.detail].filter(Boolean).join(" · ") : "";
    for (const button of [panel.install, panel.check, panel.settings, panel.auto, panel.directories, panel.customCheck, panel.recheckDirectories]) {
      button.setAttribute("aria-disabled", String(Boolean(state.pending)));
      if (state.pending) button.setAttribute("aria-busy", "true"); else button.removeAttribute("aria-busy");
    }
    panel.customPath.disabled = Boolean(state.pending);
    renderHelperDirectories(item, state, panel);
    panel.storage.replaceChildren(); panel.storage.hidden = !state.storage;
    if (state.storage) {
      for (const [label, value] of [["可用空间", state.storage.free_bytes], ["任务记录与日志占用", state.storage.used_bytes], ["单个日志上限", state.storage.max_log_bytes], ["至少保留空闲空间", state.storage.min_free_bytes]]) {
        const fact = node("div"); fact.append(node("dt", label), node("dd", helperBytes(value))); panel.storage.append(fact);
      }
    }
    const technical = state.error || state.storage || state.directoryPlan;
    panel.technical.hidden = !technical;
    if (panel.technical.hidden) window.rmgDetailViews.setOpen(panel.technical, false);
    panel.raw.textContent = technical ? stringify(technical) : "";
  }
  function helperExecutionLabel(item, execution) {
    const protocol = (execution?.protocol || item.config.protocol || "ssh").toUpperCase();
    const actual = execution && (execution.username || execution.uid !== undefined && execution.uid !== null);
    return `Helper 执行：${protocol} · ` + (actual ? `${execution.username || "用户名未取得"}${execution.uid !== undefined && execution.uid !== null ? `（uid=${execution.uid}）` : ""} · 最近实测` : `实际账号尚未检测${item.config.username ? `（配置：${item.config.username}）` : ""}`);
  }
  function helperDirectoryIsCurrent(plan, candidate) {
    return candidate.configured === true || [candidate.path, candidate.resolved_path].includes(plan.configured_directory);
  }
  function renderHelperDirectories(item, state, panel) {
    const plan = state.directoryPlan;
    panel.directoryChoices.hidden = !plan; panel.directoryChoices.replaceChildren();
    if (!plan) return;
    panel.directoryChoices.append(node("strong", "选择 Helper 保存位置"), node("p", "下面是当前执行账号的临时写入与清理检查结果；检查不会建立最终安装目录。", "small"));
    if (plan.relocation?.allowed === false) panel.directoryChoices.append(node("p", "原目录已有 Helper、任务记录或未核实状态，不能切换目录。可检查或更新原目录；旧数据不会搬迁或删除。", "advice"));
    const expired = Number.isFinite(plan.expires_at) && plan.expires_at * 1000 <= Date.now();
    if (expired) panel.directoryChoices.append(node("p", "检查结果已过期，请重新检查可用目录。", "advice"));
    for (const candidate of plan.candidates || []) {
      const row = node("div", null, "helper-directory-choice"), copy = node("div");
      const writable = candidate.writable === true, volatile = candidate.persistence === "volatile";
      copy.append(node("strong", candidate.resolved_path || candidate.path), node("p", `${writable ? "写入检查通过" : candidate.writable === false ? "不可写" : "可写性未确认"}${helperDirectoryIsCurrent(plan, candidate) ? " · 当前目录" : ""}${volatile ? " · 临时存储" : " · 跨重启保留能力未确认"}`, "small"));
      if (volatile) copy.append(node("p", "系统重启或临时目录清理可能丢失 Helper、任务状态和日志。", "advice"));
      if (candidate.reason) copy.append(node("p", helperStorageReason(candidate.reason), "small"));
      if (candidate.existing_helper || candidate.existing_jobs) copy.append(node("p", candidate.existing_jobs ? "此目录已有任务记录，保留原记录及查询入口。" : "此目录已有 Helper，可在原位置更新。", "small"));
      const select = node("button", "使用此目录并安装", "quiet"); select.type = "button";
      select.setAttribute("data-helper-path", candidate.path);
      select.disabled = Boolean(state.pending) || !writable || expired || plan.relocation?.allowed === false && !helperDirectoryIsCurrent(plan, candidate);
      select.addEventListener("click", () => { if (!select.disabled) return helperDirectoryInstall(item.name, state.binding, plan, candidate); });
      row.append(copy, select); panel.directoryChoices.append(row);
    }
  }
  function helperPanel(item) {
    const state = helperState(item);
    let panel = helperPanels.get(item.name);
    if (!panel || panel.binding !== state.binding) {
      const element = node("section", null, "device-helper-status");
      element.setAttribute("aria-label", item.name + " 的后台任务 Helper");
      element.setAttribute("data-helper-target", item.name);
      const heading = node("div", null, "row-top"), badge = node("span", null, "badge");
      heading.append(node("h4", "后台任务"), badge);
      const message = node("p", null, "small"), shellNote = node("p", null, "field-hint"), directory = node("p", null, "helper-directory"), environment = node("p", null, "small");
      const identity = node("p", null, "helper-identity"), transferIdentity = node("p", null, "small");
      const actions = node("div", null, "helper-actions");
      const install = node("button", "安装 / 更新", "quiet"), check = node("button", "检查状态与存储", "quiet");
      install.type = check.type = "button";
      install.setAttribute("data-helper-action", "install"); check.setAttribute("data-helper-action", "health");
      install.addEventListener("click", () => { if (reviewedDevice(item)) return helperAction(item.name, "install"); });
      check.addEventListener("click", () => { if (reviewedDevice(item)) return helperAction(item.name, "health"); });
      const auto = node("button", "自动识别并检查", "primary"); auto.type = "button";
      auto.setAttribute("data-helper-action", "auto");
      auto.addEventListener("click", () => helperAutoDetect(item.name, state.binding));
      const directories = node("button", "检查可用目录", "quiet"); directories.type = "button";
      directories.setAttribute("data-helper-action", "directories");
      const directoryDialog = node("dialog", null, "device-helper-directory-dialog");
      directoryDialog.setAttribute("aria-label", item.name + " 的 Helper 保存目录");
      const directoryHeading = node("div", null, "dialog-heading");
      const closeDirectories = node("button", "关闭", "quiet"); closeDirectories.type = "button";
      closeDirectories.addEventListener("click", () => directoryDialog.close());
      directoryHeading.append(node("h2", "选择 Helper 保存目录"), closeDirectories);
      const directoryStatus = node("p", "", "small"); directoryStatus.setAttribute("role", "status");
      const recheckDirectories = node("button", "重新检查可用目录", "quiet"); recheckDirectories.type = "button";
      recheckDirectories.addEventListener("click", () => helperDirectoryProbe(item.name, state.binding));
      directories.addEventListener("click", () => {
        if (helperState(item).pending) return;
        if (!directoryDialog.open) directoryDialog.showModal();
        return helperDirectoryProbe(item.name, state.binding);
      });
      const custom = node("div", null, "helper-custom-directory"), customPath = node("input"), customCheck = node("button", "检查此目录", "quiet"), customLabel = node("label", "自定义 Helper 目录");
      customPath.placeholder = "例如 /data/remote-mng"; customPath.setAttribute("aria-label", item.name + " 的自定义 Helper 目录"); customPath.setAttribute("data-helper-input", "directory");
      customCheck.type = "button"; customCheck.setAttribute("data-helper-action", "custom-directory");
      customCheck.addEventListener("click", () => helperDirectoryProbe(item.name, state.binding, [customPath.value.trim()]));
      customLabel.append(customPath); custom.append(customLabel, customCheck);
      const directoryChoices = node("div", null, "helper-directory-choices");
      const settings = node("button", "兼容与存储设置", "quiet device-utility"); settings.type = "button";
      settings.setAttribute("data-helper-action", "settings");
      settings.addEventListener("click", async () => {
        if (helperState(item).pending) return;
        const current = reviewedDevice(item);
        if (!current || !await editDevice(current)) return;
        if (activeDeviceTools?.name === item.name) activeDeviceTools.close();
        openDeviceAdvanced("device-helper-settings");
        $("device-helper").focus({preventScroll: true});
      });
      const primary = node("div", null, "helper-primary-action");
      const additional = node("div", null, "actions");
      additional.append(auto, check, install, directories, settings);
      const more = window.rmgDetailViews.create("更多后台任务操作", additional);
      more.classList.add("helper-other-actions");
      actions.append(primary, more);
      const feedback = node("div", null, "helper-feedback"), title = node("strong"), detail = node("p"), checked = node("p", null, "small");
      feedback.setAttribute("aria-live", "polite"); feedback.append(title, detail);
      const storage = node("dl", null, "helper-storage");
      const raw = node("pre"), technical = window.rmgDetailViews.create("检查详情", raw);
      technical.classList.add("helper-technical");
      directoryDialog.append(directoryHeading, directoryStatus, directoryChoices, custom, recheckDirectories);
      element.append(heading, message, actions, feedback, identity, transferIdentity, shellNote, directory, environment, storage, checked, technical, directoryDialog);
      panel = {binding: state.binding, element, badge, message, identity, transferIdentity, shellNote, directory, environment, install, check, auto, directories, directoryDialog, directoryStatus, recheckDirectories, customPath, customCheck, directoryChoices, settings, primary, more, additional, feedback, title, detail, checked, storage, technical, raw};
      helperPanels.set(item.name, panel);
    }
    updateHelperPanel(item); return panel.element;
  }
  async function helperDirectoryProbe(name, binding, paths) {
    const item = admin?.targets?.find((entry) => entry.name === name);
    if (!item || !dashboard.hasToken()) return;
    const state = helperState(item); if (state.pending || state.binding !== binding) return;
    const current = () => dashboard.hasToken() && helperStates.get(name) === state && admin?.targets?.some((entry) => entry.name === name && helperBinding(entry) === binding);
    const revision = admin.revision;
    state.pending = "directories"; state.error = null; state.directoryPlan = null;
    state.title = "正在检查可用目录…"; state.detail = "使用 Helper 主连接核对身份，进行有界临时写测并清理；不安装或切换保存目录。"; updateHelperPanel(item);
    try {
      if (!helperIdentity(item)) throw Object.assign(new Error("Target binding was not loaded"), {code: "helper_binding_unverified"});
      if (paths?.some((path) => !path || !path.startsWith("/") || /[\x00-\x1f\x7f]/.test(path))) throw new Error("请输入以 / 开头的专用目录，不要输入命令。");
      const result = await dashboard.api("targets/" + encodeURIComponent(name) + "/helper/storage", "POST", {expected_revision: revision, expected_target_generation: item.target_generation, ...(paths ? {paths} : {})});
      if (!current()) return;
      if (!helperIdentityMatches(item, result) || result.revision !== revision) throw Object.assign(new Error("Directory result belongs to changed configuration"), {code: "target_binding_changed"});
      if (!result.plan_id || !Array.isArray(result.candidates)) throw Object.assign(new Error("Directory check result is incomplete"), {code: "helper_protocol_error"});
      state.directoryPlan = result; state.execution = result.execution;
      if (state.status === "error") state.status = "unchecked";
      state.message = "已取得当前 Helper 执行账号和目录写测结果。请选择下方的保存位置。";
      state.title = "可用目录检查完成"; state.detail = "选择通过写入检查的目录即可安装；保存目录和安装将在同一次确认后执行。";
    } catch (error) {
      if (!current()) return;
      state.title = "目录检查未完成"; state.detail = "保存目录未更改，也未安装 Helper。";
      state.error = {code: error.code || "request_failed", message: error.message, ...(error.details ? {details: error.details} : {})};
      state.message = helperProblem(error);
    } finally { state.pending = null; if (current()) updateHelperPanel(item); }
  }
  async function helperDirectoryInstall(name, binding, plan, candidate) {
    const item = admin?.targets?.find((entry) => entry.name === name);
    if (!item || !dashboard.hasToken()) return;
    const state = helperState(item);
    if (state.pending || state.binding !== binding || state.directoryPlan !== plan || candidate.writable !== true || plan.relocation?.allowed === false && !helperDirectoryIsCurrent(plan, candidate)) return;
    const current = () => dashboard.hasToken() && helperStates.get(name) === state && admin?.targets?.some((entry) => entry.name === name && helperBinding(entry) === binding);
    state.pending = "confirm"; updateHelperPanel(item);
    let savedResult = null;
    try {
      if (Number.isFinite(plan.expires_at) && plan.expires_at * 1000 <= Date.now()) throw Object.assign(new Error("Directory plan expired"), {code: "helper_storage_plan_expired"});
      const volatile = candidate.persistence === "volatile";
      if (!await confirmAction(`${name}：使用此目录并安装 Helper？\n${helperExecutionLabel(item, plan.execution)}\n原目录：${plan.configured_directory}\n新目录：${candidate.resolved_path || candidate.path}\n${volatile ? "临时存储：系统重启或清理可能丢失 Helper、任务状态和日志。" : "目录能否跨重启保留需按设备文件系统确认。"}\n仅保存此目录并安装，不搬迁或删除旧数据，不修改 SSH 传包配置。`) || !current()) return;
      helperPanels.get(name)?.directoryDialog?.close();
      state.pending = "install"; state.error = null; state.title = "正在保存目录并安装 Helper…"; state.detail = "服务器将重新核对目录与旧任务；请勿重复提交。"; updateHelperPanel(item);
      savedResult = await dashboard.api("targets/" + encodeURIComponent(name) + "/helper/storage/install", "POST", {plan_id: plan.plan_id, path: candidate.resolved_path || candidate.path, expected_revision: plan.revision, expected_target_generation: item.target_generation, confirmed: true});
      if (!current()) return;
      if (await refreshAdmin() !== true) throw Object.assign(new Error("Saved directory could not be refreshed"), {code: "helper_storage_refresh_failed", details: {config_saved: true, ...savedResult}});
      if (!dashboard.hasToken()) return;
      const updated = admin?.targets?.find((entry) => entry.name === name);
      if (!updated || !helperIdentityMatches(updated, savedResult) || admin.revision !== savedResult.revision) throw Object.assign(new Error("Saved device binding changed"), {code: "target_binding_changed", details: {config_saved: true, ...savedResult}});
      const next = helperState(updated); next.execution = savedResult.execution || plan.execution; next.installResult = savedResult;
      if (savedResult.installed !== true || savedResult.verified !== true) throw Object.assign(new Error("Installation was not verified"), {code: "helper_install_verification_failed", details: {config_saved: true, ...savedResult}});
      await helperAction(name, "health", {installation: savedResult});
    } catch (error) {
      const details = error.details || {};
      const saved = details.config_saved === true || Boolean(savedResult);
      if (!dashboard.hasToken()) return;
      let owner = item, output = state;
      if (saved) {
        if (await refreshAdmin() === true) {
          owner = admin?.targets?.find((entry) => entry.name === name);
          if (!owner || owner.target_generation !== item.target_generation) return;
          output = helperState(owner);
        } else if (!current()) return;
        output.execution = details.execution || savedResult?.execution || plan.execution;
        output.installResult = savedResult || details;
      } else if (!current()) return;
      output.execution = details.execution || output.execution;
      const installed = details.installed === true || savedResult?.installed === true && savedResult?.verified === true;
      output.pending = null; output.status = "error"; output.localResult = true; output.ignoreCache = true; output.storage = null; output.directoryPlan = null;
      output.error = {code: error.code || "request_failed", message: error.message, details};
      output.title = installed ? "安装完成 · 检查未通过" : saved ? "目录已保存 · 安装未完成" : "目录安装未完成";
      output.message = helperProblem(error);
      output.detail = installed ? `Helper 已安装到 ${details.helper_dir || savedResult?.helper_dir || owner.config.helper_dir}。请先检查状态与存储，确认失败原因；未自动重复安装。` : saved ? `已保存目录：${details.helper_dir || savedResult?.helper_dir || owner.config.helper_dir}。未自动重试；请刷新设备信息后检查状态或重新检查可用目录。` : "未自动重试，也未迁移旧数据。请按提示重新检查。";
      updateHelperPanel(owner);
    } finally { state.pending = null; if (current()) updateHelperPanel(item); }
  }
  async function helperAutoDetect(name, binding) {
    const item = admin?.targets?.find((target) => target.name === name);
    if (!item || !dashboard.hasToken() || item.config.protocol !== "telnet" || item.config.shell !== "unknown") return;
    const state = helperState(item); if (state.pending || state.binding !== binding) return;
    const revision = admin.revision, expected = helperIdentity(item);
    const current = () => dashboard.hasToken() && helperStates.get(name) === state && admin?.targets?.some((target) => target.name === name && helperBinding(target) === state.binding);
    const render = () => { if (current()) updateHelperPanel(item); };
    interactionGeneration += 1;
    state.pending = "configure"; state.error = null; state.storage = null;
    state.title = "正在启用自动识别…"; state.detail = "只更新命令环境设置，保留登录步骤、密码和传包配置。"; render();
    let saved = false;
    try {
      if (!expected) throw Object.assign(new Error("Target binding was not loaded"), {code: "helper_binding_unverified"});
      // The explicit button authorizes only this one-field change. Keep the
      // original revision and generation for both preview and apply, including
      // delete/recreate races where a name and configuration hash are reused.
      const params = {name, patch: {shell: "auto"}, expected_revision: revision, expected_target_generation: expected[0]};
      const preview = await adminCall("target.patch", {...params, dry_run: true});
      if (!current()) return;
      if (preview.revision !== revision || preview.config?.shell !== "auto") throw Object.assign(new Error("Configuration preview changed"), {code: "config_conflict"});
      const result = await adminCall("target.patch", {...params, dry_run: false});
      saved = true;
      if (!current()) return;
      if (await refreshAdmin() !== true) throw Object.assign(new Error("Could not refresh saved configuration"), {code: "helper_refresh_failed"});
      if (!dashboard.hasToken()) return;
      const updated = admin?.targets?.find((target) => target.name === name);
      if (!updated || updated.target_generation !== expected[0] || updated.config.shell !== "auto" || admin.revision !== result.revision) {
        if (updated) {
          const replacement = helperState(updated);
          replacement.status = "unchecked"; replacement.localResult = true; replacement.ignoreCache = true;
          replacement.storage = null; replacement.error = {code: "target_binding_changed"};
          replacement.title = "配置已变化 · 等待重新检查"; replacement.message = helperProblem(replacement.error);
          replacement.detail = "未自动向变化后的设备发送检查命令。请核对后重新检查。"; updateHelperPanel(updated);
        }
        return;
      }
      await helperAction(name, "health", {autoSaved: true});
    } catch (error) {
      if (!current()) return;
      state.status = "error"; state.localResult = true; state.cached = false; state.ignoreCache = true;
      state.error = {code: error.code || "request_failed", message: error.message || String(error)};
      state.title = saved ? "设置已保存 · 检查未完成" : "自动识别设置未完成";
      state.message = helperProblem(error); state.detail = "未自动重试，也未安装 Helper。请按提示处理后重试。";
    } finally { state.pending = null; render(); }
  }
  async function helperAction(name, action, {autoSaved = false, installation = null} = {}) {
    const item = admin?.targets?.find((target) => target.name === name);
    if (!item || !dashboard.hasToken()) return;
    const state = helperState(item); if (state.pending) return;
    const revision = admin.revision;
    const expected = {target_generation: item.target_generation, target_config_fingerprint: item.target_config_fingerprint};
    const current = () => dashboard.hasToken() && helperStates.get(name) === state && admin?.targets?.some((target) => target.name === name && helperBinding(target) === state.binding);
    const render = () => { if (current()) updateHelperPanel(item); };
    interactionGeneration += 1;
    state.pending = action === "install" ? "confirm" : "health";
    if (action !== "install") { state.error = null; state.storage = null; state.title = "正在检查 Helper 状态与存储…"; state.detail = "正在连接这台设备，请稍候。"; }
    render();
    let installed = Boolean(installation?.installed);
    try {
      if (!helperIdentity(expected)) throw Object.assign(new Error("Target binding was not loaded"), {code: "helper_binding_unverified"});
      if (action === "install") {
        const accepted = await confirmAction(`向 ${name} 安装或更新 Helper？\n保存目录：${item.config.helper_dir || "~/.local/share/remote-mng"}\n用于断线后继续运行后台长任务并保存日志。现有任务记录会保留。`);
        if (!accepted || !current()) return;
        state.error = null; state.storage = null;
        state.pending = "install"; state.title = "正在安装 Helper…"; state.detail = "正在传送并检查脚本，请勿重复提交。"; render();
        const result = await dashboard.api("targets/" + encodeURIComponent(name) + "/helper/install", "POST", {expected_revision: revision, expected_target_generation: expected.target_generation});
        if (!current()) return;
        if (result.installed !== true) throw Object.assign(new Error("Install result was not confirmed"), {code: "helper_install_verification_failed"});
        installed = true; state.installResult = result;
        state.pending = "verify"; state.title = "安装完成，正在检查可用性…"; state.detail = "再次读取 Helper 和存储信息，确认安装结果。"; render();
      }
      const result = await dashboard.api("targets/" + encodeURIComponent(name) + "/health", "POST", {expected_revision: revision, expected_target_generation: expected.target_generation});
      if (!current()) return;
      if (!helperIdentity(result)) throw Object.assign(new Error("Helper response omitted target binding"), {code: "helper_binding_unverified"});
      if (!helperIdentityMatches(expected, result)) throw Object.assign(new Error("Helper response belongs to a changed target"), {code: "target_binding_changed"});
      if (result.protocol !== 1 || result.supported !== true || !Number.isFinite(result.free_bytes) || result.free_bytes < 0 || !Number.isFinite(result.used_bytes) || result.used_bytes < 0) throw Object.assign(new Error("Incomplete helper health result"), {code: "helper_protocol_error"});
      state.localResult = true; state.cached = false; state.checkedAt = result.checked_at || Date.now() / 1000; state.storage = result;
      if (result.execution) state.execution = result.execution;
      state.ignoreCache = false;
      const hasSpace = typeof result.space_ready === "boolean" ? result.space_ready : result.free_bytes >= (result.min_free_bytes || 0);
      state.status = result.storage_protocol !== 1 ? "outdated" : hasSpace ? "ready" : "space_low";
      state.title = installed ? "Helper 安装并验证成功" : "状态与存储检查完成";
      state.detail = hasSpace ? "可以提交后台长任务。状态和日志保存在设备上。" : "可用空间低于保留要求，新后台任务会被阻止。请清理已结束任务的日志或释放空间后重试。";
      state.message = hasSpace ? "" : "Helper 可读取，但剩余空间不足。";
      if (state.status === "outdated") { state.title = "Helper 需要更新"; state.message = "Helper 可读取，但不支持当前的日志存储协议。"; state.detail = "请更新 Helper 后重新检查，再提交新的后台任务。"; }
    } catch (error) {
      if (!current()) return;
      if (["target_binding_changed", "helper_binding_unverified"].includes(error.code)) {
        const invalidate = (entry, value) => {
          value.localResult = true; value.ignoreCache = true; value.cached = false; value.status = "unchecked";
          value.storage = null; value.installResult = null; value.checkedAt = 0;
          value.title = error.code === "target_binding_changed" ? "配置已变化 · 等待重新检查" : "设备信息待核实";
          value.message = helperProblem(error); value.detail = "未将本次返回结果用于确认 Helper 可用。不会自动重试远端操作。";
          value.error = {code: error.code, message: error.message}; updateHelperPanel(entry);
        };
        state.pending = "refresh"; invalidate(item, state);
        await dashboard.refreshOverview(); await refreshAdmin();
        if (!dashboard.hasToken()) return;
        const refreshed = admin?.targets?.find((entry) => entry.name === name);
        if (!refreshed) return;
        const replacement = helperState(refreshed);
        if (replacement === state || !replacement.pending && !replacement.localResult) { replacement.pending = null; invalidate(refreshed, replacement); }
        return;
      }
      state.localResult = true; state.cached = false; state.checkedAt = Date.now() / 1000; state.storage = null;
      if (error.details?.execution) state.execution = error.details.execution;
      state.status = error.code === "helper_not_installed" ? "missing" : "error";
      if (state.status === "missing" && action === "health" && !installed) {
        // Health reaches this result only after confirming the Shell. A
        // first-time device is ready for installation, not a failed detection.
        state.error = null; state.ignoreCache = false;
        state.title = autoSaved ? "自动识别已保存 · Helper 尚未安装" : "Helper 尚未安装";
        state.message = "已确认 Linux Shell，Helper 尚未安装。";
        state.detail = "需要后台任务时点击“安装 Helper”。普通终端和文件传输不需要安装 Helper。";
        return;
      }
      state.title = installed ? "安装后的检查未通过" : action === "install" ? "Helper 安装未完成" : "Helper 检查未完成";
      state.message = helperProblem(error); state.detail = installed ? "安装步骤已返回，但尚未确认可以使用。请按提示核对后重新检查状态。" : "这次操作未确认成功。请按上方提示处理后重试。";
      state.error = {code: error.code || "request_failed", message: error.message || String(error), ...(error.details ? {details: error.details} : {})};
    } finally {
      state.pending = null; render();
    }
  }

  function deviceSearchMatches(item, query, groupName) {
    const {config} = item;
    return !query || [item.name, item.display_name, config.host, window.rmgDeviceEndpoint?.(config), config.username, config.protocol, groupName]
      .some(value => String(value || "").toLowerCase().includes(query));
  }
  function revealDeviceCard(item) {
    const {name, config} = item;
    const query = ($("device-search")?.value || "").trim().toLowerCase();
    const id = deviceGroups?.member(name);
    const groupName = admin?.device_groups?.groups.length && deviceGroups?.groupName(id);
    if (!deviceSearchMatches(item, query, groupName)) $("device-search").value = "";
    if (deviceProtocol !== "all" && deviceProtocol !== (config.protocol || "ssh")) deviceProtocol = "all";
    renderDevices();
    deviceGroups?.reveal(id);
    return deviceRows.get(name)?.root;
  }
  let deviceProtocol = "all";
  const touchPointer = () => Boolean(window.matchMedia?.("(pointer: coarse)")?.matches);
  const narrowDeviceView = () => Boolean(window.matchMedia?.("(max-width: 760px)").matches);
  function selectDevice(subject, openNarrow = false, sourceRow = null) {
    // Only a live directory row can select an unavailable device for read-only details.
    if (sourceRow && deviceRows.get(subject.name) !== sourceRow) return;
    const current = sourceRow && deviceByName(subject.name);
    const item = current && !helperIdentity(current) ? current : reviewedDevice(subject);
    if (!item) return;
    const opensNarrow = openNarrow && narrowDeviceView() && $("device-workspace").dataset.deviceDetail !== "true";
    const previous = deviceRows.get(selectedDevice);
    const changed = selectedDevice !== item.name;
    if (opensNarrow) {
      deviceListScroll = $("device-list").scrollTop;
      devicePageScroll = window.scrollY;
    }
    if (changed) {
      closeDeviceMaintenance();
      selectedDevice = item.name;
    }
    deviceDetailActivated = true;
    if (openNarrow && narrowDeviceView()) $("device-workspace").dataset.deviceDetail = "true";
    // Selecting an existing row changes exactly two rows and the detail pane.
    // Keep the search field, scroll position and every other button intact.
    const row = deviceRows.get(item.name);
    if (!row) renderDevices();
    else {
      if (previous !== row) previous?.select(false);
      selectDeviceContext(selectedDevice);
      row.select(true);
      const target = overview?.targets?.find(entry => entry.name === item.name);
      updateDeviceRow(item, row, fullObservation(item, target));
      presentDevice(row, item, target);
    }
    if (opensNarrow) {
      window.scrollTo({top: 0});
      deviceRows.get(item.name)?.title.focus({preventScroll: true});
    }
    if (opensNarrow || changed) {
      const header = deviceRows.get(item.name)?.header;
      window.rmgMotion?.reveal(header?.querySelector?.(".device-workspace-identity") || header, opensNarrow ? "forward" : "content");
    }
  }
  document.addEventListener("rmg:show-target", async event => {
    if (!await navigate("devices")) return;
    const navigation = navigationGeneration;
    if (!await refreshAdmin() || navigation !== navigationGeneration) return;
    const item = reviewedDevice(event.detail);
    if (!item) return;
    revealDeviceCard(item); selectDevice(item, true);
    if (!event.detail?.resolve && !event.detail?.metrics) return;
    const report = fullObservation(item, overview?.targets?.find(value=>value.name===item.name))?.monitor?.summary;
    if(!overviewAvailable || !report) return;
    if(event.detail.resolve && report.recovery?.action===event.detail.resolve) {
      const channel=report.recovery.channel;
      await repairConnection(item,{...report,channel,state:report.channels[channel].state});
    }else if(event.detail.metrics && report.alerts?.length)window.rmgMonitor?.open(item);
  });
  $("device-workspace-back").addEventListener("click", () => {
    closeDeviceMaintenance();
    $("device-workspace").dataset.deviceDetail = "false";
    $("device-list").scrollTop = deviceListScroll;
    window.scrollTo({top: devicePageScroll});
    const row = deviceRows.get(selectedDevice);
    const visibleRow = row?.name.getClientRects?.().length;
    (visibleRow ? row.name : $("device-search")).focus({preventScroll: true});
    window.rmgMotion?.reveal(visibleRow ? row.root : $("device-search"), "back");
  });
  function selectedCommands() {
    if (!dashboard.hasToken() || !selectedDevice || $("device-editor-panel").hidden === false) return [];
    return deviceRows.get(selectedDevice)?.commands() || [];
  }
  dashboard.deviceCommands = selectedCommands;
  function buildDeviceDetails(card, item, inspection, {header, connection, actions, activityFacts, testConnection}) {
    const {config} = item;
    const auth = item.authentication || {};
    const passwordRef = config.password_ref;
    const savedPassword = passwordRef && credentialInfo(passwordRef);
    const directTelnet = config.protocol === "telnet" && !config.login_flow && !config.login_steps?.length;
    if (auth.state === "locked" || savedPassword?.locked) actions.append(actionButton("解锁密码", () => openVaultDialog("unlock")));
    const body = node("div", null, "device-workspace-content");
    const main = node("div", null, "device-workspace-sections");
    const fingerprintRoutes = item.import_requirements?.filter(r => r.kind === "host_key" &&
      connectionHostKeyRoutes(item.config).includes(r.route)).map(r => r.route) || [];
    const verifyFingerprint = fingerprintRoutes.length ? event => runButton(event.currentTarget,
      () => beginHostKeyReview(item, "", fingerprintRoutes.length === 1 ? fingerprintRoutes[0] : "")) : null;
    const pendingSetup = devicePackages?.setupPanel(item,
      event => runButton(event.currentTarget, () => editDevice(item)), verifyFingerprint);
    if (pendingSetup) main.append(pendingSetup);
    main.append(connection, activityFacts);
    if (inspection) main.append(inspection);
    const advanced = node("dialog", null, "device-details-dialog");
    advanced.setAttribute("aria-label", "设备操作 · " + deviceTitle(item.name));
    const advancedHeading = node("div", null, "dialog-heading");
    const closeAdvanced = () => {
      for (const child of [...advanced.querySelectorAll?.("dialog[open]") || []].reverse()) child.close();
      if (advanced.open) advanced.close();
    };
    advancedHeading.append(node("h2", "设备操作 · " + deviceTitle(item.name)), actionButton("关闭", closeAdvanced));
    dashboard.onBackdropClick?.(advanced, closeAdvanced);
    const common = node("div", null, "actions device-common-actions");
    const leaveTools = callback => () => {
      if (!reviewedDevice(item)) return;
      closeAdvanced();
      more.focus({preventScroll: true});
      return callback();
    };
    common.append(actionButton("编辑连接", leaveTools(() => editDevice(item))));
    const commands = [];
    function register(name, callback, glyph = "settings") {
      commands.push({name, glyph, hint:deviceTitle(item.name), async fn() {
        if (selectedDevice !== item.name || !dashboard.hasToken()) return;
        const current = reviewedDevice(item);
        if (!current) return;
        try { await callback(current); }
        catch (error) { if (selectedDevice === item.name) message("device-feedback", errorText(error), true); }
      }});
    }
    if (testConnection) register("测试连接", () => testConnection());
    const endpoints = item.password_endpoints || (!directTelnet && (passwordRef ||
      auth.state === "missing" && !config.client_keys?.length) ? ["login"] : []);
    for (const endpoint of endpoints) {
      if (!canUpdatePassword(item,endpoint)) continue;
      const account = passwordAccount(config,endpoint);
      if (!account) continue;
      const saved = endpoint === "login" ? savedPassword : credentialInfo(account.password_ref);
      const label = endpoint !== "login" ? "更新" + passwordLabels[endpoint] + "密码" :
        saved?.storage === "memory" && saved.available ? "记住 / 更新密码" : "更新密码";
      const update = current => openPasswordEditor(current,{endpoint});
      if (saved?.available === false && !saved.locked) {
        actions.append(actionButton(label, () => {
          const current = reviewedDevice(item);
          if (current) update(current);
        }));
      } else register(label,update);
    }
    const environment = window.rmgEnvironment?.devicePanel(item.name);
    if (environment) register("查看设备环境", () => openTools("environment"), "info");
    if (testConnection) register("完整诊断", startInspection);
    if (window.rmgMonitor) register("查看监测记录", current => window.rmgMonitor.open(current), "timeline");
    if (connectionHostKeyRoutes(item.config).length) register("核对 SSH 指纹", current => beginHostKeyReview(current, "", ""));
    if (devicePackages) register("导出此设备", () => devicePackages.openExport(item.name, $("term-palette-open")));
    const helper = node("div",null,"device-helper-context");
    const supportsJobs = config.allowed_actions?.includes("job") ?? true;
    const helperToggle = actionButton("后台任务与存储", () => setHelperOpen(helper.hidden), "quiet device-helper-toggle");
    helperToggle.hidden = helper.hidden = true;
    helperToggle.setAttribute("aria-expanded", "false");
    let helperRelevant = false;
    function setHelperOpen(open) {
      if (!supportsJobs || !reviewedDevice(item)) return;
      helper.hidden = !open;
      helperToggle.hidden = !open && !helperRelevant;
      helperToggle.setAttribute("aria-expanded", String(open));
      helperToggle.textContent = open ? "收起后台任务" : "后台任务与存储";
      const focus = helperToggle.hidden ? more : helperToggle;
      focus.scrollIntoView({block:"nearest"});
      focus.focus({preventScroll:true});
    }
    if (supportsJobs) {
      helper.append(helperPanel(item));
      register("后台任务 Helper", () => setHelperOpen(true));
      register("清理任务日志", current => {
        openDeviceMaintenance(current, "helper");
        $("helper-job-ids").focus({preventScroll: true});
      });
    }
    if (supportsJobs) main.append(helperToggle, helper);
    const launchTest = actionButton("运行交互测试", () => {
      if (reviewedDevice(item) && deviceCanRunTest(item)) {
        closeAdvanced();
        return openTesting({tab: "run", target: item.name});
      }
    });
    launchTest.hidden = !deviceCanRunTest(item);
    body.append(main);
    const openTools = (mode = "menu") => {
      const current = reviewedDevice(item);
      if (!current || activeDeviceTools?.dialog.open) return;
      const detail = mode === "environment" && environment;
      advanced.dataset.mode = mode;
      advanced.replaceChildren(advancedHeading, ...(detail ? [environment.element] : [common, configActions]));
      const title = (detail ? "设备环境 · " : "设备操作 · ") + deviceTitle(item.name);
      advancedHeading.children[0].textContent = title;
      advanced.setAttribute("aria-label", title);
      activeDeviceTools = {name: item.name, binding: loginBinding(current), dialog: advanced, close: closeAdvanced};
      $("device-tools-layer").append(advanced);
      advanced.showModal();
      if (!detail && more.getBoundingClientRect && window.innerWidth > 640) {
        const anchor = more.getBoundingClientRect(), rect = advanced.getBoundingClientRect();
        const top = anchor.bottom + rect.height + 16 < window.innerHeight ? anchor.bottom + 5 : anchor.top - rect.height - 5;
        advanced.style.setProperty("--menu-top", Math.max(10,top) + "px");
        advanced.style.setProperty("--menu-left", Math.max(10,Math.min(anchor.right - rect.width,window.innerWidth - rect.width - 10)) + "px");
      }
    };
    const more = actionButton("更多操作", () => openTools(), "quiet device-tools-trigger");
    more.setAttribute("aria-haspopup", "dialog");
    advanced.addEventListener("close", () => {
      if (advanced.open || activeDeviceTools?.dialog !== advanced) return;
      activeDeviceTools = null;
      if (card.isConnected) card.append(advanced);
      else {
        advanced.remove();
        if (currentView === "devices" && selectedDevice === item.name && dashboard.hasToken()) {
          deviceRows.get(item.name)?.details?.querySelector(".device-tools-trigger")?.focus({preventScroll: true});
        }
      }
    });
    actions.append(launchTest, more);
    const configActions = node("div", null, "actions device-config-actions");
    maintenanceActions(item, advanced, configActions);
    card.append(header, body, advanced);
    return {openTools:() => setHelperOpen(true), commands:() => commands, observe(observed, counts) {
      launchTest.hidden = !deviceCanRunTest(item);
      const check = observed?.inspection || observed?.last_check;
      environment?.observe(check);
      if (supportsJobs) {
        updateHelperPanel(item);
        const state = helperState(item);
        helperRelevant = Boolean(counts?.jobs || observed?.storage?.checked_at || state.pending ||
          ["ready", "space_low", "outdated"].includes(state.status));
        helperToggle.hidden = !helperRelevant && helper.hidden;
      }
    }};
  }
  function maintenanceActions(item, dialog, extra) {
    extra.append(actionButton("复制配置", () => {
      const current = reviewedDevice(item);
      if (!current) return;
      closeDeviceMaintenance();
      if (activeDeviceTools?.name === item.name) activeDeviceTools.close();
      return editDevice(current, true);
    }), actionButton("删除设备", () => {
      if (!reviewedDevice(item)) return;
      const tools = activeDeviceTools;
      const validate = () => currentView === "devices" && dashboard.hasToken() && deviceContext === item.name &&
        deviceContextBinding === tools.binding && loginBinding(item) === tools.binding &&
        deviceByName(item.name) && loginBinding(deviceByName(item.name)) === tools.binding;
      if (tools?.dialog !== dialog || !dialog.open || !validate()) return;
      tools.close();
      return previewChange("target.delete", {name: item.name, expected_revision: admin.revision}, "删除设备 " + item.name, (result) => {
        closeDeviceMaintenance();
        if (activeDeviceTools?.name === item.name) activeDeviceTools.close();
        const completed = result.cleanup?.local_complete ? "设备已移除，本地连接和临时资源已清理。" : "设备已移除，历史记录已保留。";
        message("device-feedback", completed + (result.unknown_records?.length ? "远端状态未核实；未停止远端程序。" : "远端业务文件和服务未做改动。"));
        $("add-device").focus({preventScroll: true});
      }, undefined, validate);
    }, "danger"));
  }

  function deviceSummary(observation) {
    const report = observation?.monitor?.summary;
    return overviewAvailable || !report ? report : {...report, recovery:null,primary_action:"terminal",state: report.enrolled ? "stale" : "unknown",
      state_label: report.enrolled ? "确认已过期" : "状态待确认", collection_deferred: null, local_sessions: null, system_logins: null, needs_attention: report.enrolled, alerts: []};
  }
  function updateDeviceRow(item, row, observed) {
    const summary = deviceSummary(observed);
    let login = loginResults.get(item.name);
    if (login && login.binding !== loginBinding(item)) login = null;
    // A newer terminal login supersedes its failed manual check. A successful
    // file listing, even on the same host, cannot clear a terminal error.
    if (login && !login.connected && !login.pending && summary?.channels?.terminal?.last_confirmed_at > login.completedAt) {
      loginResults.delete(item.name);
      login = null;
    }
    row.update(summary, login,
      overviewAvailable ? observed?.activity : null, observed);
  }
  function presentDevice(row, item, target) {
    const pane = $("device-workspace-detail");
    pane.hidden = false;
    $("device-workspace-empty").hidden = Boolean(row || !admin.targets.length);
    if (pane.children[0] !== row?.details) pane.replaceChildren(...(row ? [row.details] : []));
    deviceActivities?.attach?.(row?.status);
    if (deviceDetailActivated && row && helperIdentity(item)) loadDeviceDetails(item, target);
  }
  function appendDeviceRows(container, rows) {
    // Keep every result reachable by Tab and browser find. Chromium can skip
    // layout and paint for offscreen ranges without a second scroll model.
    const batch = 24;
    let index = 0;
    if (rows.length >= 4 * batch) {
      for (; index + batch <= rows.length; index += batch) {
        const range = node("div", null, "device-range");
        range.append(...rows.slice(index, index + batch));
        container.append(range);
      }
    }
    container.append(...rows.slice(index));
  }
  function renderDevices({filterOnly = false} = {}) {
    const canUndo = deviceUndoChecks.get($("device-update")?.lastElementChild);
    if (canUndo && !canUndo()) dashboard.dismissSuccess?.();
    devicePackages?.availability();
    let closedStaleTools = false;
    if (activeDeviceTools?.dialog.open) {
      const current = deviceByName(activeDeviceTools.name);
      if (!current || loginBinding(current) !== activeDeviceTools.binding) {
        activeDeviceTools.close();
        closedStaleTools = true;
      }
    }
    const list = $("device-list");
    const query = ($("device-search")?.value || "").trim().toLowerCase();
    const protocols = new Set(admin.targets.map(item => item.config.protocol || "ssh"));
    if (protocols.size < 2) deviceProtocol = "all";
    const protocol = deviceProtocol;
    $("device-protocol-options").hidden = protocols.size < 2;
    for (const option of ["all", "ssh", "telnet"]) $("device-filter-" + option).setAttribute("aria-pressed", String(option === protocol));
    window.rmgMotion?.segment?.($("device-protocol-options"));
    const observations = new Map((overview?.targets || []).map(t => [t.name, t]));
    const urgent = item => {
      const summary = deviceSummary(fullObservation(item, observations.get(item.name)));
      return Boolean(summary?.needs_attention || summary?.alerts?.length);
    };
    const grouped = Boolean(deviceGroups && admin.device_groups?.groups.length);
    const groupNames = new Map((admin.device_groups?.groups || []).map(group => [group.id, group.name]));
    const matched = (admin.targets || []).filter(item => (protocol === "all" || (item.config.protocol || "ssh") === protocol) &&
      deviceSearchMatches(item, query, grouped ? groupNames.get(deviceGroups.member(item.name)) || "未分组" : ""));
    const total = admin.targets.length, attention = admin.targets.filter(urgent).length;
    const count = (matched.length === total ? total : matched.length + " / " + total) + (grouped ? " 个连接" : " 台设备") + (attention ? " · " + attention + (grouped ? " 个需关注" : " 台需关注") : "");
    updateText($("device-count"), count);
    $("device-clear-filters").hidden = !query && protocol === "all";
    $("device-list-empty").hidden = Boolean(total);
    const previousFocus = document.activeElement;
    const focusedRow = list.contains(previousFocus) && previousFocus?.closest?.("[data-device-name]")?.dataset.deviceName;
    if (!deviceByName(selectedDevice)) {
      selectedDevice = (matched[0] || admin.targets[0])?.name ?? null;
      deviceDetailActivated = false;
      $("device-workspace").dataset.deviceDetail = "false";
      closeDeviceMaintenance();
    }
    if (maintenanceMode !== "hostkey") selectDeviceContext(selectedDevice || "");
    if (closedStaleTools) message("device-feedback", "设备配置已变更，请核对后重新打开更多操作。", true);
    const sameData = renderedDevices?.targets === admin.targets && renderedDevices.groups === admin.device_groups;
    const refreshRows = !filterOnly || !sameData;
    let rebuild = !renderedDevices || renderedDevices.groups?.revision !== admin.device_groups?.revision ||
      matched.length !== renderedDevices.matched.length ||
      matched.some((item, i) => item.name !== renderedDevices.matched[i].name) ||
      grouped && (renderedDevices.query !== query || renderedDevices.protocol !== protocol);
    if (refreshRows) {
      // Key by the reviewed identity as well as the display name. A new host
      // with the same alias must never inherit the old row's actions.
      const names = new Set(admin.targets.map(item => item.name));
      inspections?.prune();
      for (const name of deviceRows.keys()) if (!names.has(name)) { deviceRows.delete(name); deviceRowKeys.delete(name); }
      for (const name of deviceDetails.keys()) if (!names.has(name)) deviceDetails.delete(name);
      for (const name of loginResults.keys()) if (!names.has(name)) loginResults.delete(name);
      for (const name of helperStates.keys()) if (!names.has(name)) { helperStates.delete(name); helperPanels.delete(name); }
      for (const item of admin.targets) {
        const groupId = grouped ? deviceGroups.member(item.name) : "";
        const groupLabel = groupId ? groupNames.get(groupId) : "";
        const key = JSON.stringify([item, groupLabel, helperBinding(item, observations.get(item.name) || null)]);
        if (deviceRowKeys.get(item.name) === key) continue;
        rebuild = true;
        const row = window.rmgDeviceRow({item, actionable:Boolean(helperIdentity(item)), groupLabel,
          groupPicker: deviceGroups?.picker, node, button: actionButton,
          rename: (title, focus, previous) => renameDevice(item, title, focus, false, previous),
          openActivity: (subject, kind, trigger) => {
            const current = reviewedDevice(subject);
            if (current?.target_generation) deviceActivities?.open(current, kind, trigger);
          },
          openDetails: () => selectDevice(item, true, row), buildDetails: (box, sections) => buildDeviceDetails(box, item, inspections?.mount(item), sections),
          test: () => testDevice(item), terminal: () => prepareTerminal(item), terminalLabel: () => terminalShortcutLabel(item),
          ownedTest: async id => {
            if (reviewedDevice(item)) await openTestRecord(id);
          },
          files: trigger => helperIdentityMatches(item,deviceByName(item.name)) && document.dispatchEvent(new CustomEvent("rmg:files-target", {
            detail: {target: item.name, trigger, target_generation: item.target_generation,
              target_config_fingerprint: item.target_config_fingerprint, restoreFocus: () => {
                const row = deviceRows.get(item.name);
                if (currentView !== "devices" || !helperIdentityMatches(item, deviceByName(item.name))) return $("page-heading");
                return row?.details?.querySelector('button[aria-haspopup="dialog"]:not([hidden])') || row?.name;
              }},
          })),
          recoverLogin: login => recoverLogin(item, login),
          openLoginDetails: login => {
            const current = reviewedDevice(item);
            if (!current || loginResults.get(current.name) !== login || login.binding !== loginBinding(current)) return;
            openDeviceMaintenance(current, "result");
            renderLoginDetails(current, login);
          }});
        deviceRows.set(item.name, row); deviceRowKeys.set(item.name, key);
      }
    }
    const selected = deviceRows.get(selectedDevice);
    if (refreshRows) {
      for (const item of admin.targets) {
        const row = deviceRows.get(item.name);
        row.select(row === selected);
        updateDeviceRow(item, row, fullObservation(item, observations.get(item.name)));
      }
      presentDevice(selected, deviceByName(selectedDevice), observations.get(selectedDevice));
    }
    if (rebuild) {
      list.replaceChildren();
      deviceGroups?.layout(list, matched, urgent, query, protocol, true);
      if ((query || protocol !== "all") && !matched.length && !deviceGroups?.panels.size) {
        list.append(node("p", "没有匹配的设备。", "empty"));
      }
      const buckets = new Map();
      for (const item of matched) {
        const container = grouped ? deviceGroups.panels.get(deviceGroups.member(item.name)).body : list;
        if (!buckets.has(container)) buckets.set(container, []);
        buckets.get(container).push(deviceRows.get(item.name).root);
      }
      for (const [container, rows] of buckets) appendDeviceRows(container, rows);
      if (filterOnly) {
        if (deviceGroups) deviceGroups.firstResult();
        else list.scrollTop = 0;
      }
    } else if (refreshRows) deviceGroups?.layout(list, matched, urgent, query, protocol, false);
    renderedDevices = {targets:admin.targets, groups:admin.device_groups, matched, query, protocol};
    // A filtered-out device must not leave live action buttons beside a
    // different result. Retain its detail so clearing the filter restores it.
    const pane = $("device-workspace-detail");
    const outside = selected && !matched.some(item => item.name === selectedDevice);
    pane.hidden = Boolean(outside);
    $("device-workspace-empty").hidden = !outside || !matched.length;
    if (outside && matched.length) {
      const keyboard = document.activeElement === $("device-search") && !touchPointer();
      const hint = matched.length === 1 && keyboard ? "按回车查看 " + (matched[0].display_name || matched[0].name) : "选择左侧设备查看详情";
      updateText($("device-workspace-empty"), hint);
    }
    if (focusedRow && previousFocus !== document.activeElement) {
      const row = deviceRows.get(focusedRow);
      if (row && list.contains(row.name)) row.name.focus({preventScroll: true});
    } else if (previousFocus && previousFocus !== document.activeElement && pane.contains(previousFocus)) previousFocus.focus({preventScroll: true});
  }
  function updateDeviceContext() {
    const item = admin?.targets?.find((target) => target.name === $("manage-target").value);
    const name = item?.name || null;
    const bound = item && loginBinding(item);
    // The verified pin changes the configuration fingerprint. Keep the user's
    // review alive until its receipt has been matched against the fresh binding.
    if (hostKeyReview?.saving && deviceContext === name) return;
    if (deviceContext !== name || deviceContextBinding !== bound) {
      closeDeviceMaintenance();
      deviceContext = name; deviceContextBinding = bound; deviceCheckGeneration += 1;
      hostKeyReview = null;
      $("helper-job-ids").value = "";
      $("device-action-result").replaceChildren(); message("device-feedback");
    }
    if ($("manage-target-title")) $("manage-target-title").textContent = item ? "设备维护 · " + item.name : "设备维护";
    if ($("manage-target-address")) $("manage-target-address").textContent = item ? `${(item.config.protocol || "ssh").toUpperCase()} · ${item.config.host}:${item.config.port || (item.config.protocol === "telnet" ? 23 : 22)}` : "请先选择设备";
    if ($("helper-locate")) $("helper-locate").disabled = !item;
  }
  function selectDeviceContext(name) { $("manage-target").value = name; updateDeviceContext(); }
  const hostKeyRoutes = {"target": "target", "jump": "jump", "transfer": "transfer", "transfer-jump": "transfer.jump"};
  function fileJump(config) {
    if (config.transfer && Object.hasOwn(config.transfer, "jump")) return config.transfer.jump;
    if (config.protocol !== "telnet" && !config.login_flow && !config.login_steps?.length) return config.jump;
  }
  function connectionHostKeyRoutes(config, channel) {
    const ssh = (config.protocol || "ssh") === "ssh";
    const terminal = ssh ? ["target", ...(config.jump ? ["jump"] : [])] : [];
    const independentFile = !ssh || config.login_flow || config.login_steps?.length;
    const file = config.transfer && (!independentFile || config.transfer.host) ?
      ["transfer", ...(fileJump(config) ? ["transfer.jump"] : [])] :
      independentFile ? [] : terminal;
    return channel === "file" ? file : channel === "terminal" ? terminal : [...new Set([...terminal, ...file])];
  }
  function showHostKeyEndpoints(routes, channel = "") {
    $("hostkey-maintenance").dataset.channel = channel;
    $("hostkey-options").hidden = routes.length < 2;
    $("probe-hostkey").hidden = !routes.length;
    for (const [key, value] of Object.entries(hostKeyRoutes)) $("hostkey-" + key).hidden = !routes.includes(value);
    setHostKeyEndpoint(routes[0] || "");
  }
  function setHostKeyEndpoint(route) {
    if ($("hostkey-endpoint").value !== route) clearHostKeyReview();
    $("hostkey-endpoint").value = route;
    for (const [key, value] of Object.entries(hostKeyRoutes)) $("hostkey-" + key).setAttribute("aria-pressed", String(value === route));
  }
  function openDeviceMaintenance(subject, mode) {
    const item = reviewedDevice(subject);
    if (!item) return;
    selectDeviceContext(item.name);
    maintenanceMode = mode;
    maintenanceGeneration += 1;
    $("hostkey-maintenance").hidden = mode !== "hostkey";
    $("helper-maintenance").hidden = mode !== "helper";
    if (mode !== "result") $("device-action-result").replaceChildren();
    if (mode === "hostkey") $("manage-target-title").textContent = "核对主机身份 · " + deviceTitle(item.name);
    const dialog = $("device-maintenance");
    if (!dialog.open) dialog.showModal();
  }
  function closeDeviceMaintenance() {
    const dialog = $("device-maintenance");
    if (dialog.open) dialog.close();
    resetDeviceMaintenance();
  }
  function resetDeviceMaintenance() {
    maintenanceMode = null;
    maintenanceGeneration += 1;
    clearHostKeyReview();
  }
  function maintenanceContext(item, mode) {
    const generation = maintenanceGeneration, binding = loginBinding(item);
    return () => {
      const current = deviceByName(item.name);
      return maintenanceGeneration === generation && maintenanceMode === mode && $("device-maintenance").open &&
        currentView === "devices" && dashboard.hasToken() && deviceContext === item.name && current && loginBinding(current) === binding;
    };
  }
  async function repairConnection(subject, report) {
    const item = reviewedDevice(subject);
    if (!item) return;
    const file = report.channel === "file";
    if (report.state === "trust_required") {
      const route = report.channels?.[file ? "file" : "terminal"]?.error?.route;
      return beginHostKeyReview(item, file ? "file" : "terminal", route);
    }
    const route = report.channels?.[report.channel]?.error?.route;
    if (["jump", "transfer.jump"].includes(route)) {
      if (file && !fileJump(item.config)) return;
      if (file && item.config.transfer?.jump) {
        const hop = item.config.transfer.jump;
        if (credentialInfo(hop.password_ref)?.locked) return openVaultDialog("unlock");
        if (!await repairLogin(item,"file","authentication_failed",route)) {
          dashboard.notice("请在本机核对文件跳板机 " + hop.host + " 的" +
            (hop.password_env ? "密码环境变量。" : "密钥配置。"), "error");
        }
        return;
      }
      if (await editDevice(item)) { openDeviceAdvanced("device-route-options"); $("device-jump-auth").focus(); }
      return;
    }
    if (file && item.config.transfer) {
      if (credentialInfo(item.config.transfer?.password_ref)?.locked) return openVaultDialog("unlock");
      if (!await editDevice(item)) return;
      openDeviceAdvanced("device-transfer-options");
      $(item.config.transfer ? "device-transfer-auth" : "device-transfer-mode").focus();
      return;
    }
    if (item.authentication?.state === "locked") return openVaultDialog("unlock");
    if (item.config.password_ref && canUpdatePassword(item,"login")) return openPasswordEditor(item);
    return editDevice(item);
  }
  const terminalDevices = () => (admin?.targets || []).filter(item =>
    helperIdentity(item) && (item.config.allowed_actions?.includes("session") ?? true));
  function terminalPickerPage(settings) {
    const changed = $("session-opening-devices").hidden !== settings;
    $("session-opening-devices").hidden = settings;
    $("session-opening-advanced").hidden = !settings;
    if (changed && $("session-opening").open) {
      window.rmgMotion?.reveal($(settings ? "session-opening-advanced" : "session-opening-devices"), settings ? "forward" : "back");
    }
  }
  let terminalDraftVersion = 0;
  function editTerminalDraft() {
    terminalDraftVersion++;
    renderOpening();
  }
  function resetTerminalDraft() {
    terminalDraftVersion++;
    $("session-command").value = "";
    $("session-profile").value = "";
    terminalPickerPage(false);
  }
  function requireTerminalSelection() {
    terminalTarget = null;
    terminalNeedsSelection = true;
    resetTerminalDraft();
    $("session-target").value = "";
    message("session-open-error", "设备配置已变化，请核对地址并重新选择设备。", true);
    renderTerminalDevices();
    renderTerminalProfiles();
    renderOpening();
  }
  function renderTerminalChoices(id, inputId, name, entries, changed) {
    const list = $(id), selected = $(inputId).value, signature = stringify(entries);
    if (terminalChoiceSignatures.get(id) !== signature) {
      terminalChoiceSignatures.set(id, signature);
      const previous = document.activeElement;
      const focusValue = list.contains(previous) ? previous?.value : null;
      const rows = entries.map(({value, label, detail, state, tone}) => {
        const row = node("label", null, "terminal-open-choice");
        if (name === "device") row.dataset.sessionDevice = value;
        const radio = node("input");
        radio.type = "radio";
        radio.name = "session-open-" + name;
        radio.value = value;
        radio.addEventListener("change", () => {
          if (!radio.checked) return;
          $(inputId).value = value;
          changed();
          row.scrollIntoView({block: "nearest"});
        });
        const caption = node("span", null, "terminal-open-caption");
        caption.append(node("strong", label));
        if (detail) caption.append(node("small", detail, "small"));
        row.append(radio, caption);
        if (state) row.append(node("span", state, "device-state " + tone));
        return row;
      });
      list.replaceChildren(...rows);
      rows.map(row => row.firstChild).find(row => row.value === focusValue)?.focus({preventScroll: true});
    }
    for (const row of list.children) row.firstChild.checked = row.firstChild.value === selected;
  }
  function revealTerminalChoice(reset = true) {
    const list = $($("session-opening-devices").hidden ? "session-profile-choices" : "session-device-choices");
    const selected = Array.from(list.children).find(row => row.firstChild.checked);
    if (selected) selected.scrollIntoView({block: "nearest"});
    else if (reset) list.scrollTop = 0;
  }
  window.addEventListener("resize", () => {
    if ($("session-opening").open) revealTerminalChoice(false);
  });
  function renderTerminalDevices(devices = terminalDevices()) {
    if (!$("session-opening").open) return;
    const query = $("session-target-search").value.trim().toLowerCase();
    const observed = new Map((overviewAvailable ? overview?.targets || [] : []).map(item => [item.name, item]));
    const entries = devices.filter(item => deviceSearchMatches(item, query, "")).map(item => {
      const report = fullObservation(item, observed.get(item.name))?.monitor?.summary;
      return {value: item.name, label: item.display_name || item.name,
        detail: (item.config.protocol || "ssh").toUpperCase() + " · " + window.rmgDeviceEndpoint(item.config),
        state: report?.state_label || "状态待确认",
        tone: report?.needs_attention ? "warn" : report?.state === "online" ? "ok" : "neutral"};
    });
    $("session-opening-search").hidden = Boolean(admin && devices.length <= 1 && !query &&
      document.activeElement !== $("session-target-search"));
    message("session-target-note", !admin ? "正在读取设备…" :
      !devices.length ? (admin.targets.length ? "暂无启用终端连接的设备。" : "还没有设备。") :
      !entries.length ? "没有匹配的设备。" : "");
    renderTerminalChoices("session-device-choices", "session-target", "device", entries, terminalDeviceChanged);
  }
  function renderTerminalProfiles() {
    if (!$("session-opening").open) return;
    const entries = (admin?.profiles || []).map(profile => ({value: profile.name, label: profile.name}));
    if (entries.length) entries.unshift({value: "", label: "普通终端"});
    renderTerminalChoices("session-profile-choices", "session-profile", "profile", entries, editTerminalDraft);
  }
  // Store no hostname, credentials, startup command, profile or control token.
  // A replacement or a configuration change invalidates this shortcut.
  let lastDestination = window.rmgTerminalKit?.loadPreference?.("destination", null);
  function suggestedTerminal(devices) {
    if (terminalNeedsSelection) return null;
    if (devices.length === 1) return devices[0];
    return devices.find(item => helperIdentityMatches(item, lastDestination));
  }
  function refreshTerminalTargets() {
    const devices = terminalDevices();
    if (terminalTarget) {
      const current = devices.find(item => item.name === terminalTarget.name);
      if (!current || loginBinding(terminalTarget) !== loginBinding(current)) requireTerminalSelection();
    }
    $("session-target").value = terminalTarget?.name || suggestedTerminal(devices)?.name || "";
    terminalTarget = deviceByName($("session-target").value) || null;
    const profile = $("session-profile");
    if (profile.value && !admin?.profiles?.some(item => item.name === profile.value)) profile.value = "";
    renderTerminalDevices(devices);
    renderTerminalProfiles();
    renderOpening();
  }
  function terminalDeviceChanged() {
    resetTerminalDraft();
    terminalTarget = terminalDevices().find(item => item.name === $("session-target").value) || null;
    terminalNeedsSelection = !terminalTarget;
    if (!pendingOpen) message("session-open-error");
    renderTerminalDevices();
    renderTerminalProfiles();
    renderOpening();
  }
  function openingTarget() {
    // A search can hide the previous selection without discarding its draft.
    // The settings page and form submission must honor the same filter.
    const query = $("session-target-search").value.trim().toLowerCase();
    return terminalTarget && deviceSearchMatches(terminalTarget, query, "") ? terminalTarget : null;
  }
  function showTerminalPicker({settings = false, focus} = {}) {
    clearTabRepair();
    if (!dashboard.hasToken()) return false;
    message("session-connect-progress");
    const dialog = $("session-opening");
    if (!dialog.open) {
      $("session-target-search").value = "";
      $("session-opening-devices").style.height = "";
      dialog.showModal();
      terminalOpeningRevision++;
    }
    terminalPickerPage(settings);
    refreshTerminalTargets();
    const initial = pendingOpen ? "session-open-retry" : touchPointer() ? "session-opening-title" :
      !$("session-opening-search").hidden ? "session-target-search" :
      $("session-open-submit").disabled ? "session-open-close" : "session-open-submit";
    $(focus || initial).focus({preventScroll: true});
    revealTerminalChoice();
    return true;
  }
  function closeTerminalPicker(restore = true) {
    const dialog = $("session-opening");
    if (!dialog.open) return;
    terminalOpeningRevision++;
    dialog.close();
    if (restore && currentView === "sessions" && ownsSession()) directTerminal?.focus();
  }
  async function readTerminalPickerDevices() {
    const revision = terminalOpeningRevision;
    const retry = $("session-devices-retry");
    retry.disabled = true;
    try {
      const ready = await refreshAdmin();
      if (!$("session-opening").open || terminalOpeningRevision !== revision) return;
      if (ready && document.activeElement === retry) {
        const fallback = $("session-open-submit").disabled ? "session-open-close" : "session-open-submit";
        $(touchPointer() ? "session-opening-title" : $("session-opening-search").hidden ? fallback : "session-target-search").focus({preventScroll: true});
      }
      retry.hidden = ready;
      message("session-device-read-error", ready ? "" : "未能读取设备，请重试。", !ready);
    } finally {
      if (terminalOpeningRevision === revision) retry.disabled = false;
    }
  }
  function openPicker() {
    const current = reviewedTerminal();
    if (current && !needsPicker()) {
      // A cancelled choice never retargets the next launch.
      $("session-target").value = current.name;
      terminalDeviceChanged();
    }
    if (showTerminalPicker()) void readTerminalPickerDevices();
  }
  function reviewedTerminal() {
    const item = terminalDevices().find(device => device.name === sessionRecord?.target);
    return item && helperIdentityMatches(sessionRecord, item) ? item : null;
  }
  function needsPicker() {
    return pendingOpen || terminalNeedsSelection || $("session-command").value || $("session-profile").value;
  }
  function clearTabRepair() {
    const status = $("term-open-repair");
    if (!status || status.hidden) return;
    if (status.contains(document.activeElement)) $("session-open-picker").focus({preventScroll:true});
    status.hidden = true;
    status.replaceChildren();
  }
  function offerTabRepair(label, description, recover) {
    const status = $("term-open-repair");
    const action = actionButton("", recover);
    action.setAttribute("aria-label", label);
    action.title = description + " · " + label;
    action.append(window.rmgTerminalKit.icon("fail"), node("span",label));
    status.replaceChildren(action);
    status.hidden = false;
    window.rmgMotion?.reveal(action, "status");
    return action;
  }
  async function newTerminal(item) {
    if (keyWait?.opening) return keyWait.finish(false);
    if (!item || needsPicker()) return openPicker();
    if (blockingInput() && directTerminal?.pending(activeSession)) {
      if (!await waitForKeys(true)) return;
      if (!helperIdentityMatches(item, reviewedTerminal()) || needsPicker()) return openPicker();
    }
    if (blockingInput()) return sessionNotice("命令正在发送，当前终端仍保持连接。");
    terminalTarget = item;
    $("session-target").value = item.name;
    $("session-target-search").value = "";
    message("session-open-error");
    message("session-connect-progress");
    await openSession();
  }
  $("session-open-picker").addEventListener("click", event => {
    const current = reviewedTerminal();
    if (!event.shiftKey && current && !needsPicker() && $("session-open-picker").parentElement === $("term-tab-add")) {
      return newTerminal(current);
    }
    openPicker();
  });
  $("term-reconnect")?.addEventListener("click", () => newTerminal(reviewedTerminal()));
  $("session-devices-retry").addEventListener("click", readTerminalPickerDevices);
  $("session-open-close").addEventListener("click", closeTerminalPicker);
  $("session-opening").addEventListener("cancel", event => { event.preventDefault(); closeTerminalPicker(); });
  dashboard.onBackdropClick?.($("session-opening"), closeTerminalPicker);
  $("session-target-search").addEventListener("input", event => {
    // Keep the search field and actions still while the result count changes.
    const page = $("session-opening-devices");
    if (!event.target.value.trim()) page.style.height = "";
    else if (!page.style.height) page.style.height = page.getBoundingClientRect().height + "px";
    renderTerminalDevices();
    renderOpening();
    if (!page.style.height) revealTerminalChoice();
    else $("session-device-choices").scrollTop = 0;
  });
  $("session-target-search").addEventListener("keydown", event => {
    if (event.isComposing || event.defaultPrevented) return;
    if (event.key === "Enter") {
      event.preventDefault();
      const rows = $("session-device-choices").children;
      if (event.repeat || rows.length !== 1 || pendingOpen || !$("session-target-search").value.trim()) return;
      const radio = rows[0].firstChild;
      // Search can select a unique match. Connecting always takes a separate action.
      if (!radio.checked && ($("session-command").value || $("session-profile").value)) return;
      if (!radio.checked) radio.click();
      if (radio.checked) radio.focus({preventScroll: true});
    }
    if (event.key === "Escape") { event.preventDefault(); closeTerminalPicker(); }
  });
  $("session-target").addEventListener("change", terminalDeviceChanged);
  $("session-open-settings").addEventListener("click", () => {
    if (!openingTarget()) return;
    terminalPickerPage(true);
    renderOpening();
    $("session-open-settings-title").focus({preventScroll: true});
    revealTerminalChoice();
  });
  $("session-open-settings-back").addEventListener("click", () => {
    terminalPickerPage(false);
    renderOpening();
    $("session-open-settings").focus({preventScroll: true});
    revealTerminalChoice();
  });
  $("session-command").addEventListener("input", editTerminalDraft);
  document.addEventListener("rmg:before-view-change", event => {
    if (event.detail.view === "sessions") { clearTabRepair(); closeTerminalPicker(); }
  });
  document.addEventListener("rmg:console-lock", () => {
    clearTabRepair();
    closeTerminalPicker();
    resetTerminalDraft();
    message("session-connect-progress");
    message("session-open-error");
  });
  function canReuseTerminal(target) {
    return Boolean(activeSession && sessionRecord?.state === "open" && !sessionRecord.disconnect && !sessionRecord.unverified && sessionRecord.target === target.name &&
      helperIdentityMatches(sessionRecord, target));
  }
  function lastOwnedTerminal(target) {
    // Only this page's own most recently used plain shell is a shortcut.
    // selectLinkedSession observes it again before enabling any input.
    const parked = Array.from(backgroundLeases).reverse();
    for (const [id, beat] of parked) {
      const item = sessionPage?.active?.find(row => row.id === id);
      if (item?.shared && item.state === "open" && !item.disconnect && item.target === target.name &&
          item.control_changed_at === beat.lease && helperIdentityMatches(item, target)) return id;
    }
  }
  function terminalShortcutLabel(target) {
    if (pendingOpen || $("session-open-submit").getAttribute("aria-busy") === "true" ||
        $("session-command").value || $("session-profile").value ||
        !canReuseTerminal(target) && (!helperIdentity(target) || sessionHasUnfinishedWork())) return "准备终端";
    return "打开终端";
  }
  dashboard.terminalShortcutLabel = terminalShortcutLabel;
  let preparingTerminals = 0;
  async function prepareTerminal(subject) {
    // Navigation starts an asynchronous session refresh. Don't let an older
    // shared terminal win that race against an explicit device selection.
    preparingTerminals++;
    try {
      await prepareSelectedTerminal(subject);
    } finally {
      preparingTerminals--;
    }
  }
  async function prepareSelectedTerminal(subject) {
    const expected = typeof subject === "string" ? deviceByName(subject) : subject;
    if (!helperIdentity(expected) && (expected || typeof subject !== "string")) return;
    if (!await navigate("sessions")) return;
    const navigation = navigationGeneration, previousSession = activeSession, opener = document.activeElement;
    if (!await refreshAdmin() || navigation !== navigationGeneration || activeSession !== previousSession ||
        document.activeElement !== opener && document.activeElement !== document.body) return;
    const current = deviceByName(typeof subject === "string" ? subject : expected?.name);
    message("session-connect-progress");
    if (!helperIdentity(current) || expected && !helperIdentityMatches(expected, current)) {
      requireTerminalSelection();
      showTerminalPicker(); return;
    }
    if (current.config.allowed_actions && !current.config.allowed_actions.includes("session")) {
      message("session-connect-progress", "这台设备未启用终端连接。", true);
      return;
    }
    const submit = $("session-open-submit");
    if (pendingOpen || submit.getAttribute("aria-busy") === "true") {
      showTerminalPicker();
      return;
    }
    const command = $("session-command").value, profile = $("session-profile").value;
    if (command || profile) {
      showTerminalPicker({settings: true, focus: command ? "session-command" : "session-open-settings-title"});
      const intended = terminalTarget;
      message("session-open-error", "有尚未提交的终端设置，已保留当前设备与输入。");
      $("session-open-error").append(actionButton("放弃草稿并打开 " + current.name, async () => {
        const accepted = await confirmAction("放弃当前未提交的终端设置并连接 " + current.name + "？",
          {acceptLabel: "放弃草稿并连接"});
        const sameDraftTarget = terminalTarget?.name === intended?.name &&
          (!intended || helperIdentityMatches(terminalTarget, intended));
        if (!accepted || navigation !== navigationGeneration || !sameDraftTarget || !dashboard.hasToken() ||
            $("session-command").value !== command || $("session-profile").value !== profile || !reviewedDevice(current)) return;
        resetTerminalDraft();
        await prepareTerminal(current);
      }));
      return;
    }
    if (canReuseTerminal(current)) {
      closeTerminalPicker();
      await selectLinkedSession(activeSession);
      return;
    }
    const previous = !sessionHasUnfinishedWork() && lastOwnedTerminal(current);
    if (previous) {
      closeTerminalPicker();
      await selectLinkedSession(previous);
      return;
    }
    terminalNeedsSelection = false;
    terminalTarget = current;
    $("session-target").value = current.name;
    message("session-open-error");
    if (!expected || sessionHasUnfinishedWork()) {
      showTerminalPicker({focus: "session-open-submit"});
      if (expected) message("session-open-error","正在使用的终端仍可继续。准备好后，点击“打开终端”连接 " + current.name + "。");
      if (submit.disabled) $("session-target-search").focus({preventScroll: true});
      return;
    }
    $("session-target-search").value = "";
    await openSession(false, {preserveWork: true});
  }
  function loginBinding(item) { return JSON.stringify(helperIdentity(item) || item.config); }
  function loginFailure(item, failure) {
    const code = failure?.code, diagnostic = failure?.details?.diagnostic;
    const route = diagnostic?.route || "target";
    const endpoint = route === "jump" ? item.config.jump : item.config;
    const address = endpoint?.host ? endpoint.host + ":" + (endpoint.port || (endpoint.protocol === "telnet" ? 23 : 22)) : "";
    if (["host_key_untrusted", "host_key_changed", "host_key_mismatch"].includes(code) && item.config.protocol === "ssh" && ["target", "jump"].includes(route)) {
      return {outcome: "SSH 主机身份未通过验证", reason: (route === "jump" ? "跳板 " : "目标 ") + address,
        actionLabel: "核对 SSH 指纹", recovery: "host_key", route};
    }
    if (["credential_locked", "vault_locked"].includes(code)) {
      return {outcome: "已保存的密码需要解锁", actionLabel: "解锁并重新测试", recovery: "unlock"};
    }
    if (["authentication_failed", "credential_locked", "credential_missing", "login_failed", "login_required"].includes(code)) {
      return {outcome: "登录认证未通过", reason: (route === "jump" ? "跳板 " : "") + address,
        actionLabel: "检查登录信息", recovery: "authentication", route};
    }
    const network = {dns_failed: "地址解析失败", connection_refused: "端口拒绝连接", timeout: "连接超时",
      connection_timeout: "连接超时", connection_lost: "连接中断", proxy_unreachable: "代理不可达",
      connection_failed: "连接失败", network_error: "网络连接失败"};
    if (network[code] || code === "transport_error") {
      return {outcome: network[code] || "连接未完成",
        reason: [address, diagnostic?.stage === "host_key" ? "SSH 握手未完成" : ""].filter(Boolean).join(" · "),
        actionLabel: "重新测试连接", recovery: "retry"};
    }
    return {outcome: code === "target_binding_changed" ? "设备配置已变更" : diagnostic ? "登录未通过" : "结果待确认",
      reason: failure ? errorText(failure) : "未取得登录测试结果。"};
  }
  async function recoverLogin(subject, login) {
    const item = reviewedDevice(subject);
    if (!item || loginResults.get(item.name) !== login || login.binding !== loginBinding(item)) return;
    if (login.recovery === "unlock") {
      if (await openVaultDialog("unlock")) await testDevice(item);
    } else if (login.recovery === "host_key") {
      await beginHostKeyReview(item, "terminal", login.route);
    } else if (login.recovery === "authentication" && login.route === "jump") {
      if (!await editDevice(item)) return;
      openDeviceAdvanced("device-route-options"); $("device-jump-auth").focus();
    } else if (login.recovery === "authentication") {
      await repairConnection(item, {state: "auth_required", channel: "terminal"});
    } else if (login.recovery === "retry") await testDevice(item);
  }
  async function testDevice(subject) {
    const configured = reviewedDevice(subject);
    if (!configured) return;
    const {name, config} = configured;
    if (configured?.authentication?.state === "locked" && !await openVaultDialog("unlock")) return;
    if (!reviewedDevice(configured)) return;
    if (selectedDevice !== name) revealDeviceCard(configured);
    selectDevice(configured, true);
    const binding = loginBinding(configured), previous = loginResults.get(name);
    if (previous?.pending && previous.binding === binding) return;
    const generation = ++deviceCheckGeneration, navigation = navigationGeneration;
    const attempt = {binding, pending: true};
    hostKeyReview = null;
    loginResults.set(name, attempt);
    renderDevices();
    if (!$("device-maintenance").open) showResult("device-action-result", "测试连接 · " + name, "正在验证终端登录…");
    let connected = false, failure;
    try {
      const result = await dashboard.api("targets/" + encodeURIComponent(name) + "/connection-test", "POST", expectedBinding(configured));
      connected = result.connected === true;
    } catch (error) { failure = error; }
    const current = deviceByName(name);
    if (!dashboard.hasToken() || !current || loginBinding(current) !== binding || loginResults.get(name) !== attempt) return;
    const completedAt = Date.now() / 1000;
    const ready = config.protocol === "telnet" && !config.login_steps?.length && !config.login_flow ? "Telnet 连接已建立。" : "终端登录成功。";
    const diagnostic = failure?.details?.diagnostic;
    const result = {...(connected ? {outcome: "连接成功"} : loginFailure(current, failure)), binding, connected, completedAt,
      observed: timestamp(completedAt), message: connected ? ready : failure ? errorText(failure) : "未取得登录成功回执。",
      check: diagnostic || failure?.code ? {name: "connection", state: "fail", diagnostic, code: failure?.code, message: failure?.message} : null};
    loginResults.set(name, result);
    renderDevices();
    if (generation !== deviceCheckGeneration || navigation !== navigationGeneration) return;
    if (!$("device-maintenance").open || maintenanceMode === "result") renderLoginDetails(current, result);
  }
  function renderLoginDetails(item, login) {
    const resultBox = $("device-action-result");
    showResult("device-action-result", "测试连接 · " + item.name, login.message);
    if (login.connected) resultBox.append(actionButton(terminalShortcutLabel(item), () => { closeDeviceMaintenance(); return prepareTerminal(item); }, "primary"));
    else {
      if (login.check) appendChecks(resultBox, [login.check]);
      resultBox.append(actionButton(login.actionLabel || "编辑连接", () => {
        if (login.recovery !== "host_key") closeDeviceMaintenance();
        return login.recovery ? recoverLogin(item, login) : editDevice(item);
      }));
    }
  }
  $("device-search")?.addEventListener("input", () => { if (admin) renderDevices({filterOnly:true}); });
  function directoryKey(event) {
    return !event.defaultPrevented && !event.isComposing && !event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey;
  }
  function visibleDevices() {
    return Array.from($("device-list").querySelectorAll(".device-summary")).filter(item => !item.closest?.("[hidden]"));
  }
  $("device-search").addEventListener("keydown", event => {
    if (!directoryKey(event) || !["ArrowDown", "Enter"].includes(event.key)) return;
    const rows = visibleDevices();
    if (!rows.length) {
      const group = $("device-list").querySelector(".group-toggle:not(:disabled)");
      if (group) { event.preventDefault(); group.focus(); }
      return;
    }
    event.preventDefault();
    if (event.key === "Enter" && rows.length === 1 && renderedDevices?.matched.length === 1) rows[0].click();
    else rows[0].focus();
  });
  $("device-list").addEventListener("keydown", event => {
    if (!directoryKey(event) || !["ArrowUp","ArrowDown","Home","End","Escape"].includes(event.key)) return;
    const rows = event.target.classList?.contains("group-toggle") ?
      Array.from($("device-list").querySelectorAll(".group-toggle:not(:disabled)")) : visibleDevices();
    const index = rows.indexOf(event.target);
    if (index < 0) return;
    event.preventDefault();
    if (event.key === "Escape" || (event.key === "ArrowUp" && !index)) return $("device-search").focus();
    const to = event.key === "Home" ? 0 : event.key === "End" ? rows.length - 1 :
      event.key === "ArrowDown" ? Math.min(rows.length - 1, index + 1) : index - 1;
    rows[to].focus();
  });
  const setDeviceManagement = window.rmgDetailViews.disclosure($("open-device-management"), $("device-management"));
  $("device-clear-filters").addEventListener("click", () => {
    $("device-search").value = "";
    deviceProtocol = "all";
    if (admin) renderDevices({filterOnly:true});
    $("device-search").focus({preventScroll: true});
  });
  for (const option of ["all", "ssh", "telnet"]) $("device-filter-" + option).addEventListener("click", () => {
    deviceProtocol = option;
    if (admin) renderDevices({filterOnly:true});
  });
  const deviceFields = new Set(["protocol", "host", "port", "username", "password_ref", "password_env", "client_keys", "passphrase_ref", "passphrase_env", "encoding", "connect_timeout", "shell", "helper_dir", "transfer", "jump", "proxy"]);
  let deviceInitialAuth = "", endpointInitialForms = {};
  const credentialInfo = (ref) => !ref ? null : (admin?.targets || []).flatMap((item) => item.authentication?.references || []).find((entry) => entry.reference === ref) || (admin?.credentials || []).find((entry) => entry.reference === ref) || (ref ? {reference: ref, storage: ref.startsWith("vault:") ? "persistent" : "memory", available: false, locked: ref.startsWith("vault:") && admin?.vault?.state === "locked"} : null);
  const credentialAvailable = (ref) => Boolean(credentialInfo(ref)?.available);
  const credentialPreservable = (ref) => Boolean(ref && (credentialAvailable(ref) || credentialInfo(ref)?.storage === "persistent"));
  function passwordState(ref) {
    const entry = credentialInfo(ref);
    if (!entry) return "新密码可加密保存在本机。";
    if (entry.storage === "persistent") return entry.locked ? "密码已保存，连接前解锁一次即可；留空保留。" : entry.available ? "密码已加密保存；留空保留，无需重新输入。" : "已保存的密码暂不可用，可先检查凭据库或直接更新密码。";
    return entry.available ? "当前密码仅本次有效；勾选“在本机记住密码”可直接保存，无需重输。" : "旧版临时密码已失效，补填一次并记住后可继续复用。";
  }
  const lines = (id) => $(id).value.split("\n").map((value) => value.trim()).filter(Boolean);
  function formNumber(id, label, fallback, maximum, integer = false, minimum = 0) {
    const raw = $(id).value.trim(); const value = raw === "" ? fallback : Number(raw);
    if (!Number.isFinite(value) || value <= minimum || value > maximum || integer && !Number.isInteger(value)) { $(id).focus(); throw new Error(`${label}应为 ${integer ? "整数" : "数字"}，范围大于 ${minimum} 且不超过 ${maximum}。`); }
    return value;
  }
  function addressParts(input) {
    return /^\[([^\[\]]+)\](?::(\d+))?$/.exec(input) || /^([^:/\s]+):(\d+)$/.exec(input);
  }
  function updatePortHint() {
    const embedded = addressParts($("device-host").value.trim())?.[2];
    const ssh = $("device-protocol").value === "ssh";
    const mode = $("device-ssh-config-mode").value;
    const readConfig = mode === "files" || mode === "default" && $("device-route").value === "direct";
    $("device-port").placeholder = embedded ? "沿用 " + embedded : !ssh ? "23" : readConfig ? "SSH 配置或 22" : "22";
  }
  function deviceAddress() {
    const input = $("device-host").value.trim(), port = $("device-port");
    const explicit = port.value ? formNumber("device-port", "设备端口", 22, 65535, true) : undefined;
    const address = addressParts(input);
    if (!address) return {host: input, port: explicit};
    const embedded = address[2] ? Number(address[2]) : undefined;
    if (embedded !== undefined && (embedded < 1 || embedded > 65535)) {
      $("device-host").focus();
      throw new Error("地址中的端口应在 1–65535 之间。");
    }
    if (embedded !== undefined && explicit !== undefined && embedded !== explicit) {
      port.focus();
      throw new Error("地址和端口栏填写了不同端口。请保留一个端口，或填写相同的值。");
    }
    return {host: address[1], port: embedded ?? explicit};
  }
  function loadEndpoint(prefix, value = {}) {
    const id = (field) => `device-${prefix}-${field}`;
    for (const [field, key] of [["host", "host"], ["port", "port"], ["user", "username"], ["known-hosts", "known_hosts"]]) $(id(field)).value = value[key] || "";
    $(id("keys")).value = (value.client_keys || []).join("\n");
    $(id("ref")).value = value.password_ref || value.password_env || ""; $(id("password")).value = "";
    const hasAuth = ["password_ref", "password_env", "client_keys", "passphrase_ref", "passphrase_env"].some((field) => Object.hasOwn(value, field));
    $(id("auth")).value = value.password_ref ? "password" : value.password_env ? "environment" : value.client_keys?.length ? "key" : prefix === "transfer" && !hasAuth ? "inherit" : "agent";
    endpointInitialForms[prefix] = Object.fromEntries(endpointFields.filter((field) => field !== "password").map((field) => [field, $(id(field)).value]));
  }
  function updateEndpoint(prefix) {
    const id = (field) => `device-${prefix}-${field}`, method = $(id("auth")).value;
    $(id("password-field")).hidden = method !== "password"; $(id("keys-field")).hidden = method !== "key";
    $(id("ref-field")).hidden = !["environment", "memory"].includes(method);
    const ref = deviceOriginal[prefix]?.password_ref;
    $(id("password")).placeholder = ref ? credentialPreservable(ref) ? "留空保留当前密码" : "临时密码已失效，请补填一次" : "输入此服务器的密码";
    $(id("password-status")).textContent = passwordState(ref);
  }
  const deviceAdvancedGroups = ["device-terminal-options", "device-shell-options", "device-ssh-options",
    "device-route-options", "device-transfer-options", "device-helper-settings"];
  let deviceAdvancedGroup = deviceAdvancedGroups[0];
  function selectDeviceAdvanced(group = deviceAdvancedGroup) {
    const ssh = $("device-protocol").value === "ssh";
    const sshOnly = id => id === "device-ssh-options" || id === "device-route-options";
    deviceAdvancedGroup = !ssh && sshOnly(group) ? deviceAdvancedGroups[0] : group;
    for (const id of deviceAdvancedGroups) {
      const selected = id === deviceAdvancedGroup;
      const tab = $(id + "-tab");
      tab.hidden = !ssh && sshOnly(id);
      tab.setAttribute("aria-pressed", String(selected));
      $(id).hidden = !selected;
    }
  }
  function openDeviceAdvanced(group) {
    selectDeviceAdvanced(group);
    window.rmgDetailViews.setOpen($("device-auth-advanced"), true);
  }
  for (const id of deviceAdvancedGroups) $(id + "-tab").addEventListener("click", () => selectDeviceAdvanced(id));
  function updateDeviceOptions() {
    const ssh = $("device-protocol").value === "ssh";
    const noLogin = !ssh && $("telnet-login-mode").value === "none";
    updatePortHint();
    selectDeviceAdvanced();
    $("device-jump-fields").hidden = $("device-route").value !== "jump";
    $("device-proxy-fields").hidden = !["http", "socks5"].includes($("device-route").value);
    $("device-transfer-fields").hidden = $("device-transfer-mode").value !== "custom";
    $("device-transfer-remember-field").hidden = !noLogin || $("device-transfer-mode").value !== "custom";
    $("device-transfer-remember-password").disabled = $("device-transfer-remember-field").hidden;
    if (noLogin && $("device-transfer-auth").value === "inherit") $("device-transfer-auth").value = "agent";
    for (const option of $("device-transfer-auth").options) if (option.value === "inherit") option.disabled = noLogin;
    $("device-ssh-config-files-field").hidden = $("device-ssh-config-mode").value !== "files";
    $("device-passphrase-field").hidden = $("device-passphrase-mode").value === "none";
    for (const field of ["user", "password"]) $("device-proxy-" + field + "-field").hidden = !["environment", "memory"].includes($("device-proxy-auth").value);
    for (const prefix of ["jump", "transfer"]) {
      updateEndpoint(prefix);
      const active = prefix === "jump" ? ssh && $("device-route").value === "jump" : $("device-transfer-mode").value === "custom";
      for (const field of endpointFields) $("device-" + prefix + "-" + field).disabled = !active;
    }
    for (const field of ["host", "port", "auth", "user", "password"]) $("device-proxy-" + field).disabled = !ssh || !["http", "socks5"].includes($("device-route").value);
    if (!ssh) $("device-jump-password").value = "";
  }
  function loadDeviceOptions(config) {
    const values = {"device-term-type": config.term_type ?? "xterm", "device-cols": config.cols ?? 80, "device-rows": config.rows ?? 24, "device-transfer-timeout": config.transfer_timeout ?? 3600, "device-known-hosts": config.known_hosts || "", "device-helper-log": config.helper_max_log_bytes ?? 16777216, "device-helper-free": config.helper_min_free_bytes ?? 8388608};
    for (const [id, value] of Object.entries(values)) $(id).value = value;
    $("device-ssh-config-mode").value = config.ssh_config == null ? "default" : config.ssh_config.length ? "files" : "none";
    $("device-ssh-config-files").value = (config.ssh_config || []).join("\n");
    $("device-passphrase-mode").value = config.passphrase_ref ? "memory" : config.passphrase_env ? "environment" : "none";
    $("device-passphrase").value = config.passphrase_ref || config.passphrase_env || "";
    $("device-route").value = config.jump ? "jump" : config.proxy?.type || "direct";
    window.rmgExtensions?.routes($("device-route"), config.transport);
    loadEndpoint("jump", config.jump || {}); loadEndpoint("transfer", config.transfer || {});
    $("device-transfer-mode").value = config.transfer ? "custom" : "default";
    $("device-proxy-host").value = config.proxy?.host || ""; $("device-proxy-port").value = config.proxy?.port || "";
    const proxy = config.proxy || {};
    $("device-proxy-auth").value = proxy.username_env && proxy.password_env ? "environment" : proxy.username_ref && proxy.password_ref ? "memory" : proxy.username_ref || proxy.username_env ? "keep" : "none";
    $("device-proxy-user").value = proxy.username_ref || proxy.username_env || ""; $("device-proxy-password").value = proxy.password_ref || proxy.password_env || "";
    const preserved = [];
    if (config.login_flow) preserved.push(`专用登录流程（${config.login_flow.steps?.length || 0} 个节点）`);
    else if (config.login_steps?.length) preserved.push(`登录步骤（${config.login_steps.length} 步）`);
    if (config.allowed_actions != null) preserved.push(`操作权限限制（${config.allowed_actions.length} 项）`);
    if (config.jump?.proxy) preserved.push("跳板机自身的代理");
    if (config.transfer?.jump || config.transfer?.proxy) preserved.push("传包通道自身的跳板或代理");
    $("device-preserved-settings").textContent = preserved.length ? "已有设置将保留：" + preserved.join("、") + "。专用流程的详细规则可通过 Agent / CLI 管理；修改普通连接字段不会清除它们。" : "";
    $("device-preserved-settings").hidden = !preserved.length;
    updateDeviceOptions();
  }
  function collectEndpoint(prefix, passwords) {
    const id = (field) => `device-${prefix}-${field}`;
    const original = deviceOriginal[prefix] || {}, result = structuredClone(original), label = prefix === "jump" ? "跳板机" : "传包服务器";
    const host = $(id("host")).value.trim();
    if (!host && !(prefix === "transfer" && deviceOriginal.transfer && !deviceOriginal.transfer.host && $("device-protocol").value === "ssh")) throw new Error(`请填写${label}地址。`);
    const initial = endpointInitialForms[prefix] || {};
    for (const [field, key] of [["host", "host"], ["port", "port"], ["user", "username"], ["known-hosts", "known_hosts"]]) {
      if ($(id(field)).value === initial[field]) continue;
      delete result[key]; const value = $(id(field)).value.trim();
      if (value) result[key] = field === "port" ? formNumber(id(field), label + "端口", 22, 65535, true) : value;
    }
    const method = $(id("auth")).value;
    const unchangedAuth = ["auth", "keys", "ref"].every((field) => $(id(field)).value === initial[field]);
    if (unchangedAuth) {
      const password = $(id("password")).value;
      if (method === "password") {
        if (password) passwords[prefix] = password;
        else if (!original.password_ref || !credentialPreservable(original.password_ref)) throw new Error(`请填写${label}密码，原临时密码已失效。`);
      }
      return result;
    }
    for (const key of ["password_ref", "password_env", "client_keys"]) {
      if (prefix === "transfer" && method !== "inherit") result[key] = null; else delete result[key];
    }
    if (method !== initial.auth || method === "inherit" || method === "agent") for (const key of ["passphrase_ref", "passphrase_env"]) {
      if (prefix === "transfer" && method !== "inherit") result[key] = null; else delete result[key];
    }
    if (method === "password") {
      const password = $(id("password")).value;
      if (password) passwords[prefix] = password;
      else if (original.password_ref && credentialPreservable(original.password_ref)) result.password_ref = original.password_ref;
      else throw new Error(`请填写${label}密码${original.password_ref ? "，原密码已失效" : ""}。`);
    }
    if (method === "key") { result.client_keys = lines(id("keys")); if (!result.client_keys.length) throw new Error(`请填写${label}的私钥文件路径。`); }
    if (["environment", "memory"].includes(method)) { const value = $(id("ref")).value.trim(); if (!value) throw new Error(`请填写${label}的凭据引用或环境变量名。`); result[method === "memory" ? "password_ref" : "password_env"] = value; }
    return result;
  }
  function collectDeviceOptions(config, passwords) {
    delete config.transport;
    config.term_type = $("device-term-type").value.trim() || "xterm";
    for (const [id, field, label, fallback, max, integer, min] of [["device-cols", "cols", "终端列数", 80, 1000, true, 0], ["device-rows", "rows", "终端行数", 24, 1000, true, 0], ["device-transfer-timeout", "transfer_timeout", "传包超时", 3600, 86400, false, 0], ["device-helper-log", "helper_max_log_bytes", "日志上限", 16777216, 1073741824, true, 4095], ["device-helper-free", "helper_min_free_bytes", "保留空间", 8388608, 1099511627776, true, 0]]) config[field] = formNumber(id, label, fallback, max, integer, min);
    for (const key of ["known_hosts", "ssh_config", "passphrase_ref", "passphrase_env"]) delete config[key];
    if (config.protocol === "ssh") {
      if ($("device-known-hosts").value.trim()) config.known_hosts = $("device-known-hosts").value.trim();
      if ($("device-ssh-config-mode").value === "none") config.ssh_config = [];
      if ($("device-ssh-config-mode").value === "files") { config.ssh_config = lines("device-ssh-config-files"); if (!config.ssh_config.length) throw new Error("请选择默认 SSH 配置，或填写配置文件路径。"); }
      const passphrase = $("device-passphrase-mode").value;
      if (passphrase !== "none") { if (!$("device-passphrase").value.trim()) throw new Error("请填写私钥口令引用或环境变量名。"); config[passphrase === "memory" ? "passphrase_ref" : "passphrase_env"] = $("device-passphrase").value.trim(); }
      const route = $("device-route").value;
      if (route.startsWith("ext-")) {
        const selected = $("device-route").selectedOptions[0]?.dataset.transport;
        if (!selected) throw new Error("请重新选择连接方式。");
        config.transport = JSON.parse(selected);
        config.ssh_config = [];
        delete config.jump;
        delete config.proxy;
      }
      if (route === "jump") config.jump = collectEndpoint("jump", passwords);
      if (["http", "socks5"].includes(route)) {
        const proxy = {type: route, host: $("device-proxy-host").value.trim(), port: formNumber("device-proxy-port", "代理端口", NaN, 65535, true)};
        if (!proxy.host) throw new Error("请填写代理地址。");
        const auth = $("device-proxy-auth").value;
        if (auth === "keep") { if (!deviceOriginal.proxy) throw new Error("没有可保留的代理认证，请选择其他方式。"); for (const field of ["username_ref", "username_env", "password_ref", "password_env"]) if (deviceOriginal.proxy[field]) proxy[field] = deviceOriginal.proxy[field]; }
        else if (["environment", "memory"].includes(auth)) for (const key of ["username", "password"]) { const value = $("device-proxy-" + (key === "username" ? "user" : "password")).value.trim(); if (!value) throw new Error("代理认证需要同时填写用户名和密码的引用。"); proxy[key + (auth === "memory" ? "_ref" : "_env")] = value; }
        config.proxy = proxy;
      }
    } else {
      // SSH options can still supply the independently configured transfer channel.
      const fields = $("telnet-login-mode").value === "none" ? ["known_hosts", "ssh_config"] : ["known_hosts", "ssh_config", "passphrase_ref", "passphrase_env"];
      for (const key of fields) if (Object.hasOwn(deviceOriginal, key)) config[key] = structuredClone(deviceOriginal[key]);
    }
    if ($("device-transfer-mode").value === "custom") config.transfer = collectEndpoint("transfer", passwords);
  }
  function clearDevicePasswords() { for (const id of ["device-password", "device-jump-password", "device-transfer-password"]) $(id).value = ""; }

  function setCompactDevice(compact) {
    $("device-form").dataset.compact = String(compact);
    $("device-options-toggle").hidden = !compact;
    $("device-host").placeholder = compact ? "地址、SSH 别名或命令，如 telnet board 23" : "IP 或主机名，可带端口";
  }
  $("device-options-toggle").addEventListener("click", async () => {
    setCompactDevice(false);
    if (await resolveAddress()) {
      const field = $("device-protocol").value === "telnet" ? "telnet-login-mode" : "device-username";
      $(field).focus({preventScroll:true});
    }
  });
  async function editDevice(item = null, copy = false, groupId = "", manual = false) {
    if (item && !helperIdentityMatches(item,deviceByName(item.name))) return false;
    const opener = document.activeElement;
    interactionGeneration += 1;
    if (!await discardDraft("设备配置")) return;
    const editor = $("device-editor-panel");
    window.rmgDetailViews.closeWithin(editor);
    if (!editor.contains(opener)) deviceEditorOpener = opener;
    const config = item?.config || {protocol: "ssh", encoding: "utf-8", connect_timeout: 15, shell: "posix", helper_dir: "~/.local/share/remote-mng"};
    deviceOriginal = structuredClone(config);
    deviceShellSelected = Boolean(item && config.shell);
    editingDevice = copy ? null : item?.name || null;
    editingBinding = editingDevice ? expectedBinding(item) : {};
    deviceRevision = admin?.revision;
    deviceGroupRevision = admin?.device_groups?.revision ?? null;
    $("device-group-field").hidden = Boolean(editingDevice) || !admin?.device_groups?.groups.length;
    deviceGroups?.fillEditor(groupId);
    sshInput.dataset.autofill = String(!item);
    sshInput.required = true;
    clearNameError();
    addressRequest = aliasRequest = null;
    $("device-ssh-aliases").replaceChildren();
    message("device-ssh-error");
    message("device-ssh-source");
    $("device-name").value = copy ? item.name + "-copy" : item?.name || "";
    $("device-name-field").hidden = Boolean(editingDevice);
    suggestedDeviceName = item ? null : "";
    $("device-protocol").value = config.protocol || "ssh";
    $("device-host").value = config.host || "";
    $("device-port").value = config.port || "";
    $("device-username").value = config.username || "";
    $("device-auth").value = config.password_ref ? "password" : config.password_env ? "environment" : config.client_keys?.length ? "key" : item ? "agent" : "password";
    deviceInitialAuth = $("device-auth").value;
    $("device-password").value = ""; $("device-password").type = "password";
    $("device-password-toggle").textContent = "显示"; $("device-password-toggle").setAttribute("aria-pressed", "false");
    $("device-password-toggle").setAttribute("aria-label", "显示密码");
    $("device-remember-password").checked = true;
    $("device-transfer-remember-password").checked = true;
    $("device-keys").value = (config.client_keys || []).join("\n");
    $("device-credential").value = config.password_ref || config.password_env || "";
    $("device-passphrase").value = config.passphrase_ref || "";
    $("device-encoding").value = config.encoding || "utf-8";
    $("device-timeout").value = config.connect_timeout || 15;
    $("device-shell").value = config.shell || (config.protocol === "ssh" ? "posix" : config.login_flow || config.login_steps?.length ? "unknown" : "auto");
    deviceAdvancedGroup = deviceAdvancedGroups[0];
    $("device-helper").value = config.helper_dir || "~/.local/share/remote-mng";
    const steps = config.login_steps || [];
    const simplePassword = !config.login_flow && steps.length <= 2 && steps.length > 0 && steps[steps.length - 1].expect === "(?i)password:\\s*$" && (config.password_ref && steps[steps.length - 1].send_ref === config.password_ref || config.password_env && steps[steps.length - 1].send_env === config.password_env) && (steps.length === 1 || steps[0].send === config.username && steps[0].expect === "(?i)(login|username):\\s*$");
    $("telnet-login-mode").value = simplePassword ? steps.length === 2 ? "user-password" : "password" : config.login_flow || steps.length ? "advanced" : "none";
    loadDeviceOptions(config);
    $("telnet-user-prompt").value = "(?i)(login|username):\\s*$";
    $("telnet-password-prompt").value = "(?i)password:\\s*$";
    $("device-editor-title").textContent = editingDevice ? "编辑连接 · " + deviceTitle(editingDevice) : copy ? "复制设备" : "添加设备";
    $("device-save").textContent = editingDevice ? "保存更改" : "添加设备";
    setDeviceManagement(false);
    $("device-editor-panel").hidden = false;
    window.rmgMotion?.reveal(editor, "surface");
    message("device-error"); updateAuthFields();
    rememberDraft("设备配置");
    addressOnly = !item && !manual && !groupId;
    setCompactDevice(addressOnly);
    dashboard.dismissSuccess?.();
    addressDefaults = connectionFields();
    resolvedAddress = null;
    if (narrowDeviceView()) $("device-editor-panel").scrollIntoView({block: "start"});
    else {
      const stage = $("workspace-stage");
      if (stage) stage.scrollTop = 0;
    }
    const firstField = copy ? "device-name" : "device-host";
    $(touchPointer() ? "device-editor-title" : firstField).focus({preventScroll: true});
    return true;
  }
  function updateAuthFields() {
    const telnet = $("device-protocol").value === "telnet", mode = $("telnet-login-mode").value;
    const smartAddress = !telnet && sshInput.dataset.autofill === "true";
    if (smartAddress) sshInput.setAttribute("list", "device-ssh-aliases");
    else sshInput.removeAttribute("list");
    sshInput.placeholder = smartAddress ? "地址、SSH 别名或命令" : "IP 或主机名，可带端口";
    const noLogin = telnet && mode === "none", simpleLogin = telnet && ["user-password", "password"].includes(mode);
    if (simpleLogin && ["key", "agent"].includes($("device-auth").value)) $("device-auth").value = "password";
    const method = $("device-auth").value;
    $("telnet-login-fields").hidden = !telnet;
    $("telnet-login-advice").textContent = noLogin ? "连接后不自动发送用户名、密码或登录命令。" : mode === "advanced" ? "改选其他登录方式会替换已有的自定义登录步骤。" : "";
    $("telnet-login-advice").hidden = !$("telnet-login-advice").textContent;
    $("device-auth-title").textContent = telnet ? "密码来源" : "SSH 登录方式";
    $("device-auth-label").hidden = noLogin; $("device-auth").disabled = noLogin;
    for (const option of $("device-auth").options) {
      option.hidden = option.disabled = telnet && (option.value === "key" || simpleLogin && option.value === "agent");
      if (option.value === "agent") option.textContent = telnet ? "不使用主密码（由已有流程处理）" : "SSH Agent / 系统默认密钥";
    }
    $("device-username-field").hidden = noLogin || telnet && mode === "password";
    $("device-username").disabled = $("device-username-field").hidden;
    $("device-keys-field").hidden = noLogin || telnet || method !== "key";
    $("device-keys").disabled = $("device-keys-field").hidden;
    $("device-password-field").hidden = noLogin || method !== "password";
    $("device-password").disabled = $("device-password-field").hidden;
    $("telnet-prompt-fields").hidden = !simpleLogin;
    $("telnet-user-prompt-field").hidden = mode !== "user-password";
    $("telnet-user-prompt").disabled = !simpleLogin || mode !== "user-password";
    $("telnet-password-prompt").disabled = !simpleLogin;
    const advancedOption = [...$("telnet-login-mode").options].find((option) => option.value === "advanced");
    if (advancedOption) advancedOption.disabled = !deviceOriginal.login_flow && !deviceOriginal.login_steps?.length;
    if (telnet && (deviceOriginal.login_flow || deviceOriginal.login_steps?.length)) $("device-preserved-settings").textContent = mode === "advanced" ? "已有自定义登录流程会保留；其他高级配置不受影响。" : "本次登录方式将替换已有的 Telnet 登录步骤；独立传包设置保留。";
    const ref = deviceOriginal.password_ref;
    $("device-password-status").hidden = !ref;
    $("device-password-status").textContent = passwordState(ref);
    $("device-credential-field").hidden = noLogin || !["memory", "environment"].includes(method);
    $("device-credential").disabled = $("device-credential-field").hidden;
    $("device-credential").placeholder = method === "memory" ? "在设置中创建的凭据引用" : "管理器进程可读取的环境变量名";
    updateDeviceOptions();
    updateDeviceRememberFields();
    $("device-auth-advice").hidden = !telnet || noLogin;
  }
  function updateDeviceRememberFields() {
    const available = !$("device-auth").disabled && (["password", "memory"].includes($("device-auth").value) ||
      $("device-route").value === "jump" && ["password", "memory"].includes($("device-jump-auth").value) ||
      $("device-transfer-mode").value === "custom" && ["password", "memory"].includes($("device-transfer-auth").value));
    $("device-remember-password-field").hidden = !available;
    $("device-remember-password").disabled = !available;
    const remember = $("device-remember-password").checked;
    $("device-remember-scope").hidden = !available || !remember ||
      !($("device-route").value === "jump" && ["password", "memory"].includes($("device-jump-auth").value) ||
        $("device-transfer-mode").value === "custom" && ["password", "memory"].includes($("device-transfer-auth").value));
    $("device-vault-hint").hidden = !available;
    updateText($("device-vault-hint"), !remember ? "新密码仅本次使用，已保存的密码会保留。" :
      admin?.vault?.requires_passphrase ? "首次设置后，每次启动管理器需解锁一次本机凭据库。" :
        "密码受系统密钥保护，管理器重启后可自动读取。");
  }
  $("device-remember-password").addEventListener("change", updateDeviceRememberFields);
  $("device-password-toggle").addEventListener("click", () => { const visible = $("device-password").type === "password"; $("device-password").type = visible ? "text" : "password"; $("device-password-toggle").textContent = visible ? "隐藏" : "显示"; $("device-password-toggle").setAttribute("aria-pressed", String(visible)); $("device-password-toggle").setAttribute("aria-label", visible ? "隐藏密码" : "显示密码"); });
  // Undo keeps just the original public address in this view. Custom commands,
  // credentials and hand-edited forms still use the unsaved-changes guard.
  function reversibleAddress() {
    if (!addressOnly || $("device-editor-panel").hidden ||
        !dashboard.hasToken() || connectionFields() !== addressDefaults) return "";
    const raw = addressRequest?.connection || sshInput.value.trim();
    const address = raw.replace(/^(?:ssh(?:\.exe)?\s+(?:-p\s*\d+\s+)?|telnet(?:\s+|:\/\/))/i, "");
    return /^(?:[\p{L}\p{N}_.-]+@)?(?:[\p{L}\p{N}_.-]+|\[[\da-f:%.]+\])(?:[: ]\d+)?$/iu.test(address) ? raw : "";
  }
  function offerAddressUndo(address) {
    const undo = actionButton("恢复填写", async () => {
      if (!$("device-editor-panel").hidden || !dashboard.hasToken() || !await editDevice()) return;
      sshInput.value = address;
      sshInput.dispatchEvent(new Event("input", {bubbles: true}));
      sshInput.focus({preventScroll:true});
    }, "quiet link");
    undo.id = "restore-device-address";
    deviceResult("已取消添加", undo);
  }
  const closeDeviceEditor = async (force = false) => {
    const address = force === true ? "" : reversibleAddress();
    if (!address && force !== true && !await discardDraft("设备配置")) return false;
    addressOnly = false;
    addressRequest = aliasRequest = resolvedAddress = null;
    sshInput.value = "";
    $("device-ssh-aliases").replaceChildren();
    const destination = deviceEditorOpener;
    deviceEditorOpener = null;
    const editor = $("device-editor-panel");
    window.rmgDetailViews.closeWithin(editor);
    drafts.get("设备配置").baseline = null; closeChange(); editor.hidden = true; clearDevicePasswords(); updateDraftStatus();
    if (currentView === "devices") {
      if (address) offerAddressUndo(address);
      const available = destination && destination.tagName !== "BODY" && destination.isConnected !== false &&
        !destination.disabled && !destination.hidden && !destination.closest?.("[hidden], dialog:not([open])");
      (available ? destination : deviceRows.get(selectedDevice)?.name || $("add-device")).focus({preventScroll: true});
    }
    return true;
  };
  document.addEventListener("rmg:console-lock", () => {
    navigationGeneration += 1;
    closePasswordEditor(); closeVaultDialog(false); closeDeviceEditor(true); closeChange(); dashboard.dismissSuccess?.();
    $("credential-value").value = ""; $("session-input").value = "";
    firstConnection.value = ""; updateFirstConnection();
  });
  function clearNameError() {
    $("device-name").removeAttribute("aria-invalid");
    message("device-name-error");
  }
  $("device-name").addEventListener("input", () => {
    suggestedDeviceName = $("device-name").value ? null : "";
    clearNameError();
  });
  function suggestNameFromHost() {
    if (editingDevice || $("device-name").value !== suggestedDeviceName) return;
    const raw = $("device-host").value.trim();
    // An alias is a local identifier, never a source of connection parameters.
    // Leave ambiguous addresses (and any pasted credentials) for explicit input.
    const host = /^\[([a-fA-F0-9:.]+)\](?::\d+)?$/.exec(raw)?.[1] ??
      /^([\p{L}\p{N}_.-]+)(?::\d+)?$/u.exec(raw)?.[1];
    const name = host?.replaceAll(":", "-");
    suggestedDeviceName = name && name.length <= 80 && !deviceByName(name) ? name : "";
    $("device-name").value = suggestedDeviceName;
  }
  $("device-editor-panel").addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.isComposing || event.defaultPrevented || event.repeat ||
        event.target.closest("dialog[open]") || $("device-editor-panel").hidden) return;
    event.preventDefault();
    closeDeviceEditor();
  });
  $("add-device").addEventListener("click", () => editDevice());
  if (window.rmgExtensions) {
    const adapters = $("device-adapters");
    const available = () => !$("device-editor-panel").hidden && !editingDevice &&
      !isDirty("设备配置") && !$("device-host").value;
    adapters.append(window.rmgExtensions.slot("device.adapters", () => available() ? {} : null));
    window.rmgExtensions.setAdapter(config => {
      // An adapter supplies public endpoint fields only. Never replace an edited draft.
      if (!available()) return;
      setCompactDevice(false);
      $("device-protocol").value = config.protocol;
      $("device-protocol").dispatchEvent(new Event("change"));
      $("device-host").value = config.host;
      $("device-port").value = config.port ?? "";
      if (config.encoding) $("device-encoding").value = config.encoding;
      if (config.shell) $("device-shell").value = config.shell;
      resolvedAddress = config.host;
      suggestNameFromHost();
      updatePortHint();
      updateDraftStatus();
      $("device-name").focus();
    });
  }
  $("close-device-editor").addEventListener("click", closeDeviceEditor);
  $("device-auth").addEventListener("change", () => { $("device-password").value = ""; updateAuthFields(); });
  $("device-shell").addEventListener("change", () => { deviceShellSelected = true; });
  $("device-protocol").addEventListener("change", () => { const ssh = $("device-protocol").value === "ssh"; if (!deviceShellSelected) $("device-shell").value = ssh ? "posix" : "auto"; if ($("device-port").value === (ssh ? "23" : "22")) $("device-port").value = ssh ? "22" : "23"; $("device-password").value = ""; if (!ssh) { $("telnet-login-mode").value = "none"; $("device-username").value = ""; } updateAuthFields(); });
  $("telnet-login-mode").addEventListener("change", () => { if ($("telnet-login-mode").value === "none") { $("device-password").value = ""; $("device-username").value = ""; } updateAuthFields(); });
  for (const id of ["device-route", "device-transfer-mode", "device-ssh-config-mode", "device-passphrase-mode", "device-proxy-auth"]) $(id).addEventListener("change", () => { if (id === "device-route" && $(id).value !== "jump") $("device-jump-password").value = ""; if (id === "device-transfer-mode" && $(id).value !== "custom") $("device-transfer-password").value = ""; updateDeviceOptions(); updateDeviceRememberFields(); });
  for (const prefix of ["jump", "transfer"]) $("device-" + prefix + "-auth").addEventListener("change", () => { $("device-" + prefix + "-password").value = ""; updateEndpoint(prefix); updateDeviceRememberFields(); });
  dashboard.refreshAdmin = refreshAdmin;
  const sshInput = $("device-host");
  let addressRequest, aliasRequest, addressDefaults, resolvedAddress;
  const firstConnection = $("first-ssh-input");
  const firstPreview = $("first-ssh-preview");
  let previewRequest = null;
  function cancelFirstPreview() {
    if (!previewRequest) return;
    previewRequest = null;
    firstPreview.removeAttribute("aria-busy");
    updateText(firstPreview, "添加设备");
  }
  function updateFirstConnection() {
    cancelFirstPreview();
    firstPreview.disabled = !firstConnection.value.trim();
    message("first-ssh-error");
  }
  firstConnection.addEventListener("input", () => {
    interactionGeneration += 1;
    updateFirstConnection();
  });
  updateFirstConnection();
  $("first-ssh").addEventListener("keydown", event => {
    if (event.key === "Escape" && !event.isComposing && previewRequest) {
      event.preventDefault();
      cancelFirstPreview();
      firstConnection.focus();
    }
  });
  $("first-ssh").addEventListener("submit", async event => {
    event.preventDefault();
    const connection = firstConnection.value.trim();
    if (previewRequest) return cancelFirstPreview();
    if (!connection || !dashboard.hasToken()) return;
    const request = previewRequest = {};
    const navigation = navigationGeneration, generation = interactionGeneration;
    const current = () => request === previewRequest && navigation === navigationGeneration &&
      generation === interactionGeneration && !$("session-onboarding").hidden &&
      dashboard.hasToken() && firstConnection.value.trim() === connection;
    firstPreview.setAttribute("aria-busy", "true");
    updateText(firstPreview, "取消添加");
    message("first-ssh-error");
    try {
      // Only parsing is cancellable. Once submitted, never replay a write on transport failure.
      await adminCall("target.ssh-preview", {connection});
      if (!current()) return;
      firstPreview.disabled = true;
      updateText(firstPreview, "正在添加…");
      const saved = await adminCall("target.enroll", {connection});
      if (!current() || !await navigate("devices")) return;
      firstConnection.value = "";
      await revealEnrollment(saved);
    } catch (error) {
      if (current()) message("first-ssh-error", errorText(error), true);
    } finally {
      if (request === previewRequest) {
        cancelFirstPreview();
        firstPreview.disabled = !firstConnection.value.trim();
      }
    }
  });
  function readAliases(input) {
    if (input === sshInput && !sshInput.getAttribute("list")) return;
    if (aliasRequest) return aliasRequest;
    const request = aliasRequest = adminCall("target.ssh-preview").then(({aliases}) => {
      const container = input === sshInput ? $("device-editor-panel") : $("session-onboarding");
      if (request !== aliasRequest) return;
      if (container.hidden || !dashboard.hasToken()) { aliasRequest = null; return; }
      $("device-ssh-aliases").replaceChildren(...aliases.map(name => {
        const option = node("option", name);
        option.value = name;
        return option;
      }));
    }).catch(() => { if (request === aliasRequest) aliasRequest = null; });
    return request;
  }
  for (const input of [sshInput, firstConnection]) input.addEventListener("focus", () => readAliases(input));
  for (const input of [sshInput, firstConnection]) input.addEventListener("paste", event => {
    if (/[\r\n]/.test(event.clipboardData?.getData("text")?.trim() || "")) {
      event.preventDefault();
      message(input === sshInput ? "device-ssh-error" : "first-ssh-error", "请只粘贴一行连接命令。", true);
    }
  });
  sshInput.addEventListener("input", () => {
    addressRequest = null;
    if (resolvedAddress && resolvedAddress !== sshInput.value.trim() && connectionFields() === addressDefaults) {
      fillConnectionFields({});
      resolvedAddress = null;
    }
    clearNameError();
    message("device-ssh-error");
    message("device-ssh-source");
  });
  async function revealEnrollment(saved, fromEditor = false) {
    const nav = navigationGeneration, generation = interactionGeneration;
    const refreshed = await refreshAdmin();
    if (nav !== navigationGeneration || generation !== interactionGeneration ||
        currentView !== "devices" || !dashboard.hasToken()) return;
    if (fromEditor) closeDeviceEditor(true);
    if (!refreshed) return message("device-feedback", "设备已保存，正在等待更新列表。");
    const item = reviewedDevice(saved);
    if (!item) return;
    const card = revealDeviceCard(item);
    selectDevice(item);
    card?.scrollIntoView({block:"nearest"});
    deviceRows.get(item.name)?.name.focus({preventScroll:true});
    message("device-feedback");
    dashboard.notice((saved.created ? "已添加 " : "已定位到现有设备 ") + deviceTitle(item.name), "success");
  }
  const connectionSyntax = value => /^(?:ssh(?:\.exe)?\s|telnet(?:\s|:\/\/))|@/i.test(value);
  function connectionFields() {
    return draftValue({fields: ["device-protocol", "telnet-login-mode", "device-port", "device-username", "device-auth", "device-password",
      "device-keys", "device-passphrase", "device-credential", ...deviceOptionFields]});
  }
  function fillConnectionFields(config) {
    deviceOriginal = structuredClone(config);
    if (config.protocol) {
      const telnet = config.protocol === "telnet";
      $("device-protocol").value = config.protocol;
      if (telnet) $("telnet-login-mode").value = "none";
      if (!deviceShellSelected) $("device-shell").value = telnet ? "auto" : "posix";
    }
    $("device-port").value = config.port || "";
    $("device-username").value = config.username || "";
    $("device-auth").value = deviceInitialAuth = config.client_keys?.length ? "key" : config.host ? "agent" : "password";
    $("device-keys").value = (config.client_keys || []).join("\n");
    $("device-credential").value = "";
    clearDevicePasswords();
    loadDeviceOptions(config);
    updateAuthFields();
    addressDefaults = connectionFields();
  }
  async function resolveAddress(submitting = false) {
    const connection = sshInput.value.trim();
    const parse = () => sshInput.dataset.autofill === "true" &&
      (connectionSyntax(connection) || $("device-protocol").value === "ssh");
    if (!parse() || !connection || resolvedAddress === connection) return true;
    const navigation = navigationGeneration, generation = interactionGeneration;
    const current = () => navigation === navigationGeneration && generation === interactionGeneration &&
      !$("device-editor-panel").hidden && dashboard.hasToken() && connection === sshInput.value.trim() &&
      parse();
    async function manualAddress() {
      // Editing a resolved host after changing its login must neither erase
      // the edit on blur nor silently bind it to another destination.
      if (!resolvedAddress) return true;
      if (!submitting || !await confirmAction("将把已填写的登录信息和连接设置用于新地址。", {
        title: "地址已更改，要沿用原设置吗？", acceptLabel: "沿用当前设置", cancelLabel: "返回修改",
      }) || !current()) return false;
      resolvedAddress = connection;
      return true;
    }
    if (!connectionSyntax(connection)) {
      if (!/^[\p{L}\p{N}_.-]+$/u.test(connection) || /^[\d.]+$/.test(connection)) return manualAddress();
      await readAliases(sshInput);
      if (!current()) return false;
      if (![...$("device-ssh-aliases").children].some(option => option.value === connection)) return manualAddress();
    }
    if (!current()) return false;
    if (!addressRequest || addressRequest.connection !== connection) {
      addressRequest = {connection, read:adminCall("target.ssh-preview", {connection})};
    }
    const request = addressRequest;
    try {
      const {name, config} = await request.read;
      if (request !== addressRequest) return false;
      if (resolvedAddress === config.host && sshInput.value === config.host) return true;
      if (!current()) return false;
      if (connectionFields() !== addressDefaults) {
        // Never discard a password, a chosen key, or a custom route on blur.
        if (!submitting || !await confirmAction("将替换已填写的端口、登录和高级连接设置，未保存的密码也会清除。", {
          title: "使用 " + name + " 的连接设置？", acceptLabel: "替换连接设置", cancelLabel: "保留填写内容",
        }) || !current()) return false;
      }
      sshInput.value = resolvedAddress = config.host;
      if (!$("device-name").value || $("device-name").value === suggestedDeviceName) {
        $("device-name").value = suggestedDeviceName = name;
      }
      clearNameError();
      fillConnectionFields(config);
      updateDraftStatus();
      message("device-ssh-source", config.protocol === "telnet" ? "" : "已从 " + name + " 填入 SSH 设置");
      return true;
    } catch (error) {
      if (current() && request === addressRequest) {
        addressRequest = null;
        message("device-ssh-error", errorText(error), true);
        if (submitting) sshInput.focus();
      }
      return false;
    }
  }
  sshInput.addEventListener("change", () => $("device-form").dataset.compact !== "true" && resolveAddress());
  let reportingDeviceField = false;
  $("device-form").addEventListener("invalid", (event) => {
    if (reportingDeviceField) return;
    reportingDeviceField = true;
    queueMicrotask(() => { reportingDeviceField = false; });
    const group = deviceAdvancedGroups.find(id => $(id).contains(event.target));
    if (group) selectDeviceAdvanced(group);
  }, true);
  $("device-form").addEventListener("submit", event => {
    event.preventDefault();
    return submitDevice();
  });
  async function submitDevice() {
    if (window.rmgDetailViews.isOpen($("device-auth-advanced")) || window.rmgDetailViews.isOpen($("telnet-prompt-fields"))) return;
    const submit = $("device-save");
    if (submit.disabled) return;
    const generation = interactionGeneration, navigation = navigationGeneration;
    const label = submit.textContent;
    submit.disabled = true;
    message("device-error");
    submit.setAttribute("aria-busy", "true"); submit.textContent = "正在检查配置…";
    try {
      if ($("device-form").dataset.compact === "true") {
        const saved = await adminCall("target.enroll", {connection:sshInput.value.trim()});
        if (navigation === navigationGeneration && generation === interactionGeneration && dashboard.hasToken()) {
          await revealEnrollment(saved, true);
        }
        return;
      }
      if (!await resolveAddress(true) || navigation !== navigationGeneration || generation !== interactionGeneration) return;
      if (!$("device-name").value.trim()) {
        suggestNameFromHost();
        if (!$("device-name").value.trim()) {
          message("device-name-error", "地址无法作为唯一名称，请为这台设备取个名字。", true);
          $("device-name").setAttribute("aria-invalid", "true");
          $("device-name").focus();
          return;
        }
      }
      const extra = Object.fromEntries(Object.entries(structuredClone(deviceOriginal)).filter(([key]) => !deviceFields.has(key)));
      const address = deviceAddress();
      const config = {...extra, protocol: $("device-protocol").value, host: address.host, encoding: $("device-encoding").value.trim(), connect_timeout: formNumber("device-timeout", "连接超时", 15, 300), shell: $("device-shell").value, helper_dir: $("device-helper").value.trim()};
      if (config.protocol === "ssh" && deviceOriginal.protocol === "telnet") { delete config.login_flow; delete config.login_steps; }
      const noLogin = config.protocol === "telnet" && $("telnet-login-mode").value === "none";
      if (address.port !== undefined) config.port = address.port;
      if (!noLogin && !(config.protocol === "telnet" && $("telnet-login-mode").value === "password") && $("device-username").value.trim()) config.username = $("device-username").value.trim();
      const auth = noLogin ? "none" : $("device-auth").value;
      let password;
      if (auth === "password") {
        password = $("device-password").value;
        if (password) config.password_ref = "__device_password__";
        else if (deviceOriginal.password_ref) {
          if (!credentialPreservable(deviceOriginal.password_ref)) throw new Error("原临时密码已失效，请补填一次并选择记住。");
          config.password_ref = deviceOriginal.password_ref;
        } else if (config.protocol !== "telnet" || ["user-password", "password"].includes($("telnet-login-mode").value)) throw new Error("请填写登录密码，或选择私钥 / 系统 SSH 密钥。");
      }
      if (auth === deviceInitialAuth && Object.hasOwn(deviceOriginal, "client_keys")) config.client_keys = structuredClone(deviceOriginal.client_keys);
      if (auth === "key") { config.client_keys = $("device-keys").value.split("\n").map((s) => s.trim()).filter(Boolean); if (!config.client_keys.length) { $("device-keys").focus(); throw new Error("请填写本机私钥文件路径，或改用系统 SSH 密钥。"); } }
      if (auth === "memory" || auth === "environment") {
        if (!$("device-credential").value.trim()) throw new Error("请填写密码引用，或选择其他认证方式。");
        config[auth === "memory" ? "password_ref" : "password_env"] = $("device-credential").value.trim();
      }
      // Advanced login steps may use custom prompts or a multi-stage flow.
      // Preserve their routing while replacing only the device's own password
      // source; independently configured hop credentials remain untouched.
      if (password) for (const steps of [config.login_steps, config.login_flow?.steps]) if (Array.isArray(steps)) for (const step of steps) {
        if (step && typeof step === "object" && (deviceOriginal.password_ref && step.send_ref === deviceOriginal.password_ref || deviceOriginal.password_env && step.send_env === deviceOriginal.password_env)) {
          delete step.send_env; step.send_ref = "__device_password__";
        }
      }
      if (config.protocol === "telnet" && $("telnet-login-mode").value !== "advanced") {
        delete config.login_flow; config.login_steps = [];
        const mode = $("telnet-login-mode").value;
        if (mode === "user-password") {
          if (!config.username) throw new Error("用户名与密码登录需要填写用户名。");
          config.login_steps.push({expect: $("telnet-user-prompt").value, send: config.username, newline: true});
        }
        if (mode === "password" || mode === "user-password") {
          if (!config.password_ref && !config.password_env) throw new Error("请填写密码，才能自动登录 Telnet。");
          config.login_steps.push({expect: $("telnet-password-prompt").value, [config.password_ref ? "send_ref" : "send_env"]: config.password_ref || config.password_env, newline: true});
        }
      }
      if (config.protocol === "telnet" && $("telnet-login-mode").value === "advanced" && !config.login_flow && !config.login_steps?.length) throw new Error("尚未配置专用登录流程，请选择用户名与密码登录或只连接。");
      const connectionPasswords = {}; collectDeviceOptions(config, connectionPasswords);
      const name = $("device-name").value.trim();
      const params = {name, ...editingBinding, mode: editingDevice ? "replace" : "create", config, expected_revision: deviceRevision, remember_password: noLogin ? $("device-transfer-mode").value === "custom" && Boolean($("device-transfer-remember-password").checked) : Boolean($("device-remember-password").checked)};
      if (password) params.password = password;
      if (Object.keys(connectionPasswords).length) params.connection_passwords = connectionPasswords;
      // Editing a connection never opts an existing temporary account into persistent storage.
      params.remember_password &&= Boolean(password || params.connection_passwords);
      if (params.remember_password && !await ensureVaultReady()) return;
      if (generation !== interactionGeneration || navigation !== navigationGeneration || !dashboard.hasToken()) return;
      const groupId = !editingDevice && !$("device-group-field").hidden && $("device-group").value;
      const groupLabel = groupId && deviceGroups.groupName(groupId);
      const groupRevision = deviceGroupRevision;
      const previewGeneration = changeGeneration + 1;
      await previewChange("target.save", params, editingDevice ? "保存设备 " + name : "添加设备 " + name, async (saved, refreshed) => {
        const name = saved.name;
        closeDeviceEditor(true);
        let groupError = "";
        if (groupId) {
          try {
            if (!saved.target_generation) throw new Error("缺少已保存连接的身份记录。");
            await mutateGroup("move", {group_id: groupId, targets: [{name, generation: saved.target_generation}], expected_revision: groupRevision});
          } catch (error) {
            refreshed = await refreshAdmin();
            const confirmed = refreshed && saved.target_generation && deviceByName(name)?.target_generation === saved.target_generation && deviceGroups.member(name) === groupId;
            if (!confirmed) groupError = "设备 " + name + " 已保存，分组未确认。" + errorText(error) + " 请回到设备列表核对分组后再整理。";
          }
        }
        if (!refreshed && !groupError) refreshed = await refreshAdmin();
        if (navigation !== navigationGeneration || generation !== interactionGeneration || !dashboard.hasToken()) return;
        if (!refreshed) {
          const outcome = groupError || ("设备 " + name + " 已保存" + (groupId ? "并已加入“" + groupLabel + "”" : "") + "。");
          message("device-feedback", outcome + " 请刷新设备列表。", true);
          return;
        }
        const savedDevice = reviewedDevice(saved);
        if (!savedDevice) return;
        const card = revealDeviceCard(savedDevice);
        selectDevice(savedDevice);
        if (card) {
          card.scrollIntoView({block:"nearest"});
          deviceRows.get(name)?.name.focus({preventScroll:true});
        }
        message("device-feedback", groupError, Boolean(groupError));
        if (!groupError) dashboard.notice("已保存设备 " + deviceTitle(name) + "。", "success");
      }, "保存设备");
      if (generation === interactionGeneration && navigation === navigationGeneration && changeGeneration === previewGeneration && $("change-dialog").open) {
        clearDevicePasswords(); message("device-error");
      }
    } catch (error) {
      if (generation === interactionGeneration && navigation === navigationGeneration && dashboard.hasToken()) {
        message("device-error", errorText(error), true);
        const original = deviceOriginal, version = drafts.get("设备配置").revision;
        offerVaultFallback("device-error", error, () => {
          if (version === drafts.get("设备配置").revision && deviceOriginal === original &&
              navigation === navigationGeneration && !$("device-editor-panel").hidden && dashboard.hasToken())
            return submitDevice();
        });
      }
    } finally {
      submit.textContent = label; submit.removeAttribute("aria-busy");
      submit.disabled = false;
      updateDraftStatus();
    }
  }

  function vaultState() { return admin?.vault || {state: "unconfigured", automatic_unlock: true, requires_passphrase: false}; }
  function renderVault() {
    const vault = vaultState();
    const labels = {ready: "密码库已就绪", locked: "已保存的密码需要解锁", unconfigured: "可以在本机记住设备密码", unavailable: "系统密码保护暂不可用", corrupt: "凭据库需要检查"};
    $("vault-status").textContent = labels[vault.state] || "密码保存状态待检查";
    $("vault-description").textContent = vault.state === "corrupt" ? "原凭据文件已保留。请检查文件或恢复备份，不会覆盖已有密码。" : vault.state === "unavailable" ? "系统密码保护暂不可用，已有密码已保留。恢复系统密钥服务后重试解锁，或使用仅本次有效的密码。" : vault.requires_passphrase ? "本机使用凭据库密码保护。每次管理器启动后解锁一次，即可复用所有已保存的设备密码。" : "使用当前系统用户的密钥保护，管理器重启后自动读取。密码不会进入配置导出或浏览器存储。";
    $("vault-manage").textContent = vault.state === "unconfigured" ? "启用密码保存" : vault.state === "locked" ? "解锁已保存的密码" : vault.state === "unavailable" && vault.configured ? "重试解锁" : "刷新保存状态";
    $("vault-lock").hidden = vault.state !== "ready" || !vault.configured;
    $("vault-use-passphrase").hidden = Boolean(vault.configured);
  }
  async function ensureVaultReady() {
    const vault = vaultState();
    if (vault.state === "ready" || vault.state === "unconfigured" && !vault.requires_passphrase && vault.automatic_unlock !== false) return true;
    if (["unavailable", "corrupt"].includes(vault.state)) throw Object.assign(new Error("本机密码保护暂不可用"), {code: "vault_" + vault.state});
    return openVaultDialog(vault.state === "unconfigured" ? "setup" : "unlock");
  }
  function closeVaultDialog(ok = false) {
    const request = vaultRequest;
    vaultRequest = null; vaultDialogGeneration += 1;
    $("vault-passphrase").value = ""; $("vault-confirm").value = ""; $("vault-dialog").close();
    request?.resolve(ok === true);
    if (request?.opener?.isConnected !== false && !request?.opener?.disabled) request?.opener?.focus({preventScroll: true});
  }
  function openVaultDialog(mode = "unlock", forcePassphrase = false) {
    if (vaultRequest) return vaultRequest.promise;
    const vault = vaultState(), needsPassword = forcePassphrase || vault.requires_passphrase || vault.backend === "passphrase";
    const request = {mode, opener: document.activeElement};
    request.promise = new Promise((resolve) => { request.resolve = resolve; });
    vaultRequest = request; vaultDialogGeneration += 1;
    $("vault-passphrase").value = ""; $("vault-confirm").value = "";
    $("vault-title").textContent = mode === "setup" ? "设置一次凭据库密码" : "解锁已保存的密码";
    $("vault-dialog-description").textContent = mode === "setup" ? needsPassword ? "此密码保护本机保存的所有设备密码。设置后继续刚才的操作；以后每次管理器启动只需解锁一次。请妥善保管，工具无法找回。" : "使用当前系统用户的密钥启用加密保存，无需另外设置密码。" : needsPassword ? "输入凭据库密码后，本机所有已保存的设备密码都可继续使用，无需逐台重填。" : "将使用当前系统用户的密钥重新解锁已保存的密码。";
    $("vault-passphrase-field").hidden = !needsPassword;
    $("vault-confirm-field").hidden = mode !== "setup" || !needsPassword;
    $("vault-passphrase").autocomplete = mode === "setup" ? "new-password" : "current-password";
    $("vault-submit").textContent = mode === "setup" ? "设置并继续" : "解锁并继续";
    $("vault-submit").disabled = false; message("vault-error");
    $("vault-dialog").showModal(); (needsPassword ? $("vault-passphrase") : $("vault-submit")).focus();
    return request.promise;
  }
  for (const id of ["vault-close", "vault-dismiss"]) $(id).addEventListener("click", () => closeVaultDialog(false));
  $("vault-dialog").addEventListener("cancel", (event) => { event.preventDefault(); closeVaultDialog(false); });
  $("vault-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!vaultRequest || $("vault-submit").disabled) return;
    const request = vaultRequest, generation = vaultDialogGeneration;
    const passphrase = $("vault-passphrase").value;
    if (!$("vault-passphrase-field").hidden && !passphrase) { message("vault-error", "请输入凭据库密码。", true); $("vault-passphrase").focus(); return; }
    if (!$("vault-confirm-field").hidden && passphrase !== $("vault-confirm").value) { message("vault-error", "两次输入的凭据库密码不一致。", true); $("vault-confirm").focus(); return; }
    $("vault-submit").disabled = true; message("vault-error");
    const params = $("vault-passphrase-field").hidden ? {} : {passphrase};
    $("vault-passphrase").value = ""; $("vault-confirm").value = "";
    try {
      await adminCall("vault." + request.mode, params);
      if (generation !== vaultDialogGeneration || vaultRequest !== request || !dashboard.hasToken()) return;
      if (await refreshAdmin() === false) throw Error("操作已完成，但状态未能刷新，请先重新检查。");
      if (generation !== vaultDialogGeneration || vaultRequest !== request || !dashboard.hasToken()) return;
      closeVaultDialog(true); message("vault-feedback", "已解锁，可复用已保存的设备密码。");
    } catch (error) { if (generation === vaultDialogGeneration && vaultRequest === request) {
      message("vault-error", errorText(error), true);
      if (error.code === "credential_store_unavailable" && !vaultState().configured && $("vault-passphrase-field").hidden) $("vault-error").append(actionButton("改用凭据库密码", () => {
        request.mode = "setup"; $("vault-passphrase-field").hidden = false; $("vault-confirm-field").hidden = false;
        $("vault-title").textContent = "设置一次凭据库密码"; $("vault-submit").textContent = "设置并继续";
        $("vault-dialog-description").textContent = "改用一个凭据库密码保护本机的设备密码，以后每次管理器启动解锁一次。请妥善保管，工具无法找回。";
        $("vault-passphrase").autocomplete = "new-password"; message("vault-error"); $("vault-passphrase").focus();
      }));
    } }
    finally { if (generation === vaultDialogGeneration) $("vault-submit").disabled = false; }
  });
  $("vault-manage").addEventListener("click", () => runButton($("vault-manage"), async () => {
    const vault = vaultState();
    if (vault.state === "unconfigured") await openVaultDialog("setup");
    else if (vault.state === "locked" || vault.state === "unavailable" && vault.configured) await openVaultDialog("unlock");
    else await refreshAdmin();
  }));
  let localLogPlan, localLogReview = 0;
  const clearLogReview = () => {
    localLogReview += 1; localLogPlan = null; $("local-log-apply").hidden = true;
    message("local-log-result");
  };
  $("local-log-days")?.addEventListener("input", clearLogReview);
  $("local-log-preview")?.addEventListener("click", () => runButton($("local-log-preview"), async () => {
    clearLogReview();
    const review = localLogReview;
    const days = Number($("local-log-days").value);
    message("local-log-result", "正在检查可清理的日志…");
    try {
      const result = await adminCall("storage.cleanup", {keep_days: days});
      if (review !== localLogReview) return;
      localLogPlan = result;
      message("local-log-result", result.eligible_streams
        ? `可释放 ${helperBytes(result.eligible_bytes)}。仅清理 ${days} 天前已结束操作的日志，操作结果会保留。`
        : `没有符合条件的日志。本机状态目录使用了 ${helperBytes(result.total_bytes)}。`);
      $("local-log-apply").textContent = `永久清理 ${result.eligible_streams} 份日志`;
      $("local-log-apply").hidden = !result.eligible_streams;
    } catch (error) {
      if (review === localLogReview) message("local-log-result", errorText(error), true);
    }
  }));
  $("local-log-apply")?.addEventListener("click", () => runButton($("local-log-apply"), async () => {
    const plan = localLogPlan;
    if (!plan || !await confirmAction(`清理已预览的 ${plan.eligible_streams} 份本机日志？日志内容无法恢复，操作结果保留。`, {title: "清理本机日志", acceptLabel: "永久清理日志"}) || localLogPlan !== plan) return;
    clearLogReview();
    const review = localLogReview;
    message("local-log-result", `正在清理 ${plan.eligible_streams} 份已确认的日志…`);
    try {
      const result = await adminCall("storage.cleanup", {keep_days: plan.keep_days, expected_plan: plan.plan_id, apply: true});
      if (review === localLogReview) message("local-log-result", `已释放 ${helperBytes(result.released_bytes)}。`);
    } catch (error) {
      if (review === localLogReview) message("local-log-result", errorText(error), true);
    }
  }));
  $("vault-lock").addEventListener("click", () => runButton($("vault-lock"), async () => { await adminCall("vault.lock"); await refreshAdmin(); message("vault-feedback", "已锁定。现有连接保持，后续需要密码的新连接请先解锁。"); }));
  $("vault-use-passphrase").addEventListener("click", () => runButton($("vault-use-passphrase"), async () => { if (!vaultState().configured) await openVaultDialog("setup", true); }));
  function offerVaultFallback(id, error, resume) {
    if (error.code !== "credential_store_unavailable" || vaultState().configured) return;
    $(id).append(actionButton("改用凭据库密码并继续", async () => {
      if (vaultState().configured) return;
      if (await openVaultDialog("setup", true)) await resume();
    }));
  }

  const passwordLabels = {login:"登录", transfer:"文件账号", jump:"跳板机", "transfer.jump":"文件跳板机"};
  function passwordAccount(config, endpoint) {
    if (endpoint === "login") return config;
    if (endpoint === "transfer.jump") return config.transfer?.jump;
    return config[endpoint];
  }
  function canUpdatePassword(item,endpoint) {
    return Boolean(helperIdentity(item) && Object.hasOwn(passwordLabels,endpoint) &&
      (item.password_endpoints === undefined || (Array.isArray(item.password_endpoints) && item.password_endpoints.includes(endpoint))));
  }
  function passwordRepairEndpoint(item,channel,route) {
    if (!item?.config || (route && !["target","transfer","jump","transfer.jump"].includes(route))) return;
    const file = channel === "file" && item.config.transfer;
    const jump = ["jump","transfer.jump"].includes(route);
    if (jump && channel === "file" && !fileJump(item.config)) return;
    const endpoint = jump ? (file?.jump ? "transfer.jump" : "jump") : file ? "transfer" : "login";
    if (!canUpdatePassword(item,endpoint) || (endpoint === "transfer" && !item.file_endpoint?.available)) return;
    // File overrides inherit authentication fields even when the login or port is separate.
    const account = endpoint === "transfer" ? {...item.config,...file,protocol:"ssh",login_steps:null,login_flow:null}
      : passwordAccount(item.config,endpoint);
    if (!account || account.protocol === "telnet" || account.client_keys?.length || account.password_env ||
        account.passphrase_env || account.passphrase_ref || account.login_steps?.length || account.login_flow) return;
    return endpoint;
  }
  dashboard.canPromptFilePassword = (item,route) => Boolean(passwordRepairEndpoint(item,"file",route));
  async function repairLogin(item, channel, code, route, resume) {
    if (["credential_locked","vault_locked"].includes(code)) {
      if (await openVaultDialog("unlock") && dashboard.hasToken()) {
        const latest = deviceByName(item.name);
        if (helperIdentityMatches(latest,item)) await resume(latest);
      }
      return true;
    }
    const endpoint = passwordRepairEndpoint(item,channel,route);
    if (!endpoint) return false;
    openPasswordEditor(item, {endpoint,resume});
    return true;
  }
  function closePasswordEditor() {
    clearTimeout(passwordTarget?.retry);
    passwordTarget = null; passwordDialogGeneration += 1;
    $("device-password-new").value = ""; $("device-password-dialog").close();
  }
  function passwordAction(target) {
    if (target.pending) return "查询保存结果";
    if (target.resume) return "保存并继续";
    if (target.replacing || $("device-password-new").value || !credentialAvailable(target.reference)) return "保存密码";
    return target.endpoint === "login" && target.reference.startsWith("memory:") &&
      $("device-password-remember").checked ? "记住当前密码" : "完成";
  }
  function updatePasswordAction() {
    if (passwordTarget && !$("device-password-save").disabled) $("device-password-save").textContent = passwordAction(passwordTarget);
  }
  $("device-password-new").addEventListener("input",updatePasswordAction);
  $("device-password-remember").addEventListener("change",updatePasswordAction);
  function passwordFields(target) {
    const checking = Boolean(target.pending);
    $("device-password-value").hidden = checking;
    $("device-password-storage").hidden = checking;
    $("device-password-current").textContent = checking ? "请求号 " + target.pending.request_id :
      target.resume ? "" : target.endpoint !== "login" && target.reference?.startsWith("memory:") &&
        credentialAvailable(target.reference) ? "当前密码仅本次有效，留空保留。" : passwordState(target.reference);
    $("device-password-save").textContent = passwordAction(target);
    if (checking) $("device-password-new").value = "";
  }
  function openPasswordEditor(item, {endpoint = "login",resume} = {}) {
    if (!canUpdatePassword(item,endpoint) || !helperIdentityMatches(item,deviceByName(item.name))) return;
    const cfg = passwordAccount(item.config,endpoint);
    const account = endpoint === "transfer" ? item.file_endpoint : cfg;
    const host = account.host.includes(":") ? "[" + account.host + "]" : account.host;
    const port = account.port || (account.protocol === "telnet" ? 23 : 22);
    const user = account.username || "当前用户";
    passwordTarget = {name:item.name, revision:admin.revision, credentialRevision:admin.credential_revision,
      reference:cfg.password_ref, item, endpoint, resume};
    passwordDialogGeneration += 1;
    const kind = passwordLabels[endpoint];
    $("device-password-label").textContent = kind + "密码";
    $("device-password-title").textContent = (resume ? "输入" : "更新") + kind + "密码 · " + deviceTitle(item.name);
    $("device-password-address").textContent = user + "@" + host + ":" + port;
    $("device-password-new").value = "";
    $("device-password-new").placeholder = !resume && credentialAvailable(cfg.password_ref) ? "留空保留当前密码" : "输入"+kind+"密码";
    passwordTarget.pending = window.rmgPasswordReceipts.read(passwordTarget);
    $("device-password-remember").checked = true; $("device-password-save").disabled = false;
    passwordFields(passwordTarget);
    message("device-password-error"); $("device-password-dialog").showModal();
    if (passwordTarget.pending) void saveDevicePassword();
    else $("device-password-new").focus();
  }
  for (const id of ["device-password-close", "device-password-dismiss"]) $(id).addEventListener("click", closePasswordEditor);
  $("device-password-dialog").addEventListener("cancel", (event) => { event.preventDefault(); closePasswordEditor(); });
  $("device-password-form").addEventListener("submit", event => {
    event.preventDefault();
    return saveDevicePassword();
  });
  function waitForPasswordReceipt(target, result) {
    passwordFields(target);
    message("device-password-error", "上次保存的结果还未确认，未重复提交。");
    if (window.rmgPasswordReceipts.uncertain(target,target.pending,result)) {
      // A missing receipt is not proof that the write failed. Recheck once
      // more before accepting a deliberate replacement, never a replay.
      $("device-password-error").append(actionButton("已核对，另行填写", () => saveDevicePassword(true)));
      return;
    }
    const delay = [1200,4000][target.attempts || 0];
    if (!delay) return;
    target.attempts = (target.attempts || 0) + 1;
    target.retry = setTimeout(() => {
      if (passwordTarget === target && target.pending && dashboard.hasToken()) void saveDevicePassword();
    }, delay);
  }
  async function saveDevicePassword(replace = false) {
    if (!passwordTarget || $("device-password-save").disabled || !dashboard.hasToken()) return;
    const target = passwordTarget, generation = passwordDialogGeneration;
    const active = () => generation === passwordDialogGeneration && passwordTarget === target && dashboard.hasToken();
    clearTimeout(target.retry);
    const value = $("device-password-new").value, remember = Boolean($("device-password-remember").checked);
    if (!target.pending && !value && (target.replacing || target.resume || !credentialAvailable(target.reference))) {
      message("device-password-error", "请填写新密码，已保存的密码可以先解锁。", true); return;
    }
    if (!target.pending && !value && (!remember || target.endpoint !== "login" || !target.reference?.startsWith("memory:"))) {
      closePasswordEditor();
      return;
    }
    $("device-password-save").disabled = true;
    try {
      if (!target.pending && remember && (value || target.reference?.startsWith("memory:")) && !await ensureVaultReady()) return;
      if (!active()) return;
      const item = target.item;
      let saved;
      const latestAccount = deviceByName(target.name);
      if (!target.pending && (!helperIdentityMatches(item,latestAccount) || !canUpdatePassword(latestAccount,target.endpoint))) {
        $("device-password-new").value = "";
        message("device-password-error", "此设备的登录设置已变化，请重新打开。", true);
        return;
      }
      if (target.pending || remember) {
        const receipts = window.rmgPasswordReceipts, querying = Boolean(target.pending);
        const record = target.pending ||= receipts.reserve(target, identifier());
        const identity = {name:item.name, request_id:record.request_id};
        const query = () => {
          if (!active()) return;
          passwordFields(target);
          message("device-password-error", "正在核对上次的保存结果…");
          return adminCall("target.password.status", identity);
        };
        if (!querying) $("device-password-save").textContent = "保存中…";
        const save = () => value
          ? adminCall("target.password.set", {...identity, password:value,endpoint:target.endpoint,
            expected_revision:target.revision,expected_generation:item.target_generation,
            expected_fingerprint:item.target_config_fingerprint})
          : adminCall("target.password.save", {...identity,...expectedBinding(item),
            expected_revision:target.revision,expected_credential_revision:target.credentialRevision,
            remember_password:true,dry_run:false});
        saved = querying ? await query() : await receipts.submit(target,record,save,query);
        if (!active()) return;
        if (!receipts.final(target,record,saved)) {
          if (!replace || !receipts.uncertain(target,record,saved)) return waitForPasswordReceipt(target,saved);
          const current = await readAdmin();
          if (!active()) return;
          const latest = current.targets.find(t => t.name === target.name);
          if (!helperIdentityMatches(item,latest) || current.revision !== target.revision) {
            message("device-password-error", "设备配置已变化。请关闭并重新打开，核对当前账号。");
            await refreshAdmin();
            return;
          }
          // Keep the old locator across cancellation until a human submits a new value.
          target.pending = null;
          target.replacing = true;
          target.attempts = 0;
          passwordFields(target);
          $("device-password-new").placeholder = "输入新密码";
          $("device-password-current").textContent = "原请求仍待核对 " + record.request_id;
          message("device-password-error", "保存后将替换当前账号的密码。");
          $("device-password-new").focus();
          return;
        }
        receipts.clear(target,record);
        target.pending = null;
        if (saved.state === "not_applied") {
          passwordFields(target);
          message("device-password-error", "上次密码没有生效，请重新填写。");
          $("device-password-new").focus();
          return;
        }
      } else {
        const params = {name:target.name,expected_revision:target.revision,remember_password:false,dry_run:false,
          password:value,...expectedBinding(item)};
        if (target.endpoint !== "login") params.endpoint = target.endpoint;
        saved = await adminCall("target.password.save", params);
      }
      if (!active()) return;
      closePasswordEditor();
      await refreshAdmin();
      if (generation + 1 !== passwordDialogGeneration || !dashboard.hasToken()) return;
      const latest = deviceByName(target.name);
      if (target.resume && latest && saved.name === target.name && saved.revision === admin.revision &&
          latest.target_generation === item.target_generation && dashboard.hasToken()) return target.resume(latest);
      if (target.resume) dashboard.notice("本机密码已保存。设备配置已变化，未继续连接。");
      else if (latest?.target_generation !== item.target_generation) dashboard.notice("原设备的本机密码已保存。");
      else dashboard.notice((remember ? "已在本机记住 " : "已为本次连接保存 ") +
        deviceTitle(target.name) + " 的" + passwordLabels[target.endpoint] + "密码。", "success");
    } catch (error) { if (active()) {
      if (target.pending && window.rmgPasswordReceipts.read(target)) return waitForPasswordReceipt(target);
      target.pending = null;
      passwordFields(target);
      message("device-password-error", errorText(error), true);
      offerVaultFallback("device-password-error", error, async () => { if (generation === passwordDialogGeneration && passwordTarget === target) $("device-password-form").requestSubmit(); });
    } }
    finally { if (generation === passwordDialogGeneration) $("device-password-save").disabled = false; }
  }

  $("close-device-maintenance").addEventListener("click", closeDeviceMaintenance);
  $("device-maintenance").addEventListener("close", () => { if (!$("device-maintenance").open) resetDeviceMaintenance(); });
  for (const [key, route] of Object.entries(hostKeyRoutes)) {
    $("hostkey-" + key).addEventListener("click", () => setHostKeyEndpoint(route));
  }
  function clearHostKeyReview() {
    if (!hostKeyReview) return;
    hostKeyReview = null;
    $("device-action-result").replaceChildren();
  }
  // A missing local trust file can be reported before SSH even reaches the
  // device. Only ask for human verification after obtaining a real key.
  async function inspectHostKey(item, channel, diagnosticRoute) {
    const routes = connectionHostKeyRoutes(item.config,channel);
    const first = channel === "file" && routes[0] === "transfer" ? "transfer" : "target";
    const jump = first === "target" ? "jump" : "transfer.jump";
    const route = ["jump","transfer.jump"].includes(diagnosticRoute) ? jump : first;
    if (!routes.includes(route) || !helperIdentity(item)) throw new Error("当前连接端点已变化，请重新选择设备。");
    const inspect = route => adminCall("hostkey.probe",{name:item.name,route,...expectedBinding(item)});
    try { return await inspect(route); }
    catch (error) {
      if (error.code === "host_key_untrusted" && error.details?.diagnostic?.route === "jump" &&
          route !== jump && routes.includes(jump)) return inspect(jump);
      throw error;
    }
  }
  dashboard.inspectHostKey = inspectHostKey;
  function beginHostKeyReview(item, channel, diagnosticRoute, resume, probe) {
    const routes = connectionHostKeyRoutes(item.config, channel);
    if (!routes.length) {
      message("device-feedback", "此连接尚未配置 SSH 端点。请先编辑连接信息。", true);
      return;
    }
    const route = channel === "file" && routes[0] === "transfer" ?
      ({target: "transfer", jump: "transfer.jump"}[diagnosticRoute] || diagnosticRoute) : diagnosticRoute;
    const known = routes.includes(route) ? route : routes.length === 1 ? routes[0] : null;
    clearHostKeyReview();
    openDeviceMaintenance(item, "hostkey");
    showHostKeyEndpoints(known ? [known] : routes, channel);
    if (known) return readHostKey(item, known, resume, probe);
    showResult("device-action-result", "核对 SSH 指纹 · " + item.name, "选择要核对的端点后读取指纹。");
    $("probe-hostkey").focus({preventScroll: true});
  }
  document.addEventListener("rmg:view-changed", closeDeviceMaintenance);
  $("probe-hostkey").addEventListener("click", event => runButton(event.currentTarget,
    () => readHostKey(deviceByName(targetName()), $("hostkey-endpoint").value, hostKeyReview?.resume)));
  async function readHostKey(item, route, resume, inspected) {
    if (!item || !dashboard.hasToken()) return;
    if (!connectionHostKeyRoutes(item.config).includes(route)) return;
    if (!helperIdentity(item)) {
      showResult("device-action-result", "设备身份待核实", "请刷新设备列表后重新读取指纹。");
      return;
    }
    const {name} = item, binding = loginBinding(item), revision = admin.revision, navigation = navigationGeneration;
    const channel = $("hostkey-maintenance").dataset.channel;
    const review = {name, route, resume, pending: true};
    if (hostKeyReview?.pending && hostKeyReview.name === name && hostKeyReview.route === route) return;
    hostKeyReview = review;
    const selected = () => $("device-maintenance").open && navigationGeneration === navigation && deviceContext === name && $("hostkey-endpoint").value === route && dashboard.hasToken();
    const current = () => hostKeyReview === review && selected() && admin.revision === revision &&
      deviceByName(name) && loginBinding(deviceByName(name)) === binding;
    const box = $("device-action-result");
    $("probe-hostkey").hidden = true;
    showResult("device-action-result", "正在读取 SSH 主机指纹…", "");
    box.scrollIntoView({block: "nearest"});
    let probe;
    try {
      probe = inspected || await adminCall("hostkey.probe", {name, route, ...expectedBinding(item)});
    } catch (error) {
      if (current()) {
        $("probe-hostkey").hidden = false;
        showResult("device-action-result", "读取指纹失败 · " + name, errorText(error));
        const jump = route === "transfer" ? "transfer.jump" : route === "target" ? "jump" : "";
        if (jump && error.code === "host_key_untrusted" && error.details?.diagnostic?.route === "jump" &&
            connectionHostKeyRoutes(item.config).includes(jump)) {
          box.append(actionButton("先核对跳板指纹", () => {
            showHostKeyEndpoints([jump], channel);
            return readHostKey(item, jump);
          }));
        }
      }
      return;
    } finally { review.pending = false; }
    if (!current()) {
      if (hostKeyReview === review && selected()) showResult("device-action-result", "连接配置已变化", "请核对当前端点并重新读取指纹。");
      return;
    }
    if (probe.name !== name || probe.route !== route || probe.revision !== revision || !helperIdentityMatches(probe, item)) {
      showResult("device-action-result", "连接配置已变化", "请刷新设备列表，核对端点后重新读取指纹。");
      return;
    }
    const previous = probe.previous_fingerprints || [];
    const changed = probe.identity_state === "changed" || previous.length > 0 && !previous.includes(probe.fingerprint);
    if (probe.identity_state === "revoked") {
      showResult("device-action-result", "公钥已撤销，连接已停止", "请向设备管理员核实密钥。不能继续使用这把公钥。");
      return;
    }
    if (probe.trusted && probe.identity_state === "verified") {
      if (resume && current()) {
        closeDeviceMaintenance();
        return resume(item);
      }
      showResult("device-action-result", "主机身份已验证", probe.host + ":" + probe.port + " · " + probe.fingerprint);
      return;
    }
    box.replaceChildren(node("h3", changed ? "主机密钥已变化" : "首次连接此主机"));
    const identity = node("dl", null, "facts");
    for (const [label, value] of [["服务器端点", `${probe.host}:${probe.port}`], ["公钥算法", probe.algorithm],
      ["原已信任指纹", previous.join("\n") || "尚无记录"], ["本次读取指纹", probe.fingerprint]]) identity.append(node("dt", label), node("dd", value));
    box.append(identity);
    const help = node("p", (changed ? "本次指纹与已有记录不同。" : "") + "请通过设备控制台或管理员核对当前指纹。", "advice");
    const label = node("label", "输入从可信来源核对的指纹");
    const input = node("input"); input.id = "verified-hostkey-fingerprint"; input.autocomplete = "off"; input.spellcheck = false; input.placeholder = "SHA256:…"; label.append(input);
    const replaceLabel = node("label", null, "checkbox"); const replace = node("input"); replace.type = "checkbox";
    replace.id = "replace-hostkey";
    replaceLabel.append(replace, document.createTextNode("已核实新指纹，替换此端点原已信任的公钥"));
    const retest = channel !== "file" && item.config.protocol === "ssh" && (route === "target" || route === "jump");
    const valid = () => current() && probe.expires_at > Date.now() / 1000;
    async function afterTrust(saved, refreshed) {
      if (!selected()) return;
      hostKeyReview = null;
      const latest = deviceByName(name);
      if (!saved.trusted || saved.name !== name || saved.fingerprint !== probe.fingerprint ||
          !helperIdentity(saved) || saved.target_generation !== probe.target_generation) {
        showResult("device-action-result", "保存结果待核实", "回执与已核对的设备不一致。请刷新后核实此端点的主机身份。");
        return;
      }
      const reviewed = refreshed && saved.revision === admin.revision && helperIdentityMatches(saved, latest);
      if (resume && reviewed) { closeDeviceMaintenance(); await resume(latest); }
      else if (retest && reviewed) { closeDeviceMaintenance(); await testDevice(latest); }
      else {
        const message = retest ? "请刷新设备列表并核对当前连接，再测试登录。" : "已更新此端点的主机身份。";
        if ($("device-maintenance").open && maintenanceMode === "hostkey") showResult("device-action-result", "已保存主机身份 · " + name, message);
        else dashboard.notice(name + " · " + message, "success");
      }
    }
    const trust = actionButton(changed ? "替换指纹并继续" : "信任并继续", async () => {
      if (!current()) {
        if (hostKeyReview === review && selected()) {
          $("probe-hostkey").hidden = false;
          showResult("device-action-result", "连接配置已变化", "请核对当前设备后重新读取指纹。");
        }
        return;
      }
      if (!valid()) {
        const renewed = await adminCall("hostkey.probe", {name,route,...expectedBinding(item)});
        if (!current()) return;
        if (renewed.fingerprint !== probe.fingerprint || renewed.identity_state !== probe.identity_state ||
            renewed.host !== probe.host || renewed.port !== probe.port || !helperIdentityMatches(renewed,item) ||
            renewed.revision !== revision || renewed.name !== name || renewed.route !== route ||
            stringify(renewed.previous_fingerprints) !== stringify(probe.previous_fingerprints)) {
          return readHostKey(item,route,resume);
        }
        probe = renewed;
      }
      if (input.value.trim() !== probe.fingerprint) throw new Error("输入指纹与探测值不一致。请先核对可信来源。");
      if (changed && !replace.checked) throw new Error("请先确认是否替换此端点原已信任的公钥。");
      try {
        review.saving = true;
        await previewChange("hostkey.trust", {probe_id: probe.probe_id, fingerprint: input.value.trim(), expected_revision: revision, confirmed: true, replace: changed && replace.checked},
          "保存已核实的主机身份", afterTrust, retest ? "保存并重新测试" : "保存主机身份", valid);
      } catch (error) {
        if (hostKeyReview === review && selected()) {
          hostKeyReview = null;
          $("probe-hostkey").hidden = false;
          showResult("device-action-result", "未保存主机身份 · " + name, errorText(error) + " 请核对当前端点并重新读取指纹。");
        }
      } finally { review.saving = false; }
    }, "primary");
    box.append(help, label);
    if (changed) box.append(replaceLabel);
    box.append(trust);
    function updateTrustAction() { trust.disabled = input.value.trim() !== probe.fingerprint || changed && !replace.checked; }
    input.addEventListener("input", updateTrustAction);
    input.addEventListener("keydown", event => {
      if (event.key === "Enter" && !event.isComposing && !trust.disabled) { event.preventDefault(); trust.click(); }
    });
    replace.addEventListener("change", updateTrustAction);
    updateTrustAction();
    window.rmgMotion?.reveal(identity, "status");
    input.focus();
  }
  function locateHelperCard() {
    const name = $("manage-target").value;
    if (!name) { showResult("device-action-result", "请先选择设备", "添加或选择一台设备后再操作 Helper。"); return; }
    const item = deviceByName(name);
    if (!item) return;
    closeDeviceMaintenance(); revealDeviceCard(item); selectDevice(item, true);
    deviceRows.get(name)?.openTools();
    const panel = helperPanels.get(name);
    panel?.element.scrollIntoView({block: "center"});
    panel?.check.focus({preventScroll: true});
  }
  $("helper-locate").addEventListener("click", locateHelperCard);
  $("helper-job-ids").addEventListener("input", () => {
    helperCleanupGeneration += 1;
    $("device-action-result").replaceChildren();
  });
  $("helper-cleanup").addEventListener("click", (event) => runButton(event.currentTarget, async () => {
    const item = reviewedDevice(deviceContext);
    if (!item) return;
    const generation = ++helperCleanupGeneration, context = maintenanceContext(item, "helper");
    const valid = () => generation === helperCleanupGeneration && context();
    if (!valid()) return;
    const {name} = item, path = "targets/" + encodeURIComponent(name) + "/helper/cleanup";
    const jobIds = $("helper-job-ids").value.split(/[\s,]+/).filter(Boolean);
    if (!jobIds.length || jobIds.length > 100) throw new Error("请填写 1 到 100 个原作业 ID。也可以到对应任务详情直接预览日志清理。");
    showResult("device-action-result", "正在预览日志清理 · " + name, "正在检查所选作业。");
    let plan;
    try { plan = await dashboard.api(path, "POST", {job_ids: jobIds, apply: false}); }
    catch (error) {
      if (valid()) showResult("device-action-result", "日志清理预览失败 · " + name, errorText(error));
      return;
    }
    if (!valid()) return;
    showResult("device-action-result", "Helper 日志清理预览 · " + name, plan);
    let submitted = false;
    const apply = actionButton("按此预览清理日志", async () => {
      if (submitted || !valid()) return;
      const confirmed = await confirmAction(`永久清理 ${name} 上 ${jobIds.length} 个已结束作业的日志？日志不可恢复，作业 ID 和退出结果会保留。`,
        {title: "清理作业日志 · " + name, acceptLabel: "永久清理日志"});
      if (!confirmed || !valid()) return;
      submitted = true;
      try {
        const result = await dashboard.api(path, "POST", {job_ids: jobIds, apply: true, expected_plan: plan.plan_id});
        if (valid()) showResult("device-action-result", "日志清理结果 · " + name, result);
      } catch (error) {
        if (valid()) showResult("device-action-result", "日志清理结果待核实 · " + name, errorText(error) + " 请先检查原作业记录。");
      }
    }, "danger");
    apply.disabled = !plan.plan_id || !(plan.jobs || []).length || (plan.jobs || []).some((item) => !item.eligible);
    $("device-action-result").append(apply);
  }));

  function renderProfiles() {
    const list = $("profile-list"); list.replaceChildren();
    if (!admin.profiles?.length) list.append(node("p", "暂无专用前台模板", "empty"));
    for (const item of admin.profiles || []) {
      const card = node("article", null, "target-card");
      card.append(node("h3", item.name), node("p", item.config.enter || "直接观察默认终端", "monospace"), node("p", "提示符 · " + (item.config.prompt || "未设置，无法验证已进入"), "small"));
      const target = node("select"); target.setAttribute("aria-label", item.name + " 的测试设备");
      const devices = admin.targets || [];
      for (const device of devices) { const option = node("option", device.name); option.value = device.name; target.append(option); }
      const actions = node("div", null, "actions");
      const finishTest = actionButton("结束本次查询", async () => {
        if (!await confirmAction("结束查询不会关闭已打开的会话。请先检查会话列表，确认后再开始新测试。继续？")) return;
        pendingProfileTests.delete(item.name); test.textContent = "测试并打开会话"; finishTest.hidden = true;
      });
      finishTest.hidden = !pendingProfileTests.has(item.name);
      const test = actionButton(pendingProfileTests.has(item.name) ? "查询上次测试结果" : "测试并打开会话", async () => {
        const lookup = pendingProfileTests.has(item.name);
        if (!lookup) {
          if (!target.value) throw new Error("请先添加设备。");
          const selectedTarget = target.value;
          const reviewed = devices.find(device => device.name === selectedTarget);
          if (!helperIdentity(reviewed)) throw new Error("请刷新并重新选择设备。");
          if (!await confirmAction(`在 ${selectedTarget} 打开会话并发送模板 ${item.name} 的进入命令？测试后会话保留，可手动退出或关闭。`) || target.value !== selectedTarget) return;
          pendingProfileTests.set(item.name, {target: selectedTarget, ...expectedBinding(reviewed), request_id: identifier()});
        }
        finishTest.hidden = false;
        test.textContent = "查询上次测试结果";
        const original = pendingProfileTests.get(item.name);
        let result;
        try { result = lookup ? await openingReceipt(original) : await sessionApi("profiles/" + encodeURIComponent(item.name) + "/test", original); }
        catch (error) {
          if (error.details?.open_outcome === "not_started") {
            pendingProfileTests.delete(item.name); test.textContent = "测试并打开会话"; finishTest.hidden = true;
            await refreshAdmin();
          }
          throw error;
        }
        if (!result.id) throw new Error("连接结果未确认，请查询原请求，不要重新测试。请求编号：" + (result.open_request_id || result.request_id));
        pendingProfileTests.delete(item.name); test.textContent = "测试并打开会话"; finishTest.hidden = true;
        await dashboard.refreshOverview(); if (!await navigate("sessions")) return; await selectSession(result.id, undefined, {detail: true});
      });
      test.disabled = !pendingProfileTests.has(item.name) && !(admin.targets || []).length;
      actions.append(actionButton("编辑", () => editProfile(item)), target, test, finishTest, actionButton("删除", () => previewChange("profile.delete", {name: item.name, expected_revision: admin.revision}, "删除前台模板 " + item.name), "danger"));
      card.append(actions); list.append(card);
    }
  }
  async function editProfile(item = null) {
    interactionGeneration += 1;
    if (!await discardDraft("前台模板")) return;
    editingProfile = item?.name || null; profileRevision = admin?.revision;
    const config = item?.config || {};
    $("profile-name").value = item?.name || ""; $("profile-name").disabled = Boolean(item);
    for (const [field, key] of [["label", "name"], ["enter", "enter"], ["prompt", "prompt"], ["exit", "exit"], ["exit-prompt", "exit_prompt"]]) $("profile-" + field).value = config[key] || "";
    $("profile-timeout").value = config.timeout || 15;
    $("profile-form").hidden = false; message("profile-error"); $("profile-form").scrollIntoView();
    rememberDraft("前台模板"); $(editingProfile ? "profile-enter" : "profile-name").focus();
  }
  $("add-profile").addEventListener("click", () => editProfile());
  $("close-profile").addEventListener("click", async () => { if (await discardDraft("前台模板")) $("profile-form").hidden = true; });
  $("profile-form").addEventListener("submit", async (event) => {
    event.preventDefault(); const submit = event.submitter; if (submit.disabled) return; submit.disabled = true;
    try {
      const config = {timeout: Number($("profile-timeout").value)};
      for (const [field, key] of [["label", "name"], ["enter", "enter"], ["prompt", "prompt"], ["exit", "exit"], ["exit-prompt", "exit_prompt"]]) if ($("profile-" + field).value) config[key] = $("profile-" + field).value;
      // Validation is server-side because these patterns use Python, not JavaScript, regex syntax.
      const name = $("profile-name").value.trim();
      const params = {name, expected_revision: profileRevision};
      if (editingProfile) params.patch = Object.fromEntries(["name", "enter", "prompt", "exit", "exit_prompt", "timeout"].map((key) => [key, config[key] ?? null]));
      else params.config = config;
      await previewChange(editingProfile ? "profile.patch" : "profile.create", params, "保存前台模板 " + name, () => { rememberDraft("前台模板"); $("profile-form").hidden = true; dashboard.notice("前台模板已保存。", "success"); });
      message("profile-error");
    } catch (error) { message("profile-error", errorText(error), true); }
    finally { submit.disabled = false; }
  });

  const toggleShortcuts = $("toggle-shortcut-commands");
  const shortcutPanel = $("single-command-panel");
  toggleShortcuts.addEventListener("click", () => {
    if (!shortcutPanel.open) shortcutPanel.showModal();
    $("shortcut-commands-heading").focus({preventScroll: true});
  });
  async function closeShortcutCommands() {
    if (!await discardDraft("快捷命令")) return;
    templateEditEpoch += 1;
    $("template-form").hidden = true;
    shortcutPanel.close();
    toggleShortcuts.hidden = !admin?.operation_templates?.length;
    (toggleShortcuts.hidden ? $("page-heading") : toggleShortcuts).focus({preventScroll: true});
  }
  $("close-shortcut-commands").addEventListener("click", closeShortcutCommands);
  shortcutPanel.addEventListener("cancel", event => { event.preventDefault(); void closeShortcutCommands(); });
  dashboard.onBackdropClick?.(shortcutPanel, () => void closeShortcutCommands());
  document.addEventListener("rmg:before-view-change", () => { if (shortcutPanel.open) shortcutPanel.close(); });
  document.addEventListener("rmg:console-lock", () => { if (shortcutPanel.open) shortcutPanel.close(); });
  function showShortcutReceipt(name, target, result) {
    const taskId = result.task?.id || result.task_id || result.id;
    message("template-feedback", `已向 ${target} 提交“${name}”`);
    if (!taskId) return;
    $("template-feedback").append(actionButton("查看任务", async () => {
      const navigation = navigationGeneration + 1;
      if (!await navigate("tasks") || currentView !== "tasks" || navigation !== navigationGeneration) return;
      await dashboard.selectTask?.(taskId);
    }));
  }
  function renderTemplates() {
    const list = $("template-list"), targets = (admin.targets || []).map((item) => item.name);
    toggleShortcuts.hidden = !admin.operation_templates?.length && !shortcutPanel.open;
    const signature = stringify([admin.operation_templates, targets]);
    if (signature === renderedTemplates) return;
    renderedTemplates = signature;
    const focusedTarget = list.contains(document.activeElement) ? document.activeElement?.dataset?.templateTarget : null;
    list.replaceChildren();
    const names = new Set((admin.operation_templates || []).map((item) => item.name));
    for (const name of templateTargets.keys()) if (!names.has(name)) templateTargets.delete(name);
    if (!admin.operation_templates?.length) list.append(node("p", "没有旧快捷命令", "empty"));
    for (const item of admin.operation_templates || []) {
      const card = node("article", null, "target-card");
      card.append(node("h3", item.name), node("p", item.config.description || (item.config.kind === "job" ? "持久作业" : "短命令"), "small"), node("pre", item.config.command));
      const target = node("select"); target.setAttribute("aria-label", item.name + " 的执行设备");
      target.dataset ||= {}; target.dataset.templateTarget = item.name;
      const devices = admin.targets || [];
      const placeholder = node("option", "选择执行设备"); placeholder.value = ""; target.append(placeholder);
      for (const device of devices) { const option = node("option", device.name); option.value = device.name; target.append(option); }
      if (!templateTargets.get(item.name)) templateTargets.set(item.name, devices.length === 1 ? devices[0].name : "");
      const selected = templateTargets.get(item.name);
      if (selected && !targets.includes(selected)) {
        const missing = node("option", selected + "（设备已移除，请重新选择）"); missing.value = selected; missing.disabled = true; target.append(missing);
      }
      target.value = selected || "";
      target.hidden = !devices.length || (devices.length === 1 && target.value === devices[0].name);
      const run = actionButton("预览并运行", async () => {
        const selectedTarget = target.value;
        if (!(admin.targets || []).some((device) => device.name === selectedTarget)) throw new Error("所选设备不可用，请重新选择执行设备。");
        await previewChange("template.run", {name: item.name, target: selectedTarget, expected_revision: admin.revision, request_id: identifier()},
          "运行快捷命令 " + item.name, (result) => showShortcutReceipt(item.name, selectedTarget, result), "执行命令");
      });
      run.disabled = !targets.includes(target.value);
      target.addEventListener("change", () => { interactionGeneration += 1; templateTargets.set(item.name, target.value); run.disabled = !(admin.targets || []).some((device) => device.name === target.value); });
      const actions = node("div", null, "actions");
      const edit = actionButton("编辑命令", () => editTemplate(item));
      if (devices.length) {
        if (target.hidden) actions.append(node("span", "设备 · " + target.value, "small"));
        actions.append(target, run);
      } else actions.append(actionButton("添加执行设备", async () => {
        if (!await navigate("devices")) return;
        await refreshAdmin(); editDevice();
      }));
      actions.append(edit);
      const manage = window.rmgDetailViews.create("管理命令",
        actionButton("删除命令", () => previewChange("template.delete", {name: item.name, expected_revision: admin.revision}, "删除快捷命令 " + item.name, null, "删除此命令"), "danger"));
      card.append(actions, manage); list.append(card);
      if (focusedTarget === item.name && currentView === "operations") (target.hidden ? run : target).focus({preventScroll: true});
    }
  }
  async function editTemplate(item) {
    interactionGeneration += 1;
    if (!await discardDraft("快捷命令")) return;
    templateEditEpoch += 1;
    editingTemplate = item.name; templateRevision = admin?.revision;
    const config = item.config;
    $("template-name").value = item.name; $("template-name").disabled = true;
    $("template-kind").value = config.kind;
    globalThis.window?.rmgWorkViews?.sync("template-kind");
    const isJob = $("template-kind").value === "job";
    $("template-timeout").disabled = isJob; $("template-timeout-field").hidden = isJob;
    for (const key of ["description", "command", "cwd", "timeout"]) $("template-" + key).value = config[key] ?? "";
    $("template-form").hidden = false; message("template-error"); message("template-feedback"); $("template-form").scrollIntoView({block: "nearest"});
    rememberDraft("快捷命令"); $("template-command").focus();
  }
  $("template-kind").addEventListener("change", () => {
    const isJob = $("template-kind").value === "job";
    $("template-timeout").disabled = isJob; $("template-timeout-field").hidden = isJob;
  });
  $("close-template").addEventListener("click", async () => {
    if (!await discardDraft("快捷命令")) return;
    templateEditEpoch += 1; $("template-form").hidden = true;
    $("shortcut-commands-heading").focus({preventScroll: true});
  });
  $("template-form").addEventListener("submit", async (event) => {
    event.preventDefault(); const submit = event.submitter; if (submit.disabled) return;
    const name = editingTemplate;
    if (!name) return;
    const epoch = templateEditEpoch, draft = drafts.get("快捷命令"), submitted = draftValue(draft);
    submit.disabled = true; submit.setAttribute("aria-busy", "true");
    message("template-error", "正在保存命令…");
    try {
      const config = {kind: $("template-kind").value, command: $("template-command").value, description: $("template-description").value};
      if ($("template-cwd").value) config.cwd = $("template-cwd").value;
      if (config.kind === "exec" && $("template-timeout").value !== "") config.timeout = Number($("template-timeout").value);
      const params = {name, expected_revision: templateRevision, dry_run: false,
        patch: {...config, cwd: config.cwd ?? null, timeout: config.timeout ?? null}};
      const saved = await adminCall("template.patch", params);
      if (!dashboard.hasToken()) return;
      if (epoch === templateEditEpoch) {
        templateRevision = saved.revision;
        draft.baseline = submitted;
        message("template-error");
        if (draftValue(draft) === submitted) {
          rememberDraft("快捷命令"); $("template-form").hidden = true;
          if (currentView === "operations") $("shortcut-commands-heading").focus({preventScroll: true});
        }
      }
      message("template-feedback", `已保存“${params.name}”`);
      await refreshAdmin();
    } catch (error) {
      if (epoch === templateEditEpoch && dashboard.hasToken()) {
        message("template-error", error.code === "manager_unreachable" ? "保存回执未收到，请刷新并检查命令列表。" : errorText(error), true);
      }
    } finally { submit.disabled = false; submit.removeAttribute("aria-busy"); }
  });

  function renderCredentials() {
    const list = $("credential-list"); list.replaceChildren();
    const revision = admin.credential_revision;
    const retainedList = node("div");
    const oldCount = (admin.credentials || []).filter((item) => item.retained).length;
    const retained = window.rmgDetailViews.create(`保留的旧密码 · ${oldCount} 项`,
      node("p", "修改设备密码时保留旧版本，供恢复旧配置使用。清理后，旧配置引用这些密码时需要重新输入。", "small"), retainedList);
    for (const item of admin.credentials || []) {
      const row = node("div", null, "activity-row");
      const persistent = item.storage === "persistent" || item.reference?.startsWith("vault:");
      const name = item.display_name || item.name || "密码引用";
      const usage = (item.used_by || []).map((use) => `${use.target} · ${{password_ref: "登录密码", passphrase_ref: "私钥口令", "jump.password_ref": "跳板密码", "transfer.password_ref": "传包密码", "transfer.jump.password_ref": "文件跳板密码"}[use.field] || "连接密码"}`).join("；");
      const info = node("div"); info.append(node("strong", name), node("p", persistent ? "已加密保存 · " + (item.locked ? "需要解锁" : item.available === false ? "暂不可用" : "可用") : "仅本次有效 · " + (item.available === false ? "不可用" : "可用")));
      if (usage) info.append(node("p", usage, "small"));
      row.append(info, actionButton("删除", async () => {
        if (!await confirmAction(`删除${persistent ? "已保存的" : "临时"}凭据 ${name}？${item.retained ? "恢复引用此密码的旧配置时，需要重新输入密码。" : "引用它的设备之后需要重新补填。"}`, {title: "删除凭据", acceptLabel: "删除凭据"})) return;
        await adminCall("credential.delete", {name: item.reference, expected_revision: revision, confirmed: true});
        await refreshAdmin();
      }, "danger")); (item.retained ? retainedList : list).append(row);
    }
    if (oldCount) list.append(retained);
    if (!admin.credentials?.length) list.append(node("p", "还没有凭据。普通密码可直接在设备页填写并记住，也可以使用 SSH Agent、私钥文件或环境变量。", "small"));
  }
  $("credential-form").addEventListener("submit", async (event) => {
    event.preventDefault(); const submit = event.submitter; if (submit.disabled) return; submit.disabled = true;
    const value = $("credential-value").value; $("credential-value").value = "";
    try {
      const result = await adminCall("credential.set", {name: $("credential-name").value.trim(), value});
      message("credential-result", "已保存到管理器内存。设备配置中使用引用：" + (result.reference || result.name) + "。管理器重启后需重新输入。");
      await refreshAdmin();
    } catch (error) { message("credential-result", errorText(error) + "\n输入框已清空。", true); }
    finally { submit.disabled = false; }
  });
  function renderDiagnostics() {
    const container = $("local-diagnostics"); container.replaceChildren();
    const paths = node("dl", null, "facts");
    for (const [key, label] of [["home", "数据目录"], ["config", "配置文件"], ["backups", "备份目录"], ["logs", "日志目录"]]) if (admin.paths?.[key]) paths.append(node("dt", label), node("dd", admin.paths[key]));
    container.append(paths);
    const effective = admin.settings_effective;
    message("settings-effective-note", effective && effective.log_limit_source !== "settings" ? `当前实际日志上限为 ${(effective.local_log_max_bytes / 1048576).toFixed(2)} MiB，由管理器启动环境 ${effective.log_limit_source === "RMG_MAX_LOG_BYTES" ? "RMG_MAX_LOG_BYTES" : "中的无效 RMG_MAX_LOG_BYTES（已回退）"} 决定。保存配置不会覆盖该启动环境。` : "", false);
    appendChecks(container, admin.diagnostics?.checks);
    const details = window.rmgDetailViews.create("本地诊断与 Skill 就绪状态", node("pre", stringify(admin.diagnostics || {})));
    container.append(details, node("p", "本地配置版本 · " + (admin.revision || "未记录"), "small monospace"));
  }
  $("export-config").addEventListener("click", (event) => runButton(event.currentTarget, async () => {
    const isCurrent = configActionContext();
    const result = await adminCall("config.export");
    if (!isCurrent()) return;
    const url = URL.createObjectURL(new Blob([stringify(result)], {type: "application/json"}));
    const link = node("a"); link.href = url; link.download = "remote-mng-config-" + new Date().toISOString().slice(0, 10) + ".json"; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    showResult("config-result", "配置已导出", "导出包含设备、模板、设置和凭据引用，不含临时凭据值。请按配置的敏感程度保管文件。");
  }));
  $("import-config").addEventListener("click", () => $("import-file").click());
  $("import-file").addEventListener("change", async () => {
    interactionGeneration += 1;
    const isCurrent = configActionContext();
    try {
      const file = $("import-file").files[0]; if (!file) return;
      if (file.size > 1048576) throw new Error("配置文件过大，请选择 1 MiB 以内的 JSON 文件。");
      const config = JSON.parse(await file.text());
      if (!isCurrent()) return;
      await previewChange("config.import", {config, expected_revision: admin.revision}, "导入配置 · " + file.name, (result) => {
        if (isCurrent()) showResult("config-result", "配置已导入", {...result, message: "已应用文件 " + file.name + " 中的配置。"});
      });
    } catch (error) { if (isCurrent()) showResult("config-result", "配置导入失败", errorText(error)); }
    finally { $("import-file").value = ""; }
  });
  let backupRead = 0;
  $("list-backups").addEventListener("click", async (event) => {
    const view = $("backup-view"), list = $("backup-list"), detailViews = window.rmgDetailViews;
    const reading = ++backupRead;
    detailViews.setOpen(view, true, {trigger: event.currentTarget});
    const current = () => reading === backupRead && detailViews.isOpen(view) && dashboard.hasToken();
    const loading = node("p", "正在读取备份…", "small"); loading.setAttribute("role", "status");
    list.replaceChildren(loading);
    try {
      const result = await adminCall("config.backups");
      if (!current()) return;
      const records = Array.isArray(result) ? result : result.backups || [];
      list.replaceChildren();
      if (!records.length) list.append(node("p", "暂无备份。保存配置时会自动备份。", "small"));
      for (const item of records) {
        const row = node("div", null, "activity-row");
        row.append(node("span", `${item.name} · ${timestamp(item.created_at)}`, "small"), actionButton("预览恢复", () => {
          const isCurrent = configActionContext();
          return previewChange("config.restore", {backup: item.name, expected_revision: admin.revision}, "恢复配置备份", (result) => {
            if (isCurrent()) {
              detailViews.setOpen(view, false);
              showResult("config-result", "配置已恢复", {...result, message: "已恢复备份 " + item.name + " 中的配置。"});
            }
          });
        }));
        list.append(row);
      }
    } catch (error) {
      if (current()) loading.textContent = "未能读取备份。可返回后再次打开重试。 " + errorText(error);
    }
  });
  function configActionContext() {
    const generation = ++configGeneration, navigation = navigationGeneration;
    return () => generation === configGeneration && navigation === navigationGeneration && currentView === "settings" && dashboard.hasToken();
  }

  async function sessionApi(path, body, keepalive = false, signal) {
    let timer;
    if (!signal && (path.endsWith("/heartbeat") || path.startsWith("sessions/open/") || path.includes("/inputs/"))) {
      const read = new AbortController();
      signal = read.signal;
      timer = setTimeout(() => read.abort(), 3500);
    }
    try {
      return await dashboard.api(path, body === undefined ? "GET" : "POST", body || {},
        {"X-RMG-Controller": controllerId}, keepalive, signal);
    } finally { if (timer) clearTimeout(timer); }
  }
  const terminalStream = window.rmgTerminalStream?.(sessionApi);
  function directApi(path, body) {
    if (body && activeSession && path === "sessions/" + encodeURIComponent(activeSession) + "/input") {
      const id = activeSession, rid = body.request_id, request = new AbortController();
      const live = terminalStream?.input(id, body, request.signal);
      const sent = live || sessionApi(path, body, false, request.signal);
      const timeout = live ? null : setTimeout(() => request.abort(), 8000);
      // A healthy socket or HTTP connection can still lose an individual
      // acknowledgement. Confirm that exact write before unblocking the
      // next keys or a queued tab change. Never initiate a second write.
      let timer;
      const confirmed = new Promise(resolve => {
        timer = setTimeout(async () => {
          try {
            const receipt = await sessionApi("sessions/" + encodeURIComponent(id) + "/inputs/" + encodeURIComponent(rid),
              undefined, false, request.signal);
            if (receipt.id === id && receipt.request_id === rid && receipt.written === true) resolve(receipt);
          } catch { /* A missing or pending receipt cannot invalidate the original request. */ }
        }, 650);
      });
      return Promise.race([sent, confirmed]).finally(() => {
        clearTimeout(timer); clearTimeout(timeout); request.abort();
      });
    }
    return sessionApi(path, body);
  }
  // Visible panels are only a short-lived hint to a read-only "look". Different
  // visible tabs remain independent so the manager can report ambiguity.
  function reportTerminalView(clear = false, renew = false) {
    if (!dashboard.hasToken() || !sessionLayout()) return;
    const visible = !clear && currentView === "sessions" && !document.hidden &&
      (!narrowSessionView() || sessionLayout()?.dataset.sessionScreen === "detail");
    const main = sessionRecord?.state === "open" && sessionRecord.id === activeSession ? activeSession : null;
    const [id = null, peer] = visible ? (terminalWorkspace?.viewed(main) || [main]) : [];
    const identity = peer ? id + "|" + peer : id;
    if (identity === reportedTerminal && !(renew && id)) return;
    reportedTerminal = identity;
    sessionApi("sessions/view", {id, ...(peer ? {peer_id:peer} : {}), revision: ++viewRevisionNumber}, !id).catch(() => {
      // The hint expires on its own. Never change terminal ownership on error.
    });
  }
  const openingReceipt = (request) => request.request_id ? sessionApi("sessions/open/requests/" + encodeURIComponent(request.request_id))
    : sessionApi("sessions/open/receipts/" + encodeURIComponent(request.locator));
  async function submitOpening(params, request) {
    // A working manager may have finished even if the POST response is
    // stalled. Race it with read-only lookups, never another opening.
    const post = new AbortController();
    let timer, startLookup, lostReply = false;
    const recovery = new Promise((resolve, reject) => {
      let checking = false, attempts = 0;
      async function check() {
        if (post.signal.aborted || checking) return;
        if (!dashboard.hasToken() || pendingOpen !== request) return resolve({});
        clearTimeout(timer);
        checking = true;
        try {
          const reply = await openingReceipt(request);
          if (post.signal.aborted) return;
          if (["pending", "running"].includes(reply.request_state) && ++attempts < 10) {
            timer = setTimeout(check, 3500);
          } else resolve(reply);
        } catch (error) {
          // A missing lookup must not discard a still viable opening reply.
          if (post.signal.aborted) return;
          if (!lostReply && !error.details?.open_outcome && ++attempts < 3) timer = setTimeout(check, 3500);
          else reject(error);
        } finally { checking = false; }
      }
      startLookup = check;
      timer = setTimeout(check, 3500);
    });
    try {
      const opening = sessionApi("sessions/open", params, false, post.signal).catch(error => {
        if (post.signal.aborted || error.details?.open_outcome || error.code && error.code !== "manager_unreachable") throw error;
        lostReply = true;
        startLookup();
        return recovery;
      });
      return await Promise.race([opening, recovery]);
    } finally { clearTimeout(timer); post.abort(); }
  }
  function ownsSession(record = sessionRecord) {
    return Boolean(record && record.state === "open" && !record.disconnect && !record.unverified && (typeof record.owned_by_requester === "boolean"
      ? record.owned_by_requester : record.controller === controllerName || record.controller === controllerId));
  }
  const leaseBinding = lease => Number.isFinite(lease) ? {expected_control_changed_at: lease} : {};
  // Only remember leases that this page already owns. On a tab switch the
  // observation, not this cache, determines whether the keyboard can write.
  const backgroundLeases = new Map();
  function keepTerminalTab() {
    const lease = sessionRecord?.control_changed_at;
    if (!terminalWorkspace || !ownsSession() || !Number.isFinite(lease)) return abandonSession();
    directTerminal.discardUnsent();
    backgroundLeases.set(activeSession, {lease, renewed: Date.now()});
  }
  function leaveTerminalTab(id) {
    dropScreen(id);
    const beat = backgroundLeases.get(id);
    if (!beat) return;
    backgroundLeases.delete(id);
    sessionApi("sessions/" + encodeURIComponent(id) + "/release",
      {abandon: true, ...leaseBinding(beat.lease)}, true).catch(() => { /* Lease expiry keeps human hold. */ });
  }
  function leaveAllTabs() {
    for (const id of screens.keys()) dropScreen(id);
    for (const id of backgroundLeases.keys()) leaveTerminalTab(id);
  }
  async function renewTerminalTabs() {
    if (document.hidden || !dashboard.hasToken()) return;
    for (const [id, beat] of backgroundLeases) {
      if (beat.pending || Date.now() - beat.renewed < 10000) continue;
      beat.pending = true;
      try {
        await sessionApi("sessions/" + encodeURIComponent(id) + "/heartbeat", leaseBinding(beat.lease));
        beat.renewed = Date.now();
      } catch {
        if (backgroundLeases.get(id) === beat) { backgroundLeases.delete(id); dropScreen(id); }
      } finally { beat.pending = false; }
    }
  }
  const agentActor = actor => ["agent", "cli"].includes(actor?.kind);
  const sharedSession = record => Boolean(record?.shared === true || [record?.created_by, record?.controller_source].some(agentActor));
  const interruptsOnClaim = record => Boolean(agentActor(record?.controller_source) && record?.controller && record?.shell?.active_operation);

  function sessionControlLabel(record, owns) {
    if (record?.state !== "open" || record.disconnect || record.unverified) return "";
    if (record.handoff?.after_command) return record.queued_request ? "执行中 · 已预约接管" : "执行中 · 其他页面已预约";
    if (owns && record.handoff?.requests?.length) return "你正在操作 · 有对话申请接续";
    if (owns) return record.handoff?.waiting ? "你正在操作 · Agent 等待归还" : "你正在操作";
    if (record.control_state === "developer_hold") return record.handoff?.waiting ? "仅观察 · Agent 等待归还" : "仅观察";
    if (record.controller) {
      const source = record.controller_source;
      if (!agentActor(source)) return "其他页面正在操作";
      const name = source.name || (source.kind === "agent" ? "Agent" : sourceLabel(source));
      if (interruptsOnClaim(record)) return name + " 正在执行命令";
      return name + (record.handoff?.state === "resumed" ? " 已接回" : " 持有终端");
    }
    const handoff = record.handoff;
    if (record.has_agent === false) return "仅观察";
    if (handoff?.state === "returned") {
      const now = Date.now() / 1000;
      const justReturned = Number.isFinite(handoff.returned_at) && now < handoff.returned_at + 8;
      const justAcknowledged = Number.isFinite(handoff.acknowledged_at) && now < handoff.acknowledged_at + 30;
      return handoff.waiting || justReturned || justAcknowledged ? "已归还 · 等待 Agent 接回" : "已归还 · 回原 Agent 对话继续";
    }
    return "仅观察";
  }
  let sharedShellDisplay = globalThis.RmgTerminalText?.createShellDisplay?.();
  const sessionCommands = new Map();
  let observedAgentCommand = false;
  let paintedSession, paintedCursor;
  let inputRender, keyWait;
  function refreshInputState() {
    if (keyWait && !blockingInput()) keyWait.finish(true);
    // Receipts and lease checks stay synchronous. Paint the surrounding
    // toolbar at most once a frame, using its state at paint time.
    if (!ownsSession() || directTerminal?.needsReceipt?.(activeSession) || !window.requestAnimationFrame) return renderSession();
    if (directTerminal?.pending(activeSession)) return;
    if (inputRender == null) inputRender = window.requestAnimationFrame(() => {
      inputRender = null;
      if (dashboard.hasToken()) renderSession();
    });
  }
  const directTerminal = window.rmgDirectTerminal?.({field: $, api: directApi, confirm: confirmAction,
    identifier: typed => (typed && terminalStream?.inputId?.(activeSession)) || identifier(),
    stateChanged: renderSession, receiptChanged: refreshInputState, uncertaintyChanged: renderSessionList,
    showTranscript: () => terminalOutput?.flush?.(),
    reviewPaste: (event, text) => terminalWorkspace?.reviewPaste(event, text),
    feedback: (value, bad) => sessionNotice(value, bad), refresh: () => pollSession(true),
    claimed: (lease, previous) => {
      const record = sessionRecord;
      if (!record || activeSession !== previous.id || record.state !== "open" || !dashboard.hasToken() ||
          (ownsSession() ? record.control_changed_at !== lease : record.control_changed_at !== previous.lease)) return false;
      stopObservation();
      sessionRecord = {...record, owned_by_requester: true, control_changed_at: lease, idle_claimable: false,
        controller: controllerName, controller_source: {kind: "console"}, control_state: "owned"};
      pollSession(true); refreshSessionList(true);
      return true;
    },
    context: () => {
      const config = deviceByName(sessionRecord?.target)?.config;
      return {id: activeSession, owns: ownsSession(), visible: currentView === "sessions" && !document.hidden && dashboard.hasToken(),
        restoring: !sessionRecord && screens.has(activeSession),
        lease: sessionRecord?.control_changed_at, protocol: sessionRecord?.protocol || config?.protocol,
        idleClaimable: sessionRecord?.state === "open" && sessionRecord.id === paintedSession &&
          sessionRecord.cursor === paintedCursor && sessionRecord.idle_claimable === true,
        cursor: sessionRecord?.cursor, generation: sessionRecord?.input_generation,
        cols: sessionRecord?.cols || config?.cols || 80, rows: sessionRecord?.rows || config?.rows || 24,
        fitObserver: ["ssh", "telnet"].includes(sessionRecord?.protocol) &&
          !sessionRecord.command && !Object.keys(sessionRecord.profile || {}).length,
        draftPending: pendingInputs.has(activeSession),
        blocked: sessionBusy || terminalWorkspace?.pending(activeSession) || pendingInputs.has(activeSession) || Boolean(pendingPreparation(activeSession))};
    }});
  // At most two off-screen grids, and only for fully painted, ordinary SSH
  // terminals. Input credentials, requests and control state stay out of them.
  const screens = new Map();
  function dropScreen(id) {
    const saved = screens.get(id);
    if (!saved) return;
    clearTimeout(saved.timer);
    screens.delete(id);
    saved.view.terminal.dispose();
  }
  function plainScreen(record) {
    return ownsSession(record) && record.protocol === "ssh" && !record.command && !record.shell?.protocol &&
      !Object.keys(record.profile || {}).length && Number.isFinite(record.control_changed_at);
  }
  function parkScreen() {
    const id = activeSession, record = sessionRecord;
    if (!id || !backgroundLeases.has(id) || id !== paintedSession || sessionOffset < 131072 ||
        sessionOffset !== paintedCursor || !plainScreen(record) || !helperIdentity(record) ||
        sessionHasUnfinishedWork() || observedAgentCommand || sessionCommands.size) return;
    const view = directTerminal?.park?.();
    if (!view) return;
    screens.set(id, {view, output:terminalOutput, shell:sharedShellDisplay, cursor:sessionOffset,
      target:record.target, target_generation:record.target_generation,
      target_config_fingerprint:record.target_config_fingerprint, epoch:record.control_changed_at,
      timer:setTimeout(() => dropScreen(id), 60000)});
    if (screens.size > 2) dropScreen(screens.keys().next().value);
    terminalOutput = null;
    sharedShellDisplay = globalThis.RmgTerminalText?.createShellDisplay?.();
  }
  function resumeScreen(saved, record, log) {
    // A fresh manager observation is mandatory, even with no new output.
    // Actors, events and permissions always come from the new observation.
    if (screens.get(record.id) !== saved || !plainScreen(record) || record.target !== saved.target ||
        record.control_changed_at !== saved.epoch || !helperIdentityMatches(saved, record) ||
        log.gap || log.base_offset || log.offset !== saved.cursor || !directTerminal.resume(saved.view)) return false;
    clearTimeout(saved.timer);
    screens.delete(record.id);
    sessionOffset = saved.cursor;
    terminalOutput = saved.output;
    terminalOutput.write("");
    sharedShellDisplay = saved.shell;
    return true;
  }
  directTerminal?.reset(activeSession, pendingInputs.has(activeSession));
  if (directTerminal && window.rmgTerminalWorkspace && $("term-stage")) {
    terminalWorkspace = window.rmgTerminalWorkspace({
      direct:directTerminal, api:sessionApi, dashboard, identifier, errorText, confirm:confirmAction,
      current:() => ({id:activeSession, record:sessionRecord, owns:ownsSession(), view:currentView,
        visible:currentView === "sessions" && !document.hidden && dashboard.hasToken() &&
          (!narrowSessionView() || sessionLayout()?.dataset.sessionScreen === "detail"),
        busy:sessionBusy || directTerminal.pending(activeSession) || pendingInputs.has(activeSession) ||
          Boolean(pendingPreparation(activeSession))}),
      select:async id => {
        if (currentView !== "sessions" && !await navigate("sessions")) return false;
        await selectSession(id, undefined, {detail:true});
        return activeSession === id;
      },
      navigate, openPicker, hidden:leaveTerminalTab, devices:() => admin?.targets || [],
      deviceCommands: () => currentView === "devices" ? selectedCommands() : [],
      deviceScope: () => {
        const item = currentView === "devices" && deviceByName(selectedDevice);
        return item && helperIdentity(item) ? {target:item.name, target_generation:item.target_generation,
          target_config_fingerprint:item.target_config_fingerprint} : null;
      },
      showDevice: async name => {
        if (!await navigate("devices")) return;
        const item = deviceByName(name);
        if (item) { revealDeviceCard(item); selectDevice(item, true); }
      },
      render:renderSession, refresh:() => pollSession(true), closeFinder:() => setCommandFinder(false),
      hasInputs:() => sessionCommands.size > 0, showInputs:() => setCommandFinder(true),
      report:() => reportTerminalView(), notice:sessionNotice
    });
  }
  function refreshSessionList(replace = false) {
    if (!dashboard.hasToken()) return;
    const query = ($("session-search")?.value || "").trim();
    const path = "sessions?query=" + encodeURIComponent(query) + "&offset=" + sessionHistoryOffset + "&limit=25";
    if (path !== sessionListPath) {
      sessionListPath = path;
      sessionPage = null; sessionListCheckedAt = 0; sessionListError = "";
    } else if (sessionPage && !sessionListError && Date.now() - sessionListCheckedAt >= sessionListInterval + sessionListTimeout) {
      sessionListError = "等待重新确认。";
    }
    renderSessionList();
    if (!replace && sessionListRequest?.path === path) return sessionListRequest.promise;
    sessionListRequest?.controller.abort();
    const request = {path, controller: new AbortController()};
    sessionListRequest = request;
    request.promise = loadSessionList(request);
    return request.promise;
  }
  async function loadSessionList(request) {
    const timeout = setTimeout(() => {
      if (request !== sessionListRequest) return;
      sessionListRequest = null;
      request.controller.abort();
      sessionListError = "读取超时，正在重试。";
      if (dashboard.hasToken()) renderSessionList();
    }, sessionListTimeout);
    try {
      const page = await dashboard.api(request.path, "GET", {}, {"X-RMG-Controller": controllerId}, false, request.controller.signal);
      if (request !== sessionListRequest || !dashboard.hasToken()) return;
      sessionPage = page;
      sessionListCheckedAt = Date.now();
      sessionListError = "";
      saveReceipts();
      if (currentView === "sessions") {
        if (pendingOpen?.checkWhenOnline && !document.hidden && !preparingTerminals &&
            !$("session-opening").open && $("session-open-submit").getAttribute("aria-busy") !== "true") {
          pendingOpen.checkWhenOnline = false;
          void openSession(true, {background:true});
        }
        if (activeSession && !sessionRecord && !observation) pollSession();
        if (!launchDestination && !unavailableSelection && !preparingTerminals && !activeSession && !pendingOpen && !$("session-opening").open &&
            $("session-state").value === "open" && !$("session-search").value.trim() &&
            page.active?.length === page.matched_active) {
          const live = page.active.filter(item => item.state === "open" && sharedSession(item));
          // A new tab has no explicit destination. Keep ambiguous targets in the
          // chooser, even when another tab recently viewed one of them.
          if (live.length === 1) selectSession(live[0].id, undefined, {detail:true});
        }
      }
      return true;
    } catch (error) {
      if (request !== sessionListRequest) return;
      sessionListError = errorText(error);
    } finally {
      clearTimeout(timeout);
      if (request === sessionListRequest) {
        sessionListRequest = null;
        if (dashboard.hasToken()) renderSessionList();
      }
    }
  }
  const sessionRowSignatures = new WeakMap();
  function currentSessionLink() {
    return linkedSession?.id === activeSession && linkedSession.navigation === navigationGeneration ? linkedSession : null;
  }

  function alignLinkedSession(record) {
    const link = currentSessionLink();
    if (!link || link.id !== record.id) return;
    const scope = ["open", "closing", "pending", "close_failed"].includes(record.state) ? "open" : "disconnected";
    if (link.scope === scope) return;
    link.scope = scope;
    $("session-state").value = scope;
    $("session-search").value = "";
    sessionHistoryOffset = 0;
    reflectSessionScope();
    saveReceipts();
    refreshSessionList();
  }

  function renderSessionList() {
    renderConnectionStart();
    const list = $("session-list");
    const filter = $("session-state")?.value || "open";
    const page = sessionPage;
    terminalWorkspace?.sessions(page, !$("session-search").value.trim() && !sessionListError);
    const link = currentSessionLink();
    const linked = link?.scope === filter && sessionRecord?.id === link.id ? sessionRecord : null;
    const stale = Boolean(sessionListError);
    const checked = sessionListCheckedAt ? "上次确认 " + timestamp(sessionListCheckedAt / 1000) : "";
    if ($("session-list-checked").textContent !== checked) $("session-list-checked").textContent = checked;
    $("session-list-checked").hidden = !stale || !checked;
    if ($("session-list-error").textContent !== sessionListError) message("session-list-error", sessionListError, stale);
    if (!page && !linked) {
      renderedSessions = ""; list.replaceChildren();
      $("session-count").textContent = stale ? "状态待确认" : "正在读取…";
      $("session-empty-title").textContent = stale ? "暂时无法读取会话" : "正在读取会话…";
      $("session-empty-guide").textContent = stale ? "点击顶部的刷新按钮重试。" : "";
      $("session-history-pager").hidden = true;
      return;
    }
    const history = filter === "disconnected";
    const listed = (history ? page?.history : page?.active) || [];
    const sessions = linked && !listed.some(item => item.id === linked.id) ? [linked, ...listed] : listed;
    const searching = Boolean($("session-search").value.trim());
    const empty = searching ? "没有匹配的终端" : history ? "暂无历史连接" : "暂无当前连接";
    $("session-empty-title").textContent = sessions.length ? "选择一个会话" : stale ? "暂时无法读取会话" : empty;
    $("session-empty-guide").textContent = sessions.length || $("session-quick-connect")?.hidden === false ? "" : stale ? "点击顶部的刷新按钮重试。" :
      searching || history ? "" : "点击「新建终端」连接设备，或等 Agent 启动会话。";
    const recent = !history && !activeSession && terminalWorkspace?.last(sessions);
    const unresolved = new Set(pendingInputs.keys());
    for (const item of sessions) if (directTerminal?.needsReceipt?.(item.id)) unresolved.add(item.id);
    const signature = stringify([sessions, recent, activeSession, filter, stale, page?.offset, page?.matched_active, page?.matched_history, [...unresolved]]);
    if (signature === renderedSessions) return; renderedSessions = signature;
    updateText($("session-count"), stale ? "状态待确认" : !page ? "正在读取…" : history ? `${page.matched_history} 条历史` : `${page.matched_active} 个当前连接`);
    $("session-history-pager").hidden = !history || !page || page.matched_history <= page.limit;
    if (page) {
      $("session-history-prev").disabled = page.offset === 0;
      $("session-history-next").disabled = page.next_offset === null;
      $("session-history-page").textContent = `${Math.floor(page.offset / page.limit) + 1} / ${Math.max(1, Math.ceil(page.matched_history / page.limit))}`;
    }
    if (!sessions.length) {
      list.replaceChildren(...(stale ? [] : [node("p", empty, "empty session-list-empty")]));
      return;
    }
    const existing = new Map(Array.from(list.children, row => [row.dataset.sessionId, row]));
    const focused = document.activeElement;
    const next = [];
    const actor = item => item.controller && item.control_state === "owned" ? item.controller_source : item.created_by;
    const since = item => timestamp(item.created_at || item.last_activity_at);
    const identity = item => stringify([item.target, actor(item)?.name || sourceLabel(actor(item)), since(item)]);
    const counts = new Map();
    for (const item of sessions) {
      const key = identity(item);
      counts.set(key, (counts.get(key) || 0) + 1);
    }
    for (const item of sessions) {
      const button = existing.get(item.id) || actionButton("", () => selectSession(item.id, undefined, {detail: true, opener: button}), "task-row");
      next.push(button);
      const selected = activeSession === item.id;
      const ambiguous = counts.get(identity(item)) > 1;
      const controlled = item.controller && item.control_state === "owned";
      const source = actor(item)?.name || sourceLabel(actor(item));
      const status = history ? disconnectLabel(item) || sessionStateLabel(item.state) : sessionStateLabel(item.state);
      const targetTitle = item.target_display_name || deviceTitle(item.target, item.target_generation);
      const profile = item.profile?.name || (item.shared ? "共享 Shell" : "");
      const detail = [profile, history ? timestamp(item.finished_at || item.updated_at) : since(item),
        ambiguous && item.id.slice(-6)].filter(Boolean).join(" · ");
      const summary = status + " · " + (controlled ? "控制 · " : "创建 · ") + source;
      const pending = unresolved.has(item.id);
      const rowSignature = stringify([targetTitle, selected, summary, detail, pending, recent === item.id]);
      if (sessionRowSignatures.get(button) === rowSignature) continue;
      sessionRowSignatures.set(button, rowSignature);
      button.setAttribute("aria-pressed", String(selected));
      button.classList.toggle("selected", selected);
      button.dataset.sessionId = item.id;
      button.replaceChildren(node("strong", targetTitle || "终端会话"),
        node("p", summary, "small"));
      if (detail) button.append(node("p", detail, "small"));
      if (pending) button.append(node("span", "输入待核实", "badge"));
      else if (recent === item.id) button.append(node("span", "上次查看", "badge"));
    }
    if (next.length !== list.children.length || next.some((row, index) => row !== list.children[index])) {
      list.replaceChildren(...next);
      if (next.includes(focused)) focused.focus({preventScroll: true});
    }
  }
  $("session-search")?.addEventListener("input", () => { linkedSession = null; sessionHistoryOffset = 0; refreshSessionList(); });
  const sessionScopeButtons = document.querySelectorAll("[data-session-scope]");
  function reflectSessionScope() {
    for (const control of sessionScopeButtons) control.setAttribute("aria-pressed", String(control.dataset.sessionScope === $("session-state").value));
    window.rmgMotion?.segment?.(sessionScopeButtons[0]?.parentElement);
  }
  reflectSessionScope();
  function changeSessionScope() {
    linkedSession = null;
    reflectSessionScope();
    sessionHistoryOffset = 0;
    refreshSessionList();
  }
  $("session-state").addEventListener("change", changeSessionScope);
  for (const control of sessionScopeButtons) control.addEventListener("click", () => {
    if ($("session-state").value === control.dataset.sessionScope) return;
    $("session-state").value = control.dataset.sessionScope;
    changeSessionScope();
  });
  $("session-history-prev").addEventListener("click", () => { sessionHistoryOffset = Math.max(0, sessionHistoryOffset - 25); refreshSessionList(); });
  $("session-history-next").addEventListener("click", () => {
    if (sessionPage?.next_offset != null) { sessionHistoryOffset = sessionPage.next_offset; refreshSessionList(); }
  });
  function terminalDisplay() {
    if (!terminalOutput) terminalOutput = globalThis.RmgTerminalText.createView($("session-output"), {deferHidden: Boolean(directTerminal)});
    return terminalOutput;
  }
  function pendingPreparation(id) {
    if (!id) return null;
    try { return sessionStorage.getItem("rmg.prepare." + id) || pendingPreparations.get(id); }
    catch { return pendingPreparations.get(id); }
  }
  function keepPreparation(id, rid) {
    if (rid) pendingPreparations.set(id, rid); else pendingPreparations.delete(id);
    try {
      if (rid) sessionStorage.setItem("rmg.prepare." + id, rid);
      else sessionStorage.removeItem("rmg.prepare." + id);
    } catch { /* The in-memory request ID still supports a read-only retry. */ }
  }
  function displayPreparation(report) {
    prepareReport = report;
    const signature = stringify(report);
    if (signature === prepareReportSignature) return;
    prepareReportSignature = signature;
    window.rmgEnvironment?.preparationResult(report);
  }
  function mayResumePreparation() {
    return ownsSession() && prepareReport?.resume_action?.method === "session.prepare" &&
      prepareReport.session_id === activeSession && prepareReport.request_id === pendingPreparation(activeSession) &&
      prepareReport.control_changed_at === sessionRecord.control_changed_at;
  }
  const preparationPath = (sid, rid) => "sessions/" + encodeURIComponent(sid) + "/preparations/" + encodeURIComponent(rid);
  const narrowSessionView = () => Boolean(window.matchMedia?.("(max-width: 930px)").matches);
  const sessionLayout = () => document.querySelector?.(".session-layout[data-session-screen]");
  function closeSessionOptions() {
    const dialog = $("session-options");
    if (dialog.open) dialog.close();
  }
  $("session-options-open").addEventListener("click", () => {
    const dialog = $("session-options");
    if (dialog.open || !activeSession || currentView !== "sessions" || !dashboard.hasToken()) return;
    dialog.showModal();
    $("session-options-body").scrollTop = 0;
    const notice = $("session-feedback");
    message("session-options-feedback", notice.textContent, notice.classList.contains("error-message"));
    if (pendingInputs.has(activeSession)) {
      directTerminal?.showDraft();
      if (!$("session-retry").disabled) $("session-retry").focus();
    } else if (sessionRecord?.handoff?.requests?.length || pendingPreparation(activeSession)) {
      directTerminal?.showActivity();
    } else directTerminal?.render();
  });
  function showSessionId(show) {
    $("session-id-toggle").setAttribute("aria-expanded",String(show));
    $("session-identifier").hidden = !show;
    if (show) window.rmgMotion?.reveal?.($("session-identifier"),"status");
  }
  $("session-id-toggle").addEventListener("click", () => showSessionId($("session-identifier").hidden));
  $("session-options-close").addEventListener("click", closeSessionOptions);
  dashboard.onBackdropClick?.($("session-options"), closeSessionOptions);
  $("session-options").addEventListener("close", () => {
    message("session-options-feedback");
    if (currentView === "sessions" && document.activeElement === document.body &&
        !$("session-options-open").getClientRects().length) {
      $("session-search").focus({preventScroll: true});
    }
  });
  document.addEventListener("rmg:before-view-change", closeSessionOptions);
  document.addEventListener("rmg:console-lock", closeSessionOptions);
  document.addEventListener("rmg:console-lock", () => sessionDrafts.clear());
  window.addEventListener("pagehide", () => sessionDrafts.clear());
  function revealSessionDetail(opener) {
    const layout = sessionLayout();
    if (!layout?.dataset) return;
    const stage = $("workspace-stage");
    if (layout.dataset.sessionScreen !== "detail") {
      sessionListReturn = {id: opener?.dataset.sessionId, list: $("session-list").scrollTop,
        page: window.scrollY, stage: stage?.scrollTop};
      layout.dataset.sessionScreen = "detail";
      if (narrowSessionView()) {
        window.rmgMotion?.reveal($("session-title"), "forward");
        window.scrollTo({top: 0, left: 0, behavior: "instant"});
        if (stage) stage.scrollTop = 0;
      }
    } else if (opener && sessionListReturn) sessionListReturn.id = opener.dataset.sessionId;
    if (opener && narrowSessionView()) $("session-title").focus({preventScroll: true});
    const recovery = $("session-list-recovery");
    if (recovery) recovery.hidden = true;
    directTerminal?.scheduleFit();
  }
  $("session-list-resume")?.addEventListener("click", (event) => {
    if (activeSession) selectSession(activeSession, undefined, {detail: true, opener: event.currentTarget});
  });
  $("session-list-back")?.addEventListener("click", () => {
    const layout = sessionLayout();
    if (!layout?.dataset || layout.dataset.sessionScreen !== "detail") return;
    layout.dataset.sessionScreen = "list";
    reportTerminalView();
    sessionScreenRevision++;
    const points = sessionListReturn;
    sessionListReturn = null;
    const list = $("session-list"), stage = $("workspace-stage");
    list.scrollTop = points?.list || 0;
    if (stage) stage.scrollTop = points?.stage || 0;
    window.scrollTo({top: points?.page || 0, left: 0, behavior: "instant"});
    const row = [...list.children].find(item => item.dataset.sessionId === (points?.id || activeSession) && !item.disabled);
    (row || $("session-search")).focus({preventScroll: true});
    window.rmgMotion?.reveal(row || $("session-search"), "back");
  });
  async function selectLinkedSession(id) {
    const navigation = navigationGeneration, opener = document.activeElement;
    await selectSession(id, navigation, {detail: true});
    if (navigation !== navigationGeneration || currentView !== "sessions" || activeSession !== id) return;
    if (document.activeElement === opener || document.activeElement === document.body && !opener?.isConnected) directTerminal?.focus();
  }
  function blockingInput() {
    // Wait for in-flight bytes. Once a reply is lost, the old tab keeps its
    // lookup key and stays read-only without trapping the other terminals.
    return sessionRecord?.state !== "disconnected" &&
      ((directTerminal?.pending(activeSession) && !directTerminal.needsReceipt?.(activeSession)) ||
        terminalWorkspace?.sending(activeSession));
  }
  function waitForKeys(opening) {
    // An ordinary click often overlaps the last keystroke. Give its receipt
    // priority, but never carry a navigation intent across a focus change.
    keyWait?.finish(false);
    const id = activeSession, view = navigationGeneration, screen = sessionScreenRevision;
    const focus = document.activeElement, picker = terminalOpeningRevision;
    return new Promise(resolve => {
      const timer = setTimeout(() => finish(true), opening ? 12000 : 250);
      function finish(proceed) {
        clearTimeout(timer);
        keyWait = null;
        if (opening) renderOpening();
        resolve(proceed && activeSession === id && view === navigationGeneration && screen === sessionScreenRevision &&
          document.activeElement === focus && !document.hidden && picker === terminalOpeningRevision && dashboard.hasToken());
      }
      keyWait = {opening, finish};
      if (opening) renderOpening();
    });
  }
  async function selectSession(id, linkedNavigation, {detail = false, opener = null, device = null} = {}) {
    keyWait?.finish(false);
    if (activeSession !== id && blockingInput() && directTerminal?.pending(activeSession) &&
        !await waitForKeys(false)) return;
    if (activeSession !== id && blockingInput()) {
      const recovery = $("session-list-recovery");
      if (recovery && narrowSessionView() && sessionLayout()?.dataset.sessionScreen === "list") {
        recovery.hidden = false;
        $("session-list-resume").focus();
      } else {
        sessionNotice("当前终端的输入还在发送。");
      }
      return;
    }
    if (linkedNavigation !== undefined) linkedSession = {id, navigation: linkedNavigation, scope: null, device};
    else if (activeSession !== id || unavailableSelection) linkedSession = null;
    unavailableSelection = false;
    if (activeSession !== id) {
      clearTabRepair();
      const input = $("session-input"), sensitive = $("session-sensitive"), newline = $("session-newline");
      if (activeSession && input.value) sessionDrafts.set(activeSession, {
        text: input.value, sensitive: sensitive.checked, newline: newline.checked,
      });
      const draft = sessionDrafts.get(id);
      sessionDrafts.delete(id);
      terminalWorkspace?.changing();
      closeSessionOptions(); keepTerminalTab(); disconnectObservation(); parkScreen();
      backgroundLeases.delete(id);
      activeSession = id; sessionRecord = null; sessionOffset = 0; eventOffset = 0;
      paintedSession = paintedCursor = null;
      sessionBusy = false; heartbeat = null; loadedPrepareRequest = null;
      observedAgentCommand = false;
      sharedShellDisplay?.reset();
      deviceActivities?.hideSession();
      directTerminal?.reset(id, pendingInputs.has(id)); $("session-live-activity").replaceChildren();
      sessionCommands.clear(); $("session-command-history").replaceChildren();
      $("session-find-query").value = "";
      filterSessionCommands(); setCommandFinder(false);
      $("session-activity-empty").hidden = false;
      $("session-result-details")?.remove();
      prepareViewRevision++; displayPreparation(null);
      $("prepare-status").textContent = "";
      terminalDisplay().reset();
      input.value = draft?.text ?? ""; sensitive.checked = draft?.sensitive ?? false; newline.checked = draft?.newline ?? true;
      $("session-retry").hidden = true; sessionNotice();
      saveReceipts();
    }
    if (detail) revealSessionDetail(opener);
    reportTerminalView();
    renderSession(); renderSessionList();
    // Selecting a row is complete once the detail view is open. Keeping its
    // busy state until the read finishes would ignore Back → reopen. Linked
    // destinations still await the read before focusing the terminal.
    const read = pollSession(true);
    if (!opener) await read;
  }
  const moreClaim = $("session-claim-more");
  const closeClaimChoice = () => moreClaim?.setAttribute("aria-expanded", "false");
  moreClaim?.addEventListener("click", () => {
    const show = moreClaim.getAttribute("aria-expanded") !== "true";
    moreClaim.setAttribute("aria-expanded", String(show));
    if (show) $("session-claim").focus();
  });
  $("session-control")?.addEventListener("keydown", event => {
    if (event.key === "Escape" && moreClaim?.getAttribute("aria-expanded") === "true") {
      event.preventDefault(); closeClaimChoice(); moreClaim.focus();
    }
  });
  $("session-control")?.addEventListener("focusout", event => {
    if (!event.currentTarget.contains(event.relatedTarget)) closeClaimChoice();
  });
  document.addEventListener("click", event => {
    if (moreClaim && !moreClaim.contains(event.target)) closeClaimChoice();
  });
  function renderSession() {
    const record = sessionRecord;
    const pendingInput = pendingInputs.get(activeSession);
    const commandPending = terminalWorkspace?.pending(activeSession);
    const directPending = directTerminal?.pending(activeSession);
    const recovery = $("session-list-recovery");
    if (recovery && !recovery.hidden && !blockingInput()) {
      if (document.activeElement === $("session-list-resume")) $("session-search").focus({preventScroll: true});
      recovery.hidden = true;
    }
    const open = record?.state === "open" && !record.disconnect && !record.unverified;
    const owns = ownsSession(record);
    showSessionSelection();
    $("session-activities").hidden = !record?.target;
    const saveCommand = $("session-save-command");
    if (saveCommand) saveCommand.hidden = !record?.target_generation || !deviceActivities?.manual;
    const analyze = $("session-agent-analyze");
    if (analyze) analyze.hidden = !window.rmgAgentRuns || !record || activeSession !== record.id;
    updateText($("session-title"), record?.target_display_name || deviceTitle(record?.target, record?.target_generation) || "共享终端");
    const showStatus = !open || (record.state_label && !["unclassified", "unknown"].includes(record.state_label));
    updateText($("session-status"), record ? (showStatus ? sessionStatus(record) : "") :
      unavailableSelection ? "请从会话列表重新选择。" : activeSession ? "正在读取会话…" : "");
    const pausedInput = owns && directTerminal?.needsReceipt?.(activeSession);
    const controlLabel = pausedInput ? "输入待核实" : sessionControlLabel(record, owns);
    updateText($("session-owner"), controlLabel);
    $("session-owner").dataset.mode = pausedInput ? "pending" : owns ? "mine" : agentActor(record?.controller_source) ? "agent" : "observer";
    updateText($("session-options-device"), record?.target_display_name || deviceTitle(record?.target, record?.target_generation) || "");
    const source = $("session-source");
    if (source.dataset.session !== (activeSession || "")) {
      showSessionId(false);
      source.dataset.session = activeSession || "";
    }
    source.hidden = !record;
    updateText($("session-origin"), record ? `创建者 ${sourceLabel(record.created_by)} · ${timestamp(record.created_at)}` : "");
    updateText($("session-identifier"), record?.id || "");
    const disconnected = disconnectLabel(record);
    const lost = Boolean(record?.disconnect && !["user_closed", "update_shutdown"].includes(record.disconnect.code));
    if ($("term-connection")) {
      $("term-connection").hidden = !lost && !record?.unverified;
      if (record?.unverified) {
        updateText($("term-connection-note"), "正在恢复与管理器的连接。已暂停输入，不会自动重发。");
        $("term-reconnect").hidden = true;
      } else if (lost) {
        const current = reviewedTerminal();
        const plain = !record.command && !Object.keys(record.profile || {}).length;
        const warning = record.disconnect.input_delivery === "unknown" ? "，最后的输入可能已送达，请先核对结果" : "";
        updateText($("term-connection-note"), disconnected + warning + (current ? "。" : "。请先核对设备配置。"));
        $("term-reconnect").hidden = !current || !plain;
        $("term-reconnect").disabled = record.state !== "disconnected";
      }
    }
    updateText($("session-disconnect"), disconnected ? `${disconnected} · ${timestamp(record.disconnect?.at || record.finished_at || record.updated_at)}${record.disconnect?.update_id ? " · 更新 " + record.disconnect.update_id : ""}` : "");
    $("session-disconnect").hidden = Boolean(lost && $("term-connection"));
    if ($("term-connection")) $("term-connection").title = lost ? $("session-disconnect").textContent : "";
    $("session-claim").hidden = owns || !open;
    $("session-claim").disabled = !open || owns || sessionBusy || Boolean(directPending);
    updateText($("session-claim"), interruptsOnClaim(record) ? "打断并接管" : "接管终端");
    const after = $("session-claim-after");
    after.hidden = owns || !open || !record.shared || record.shell?.state !== "busy" || !interruptsOnClaim(record) ||
      record.controller_source?.kind !== "agent" || Boolean(record.handoff?.after_command && !record.queued_request);
    after.disabled = after.hidden || sessionBusy || Boolean(directPending);
    updateText(after, record?.queued_request ? "取消预约" : "本条结束后接管");
    if (moreClaim) {
      if (after.hidden || moreClaim.dataset.session !== activeSession) closeClaimChoice();
      moreClaim.dataset.session = activeSession || "";
      moreClaim.hidden = after.hidden;
      moreClaim.disabled = after.disabled;
    }
    $("session-claim").classList.toggle("quiet", !after.hidden);
    renderHandoff(record, open, owns, directPending || pendingInput || commandPending);
    const pending = pendingPreparation(activeSession);
    const tools = $("session-tools");
    tools.hidden = !owns && !pending;
    if (tools.hidden) window.rmgDetailViews.setOpen(tools, false);
    const shellReady = record?.shell?.state === "ready";
    $("prepare-shell").hidden = shellReady;
    $("prepare-shell").disabled = !open || !owns || sessionBusy || Boolean(pendingInput || directPending || commandPending);
    $("prepare-submit").disabled = !owns || !shellReady || sessionBusy || Boolean(pending || pendingInput || directPending || commandPending) ||
      !($("prepare-mdbctl").checked || $("prepare-ipmitool").checked);
    $("prepare-query").hidden = !pending;
    $("prepare-resume").hidden = !mayResumePreparation();
    $("prepare-resume").disabled = sessionBusy || Boolean(pendingInput || directPending || commandPending);
    $("prepare-forget").hidden = !pending;
    $("prepare-query").disabled = $("prepare-forget").disabled = sessionBusy;
    $("session-release").hidden = !owns;
    $("session-release").disabled = !open || !owns || sessionBusy || Boolean(directPending || commandPending);
    $("session-release").textContent = record?.has_agent ?? (agentActor(record?.created_by) || observedAgentCommand)
      ? "归还给 Agent" : "释放控制权";
    $("session-end-actions").hidden = !owns;
    for (const id of ["session-interrupt", "session-leave", "session-close", "session-send", "session-resize"]) {
      $(id).disabled = !open || !owns || sessionBusy || Boolean(directPending) ||
        (id === "session-send" && Boolean(pendingInput)) || (id !== "session-interrupt" && Boolean(commandPending));
    }
    $("session-input").disabled = !open || !owns || sessionBusy || Boolean(commandPending);
    $("session-leave").hidden = !record?.profile?.exit;
    $("session-leave").disabled ||= $("session-leave").hidden;
    $("session-leave").title = record?.profile?.exit ? "按当前前台模板退出" : "当前会话未配置前台退出命令";
    const infoLabel = pendingInput ? "查询命令回执" : record?.handoff?.requests?.length ? "查看交接申请" : "会话信息";
    if ($("session-options-open").textContent !== infoLabel) $("session-options-open").textContent = infoLabel;
    $("session-retry").hidden = !pendingInput;
    $("session-retry").disabled = sessionBusy;
    $("session-input-forget").hidden = !pendingInput;
    $("session-input-forget").disabled = sessionBusy;
    $("session-input").placeholder = !open ? "连接已关闭，无法发送输入。" : !owns ? "接管终端后输入命令。" : pendingInput ? "上次发送结果待确认，请先查询原请求。" : "输入命令，Ctrl+Enter 发送。Enter 换行。";
    directTerminal?.render();
    renderOpening();
    terminalWorkspace?.render();
  }
  function sessionFeedback(text, result) {
    sessionNotice(text);
    const view = window.rmgDetailViews;
    let details = $("session-result-details");
    const output = node("pre", stringify(result));
    if (!details) {
      details = view.create("本次操作的技术详情", output);
      details.id = "session-result-details";
      $("session-options-body").append(details);
    } else view.content(details).replaceChildren(output);
  }
  function renderHandoff(record, open, owns, pending) {
    const group = $("session-handoff"), fallback = $("session-handoff-text");
    group.hidden = !open || !record?.shared;
    if (fallback.dataset.session !== record?.id || group.hidden) {
      fallback.hidden = true; fallback.value = "";
    }
    if (group.hidden) return;
    const summary = record.handoff_summary, handoff = record.handoff;
    let hint = record.has_agent ? "原对话未在等待。归还后，回到该对话继续。" : "尚无 Agent 接手。把接续指令发给要使用此终端的对话。";
    if (handoff?.waiting) hint = "原对话正在等待。归还后它会核对终端变化。";
    if (!owns && record.has_agent) hint = "要换对话，请复制接续指令并发给新对话。";
    if (summary?.needs_review) hint += summary.input_changed ? " 上次人工操作改变了终端输入，请核对当前前台。" : " 上次接管期间未发送输入。";
    const requests = $("session-handoff-requests"), codes = handoff?.requests || [];
    if (codes.length) hint = owns ? "请核对对话提供的申请码。交接后原对话无法继续输入。" : "接管终端后可选择接续对话。";
    $("session-handoff-summary").textContent = hint;
    requests.hidden = !owns || !codes.length;
    if (requests.dataset.codes !== codes.join() || requests.dataset.session !== record.id) {
      requests.dataset.session = record.id;
      requests.dataset.codes = codes.join();
      requests.replaceChildren(...codes.map(code => actionButton("交给对话 " + code, () =>
        confirmSessionAction("release", "将 " + (record.target_display_name || record.target) + " 的当前终端交给申请码 " + code +
          " 的对话。原对话将不能继续输入，接续对话可在此终端执行命令。", {next_agent: code}))));
    }
    for (const button of requests.children) button.disabled = !owns || sessionBusy || Boolean(pending || record.shell?.active_operation);
  }
  $("session-copy-handoff").addEventListener("click", async () => {
    const record = sessionRecord;
    if (!record?.shared || record.state !== "open" || !dashboard.hasToken()) return;
    const text = "请接续 remote-mng 中设备 " + record.target + " 的原终端。先用 session observe " + record.id +
      " 核对交接摘要、输出和前台，再用 session shared " + record.target + " --session " + record.id +
      " 请求控制。有申请码请告诉我，待我交接后再领取。不要重发未核实命令，不要显示控制令牌。";
    try {
      await navigator.clipboard.writeText(text);
      if (activeSession === record.id) sessionNotice("已复制，请粘贴到要接续的 Agent 对话。");
    } catch {
      if (activeSession !== record.id) return;
      const fallback = $("session-handoff-text");
      fallback.value = text; fallback.dataset.session = record.id; fallback.hidden = false; fallback.select();
    }
  });
  function stopObservation() {
    clearTimeout(observeTimer); observeTimer = null; observation?.abort(); observation = null;
  }
  function disconnectObservation() {
    stopObservation();
    terminalStream?.close();
  }
  function suspendTerminal() {
    if (!sessionRecord || sessionRecord.state !== "open" || sessionRecord.disconnect) return;
    paintedSession = null;
    sessionRecord = {...sessionRecord, unverified:true, idle_claimable:false};
    terminalStream?.close();
    renderSession();
  }
  function commandStatus(receipt, fallback) {
    const exit = receipt?.exit_code;
    if (receipt?.state === "running") return {label: "执行中", tone: "running"};
    if (receipt?.tracking) return {label: "等待结束标记", tone: "running"};
    if (receipt?.state === "succeeded" && exit === 0) return {label: "退出码 0", tone: "succeeded"};
    if (receipt?.state === "failed") return {label: Number.isInteger(exit) ? "失败 · 退出码 " + exit : "失败", tone: "failed"};
    if (receipt?.state === "unknown") return {label: "结果待核实", tone: "unknown"};
    return fallback;
  }
  function agentCommand(event) {
    if (event.kind !== "input" || !["agent", "cli"].includes(event.actor?.kind) ||
        !["step", "shell", "write"].includes(event.mode)) return null;
    const hidden = event.command_hidden === true;
    if (!hidden && !(typeof event.command === "string" && event.command.trim())) return null;
    const author = event.actor.name || (event.actor.kind === "agent" ? "Agent" : "CLI");
    const fallback = event.outcome === "input_sent" ? {label: "已发送", tone: ""} : {label: "送达待核实", tone: "unknown"};
    const literal = typeof event.command_text === "string";
    const truncated = !hidden && (literal ? event.command_text_truncated === true : event.command_truncated === true);
    const origin = [author, timestamp(event.at)].join(" · ");
    const receipt = event.command_receipt;
    const command = {text: hidden ? "敏感命令已隐藏" : literal ? event.command_text : event.command,
      origin, receipt, fallback, truncated, reusable: event.mode === "shell" && !hidden && !truncated};
    applyCommandStatus(command, receipt);
    return command;
  }
  function applyCommandStatus(command, receipt) {
    command.receipt = receipt;
    command.status = commandStatus(receipt, command.fallback);
    command.meta = command.origin + " · " + command.status.label + (command.truncated ? " · 命令已截断" : "");
  }
  function setCommandFinder(open) {
    const panel = $("session-command-records");
    const changed = panel.hidden === open;
    panel.hidden = !open;
    if (changed && open) window.rmgMotion?.reveal(panel);
    if (changed && !open && !terminalWorkspace) window.rmgMotion?.reveal($("session-find-button"), "status");
    $("session-find-button").setAttribute("aria-expanded", String(open));
    $("session-find-button").textContent = open ? "收起查找" : "查找命令";
    $("session-command-navigation").textContent = "";
    if (open) $("session-find-query").focus({preventScroll: true});
  }
  function filterSessionCommands() {
    const query = $("session-find-query").value.trim().toLowerCase();
    let found = false;
    for (const choice of sessionCommands.values()) {
      const matches = choice.command.text.toLowerCase().includes(query);
      choice.row.hidden = !matches;
      found ||= matches;
    }
    const empty = $("session-command-history-empty");
    empty.hidden = found;
    empty.textContent = query ? "未找到匹配的命令" : "暂无命令记录";
  }
  $("session-find-button").addEventListener("click", () => setCommandFinder($("session-command-records").hidden));
  $("session-agent-analyze")?.addEventListener("click", () => {
    if (!dashboard.hasToken() || !sessionRecord || sessionRecord.id !== activeSession) return;
    window.rmgAgentRuns?.open({intent:"terminal", label:sessionRecord.target, selection:directTerminal?.getSelection?.() || "",
      refs:{session_id:activeSession}});
  });
  $("session-save-command")?.addEventListener("click", event => {
    if (!dashboard.hasToken() || !sessionRecord || sessionRecord.id !== activeSession) return;
    deviceActivities?.manual?.(sessionRecord, directTerminal?.getSelection?.() || "", event.currentTarget);
  });
  document.addEventListener("click", event => {
    const panel = $("session-command-records"), trigger = $("session-find-button");
    if (!panel.hidden && event.target !== trigger && !trigger.contains?.(event.target) && !panel.contains(event.target)) setCommandFinder(false);
  });
  $("session-find-query").addEventListener("input", () => {
    $("session-command-navigation").textContent = "";
    filterSessionCommands();
  });
  $("session-command-records").addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.isComposing || event.defaultPrevented) return;
    event.preventDefault();
    setCommandFinder(false);
    $(terminalWorkspace ? "term-more" : "session-find-button").focus({preventScroll: true});
  });
  function renderCommandChoice(choice) {
    choice.status.textContent = choice.command.status.label;
    choice.status.dataset.commandTone = choice.command.status.tone;
    const {receipt, reusable} = choice.command;
    for (const control of choice.captureControls) {
      control.hidden = !(reusable && receipt?.id && receipt.state === "succeeded" && receipt.exit_code === 0);
    }
  }
  function addCommandChoice(event, command, activityRow) {
    if (!Number.isSafeInteger(event.sequence) || sessionCommands.has(event.sequence)) return;
    const row = node("li"), button = node("button", null, "quiet");
    button.type = "button";
    const id = command.receipt?.id;
    if (id) button.dataset.commandId = id;
    const text = node("code", command.text), status = node("small", null, "small");
    button.append(text, status); row.append(button);
    const choice = {row, command, status, captureControls: []};
    if (id && command.reusable && deviceActivities?.capture) {
      for (const parent of [row, activityRow]) {
        const capture = node("button", "保存为常用任务", "quiet wb-capture");
        capture.type = "button";
        capture.setAttribute("aria-haspopup", "dialog");
        capture.addEventListener("click", () => deviceActivities.capture(id, capture));
        choice.captureControls.push(capture);
        parent.append(capture);
      }
    }
    renderCommandChoice(choice);
    button.addEventListener("click", () => {
      if (!id || !directTerminal?.locateCommand(id)) {
        $("session-command-navigation").textContent = "此命令的位置当前无法在终端中定位。";
        return;
      }
      setCommandFinder(false);
      $(terminalWorkspace ? "term-more" : "session-find-button").focus({preventScroll: true});
    });
    const list = $("session-command-history");
    list.insertBefore(row, list.firstChild);
    sessionCommands.set(event.sequence, choice);
    if (sessionCommands.size > 200) {
      const old = sessionCommands.keys().next().value;
      sessionCommands.get(old).row.remove(); sessionCommands.delete(old);
    }
    filterSessionCommands();
  }
  function updateSessionCommandReceipt(receipt) {
    if (!receipt?.id) return;
    const choice = Array.from(sessionCommands.values()).find(item => item.command.receipt?.id === receipt.id);
    if (!choice) return;
    applyCommandStatus(choice.command, receipt);
    renderCommandChoice(choice);
  }
  function appendSessionEvents(events) {
    const list = $("session-live-activity");
    const labels = {claim: "接管终端", release: "归还控制权", abandon: "离开终端，保留人工控制", expired: "控制权已到期"};
    for (const event of events) {
      if (event.kind === "command_update") { updateSessionCommandReceipt(event.command_receipt); continue; }
      const who = event.actor?.name || ({agent: "Agent", console: "开发者", cli: "命令行"}[event.actor?.kind]) || "控制者";
      const label = event.kind === "resize" ? `调整终端尺寸为 ${event.cols} 列 × ${event.rows} 行` :
        event.kind === "input" ? ({direct: "直接输入", shell: "执行 Shell 命令", step: "发送命令", write: "写入终端"}[event.mode] || "发送输入") : labels[event.kind];
      if (!label) continue;
      const bytes = event.kind === "input" && Number.isFinite(event.byte_length) ? " · " + event.byte_length + " 字节" : "";
      const uncertain = event.outcome === "unknown" ? " · 结果待核实" : "";
      const command = agentCommand(event);
      const row = node("li", command?.meta || [timestamp(event.at), who, label + bytes + uncertain].join(" · "));
      if (command) {
        observedAgentCommand = true;
        const body = node("pre", command.text, "session-command-text");
        body.dataset.sensitive = ""; row.append(body);
        addCommandChoice(event, command, row);
      }
      if (event.kind === "input" && Number.isSafeInteger(event.cursor)) {
        const id = activeSession;
        const excerpt = node("pre", "正在读取输出…");
        excerpt.dataset.sensitive = "";
        const views = window.rmgDetailViews, details = views.create("查看此处的输出", excerpt);
        details.addEventListener("rmg:detail-open", async () => {
          if (id !== activeSession) return;
          try {
            const path = logs.path({kind: "session", id}, {offset: event.cursor, limit: 2048});
            const result = await sessionApi(path);
            if (id !== activeSession || !views.isOpen(details)) return;
            const log = logs.describe(result, event.cursor);
            if (log.gap) excerpt.textContent = "这段输出已轮转。";
            else if (log.text) globalThis.RmgTerminalText.createView(excerpt).write(log.text);
            else excerpt.textContent = "此处尚无输出。";
          } catch (error) { if (id === activeSession) excerpt.textContent = errorText(error); }
        });
        row.append(details);
      }
      list.append(row);
      while (list.children.length > 50) list.firstElementChild.remove();
    }
    $("session-activity-empty").hidden = Boolean(list.children.length);
  }
  function scheduleObservation(wait, delay) {
    clearTimeout(observeTimer);
    if (!delay && terminalStream) {
      const next = observeTimer = {};
      Promise.resolve().then(() => { if (observeTimer === next) return pollSession(false, wait); });
      return;
    }
    observeTimer = setTimeout(() => pollSession(false, wait), delay);
    observeTimer?.unref?.();
  }
  async function pollSession(replace = false, wait = 0) {
    if (!activeSession || unavailableSelection || !dashboard.hasToken() || currentView !== "sessions" || document.hidden) return;
    if (replace) stopObservation();
    if (observation) return;
    clearTimeout(observeTimer);
    const read = new AbortController(), id = activeSession, prepareRevision = prepareViewRevision;
    observation = read;
    const current = () => observation === read && id === activeSession && currentView === "sessions" && dashboard.hasToken();
    const saved = !sessionRecord && sessionOffset === 0 && screens.get(id);
    try {
      const cursor = {offset: saved ? saved.cursor : sessionOffset, after_event: eventOffset, wait};
      // A user-initiated refresh also works when an existing socket is stuck.
      let page = !replace && terminalStream && await terminalStream.observe(id, cursor, read.signal);
      if (!page && current()) {
        const query = new URLSearchParams({...cursor, limit: "65536"});
        const signals = globalThis.AbortSignal;
        const bounded = signals?.timeout && signals.any ?
          signals.any([read.signal, signals.timeout((wait + 4) * 1000)]) : read.signal;
        page = await sessionApi("sessions/" + encodeURIComponent(id) + "/observe?" + query, undefined, false, bounded);
      }
      if (!current()) return;
      const record = page.session, log = page.output;
      if (record.id !== id) throw Error("收到其他终端的观察结果，请刷新连接。");
      const expectedDevice = currentSessionLink()?.device;
      if (!sessionRecord && expectedDevice && expectedDevice !== record.target) {
        unavailableSelection = true;
        saveReceipts(); renderSession();
        sessionNotice("终端与指定设备不一致，已停止读取。请从会话列表重新选择。", true);
        return;
      }
      if (saved && !resumeScreen(saved, record, log)) {
        dropScreen(id);
        return pollSession(true);
      }
      const granted = sessionRecord?.queued_request && record.owned_by_requester;
      if (sessionRecord?.unverified) directTerminal?.reconnected?.(id);
      if (record.state === "open" && !record.disconnect) terminalStream?.start(id);
      else terminalStream?.close();
      const typing = ownsSession() && ownsSession(record) && sessionRecord.control_changed_at === record.control_changed_at &&
        !record.handoff?.requests?.length && !granted && (page.events || []).every(e => e.kind === "input" && e.mode === "direct");
      sessionRecord = record;
      if (typing) refreshInputState();
      else renderSession();
      reportTerminalView();
      if (granted) {
        sessionNotice();
        directTerminal?.takeControl(false);
      }
      alignLinkedSession(record);
      const output = $("session-output");
      const nearEnd = !output.hidden && output.scrollHeight - output.scrollTop - output.clientHeight < 80;
      const display = terminalDisplay();
      const gap = log.gap || (typeof log.offset === "number" && log.offset > sessionOffset);
      if (gap) {
        display.breakStream(`[日志已轮转，可用输出从 ${log.offset ?? "较新位置"} 开始。]`);
        sharedShellDisplay?.reset();
      }
      const framePending = ["checking", "busy"].includes(record.shell?.state) || Boolean(record.shell?.active_operation);
      const flushDisplay = log.eof && (record.state !== "open" || !framePending);
      const framedSession = record.shell?.protocol === "posix-framed-v1";
      const projected = sharedShellDisplay?.projectPage?.(log, flushDisplay, framedSession) ??
        {data: sharedShellDisplay?.write(log.data, flushDisplay, framedSession) ?? log.data, anchors: []};
      const writing = directTerminal?.write(projected.data, gap, projected.anchors);
      if (projected.data) display.write(projected.data);
      sessionOffset = log.next_offset ?? sessionOffset;
      const events = page.events || [];
      // A refresh can replace this read while xterm paints. Deliver receipts
      // to both views in the same turn that advances the event cursor.
      appendSessionEvents(events);
      terminalWorkspace?.observe(record, log, events);
      eventOffset = page.next_event ?? eventOffset;
      if (nearEnd) output.scrollTop = output.scrollHeight;
      await writing;
      if (!current()) return;
      paintedSession = log.eof ? id : null; paintedCursor = sessionOffset;
      if (log.eof) directTerminal?.resumePosition?.();
      if (!typing) directTerminal?.render();
      if (prepareRevision === prepareViewRevision && !pendingPreparation(id)) {
        const rid = record.last_prepare_request_id;
        if (rid && loadedPrepareRequest !== rid) {
          const receipt = await sessionApi(preparationPath(id, rid), undefined, false, read.signal);
          if (!current()) return;
          if (prepareRevision === prepareViewRevision) {
            displayPreparation(receipt);
            if (!["running", "pending"].includes(receipt.state)) loadedPrepareRequest = rid;
          }
        }
      }
      if (!log.eof || page.events?.length >= 100 || record.state === "open") {
        scheduleObservation(log.eof ? 10 : 0, log.eof && record.disconnect ? 250 : 0);
      }
      return true;
    } catch (error) {
      if (current() && !read.signal.aborted) {
        if (saved) {
          dropScreen(id);
          if (error.code === "invalid_offset") return pollSession(true);
        }
        paintedSession = null; directTerminal?.render();
        if (!sessionRecord && error.code === "not_found") {
          unavailableSelection = true;
          saveReceipts(); renderSession();
          sessionNotice("找不到指定终端，请从会话列表重新选择。", true);
          return;
        }
        const open = sessionRecord?.state === "open";
        if (open) suspendTerminal();
        if (!open || error.code !== "manager_unreachable") sessionNotice(errorText(error), true);
        scheduleObservation(0, 1000);
      }
    } finally { if (observation === read) observation = null; }
  }
  function handbackWarning(review, nextAgent) {
    const front = {shell_command: "终端仍在执行命令", login: "当前是登录或认证提示",
      application: "应用仍在前台", management_cli: "当前是设备管理命令行",
      alternate_screen: "全屏程序仍在前台", shell: "当前是 Shell"};
    const pending = review.pending_input || review.reason === "pending_input";
    const warnings = [review.changed ? "上次确认后终端已有变化，请重新核对。" : "",
      (sessionRecord.target || "当前终端") + " ",
      front[review.foreground] ? front[review.foreground] + "。" : pending ? "" : "可能尚未回到 Shell。",
      review.operation_id ? "前台操作编号 " + review.operation_id + "。" : "",
      pending ? "可能留有未提交的输入。归还后，下一条命令可能接在后面一起执行。建议先清空当前行。" :
        "归还后，后续输入可能发给当前程序。建议先回到空闲的命令行。",
      review.waiting || nextAgent ? "接续对话正在等待。" : ""];
    return warnings.join("");
  }
  async function releaseSession(path, params, navigation) {
    const draft = $("session-input").value, sid = activeSession, epoch = params.expected_control_changed_at;
    const valid = () => navigation === navigationGeneration && currentView === "sessions" && dashboard.hasToken() &&
      activeSession === sid && ownsSession() && sessionRecord.control_changed_at === epoch && $("session-input").value === draft;
    const label = params.next_agent ? "交给接续对话" : $("session-release").textContent;
    const options = {title: "核对终端状态", acceptLabel: "仍要" + label, cancelLabel: "保留控制权"};
    if (!Number.isFinite(epoch)) throw Error("尚未核对当前控制权，请刷新终端。");
    if (pendingInputs.has(sid) || pendingPreparation(sid)) {
      sessionNotice("仍有输入或工具准备的回执待核实。请先在会话信息中查询原请求。", true); return;
    }
    if (draft && !await confirmAction("当前页面有未发送的命令草稿。草稿会留在本页，不会发送或交给其他人。", options)) return;
    let confirmation, reviews = 0;
    while (valid()) {
      const result = await sessionApi(path, {...params, smart: true, ...(confirmation ? {confirmation} : {})});
      if (result.released === true) return result;
      const review = result.review;
      if (result.released !== false || !review?.confirmation || review.confirmation === confirmation) {
        throw Error("未能确认控制权已归还，请核对当前控制者和终端输出。");
      }
      if (!valid()) break;
      if (++reviews > 2) {
        sessionNotice("终端状态持续变化，已保留控制权。请先让前台停止刷新，核对当前输入后再归还。", true);
        return;
      }
      if (!await confirmAction(handbackWarning(review, params.next_agent), options)) return;
      confirmation = review.confirmation;
    }
    if (sid === activeSession) sessionNotice("会话、控制权或草稿已变化。请核对当前状态后再操作。", true);
  }
  async function performSession(action, params = {}) {
    if (!activeSession || sessionBusy || !dashboard.hasToken() || directTerminal?.pending(activeSession)) return;
    if (terminalWorkspace?.pending(activeSession) && !["claim","interrupt"].includes(action)) return;
    if (action !== "claim" && !ownsSession()) return;
    const origin = document.activeElement, navigation = navigationGeneration;
    const restoreFocus = ["release", "close"].includes(action) && origin === $("session-" + action);
    const control = $(params.after_command ? "session-claim-after" : action === "shell-enable" ? "prepare-shell" : "session-" + action);
    control?.setAttribute("aria-busy", "true");
    sessionBusy = true; renderSession();
    const id = activeSession;
    try {
      const binding = ["claim", "release", "interrupt", "close", "resize"].includes(action) ? leaseBinding(sessionRecord.control_changed_at) : {};
      const path = "sessions/" + encodeURIComponent(id) + "/" + action;
      const result = action === "release" ? await releaseSession(path, {...params, ...binding}, navigation)
        : await sessionApi(path, {...params, ...binding});
      if (!result) return;
      if (id === activeSession) {
        if (params.after_command) {
          stopObservation();
          sessionNotice(result.queued ? "已预约接管。命令结束后将暂停 Agent 输入。" : "已取消预约。");
          await pollSession(true);
          return;
        }
        if (action === "claim" || action === "release" || action === "close") {
          stopObservation();
          if (action === "claim") {
            sessionRecord = {...sessionRecord, ...result, owned_by_requester: true};
            const focus = navigation === navigationGeneration && currentView === "sessions" &&
              (document.activeElement === origin || document.activeElement === document.body);
            directTerminal?.takeControl(focus);
          }
          else sessionRecord = {...sessionRecord, ...result, owned_by_requester: false, controller: null, idle_claimable: false};
          renderSession();
        }
        const claim = result.interrupt?.outcome === "sent" ? "已接管并发送 Ctrl+C。请查看输出确认程序状态。" :
          result.interrupt?.outcome === "unknown" ? "已接管。Ctrl+C 的送达待核实，请先查看输出。" : "";
        const explanation = {claim, release: params.next_agent ? "已指定接续对话。请回该对话领取原终端。" : "",
          interrupt: "已发送 Ctrl+C，请检查输出确认程序状态。", leave: "已发送退出命令，请检查是否回到外层终端。未确认时不要重复退出。", close: "连接已关闭。远端后台进程可能仍在运行。", resize: "终端尺寸已调整。"};
        sessionFeedback(action === "shell-enable" ? (result.shell?.state === "ready" ? "已确认 POSIX Shell，可准备本会话的工具。" : "未确认 POSIX Shell，请核对终端输出。") : explanation[action] ?? "操作已记录。", result);
      }
      refreshSessionList(true);
      if (id === activeSession) pollSession(true);
    } catch (error) {
      if (id === activeSession) {
        const changed = ["control_changed", "foreground_changed"].includes(error.code);
        sessionNotice(changed ? "会话状态已变化。请查看当前控制者和终端输出后再操作。" : errorText(error), true);
        pollSession(true);
      }
    }
    finally {
      control?.removeAttribute("aria-busy");
      if (id === activeSession) {
        sessionBusy = false; renderSession(); directTerminal?.scheduleFit();
        if (restoreFocus && currentView === "sessions" && document.activeElement === document.body) {
          const previous = $("session-" + action), claim = $("session-claim");
          (!previous.disabled ? previous : !claim.disabled ? claim : $("session-title")).focus();
        }
      }
    }
  }
  function renderConnectionStart() {
    const layout = sessionLayout();
    if (!layout) return;
    // A machine can still have useful history after its last device is removed.
    const empty = !activeSession && !pendingOpen && !sessionListError && !unavailableSelection &&
      !$("session-search").value && $("session-state").value === "open" && sessionPage?.matched_active === 0;
    const noRecords = Boolean(empty && sessionPage.matched_history === 0);
    layout.toggleAttribute?.("data-no-records", noRecords);
    layout.toggleAttribute?.("data-first-connection", Boolean(noRecords && admin &&
      !admin.targets.length && !admin.profiles?.length && !isDirty("前台模板")));
    const quick = $("session-quick-connect");
    const targets = empty ? terminalDevices() : [];
    const target = suggestedTerminal(targets);
    if (!quick) return;
    quick.hidden = !target || terminalNeedsSelection || !helperIdentity(target) ||
      Boolean($("session-command").value || $("session-profile").value);
    if (!quick.hidden) {
      updateText(quick, "连接 " + (target.display_name || target.name));
      quick.onclick = () => runButton(quick, () => prepareTerminal(target));
    }
  }
  function renderOpening() {
    renderConnectionStart();
    const submit = $("session-open-submit");
    const busy = submit.getAttribute("aria-busy") === "true";
    const target = openingTarget();
    submit.disabled = busy || !target || Boolean(pendingOpen || blockingInput());
    if ($("term-reconnect")) $("term-reconnect").disabled = busy || sessionRecord?.state !== "disconnected";
    const action = $("session-command").value ? "打开并执行初始命令" :
      $("session-profile").value ? "打开并启动模板" : "打开终端";
    updateText(submit, busy ? (pendingOpen?.request_id ? "正在连接…" : "正在处理…") : action);
    $("session-open-settings").hidden = !target || Boolean(pendingOpen) || !$("session-opening-advanced").hidden;
    submit.hidden = !busy && Boolean(pendingOpen || admin && !terminalDevices().length);
    $("session-add-device").hidden = !admin || Boolean(admin.targets.length || pendingOpen);
    const onboarding = Boolean(admin && !admin.targets.length && !pendingOpen);
    $("session-open-picker").hidden = onboarding;
    $("session-onboarding").hidden = !onboarding || Boolean(activeSession);
    const picker = $("session-open-picker");
    picker.disabled = busy;
    const shortcut = !needsPicker() && picker.parentElement === $("term-tab-add") && reviewedTerminal();
    const waiting = keyWait?.opening;
    const label = waiting ? "正在发送最后的按键，点击取消新建" : busy ? "正在连接…" : pendingOpen ? "查询连接结果" : "新建终端";
    updateText(picker, label);
    picker.title = shortcut && !busy && !waiting ? "新建终端 · " + deviceTitle(shortcut.name, shortcut.target_generation) : label;
    picker.setAttribute("aria-label", picker.title);
    picker.setAttribute("aria-haspopup", shortcut ? "false" : "dialog");
    picker.setAttribute("aria-busy", String(Boolean(busy || waiting)));
    $("session-open-selected-target").textContent = target?.display_name || target?.name || "";
    $("session-open-settings").textContent = $("session-command").value || $("session-profile").value ? "启动设置 · 已配置" : "启动设置";
    for (const id of ["session-open-retry", "session-open-forget"]) {
      $(id).hidden = !pendingOpen;
      $(id).disabled = busy;
    }
  }
  function sessionHasUnfinishedWork() {
    return Boolean(activeSession && (!sessionRecord || (!terminalWorkspace && ownsSession()) || sessionBusy || $("session-input").value ||
      terminalWorkspace?.unfinished() ||
      pendingInputs.has(activeSession) || directTerminal?.pending(activeSession) || pendingPreparation(activeSession)));
  }
  function showMatchingTerminals(target) {
    linkedSession = null;
    $("session-search").value = target.name;
    $("session-state").value = "open";
    sessionHistoryOffset = 0;
    if (activeSession && narrowSessionView()) $("session-list-back").click();
    else if (activeSession) terminalWorkspace?.showList?.();
    refreshSessionList(true);
    $("session-search").focus({preventScroll:true});
    dashboard.notice(target.name + " 有多个终端，请选择要查看的会话。");
  }
  function openingError(error, target) {
    if (error.code === "local_username_unavailable") return "未能读取当前 Windows 账号。请从已登录的 Windows 终端启动管理器后重试。";
    const diagnostic = error.details?.diagnostic;
    const endpoint = diagnostic?.route === "jump" ? "跳板机" : target?.name || "设备";
    if (error.code === "transport_error" && error.details?.error_type === "ChannelOpenError") {
      return endpoint + " 未能打开 SSH 终端。请检查交互登录权限和会话数限制。";
    }
    const reason = {
      connection_refused:"拒绝连接，请核对地址和端口。",
      dns_failed:"的地址无法解析，请核对主机名。",
      timeout:"连接超时，请检查设备和网络。",
      connection_lost:"连接已中断。",
      transport_error:diagnostic?.stage === "terminal" ? "未能打开终端，请检查登录方式。" : "连接中断，请检查设备和网络。"
    }[error.code];
    return reason ? endpoint + " " + reason : errorText(error);
  }
  async function reviewOpeningTarget(target, problem) {
    closeTerminalPicker(false);
    if (!await navigate("devices")) return;
    const navigation = navigationGeneration;
    if (!await refreshAdmin() || navigation !== navigationGeneration || currentView !== "devices") return;
    const item = reviewedDevice(target);
    if (!item) return;
    revealDeviceCard(item);
    selectDevice(item, true);
    if (problem.recovery === "host_key") return beginHostKeyReview(item, "terminal", problem.route);
    if (problem.route === "jump") {
      if (await editDevice(item)) {
        openDeviceAdvanced("device-route-options"); $("device-jump-auth").focus();
      }
      return;
    }
    return repairConnection(item, {state:"auth_required", channel:"terminal"});
  }
  async function openSession(retry = false, {preserveWork = false, background = false, repairs = new Set()} = {}) {
    const submit = $("session-open-submit");
    if (retry !== Boolean(pendingOpen) || !dashboard.hasToken() || submit.getAttribute("aria-busy") === "true"
        || (!retry && blockingInput())) return;
    const selected = activeSession, navigation = navigationGeneration, screen = sessionScreenRevision;
    const opening = terminalOpeningRevision, origin = document.activeElement;
    const reviewed = retry ? pendingOpen.reviewed : openingTarget();
    if (!retry && !reviewed) return;
    const sameTarget = () => reviewed?.name === terminalTarget?.name && helperIdentityMatches(reviewed, terminalTarget);
    const current = () => dashboard.hasToken() && navigation === navigationGeneration &&
      opening === terminalOpeningRevision && screen === sessionScreenRevision && selected === activeSession;
    const inline = !$("session-opening").open;
    const feedback = inline ? "session-connect-progress" : "session-open-error";
    if (!background) clearTabRepair();
    const connecting = retry ? "正在查询连接结果…" : "正在连接 " + (reviewed?.display_name || reviewed?.name || "设备") + "…";
    if (!background) message(feedback, inline && !activeSession ? connecting : "");
    function issue(text, action) {
      if (!current()) return;
      message(feedback, text, true);
      if (action) $(feedback).append(action);
      if (inline && pendingOpen) {
        $(feedback).append(actionButton("查询连接结果", () => openSession(true)));
      }
    }
    submit.setAttribute("aria-busy", "true"); renderOpening();
    let holding = true;
    function releaseOpening() {
      if (!holding) return;
      holding = false;
      submit.removeAttribute("aria-busy");
      renderOpening();
    }
    let params;
    try {
      if (!retry) {
        const target = $("session-target").value;
        if (!target || reviewed?.name !== target || !helperIdentity(reviewed)) {
          throw new Error("请先选择已核对地址的设备。");
        }
        params = {target, ...expectedBinding(reviewed), request_id: identifier()};
        if ($("session-profile").value) params.profile = $("session-profile").value;
        if ($("session-command").value) params.command = $("session-command").value;
        if (!params.profile && !params.command) {
          params.shared = true;
          if (!preserveWork) params.new = true;
        }
        // Match the manager's open_request_key before dispatch. Even a lost first
        // response then has a lookup key that cannot grant an input lease.
        const key = new TextEncoder().encode(controllerId + "\0" + params.request_id);
        const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", key));
        if (!dashboard.hasToken() || navigation !== navigationGeneration || opening !== terminalOpeningRevision || target !== $("session-target").value
            || !helperIdentityMatches(reviewed, openingTarget()) || (params.profile || "") !== $("session-profile").value
            || (params.command || "") !== $("session-command").value) return;
        const locator = "console-open-" + Array.from(hash.slice(0, 20), byte => byte.toString(16).padStart(2, "0")).join("");
        pendingOpen = {request_id: params.request_id, locator, reviewed,
          draft: params.command || params.profile ? terminalDraftVersion : null};
        saveReceipts();
      }
      const result = retry ? await openingReceipt(pendingOpen) : await submitOpening(params, pendingOpen);
      if (!dashboard.hasToken()) return;
      if (!result.id) {
        if (pendingOpen && ["pending","running"].includes(result.request_state)) {
          pendingOpen.checks = (pendingOpen.checks || 0) + 1;
          pendingOpen.checkWhenOnline = pendingOpen.checks < 4;
          if (pendingOpen.checkWhenOnline && inline) {
            if (current()) message(feedback, "正在核对连接结果…");
            return;
          }
        }
        issue("尚未查到连接结果，已保留原请求。");
        return;
      }
      if (pendingOpen?.draft === terminalDraftVersion && sameTarget() && (retry ||
          ($("session-command").value === (params.command || "") && $("session-profile").value === (params.profile || "")))) {
        resetTerminalDraft();
      }
      if (!background && reviewed && sameTarget() && current() && pendingOpen?.draft === null) {
        lastDestination = {target_generation:reviewed.target_generation,
          target_config_fingerprint:reviewed.target_config_fingerprint};
        window.rmgTerminalKit?.save?.("destination", lastDestination);
      }
      pendingOpen = null; saveReceipts();
      if (background && current()) message(feedback);
      refreshSessionList(true);
      if (background && (activeSession || launchDestination || unavailableSelection || $("session-search").value.trim() ||
          $("session-state").value === "disconnected" || ![document.body, $("page-heading")].includes(document.activeElement))) return;
      if (selected !== activeSession || navigation !== navigationGeneration || screen !== sessionScreenRevision ||
          opening !== terminalOpeningRevision || reviewed && !sameTarget()
          || preserveWork && sessionHasUnfinishedWork()
          || retry && activeSession && activeSession !== result.id) {
        message("session-open-error", "已核对原连接，会话编号：" + result.id); return;
      }
      const focus = document.activeElement;
      const focusTerminal = !background && (focus === origin || focus === document.body || $("session-opening").contains(focus));
      closeTerminalPicker(false);
      const closed = terminalOpeningRevision, restoredFocus = document.activeElement;
      await selectSession(result.id, undefined, {detail: true});
      if (navigation === navigationGeneration && screen === sessionScreenRevision && activeSession === result.id && currentView === "sessions") {
        message("session-open-error");
        // The empty-state shortcut disappears when its first terminal mounts.
        // Its natural blur to the page isn't a user choosing a different field.
        const shortcutBlur = restoredFocus === $("session-quick-connect") && restoredFocus?.hidden &&
          document.activeElement === document.body;
        if (focusTerminal && closed === terminalOpeningRevision && (document.activeElement === restoredFocus || shortcutBlur)) {
          $("session-terminal").scrollIntoView({block: "nearest"});
          directTerminal?.focus();
        }
      }
    } catch (error) {
      if (error.details?.open_outcome === "not_started") {
        pendingOpen = null; saveReceipts();
        if (preserveWork && error.code === "shared_session_ambiguous" && sameTarget() &&
            currentView === "sessions" && navigation === navigationGeneration && screen === sessionScreenRevision &&
            opening === terminalOpeningRevision && activeSession === selected && !sessionHasUnfinishedWork()) {
          showMatchingTerminals(reviewed);
          return;
        }
        if (error.code === "target_binding_changed") {
          if (current() && sameTarget()) requireTerminalSelection();
          issue("设备配置已变更，连接未发起。请重新选择设备。");
          refreshAdmin();
        } else if (error.code === "session_target_changed") {
          issue("设备配置已变更。请核对地址后打开新终端，旧会话会保留。");
        } else {
          const problem = reviewed?.config && loginFailure(reviewed, error);
          const keyFor = route => problem?.recovery + ":" + (route || "target");
          const repairKey = keyFor(problem?.route);
          if (["authentication","unlock","host_key"].includes(problem?.recovery) && !repairs.has(repairKey) &&
              params?.shared && current() && sameTarget() && !background) {
            // Only a definitively rejected plain SSH handshake may resume. No
            // foreground commands or writes are carried through the repair.
            let tabAction;
            const canRepair = () => current() && sameTarget() && !pendingOpen && reviewedDevice(reviewed) &&
              (!tabAction || tabAction.isConnected);
            const repair = async () => {
              if (!canRepair()) return true;
              let inspected;
              if (problem.recovery === "host_key") {
                if (!tabAction) message(feedback, "正在核对主机身份…");
                try { inspected = await inspectHostKey(reviewed,"terminal",problem.route); }
                catch (problem) {
                  if (canRepair()) issue(openingError(problem,reviewed));
                  return true;
                }
                if (!canRepair()) return true;
                if (repairs.has(keyFor(inspected.route))) { issue(openingError(error,reviewed)); return true; }
                message(feedback);
              }
              if (tabAction) clearTabRepair();
              releaseOpening();
              closeTerminalPicker(false);
              const version = terminalOpeningRevision;
              const resume = async latest => {
                if (navigation !== navigationGeneration || currentView !== "sessions" || !dashboard.hasToken() ||
                    screen !== sessionScreenRevision || activeSession !== selected || pendingOpen ||
                    latest.target_generation !== reviewed.target_generation || !helperIdentityMatches(deviceByName(latest.name),latest) ||
                    version !== terminalOpeningRevision || $("session-command").value || $("session-profile").value ||
                    preserveWork && sessionHasUnfinishedWork()) return;
                terminalTarget = latest;
                terminalNeedsSelection = false;
                $("session-target").value = latest.name;
                $("session-target-search").value = "";
                message("session-open-error");
                return openSession(false, {preserveWork,repairs:new Set([...repairs,keyFor(inspected?.route || problem.route)])});
              };
              if (problem.recovery === "host_key") {
                await beginHostKeyReview(reviewed, "terminal", inspected.route, resume, inspected);
                return true;
              }
              return repairLogin(reviewed, "terminal", error.code, problem.route, resume);
            };
            // Never put a password box in front of someone typing in another tab.
            if (inline && sessionRecord?.state === "open") {
              const label = problem.recovery === "host_key" ? "核对 SSH 指纹" : "检查登录信息";
              const recover = async () => {
                if (!await repair()) await reviewOpeningTarget(reviewed,problem);
              };
              if (!$("term-strip")?.hidden && window.rmgTerminalKit?.icon) {
                tabAction = offerTabRepair(label,problem.outcome,recover);
              } else issue(problem.outcome, actionButton(label,recover));
              return;
            }
            if (await repair()) return;
            return reviewOpeningTarget(reviewed,problem);
          }
          const action = ["authentication", "host_key", "unlock"].includes(problem?.recovery) ?
            actionButton(problem.recovery === "host_key" ? "核对 SSH 指纹" : "检查设备登录信息",
              () => reviewOpeningTarget(reviewed, problem)) : null;
          issue(openingError(error, reviewed), action);
        }
      } else {
        if (pendingOpen && !background && error.code === "manager_unreachable") pendingOpen.checkWhenOnline = true;
        issue(pendingOpen ? "暂时无法确认连接结果，已保留原请求。" : errorText(error));
      }
    }
    finally {
      if (inline && $(feedback).textContent === connecting) message(feedback);
      releaseOpening();
    }
  }
  renderOpening();
  $("session-open-form").addEventListener("submit", (event) => { event.preventDefault(); return openSession(); });
  $("session-open-retry").addEventListener("click", () => openSession(true));
  $("session-open-forget").addEventListener("click", async () => {
    const request = pendingOpen;
    if (!request || $("session-open-submit").getAttribute("aria-busy") === "true" || !await confirmAction("结束查询不会取消已发出的连接或命令。请先检查会话列表，再决定是否新建连接。",
      {title: "结束连接查询？", acceptLabel: "结束查询", cancelLabel: "保留查询"})) return;
    if (pendingOpen !== request || $("session-open-submit").getAttribute("aria-busy") === "true" || !dashboard.hasToken()) return;
    pendingOpen = null; saveReceipts(); renderOpening();
    message("session-open-error", "已结束查询，原连接或命令不会因此取消。");
  });
  dashboard.refreshSessions = async () => {
    // The directory and the current terminal can recover independently.
    // Start both reads on the original selection, before yielding to a switch.
    const [listed, observed] = await Promise.all([
      refreshSessionList(true),
      activeSession && !unavailableSelection ? pollSession(true) : true,
    ]);
    return Boolean(listed && observed && currentView === "sessions");
  };
  function refreshVisibleSessionList() {
    if (!document.hidden && currentView === "sessions") refreshSessionList();
  }
  setInterval(refreshVisibleSessionList, sessionListInterval);
  document.addEventListener("visibilitychange", refreshVisibleSessionList);
  function sessionContext() {
    const record = sessionRecord;
    return stringify([activeSession, currentView, record?.state, record?.controller, record?.control_state, record?.control_changed_at, record?.input_generation, record?.shell?.active_operation, record?.state_label, record?.profile]);
  }
  async function confirmSessionAction(action, description, params = {}) {
    if (!activeSession || sessionBusy || sessionRecord?.state !== "open" || !dashboard.hasToken() || directTerminal?.pending(activeSession)) return;
    if (action !== "claim" && !ownsSession()) return;
    const expected = sessionContext();
    if (description) {
      const label = {claim: "接管终端", release: "交给接续对话", close: "关闭连接", interrupt: "发送 Ctrl+C", leave: "退出前台", "shell-enable": "启用 Shell"}[action];
      if (!await confirmAction(description, {title: label, acceptLabel: label})) return;
    }
    if (expected !== sessionContext() || !dashboard.hasToken()) {
      sessionNotice("会话或控制权已变化，请核对当前状态后再操作。", true); return;
    }
    await performSession(action, params);
  }
  $("session-claim-after").addEventListener("click", () => {
    const record = sessionRecord;
    if (!record?.shared || !interruptsOnClaim(record) || $("session-claim-after").disabled) return;
    return confirmSessionAction("claim", null, {force: true, after_command: true, request_id: identifier(),
      expected_operation_id: record.shell.active_operation, expected_input_generation: record.input_generation ?? 0,
      ...(record.queued_request ? {cancel_queued: record.queued_request} : {})});
  });
  $("session-claim").addEventListener("click", () => {
    const record = sessionRecord;
    const force = Boolean(record?.controller || record?.control_state === "developer_hold");
    const interrupt = interruptsOnClaim(record);
    const params = {force, request_id: identifier()};
    if (interrupt) Object.assign(params, {interrupt: true, expected_operation_id: record.shell.active_operation,
      expected_input_generation: record.input_generation ?? 0});
    // A held terminal with no writer still needs this explicit gesture.
    // Only a live human writer can actually lose input authority.
    return confirmSessionAction("claim", record?.controller && !agentActor(record.controller_source) ?
      "接管将使当前控制者的输入权限失效。确认接管此会话？" : null, params);
  });
  $("prepare-shell").addEventListener("click", () => confirmSessionAction("shell-enable",
    "请核对终端输出。确认当前已经进入 POSIX Shell？确认后将向当前会话发送 Shell 检查命令。", {confirm_posix: true}));
  async function prepareSession(mode) {
    const sid = activeSession;
    if (!sid || sessionBusy || !dashboard.hasToken() ||
        (mode !== "query" && (directTerminal?.pending(sid) || terminalWorkspace?.pending(sid)))) return;
    let rid = pendingPreparation(sid);
    const tools = ["mdbctl", "ipmitool"].filter(name => $("prepare-" + name).checked);
    if (mode === "prepare") {
      if (rid || !tools.length || !ownsSession() || pendingInputs.has(sid) || sessionRecord?.shell?.state !== "ready") return;
      rid = identifier(); keepPreparation(sid, rid);
    }
    if (mode === "resume" && (!mayResumePreparation() || pendingInputs.has(sid))) return;
    if (!rid) return;
    const revision = ++prepareViewRevision;
    sessionBusy = true; renderSession(); displayPreparation(null);
    const actionLabel = {query: "正在查询原准备结果", prepare: "正在准备工具", resume: "正在继续原准备"};
    $("prepare-status").textContent = actionLabel[mode] + " · " + rid;
    try {
      const path = "sessions/" + encodeURIComponent(sid);
      let receipt;
      if (mode === "query") receipt = await sessionApi(preparationPath(sid, rid));
      else if (mode === "resume") receipt = await sessionApi(path + "/prepare-resume", {request_id: rid});
      else receipt = await sessionApi(path + "/prepare", {request_id: rid, tools});
      if (["succeeded", "partial", "failed"].includes(receipt.state)) keepPreparation(sid, null);
      if (activeSession !== sid || revision !== prepareViewRevision || !dashboard.hasToken()) return;
      displayPreparation(receipt);
      $("prepare-status").textContent = mayResumePreparation() ? "等待原步骤完成超时。可以继续原准备，随后执行剩余检查。" :
        pendingPreparation(sid) ? "结果待核实，请查询原请求。" : "";
    } catch (error) {
      if (activeSession === sid && revision === prepareViewRevision && dashboard.hasToken()) {
        $("prepare-status").textContent = errorText(error) + " · 请查询原准备请求 " + rid;
      }
    } finally { if (activeSession === sid && revision === prepareViewRevision) { sessionBusy = false; renderSession(); } }
  }
  $("prepare-submit").addEventListener("click", () => prepareSession("prepare"));
  $("prepare-query").addEventListener("click", () => prepareSession("query"));
  $("prepare-resume").addEventListener("click", () => prepareSession("resume"));
  $("prepare-forget").addEventListener("click", async () => {
    const sid = activeSession, rid = pendingPreparation(sid);
    if (!rid || sessionBusy || !await confirmAction("请先核对本会话和原准备回执。结束查询不会取消已发送的步骤。",
      {title: "结束准备结果查询？", acceptLabel: "结束查询", cancelLabel: "保留查询"})) return;
    if (activeSession !== sid || sessionBusy || pendingPreparation(sid) !== rid || !dashboard.hasToken()) return;
    keepPreparation(sid, null); $("prepare-status").textContent = "已结束查询 · " + rid; renderSession();
  });
  for (const name of ["mdbctl", "ipmitool"]) $("prepare-" + name).addEventListener("change", renderSession);
  $("session-release").addEventListener("click", () => performSession("release", {}));
  $("session-interrupt").addEventListener("click", () => confirmSessionAction("interrupt", "向当前终端发送 Ctrl+C？可能中断前台程序，不影响独立后台作业。", {request_id: identifier()}));
  $("session-leave").addEventListener("click", () => confirmSessionAction("leave", "按当前模板退出前台？退出后将检查外层提示符。"));
  $("session-close").addEventListener("click", () => confirmSessionAction("close", "关闭此终端连接？这不保证远端程序结束，也不取消独立运行的 Helper 作业。"));
  $("session-resize").addEventListener("click", () => performSession("resize", {cols: Number($("session-cols").value), rows: Number($("session-rows").value)}));
  async function sendInput(retry = false) {
    if (!activeSession || sessionBusy || !dashboard.hasToken() || (!retry && !ownsSession())) return;
    const id = activeSession;
    let rid = pendingInputs.get(id);
    let params;
    if (!retry) {
      if (rid || directTerminal?.pending(id) || terminalWorkspace?.pending(id)) return;
      const data = $("session-input").value;
      if (!data && !$("session-newline").checked) return;
      rid = identifier();
      pendingInputs.set(id, rid); saveReceipts();
      params = {data, newline: $("session-newline").checked, sensitive: $("session-sensitive").checked, request_id: rid};
      $("session-input").value = ""; $("session-sensitive").checked = false;
    }
    if (!rid) return;
    sessionBusy = true; renderSession(); renderSessionList();
    try {
      const path = "sessions/" + encodeURIComponent(id);
      const result = retry ? await sessionApi(path + "/steps/" + encodeURIComponent(rid)) : await sessionApi(path + "/write", params);
      if (activeSession !== id || pendingInputs.get(id) !== rid || !dashboard.hasToken()) return;
      if (result.written === true) {
        pendingInputs.delete(id); saveReceipts();
        sessionFeedback("已记录终端输入，请查看输出并核实执行结果。", result);
      } else {
        sessionFeedback("已找到原请求，发送结果仍待核实。请求编号：" + rid, result);
      }
      await pollSession(true);
    } catch (error) {
      if (activeSession !== id || pendingInputs.get(id) !== rid || !dashboard.hasToken()) return;
      sessionNotice(errorText(error) + "\n结果未确认。请查询原请求：" + rid, true);
    } finally { if (id === activeSession) { sessionBusy = false; renderSession(); renderSessionList(); } }
  }
  $("session-input-form").addEventListener("submit", (event) => { event.preventDefault(); sendInput(); });
  $("session-input").addEventListener("keydown", (event) => { if ((event.ctrlKey || event.metaKey) && event.key === "Enter" && !event.isComposing) { event.preventDefault(); sendInput(); } });
  $("session-retry").addEventListener("click", () => sendInput(true));
  $("session-input-forget").addEventListener("click", async () => {
    const id = activeSession, rid = pendingInputs.get(id);
    if (!rid || sessionBusy || !await confirmAction("请先核对终端输出。结束查询不会取消原输入。",
      {title: "结束输入结果查询？", acceptLabel: "结束查询", cancelLabel: "保留查询"})) return;
    if (activeSession !== id || pendingInputs.get(id) !== rid || sessionBusy || !dashboard.hasToken()) return;
    pendingInputs.delete(id); saveReceipts(); renderSession(); renderSessionList(); sessionNotice("已结束查询。原请求编号：" + rid);
  });
  function abandonSession() {
    directTerminal?.discardUnsent();
    if (!activeSession || !ownsSession()) return;
    const id = activeSession;
    sessionRecord = {...sessionRecord, owned_by_requester: false, controller: null, control_state: "developer_hold"}; renderSession();
    sessionApi("sessions/" + encodeURIComponent(id) + "/release", {abandon: true, ...leaseBinding(sessionRecord.control_changed_at)}, true).catch(() => { /* Lease expiry also preserves human hold. */ });
  }
  window.addEventListener("pagehide", abandonSession);
  window.addEventListener("pagehide", leaveAllTabs);
  document.addEventListener("rmg:console-lock", leaveAllTabs);
  window.addEventListener("pagehide", disconnectObservation);
  document.addEventListener("rmg:console-lock", disconnectObservation);
  document.addEventListener("visibilitychange", () => {
    renderSession();
    reportTerminalView();
    // A hidden tab stops requesting output, but must still receive the
    // acknowledgement of an input already in flight. Page exit closes it.
    if (document.hidden) stopObservation();
    else if (activeSession && currentView === "sessions") { pollSession(true); directTerminal?.scheduleFit(); }
  });
  function clearFormSecrets() { $("device-password").value = ""; $("credential-value").value = ""; pendingChange = null; helperStates.clear(); helperPanels.clear(); loginResults.clear(); deviceRows.clear(); deviceRowKeys.clear(); selectedDevice = null; deviceDetailActivated = false; closeDeviceMaintenance(); activeDeviceTools?.close(); setDeviceManagement(false); inspections?.clear(); renderedDevices = null; }
  window.addEventListener("pagehide", clearFormSecrets);
  window.addEventListener("pagehide", () => { deviceDetails.clear(); pendingDetails.clear(); });
  setInterval(async () => {
    void renewTerminalTabs();
    if (!activeSession || !ownsSession() || heartbeat?.id === activeSession) return;
    const beat = {id: activeSession, lease: sessionRecord.control_changed_at};
    heartbeat = beat;
    try { await sessionApi("sessions/" + encodeURIComponent(beat.id) + "/heartbeat", leaseBinding(beat.lease)); }
    catch (error) {
      if (activeSession !== beat.id || beat.lease !== sessionRecord?.control_changed_at || heartbeat !== beat) return;
      if (error.code !== "manager_unreachable") sessionNotice("输入控制权待核实。" + errorText(error), true);
      suspendTerminal();
      pollSession(true);
    } finally { if (heartbeat === beat) heartbeat = null; }
  }, 5000);
  document.addEventListener("rmg:view-changed", () => reportTerminalView());
  document.addEventListener("rmg:console-lock", () => reportTerminalView(true));
  window.addEventListener("pagehide", () => reportTerminalView(true));
  window.addEventListener("pageshow", () => reportTerminalView());
  setInterval(() => reportTerminalView(false, true), 4000);

  async function showDestination(options) {
    const desired = launchDestination;
    if (!desired || !dashboard.hasToken()) return navigateLocation(options);
    const view = desired.session !== null ? "sessions" : "devices";
    const entering = navigate(view, options), navigation = navigationGeneration;
    if (!await entering || navigation !== navigationGeneration || launchDestination !== desired) return;
    launchDestination = null;
    if (view === "sessions") {
      if (!/^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}$/.test(desired.session)) {
        unavailableSelection = true;
        dashboard.notice("终端编号无效，请从会话列表选择。", "bad");
        return;
      }
      // Display the exact session (including history), without focusing the keyboard.
      return selectSession(desired.session, navigation, {detail: true, device: desired.device});
    }
    const before = selectedDevice;
    if (!await refreshAdmin() || navigation !== navigationGeneration || !dashboard.hasToken()) return;
    if (selectedDevice !== before && deviceDetailActivated) return;
    const device = deviceByName(desired.device);
    if (!device || !desired.generation || !desired.fingerprint ||
        device.target_generation !== desired.generation || device.target_config_fingerprint !== desired.fingerprint) {
      message("device-feedback", "设备已变更或移除，请从列表重新选择。", true);
      return;
    }
    revealDeviceCard(device);
    selectDevice(device, true);
    deviceRows.get(device.name)?.title?.focus({preventScroll: true});
  }
  if (dashboard.hasToken()) refreshAdmin();
  if (window.location) {
    const openCurrentView = () => showDestination({historyMode: "replace", focusHeading: false});
    openCurrentView();
    document.addEventListener("rmg:console-unlocked", openCurrentView);
  }
})();
