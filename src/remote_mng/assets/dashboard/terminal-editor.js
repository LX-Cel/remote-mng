"use strict";

// The native emulator remains the default. This optional editor creates a
// framed command only on an already attested shell and a current human lease.
window.rmgTerminalEditor = function (ctx) {
  const {$, el, button, input, privateText:privateCommand, status, duration, clock} = window.rmgTerminalKit;
  const {current, direct, flash, api, call} = ctx;
  const panel = $("term-editor"), recovery = $("term-recovery"), drafts = new Map(), pending = new Map();
  const locators = "rmg.terminal.editor-receipts";
  const resumed = new Map();
  const validId = value => typeof value === "string" && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(value);
  try {
    for (const [id,rid] of JSON.parse(sessionStorage.getItem(locators) || "[]")) {
      if (validId(id) && validId(rid)) pending.set(id,rid);
    }
  } catch { /* Only store request locators. */ }
  function persist() {
    try {
      if (pending.size) sessionStorage.setItem(locators, JSON.stringify([...pending]));
      else sessionStorage.removeItem(locators);
    } catch { /* The receipt remains available until the tab is closed. */ }
  }
  let owner, inflight, read, rows = [], suggestion = "", pendingQuery, historyIndex = -1, warning = "", signature;
  let browse = null, completion = "";
  const code = el("div",null,"term-code");
  const paint = el("pre");
  paint.setAttribute("aria-hidden","true");
  const field = el("textarea");
  field.id = "term-command";
  field.maxLength = 8192;
  field.setAttribute("aria-label","命令草稿");
  field.setAttribute("aria-describedby","term-editor-note");
  field.autocomplete = "off";
  field.setAttribute("autocapitalize","off");
  field.setAttribute("autocorrect","off");
  field.spellcheck = false;
  field.placeholder = "输入命令，Enter 换行";
  field.rows = 1;
  field.wrap = "off";
  code.append(paint,field);
  const note = el("div",null,"small");
  note.id = "term-editor-note";
  note.setAttribute("role","status");
  const actions = el("div",null,"term-line");
  const submit = button("运行",event => submitCommand(event),"play",true,"primary");
  submit.id = "term-run";
  const paste = button("粘入终端",event => insert(event),"terminal",true);
  const enable = button("启用命令回执",() => $("prepare-shell").click(),"check",true);
  const claim = button("接管终端",() => {
    const after = $("session-claim-after");
    if (!after.hidden) after.click(); else $("session-claim").click();
  });
  const protect = button("转到敏感输入",() => protectedEntry(),"edit",true);
  const recent = button("历史命令",() => history(),"history");
  const dismiss = button("收起编辑器",() => close(),"close");
  actions.append(recent,note,protect,enable,claim,paste,submit,dismiss);
  const historyPanel = el("div",null,"term-history"), filter = input("搜索本会话的成功命令","search");
  const matches = el("div",null,"term-results");
  filter.placeholder = "搜索本会话的成功命令";
  historyPanel.hidden = true;
  historyPanel.append(filter,matches);
  panel.append(historyPanel,code,actions);
  function destructive(text) {
    return /(?:^|[;&|(\n]\s*|\s)(?:sudo\s+)?(?:rm|reboot|halt|poweroff|shutdown|mkfs(?:\.\w+)?|dd|flash_erase|erase|reset|format|mtd|sysupgrade)(?:\s|$)|>\s*\/dev\/(?!null\b)/i.test(text);
  }
  function render() {
    const {record,id,owns,busy} = current();
    renderRecovery();
    if (panel.hidden || id !== owner) return;
    const ready = record?.shell?.state === "ready" && !record?.shell?.active_operation;
    const active = record?.state === "open", waiting = Boolean(active && (busy || pending.has(id)));
    const text = field.value;
    const secret = privateCommand(text);
    const large = new TextEncoder().encode(text).length > 1024;
    const blocked = active && ["busy","checking"].includes(record?.shell?.state);
    const valid = Boolean(text.trim() && !large && !secret && !blocked && !waiting);
    const access = $("session-claim-after").hidden ? $("session-claim") : $("session-claim-after");
    claim.hidden = !active || owns;
    claim.disabled = waiting || access.disabled;
    claim.textContent = access.textContent;
    enable.hidden = !active || !owns || ready || blocked || secret || !!record.command || !!Object.keys(record.profile || {}).length;
    enable.disabled = waiting || $("prepare-shell").disabled;
    protect.hidden = !active || !owns || !secret;
    protect.disabled = waiting;
    paste.hidden = !active || !owns || ready || secret || /[\n\r]/.test(text);
    paste.disabled = !valid;
    submit.hidden = !active || !owns || !ready || secret;
    submit.disabled = !valid || inflight === id;
    field.readOnly = inflight === id;
    const message = !active ? "连接已关闭" : secret ? "可能包含凭据，不保存到历史。" :
      large ? "命令超过 1024 字节，请改用脚本。" :
      waiting ? "正在核对原输入…" : blocked ? "等待当前命令结束" :
      !owns ? "仅本地编辑，接管后可输入。" :
      warning || (destructive(text) ? "此命令可能修改设备或文件。" :
        suggestion ? "Tab 补全" : !text && completion ? completion : ready ? "Ctrl + Enter 运行" : paste.hidden ? "多行命令需要已确认的 Shell。" : "粘入后由你回车。");
    if (note.textContent !== message) note.textContent = message;
    note.classList.toggle("term-warning",secret || large || Boolean(warning || destructive(text)));
  }
  function highlight() {
    const text = field.value;
    suggestion = "";
    if (text.trim() && !privateCommand(text) && !text.includes("\n") && field.selectionEnd === text.length &&
        field.selectionStart === text.length && !destructive(text)) {
      const match = rows.find(item => item.command.startsWith(text) && item.command.length > text.length &&
        !item.command.includes("\n") && !destructive(item.command));
      suggestion = match?.command.slice(text.length) || "";
    }
    const tokens = /(?:^|[\n;&|]\s*)[a-zA-Z0-9_./-]+|'[^'\n]*'|"(?:\\.|[^"\\\n])*"|#[^\n]*|\$(?:\{[^}]+\}|[\w?]+)|(?:^|\s)--?[a-zA-Z][\w-]*|[&|;<>]+|[()[\]{}]/gu;
    const chunk = document.createDocumentFragment();
    let last = 0;
    const stack = [];
    for (const match of text.matchAll(tokens)) {
      const value = match[0];
      if (match.index > last) chunk.append(text.slice(last,match.index));
      const span = el("span",value);
      const trimmed = value.trim();
      let token = /^['"]/.test(trimmed) ? "string" : trimmed.startsWith("$") ? "variable" :
        trimmed.startsWith("#") ? "comment" : trimmed.startsWith("-") ? "option" : "op";
      if ("([{".includes(value)) { stack.push({value,span}); token = "pair"; }
      if (")]}".includes(value)) {
        const opened = stack.at(-1);
        const ok = opened && "([{".indexOf(opened.value) === ")]}".indexOf(value);
        if (ok) stack.pop();
        token = ok ? "pair" : "unmatched";
      }
      span.dataset.syntax = token;
      chunk.append(span);
      last = match.index + value.length;
    }
    for (const item of stack) item.span.dataset.syntax = "unmatched";
    chunk.append(text.slice(last));
    if (suggestion) chunk.append(el("span",suggestion,"term-ghost"));
    chunk.append("\n");
    paint.replaceChildren(chunk);
    field.rows = Math.min(6,Math.max(1,text.split("\n").length));
    syncScroll();
    render();
  }
  function syncScroll() {
    paint.scrollTop = field.scrollTop;
    paint.scrollLeft = field.scrollLeft;
  }
  function remember() {
    if (!owner) return;
    if (field.value && !privateCommand(field.value)) {
      drafts.delete(owner);
      drafts.set(owner,{text:field.value,from:field.selectionStart,to:field.selectionEnd,warning});
      if (drafts.size > 48) drafts.delete(drafts.keys().next().value);
    } else drafts.delete(owner);
  }
  function close(focus = true) {
    read?.abort();
    remember();
    field.value = ""; paint.replaceChildren(); rows = [];
    warning = ""; suggestion = ""; completion = ""; browse = null;
    matches.replaceChildren(); filter.value = "";
    historyPanel.hidden = true;
    panel.hidden = true;
    $("term-compose").setAttribute("aria-expanded","false");
    owner = null;
    if (focus) { ctx.render(); direct.focus(); }
  }
  function insertText(text) {
    field.focus();
    // Preserve the native editor's undo stack when inserting suggestions.
    if (!document.execCommand?.("insertText",false,text)) {
      field.setRangeText(text,field.selectionStart,field.selectionEnd,"end");
    }
    highlight();
  }
  function open(value, reason = "") {
    const {record,id} = current();
    if (!id || !record || record.state !== "open") { flash("请先选择已连接的终端。",true); return; }
    if (inflight === id) { flash("正在执行，请先核对这条命令的结果。"); return; }
    if (panel.hidden || owner !== id) {
      if (owner) close(false);
      owner = id;
      const draft = drafts.get(id);
      drafts.delete(id);
      field.value = draft?.text || "";
      warning = draft?.warning || "";
      field.setSelectionRange(draft?.from ?? field.value.length,draft?.to ?? field.value.length);
      panel.hidden = false;
      $("term-compose").setAttribute("aria-expanded","true");
      window.rmgMotion?.reveal(panel,"surface");
      void loadHistory(id);
    }
    historyPanel.hidden = true;
    ctx.closeFinder();
    field.focus({preventScroll:true});
    if (typeof value === "string") {
      browse = null;
      // Replace an existing draft as one undoable edit. Appending to a
      // partial command could silently change what the operator runs.
      const replaced = Boolean(field.value && field.value !== value);
      field.select();
      insertText(value);
      warning = replaced ? "已替换草稿，可撤销恢复。" : reason;
    }
    highlight();
    ctx.render();
  }
  function drawHistory() {
    const query = filter.value.trim().toLowerCase();
    historyIndex = -1;
    const list = rows.filter(row => row.command.toLowerCase().includes(query));
    matches.replaceChildren(...list.map(row => {
      const item = button(row.command,() => {
        historyPanel.hidden = true;
        field.select();
        insertText(row.command);
      });
      item.append(el("small",clock(row.started_at)));
      return item;
    }));
    if (!list.length) matches.append(el("p",read ? "正在读取…" : "暂无匹配的成功命令","small"));
  }
  async function loadHistory(id) {
    read?.abort();
    const run = read = new AbortController();
    try {
      const page = await call("blocks",{session_id:id,limit:64},run.signal);
      if (owner !== id || run !== read || run.signal.aborted) return;
      const used = new Set();
      rows = page.blocks.filter(row => {
        if (row.hidden || row.state !== "succeeded" || row.command_truncated || !row.command || used.has(row.command) ||
            privateCommand(row.command)) return false;
        used.add(row.command);
        return true;
      });
      highlight();
    } catch (error) {
      if (owner === id && !run.signal.aborted && !historyPanel.hidden) flash(ctx.errorText(error),true);
    } finally {
      if (run === read) { read = null; if (!historyPanel.hidden) drawHistory(); }
    }
  }
  function history() {
    if (panel.hidden) open();
    if (panel.hidden) return;
    historyPanel.hidden = !historyPanel.hidden;
    if (historyPanel.hidden) { field.focus(); return; }
    filter.value = ""; drawHistory(); filter.focus();
  }
  filter.addEventListener("input",drawHistory);
  filter.addEventListener("keydown",event => {
    if (event.isComposing) return;
    if (event.key === "Escape") { event.preventDefault(); history(); return; }
    const list = matches.querySelectorAll("button");
    if (!list.length) return;
    if (event.key === "Enter") { event.preventDefault(); list[Math.max(0,historyIndex)].click(); }
    if (!["ArrowUp","ArrowDown"].includes(event.key)) return;
    event.preventDefault();
    list[historyIndex]?.classList.remove("is-current");
    historyIndex = historyIndex < 0 ? (event.key === "ArrowDown" ? 0 : list.length - 1) :
      (historyIndex + (event.key === "ArrowDown" ? 1 : -1) + list.length) % list.length;
    list[historyIndex].classList.add("is-current");
    list[historyIndex].scrollIntoView({block:"nearest"});
  });
  field.addEventListener("scroll",syncScroll);
  field.addEventListener("input",() => { warning = ""; completion = ""; browse = null; highlight(); });
  field.addEventListener("select",highlight);
  field.addEventListener("keydown",event => {
    if (event.isComposing || event.keyCode === 229) return;
    if (event.key === "Escape") { event.preventDefault(); close(); }
    else if ((event.key === "ArrowUp" || event.key === "ArrowDown") && !field.readOnly &&
        !(event.ctrlKey || event.metaKey || event.altKey || event.shiftKey || field.value.includes("\n")) &&
        field.selectionStart === field.selectionEnd && !privateCommand(field.value)) {
      if (!browse && (event.key === "ArrowDown" || !rows.length)) return;
      const saved = browse || {text:field.value,at:field.selectionStart,commands:rows
        .filter(row => !row.command.includes("\n")).map(row => row.command),index:-1};
      if (!saved.commands.length) return;
      event.preventDefault();
      saved.index = Math.max(-1,Math.min(saved.commands.length-1,saved.index + (event.key === "ArrowUp" ? 1 : -1)));
      field.value = saved.index === -1 ? saved.text : saved.commands[saved.index];
      if (saved.index === -1) field.setSelectionRange(saved.at,saved.at);
      browse = saved.index === -1 ? null : saved;
      completion = ""; warning = "";
      highlight();
    } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "r") {
      event.preventDefault(); history();
    } else if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
      event.preventDefault();
      if (!event.repeat && !submit.hidden && !submit.disabled) submitCommand(event);
    } else if (event.key === "Tab" && suggestion && field.selectionStart === field.value.length && !event.shiftKey) {
      event.preventDefault(); insertText(suggestion);
    }
  });

  function protectedEntry() {
    const {id,owns} = current();
    if (!owns || id !== owner || $("session-input").value) {
      flash("请先处理会话信息里的输入草稿。",true);
      return;
    }
    $("session-input").value = field.value;
    $("session-sensitive").checked = true;
    field.value = "";
    close(false);
    $("session-options-open").click();
    direct.showDraft();
    $("session-input").focus();
  }
  function reviewPaste(event,text) {
    if (!text || !/[\r\n]/.test(text) && !privateCommand(text) && !destructive(text)) return false;
    const state = current();
    if (!event.isTrusted || !state.visible || !state.id) return true;
    if (state.busy || pending.has(state.id)) {
      flash("终端正在处理上次输入，未粘贴。",true);
      return true;
    }
    if (/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/.test(text)) {
      flash("粘贴内容含终端控制字符，已拦截。",true);
      return true;
    }
    const value = text.replace(/\r\n?/g,"\n").replace(/\n+$/,"");
    if (!value || privateCommand(value)) {
      flash("粘贴含空行或疑似凭据，未发送。请在会话信息中使用敏感输入。",true);
      return true;
    }
    if (value.length > 8192) { flash("内容过长，请作为脚本上传。",true); return true; }
    if (field.value || drafts.get(state.id)?.text) {
      flash("已有命令草稿，请在编辑器中粘贴。",true);
      open();
      return true;
    }
    open(value,destructive(value) ? "此命令可能修改设备或文件，请核对。" : "已拦截自动回车，请核对后运行。");
    return true;
  }
  function insert(event) {
    const text = field.value, state = current();
    if (owner !== state.id || !state.owns || paste.disabled || paste.hidden || /[\r\n]/.test(text) || privateCommand(text)) return;
    if (!direct.inject(event,text,true)) { flash("未发送，请检查当前控制权。",true); return; }
    field.value = ""; close();
  }
  function result(id,rid,receipt) {
    if (pending.get(id) !== rid) return;
    if (receipt.state === "succeeded" || receipt.state === "failed") {
      pending.delete(id);
      resumed.delete(id);
      persist();
      if (id === current().id) {
        const label = [status(receipt),duration(receipt)].filter(Boolean).join(" · ");
        if (owner === id && !panel.hidden && !field.value) {
          completion = label + " · ↑ 历史命令";
          void loadHistory(id);
        } else if (receipt.state === "failed") flash(label,true);
        ctx.inspector?.refreshBlocks();
      }
    }
    signature = "";
    ctx.render();
  }
  async function query(id,rid,silent = false) {
    if (inflight === id || pendingQuery || pending.get(id) !== rid) return;
    resumed.set(id,rid);
    pendingQuery = id; renderRecovery();
    try {
      const value = await api("sessions/" + encodeURIComponent(id) + "/commands/" + encodeURIComponent(rid));
      if (pending.get(id) !== rid) return;
      result(id,rid,value);
      if (!silent && pending.has(id) && current().id === id) flash(value.state === "running" || value.tracking ?
        "原命令仍在执行。" : "尚未确认退出状态，请查看原始输出。");
    } catch (error) {
      if (!silent && current().id === id) flash("未能核实原命令。" + ctx.errorText(error),true);
    } finally { pendingQuery = null; renderRecovery(); }
  }
  async function finish(id,rid) {
    if (pending.get(id) !== rid || inflight === id) return;
    const yes = await ctx.confirm("远端可能已执行该命令。停止查询将解除本地输入保护，不会停止远端命令或自动重发。",
      {title:"停止追踪这条命令？",acceptLabel:"停止查询",cancelLabel:"继续查询"});
    if (yes && current().id === id && pending.get(id) === rid) {
      pending.delete(id); resumed.delete(id); persist(); ctx.render();
    }
  }
  function renderRecovery() {
    const {id,record} = current(), rid = pending.get(id);
    const running = inflight === id && Boolean(id);
    const key = [id,rid,running,pendingQuery,record?.shell?.state].join("|");
    if (signature === key) return;
    signature = key;
    recovery.hidden = !rid;
    recovery.replaceChildren();
    if (!rid) return;
    const message = el("span",running ? "正在执行…" : "结果待核实 · " + rid.slice(-8));
    message.title = "原请求 " + rid;
    recovery.append(message);
    if (!running) {
      const lookup = button(pendingQuery === id ? "正在查询…" : "查询原命令", () => query(id,rid));
      lookup.disabled = pendingQuery === id;
      recovery.append(lookup,button("停止查询",() => finish(id,rid)));
    }
    if (record?.shell?.state === "busy" && current().owns) {
      recovery.append(button("中断", () => $("session-interrupt").click()));
    }
  }
  async function submitCommand(event) {
    const {id,record,owns,busy,visible} = current(), command = field.value;
    if (!event.isTrusted || !visible || !id || id !== owner || !owns || !record || busy || pending.has(id) ||
        submit.hidden || submit.disabled || panel.hidden || privateCommand(command)) return;
    const lease = record.control_changed_at;
    const unchanged = () => {
      const next = current();
      return id === owner && next.id === id && next.visible && next.owns && !next.busy &&
        !pending.has(id) && next.record?.control_changed_at === lease && next.record.input_generation === record.input_generation &&
        next.record.shell?.state === "ready" && field.value === command;
    };
    if (destructive(command) && !await ctx.confirm("将在 " + (record.target_display_name || record.target) + " 执行可能修改设备或删除文件的命令。操作可能无法撤销。",
      {title:"执行这条命令？",acceptLabel:"在设备上执行",cancelLabel:"返回核对"})) return;
    if (!unchanged()) { flash("会话已变化，未发送命令。",true); return; }
    const rid = ctx.identifier();
    pending.set(id,rid); persist();
    inflight = id; ctx.render();
    const done = receipt => {
      drafts.delete(id);
      if (current().id === id && owner === id && field.value === command) {
        const restore = panel.contains(document.activeElement);
        field.value = "";
        completion = ""; warning = ""; browse = null;
        const settled = receipt && ["succeeded","failed"].includes(receipt.state);
        if (settled) {
          // Keep an explicitly opened editor ready for the next command.
          highlight();
          if (restore && current().visible && !document.querySelector("dialog[open]")) field.focus({preventScroll:true});
        } else {
          close(false);
          if (restore && current().visible && !document.querySelector("dialog[open]")) direct.focus();
        }
      }
    };
    let check = false;
    try {
      const value = await api("sessions/" + encodeURIComponent(id) + "/exec", {
        command,request_id:rid,expected_control_changed_at:lease
      });
      done(value);
      result(id,rid,value);
    } catch (error) {
      if (error.details?.business_input === "not_sent" ||
          ["invalid_command","control_changed","control_expired","control_required","shell_not_ready"].includes(error.code)) {
        pending.delete(id); persist();
        if (current().id === id) flash(ctx.errorText(error),true);
      } else {
        // The request might have been accepted. Lose the editable copy and
        // query the existing ID only, including after a browser reload.
        done();
        check = true;
      }
    } finally {
      inflight = null;
      if (check) void query(id,rid,true);
      if (current().id === id) { ctx.render(); ctx.refresh(); }
    }
  }
  function observe(record,events) {
    const id = record.id, request = pending.get(id);
    if (!request || inflight === id) return;
    if (resumed.get(id) !== request || events.some(row => row.request_id === request && row.command_receipt)) {
      void query(id,request,true);
    }
  }
  // Unsent text exists only in this tab. A pending receipt survives reload
  // independently, so it must never block a refresh to recover the result.
  function hasDraft() {
    return Boolean(owner && inflight !== owner && field.value) ||
      [...drafts.keys()].some(id => id !== inflight);
  }
  window.addEventListener("beforeunload",event => {
    if (hasDraft() && !ctx.dashboard.isLocking?.()) { event.preventDefault(); event.returnValue = ""; }
  });
  return {open, history, reviewPaste, render, observe, close,
    toggle:() => panel.hidden ? open() : close(), isOpen:() => !panel.hidden,
    pending:id => pending.has(id), sending:id => Boolean(id && inflight === id),
    unfinished:() => Boolean(hasDraft() || pending.size), changing:() => close(false),
    reset:() => { close(false); drafts.clear(); }};
};
