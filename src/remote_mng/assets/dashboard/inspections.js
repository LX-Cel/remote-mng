"use strict";

window.rmgInspectionPanels = function ({dashboard, node, button, identifier, identity, expectedBinding, lookup, visible, showReport}) {
  const runs = new Map();
  const stages = {credentials: "登录凭据", connection: "终端登录", environment: "Shell 与目标环境",
    helper: "Helper 协议", helper_storage: "Helper 存储", sftp: "SFTP 文件通道"};
  const states = {pending: "等待", running: "检查中", succeeded: "已完成", failed: "失败", unknown: "结果待确认",
    pass: "通过", warning: "需要处理", fail: "失败", not_checked: "未检查", skipped: "已跳过"};
  const duration = ms => Number.isFinite(ms) ? (ms < 1000 ? Math.round(ms) + " ms" : (ms / 1000).toFixed(1) + " s") : "";
  const finished = run => run.snapshot && !["running", "pending"].includes(run.snapshot.state);
  const key = name => "rmg.inspection." + name;
  const binding = item => JSON.stringify(identity(item) || item.config);
  function current(run) {
    const item = lookup(run.name);
    return dashboard.hasToken() && runs.get(run.name) === run && item && binding(item) === run.binding;
  }
  function remember(run) {
    if (!identity(lookup(run.name))) return;
    try { sessionStorage.setItem(key(run.name), JSON.stringify({binding: run.binding, rid: run.rid})); }
    catch { /* The in-memory receipt remains usable. */ }
  }
  function obtain(item) {
    const bound = binding(item);
    let run = runs.get(item.name);
    if (run?.binding === bound) return run;
    run = {name: item.name, binding: bound, expected: expectedBinding(item), box: node("section"), rid: null, snapshot: null, busy: false, error: ""};
    run.box.setAttribute("aria-label", "完整诊断 · " + item.name);
    try {
      const saved = JSON.parse(sessionStorage.getItem(key(item.name)));
      if (identity(item) && saved?.binding === bound && typeof saved.rid === "string") run.rid = saved.rid;
    } catch { /* No recoverable receipt in this tab. */ }
    runs.set(item.name, run);
    return run;
  }
  function render(run) {
    const box = run.box, snapshot = run.snapshot;
    box.hidden = !run.rid;
    box.replaceChildren();
    if (box.hidden) return;
    box.append(node("h4", "完整诊断 · " + run.name));
    if (run.stale) { box.append(node("p", "设备配置已变更。请刷新设备卡，核对后重新运行完整诊断。", "advice")); return; }
    if (snapshot) {
      const label = snapshot.result?.state === "needs_attention" ? "已完成，有项目需要处理" : states[snapshot.state];
      box.append(node("p", [label, duration(snapshot.elapsed_ms)].filter(Boolean).join(" · "), "small"));
      const list = node("ul");
      for (const step of snapshot.stages || []) {
        list.append(node("li", [stages[step.name] || step.name, states[step.state] || step.state,
          duration(step.elapsed_ms)].filter(Boolean).join(" · ")));
      }
      box.append(list);
      if (snapshot.error || snapshot.reason) box.append(node("p", snapshot.error?.message || snapshot.reason, "advice"));
      if (snapshot.result) showReport(box, snapshot.result);
    } else if (!run.error) box.append(node("p", "正在读取诊断进度…", "small"));
    if (run.error) {
      box.append(node("p", run.error, "advice"), button(run.missing ? "以原请求重试" : "查询原诊断",
        () => update(run, run.missing)));
    }
  }
  async function update(run, submit = false) {
    if (run.busy || !current(run)) return;
    run.busy = true; run.error = ""; run.missing = false;
    const base = "targets/" + encodeURIComponent(run.name) + "/inspections";
    try {
      const snapshot = submit ? await dashboard.api(base, "POST", {request_id: run.rid, ...run.expected})
        : await dashboard.api(run.snapshot?.id ? "inspections/" + encodeURIComponent(run.snapshot.id)
          : base + "/requests/" + encodeURIComponent(run.rid));
      if (!current(run)) return;
      if (snapshot.target !== run.name || snapshot.request_id !== run.rid) throw new Error("返回的诊断与当前请求不一致。");
      const seen = identity(snapshot);
      if (snapshot.binding_current === false || (seen && identity(lookup(run.name)) && JSON.stringify(seen) !== run.binding)) {
        run.stale = true; run.snapshot = null; render(run); return;
      }
      run.snapshot = snapshot;
      render(run);
    } catch (error) {
      if (!current(run)) return;
      if (error.code === "target_binding_changed") { run.stale = true; run.snapshot = null; render(run); return; }
      run.error = "诊断回执未确认 · " + (error.message || String(error));
      run.missing = !submit && error.code === "not_found";
      render(run);
    } finally { run.busy = false; }
    if (current(run) && finished(run) && !run.error) await dashboard.refreshOverview();
  }
  function poll() {
    if (visible() && dashboard.hasToken()) for (const run of runs.values()) {
      if (run.rid && !finished(run) && !run.error && !run.stale) update(run);
    }
  }
  setInterval(poll, 700);
  return {
    mount(item) {
      const run = obtain(item);
      // Rendering a card, including after reload, only observes an existing request.
      if (!run.box.children.length) render(run);
      return run.box;
    },
    async start(item) {
      const run = obtain(item);
      if (run.busy) return;
      if (run.rid && !finished(run) && !run.stale) return update(run);
      run.rid = identifier(); run.snapshot = null; run.error = ""; run.missing = false; run.stale = false;
      remember(run); render(run);
      run.box.scrollIntoView({behavior: "smooth", block: "nearest"});
      await update(run, true);
    },
    clear() { runs.clear(); },
    prune() { for (const name of runs.keys()) if (!lookup(name)) runs.delete(name); },
    poll,
  };
};
