"use strict";

(() => {
  const dashboard = window.rmgDashboard;
  const node = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = String(text);
    if (cls) el.className = cls;
    return el;
  };
  const sources = {unknown: "未知", user: "用户指定", shell_probe: "Shell 检查", device_tree: "设备树",
    proc: "/proc", clp_prompt: "管理命令行提示符", ipmcget_version: "ipmcget 版本信息", uname_m: "uname -m"};
  const profiles = {auto: "自动识别", "hi1712-openubmc": "Hi1712 / openUBMC", "ibmc-cli": "iBMC 管理命令行"};
  const identityFields = {platform: "管理平台", chip: "芯片", firmware: "固件", os: "系统", os_id: "系统标识",
    os_version: "系统版本", os_family: "系统家族", architecture: "系统架构", entry: "终端入口"};

  function devicePanel(name, inspection) {
    const panel = node("section", undefined, "device-environment");
    const summary = node("dl", undefined, "device-workspace-facts");
    const open = node("button", "查看探测来源", "quiet"); open.type = "button";
    const details = node("dialog", undefined, "device-environment-dialog");
    details.setAttribute("aria-label", name + " 的设备环境与适配");
    const heading = node("h2", "设备环境与适配"), facts = node("div"), status = node("p", "", "small");
    const close = node("button", "关闭", "quiet"); close.type = "button";
    const header = node("div", undefined, "dialog-heading");
    header.append(heading, close);
    status.setAttribute("role", "status");
    const form = node("fieldset", undefined, "device-environment-profiles");
    form.append(node("legend", "适配方案"));
    const choices = new Map();
    for (const [value, text] of Object.entries(profiles)) {
      const option = node("input"); option.type = "radio"; option.name = "profile-" + name; option.value = value;
      const label = node("label"); label.append(option, node("span", text)); form.append(label);
      choices.set(value, option);
    }
    const save = node("button", "保存适配方案", "quiet"); save.type = "button";
    form.append(save); details.append(header, facts, form, status);
    panel.append(node("h4", "设备环境"), summary, open, details);
    const path = "targets/" + encodeURIComponent(name) + "/environment";
    let snapshot = null, busy = false, selected = "auto";

    function controls() {
      for (const choice of choices.values()) choice.disabled = busy || !snapshot;
      save.disabled = busy || !snapshot || selected === (snapshot.environment.declared_profile || "auto");
    }
    function renderSummary(env) {
      summary.replaceChildren();
      for (const [label, value] of [["系统", env?.os?.value || env?.platform?.value], ["系统架构", env?.architecture?.value], ["终端入口", env?.entry?.value]]) {
        if (!value) continue;
        const line = node("div");
        line.append(node("dt", label), node("dd", value === "posix" ? "POSIX Shell" : value)); summary.append(line);
      }
      if (!summary.children.length) {
        const line = node("div");
        line.append(node("dt", "环境"), node("dd", "尚未确认")); summary.append(line);
      }
    }
    function render(env) {
      const identities = [env?.platform?.value, env?.chip?.value, env?.os?.value].filter(Boolean);
      facts.replaceChildren();
      renderSummary(env);
      if (env) {
        for (const [key, title] of Object.entries(identityFields)) {
          const field = env[key];
          if (field?.value) {
            const value = Array.isArray(field.value) ? field.value.join("、") : field.value;
            const source = sources[field.source] || field.source || "来源未知";
            const previous = field.observed_at ? " · 上次观测于 " + new Date(field.observed_at * 1000).toLocaleString() : "";
            facts.append(node("p", title + "：" + value + " · " + source + previous, "small"));
          }
        }
        if (!identities.length) facts.append(node("p", "身份尚未确认，可在设备卡运行完整诊断。", "small"));
        if (env.conflict) {
          const names = (env.conflicting_fields || []).map(k => identityFields[k] || k).join("、");
          facts.append(node("p", "指定的方案与设备观测有冲突" + (names ? "（" + names + "）" : "") + "，请核对入口和固件。", "advice"));
        }
        facts.append(node("p", "当前适配：" + (profiles[env.profile] || env.profile || "待确认") +
          (env.checked_at ? " · 检查于 " + new Date(env.checked_at * 1000).toLocaleString() : ""), "small"));
        selected = env.declared_profile || "auto";
        for (const [key, choice] of choices) choice.checked = key === selected;
      }
      controls();
    }
    render(inspection?.environment);
    async function read() {
      if (!details.open || busy) return;
      busy = true; controls(); status.textContent = "正在读取本地环境记录…";
      try {
        snapshot = await dashboard.api(path);
        render(snapshot.environment); status.textContent = "";
      } catch (error) {
        snapshot = null; status.textContent = error.message || String(error);
      } finally { busy = false; controls(); }
    }
    open.addEventListener("click", () => {
      details.showModal();
      return read();
    });
    close.addEventListener("click", () => details.close());
    for (const [key, choice] of choices) choice.addEventListener("change", () => {
      if (choice.checked) selected = key;
      controls();
    });
    save.addEventListener("click", async () => {
      if (save.disabled || !snapshot || busy) return;
      const expected = snapshot, profile = selected;
      busy = true; controls(); status.textContent = "正在保存…";
      try {
        snapshot = await dashboard.api(path, "POST", {
          profile, expected_target_generation: expected.target_generation,
          expected_target_config_fingerprint: expected.target_config_fingerprint
        });
        render(snapshot.environment); status.textContent = "已保存适配方案。";
        await dashboard.refreshOverview();
      } catch (error) {
        snapshot = null; status.textContent = (error.message || String(error)) + "。请关闭后重新查看，核对设备再保存。";
      } finally { busy = false; controls(); }
    });
    let observed = inspection;
    return {element: panel, observe(next) {
      if (observed === next) return;
      observed = next;
      // A refreshed observation can update the device summary without
      // replacing the open dialog or its unsaved adaptation selection.
      renderSummary(next?.environment || snapshot?.environment);
    }};
  }

  const states = {pending: "等待处理", running: "准备中", succeeded: "准备完成", partial: "部分可用", failed: "准备失败", unknown: "结果待核实"};
  const loads = {not_needed: "无需加载", not_applicable: "当前适配不加载", pending: "等待加载", loaded_this_session: "已在本会话加载", unreadable: "无法读取", failed: "加载失败", unknown: "结果待核实"};
  const resolution = {alias: "别名", command: "命令", unresolved: "未解析"};
  const startup = {verified: "启动已验证", failed: "启动失败", unverified: "启动结果待确认", not_checked: "未检查启动"};
  const reasons = {not_resolved: "找不到工具", not_found_after_profile: "加载后仍找不到工具",
    incomplete_probe_output: "探测输出不完整", startup_failed: "启动命令报告错误",
    unrecognized_output: "未识别的启动输出", observation_timeout: "等待输出超时"};
  function probeSummary(probe) {
    return [resolution[probe.resolution] || probe.resolution, startup[probe.startup] || probe.startup,
      reasons[probe.reason] || probe.reason].filter(Boolean).join(" · ");
  }
  function preparationResult(report) {
    const box = document.getElementById("prepare-result");
    box.replaceChildren();
    if (!report) return;
    const historical = report.current === false && ["succeeded", "partial", "failed"].includes(report.state);
    box.append(node("strong", (states[report.state] || report.state) + (historical ? " · 历史回执" : "")),
      node("p", "会话 " + report.session_id + " · 请求 " + report.request_id, "small monospace"),
      node("p", "/etc/profile：" + (loads[report.profile_load] || report.profile_load || "尚未检查"), "small"));
    for (const [tool, result] of Object.entries(report.tools || {})) {
      const continuation = report.current && result.startup === "verified" && result.next_action?.method === "session.exec" ?
        " · 可在本会话继续执行" : "";
      if (result.before_probe) {
        const row = node("div");
        row.append(node("strong", tool + continuation), node("p", "首次检查：" + probeSummary(result.before_probe), "small"));
        if (result.after_probe) row.append(node("p", "加载后检查：" + probeSummary(result.after_probe), "small"));
        box.append(row); continue;
      }
      const before = resolution[result.before] || result.before || "未检查";
      const after = resolution[result.after] || result.after || "未检查";
      const state = startup[result.startup] || result.startup || "未检查";
      box.append(node("p", tool + " · " + before + " → " + after + " · " + state +
        (result.reason ? " · " + (reasons[result.reason] || result.reason) : "") + continuation, "small"));
    }
    if (report.reason) box.append(node("p", reasons[report.reason] || report.reason, "advice"));
  }
  window.rmgEnvironment = {devicePanel, preparationResult};
})();
