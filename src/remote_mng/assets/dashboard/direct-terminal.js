"use strict";

// Only acknowledged direct input advances the queue. Stored locators contain
// no terminal text, credentials or controller identity.
window.rmgDirectTerminal = function ({field, api, identifier, context, feedback, confirm, refresh, stateChanged}) {
  let terminal, fit, observer, sessionId, authority, sending, fitTimer, sendTimer, lastSize;
  let buffer = "", mode = "direct", focusPending = false;
  let temporaryMode = null, transcriptScroll = null;
  const viewChoices = new Map();
  const viewsKey = "rmg.terminal.views";
  const receipts = new Map();
  const discarded = new Map();
  const pendingWrites = new Set();
  const receiptsKey = "rmg.terminal.direct-receipts";
  const discardedKey = "rmg.terminal.unsent-bytes";
  try {
    for (const [id, view] of JSON.parse(sessionStorage.getItem(viewsKey) || "[]")) {
      if (typeof id === "string" && ["direct", "draft", "transcript"].includes(view)) viewChoices.set(id, view);
    }
  } catch { /* Use per-session view choices in memory. */ }
  try {
    const stored = JSON.parse(sessionStorage.getItem(receiptsKey) || "[]");
    for (const [id, rid] of stored) if (typeof id === "string" && typeof rid === "string") receipts.set(id, rid);
    for (const [id, bytes] of JSON.parse(sessionStorage.getItem(discardedKey) || "[]")) {
      if (typeof id === "string" && Number.isSafeInteger(bytes) && bytes > 0) discarded.set(id, bytes);
    }
  } catch { /* Keep locators in memory if tab storage is unavailable. */ }
  function save() {
    try {
      if (receipts.size) sessionStorage.setItem(receiptsKey, JSON.stringify([...receipts]));
      else sessionStorage.removeItem(receiptsKey);
      if (discarded.size) sessionStorage.setItem(discardedKey, JSON.stringify([...discarded]));
      else sessionStorage.removeItem(discardedKey);
    } catch { /* Readback remains available in this tab. */ }
  }
  const path = id => "sessions/" + encodeURIComponent(id);
  function control() {
    const status = context();
    return status.owns && mode === "direct" && Number.isFinite(status.lease) && !status.blocked ? status.lease : null;
  }
  function pending(id) { return receipts.has(id) || (id === sessionId && Boolean(buffer)); }
  function discardUnsent(rejected = "") {
    clearTimeout(sendTimer); sendTimer = null;
    const bytes = (rejected || buffer) ? new TextEncoder().encode(rejected + buffer).length : 0;
    if (bytes && sessionId) { discarded.set(sessionId, (discarded.get(sessionId) || 0) + bytes); save(); }
    buffer = "";
  }
  function render() {
    const ctx = context();
    if (temporaryMode === "direct" && !ctx.owns) temporaryMode = null;
    mode = temporaryMode || viewChoices.get(sessionId) || (!ctx.owns && ctx.shared ? "transcript" : "direct");
    const owner = control();
    if (authority !== owner) { discardUnsent(); lastSize = null; authority = owner; scheduleFit(); }
    const stream = field("session-transcript");
    if (mode !== "transcript" && !stream.hidden) {
      transcriptScroll = stream.scrollHeight - stream.scrollTop - stream.clientHeight < 40 ? null : stream.scrollTop;
    }
    const reveal = mode === "transcript" && stream.hidden;
    stream.hidden = mode !== "transcript";
    if (reveal) stream.scrollTop = transcriptScroll ?? stream.scrollHeight;
    field("session-transcript-mode").setAttribute("aria-pressed", String(mode === "transcript"));
    field("session-transcript-mode").disabled = mode !== "transcript" && pending(ctx.id);
    field("session-agent-commands").hidden = mode !== "direct";
    field("session-terminal").hidden = mode !== "direct";
    field("session-terminal-hint").hidden = mode !== "direct";
    field("session-draft-mode").setAttribute("aria-pressed", String(mode === "draft"));
    field("session-draft-mode").disabled = mode !== "draft" && pending(ctx.id);
    field("session-direct-mode").setAttribute("aria-pressed", String(mode === "direct"));
    field("session-direct-mode").textContent = ctx.owns ? "直接输入" : "终端画面";
    field("session-input-form").hidden = mode !== "draft";
    field("session-output").hidden = mode !== "draft";
    field("session-manual-size").hidden = mode !== "draft" || ctx.protocol !== "ssh";
    const uncertain = receipts.has(ctx.id) && sending?.id !== ctx.id;
    field("session-input-recovery").hidden = !uncertain;
    if (uncertain) field("session-direct-feedback").textContent = "上次直接输入的回执待核实。请求编号：" + receipts.get(ctx.id);
    field("session-direct-progress").hidden = uncertain || !pending(ctx.id);
    field("session-direct-loss").hidden = !discarded.has(ctx.id);
    if (discarded.has(ctx.id)) field("session-direct-loss-count").textContent = discarded.get(ctx.id) + " 字节输入未发送，已从暂存队列移除。";
    if (ctx.visible && ctx.id && mode === "direct" && !terminal) mount();
    if (terminal) {
      terminal.options.disableStdin = !ctx.visible || owner == null || uncertain;
      if (owner == null && (terminal.cols !== ctx.cols || terminal.rows !== ctx.rows)) scheduleFit();
      if (focusPending && mode === "direct" && ctx.visible) { focusPending = false; terminal.focus(); }
    }
  }
  function dimensions() {
    const ctx = context();
    const host = field("session-terminal");
    if (!terminal || !ctx.id) return;
    // Telnet only negotiates its size on connection. Observers cannot resize
    // a shared PTY under another controller's full-screen application.
    if (ctx.protocol !== "ssh" || control() == null) {
      const cols = ctx.cols, rows = ctx.rows;
      if (cols > 0 && rows > 0 && (cols !== terminal.cols || rows !== terminal.rows)) terminal.resize(cols, rows);
      return;
    }
    if (!ctx.visible || host.hidden || !host.clientWidth || pending(ctx.id)) return;
    const dim = fit.proposeDimensions();
    if (!dim || dim.cols < 2 || dim.rows < 1) return;
    const cols = Math.min(1000, dim.cols), rows = Math.min(1000, dim.rows);
    terminal.resize(cols, rows);
    const key = [ctx.id, ctx.lease, cols, rows].join("/");
    if (key === lastSize) return;
    lastSize = key;
    api(path(ctx.id) + "/resize", {cols, rows, expected_control_changed_at: ctx.lease}).catch(error => {
      if (lastSize === key && sessionId === ctx.id) { lastSize = null; feedback(error.message, true); }
    });
  }
  function scheduleFit() { clearTimeout(fitTimer); fitTimer = setTimeout(dimensions, 80); }
  function mount() {
    const host = field("session-terminal");
    const ctx = context();
    const style = window.getComputedStyle?.(host);
    const theme = {
      background: style?.getPropertyValue("--terminal-paper").trim() || "#f8f7f1",
      foreground: style?.getPropertyValue("--terminal-ink").trim() || "#25251e",
      cursor: "#5f4d00", cursorAccent: "#fffefa",
      selectionBackground: "#f0dc80", selectionInactiveBackground: "#e9e5d7",
      black: "#2c2b24", red: "#932f38", green: "#29673f", yellow: "#735a05",
      blue: "#295187", magenta: "#794975", cyan: "#206b69", white: "#e3dfd2",
      brightBlack: "#64635a", brightRed: "#ab373f", brightGreen: "#347847", brightYellow: "#876a0a",
      brightBlue: "#346096", brightMagenta: "#8f5889", brightCyan: "#277776", brightWhite: "#fffefa",
    };
    terminal = new window.Terminal({fontFamily: "Consolas, 'DejaVu Sans Mono', monospace", fontSize: 14,
      cols: ctx.cols, rows: ctx.rows,
      scrollback: 4000, cursorBlink: true, screenReaderMode: Boolean(field("session-screen-reader").checked), disableStdin: true, logLevel: "off",
      minimumContrastRatio: 4.5, linkHandler: {activate() {}, allowNonHttpProtocols: false}, theme});
    fit = new window.FitAddon.FitAddon(); terminal.loadAddon(fit);
    terminal.open(host);
    terminal.textarea.setAttribute("aria-label", "交互终端，Shift+Esc 移出焦点");
    terminal.onData(type);
    terminal.attachCustomKeyEventHandler(event => {
      if (event.key === "Escape" && event.shiftKey) {
        if (event.type === "keydown") field("session-draft-mode").focus();
        return false;
      }
      return !(event.key.toLowerCase() === "c" && (event.ctrlKey || event.metaKey) && terminal.hasSelection());
    });
    observer = new ResizeObserver(scheduleFit);
    observer.observe(host); scheduleFit();
  }
  function type(data) {
    const ctx = context();
    if (!ctx.visible || ctx.id !== sessionId || control() == null || authority !== ctx.lease ||
        (receipts.has(sessionId) && sending?.id !== sessionId)) return;
    if (buffer.length + data.length > 65536) { feedback("输入暂存已满，请等待已输入的内容发送完毕后再粘贴。", true); return; }
    const idle = !pending(ctx.id);
    buffer += data;
    if (idle) stateChanged();
    if (!sending && !sendTimer) sendTimer = setTimeout(drain, 12);
  }
  async function drain() {
    sendTimer = null;
    const ctx = context();
    if (!buffer || sending || receipts.has(ctx.id)) return;
    if (ctx.id !== sessionId || control() == null || authority !== ctx.lease) {
      discardUnsent(); stateChanged(); return;
    }
    let end = Math.min(2048, buffer.length);
    if (end < buffer.length && /[\uD800-\uDBFF]/.test(buffer[end - 1])) end--;
    const data = buffer.slice(0, end); buffer = buffer.slice(end);
    const frame = {id: ctx.id, lease: ctx.lease, rid: identifier()};
    sending = frame; receipts.set(frame.id, frame.rid); save();
    try {
      const result = await api(path(frame.id) + "/input", {request_id: frame.rid, data, expected_control_changed_at: frame.lease});
      if (result.id === frame.id && result.written === true && result.request_id === frame.rid && receipts.get(frame.id) === frame.rid) receipts.delete(frame.id);
    } catch (error) {
      if (error.details?.business_input === "not_sent" && receipts.get(frame.id) === frame.rid) {
        receipts.delete(frame.id);
        if (sessionId === frame.id) { discardUnsent(data); feedback(error.message, true); refresh(); }
      }
    } finally {
      if (sending === frame) sending = null;
      if (receipts.get(frame.id) === frame.rid && sessionId === frame.id) discardUnsent();
      save(); stateChanged();
      if (buffer && !sending && !receipts.has(sessionId)) drain();
      else if (!pending(sessionId)) scheduleFit();
    }
  }
  field("session-direct-query").addEventListener("click", async () => {
    const id = sessionId, rid = receipts.get(id);
    if (!rid) return;
    try {
      const result = await api(path(id) + "/inputs/" + encodeURIComponent(rid));
      if (result.id === id && result.request_id === rid && (result.written || result.outcome === "not_sent")) {
        if (receipts.get(id) === rid) receipts.delete(id);
        save(); stateChanged();
        if (sessionId === id) feedback(result.written ? "已核实，原输入已发送。" : "已核实，原输入未发送。");
      } else if (sessionId === id) feedback("原输入结果仍待核实。", true);
    } catch (error) { if (sessionId === id) feedback(error.message, true); }
  });
  field("session-direct-dismiss").addEventListener("click", async () => {
    const id = sessionId, rid = receipts.get(id);
    if (!rid || !await confirm("结束此次查询后可以继续输入。已发送的按键可能已在远端生效。", {acceptLabel: "结束此次查询"})) return;
    if (sessionId === id && receipts.get(id) === rid) { receipts.delete(id); save(); stateChanged(); }
  });
  function changeMode(value) {
    if (!sessionId || pending(sessionId)) return;
    temporaryMode = null;
    viewChoices.delete(sessionId); viewChoices.set(sessionId, value);
    if (viewChoices.size > 100) viewChoices.delete(viewChoices.keys().next().value);
    try { sessionStorage.setItem(viewsKey, JSON.stringify([...viewChoices])); } catch { /* In-memory choice remains. */ }
    focusPending = value === "direct"; stateChanged(); scheduleFit();
    if (value === "draft") field("session-input").focus();
    if (value === "transcript") field("session-transcript").focus();
  }
  field("session-transcript-mode").addEventListener("click", () => changeMode("transcript"));
  field("session-direct-mode").addEventListener("click", () => changeMode("direct"));
  field("session-draft-mode").addEventListener("click", () => changeMode("draft"));
  field("session-direct-ack").addEventListener("click", () => { discarded.delete(sessionId); save(); stateChanged(); });
  field("session-screen-reader").addEventListener("change", () => {
    if (terminal) terminal.options.screenReaderMode = field("session-screen-reader").checked;
  });
  function reset(id, draft = false) {
    discardUnsent(); sending = null; authority = null; lastSize = null; sessionId = id;
    observer?.disconnect(); terminal?.dispose();
    for (const finish of pendingWrites) finish();
    terminal = null; fit = null; temporaryMode = draft ? "draft" : null; mode = temporaryMode || "direct";
    transcriptScroll = null; field("session-transcript").hidden = true;
    focusPending = false;
  }
  return {render, reset, scheduleFit, discardUnsent, pending, mode: () => mode,
    takeControl() { temporaryMode = "direct"; focusPending = true; render(); scheduleFit(); },
    focus() {
      if (mode === "direct") { focusPending = true; render(); }
      else field(mode === "draft" ? "session-input" : "session-transcript").focus();
    },
    write(data, gap) {
      // Keep the emulator current while displaying the accessible transcript.
      if (!terminal && context().visible && sessionId) mount();
      if (terminal && control() == null) dimensions();
      if (gap && terminal) { terminal.reset(); terminal.writeln("\r\n[输出记录有缺口，后续屏幕可能不完整]"); }
      if (data && terminal) return new Promise(resolve => {
        const finish = () => { pendingWrites.delete(finish); resolve(); };
        pendingWrites.add(finish); terminal.write(data, finish);
      });
    }};
};
