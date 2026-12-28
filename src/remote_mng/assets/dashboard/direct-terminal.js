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
const rmgTerminalZoom = Object.freeze({min:10, max:32, defaultSize:16});
const minimumGridFont = 11;

// Only acknowledged direct input advances the queue. Stored locators contain
// no terminal text, credentials or controller identity.
window.rmgDirectTerminal = function ({field, api, identifier, context, feedback, confirm, refresh, stateChanged,
                                     receiptChanged = stateChanged, uncertaintyChanged = () => {},
  claimed, observerOnly = false, reviewPaste, showTranscript}) {
  // A split observer shares rendering (including wide characters, reflow and
  // alternate screens), never the writer's lease, transport or keyboard.
  const positions = new Map();
  let preference = {size: terminalFontSize, line: 1, font: "Consolas, 'DejaVu Sans Mono', monospace",
    cursor: "block", blink: true, theme: rmgTerminalTheme, auto: true};
  let terminal, fit, observer, sessionId, authority, sending, scheduled;
  let fitFrame, firstFrame, resizeTimer, nextSize, acknowledgedSize;
  let densityQuery, fixedMetrics, outerView, fontListener, measuredColumns;
  const reducedMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)");
  function syncCursor() {
    if (terminal) terminal.options.cursorBlink = !observerOnly && preference.blink && !reducedMotion?.matches;
  }
  const replayLimit = 512 * 1024, pageLimit = 2048;
  const newGuard = () => globalThis.RmgTerminalText?.createGeometryGuard?.();
  let geometryGuard = newGuard();
  let replayPages = [], replayChars = 0, nativeOnly = false, viewerFitted = false;
  let alternateTail = null, hasOpening = true;
  const resizesInFlight = new Map();
  const querying = new Map();
  let buffer = "", typedKey = false, mode = "direct", focusPending = false;
  let claiming, armed = false, paused = false, tabbing = false, keyEvent, composition, committed;
  let temporaryMode = null, highlightedMarker, highlightedRow;
  const commandMarkers = new Map();
  let commandLayer;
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
  const restored = new Map(receipts);
  let recovery;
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
    return !observerOnly && status.owns && Number.isFinite(status.lease) && !status.blocked ? status.lease : null;
  }
  function idle(ctx) {
    return ctx.visible && mode === "direct" && ctx.id === sessionId && !ctx.owns && !ctx.blocked &&
      ctx.idleClaimable && Number.isFinite(ctx.lease) && Number.isSafeInteger(ctx.generation) && Number.isSafeInteger(ctx.cursor);
  }
  function sameIdle(ctx, previous) {
    return idle(ctx) && ctx.id === previous.id && ctx.lease === previous.lease &&
      ctx.cursor === previous.cursor && ctx.generation === previous.generation;
  }
  function clearIntent() {
    armed = false; keyEvent = composition = committed = null;
    if (claiming && buffer) { discardUnsent(); stateChanged(); }
  }
  const resumeHint = "请核对终端输出后点击终端，或用 Tab 重新进入。";
  function pauseTakeover() {
    if (!claiming) return;
    // A suppressed edit must not turn the rest of a line into another
    // command. Keep the first receipt, drop the entire local tail, and
    // require a fresh gesture even if the lease arrives before Enter.
    const submitted = Boolean(sending?.claim);
    paused = true; discardUnsent(); clearIntent(); stateChanged();
    feedback((submitted ? "已暂停输入。首批输入可能已送达，后续按键未发送。" : "已取消本次输入，未发送到终端。") + resumeHint, true);
  }
  function arm() {
    if (paused && pending(sessionId)) return;
    armed = true;
    if (paused) { paused = false; feedback(""); render(); }
  }
  // Focus restored by navigation is not a request to take control.
  if (!observerOnly) window.addEventListener?.("keydown", event => {
    tabbing = event.isTrusted && event.key === "Tab" && event.target !== terminal?.textarea;
    if (tabbing) setTimeout(() => { tabbing = false; }, 0);
  }, true);
  if (!observerOnly) window.addEventListener?.("blur", clearIntent);
  const grid = field("session-terminal-grid");
  grid.addEventListener("pointerdown", event => {
    if (event.isTrusted && event.button === 0 && !event.target?.closest?.(".term-stamp")) arm();
  }, true);
  // The unused part of a native grid is still part of this pane. Focus
  // locally without synthesizing a click (or a mouse report) in xterm.
  const surface = field("session-terminal");
  surface.addEventListener("click", event => {
    if (!terminal || !event.isTrusted || event.button !== 0 || event.target !== surface) return;
    const bounds = surface.getBoundingClientRect();
    if (event.clientX - bounds.left >= surface.clientLeft + surface.clientWidth ||
        event.clientY - bounds.top >= surface.clientTop + surface.clientHeight) return;
    terminal.textarea.focus({preventScroll:true});
    if (!observerOnly && focused()) arm();
  });
  // xterm also emits onData for mouse reports and other terminal events.
  // Admit only the data generated during a real browser input event. IME
  // completion is asynchronous and is matched separately below.
  function inputEvent(event) {
    if (event.type === "paste" && reviewPaste?.(event, event.clipboardData?.getData("text/plain") || "")) {
      event.preventDefault();
      event.stopImmediatePropagation();
      keyEvent = null;
      return;
    }
    if (event.isTrusted && !event.isComposing && /^(delete|history|insertReplacementText)/.test(event.inputType)) {
      pauseTakeover(); return;
    }
    if (composition && event.isTrusted && event.inputType === "insertCompositionText") {
      composition.text = event.data;
      return;
    }
    if (event.isTrusted && !event.isComposing && (event.type === "paste" || event.inputType === "insertText")) {
      keyEvent = event;
      setTimeout(() => { if (keyEvent === event) keyEvent = null; }, 0);
    }
  }
  if (!observerOnly) {
    grid.addEventListener("paste", inputEvent, true);
    grid.addEventListener("input", inputEvent, true);
  }
  function pending(id) { return receipts.has(id) || (id === sessionId && Boolean(buffer)); }
  function needsReceipt(id) { return receipts.has(id) && sending?.id !== id; }
  function discardUnsent(rejected = "") {
    scheduled = null;
    const bytes = (rejected || buffer) ? new TextEncoder().encode(rejected + buffer).length : 0;
    if (bytes && sessionId) { discarded.set(sessionId, (discarded.get(sessionId) || 0) + bytes); save(); }
    buffer = ""; claiming = null;
  }
  function render() {
    const ctx = context();
    if (observerOnly) {
      if (ctx.visible && ctx.id && !terminal) mount();
      return;
    }
    const chosenMode = temporaryMode || viewChoices.get(sessionId) || "direct";
    const infoOpen = field("session-options").open;
    mode = infoOpen ? chosenMode : "direct";
    const owner = control(ctx);
    // Observe may report this tab's new lease before its first input receipt.
    const acquiring = claiming && sending?.claim === claiming && owner != null;
    if (claiming && !acquiring && !sameIdle(ctx, claiming)) {
      discardUnsent(); armed = false;
      if (!sending) setTimeout(stateChanged, 0);
    }
    if (!ctx.visible || (owner == null && !idle(ctx))) armed = false;
    if (authority !== owner) {
      if (!acquiring) discardUnsent();
      resetSizing(); authority = owner; scheduleFit();
    }
    field("session-draft-mode").setAttribute("aria-pressed", String(mode === "draft"));
    field("session-draft-mode").disabled = Boolean(pending(ctx.id));
    field("session-draft-mode").textContent = ctx.owns ? "命令草稿" : "文本记录";
    field("session-direct-mode").setAttribute("aria-pressed", String(mode === "direct"));
    window.rmgMotion?.segment?.(field("session-direct-mode").parentElement);
    field("session-direct-mode").disabled = Boolean(pending(ctx.id));
    field("session-input-form").hidden = mode !== "draft" || !(ctx.owns || ctx.draftPending);
    field("session-output").hidden = mode !== "draft";
    if (mode === "draft") showTranscript?.();
    field("session-activity-panel").hidden = mode !== "direct";
    field("session-manual-size").hidden = mode !== "draft" || ctx.protocol !== "ssh";
    const uncertain = needsReceipt(ctx.id);
    if (uncertain && ctx.visible && ctx.id === sessionId) followReceipt(ctx.id);
    else stopRecovery();
    const checking = querying.has(ctx.id);
    field("session-input-recovery").hidden = !uncertain;
    if (uncertain) field("session-direct-feedback").textContent = checking ? "正在核对上次输入…" : "无法确认上次输入是否送达，已暂停输入。";
    field("session-direct-query").disabled = field("session-direct-dismiss").disabled = checking;
    field("session-direct-query").textContent = checking ? "正在查询…" : "查询原输入";
    field("session-direct-loss").hidden = !discarded.has(ctx.id);
    if (discarded.has(ctx.id)) field("session-direct-loss-count").textContent = discarded.get(ctx.id) + " 字节输入未发送，已从暂存队列移除。";
    if (ctx.visible && ctx.id && !terminal && !ctx.restoring) mount();
    const canType = idle(ctx) && !paused && !uncertain && !pending(ctx.id);
    if (field("session-type-hint")) field("session-type-hint").hidden = !canType;
    if (terminal) {
      terminal.textarea.setAttribute("aria-describedby", canType ? "session-owner session-type-hint" : "session-owner");
      terminal.options.disableStdin = paused || !ctx.visible || (owner == null && !idle(ctx)) || uncertain;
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
  function fitDimensions(instance) {
    const host = field("session-terminal");
    if (host.hidden || !host.clientWidth || !host.clientHeight || !grid.clientWidth || !grid.clientHeight) return null;
    const cell = instance._core?._renderService?.dimensions?.device?.cell;
    const dpr = window.devicePixelRatio;
    let dim;
    if (cell?.width > 0 && cell.height > 0 && dpr > 0) {
      // The DOM renderer rounds the whole canvas to CSS pixels. Dividing
      // that width by the old column count can change the result by one
      // column on a round trip. Fit using the unrounded device cell instead.
      const count = (space, size) => Math.ceil((space + 0.5) * dpr / size) - 1;
      const gutter = instance.options.scrollback ? instance.options.overviewRuler?.width || 14 : 0;
      dim = {cols: Math.max(2, count(grid.clientWidth - gutter, cell.width)),
        rows: Math.max(1, count(grid.clientHeight, cell.height))};
    } else dim = fit.proposeDimensions();
    if (!dim || !Number.isFinite(dim.cols) || !Number.isFinite(dim.rows) || dim.cols < 2 || dim.rows < 1) return null;
    return {cols: Math.min(1000, dim.cols), rows: Math.min(1000, dim.rows)};
  }
  function availableSpace(host, includeScrollbars = false) {
    const style = window.getComputedStyle(host);
    // When fitting, measure the borderless viewport before scrollbar gutters.
    // A previously zoomed grid must not reserve space in the new layout.
    const width = includeScrollbars ? host.offsetWidth - 2 * host.clientLeft : host.clientWidth;
    const height = includeScrollbars ? host.offsetHeight - 2 * host.clientTop : host.clientHeight;
    return {
      width: width - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight),
      height: height - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom),
    };
  }
  function applyFontSize(instance, size, measured = false) {
    const changed = instance.options.fontSize !== size;
    if (changed) instance.options.fontSize = size;
    if (changed || measured) syncRenderer(instance);
    fontListener?.(size);
  }
  function fitShell(instance) {
    const host = field("session-terminal");
    if (host.dataset.grid !== "fit") {
      host.dataset.grid = "fit";
      host.scrollLeft = host.scrollTop = 0;
      outerView = null;
    }
    applyFontSize(instance, preference.size);
    const size = fitDimensions(instance);
    measuredColumns = size?.cols;
    return size;
  }
  function fitFixedFont(instance, host) {
    if (!host.clientWidth || !host.clientHeight) return;
    if (!preference.auto) {
      applyFontSize(instance, preference.size);
      followFixedCursor(instance);
      return;
    }
    const screen = instance.element?.querySelector(".xterm-screen");
    if (!screen) return;
    const {width, height} = availableSpace(host, true);
    // Use the same whole pixels, line spacing and cell metrics as manual zoom.
    // Cache the renderer's actual rounded grid sizes across window drags.
    const key = [instance.cols, instance.rows, window.devicePixelRatio, preference.font, preference.line].join("/");
    if (fixedMetrics?.key !== key) fixedMetrics = {key, sizes:new Map()};
    const sizes = fixedMetrics.sizes;
    const count = sizes.size;
    function fits(size) {
      if (!sizes.has(size)) {
        instance.options.fontSize = size;
        const box = screen.getBoundingClientRect();
        if (box.width && box.height) sizes.set(size, {width:box.width, height:box.height});
      }
      const box = sizes.get(size);
      return box && box.width <= width - 1 && box.height <= height;
    }
    // At the readable floor switch to scrolling. A narrower pane must
    // never enlarge the text just because the last column stopped fitting.
    let low = minimumGridFont, high = rmgTerminalZoom.max;
    while (low < high) {
      const mid = Math.ceil((low + high) / 2);
      if (fits(mid)) low = mid;
      else high = mid - 1;
    }
    applyFontSize(instance, low, sizes.size !== count);
    followFixedCursor(instance);
  }
  function followFixedCursor(instance) {
    const host = field("session-terminal");
    if (host.dataset.grid !== "fixed" || !host.clientWidth || !host.clientHeight) return;
    const active = instance.buffer.active;
    if (active.viewportY < active.baseY || instance.hasSelection()) return;
    const bounds = instance.element.querySelector(".xterm-screen")?.getBoundingClientRect();
    if (!bounds?.width || !bounds.height) return;
    const cellWidth = bounds.width / instance.cols, cellHeight = bounds.height / instance.rows;
    const col = Math.min(instance.cols - 1, active.cursorX);
    const right = (col + 1) * cellWidth, top = active.cursorY * cellHeight;
    const bottom = top + cellHeight;
    const {width, height} = availableSpace(host);
    // A manually panned full-screen application has no scrollback marker.
    // Keep its top-left cell in view even when the new glyphs are taller.
    if (outerView?.anchor && (width < bounds.width || height < bounds.height)) {
      if (cellWidth !== outerView.cellWidth || cellHeight !== outerView.cellHeight) {
        const {column, row} = outerView.anchor;
        host.scrollLeft = column * cellWidth;
        host.scrollTop = row * cellHeight;
        Object.assign(outerView.anchor, {x:host.scrollLeft, y:host.scrollTop});
      }
      Object.assign(outerView, {cellWidth, cellHeight, width:host.clientWidth, height:host.clientHeight});
      return;
    }
    host.scrollLeft = Math.max(0, right - width);
    host.scrollTop = Math.max(bottom - height, Math.min(host.scrollTop, top));
    outerView = {x:host.scrollLeft, y:host.scrollTop, width:host.clientWidth, height:host.clientHeight, cellWidth, cellHeight};
    renderFollow();
  }
  field("session-terminal").addEventListener("scroll", () => {
    const host = field("session-terminal");
    if (!outerView || host.dataset.grid !== "fixed" || host.clientWidth !== outerView.width ||
        host.clientHeight !== outerView.height) return;
    const x = host.scrollLeft, y = host.scrollTop;
    if (outerView.anchor?.x === x && outerView.anchor.y === y) return;
    outerView.anchor = Math.abs(x - outerView.x) > 1 || Math.abs(y - outerView.y) > 1 ?
      {x, y, column:x / outerView.cellWidth, row:y / outerView.cellHeight} : null;
    renderFollow();
  });
  // The bundled DOM renderer clears glyph widths on every font change.
  // Its per-glyph textContent + offsetWidth pair forces layout between rows.
  // Keep xterm's cache and rounding, measuring the same 32 copies off-screen.
  function installWidthMeasurement(instance) {
    const cache = instance._core?._renderService?._renderer?.value?._widthCache;
    const doc = cache?._container?.ownerDocument;
    if (!doc || !cache._measureElements || typeof cache._measure !== "function") return;
    let ctx;
    try {
      ctx = doc.createElement("canvas").getContext("2d");
      if (!ctx || !("fontKerning" in ctx)) return;
      ctx.fontKerning = "none";
    } catch { return; } // Canvas may be disabled by a browser privacy setting.
    const original = cache._measure;
    const width = text => Math.round(ctx.measureText(text.repeat(32)).width) / 32;
    const checks = new Map();
    let lastFont;
    cache._measure = function (text, flags) {
      const element = this._measureElements[flags];
      const {fontSize, fontFamily} = this._container.style;
      if (!element || !fontSize || !fontFamily) return original.call(this, text, flags);
      const style = element.style;
      const font = [style.fontStyle || "normal", style.fontWeight, fontSize, fontFamily].join(" ");
      try {
        if (font !== lastFont) {
          lastFont = font;
          ctx.font = font;
          // Calibrate each weight and style once per size, even on colorful rows.
          if (checks.get(flags)?.font !== font) {
            checks.set(flags,{font, compatible:width("W") === original.call(this, "W", flags)});
          }
        }
        if (checks.get(flags)?.compatible) return width(text);
      } catch {
        this._measure = original;
      }
      return original.call(this, text, flags);
    };
  }
  // xterm's DOM renderer skips the second cell of a wide glyph. With wrap
  // pending it clamps the cursor to that cell and gives the IME zero width.
  // Map only display coordinates. The next byte must still wrap normally.
  function installWideCursor(instance) {
    const core = instance._core;
    const factory = core?._renderService?._renderer?.value?._rowFactory;
    if (!factory?.createRow) return;
    const createRow = factory.createRow;
    factory.createRow = function (line, row, cursorRow, style, inactive, col, ...rest) {
      if (cursorRow && col > 0 && line.getWidth(col) === 0 && line.getWidth(col - 1) === 2) col--;
      return createRow.call(this, line, row, cursorRow, style, inactive, col, ...rest);
    };
    const sync = core._syncTextArea;
    if (!sync) return;
    core._syncTextArea = function () {
      sync.call(this);
      const buffer = this.buffer;
      if (!buffer.isCursorInViewport || this._compositionHelper?.isComposing || this.textarea?.style.width !== "0px") return;
      const col = Math.min(buffer.x, instance.cols - 1);
      const line = buffer.lines.get(buffer.ybase + buffer.y);
      if (col > 0 && line?.getWidth(col) === 0 && line.getWidth(col - 1) === 2) {
        const width = this._renderService.dimensions.css.cell.width;
        this.textarea.style.left = (col - 1) * width + "px";
        this.textarea.style.width = 2 * width + "px";
      }
    };
  }
  function syncRenderer(instance) {
    instance._core?._syncTextArea?.();
    const viewport = instance._core?._viewport;
    const active = instance.buffer.active;
    if (active.baseY && viewport?.scrollToLine) {
      // xterm's queued sync can reuse the last row's pixel offset even
      // though its height changed. Update the range before positioning the
      // thumb, including when zoom did not change the number of rows.
      viewport._sync?.();
      viewport.scrollToLine(active.viewportY, true);
    } else viewport?.queueSync?.();
  }
  // Remember the original cell if reflow puts it mid-row or the last
  // line becomes visible. An explicit scroll or new output ends the gesture.
  let readingPosition;
  function forgetReadingPosition() {
    readingPosition?.anchor.dispose();
    readingPosition = null;
  }
  surface.addEventListener("wheel", event => {
    if (event.ctrlKey || event.metaKey || !event.deltaY || event.defaultPrevented) return;
    forgetReadingPosition();
    if (event.target !== surface || !terminal?.buffer.active.baseY || surface.scrollHeight > surface.clientHeight) return;
    // Use xterm's local scroll handling on the unused part of the pane.
    // Never dispatch a mouse event into a remote application. An oversized
    // screen still pans normally in its outer viewport.
    terminal._core?._viewport?._scrollableElement?.delegateScrollFromMouseWheelEvent?.(event);
  }, {capture:true, passive:false});
  function scrollGridTo(instance, row) {
    forgetReadingPosition();
    // xterm.scrollToLine applies a relative pixel delta. After a resize the
    // old pixel offset and the new buffer row can disagree by several rows.
    const core = instance._core;
    if (!core?._viewport?.scrollToLine || !core?._bufferService?.scrollLines) {
      instance.scrollToLine(row);
      return;
    }
    const active = instance.buffer.active;
    const target = Math.max(0, Math.min(active.baseY, row));
    core._bufferService.scrollLines(target - active.viewportY);
    core._viewport.scrollToLine(target, true);
    instance.refresh(0, instance.rows - 1);
  }
  function wrapWidth(active, index, cols) {
    // A double-width character may leave one unused cell at a wrap.
    const last = active.getLine(index)?.getCell(cols - 1);
    return last?.getWidth() === 1 && !last.getCode() &&
      active.getLine(index + 1)?.getCell(0)?.getWidth() === 2 ? cols - 1 : cols;
  }
  function reflowAnchor(instance, row, offset = 0) {
    const active = instance.buffer.active;
    // A continuation row can disappear entirely when a long line is
    // rewrapped. Its first row survives, and the offset is in terminal cells.
    let start = row;
    while (start && active.getLine?.(start)?.isWrapped) offset += wrapWidth(active, --start, instance.cols);
    const marker = instance.registerMarker(start - active.baseY - active.cursorY);
    if (!marker) return;
    function locate() {
      if (marker.isDisposed) return;
      let index = marker.line, column = offset;
      while (active.getLine?.(index + 1)?.isWrapped) {
        const width = wrapWidth(active, index, instance.cols);
        if (column < width) break;
        column -= width;
        index++;
      }
      return {row:index, column};
    }
    return {locate, dispose:() => marker.dispose()};
  }
  function restoreCursor(instance, anchor) {
    const point = anchor.locate();
    anchor.dispose();
    if (!point) return;
    const y = point.row - instance.buffer.active.baseY;
    if (y < 0 || y >= instance.rows) return;
    // reflowCursorLine rewraps text but xterm clamps X to the new right
    // edge. Restore the local buffer without injecting CSI into the stream.
    instance._core.buffer.x = Math.min(instance.cols, point.column);
    instance._core.buffer.y = y;
  }
  function resizeGrid(instance, cols, rows) {
    const active = instance.buffer.active;
    const detached = active.type === "normal" && active.viewportY < active.baseY;
    if (readingPosition && (active.type !== "normal" || readingPosition.row !== active.viewportY)) forgetReadingPosition();
    const top = readingPosition?.anchor ?? (detached ? reflowAnchor(instance, active.viewportY) : null);
    readingPosition = null;
    const cursor = cols !== instance.cols && active.type === "normal" && instance._core?.buffer &&
      reflowAnchor(instance, active.baseY + active.cursorY, active.cursorX);
    instance.resize(cols, rows);
    if (cursor) restoreCursor(instance, cursor);
    syncRenderer(instance);
    const point = top?.locate();
    if (point) {
      scrollGridTo(instance, point.row);
      if (point.column || point.row >= active.baseY) readingPosition = {anchor:top, row:active.viewportY};
      else top.dispose();
    } else if (!detached && active.viewportY < active.baseY) scrollGridTo(instance, active.baseY);
    renderFollow();
  }
  function dimensions() {
    const ctx = context(), instance = terminal;
    if (firstFrame || !instance || !ctx.id || !ctx.visible) return;
    if (ctx.protocol !== "ssh" || !ctx.owns) {
      queueTerminalWork(instance, () => reconcileViewer(instance, context()));
      return;
    }
    if (control(ctx) == null) return;
    const dim = fitShell(instance);
    if (!dim) return;
    const {cols, rows} = dim;
    if (instance.cols !== cols || instance.rows !== rows) resizeGrid(instance, cols, rows);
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
  function watchDensity() {
    densityQuery?.removeEventListener("change", watchDensity);
    densityQuery = window.matchMedia?.("(resolution: " + window.devicePixelRatio + "dppx)");
    densityQuery?.addEventListener("change", watchDensity);
    scheduleFit();
  }
  function renderFollow(nextScroll) {
    if (observerOnly) return;
    const active = terminal?.buffer.active;
    const detached = active?.type === "normal" && (nextScroll ?? active.viewportY) < active.baseY;
    field("session-follow-output").hidden = !detached && !outerView?.anchor;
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
      scrollGridTo(instance, anchor.line);
    }
  }
  function mount() {
    const host = field("session-terminal");
    const ctx = context();
    terminal = new window.Terminal({fontFamily: preference.font, fontSize: preference.size,
      cols: ctx.cols, rows: ctx.rows, reflowCursorLine: true,
      lineHeight: preference.line, cursorStyle: preference.cursor, scrollback: 4000,
      cursorBlink: !observerOnly && preference.blink && !reducedMotion?.matches,
      screenReaderMode: Boolean(field("session-screen-reader").checked), disableStdin: true, logLevel: "off",
      linkHandler: {activate() {}, allowNonHttpProtocols: false}, theme: preference.theme});
    fit = new window.FitAddon.FitAddon(); terminal.loadAddon(fit);
    terminal.open(field("session-terminal-grid"));
    reducedMotion?.addEventListener?.("change", syncCursor);
    installWidthMeasurement(terminal);
    installWideCursor(terminal);
    terminal.textarea.setAttribute("aria-label", "交互终端，Shift+Esc 移出焦点");
    const instance = terminal, textarea = instance.textarea;
    if (observerOnly) {
      textarea.setAttribute("aria-label", "只读终端");
      textarea.readOnly = true;
      terminal.attachCustomKeyEventHandler(() => false);
      terminal.onRender(() => { if (terminal === instance) followFixedCursor(instance); });
      observer = new ResizeObserver(scheduleFit);
      observer.observe(host);
      watchDensity();
      return;
    }
    textarea.addEventListener("focus", () => { if (terminal === instance && tabbing) arm(); });
    textarea.addEventListener("blur", () => { if (terminal === instance) clearIntent(); });
    textarea.addEventListener("compositionstart", event => {
      if (terminal !== instance) return;
      const ctx = context();
      if (event.isTrusted && ((armed && idle(ctx)) || control(ctx) != null)) composition = {ctx};
    });
    textarea.addEventListener("compositionend", event => {
      if (terminal !== instance) return;
      const start = composition; composition = null;
      // Chromium may report an untrusted compositionend after trusted native
      // insertCompositionText events. Accept only that exact composition.
      if (!start || !event.data || (!event.isTrusted && event.data !== start.text)) return;
      const ctx = context();
      if (start.ctx.owns ? ctx.id !== start.ctx.id || control(ctx) !== start.ctx.lease : !sameIdle(ctx, start.ctx)) return;
      const commit = committed = {data: event.data};
      // Submit before Enter can clear xterm's textarea. Ignore its deferred
      // duplicate, without swallowing a second physical key with the same text.
      type(event.data, true);
      setTimeout(() => { if (committed === commit) committed = null; }, 0);
    });
    instance.onKey?.(({domEvent}) => {
      if (terminal === instance && !textarea.readOnly && domEvent.isTrusted && !domEvent.isComposing && !domEvent.metaKey &&
          ((!domEvent.ctrlKey && !domEvent.altKey) || domEvent.getModifierState?.("AltGraph"))) keyEvent = domEvent;
    });
    instance.onData(data => { if (terminal === instance) type(data); });
    terminal.onScroll(row => { if (terminal === instance) renderFollow(row); });
    terminal.onRender(() => {
      if (terminal !== instance) return;
      renderCommandLocation();
      followFixedCursor(instance);
    });
    terminal.attachCustomKeyEventHandler(event => {
      if (terminal !== instance) return false;
      if (event.key === "Escape" && event.shiftKey) {
        if (event.type === "keydown") field("session-title").focus({preventScroll: true});
        return false;
      }
      const key = event.key.toLowerCase();
      if (key === "c" && (event.ctrlKey || event.metaKey) && terminal.hasSelection()) return false;
      // Let the browser dispatch its trusted paste event. Sending ^V first
      // would bypass paste review and change the remote line discipline.
      // Alternate-buffer applications (e.g. Vim) still receive literal ^V.
      if (key === "v" && !event.altKey && !event.shiftKey &&
          (event.metaKey || (event.ctrlKey && terminal.buffer.active.type === "normal"))) return false;
      if (paused) return false;
      if (!context().owns || claiming) {
        if (!armed) return false;
        const shortcut = (event.ctrlKey || event.altKey || event.metaKey) && !event.getModifierState?.("AltGraph");
        if (shortcut || /^(Escape|Delete|Home|End|Insert|PageUp|PageDown|F\d+)$/.test(event.key)) {
          const modifier = /^(Control|Shift|Alt|AltGraph|Meta)$/.test(event.key);
          const clipboard = (key === "v" && (event.ctrlKey || event.metaKey)) ||
            (key === "insert" && (event.shiftKey || event.ctrlKey));
          if (claiming && event.type === "keydown" && event.isTrusted && !event.isComposing &&
              event.keyCode !== 229 && !modifier && !clipboard) {
            pauseTakeover();
            event.preventDefault?.();
          }
          return false;
        }
      }
      return true;
    });
    observer = new ResizeObserver(scheduleFit);
    observer.observe(host);
    watchDensity();
  }
  function type(data, fromIme = false) {
    const ctx = context(), event = keyEvent; keyEvent = null;
    if (!fromIme && committed?.data === data && (!event?.eventPhase || event.type === "input")) return;
    if (paused || !data || !ctx.visible || ctx.id !== sessionId ||
        (sending?.claim && sending.claim !== claiming) ||
        (receipts.has(sessionId) && sending?.id !== sessionId)) return;
    const owner = control(ctx);
    if (owner == null || claiming) {
      if (!armed || !focused() || (owner == null && !idle(ctx))) return;
      if (!fromIme && (!event?.eventPhase || composition)) return;
      if (event?.type?.startsWith("key") && !(/^[^\x00-\x1f\x7f]+$/u.test(data) ||
          /^(?:[\r\t\b\x7f]|\x1b(?:O|\[)[ABCD])$/.test(data))) {
        pauseTakeover(); return;
      }
    } else if (authority !== ctx.lease) return;
    if (buffer.length + data.length > 65536) {
      if (claiming) pauseTakeover();
      else feedback("输入暂存已满，请等待已输入的内容发送完毕后再粘贴。", true);
      return;
    }
    if (owner == null && !claiming) claiming = {...ctx};
    // The server accepts an arrow, deletion or bracketed paste by itself
    // as takeover evidence. Keep a rapid following Enter in the next frame.
    if (claiming && !sending && /[\b\x1b\x7f]/.test(data)) claiming.limit ??= buffer.length || data.length;
    const first = !pending(ctx.id);
    // xterm emits some printable keys (notably Space and shifted letters)
    // on keypress. The trusted onKey path has already excluded shortcuts.
    typedKey = !buffer && !claiming && (fromIme || event?.type === "keydown" ||
      event?.type === "keypress" || event?.inputType === "insertText");
    buffer += data;
    // Coalesce synchronous xterm callbacks, not successive keystrokes. Input
    // received during an in-flight write is flushed in order by its receipt.
    if (!sending && !scheduled) {
      const turn = scheduled = {};
      Promise.resolve().then(() => { if (scheduled === turn) return drain(); });
    }
    if (first) stateChanged();
  }
  function focused() {
    return terminal?.textarea === globalThis.document?.activeElement && (globalThis.document?.hasFocus?.() ?? true);
  }
  async function drain() {
    scheduled = null;
    const ctx = context();
    if (!buffer || sending || receipts.has(ctx.id)) return;
    if (ctx.id !== sessionId || (claiming ? !sameIdle(ctx, claiming) || !armed || !focused()
                                           : control(ctx) == null || authority !== ctx.lease)) {
      discardUnsent(); stateChanged(); return;
    }
    let end = Math.min(2048, buffer.length, claiming?.limit ?? Infinity);
    const marker = buffer.lastIndexOf("\x1b", end - 1);
    if (marker > 0 && end - marker < 6 && buffer.startsWith("\x1b[201~", marker)) end = marker;
    if (end < buffer.length && /[\uD800-\uDBFF]/.test(buffer[end - 1])) end--;
    const data = buffer.slice(0, end); buffer = buffer.slice(end);
    const frame = {id: ctx.id, lease: ctx.lease, rid: identifier(typedKey), claim: claiming};
    typedKey = false;
    sending = frame; receipts.set(frame.id, frame.rid); save();
    try {
      const proof = frame.claim ? {claim_if_idle: true, expected_input_generation: ctx.generation, expected_cursor: ctx.cursor} : {};
      // Readline uses the remote column count to position the cursor. Don't
      // let a fast paste or Enter overtake a pending SSH window change.
      const size = !frame.claim && ctx.protocol === "ssh" &&
        (nextSize || resizesInFlight.get(JSON.stringify([ctx.id, ctx.lease])));
      if (size && ownsSize(size, ctx) && size.cols === terminal?.cols && size.rows === terminal.rows) {
        proof.grid = [size.cols, size.rows];
      }
      let result;
      try {
        result = await api(path(frame.id) + "/input", {request_id: frame.rid, data, expected_control_changed_at: frame.lease, ...proof});
      } catch (error) {
        if (error.details?.business_input === "not_sent") throw error;
        // Resolve a dropped acknowledgement before thawing the queue. This is
        // a bounded GET by original ID. Never retry the write, even over HTTP.
        try { result = await readReceipt(frame.id, frame.rid); }
        catch { return; }
      }
      if (result.id === frame.id && result.written === true && result.request_id === frame.rid && receipts.get(frame.id) === frame.rid) {
        receipts.delete(frame.id);
        if (proof.grid && ownsSize(size) && nextSize?.key === size.key && !resizesInFlight.has(size.leaseKey)) {
          acknowledgedSize = size.key;
          clearTimeout(resizeTimer); resizeTimer = nextSize = null;
        }
        if (frame.claim && sending === frame && sessionId === frame.id) {
          if (!result.claimed || !Number.isFinite(result.control_changed_at) ||
              !claimed?.(result.control_changed_at, frame.claim)) {
            discardUnsent(); refresh();
          } else {
            claiming = null; authority = result.control_changed_at; resetSizing();
          }
        }
      }
    } catch (error) {
      if (error.details?.business_input === "not_sent" && receipts.get(frame.id) === frame.rid) {
        receipts.delete(frame.id);
        if (sessionId === frame.id) {
          discardUnsent(data);
          if (frame.claim) armed = false;
          feedback(frame.claim ? "未接管，输入未发送。请核对当前前台和控制者后再操作。" : error.message, true);
          refresh();
        }
      }
    } finally {
      if (sending === frame) sending = null;
      if (receipts.get(frame.id) === frame.rid && sessionId === frame.id) {
        discardUnsent();
        if (frame.claim) refresh();
      }
      save(); receiptChanged();
      if (needsReceipt(frame.id)) uncertaintyChanged();
      if (buffer && !sending && !receipts.has(sessionId)) drain();
      else if (nextSize && !pending(sessionId)) scheduleFit();
    }
  }
  function readReceipt(id, rid) {
    return api(path(id) + "/inputs/" + encodeURIComponent(rid));
  }
  function stopRecovery() {
    if (recovery) clearTimeout(recovery.timer);
    recovery = null;
  }
  function followReceipt(id) {
    const rid = receipts.get(id);
    if (recovery?.id === id && recovery.rid === rid) return;
    stopRecovery();
    // The first lookup can beat the transport write or share the outage.
    // Bound the follow-ups to the visible terminal and this exact receipt.
    const check = recovery = {id, rid};
    if (restored.delete(id)) void queryReceipt(id, true);
    function schedule(delay, next) {
      check.timer = setTimeout(async () => {
        if (recovery !== check || receipts.get(id) !== rid || sessionId !== id || !context().visible) return;
        await queryReceipt(id, true);
        if (next && recovery === check && receipts.get(id) === rid) schedule(next);
      }, delay);
    }
    schedule(450, 1800);
  }
  async function queryReceipt(id, automatic = false) {
    const rid = receipts.get(id);
    if (!rid || querying.has(id)) return;
    querying.set(id, rid);
    if (!automatic) stateChanged();
    try {
      const result = await readReceipt(id, rid);
      if (receipts.get(id) !== rid) return;
      if (result.id === id && result.request_id === rid && (result.written === true || result.outcome === "not_sent")) {
        receipts.delete(id); save(); uncertaintyChanged();
        if (sessionId === id && (!automatic || !result.written || paused)) {
          feedback((result.written ? "本机已发出原输入，请核对远端结果。" : "已核实，原输入未发送。") + (paused ? resumeHint : ""));
        }
      } else if (sessionId === id && !automatic) feedback("原输入结果仍待核实。", true);
    } catch (error) { if (sessionId === id && !automatic) feedback(error.message, true); }
    finally { querying.delete(id); if (sessionId === id) stateChanged(); }
  }
  if (!observerOnly) field("session-direct-query").addEventListener("click", () => queryReceipt(sessionId));
  if (!observerOnly) field("session-direct-dismiss").addEventListener("click", async () => {
    const id = sessionId, rid = receipts.get(id);
    if (!rid || !await confirm("结束此次查询后可以继续输入。已发送的按键可能已在远端生效。", {acceptLabel: "结束此次查询"})) return;
    if (sessionId === id && receipts.get(id) === rid) {
      receipts.delete(id); save(); stateChanged(); uncertaintyChanged();
      if (paused) feedback("首批输入可能已送达。" + resumeHint, true);
    }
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
    const body = field("session-options-body");
    body.scrollTop = 0;
    window.rmgMotion?.reveal?.(body, "surface");
    if (value === "draft") field(context().owns ? "session-input" : "session-output").focus({preventScroll:true});
  }
  if (!observerOnly) field("session-direct-mode").addEventListener("click", () => changeMode("direct"));
  if (!observerOnly) field("session-draft-mode").addEventListener("click", () => changeMode("draft"));
  if (!observerOnly) field("session-options").addEventListener("close", render);
  if (!observerOnly) field("session-follow-output").addEventListener("click", () => {
    if (!terminal) return;
    clearCommandLocation();
    terminal.clearSelection();
    scrollGridTo(terminal, terminal.buffer.active.baseY);
    outerView = null;
    followFixedCursor(terminal);
    renderFollow();
    // The trigger just disappeared. A reader stays on a visible action
    // without arming input. The owner can continue typing at the live cursor.
    if (control() != null && !pending(sessionId)) terminal.focus();
    else {
      const search = field("term-search");
      (search && !search.hidden ? search : field("session-find-button")).focus({preventScroll:true});
    }
  });
  if (!observerOnly) field("session-direct-ack").addEventListener("click", () => { discarded.delete(sessionId); save(); stateChanged(); });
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
    commandLayer?.(terminal,commandMarkers);
  }
  function clearCommandLocation() {
    highlightedMarker = null;
    renderCommandLocation();
  }
  function clearCommandMarkers() {
    clearCommandLocation();
    for (const marker of commandMarkers.values()) marker.dispose();
    commandMarkers.clear();
    commandLayer?.(terminal,commandMarkers);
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
    scrollGridTo(terminal, marker.line);
    renderFollow();
    if (terminal.buffer.active.viewportY === before) renderCommandLocation();
    return true;
  }
  function writeChunk(instance, data) {
    forgetReadingPosition();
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
  // Only the detached renderer and its bounded reflow state can be reused.
  // reset() still drops the old lease, input buffer, listeners and pending work.
  function park() {
    if (!terminal || observerOnly || mode !== "direct" || pending(sessionId) || pendingWrites.size ||
        composition || claiming || paused || commandMarkers.size || terminal.hasSelection() ||
        terminal.options.screenReaderMode || terminal.buffer.active.type !== "normal") return null;
    const view = {sessionId, terminal, fit, geometryGuard, nativeOnly, viewerFitted, hasOpening, replayPages, replayChars};
    terminal.options.disableStdin = true;
    terminal.options.cursorBlink = false;
    terminal.blur();
    terminal.textarea.value = "";
    terminal.element.remove();
    terminal = fit = null;
    geometryGuard = newGuard();
    return view;
  }
  function resume(view) {
    if (terminal || sessionId !== view.sessionId || field("session-screen-reader").checked) return false;
    ({terminal, fit, geometryGuard, nativeOnly, viewerFitted, hasOpening, replayPages, replayChars} = view);
    // xterm pauses its renderer while detached. Resizing before its first
    // frame uses the old canvas height and can scroll new output off-screen.
    const paint = terminal.onRender(() => {
      paint.dispose();
      if (firstFrame !== paint) return;
      firstFrame = null;
      scheduleFit();
    });
    firstFrame = paint;
    grid.append(terminal.element);
    reducedMotion?.addEventListener?.("change", syncCursor);
    observer = new ResizeObserver(scheduleFit);
    observer.observe(field("session-terminal"));
    watchDensity();
    preferences({});
    terminal.refresh(0, terminal.rows - 1);
    return true;
  }
  function reset(id, draft = false) {
    forgetReadingPosition();
    firstFrame?.dispose();
    firstFrame = null;
    stopRecovery();
    if (terminal && sessionId) {
      const position = bookmark(terminal);
      positions.delete(sessionId);
      if (position) positions.set(sessionId, position);
      if (positions.size > 48) positions.delete(positions.keys().next().value);
    }
    discardUnsent(); resetSizing(); sending = null; authority = null; sessionId = id;
    paused = false; clearIntent();
    observer?.disconnect();
    densityQuery?.removeEventListener("change", watchDensity);
    densityQuery = fixedMetrics = outerView = measuredColumns = null;
    reducedMotion?.removeEventListener?.("change", syncCursor);
    clearCommandMarkers();
    geometryGuard?.reset();
    replayPages = []; replayChars = 0; nativeOnly = viewerFitted = false;
    alternateTail = null;
    hasOpening = true;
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
      scrollGridTo(instance, Math.max(0, row));
    } else scrollGridTo(instance, instance.buffer.active.baseY);
    renderFollow();
  }
  function forgetReplay() { replayPages = []; replayChars = 0; }
  async function reconcileViewer(instance, ctx, fromOutput = false) {
    if (terminal !== instance || (ctx.protocol === "ssh" && ctx.owns)) return;
    const host = field("session-terminal");
    let fitLocal = Boolean(ctx.fitObserver && !nativeOnly && geometryGuard);
    let size;
    // A cleared prompt can impose a minimum width. More output can only
    // increase it, so retry a failed fit on layout changes, not on every byte.
    if (fitLocal && fromOutput && measuredColumns && measuredColumns < geometryGuard.minimumColumns()) fitLocal = false;
    if (fitLocal) {
      const view = outerView;
      size = fitShell(instance);
      if (!size) return;
      fitLocal = size.cols >= geometryGuard.minimumColumns();
      // The temporary fit reset the host's scroll position. Reapply the
      // reader's cell anchor even if the final glyph dimensions did not change.
      if (!fitLocal && view?.anchor) outerView = {...view, cellWidth:0};
    }
    if (!fitLocal) {
      host.dataset.grid = "fixed";
      size = {cols: ctx.cols, rows: ctx.rows};
    }
    if (!size || size.cols < 1 || size.rows < 1) return;
    const {cols, rows} = size;
    const changed = cols !== instance.cols || rows !== instance.rows;
    // Only crossing the native grid boundary can change the meaning of
    // earlier row edits. Ordinary zoom reflows the live buffer in place.
    if (changed && replayPages.length && fitLocal !== viewerFitted) await rebuildViewer(instance, cols, rows);
    else if (changed) resizeGrid(instance, cols, rows);
    const current = context();
    const ssh = current.protocol === "ssh";
    if (terminal !== instance || (ssh && current.owns)) return;
    viewerFitted = fitLocal;
    if (fitLocal) outerView = null;
    if (!fitLocal && current.visible) fitFixedFont(instance, host);
    if (nativeOnly && !viewerFitted) forgetReplay();
  }
  async function paintPage(instance, data, gap, anchors) {
    const ctx = context();
    if (gap) {
      nativeOnly = true; viewerFitted = false;
      alternateTail = null;
      clearCommandMarkers(); forgetReplay();
      instance.reset(); instance.writeln("\r\n[输出记录有缺口，后续屏幕可能不完整]");
    }
    // A change in ownership or remote size does not make plain Shell text
    // position-dependent. Only the SSH writer ever sends a PTY resize.
    if (hasOpening && (replayChars + data.length > replayLimit || replayPages.length >= pageLimit)) {
      // Losing the optional replay cache is not an output gap. Keep long
      // shell sessions resizable using xterm's existing buffer and markers.
      hasOpening = false;
      forgetReplay();
    }
    if (!nativeOnly && !geometryGuard?.accept(data, ctx.cols)) {
      nativeOnly = true;
      if (geometryGuard?.alternate?.()) alternateTail = "";
    }
    if (ctx.protocol !== "ssh" || !ctx.owns) await reconcileViewer(instance, ctx, true);
    else if (nativeOnly) forgetReplay();
    if (terminal !== instance) return;
    await paintOutput(instance, data, anchors);
    if (terminal !== instance) return;
    if (alternateTail !== null && instance.buffer.active.type === "alternate") {
      // Preserve a possible split CSI ?1049l, never the full application.
      alternateTail = (alternateTail + data).slice(-7);
    } else if (alternateTail !== null) {
      // xterm has restored the normal buffer. Let it reflow that buffer in
      // place. Replaying only the pages after the application would erase
      // all earlier commands, and replaying the application would corrupt it.
      hasOpening = false;
      forgetReplay();
      const exit = /(?:\x1b\[|\x9b)\?(?:47|1047|1049)l([\s\S]*)$/.exec(alternateTail + data);
      alternateTail = null;
      if (exit) {
        geometryGuard.reset();
        nativeOnly = !geometryGuard.accept(exit[1], ctx.cols);
        if (!nativeOnly) await reconcileViewer(instance, context());
      }
    } else if (hasOpening && !nativeOnly && data) {
      replayPages.push({data, anchors});
      replayChars += data.length;
    }
  }
  function preferences(value) {
    const previous = preference;
    preference = {...preference, ...value};
    if (!terminal) return;
    // Rapid gestures update the requested size immediately. Only measure and
    // resize the renderer once per frame, without disturbing the cursor blink.
    if (previous.font !== preference.font || previous.line !== preference.line || firstFrame) {
      terminal.options.fontFamily = preference.font;
      terminal.options.lineHeight = preference.line;
      fixedMetrics = null;
      syncRenderer(terminal);
    }
    if (previous.theme !== preference.theme || firstFrame) terminal.options.theme = preference.theme;
    if (previous.cursor !== preference.cursor || firstFrame) terminal.options.cursorStyle = preference.cursor;
    if (previous.blink !== preference.blink || firstFrame) syncCursor();
    // Reset establishes the base for any steps arriving before the next frame.
    if (!firstFrame && !previous.auto && preference.auto) {
      const host = field("session-terminal");
      if (host.dataset.grid === "fixed") fitFixedFont(terminal,host);
      else applyFontSize(terminal,preference.size);
    }
    scheduleFit();
  }
  function resumePosition() {
    const view = positions.get(sessionId);
    if (!view || !terminal || terminal.buffer.active.type !== "normal") return;
    positions.delete(sessionId);
    const marker = commandMarkers.get(view.nearest?.id);
    const row = marker && !marker.isDisposed ? marker.line + view.nearest.distance :
      terminal.buffer.active.baseY - view.fromBottom;
    scrollGridTo(terminal, Math.max(0, row));
    renderFollow();
  }
  function lineAt(event) {
    const screen = terminal?.element?.querySelector(".xterm-screen");
    if (!screen) return null;
    const box = screen.getBoundingClientRect();
    const active = terminal.buffer.active;
    const row = Math.floor((event.clientY - box.top) * terminal.rows / box.height);
    const column = Math.floor((event.clientX - box.left) * terminal.cols / box.width);
    if (row < 0 || row >= terminal.rows || column < 0 || column >= terminal.cols) return null;
    const line = active.getLine(row + active.viewportY);
    return line && {text: line.translateToString(true), index: line.translateToString(false, 0, column).length};
  }
  function inject(event, data, paste = false) {
    const ctx = context();
    if (!event?.isTrusted || !terminal || !data || !ctx.visible || ctx.id !== sessionId ||
        observerOnly || pending(ctx.id) || paused || control(ctx) == null || authority !== ctx.lease) return false;
    terminal.focus();
    if (paste) terminal.paste(data);
    else type(data);
    return true;
  }
  function clearLocal() {
    if (!terminal || terminal.buffer.active.type !== "normal") return false;
    forgetReadingPosition();
    clearCommandMarkers();
    forgetReplay();
    hasOpening = false;
    terminal.clearSelection();
    terminal.clear();
    renderFollow();
    return true;
  }
  return {render, reset, park, resume, scheduleFit, discardUnsent, pending, needsReceipt, focus, locateCommand, mode: () => mode,
    reconnected(id) { if (needsReceipt(id)) void queryReceipt(id, true); },
    preferences, resumePosition, lineAt, inject, clearLocal,
    setFontListener(handler) { fontListener = handler; },
    zoomSize: () => preference.auto && terminal ? terminal.options.fontSize : preference.size,
    setCommandLayer(handler) { commandLayer = handler; renderCommandLocation(); },
    refreshCommands:renderCommandLocation,
    selectAll: () => terminal?.selectAll(), alternate: () => terminal?.buffer.active.type === "alternate",
    size: () => terminal && {rows:terminal.rows, cols:terminal.cols, fontSize:terminal.options.fontSize},
    getSelection: () => terminal?.getSelection() || "",
    showDraft() { temporaryMode = "draft"; render(); },
    showActivity() { temporaryMode = "direct"; render(); },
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
