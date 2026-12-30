"use strict";

window.rmgTerminalPanes = function (ctx) {
  const {$, el, button, input, label, loadPreference, save, privateText} = window.rmgTerminalKit;
  const {direct, api, current, select, flash, popup, closePopup} = ctx;
  const layout = document.querySelector(".session-layout");
  const mobile = matchMedia("(max-width:930px)");
  const tabs = $("term-tabs"), add = $("session-open-picker"), addHome = add.parentElement;
  const addTab = $("term-tab-add"), panes = $("term-panes"), divider = $("term-divider");
  const peer = $("term-peer"), peerName = $("term-peer-name"), split = $("term-split");
  const observation = el("dialog",null,"term-observation");
  observation.setAttribute("aria-label","只读观察窗");
  panes.after(observation);
  observation.addEventListener("cancel", event => { event.preventDefault(); maximize(""); });
  let preferredRatio = 50;
  const valid = value => typeof value === "string" && /^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}$/.test(value);
  const names = new Map(), pinned = new Set(), hidden = new Set(), numbers = new Map();
  const repeatedTargets = new Set(), nextNumber = new Map(), watched = new Set();
  // Keep display numbers stable on reload, independently of permission and
  // selection. Only use a saved number for a session the manager returns.
  const numberKey = "rmg.terminal.numbers", remembered = new Map();
  try {
    const stored = JSON.parse(sessionStorage.getItem(numberKey));
    if (Array.isArray(stored)) for (const row of stored.slice(-100)) {
      if (Array.isArray(row) && valid(row[0]) && Number.isSafeInteger(row[1]) && row[1] > 0 && row[1] <= 1000000) {
        remembered.set(row[0], row[1]);
      }
    }
  } catch { /* Per-page numbering also works without browser storage. */ }
  let numberedSession, saveNumbers = false;
  const order = [...remembered.keys()], recent = loadPreference("tabs", []);
  if (Array.isArray(recent)) for (const row of recent.slice(0, 100)) {
    if (!valid(row?.id)) continue;
    if (!order.includes(row.id)) order.push(row.id);
    if (row.pin) pinned.add(row.id);
    if (typeof row.name === "string" && !privateText(row.name)) names.set(row.id, row.name.slice(0, 32));
    if (row.hide) hidden.add(row.id);
  }
  let items = [], tabSignature = "", dragId, previous, list = false;
  let detached = false, focused = false, screenOwned = false;
  try { detached = sessionStorage.getItem("rmg.terminal.detached") === "yes"; } catch {}
  let peerId = null, reversed = false, side = loadPreference("axis", "side") !== "stack";
  let appearance;
  let running, timer, offset = 0, after = 0, peerRecord, cached, activePane;
  const display = globalThis.RmgTerminalText.createShellDisplay();
  const observer = window.rmgDirectTerminal({
    field:id => id === "session-terminal" ? $("term-peer-host") : id === "session-terminal-grid" ? $("term-peer-grid") : $(id),
    observerOnly:true, context:() => ({id:peerId, visible:Boolean(peerId && current().visible && !peer.hidden),
      owns:false, protocol:peerRecord?.protocol, blocked:true,
      fitObserver:["ssh","telnet"].includes(peerRecord?.protocol) && !peerRecord.command && !Object.keys(peerRecord.profile || {}).length,
      cols:peerRecord?.cols || 80, rows:peerRecord?.rows || 24})
  });
  function persist() {
    const active = new Set(items.map(item => item.id));
    const ids = [...order.filter(id => active.has(id) || pinned.has(id)), ...order.filter(id => !active.has(id) && !pinned.has(id))];
    save("tabs", ids.slice(0,100).map(id => ({id, name:names.get(id), pin:pinned.has(id), hide:hidden.has(id)})));
  }
  function sessions(page, fresh) {
    if (page && fresh) {
      items = (page.active || []).filter(item => valid(item.id));
      // A connection that failed behind another tab stays visible until
      // reviewed. Never surface another page's historical sessions here.
      for (const item of page.history || []) {
        if (watched.has(item.id) && item.state === "disconnected" && item.disconnect &&
            !["user_closed", "update_shutdown"].includes(item.disconnect.code)) items.push(item);
      }
      if (!page.offset) {
        const available = new Set(items.map(item => item.id));
        for (const id of watched) if (!available.has(id)) watched.delete(id);
      }
      numberSessions(current().record);
    }
    render();
  }
  function numberSessions(record) {
    // A new shell can be selected before it appears in the next list page.
    // Keep siblings' numbers stable through opens, closure and tab switches.
    numberedSession = record?.id;
    const live = new Set(items.map(item => item.id));
    const rows = items.slice();
    if (record && !live.has(record.id)) {
      rows.push(record);
      live.add(record.id);
    }
    for (const id of numbers.keys()) if (!live.has(id)) numbers.delete(id);
    const assigned = new Map();
    repeatedTargets.clear();
    for (const item of rows) {
      if (assigned.has(item.target)) repeatedTargets.add(item.target);
      else assigned.set(item.target, new Set());
      const number = numbers.get(item.id);
      if (number) assigned.get(item.target).add(number);
    }
    // A partial refresh can return a previously hidden sibling ahead of a
    // visible tab. Its saved number must never displace a live assignment.
    for (const item of rows) {
      if (numbers.has(item.id)) continue;
      const number = remembered.get(item.id);
      if (!number || assigned.get(item.target).has(number)) continue;
      assigned.get(item.target).add(number);
      numbers.set(item.id, number);
      nextNumber.set(item.target, Math.max(number + 1, nextNumber.get(item.target) || 1));
    }
    for (const target of nextNumber.keys()) if (!assigned.has(target)) nextNumber.delete(target);
    for (const item of rows.sort((a, b) => a.created_at - b.created_at)) {
      if (numbers.has(item.id)) continue;
      const number = nextNumber.get(item.target) || 1;
      nextNumber.set(item.target, number + 1);
      numbers.set(item.id, number);
      remembered.set(item.id, number);
      while (remembered.size > 100) remembered.delete(remembered.keys().next().value);
      saveNumbers = true;
    }
  }
  function visibleTabs() {
    const {id, record} = current();
    const live = items.filter(item => item.id !== id && (!hidden.has(item.id) || pinned.has(item.id)));
    if (id) live.unshift(record || items.find(item => item.id === id) || {id, target:"读取中…"});
    for (const item of live) if (!order.includes(item.id)) order.push(item.id);
    const rank = new Map(order.map((key,i) => [key,i]));
    if (saveNumbers) {
      // Save the visual order with the numbers. The manager lists the
      // newest sessions first, which would reverse untouched tabs on reload.
      const rows = [...remembered].sort(([a],[b]) => (rank.get(a) ?? Infinity) - (rank.get(b) ?? Infinity));
      try { sessionStorage.setItem(numberKey, JSON.stringify(rows)); } catch {}
      saveNumbers = false;
    }
    return live.sort((a,b) => Number(pinned.has(b.id))-Number(pinned.has(a.id)) || rank.get(a.id)-rank.get(b.id));
  }
  function tabNumber(item) {
    return repeatedTargets.has(item.target) && numbers.has(item.id) ? " · " + numbers.get(item.id) : "";
  }
  function deviceName(item) {
    return item.target_display_name || window.rmgDashboard?.deviceTitle?.(item.target,item.target_generation) || item.target || "终端";
  }
  function tabName(item, active = current().id) {
    const name = names.get(item.id);
    const attention = item.id === active ? "" : direct.needsReceipt?.(item.id) ? "待核实 · " :
      item.state === "disconnected" ? "已断开 · " : "";
    return attention + (name ? name + " · " : "") + deviceName(item) + tabNumber(item);
  }
  function tabChange(item, position) {
    const before = position === "left" ? -1 : 1;
    const across = visibleTabs().filter(row => pinned.has(row.id) === pinned.has(item.id));
    const other = across[across.findIndex(row => row.id === item.id) + before];
    if (other) reorder(item.id,other.id);
  }
  function rename(item, opener) {
    const panel = popup(opener, "标签名称", null, true);
    const field = input("本机标签名称");
    field.maxLength = 32;
    field.placeholder = deviceName(item);
    field.value = names.get(item.id) || "";
    const warning = el("span", "", "term-warning");
    const apply = () => {
      const name = field.value.trim();
      if (privateText(name)) { warning.textContent = "请勿把凭据写入标签。"; return; }
      if (name) names.set(item.id, name);
      else names.delete(item.id);
      persist(); closePopup(); drawTabs(true);
    };
    panel.append(el("strong","标签名称"),field,warning,button("完成",apply,"check",true,"primary"));
    field.addEventListener("keydown", event => { if (event.key === "Enter" && !event.isComposing) apply(); });
    field.select();
  }
  function tabMenu(item, opener, event = null) {
    const panel = popup(opener,"标签操作",event, true);
    const action = (name, glyph, fn) => panel.append(button(name, () => { closePopup(); fn(); },glyph,true));
    action(pinned.has(item.id) ? "取消固定" : "固定标签", "pin", () => {
      if (pinned.has(item.id)) pinned.delete(item.id); else pinned.add(item.id);
      persist(); drawTabs(true);
    });
    action("重命名标签","edit", () => rename(item, opener));
    if (current().id !== item.id && item.state === "open") action("在旁边观察","split", () => watch(item.id));
    action("在新窗口打开","window", () => separate(item.id));
    if (!pinned.has(item.id) && (current().id !== item.id || visibleTabs().length > 1)) {
      action("隐藏标签，保留连接","close", () => hide(item.id));
    }
  }
  async function hide(id) {
    if (pinned.has(id)) return;
    if (id === current().id) {
      const ids = visibleTabs().map(item => item.id), index = ids.indexOf(id);
      const next = ids[index+1] || ids[index-1];
      if (!next) return;
      await choose(next,false);
      if (current().id !== next) return;
    }
    if (id === peerId) watch(null);
    watched.delete(id);
    ctx.hidden?.(id);
    hidden.add(id); persist(); drawTabs(true);
    tabs.querySelector('[aria-selected="true"]')?.focus({preventScroll:true});
  }
  function reorder(from, to) {
    if (!from || from === to || !order.includes(from) || !order.includes(to)) return;
    if (pinned.has(from) !== pinned.has(to)) { flash("固定的标签排在最前面。"); return; }
    const index = order.indexOf(to);
    order.splice(order.indexOf(from),1);
    order.splice(index,0,from);
    saveNumbers = true;
    persist(); drawTabs(true);
  }
  async function choose(id,focusTerminal = true) {
    if (panes.dataset.max === "peer") maximize("");
    if (id === peerId && id !== current().id) { await swap(focusTerminal); return; }
    const origin = document.activeElement;
    if (await select(id) && focusTerminal && !document.querySelector("dialog[open]") &&
        (document.activeElement === origin || document.activeElement === document.body || tabs.contains(document.activeElement))) {
      direct.focus();
    }
  }
  function drawTabs(force = false) {
    const {id:active, record} = current();
    if (numberedSession !== record?.id) numberSessions(record);
    const rows = visibleTabs();
    const signature = JSON.stringify([active, rows.map(row => [row.id,tabName(row,active),row.state,pinned.has(row.id)])]);
    if (!force && signature === tabSignature) return;
    tabSignature = signature;
    const hadFocus = tabs.contains(document.activeElement);
    const elements = rows.map(item => {
      const name = tabName(item,active), selected = item.id === active;
      const tab = button(name, () => choose(item.id), pinned.has(item.id) ? "pin" : "terminal", true, "quiet term-tab");
      const number = tabNumber(item);
      if (number) {
        tab.lastElementChild.textContent = name.slice(0, -number.length);
        tab.append(el("span", number, "term-tab-number"));
      }
      tab.classList.toggle("is-archived", Boolean(item.state && item.state !== "open"));
      tab.setAttribute("role","tab");
      tab.setAttribute("aria-selected",String(selected));
      tab.setAttribute("aria-controls","session-controls");
      tab.tabIndex = selected ? 0 : -1;
      tab.dataset.tabId = item.id;
      tab.title = [name,item.profile?.name,item.created_at && new Date(item.created_at*1000).toLocaleString("zh-CN")].filter(Boolean).join(" · ");
      tab.draggable = true;
      tab.addEventListener("contextmenu", event => { event.preventDefault(); tabMenu(item,tab,event); });
      tab.addEventListener("dblclick", () => rename(item,tab));
      tab.addEventListener("auxclick",event => {
        if (event.button === 1) { event.preventDefault(); void hide(item.id); }
      });
      tab.addEventListener("dragstart", event => {
        dragId = item.id;
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("application/x-rmg-tab", "move");
      });
      tab.addEventListener("dragover", event => {
        if (dragId && dragId !== item.id) { event.preventDefault(); tab.classList.add("term-drop"); }
      });
      tab.addEventListener("dragleave", () => tab.classList.remove("term-drop"));
      tab.addEventListener("dragend", () => { dragId = null; for (const item of tabs.children) item.classList.remove("term-drop"); });
      tab.addEventListener("drop", event => {
        if (dragId) { event.preventDefault(); reorder(dragId,item.id); dragId = null; }
      });
      tab.addEventListener("keydown", event => {
        if (event.key === "F2") { event.preventDefault(); rename(item,tab); return; }
        if (!["ArrowLeft","ArrowRight","Home","End"].includes(event.key)) return;
        event.preventDefault();
        if (event.altKey && event.key.startsWith("Arrow")) {
          tabChange(item,event.key === "ArrowLeft" ? "left" : "right"); return;
        }
        const pos = rows.indexOf(item);
        const index = event.key === "Home" ? 0 : event.key === "End" ? rows.length - 1 :
          (pos + (event.key === "ArrowLeft" ? -1 : 1) + rows.length) % rows.length;
        void choose(rows[index].id,false);
      });
      return tab;
    });
    tabs.replaceChildren(...elements);
    const chosen = tabs.querySelector('[aria-selected="true"]');
    if (chosen && hadFocus) chosen.focus({preventScroll:true});
    revealTab(chosen);
  }
  function revealTab(chosen) {
    if (!chosen || !tabs.clientWidth) return;
    // Only scroll the strip. The terminal's output and page must stay put.
    const left = chosen.offsetLeft, right = left + chosen.offsetWidth;
    if (left < tabs.scrollLeft) tabs.scrollLeft = left - 1;
    else if (right > tabs.scrollLeft + tabs.clientWidth) tabs.scrollLeft = right - tabs.clientWidth + 1;
  }
  function separate(id = current().id) {
    if (!id || !ctx.dashboard.openTerminalWindow(id)) flash("未能打开新窗口，请检查浏览器的弹窗权限。",true);
  }
  function setList(value) {
    list = value;
    $("term-list-toggle").setAttribute("aria-expanded",String(value));
    render();
    if (list) $("session-search").focus({preventScroll:true});
    else direct.focus();
  }
  function focus(value) {
    focused = value;
    $("term-focus").setAttribute("aria-pressed",String(value));
    label($("term-focus"), value ? "退出专注模式" : "专注模式",value ? "restore" : "focus");
    if (focused) list = false;
    render();
    direct.scheduleFit();
  }
  async function fullscreen() {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else {
        await document.documentElement.requestFullscreen();
        screenOwned = !focused;
        focus(true);
      }
    } catch { flash("当前浏览器不支持全屏，可使用专注模式。",true); }
  }
  document.addEventListener("fullscreenchange", () => {
    if (!document.fullscreenElement && screenOwned) { screenOwned = false; focus(false); }
  });
  function render() {
    const state = current(), id = state.id, live = state.view === "sessions";
    if (id && state.owns) watched.add(id);
    else if (id && state.record?.id === id && !state.record.unverified) watched.delete(id);
    const active = Boolean(live && id && (!mobile.matches || layout.dataset.sessionScreen === "detail"));
    if (id !== previous) {
      if (id && state.record) hidden.delete(id);
      if (previous && id) list = false;
      previous = id;
      cached = null;
    }
    if (detached && active) { detached = false; focus(true); return; }
    if (id && state.record?.id === id && state.record.state === "open" && cached !== id) {
      hidden.delete(id);
      cached = id;
      save("last",id);
    }
    document.body.classList.toggle("term-active", active);
    document.body.classList.toggle("term-focused", active && focused);
    layout.classList.toggle("term-selected", Boolean(id));
    layout.classList.toggle("term-list-open", Boolean(list && !focused));
    $("term-list-toggle").setAttribute("aria-expanded",String(list && !focused));
    if (id) drawTabs();
    if (id && (!mobile.matches || layout.dataset.sessionScreen === "detail")) {
      if (add.parentElement !== addTab) addTab.append(add);
    } else if (add.parentElement !== addHome) addHome.append(add);
    if (peerId && !state.visible) stop();
    if (peerId && state.visible && !running && !timer && activePane !== "ended") poll();
    $("term-swap").hidden = id === peerId;
  }

  function stop() {
    running?.abort();
    running = null;
    clearTimeout(timer);
    timer = null;
  }
  function resume(delay) {
    clearTimeout(timer);
    timer = setTimeout(() => { timer = null; poll(); }, delay);
  }
  async function poll() {
    if (!peerId || !current().visible || running || peer.hidden) return;
    const read = running = new AbortController(), id = peerId;
    const validRead = () => read === running && id === peerId && !read.signal.aborted && current().visible;
    try {
      const query = new URLSearchParams({offset, after_event:after, limit:65536, wait:peerRecord ? 8 : 0});
      const page = await api("sessions/" + encodeURIComponent(id) + "/observe?" + query, undefined, false, read.signal);
      if (!validRead() || page.session?.id !== id) return;
      const record = peerRecord = page.session, log = page.output;
      const gap = Boolean(log.gap || log.offset > offset);
      if (gap) display.reset();
      const flush = log.eof && (record.state !== "open" ||
        (!["checking","busy"].includes(record.shell?.state) && !record.shell?.active_operation));
      const projected = display.projectPage(log, flush, record.shell?.protocol === "posix-framed-v1");
      peerName.textContent = (record.state === "open" ? "只读 · " : "已断开 · ") + tabName(record);
      peerName.title = peerName.textContent;
      offset = log.next_offset;
      after = page.next_event ?? after;
      observer.render();
      await observer.write(projected.data, gap, projected.anchors);
      if (!validRead()) return;
      if (log.eof) observer.resumePosition();
      if (!log.eof || record.state === "open" || page.events?.length >= 100) resume(log.eof ? 40 : 0);
      else activePane = "ended";
    } catch (error) {
      if (validRead()) {
        peerName.textContent = "只读窗口暂时断开 · 正在重连";
        peerName.title = ctx.errorText(error);
        resume(3000);
      }
    } finally { if (running === read) running = null; }
  }
  function setAxis() {
    const width = panes.clientWidth, height = panes.clientHeight;
    const canStack = height >= 310;
    const canSplit = width >= 560 || width >= 460 && !canStack;
    const horizontal = canSplit && (side || !canStack);
    const axis = horizontal ? "side" : "stack";
    const toggle = $("term-axis");
    toggle.hidden = !canStack || !canSplit;
    fitRatio(horizontal ? width : height,horizontal);
    if (panes.dataset.axis === axis) return;
    panes.dataset.axis = axis;
    divider.setAttribute("aria-orientation",horizontal ? "vertical" : "horizontal");
    label(toggle,horizontal ? "上下分屏" : "左右分屏", horizontal ? "stack" : "split");
  }
  function fitRatio(extent,horizontal) {
    if (!extent) return;
    const edge = Math.min(50,Math.max(20,Math.ceil(100*(horizontal ? 226 : 126)/extent)));
    const percent = Math.max(edge,Math.min(100-edge,preferredRatio));
    if (divider.getAttribute("aria-valuemin") !== String(edge)) {
      divider.setAttribute("aria-valuemin",String(edge));
      divider.setAttribute("aria-valuemax",String(100-edge));
    }
    if (divider.getAttribute("aria-valuenow") !== String(percent)) {
      panes.style.setProperty("--term-ratio", percent + "%");
      divider.setAttribute("aria-valuenow",String(percent));
    }
  }
  function ratio(n) {
    if (!Number.isFinite(n)) return;
    preferredRatio = Math.max(20,Math.min(80,Math.round(n)));
    const horizontal = panes.dataset.axis === "side";
    fitRatio(horizontal ? panes.clientWidth : panes.clientHeight,horizontal);
  }
  function maximize(which) {
    panes.dataset.max = panes.dataset.max === which ? "" : which;
    const max = panes.dataset.max;
    label($("term-max"),max ? "还原分屏" : "放大观察窗",max ? "restore" : "focus");
    label(split,max ? "还原分屏" : "收起分屏",max ? "restore" : "split");
    if (max === "peer") {
      // A maximized observer is never a control surface for the obscured main pane.
      ctx.closeFinder();
      ctx.inspector.close(false);
      observation.append(peer);
      observation.showModal();
      $("term-max").focus({preventScroll:true});
    } else if (peer.parentElement === observation) {
      observation.close();
      panes.append(peer);
      // Reparenting the dialog contents drops focus onto the document. Keep
      // keyboard zoom on the observer when returning to the split view.
      if (!max) $("term-max").focus({preventScroll:true});
    }
    ctx.report();
    direct.scheduleFit();
    observer.scheduleFit();
  }
  function watch(id, flip = false) {
    if (observation.open) maximize("");
    stop();
    activePane = null;
    peerId = id;
    peerRecord = null;
    offset = after = 0;
    reversed = flip;
    display.reset();
    observer.reset(id);
    if (id && appearance) observer.preferences(appearance);
    panes.dataset.max = "";
    panes.classList.toggle("term-split",Boolean(id));
    panes.classList.toggle("term-reversed",Boolean(reversed));
    peer.hidden = divider.hidden = !id;
    split.setAttribute("aria-expanded",String(Boolean(id)));
    label(split,id ? "收起分屏" : "分屏","split");
    ctx.report();
    if (!id) { direct.scheduleFit(); return; }
    $("term-swap").hidden = current().id === id;
    label($("term-max"),"放大观察窗","focus");
    peerName.textContent = "正在读取…";
    setAxis();
    poll();
    window.rmgMotion?.reveal(peer,"surface");
  }
  let swapping = false;
  async function swap(focusTerminal = true) {
    const main = current().id, next = peerId;
    if (!main || !next || main === next || swapping) return;
    swapping = true;
    if (observation.open) maximize("");
    const origin = document.activeElement;
    try {
      if (await select(next) && current().id === next && peerId === next) {
        watch(main,!reversed);
        if (focusTerminal && !document.querySelector("dialog[open]") &&
            (document.activeElement === origin || document.activeElement === document.body)) direct.focus();
      }
    } finally { swapping = false; ctx.report(); }
  }
  function splitChoice() {
    if (panes.dataset.max) { maximize(""); return; }
    if (peerId) { watch(null); return; }
    const alternatives = items.filter(item => item.id !== current().id && item.state === "open");
    if (alternatives.length <= 1) watch(alternatives[0]?.id || current().id);
    else {
      const menu = popup(split,"选择旁边的会话");
      if (!menu) return;
      for (const item of alternatives) menu.append(button(tabName(item), () => {
        closePopup(); watch(item.id);
      }, "terminal", true));
    }
  }
  function step(direction) {
    const rows = visibleTabs();
    if (rows.length < 2) return;
    const i = rows.findIndex(item => item.id === current().id);
    choose(rows[(i + direction + rows.length) % rows.length].id);
  }
  const set = (id, glyph, fn) => {
    const field = $(id);
    label(field,field.getAttribute("aria-label"),glyph);
    field.addEventListener("click",fn);
  };
  set("term-list-toggle","list",() => { if (focused) focus(false); setList(!list); });
  set("term-focus","focus",() => focus(!focused));
  set("term-split","split",splitChoice);
  set("term-axis","stack",() => { side = !side; save("axis",side ? "side" : "stack"); setAxis(); });
  set("term-unsplit","close",() => {
    watch(null);
    split.focus({preventScroll:true});
  });
  set("term-max","focus",() => maximize("peer"));
  label($("term-swap"),"切到此会话","swap",true);
  $("term-swap").addEventListener("click", () => swap());
  // Shift+Escape leaves either terminal without closing the maximized
  // observer, transferring control, or reaching the hidden primary pane.
  $("term-peer-host").addEventListener("keydown", event => {
    if (event.shiftKey && event.key === "Escape" && !event.isComposing) {
      event.preventDefault();
      $("term-max").focus({preventScroll:true});
    }
  }, true);
  const resize = new ResizeObserver(() => { if (peerId) setAxis(); });
  resize.observe(panes);
  new ResizeObserver(() => revealTab(tabs.querySelector('[aria-selected="true"]'))).observe(tabs);
  $("term-peer-header").addEventListener("dblclick", event => {
    if (!event.target.closest("button")) maximize("peer");
  });
  $("term-tabs").addEventListener("dblclick", event => {
    if (peerId && !event.target.closest("button")) maximize("main");
  });
  divider.addEventListener("dblclick", () => ratio(50));
  divider.addEventListener("pointerdown", event => {
    if (event.button !== 0) return;
    divider.setPointerCapture(event.pointerId);
    panes.classList.add("term-resizing");
  });
  divider.addEventListener("pointermove", event => {
    if (!divider.hasPointerCapture(event.pointerId)) return;
    const rect = panes.getBoundingClientRect();
    const n = panes.dataset.axis === "side" ? (event.clientX - rect.left)/rect.width : (event.clientY - rect.top)/rect.height;
    ratio(n * 100);
  });
  divider.addEventListener("lostpointercapture", () => {
    panes.classList.remove("term-resizing");
    direct.scheduleFit(); observer.scheduleFit();
  });
  divider.addEventListener("keydown", event => {
    const by = {ArrowDown:5,ArrowRight:5,ArrowLeft:-5,ArrowUp:-5}[event.key];
    if (!by && event.key !== "Enter") return;
    event.preventDefault();
    ratio(by ? Number(divider.getAttribute("aria-valuenow")) + by : 50);
  });
  new MutationObserver(render).observe(layout,{attributes:true,attributeFilter:["data-session-screen"]});
  mobile.addEventListener("change", render);
  document.addEventListener("visibilitychange",render);
  document.addEventListener("rmg:view-changed",render);
  document.addEventListener("rmg:before-view-change", () => {
    stop();
    if (observation.open) maximize("");
    if (focused) focus(false);
  });
  window.addEventListener("pagehide",stop);
  $("term-view-tools").hidden = $("term-strip").hidden = false;
  $("session-search").addEventListener("keydown", event => {
    if (event.key === "Escape" && list && !event.target.value) { event.preventDefault(); setList(false); }
  });
  return {sessions, render, poll, focus, fullscreen, separate, splitChoice, step, choose, watch,
    viewed: main => {
      if (swapping) return [];
      const second = peerRecord && peerRecord.state !== "open" ? null : peerId;
      const ids = panes.dataset.max === "peer" ? [second] : panes.dataset.max === "main" ? [main] : [main,second];
      return [...new Set(ids.filter(Boolean))];
    },
    preferences(value) {
      appearance = {...appearance,...value};
      // A new split inherits the main font. Once open, each pane zooms locally.
      const {size,auto,...shared} = value;
      if (peerId && Object.keys(shared).length) observer.preferences(shared);
    },
    peerZoomSize: observer.zoomSize, zoomPeer: value => observer.preferences(value),
    list:() => visibleTabs(), tabName, isFocused:() => focused,
    showList:() => { if (focused) focus(false); setList(true); },
    hideList:() => { if (list) setList(false); },
    activeTab:() => tabs.querySelector('[aria-selected="true"]'),
    last:rows => {
      const id = loadPreference("last",null);
      return valid(id) && !hidden.has(id) && rows.some(row => row.id === id && row.state === "open") ? id : null;
    },
    activeMenu:() => { const row = visibleTabs().find(item => item.id === current().id);
      if (row) tabMenu(row,tabs.querySelector('[aria-selected="true"]')); },
    maximize: () => { if (peerId) maximize("main"); }, peer:() => peerId,
    copyPeer:() => observer.getSelection()};
};
