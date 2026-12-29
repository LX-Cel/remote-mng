"use strict";

// Plain text is the only rendering path for device data. Icons below are static paths.
window.rmgTerminalKit = (() => {
  const $ = id => document.getElementById(id);
  const paths = {
    menu:"M4 5h16M4 12h16M4 19h16", list:"M3 5h18v14H3zM9 5v14M5.5 9h1m-1 3h1m-1 3h1",
    plus:"M5 12h14M12 5v14", minus:"M5 12h14", close:"M6 6l12 12M6 18L18 6",
    more:"M5 12h.5M12 12h.5M19 12h.5", grip:"M12 5v.5M12 12v.5M12 19v.5",
    right:"m9 6 6 6-6 6", down:"m6 9 6 6 6-6", up:"m6 15 6-6 6 6", back:"m10 5-7 7 7 7M3 12h18",
    search:"M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6",
    blocks:"M3 3h18v7H3zM3 14h18v7H3zM6 6.5h4M6 17.5h7",
    swap:"M4 8h16l-4-4m4 12H4l4 4",
    split:"M3 4h18v16H3zM12 4v16", stack:"M3 4h18v16H3zM3 12h18",
    focus:"M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5", restore:"M9 4v5H4m11-5v5h5M9 20v-5H4m16 0h-5v5",
    window:"M20 13v7H4V4h7M15 3h6v6m0-6L10 14", terminal:"m4 6 6 6-6 6m9 0h7",
    command:"M8 8H5a3 3 0 1 1 3-3v14a3 3 0 1 1-3-3h14a3 3 0 1 1-3 3V5a3 3 0 1 1 3 3H8",
    check:"m4 12 5 5L20 6", fail:"M12 4 2 20h20ZM12 10v4m0 3v.1", stop:"M6 5v14m12-14v14",
    play:"M6 4v16l13-8z", refresh:"M20 8a9 9 0 1 0 .3 7M20 3v6h-6",
    clock:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v5l3 2",
    history:"M3 6v5h5M3 11a9 9 0 1 1 2 7M12 7v5l3 2", mark:"M6 4h12v17l-6-4-6 4Z",
    pin:"M8 4h8m-7 0v7l-4 4h14l-4-4V4m-3 11v6", copy:"M9 9h11v12H9zM5 15H3V3h11v2",
    edit:"M4 20l4-1L21 6l-3-3L5 16Zm12-15 3 3M13 20h7", clear:"M4 20h16M4 14l6 6h2l9-9-8-8zM9 9l8 8",
    diff:"M5 5h6M8 2v6M4 16h7m3-11h6m-6 11h6", type:"M3 18 9 5l6 13M5 14h8m3-3c5-2 5 0 5 3v4m0-4c-7-2-7 6 0 3",
    info:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0Zm-9-4v.2m0 3V17",
    agent:"m10 4 2 6 6 2-6 2-2 6-2-6-6-2 6-2zm8-2v5m-2.5-2.5h5",
    settings:"M4 6h3m4 0h9M4 18h9m4 0h3M7 3v6h4V3Zm6 12v6h4v-6Z",
    keyboard:"M2 5h20v14H2zM6 9h.2m3.8 0h.2m3.8 0h.2m3.6 0h.2M6 12h.2m3.8 0h.2m3.8 0h.2m3.6 0h.2M8 15h8",
    guide:"M3 4h6q3 0 3 3 0-3 3-3h6v15h-6q-3 0-3 2 0-2-3-2H3ZM12 7v14",
    timeline:"M5 4v3m0 4v3m0 4v2M3 7h4v4H3zM3 14h4v4H3zM11 9h9m-9 7h7",
    bolt:"m14 2-11 12h8l-1 8 11-13h-8z",
  };
  function el(tag, text, cls) {
    const item = document.createElement(tag);
    if (text != null) item.textContent = text;
    if (cls) item.className = cls;
    return item;
  }
  function icon(name) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg"), path = document.createElementNS(ns, "path");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", "term-icon");
    path.setAttribute("d", paths[name] || paths.more);
    if (["more","grip"].includes(name)) path.setAttribute("stroke-width","3.6");
    svg.append(path);
    return svg;
  }
  function label(item, name, glyph, visible = false) {
    item.setAttribute("aria-label", name);
    item.title = name;
    item.replaceChildren();
    if (glyph) item.append(icon(glyph));
    if (visible || !glyph) item.append(el("span", name));
    return item;
  }
  function button(name, run, glyph, visible = false, cls = "quiet") {
    const item = label(el("button", null, cls), name, glyph, visible);
    item.type = "button";
    item.addEventListener("click", run);
    return item;
  }
  function input(name, type = "text") {
    const field = el("input");
    field.type = type;
    field.autocomplete = "off";
    field.spellcheck = false;
    field.setAttribute("aria-label", name);
    field.setAttribute("autocapitalize", "none");
    return field;
  }
  function setting(name, field) {
    const row = el("label", null, "term-setting");
    row.append(el("span", name), field);
    return row;
  }
  function options(name, choices, value, change) {
    const field = el("select");
    field.setAttribute("aria-label", name);
    for (const [id, text] of choices) field.append(new Option(text, id));
    field.value = String(value);
    field.addEventListener("change", () => change(field.value));
    return setting(name, field);
  }
  function check(name, value, change) {
    const field = input(name, "checkbox");
    field.checked = value;
    field.addEventListener("change", () => change(field.checked));
    return setting(name, field);
  }
  function loadPreference(key, fallback) {
    try { return JSON.parse(localStorage.getItem("rmg.terminal." + key)) ?? fallback; }
    catch { return fallback; }
  }
  function save(key, value) {
    try { localStorage.setItem("rmg.terminal." + key, JSON.stringify(value)); return true; }
    catch { return false; }
  }
  function modal(name, cls = "") {
    const dialog = el("dialog", null, "term-dialog " + cls);
    dialog.setAttribute("aria-label", name);
    const head = el("div", null, "term-head");
    head.append(el("h2",name), button("关闭", () => dialog.close(), "close"));
    dialog.append(head);
    document.body.append(dialog);
    dialog.addEventListener("close", () => dialog.remove(), {once:true});
    window.rmgDashboard.onBackdropClick?.(dialog, () => dialog.close());
    return dialog;
  }
  // Fast local search stays available while optional remote results are loading.
  function picker(title, placeholder, items, more = null) {
    const dashboard = window.rmgDashboard;
    const dialog = modal(title,"term-palette");
    const box = input(more ? "搜索操作、设备和任务" : placeholder,"search");
    box.placeholder = placeholder;
    const results = el("div",null,"term-results");
    results.id = more ? "term-palette-results" : "extension-picker-results";
    box.setAttribute("role","combobox");
    box.setAttribute("aria-expanded","true");
    box.setAttribute("aria-controls",results.id);
    results.setAttribute("role","listbox");
    const pageSize = 80;
    let offset = 0, extra = [], selected = 0, revision = 0, wait;
    function move(index) {
      const rows = results.children;
      if (!rows.length) { box.removeAttribute("aria-activedescendant"); return; }
      rows[selected]?.setAttribute("aria-selected","false");
      selected = (index + rows.length) % rows.length;
      rows[selected].setAttribute("aria-selected","true");
      rows[selected].scrollIntoView({block:"nearest"});
      box.setAttribute("aria-activedescendant",rows[selected].id);
    }
    function draw(append = false) {
      const term = box.value.toLowerCase().trim();
      const choices = [...items.filter(row =>
        !term || [row.name, row.hint, row.key].join(" ").toLowerCase().includes(term)), ...extra];
      // A query has exactly one remote reply and it only appends to the local matches.
      // Keep existing options (including page controls) and the active descendant in place.
      const start = append ? results.childElementCount : 0;
      const page = choices.slice(offset,offset + pageSize);
      if (offset > 0) page.unshift({name:"上一页",page:offset - pageSize});
      if (choices.length > offset + pageSize) page.push({name:"下一页",page:offset + pageSize});
      const entries = page.slice(start).map((row,index) => {
        const entry = button(row.name,() => {
          if (row.page != null) {
            offset = row.page;
            draw();
            box.focus();
            return;
          }
          dialog.close();
          if (dashboard.hasToken()) row.fn();
        }, row.glyph, true);
        entry.id = results.id + "-" + (start + index);
        if (row.key) entry.classList.add("term-extension-option");
        entry.tabIndex = -1;
        entry.setAttribute("role","option");
        entry.setAttribute("aria-selected","false");
        if (row.hint) {
          entry.append(el("small",row.hint));
          entry.setAttribute("aria-description",row.hint);
        }
        return entry;
      });
      if (start) {
        results.append(...entries);
        return;
      }
      results.replaceChildren(...entries);
      results.classList.toggle("is-empty", !entries.length);
      move(offset ? 1 : 0);
    }
    function filter() {
      const id = ++revision, query = box.value.trim();
      clearTimeout(wait);
      offset = selected = 0;
      extra = [];
      draw();
      if (!more) return;
      wait = setTimeout(async () => {
        if (!dialog.open || !dashboard.hasToken()) return;
        try {
          const rows = await more(query);
          if (!dialog.open || id !== revision) return;
          extra = rows;
          draw(true);
        } catch { /* Local actions and device search remain available offline. */ }
      },120);
    }
    box.addEventListener("input",filter);
    box.addEventListener("keydown",event => {
      if (event.isComposing) return;
      if (event.key === "Escape") { event.preventDefault(); dialog.close(); return; }
      if (event.key === "ArrowUp" || event.key === "ArrowDown") {
        event.preventDefault(); move(selected + (event.key === "ArrowUp" ? -1 : 1));
      } else if (event.key === "Enter") { event.preventDefault(); results.children[selected]?.click(); }
    });
    dialog.append(box,results);
    dialog.showModal();
    filter();
    box.focus();
    return dialog;
  }
  async function copy(value) {
    if (!value) return false;
    try { await navigator.clipboard.writeText(value); return true; }
    catch { return false; }
  }
  function privateText(text) {
    if (/(?:^|\s)-p\s*\S+/.test(text) && !/^mkdir\s+-p\s+[\w./-]+$/.test(text.trim())) return true;
    return /(?:password|passwd|passphrase|cookie|authorization|token|secret|api[_-]?key|private[_-]?key|口令|密码|密钥|令牌|bearer\b|BEGIN .*PRIVATE KEY|:\/\/\S+:\S+@|\[REDACTED\]|\[已隐藏\]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069])/i.test(text) ||
      /(?:^|\s)(?:-u\s*\S+:|--user[= ]\S+:|-b\s*\S+=|Basic \S|[\w-]*(?:auth|pwd|cred|key|session)[\w-]*=)|\b(?:sk-|gh[pousr]_|github_pat_)[a-zA-Z0-9_-]{12,}/i.test(text);
  }
  const resultNames = {running:"运行中", succeeded:"成功", failed:"失败", unknown:"待核实", pending:"等待中",
    stopped:"已停止", planned:"待运行", skipped:"已跳过", completed:"已完成", cancelled:"已取消", partial:"部分完成"};
  const status = (receipt) => receipt?.state === "failed" && Number.isInteger(receipt.exit_code)
    ? "退出码 " + receipt.exit_code : resultNames[receipt?.state] || "待核实";
  const clock = value => value ? new Date(value * 1000).toLocaleTimeString("zh-CN", {hour12:false}) : "";
  function duration(item) {
    if (!item.started_at || !item.finished_at) return "";
    const ms = Math.max(0,Math.round((item.finished_at - item.started_at) * 1000));
    return ms < 1000 ? ms + " ms" : ms < 60000 ? (ms / 1000).toFixed(1) + " s" : Math.floor(ms / 60000) + " 分 " + Math.round(ms / 1000 % 60) + " 秒";
  }
  return Object.freeze({$, el, icon, label, button, options, check, input, setting, modal, picker, copy, loadPreference, save,
    privateText, status, clock, duration});
})();
