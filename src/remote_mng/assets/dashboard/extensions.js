"use strict";

// One renderer for approved contributions. All labels, cells and worker output are plain text.
window.rmgExtensions = (() => {
  const {api, hasToken} = window.rmgDashboard;
  const call = (action, data = {}) => api("extensions/" + action, "POST", data);
  const actions = place => catalog.filter(row => row.contributions.includes(place));
  const moreTitles = {"device.actions":"更多设备操作", "device.adapters":"选择模板",
    "terminal.actions":"更多终端操作", "task.actions":"更多任务操作", "workflow.steps":"更多扩展步骤"};
  let chooser;
  // Keep only operation locators, never a form value, result or control token.
  const pendingKey = "rmg.extension.receipts";
  const ongoing = new Map();
  try {
    const entries = JSON.parse(sessionStorage.getItem(pendingKey) || "[]");
    if (Array.isArray(entries)) for (const [key, request] of entries.slice(-64)) {
      if (typeof key === "string" && key.length <= 4096 && /^[a-f0-9-]{36}$/.test(request)) ongoing.set(key, request);
    }
  } catch { /* Storage may be disabled. Continue with this page's in-memory IDs. */ }
  function savePending() {
    try {
      if (ongoing.size) sessionStorage.setItem(pendingKey, JSON.stringify([...ongoing].slice(-64)));
      else sessionStorage.removeItem(pendingKey);
    } catch { /* The manager still owns the request and the outcome. */ }
  }
  let catalog = [], revision = "", loading = "", generation = 0, current, adapter;

  function element(tag, text, className) {
    const el = document.createElement(tag);
    if (text != null) el.textContent = String(text);
    if (className) el.className = className;
    return el;
  }

  function button(title, fn, style = "quiet") {
    const node = element("button", title, style);
    node.type = "button";
    node.addEventListener("click", fn);
    return node;
  }

  // A revision rides on the existing overview. Never poll on terminal traffic.
  async function refresh(stamp) {
    if (stamp === revision) {
      if (loading && loading !== stamp) { generation++; loading = ""; }
      return;
    }
    if (stamp && stamp === loading) return;
    const ticket = ++generation;
    loading = stamp;
    try {
      const rows = stamp ? (await call("list")).actions : [];
      if (ticket !== generation || !hasToken()) return;
      catalog = rows;
      revision = stamp;
      document.querySelectorAll("[data-rmg-actions]").forEach(renderSlot);
    } catch {
      // Skip unavailable extensions. A later overview can retry without disrupting the page.
    } finally {
      if (ticket === generation) loading = "";
    }
  }
  document.addEventListener("rmg:overview", event => refresh(event.detail?.extension_revision || ""));
  document.addEventListener("rmg:console-lock", () => {
    generation++;
    revision = loading = "";
    catalog = [];
    current?.close();
    chooser?.close();
    ongoing.clear();
    savePending();
    document.querySelectorAll("[data-rmg-actions]").forEach(renderSlot);
  });

  const visibleTitle = row => row.title.trim().replace(/\s+/g, " ").normalize();
  function actionLabels(rows, reserved = []) {
    const seen = new Set(reserved), duplicates = new Set();
    for (const row of rows) {
      const name = visibleTitle(row);
      if (seen.has(name)) duplicates.add(name);
      seen.add(name);
    }
    const ambiguous = row => duplicates.has(visibleTitle(row));
    return {
      title: row => ambiguous(row) ? visibleTitle(row) + " · " + row.action : visibleTitle(row),
      hint: (row, place = "") => ambiguous(row) ? place + row.action : row.extension,
    };
  }

  function paletteActions(terminal, device) {
    const workspace = actions("workspace.actions");
    const sessions = terminal ? actions("terminal.actions") : [];
    const devices = device ? actions("device.actions") : [];
    const labels = actionLabels([...workspace, ...sessions, ...devices]);
    const option = (row, scope) => ({
      name:visibleTitle(row), key:row.action, glyph:scope.session_id ? "terminal" : "right",
      hint:labels.hint(row, scope.session_id ? "终端 · " : scope.target ? scope.target + " · " : "工作区 · "),
      fn:() => open(row, scope),
    });
    return [...workspace.map(row => option(row, {})), ...sessions.map(row => option(row, {session_id:terminal})),
      ...devices.map(row => option(row, device))];
  }

  // A large catalog must not displace the primary operation. Keep the full set searchable by ID.
  function shortcuts(place, run, rows = actions(place)) {
    const limit = place === "device.adapters" ? 1 : 3;
    const title = rows.length > limit ? moreTitles[place] : "";
    const labels = actionLabels(rows, title ? [title] : []);
    const direct = rows.slice(0,title ? limit - 1 : limit).map(row => ({
      title:labels.title(row), id:row.action, run:() => run(row),
    }));
    if (title) {
      direct.push({title, id:"more", run:() => {
        if (!hasToken()) return;
        chooser?.close();
        const dialog = window.rmgTerminalKit.picker(title,"搜索名称或操作编号",rows.map(row => ({
          name:visibleTitle(row), hint:labels.hint(row),
          key:row.action, glyph:"right", fn:() => run(row),
        })));
        chooser = dialog;
        dialog.addEventListener("close", () => { if (chooser === dialog) chooser = null; }, {once:true});
      }});
    }
    return direct;
  }

  function renderSlot(slot) {
    slot.replaceChildren();
    const items = shortcuts(slot.dataset.rmgActions, row => {
      const scope = slot.context();
      if (scope) open(row, scope);
    });
    slot.hidden = !items.length;
    for (const item of items) slot.append(button(item.title,item.run));
  }

  function slot(place, context) {
    const box = element("div", null, "extension-actions");
    box.dataset.rmgActions = place;
    box.context = context;
    renderSlot(box);
    return box;
  }

  function formFields(parent, schema, values = {}, onChange = () => {}) {
    const controls = [];
    for (const [key, field] of Object.entries(schema.properties || {})) {
      const input = element(field.enum ? "select" : "input");
      const initial = values[key] ?? field.default;
      const label = element("label", field.title || key);
      input.name = key;
      input.dataset.wfField = "input." + key;
      input.required = (schema.required || []).includes(key);
      if (field.enum) {
        if (initial == null) input.append(new Option("请选择", ""));
        field.enum.forEach((value, i) => input.append(new Option(String(value), String(i))));
        input.value = initial == null ? "" : String(field.enum.indexOf(initial));
      } else if (field.type === "boolean") {
        input.type = "checkbox";
        input.required = false;
        input.checked = Boolean(initial);
      } else {
        if (field.type === "number" || field.type === "integer") {
          input.type = "number";
          input.step = field.type === "integer" ? "1" : "any";
          if (field.minimum != null) input.min = String(field.minimum);
          if (field.maximum != null) input.max = String(field.maximum);
        } else {
          if (field.maxLength != null) input.maxLength = field.maxLength;
          if (field.minLength != null) input.minLength = field.minLength;
          input.autocomplete = "off";
        }
        input.value = initial ?? "";
      }
      label.append(input);
      if (field.description) label.append(element("small", field.description));
      parent.append(label);
      controls.push(() => {
        if (input.type === "checkbox") return [key, input.checked];
        if (input.value === "" && (!input.required || field.enum || input.type === "number")) return null;
        if (field.enum) return [key, field.enum[Number(input.value)]];
        return [key, input.type === "number" ? input.valueAsNumber : input.value];
      });
      input.addEventListener("input", () => onChange(collect()));
    }
    function collect() { return Object.fromEntries(controls.map(fn => fn()).filter(Boolean)); }
    return collect;
  }

  function present(host, row, result) {
    const data = result.output;
    host.replaceChildren();
    if (!row.view.length) host.append(element("pre", JSON.stringify(data, null, 2)));
    for (const part of row.view) {
      const value = data[part.field];
      if (value == null) continue;
      const box = element("section", null, "extension-" + part.kind);
      box.append(element("h3", part.title));
      if (part.kind === "table") {
        const viewport = element("div", null, "extension-grid");
        viewport.tabIndex = 0;
        viewport.setAttribute("role", "region");
        viewport.setAttribute("aria-label", part.title);
        const table = element("table");
        const fields = row.output.properties[part.field].items.properties;
        const heading = table.createTHead().insertRow();
        for (const key of part.columns) heading.append(element("th", fields[key]?.title || key));
        const body = table.createTBody();
        let cursor = 0;
        const more = button("显示更多", next);
        function next() {
          for (const item of value.slice(cursor, cursor + 50)) {
            const tr = body.insertRow();
            for (const key of part.columns) tr.insertCell().textContent = String(item[key] ?? "—");
          }
          cursor += 50;
          more.hidden = cursor >= value.length;
        }
        next();
        viewport.append(table);
        box.append(viewport, more);
      } else {
        box.append(element(part.kind === "code" ? "pre" : "p", value));
      }
      host.append(box);
    }
  }

  function open(row, scope) {
    if (!hasToken()) return;
    current?.close();
    const dialog = element("dialog", null, "extension-sheet");
    dialog.setAttribute("aria-labelledby", "extension-heading");
    const heading = element("header", null, "dialog-heading");
    const title = element("h2", row.title);
    title.id = "extension-heading";
    const leave = () => dialog.close();
    heading.append(title, button("关闭", leave));
    const sharedTitle = catalog.some(item => item.action !== row.action && visibleTitle(item) === visibleTitle(row));
    const dual = row.contributions.includes("terminal.actions") && row.contributions.includes("workspace.actions");
    const place = scope.target || (scope.session_id ? "当前终端" : dual && !scope.task_id ? "工作区" : "");
    const origin = sharedTitle || dual ? row.action : row.extension;
    const summary = element("p", [place, origin + " " + row.version].filter(Boolean).join(" · "));
    const form = element("form"), fields = element("fieldset");
    let collect = formFields(fields, row.input);
    const message = element("div", "", "extension-status");
    message.setAttribute("role", "status");
    const progress = element("progress");
    progress.max = 100;
    progress.hidden = true;
    progress.setAttribute("aria-label", row.title);
    const output = element("div", null, "extension-output");
    const buttons = element("div", null, "actions");
    const propose = row.contributions.includes("device.adapters") && adapter;
    const verb = propose ? "填入新增设备" : row.title;
    const submit = element("button", verb, "primary");
    submit.type = "submit";
    const key = JSON.stringify([row.action, row.sha256, scope]);
    let request = ongoing.get(key), observing = null, busy = false, stopping = false;
    const view = {
      close: leave,
      refused(id, error) {
        if (id !== request || !dialog.open || !busy) return;
        fields.hidden = false;
        finish(id, {request_id: id, state: "failed", error});
      },
    };
    current = view;
    const recovered = Boolean(request && fields.childElementCount);
    fields.hidden = recovered;
    const reset = button("重新填写", () => {
      output.replaceChildren();
      fields.hidden = false;
      reset.hidden = true;
      submit.hidden = false;
      submit.textContent = verb;
      message.textContent = "";
      fields.querySelector("input, select")?.focus();
    });
    reset.hidden = true;
    const stop = button("停止", async () => {
      const id = request;
      stop.disabled = stopping = true;
      try { finish(id, await call("cancel", {request_id: id})); }
      catch { if (id === request && busy) message.textContent = "正在核对停止结果"; }
      finally { if (id === request) stop.disabled = false; }
    });
    const check = button("查看原结果", () => observe());
    // A durable unknown outcome can never become a successful retry. Only an explicit
    // new intent may detach this view from that receipt. Preserve the manager's journal.
    const separate = button("另开请求", () => uncertain(true));
    const back = button("返回原记录", () => uncertain(false));
    const fresh = button("保留原记录，另开新请求", () => {
      if (busy || !dialog.open || ongoing.get(key) !== request) return;
      ongoing.delete(key);
      savePending();
      request = null;
      back.hidden = fresh.hidden = true;
      fields.replaceChildren();
      collect = formFields(fields, row.input);
      fields.disabled = fields.hidden = submit.hidden = false;
      submit.textContent = verb;
      message.textContent = "";
      (fields.querySelector("input, select") || submit).focus();
    });
    function uncertain(confirm) {
      fields.disabled = true;
      check.hidden = separate.hidden = confirm;
      back.hidden = fresh.hidden = !confirm;
      message.textContent = (confirm ? "上次操作可能已生效。请先核实，另开请求不会重发原操作。原请求编号 " :
        "结果待核实 · ") + request;
    }
    stop.hidden = check.hidden = back.hidden = fresh.hidden = separate.hidden = true;
    buttons.append(check, separate, back, fresh, stop, reset, submit);
    form.append(fields, message, progress, output, buttons);
    dialog.append(heading, summary, form);
    dialog.addEventListener("close", () => {
      dialog.remove();
      if (current === view) current = null;
    }, {once: true});
    document.body.append(dialog);
    dialog.showModal();
    window.rmgMotion?.reveal(dialog, "surface");

    function running(text) {
      fields.disabled = busy = submit.hidden = true;
      stop.hidden = progress.hidden = false;
      check.hidden = separate.hidden = true;
      message.textContent = text;
    }
    function finish(id, receipt) {
      if (id !== request || !dialog.open || !busy) return;
      if (receipt.request_id !== request || (receipt.sha256 && receipt.sha256 !== row.sha256) ||
          (receipt.action && receipt.action !== row.action)) throw new Error("扩展回执与请求不匹配");
      if (receipt.state === "running") {
        message.textContent = receipt.message || "正在运行";
        if (receipt.progress) progress.value = receipt.progress;
        return;
      }
      fields.disabled = busy = false;
      progress.hidden = stop.hidden = true;
      const unknown = receipt.state === "unknown";
      submit.hidden = unknown || fields.hidden;
      reset.hidden = unknown || !fields.hidden;
      check.hidden = !unknown;
      if (!unknown && ongoing.get(key) === id) { ongoing.delete(key); savePending(); }
      if (receipt.state === "succeeded") {
        if (propose) {
          leave();
          adapter(receipt.output);
          return;
        }
        message.textContent = fields.hidden ? "已找回原结果" : "已完成";
        present(output, row, receipt);
        submit.textContent = "再次运行";
      } else if (unknown) uncertain(false);
      else message.textContent = receipt.state === "cancelled" ? "已停止" : "未完成 · " + (receipt.error?.message || "请检查输入");
    }
    async function observe() {
      const id = request;
      if (observing === id || !dialog.open) return;
      observing = id;
      running("正在读取原结果");
      try {
        while (id === request && busy && dialog.open) {
          finish(id, await call("get", {request_id: id, wait: 5}));
        }
      } catch {
        if (id === request && dialog.open && busy) {
          progress.hidden = stop.hidden = true;
          check.hidden = false;
          message.textContent = "结果待核实 · " + request;
        }
      } finally { if (observing === id) observing = null; }
    }
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (busy || !dialog.open || submit.hidden) return;
      const input = collect();
      const id = crypto.randomUUID();
      request = id;
      ongoing.set(key, request);
      savePending();
      output.replaceChildren();
      stop.disabled = stopping = false;
      progress.removeAttribute("value");
      running("正在运行");
      let receipt;
      try {
        receipt = await call("run", {action: row.action, sha256: row.sha256, request_id: id, context: scope, input});
        if (id !== request || !busy || !dialog.open) return;
        if (stopping && receipt.state === "running") finish(id, await call("cancel", {request_id: id}));
        else finish(id, receipt);
      } catch (error) {
        // The original view may already be gone. Only remove this exact request,
        // and wake a reopened view if it was waiting for the same receipt.
        if (!receipt && ongoing.get(key) === id && (error.details?.business_input === "not_sent" ||
            ["extension_context","extension_disabled","extension_changed","extension_busy","target_binding_changed",
             "invalid_extension","invalid_extension_data"].includes(error.code))) {
          ongoing.delete(key);
          savePending();
          current?.refused(id, error);
          return;
        }
      }
      if (id === request && busy) await observe();
    });
    if (request) observe();
    else if (!fields.childElementCount) form.requestSubmit();
    else fields.querySelector("input, select")?.focus();
  }

  function routes(select, saved) {
    select.querySelectorAll("[data-transport]").forEach(option => option.remove());
    const rows = actions("transport.routes");
    function add(binding, title) {
      const option = new Option(title, "ext-" + binding.action + "-" + binding.sha256);
      option.dataset.transport = JSON.stringify(binding);
      select.append(option);
      return option.value;
    }
    const labels = actionLabels(rows);
    let selected;
    for (const item of rows) {
      const value = add({action: item.action, sha256: item.sha256}, labels.title(item) + " · " + item.version);
      if (item.action === saved?.action && item.sha256 === saved.sha256) selected = value;
    }
    if (saved) select.value = selected || add(saved, saved.action + " · 原版本不可用");
  }

  return {actions, actionLabels, shortcuts, paletteActions, open, slot, formFields, routes, setAdapter: fn => { adapter = fn; }};
})();
