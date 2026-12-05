"use strict";

const rmgTerminalTheme = Object.freeze({
  background: "#101a29", foreground: "#e7edf5",
  cursor: "#e7edf5", cursorAccent: "#101a29", selectionBackground: "#334e74",
  black: "#202c3d", red: "#f58a90", green: "#80cc95", yellow: "#e9c774",
  blue: "#8ab4f7", magenta: "#c4a7e7", cyan: "#75c9d0", white: "#dce5f2",
  brightBlack: "#91a1b8", brightRed: "#ffadb1", brightGreen: "#a9e9b6", brightYellow: "#fbe09b",
  brightBlue: "#afcdff", brightMagenta: "#e0c9ff", brightCyan: "#a7e7eb", brightWhite: "#f7faff",
});
const terminalFontSize = 14;

// Only acknowledged direct input advances the queue. Stored locators contain
// no terminal text, credentials or controller identity.
window.rmgDirectTerminal = function ({field, api, identifier, context, feedback, confirm, refresh, stateChanged}) {
  let terminal, fit, observer, sessionId, authority, sending, sendTimer;
  let fitFrame, resizeTimer, nextSize, acknowledgedSize, viewerResizeTimer;
  const replayLimit = 512 * 1024, pageLimit = 2048;
  const geometryGuard = globalThis.RmgTerminalText?.createGeometryGuard?.();
  let replayPages = [], replayChars = 0, nativeOnly = false, viewerFitted = false, remoteGrid;
  const resizesInFlight = new Map();
  let querying;
  let buffer = "", mode = "direct", focusPending = false;
  let temporaryMode = null, highlightedMarker, highlightedRow;
  const commandMarkers = new Map();
  let terminalWrites = Promise.resolve();
  const viewChoices = new Map();
  const viewsKey = "rmg.terminal.views";
  const receipts = new Map();
  const discarded = new Map();
  const pendingWrites = new Set();
  const receiptsKey = "rmg.terminal.direct-receipts";
  const discardedKey = "rmg.terminal.unsent-bytes";
  try {
    for (const [id, view] of JSON.parse(sessionStorage.getItem(viewsKey) || "[]")) {
      if (typeof id === "string" && ["direct", "draft"].includes(view)) viewChoices.set(id, view);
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
  function control(status = context()) {
    return status.owns && Number.isFinite(status.lease) && !status.blocked ? status.lease : null;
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
    const chosenMode = temporaryMode || viewChoices.get(sessionId) || "direct";
    const infoOpen = field("session-options").open;
    mode = infoOpen ? chosenMode : "direct";
    const owner = control();
    if (authority !== owner) { discardUnsent(); resetSizing(); authority = owner; scheduleFit(); }
    field("session-draft-mode").setAttribute("aria-pressed", String(mode === "draft"));
    field("session-draft-mode").disabled = Boolean(pending(ctx.id));
    field("session-draft-mode").textContent = ctx.owns ? "命令草稿" : "文本记录";
    field("session-direct-mode").setAttribute("aria-pressed", String(mode === "direct"));
    field("session-direct-mode").disabled = Boolean(pending(ctx.id));
    field("session-input-form").hidden = mode !== "draft" || !(ctx.owns || ctx.draftPending);
    field("session-output").hidden = mode !== "draft";
    field("session-activity-panel").hidden = mode !== "direct";
    field("session-manual-size").hidden = mode !== "draft" || ctx.protocol !== "ssh";
    const uncertain = receipts.has(ctx.id) && sending?.id !== ctx.id;
    field("session-input-recovery").hidden = !uncertain;
    if (uncertain) field("session-direct-feedback").textContent = "上次直接输入的回执待核实。请求编号：" + receipts.get(ctx.id);
    field("session-direct-query").disabled = field("session-direct-dismiss").disabled = querying?.id === ctx.id;
    field("session-direct-query").textContent = querying?.id === ctx.id ? "正在查询…" : "查询原输入";
    field("session-direct-loss").hidden = !discarded.has(ctx.id);
    if (discarded.has(ctx.id)) field("session-direct-loss-count").textContent = discarded.get(ctx.id) + " 字节输入未发送，已从暂存队列移除。";
    if (ctx.visible && ctx.id && !terminal) mount();
    if (terminal) {
      terminal.options.disableStdin = !ctx.visible || owner == null || uncertain;
      if (owner == null && (terminal.cols !== ctx.cols || terminal.rows !== ctx.rows)) scheduleFit();
      if (focusPending && ctx.visible) {
        focusPending = false;
        if (!infoOpen) terminal.focus();
      }
    }
    renderFollow();
  }
  function resetSizing() {
    if (fitFrame != null) window.cancelAnimationFrame(fitFrame);
    clearTimeout(resizeTimer);
    fitFrame = resizeTimer = nextSize = acknowledgedSize = null;
  }
  const ownsSize = (size, ctx = context()) => ctx.id === size.id && control(ctx) === size.lease;
  async function syncSize() {
    resizeTimer = null;
    const size = nextSize, ctx = context();
    if (!size || resizesInFlight.has(size.leaseKey) || pending(ctx.id) || !ctx.visible || !ownsSize(size, ctx)) return;
    resizesInFlight.set(size.leaseKey, size);
    nextSize = null;
    try {
      await api(path(size.id) + "/resize", {cols: size.cols, rows: size.rows, expected_control_changed_at: size.lease});
      if (ownsSize(size)) acknowledgedSize = size.key;
    } catch (error) {
      const current = context();
      if (ownsSize(size, current)) {
        acknowledgedSize = null;
        if (current.visible) feedback(error.message, true);
      }
    } finally {
      resizesInFlight.delete(size.leaseKey);
      if (nextSize?.leaseKey === size.leaseKey && resizeTimer == null) syncSize();
    }
  }
  function fitDimensions() {
    const host = field("session-terminal");
    const dim = !host.hidden && host.clientWidth && fit.proposeDimensions();
    if (!dim || dim.cols < 2 || dim.rows < 1) return null;
    return {cols: Math.min(1000, dim.cols), rows: Math.min(1000, dim.rows)};
  }
  function fitFixedFont(instance, host) {
    // A fixed VT screen can grow locally without changing any cell address.
    const screenWidth = instance.element?.querySelector(".xterm-screen")?.getBoundingClientRect().width;
    if (!screenWidth || !host.clientWidth) return;
    const style = window.getComputedStyle(host);
    const width = host.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    const current = instance.options.fontSize;
    const fitted = Math.floor(4 * current * width / screenWidth) / 4;
    instance.options.fontSize = Math.max(terminalFontSize, Math.min(40, fitted));
  }
  function dimensions() {
    const ctx = context(), instance = terminal;
    if (!instance || !ctx.id || !ctx.visible) return;
    if (ctx.protocol !== "ssh" || control(ctx) == null) {
      queueTerminalWork(instance, () => reconcileViewer(instance, context()));
      return;
    }
    field("session-terminal").dataset.grid = "fit";
    instance.options.fontSize = terminalFontSize;
    const dim = fitDimensions();
    if (!dim) return;
    const {cols, rows} = dim;
    if (instance.cols !== cols || instance.rows !== rows) instance.resize(cols, rows);
    const key = [ctx.id, ctx.lease, cols, rows].join("/");
    const leaseKey = JSON.stringify([ctx.id, ctx.lease]);
    if (key !== nextSize?.key) {
      clearTimeout(resizeTimer); resizeTimer = null;
      const inFlight = resizesInFlight.get(leaseKey);
      nextSize = key === (inFlight?.key || acknowledgedSize) ? null : {key, leaseKey, id: ctx.id, lease: ctx.lease, cols, rows};
    }
    // Lay out the local emulator on the next frame. Send only the settled
    // dimensions and finish one lease-bound remote resize before sending another.
    if (nextSize && resizeTimer == null && !pending(ctx.id)) resizeTimer = setTimeout(syncSize, 80);
  }
  function scheduleFit() {
    if (!terminal || fitFrame != null) return;
    fitFrame = window.requestAnimationFrame(() => { fitFrame = null; dimensions(); });
  }
  function scheduleViewerResize() {
    if (control() != null) { scheduleFit(); return; }
    clearTimeout(viewerResizeTimer);
    viewerResizeTimer = setTimeout(scheduleFit, 100);
  }
  function renderFollow(nextScroll) {
    const active = terminal?.buffer.active;
    const detached = active?.type === "normal" && (nextScroll ?? active.viewportY) < active.baseY;
    field("session-follow-output").hidden = !detached;
  }
  function selectionAnchor(instance) {
    const active = instance.buffer.active;
    if (active.type !== "normal" || active.viewportY !== active.baseY || !instance.hasSelection()) return null;
    // An xterm marker follows the top row even when scrollback trims old rows.
    return instance.registerMarker(active.viewportY - active.baseY - active.cursorY);
  }
  function restoreSelectionView(instance, anchor) {
    if (!anchor || anchor.isDisposed || instance !== terminal || !instance.hasSelection()) return;
    const active = instance.buffer.active;
    // A manual scroll up during the write has already moved the view.
    if (active.type === "normal" && active.viewportY === active.baseY && anchor.line < active.baseY) {
      instance.scrollToLine(anchor.line);
    }
  }
  function mount() {
    const host = field("session-terminal");
    const ctx = context();
    terminal = new window.Terminal({fontFamily: "Consolas, 'DejaVu Sans Mono', monospace", fontSize: terminalFontSize,
      cols: ctx.cols, rows: ctx.rows,
      scrollback: 4000, cursorBlink: true, screenReaderMode: Boolean(field("session-screen-reader").checked), disableStdin: true, logLevel: "off",
      linkHandler: {activate() {}, allowNonHttpProtocols: false}, theme: rmgTerminalTheme});
    fit = new window.FitAddon.FitAddon(); terminal.loadAddon(fit);
    terminal.open(field("session-terminal-grid"));
    terminal.textarea.setAttribute("aria-label", "交互终端，Shift+Esc 移出焦点");
    terminal.onData(type);
    terminal.onScroll(renderFollow);
    terminal.onRender(() => renderCommandLocation());
    terminal.attachCustomKeyEventHandler(event => {
      if (event.key === "Escape" && event.shiftKey) {
        if (event.type === "keydown") field("session-title").focus({preventScroll: true});
        return false;
      }
      return !(event.key.toLowerCase() === "c" && (event.ctrlKey || event.metaKey) && terminal.hasSelection());
    });
    observer = new ResizeObserver(scheduleViewerResize);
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
    if (!rid || querying?.id === id) return;
    const query = querying = {id, rid};
    stateChanged();
    try {
      const result = await api(path(id) + "/inputs/" + encodeURIComponent(rid));
      if (result.id === id && result.request_id === rid && (result.written || result.outcome === "not_sent")) {
        if (receipts.get(id) === rid) receipts.delete(id);
        save(); stateChanged();
        if (sessionId === id) feedback(result.written ? "已核实，原输入已发送。" : "已核实，原输入未发送。");
      } else if (sessionId === id) feedback("原输入结果仍待核实。", true);
    } catch (error) { if (sessionId === id) feedback(error.message, true); }
    finally { if (querying === query) { querying = null; stateChanged(); } }
  });
  field("session-direct-dismiss").addEventListener("click", async () => {
    const id = sessionId, rid = receipts.get(id);
    if (!rid || !await confirm("结束此次查询后可以继续输入。已发送的按键可能已在远端生效。", {acceptLabel: "结束此次查询"})) return;
    if (sessionId === id && receipts.get(id) === rid) { receipts.delete(id); save(); stateChanged(); }
  });
  function focus() {
    focusPending = true;
    render();
  }
  function changeMode(value) {
    if (!sessionId || pending(sessionId)) return;
    temporaryMode = null;
    viewChoices.delete(sessionId); viewChoices.set(sessionId, value);
    if (viewChoices.size > 100) viewChoices.delete(viewChoices.keys().next().value);
    try { sessionStorage.setItem(viewsKey, JSON.stringify([...viewChoices])); } catch { /* In-memory choice remains. */ }
    stateChanged();
    if (value === "draft") field(context().owns ? "session-input" : "session-output").focus();
  }
  field("session-direct-mode").addEventListener("click", () => changeMode("direct"));
  field("session-draft-mode").addEventListener("click", () => changeMode("draft"));
  field("session-options").addEventListener("close", render);
  field("session-follow-output").addEventListener("click", () => {
    if (!terminal) return;
    clearCommandLocation();
    terminal.clearSelection();
    terminal.scrollToBottom();
    renderFollow();
    field("session-find-button").focus({preventScroll: true});
  });
  field("session-direct-ack").addEventListener("click", () => { discarded.delete(sessionId); save(); stateChanged(); });
  field("session-screen-reader").addEventListener("change", () => {
    if (terminal) terminal.options.screenReaderMode = field("session-screen-reader").checked;
  });
  function renderCommandLocation() {
    const active = terminal?.buffer.active;
    const marker = highlightedMarker;
    const row = marker && !marker.isDisposed && active?.type === "normal"
      ? terminal.element.querySelector(".xterm-rows")?.children[marker.line - active.viewportY]
      : null;
    if (row !== highlightedRow) {
      highlightedRow?.classList.remove("rmg-command-target");
      highlightedRow = row;
    }
    highlightedRow?.classList.add("rmg-command-target");
  }
  function clearCommandLocation() {
    highlightedMarker = null;
    renderCommandLocation();
  }
  function clearCommandMarkers() {
    clearCommandLocation();
    for (const marker of commandMarkers.values()) marker.dispose();
    commandMarkers.clear();
  }
  function rememberCommand(instance, id) {
    if (commandMarkers.has(id)) return;
    const marker = instance.registerMarker(0);
    if (!marker) return;
    commandMarkers.set(id, marker);
    marker.onDispose(() => {
      commandMarkers.delete(id);
      if (highlightedMarker === marker) clearCommandLocation();
    });
  }
  function locateCommand(id) {
    const marker = commandMarkers.get(id);
    if (!marker || marker.isDisposed || terminal?.buffer.active.type !== "normal") return false;
    clearCommandLocation();
    highlightedMarker = marker;
    const before = terminal.buffer.active.viewportY;
    terminal.scrollToLine(marker.line);
    renderFollow();
    if (terminal.buffer.active.viewportY === before) renderCommandLocation();
    return true;
  }
  function writeChunk(instance, data) {
    const anchor = selectionAnchor(instance);
    return new Promise(resolve => {
      const finish = () => {
        pendingWrites.delete(finish);
        restoreSelectionView(instance, anchor);
        if (anchor && !anchor.isDisposed) anchor.dispose();
        renderFollow(); resolve();
      };
      pendingWrites.add(finish); instance.write(data, finish);
    });
  }
  function reset(id, draft = false) {
    discardUnsent(); resetSizing(); sending = null; authority = null; sessionId = id;
    observer?.disconnect(); clearTimeout(viewerResizeTimer);
    clearCommandMarkers();
    geometryGuard?.reset();
    replayPages = []; replayChars = 0; nativeOnly = viewerFitted = false; remoteGrid = null;
    const instance = terminal;
    terminal = null; fit = null; terminalWrites = Promise.resolve();
    instance?.dispose();
    for (const finish of pendingWrites) finish();
    temporaryMode = draft ? "draft" : null; mode = temporaryMode || "direct";
    focusPending = false; renderFollow();
  }
  function queueTerminalWork(instance, operation) {
    const written = terminalWrites.then(() => terminal === instance && operation());
    terminalWrites = written.catch(() => {});
    return written;
  }
  async function paintOutput(instance, data, anchors) {
    let from = 0;
    for (const {id, index} of anchors) {
      if (index < from || index >= data.length) continue;
      if (index > from) await writeChunk(instance, data.slice(from, index));
      if (terminal !== instance) return;
      rememberCommand(instance, id);
      from = index;
    }
    if (from < data.length) await writeChunk(instance, data.slice(from));
    else renderFollow();
  }
  function bookmark(instance) {
    const active = instance.buffer.active;
    if (active.type !== "normal" || active.viewportY === active.baseY) return null;
    let nearest = null;
    for (const [id, marker] of commandMarkers) {
      const distance = active.viewportY - marker.line;
      if (!marker.isDisposed && distance >= 0 && (!nearest || distance < nearest.distance)) nearest = {id, distance};
    }
    return {nearest, fromBottom: active.baseY - active.viewportY};
  }
  async function rebuildViewer(instance, cols, rows) {
    const view = bookmark(instance);
    const pages = replayPages;
    clearCommandMarkers();
    instance.reset();
    instance.resize(cols, rows);
    for (const page of pages) {
      if (instance !== terminal) return;
      await paintOutput(instance, page.data, page.anchors);
    }
    if (instance !== terminal) return;
    if (view) {
      const marker = commandMarkers.get(view.nearest?.id);
      const row = marker ? marker.line + view.nearest.distance : instance.buffer.active.baseY - view.fromBottom;
      instance.scrollToLine(Math.max(0, row));
    } else instance.scrollToBottom();
    renderFollow();
  }
  function forgetReplay() { replayPages = []; replayChars = 0; }
  async function reconcileViewer(instance, ctx) {
    if (terminal !== instance || (ctx.protocol === "ssh" && control(ctx) != null)) return;
    const host = field("session-terminal");
    let fitLocal = !ctx.owns && ctx.protocol === "ssh" && ctx.fitObserver && !nativeOnly && Boolean(geometryGuard);
    let size;
    if (fitLocal) {
      host.dataset.grid = "fit";
      instance.options.fontSize = terminalFontSize;
      size = fitDimensions();
      if (!size) return;
      fitLocal = size.cols >= geometryGuard.minimumColumns();
    }
    if (!fitLocal) {
      host.dataset.grid = "fixed";
      size = {cols: ctx.cols, rows: ctx.rows};
    }
    if (!size || size.cols < 1 || size.rows < 1) return;
    const {cols, rows} = size;
    const changed = cols !== instance.cols || rows !== instance.rows;
    if (changed && replayPages.length && (fitLocal || viewerFitted)) await rebuildViewer(instance, cols, rows);
    else if (changed) instance.resize(cols, rows);
    const current = context();
    const ssh = current.protocol === "ssh";
    if (terminal !== instance || (ssh && control(current) != null)) return;
    viewerFitted = fitLocal;
    if (!fitLocal && current.visible && (!ssh || !current.owns)) fitFixedFont(instance, host);
    if (nativeOnly && !viewerFitted) forgetReplay();
  }
  async function paintPage(instance, data, gap, anchors) {
    const ctx = context();
    const observedGrid = ctx.cols + "/" + ctx.rows;
    if (gap) {
      nativeOnly = true; viewerFitted = false;
      clearCommandMarkers(); forgetReplay();
      instance.reset(); instance.writeln("\r\n[输出记录有缺口，后续屏幕可能不完整]");
    }
    if (ctx.owns || ctx.protocol !== "ssh" || remoteGrid && remoteGrid !== observedGrid) nativeOnly = true;
    remoteGrid = observedGrid;
    if (!nativeOnly && (replayChars + data.length > replayLimit || replayPages.length >= pageLimit ||
        !geometryGuard?.accept(data, ctx.cols))) nativeOnly = true;
    if (ctx.protocol !== "ssh" || control(ctx) == null) await reconcileViewer(instance, ctx);
    else if (nativeOnly) forgetReplay();
    if (terminal !== instance) return;
    await paintOutput(instance, data, anchors);
    if (terminal === instance && !nativeOnly && data) {
      replayPages.push({data, anchors});
      replayChars += data.length;
    }
  }
  return {render, reset, scheduleFit, discardUnsent, pending, focus, locateCommand, mode: () => mode,
    showDraft() { temporaryMode = "draft"; render(); },
    takeControl(shouldFocus = true) { if (shouldFocus) focus(); scheduleFit(); },
    write(data, gap, anchors = []) {
      if (!terminal && context().visible && sessionId) mount();
      const instance = terminal;
      if (!instance) return;
      // A replacement observation may arrive while xterm is writing the
      // prefix of a command. Queue the whole page, including its anchors.
      return queueTerminalWork(instance, () => paintPage(instance, data, gap, anchors));
    }};
};
