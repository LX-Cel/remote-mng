"use strict";

window.rmgTerminalWorkspace = function (ctx) {
  const {$, el, icon, label, button, input, setting, options, check, loadPreference, save, modal, copy, privateText, status} = window.rmgTerminalKit;
  const {direct, api, current, dashboard} = ctx;
  const layout = document.querySelector(".session-layout");
  const {min, max, defaultSize} = rmgTerminalZoom;
  const clampSize = size => Math.max(min, Math.min(max, Math.round(size)));
  const prefs = {size:defaultSize, line:1.15, stamps:true, font:"consolas", theme:"midnight", cursor:"block", blink:true,
    auto:true, autoCopy:false, notify:false, shortcuts:{}, ...loadPreference("appearance",{})};
  const fonts = {
    consolas:"Consolas, 'DejaVu Sans Mono', 'Microsoft YaHei UI', 'PingFang SC', 'Noto Sans Mono CJK SC', monospace",
    system:"ui-monospace, 'SFMono-Regular', Menlo, 'Cascadia Mono', 'Microsoft YaHei UI', 'PingFang SC', 'Noto Sans Mono CJK SC', monospace",
    cascadia:"'Cascadia Code', 'Cascadia Mono', 'Liberation Mono', 'Microsoft YaHei UI', 'PingFang SC', 'Noto Sans Mono CJK SC', monospace",
    monaco:"Monaco, Menlo, 'Courier New', 'Microsoft YaHei UI', 'PingFang SC', 'Noto Sans Mono CJK SC', monospace",
  };
  const palettes = {
    midnight:rmgTerminalTheme,
    graphite:{...rmgTerminalTheme, background:"#1b1c1f", foreground:"#ececed",cursor:"#b9d8ff",cursorAccent:"#17181b",
      selectionBackground:"#404754",black:"#282830",blue:"#86bbff",green:"#8fd5ae"},
    paper:{background:"#f8f9fb", foreground:"#202532",cursor:"#0063ba",cursorAccent:"#fff",selectionBackground:"#c3ddfc",
      black:"#20232a",red:"#ae292a",green:"#146539",yellow:"#8f5200",blue:"#0a56ac",magenta:"#8b3799",
      cyan:"#045c76",white:"#596474",brightBlack:"#5f6874",brightRed:"#bd1826",brightGreen:"#017339",
      brightYellow:"#8d5d09",brightBlue:"#005bd1",brightMagenta:"#992caf",brightCyan:"#007680",brightWhite:"#161621"},
  };
  const dark = matchMedia("(prefers-color-scheme: dark)");
  const coarse = matchMedia("(pointer:coarse), (max-width:700px)");
  const isMac = /Mac|iPhone|iPad/.test(navigator.platform);
  const mainKey = isMac ? "⌘" : "Ctrl";
  let popupElement, popupOpener, reposition, toastTimer, dragging = false;
  let lastOp, seenAt = 0, lastEvent = 0;
  const float = $("term-toast");
  function flash(message, bad = false) {
    clearTimeout(toastTimer);
    if (!current().visible) return;
    float.textContent = message;
    float.classList.toggle("term-warning", bad);
    float.hidden = false;
    window.rmgMotion?.reveal(float,"status");
    toastTimer = setTimeout(() => { float.hidden = true; },bad ? 4800 : 1800);
  }
  async function copyText(value, report = true) {
    const copied = await copy(value);
    if (report) flash(copied ? "已复制" : "无法访问剪贴板，请选中文字后复制。", !copied);
  }
  function closePopup(focus = false) {
    if (!popupElement) return;
    if (popupElement.contains(reader)) {
      reader.hidden = true;
      $("session-terminal-hint").append(reader);
    }
    popupElement.remove();
    popupOpener?.setAttribute("aria-expanded","false");
    if (focus) popupOpener?.focus({preventScroll:true});
    popupElement = popupOpener = null;
    reposition?.disconnect();
    reposition = null;
  }
  function popup(opener, name, point = null, force = false) {
    const same = popupOpener === opener && popupElement;
    closePopup();
    ctx.closeFinder();
    if (same && !force && !point) return null;
    const panel = popupElement = el("section",null,"term-pop");
    popupOpener = opener;
    panel.setAttribute("role","group");
    panel.setAttribute("aria-label",name);
    opener?.setAttribute("aria-expanded","true");
    document.body.append(panel);
    const place = () => {
      if (!panel.isConnected) return;
      const rect = point ? {left:point.clientX,top:point.clientY,bottom:point.clientY} : opener.getBoundingClientRect();
      const x = Math.min(rect.left,innerWidth - panel.offsetWidth - 8);
      const y = rect.bottom + panel.offsetHeight + 12 < innerHeight ? rect.bottom + 4 : rect.top - panel.offsetHeight - 4;
      panel.style.left = Math.max(8,x) + "px";
      panel.style.top = Math.max(8,Math.min(y,innerHeight - panel.offsetHeight - 8)) + "px";
    };
    reposition = new ResizeObserver(place);
    reposition.observe(panel);
    reposition.observe(document.documentElement);
    queueMicrotask(() => {
      place();
      if (!panel.isConnected) return;
      window.rmgMotion?.reveal(panel,"surface");
      if (!panel.contains(document.activeElement)) panel.querySelector("button:not(:disabled),input,select")?.focus({preventScroll:true});
    });
    panel.addEventListener("keydown",event => {
      if (!event.target.matches("button") || !["ArrowUp","ArrowDown"].includes(event.key)) return;
      event.preventDefault();
      const controls = [...panel.querySelectorAll("button:not(:disabled)")];
      controls[(controls.indexOf(event.target) + (event.key === "ArrowUp" ? -1 : 1) + controls.length) % controls.length]?.focus();
    });
    return panel;
  }
  document.addEventListener("pointerdown", event => {
    if (popupElement && !popupElement.contains(event.target) && !popupOpener?.contains(event.target)) closePopup();
  }, true);
  document.addEventListener("focusin", event => {
    if (popupElement && !popupElement.contains(event.target) && !popupOpener?.contains(event.target)) closePopup();
  });
  window.addEventListener("resize", () => { if (popupElement && !popupElement.matches(":focus-within")) closePopup(); });
  document.addEventListener("rmg:before-view-change", () => closePopup());
  function call(action, params, signal) { return api("terminal/" + action, params, false, signal); }
  Object.assign(ctx,{flash,copyText,popup,closePopup,call});
  const panes = ctx.panes = window.rmgTerminalPanes(ctx);
  const editor = ctx.editor = window.rmgTerminalEditor(ctx);
  const inspector = ctx.inspector = window.rmgTerminalInspector(ctx);
  const stamps = window.rmgTerminalStamps(ctx);
  const styleButton = $("term-type");
  const sizeLabel = el("span");
  styleButton.replaceChildren(icon("type"),sizeLabel);
  direct.setFontListener(showSize);
  const reader = $("session-screen-reader").closest("label");
  reader.classList.add("term-reader");
  reader.hidden = true;
  function apply(write = true) {
    prefs.size = clampSize(Number(prefs.size) || defaultSize);
    if (![1,1.15,1.3,1.5].includes(Number(prefs.line))) prefs.line = 1;
    if (!Object.hasOwn(fonts,prefs.font)) prefs.font = "consolas";
    if (!["block","bar","underline"].includes(prefs.cursor)) prefs.cursor = "block";
    const theme = prefs.theme === "auto" ? (dark.matches ? "graphite" : "paper") :
      Object.hasOwn(palettes, prefs.theme) ? prefs.theme : "midnight";
    const value = {size:prefs.size, line:Number(prefs.line), font:fonts[prefs.font], theme:palettes[theme],
      cursor:prefs.cursor, blink:prefs.blink === true, auto:prefs.auto !== false};
    stamps.show(prefs.stamps !== false);
    direct.preferences(value);
    panes.preferences(value);
    layout.dataset.termTheme = theme;
    layout.style.setProperty("--term-bg", value.theme.background);
    layout.style.setProperty("--term-fg", value.theme.foreground);
    layout.style.setProperty("--term-font", value.font);
    showSize(direct.zoomSize());
    if (write && !save("appearance",prefs)) flash("设置仅在当前窗口生效。");
  }
  function showSize(size) {
    const text = String(size);
    if (sizeLabel.textContent !== text) {
      sizeLabel.textContent = text;
      styleButton.title = "终端显示设置 · " + text + " px";
      styleButton.setAttribute("aria-label",styleButton.title);
    }
    if (popupOpener !== styleButton) return;
    const number = $("term-size-value");
    if (number && number.textContent !== text + " px") {
      number.textContent = text + " px";
      number.setAttribute("aria-label","还原字号，当前 " + text + " px");
      // Keep the keyboard in the settings panel when it reaches a limit.
      $("term-smaller").setAttribute("aria-disabled",String(size <= min));
      $("term-larger").setAttribute("aria-disabled",String(size >= max));
    }
  }
  function zoomSize(peer) {
    return peer ? panes.peerZoomSize() : direct.zoomSize();
  }
  function zoom(amount, peer = false) {
    const before = zoomSize(peer);
    const size = amount === 0 ? defaultSize : clampSize(before + amount);
    if (amount && size === before) return;
    const value = {size,auto:amount === 0};
    if (peer) return panes.zoomPeer(value);
    Object.assign(prefs,value);
    direct.preferences(value);
    panes.preferences(value);
    if (amount) showSize(size);
    save("appearance",prefs);
  }
  function typography() {
    const menu = popup(styleButton,"终端显示设置");
    if (!menu) return;
    menu.classList.add("term-style");
    bindWheel(menu);
    const adjust = amount => event => {
      if (event.currentTarget.getAttribute("aria-disabled") !== "true") zoom(amount);
    };
    const number = button("还原字号",adjust(0)), smaller = button("减小字号",adjust(-1),"minus");
    const larger = button("增大字号",adjust(1),"plus");
    smaller.id = "term-smaller"; larger.id = "term-larger"; number.id = "term-size-value";
    for (const [control,key] of [[smaller,"-"],[number,"0"],[larger,"="]]) {
      control.title += " · " + mainKey + "+" + key;
      control.setAttribute("aria-keyshortcuts",(isMac ? "Meta" : "Control") + "+" + key);
    }
    const group = el("div",null,"term-zoom");
    group.append(smaller,number,larger);
    const sizeRow = el("div",null,"term-setting");
    sizeRow.setAttribute("role","group");
    sizeRow.setAttribute("aria-label","字号");
    sizeRow.append(el("span","字号"),group);
    function set(key,value) {
      prefs[key] = value;
      apply();
    }
    reader.hidden = false;
    menu.append(sizeRow,
      options("字体",[["consolas","Consolas"],["system","系统等宽"],["cascadia","Cascadia"],["monaco","Monaco"]],prefs.font,v => set("font",v)),
      options("行距",[[1,"紧凑"],[1.15,"常规"],[1.3,"舒展"],[1.5,"宽松"]],prefs.line,v => set("line",Number(v))),
      options("配色",[["midnight","深海"],["graphite","石墨"],["paper","浅色"],["auto","跟随系统"]],prefs.theme,v => set("theme",v)),
      options("光标",[["block","方块"],["bar","竖线"],["underline","下划线"]],prefs.cursor,v => set("cursor",v)),
      check("光标闪烁",prefs.blink,v => set("blink",v)),reader,
      check("行内命令状态",prefs.stamps,v => set("stamps",v)),
      check("选中自动复制",prefs.autoCopy,v => set("autoCopy",v)),
      check("后台完成提醒",prefs.notify,async v => {
        if (!v) { set("notify",false); return; }
        try {
          if (await Notification.requestPermission() === "granted") { set("notify",true); return; }
        } catch {}
        menu.querySelector('[aria-label="后台完成提醒"]').checked = false;
        flash("未获得通知权限。",true);
      }),button("键盘快捷键", () => { closePopup(); shortcuts(); },"keyboard",true));
    showSize(direct.zoomSize());
  }
  function notify(record, text) {
    if (!prefs.notify || !document.hidden || !("Notification" in window) || Notification.permission !== "granted") return;
    try {
      const note = new Notification("remote-mng", {body:text,tag:"rmg-terminal-" + record.id,silent:true});
      note.onclick = () => { window.focus(); note.close(); };
    } catch { /* Some mobile browsers require a service worker. */ }
  }
  const shortcutMap = {
    palette:["搜索操作、设备和任务","Shift+P",() => palette(),"search"],
    search:["搜索终端输出","Shift+F",() => inspector.toggle("output"),"search"],
    blocks:["查看命令块","Shift+B",() => inspector.toggle("blocks"),"blocks"],
    edit:["写命令","Shift+E",() => editor.toggle(),"terminal"],
    history:["搜索历史命令","Shift+H",() => editor.history(),"history"],
    split:["切换分屏","Shift+D",() => panes.splitChoice(),"split"],
    focus:["切换专注模式","Shift+L",() => panes.focus(!panes.isFocused()),"focus"],
    next:["下一个标签","Shift+ArrowRight",() => panes.step(1),"right"],
    prev:["上一个标签","Shift+ArrowLeft",() => panes.step(-1),"back"],
    clear:["清空本地屏幕","Shift+K",() => clear(),"clear"]
  };
  if (!prefs.shortcuts || typeof prefs.shortcuts !== "object" || Array.isArray(prefs.shortcuts)) prefs.shortcuts = {};
  const reserved = new Set(["Shift+C","Shift+V","Shift+W","Shift+T","Shift+N","Shift+Q","Shift+R","Shift+I","Shift+J"]);
  function shortcut(id) {
    const custom = prefs.shortcuts[id];
    return custom === "" || (/^(?:Shift|Alt)\+[A-Z]$/.test(custom) && !reserved.has(custom)) ? custom : shortcutMap[id][1];
  }
  function displayShortcut(id) { return shortcut(id) ? mainKey + "+" + shortcut(id) : "无"; }
  function shortcuts() {
    const dialog = modal("键盘快捷键","term-shortcuts");
    const info = el("p",mainKey + " 与 Shift 或 Alt 加字母更改快捷键，退格键取消绑定。","small");
    const message = el("p","","term-warning");
    message.setAttribute("role","status");
    const fields = new Map();
    function refresh() {
      for (const [id,box] of fields) box.value = displayShortcut(id);
      const hint = $("term-palette-open").querySelector("kbd");
      hint.hidden = !shortcut("palette");
      hint.textContent = displayShortcut("palette");
      save("appearance",prefs);
      message.textContent = "";
    }
    dialog.append(el("p", "字号　" + mainKey + " + 滚轮　·　放大 " + mainKey + "+=　缩小 " + mainKey +
      "+-　还原 " + mainKey + "+0","small"),info,message);
    for (const [id,[title]] of Object.entries(shortcutMap)) {
      const box = input(title);
      box.readOnly = true;
      box.addEventListener("keydown",event => {
        if (["Tab","Escape","Shift","Alt","Control","Meta"].includes(event.key) || event.isComposing) return;
        event.preventDefault();
        if (["Delete","Backspace"].includes(event.key)) { prefs.shortcuts[id] = ""; refresh(); return; }
        const next = combo(event);
        if (!/^(?:Shift|Alt)\+[A-Z]$/.test(next) || reserved.has(next)) {
          message.textContent = "请换一个组合，避免占用系统或终端按键。"; return;
        }
        const conflict = Object.keys(shortcutMap).find(key => key !== id && shortcut(key) === next);
        if (conflict) { message.textContent = "已用于「" + shortcutMap[conflict][0] + "」。"; return; }
        prefs.shortcuts[id] = next;
        refresh();
      });
      fields.set(id, box);
      dialog.append(setting(title,box));
    }
    dialog.append(button("恢复默认", () => { prefs.shortcuts = {}; refresh(); },"refresh",true));
    refresh();
    dialog.showModal();
  }

  function palette() {
    closePopup();
    if (document.querySelector("dialog[open]")) return;
    const dialog = modal("快速访问","term-palette");
    const box = input("搜索操作、设备和任务","search");
    box.placeholder = "搜索操作、设备、标签和常用任务";
    const results = el("div",null,"term-results");
    box.setAttribute("role","combobox");
    box.setAttribute("aria-expanded","true");
    box.setAttribute("aria-controls","term-palette-results");
    results.id = "term-palette-results";
    results.setAttribute("role","listbox");
    const general = [];
    const add = (name,fn,glyph,hint = "") => general.push({name, fn, glyph, hint});
    const terminal = current().visible && current().id;
    if (terminal) {
      const connected = current().record?.state === "open";
      for (const [id,[name,,fn,glyph]] of Object.entries(shortcutMap)) {
        if (!connected && ["edit","history"].includes(id)) continue;
        if (!["palette","clear"].includes(id)) add(name,fn,glyph,displayShortcut(id));
      }
      add("终端显示设置",typography,"type");
      add("交接时间线",() => inspector.toggle("timeline"),"timeline");
      add("在新窗口打开",() => panes.separate(),"window");
      if (!direct.alternate()) add("清空本地屏幕",clear,"clear");
      if (ctx.hasInputs()) add("查找 Agent 输入",findInput,"history");
      add("会话信息",() => $("session-options-open").click(),"info");
      if (!$("session-agent-analyze").hidden) add("让 Agent 分析",() => $("session-agent-analyze").click(),"agent");
      if (!$("session-save-command").hidden) add("保存命令",() => $("session-save-command").click(),"mark");
    }
    for (const row of window.rmgExtensions?.actions("workspace.actions") || []) {
      add(row.title, () => window.rmgExtensions.open(row, {}), "right", row.extension);
    }
    if (terminal) for (const row of window.rmgExtensions?.actions("terminal.actions") || []) {
      add(row.title, () => window.rmgExtensions.open(row, {session_id:terminal}), "terminal", row.extension);
    }
    add("键盘快捷键",shortcuts,"keyboard");
    add("新建终端",async () => {
      if (current().view === "sessions" || await ctx.navigate("sessions")) $("session-open-picker").click();
    },"plus");
    for (const tab of document.querySelectorAll(".workspace-nav [data-view]")) {
      add(tab.textContent.trim(),() => tab.click(),"right","页面");
    }
    for (const row of panes.list()) add(panes.tabName(row),() => panes.choose(row.id),"terminal","会话");
    for (const device of ctx.devices()) add(device.name,() => ctx.showDevice(device.name),"settings","设备");
    let flows = [], selected = 0, revision = 0, wait;
    function move(index) {
      const rows = results.children;
      if (!rows.length) { box.removeAttribute("aria-activedescendant"); return; }
      rows[selected]?.setAttribute("aria-selected","false");
      selected = (index + rows.length) % rows.length;
      rows[selected].setAttribute("aria-selected","true");
      rows[selected].scrollIntoView({block:"nearest"});
      box.setAttribute("aria-activedescendant",rows[selected].id);
    }
    function draw() {
      const term = box.value.toLowerCase().trim();
      const choices = [...general.filter(row => (row.name + " " + row.hint).toLowerCase().includes(term)), ...flows];
      const chosen = results.children[selected]?.textContent;
      const entries = choices.slice(0,80).map((row,index) => {
        const entry = button(row.name,() => {
          dialog.close();
          if (dashboard.hasToken()) row.fn();
        }, row.glyph, true);
        entry.id = "term-option-" + index;
        entry.tabIndex = -1;
        entry.setAttribute("role","option");
        entry.setAttribute("aria-selected","false");
        if (row.hint) entry.append(el("small",row.hint));
        return entry;
      });
      results.replaceChildren(...entries);
      results.classList.toggle("is-empty", !entries.length);
      move(Math.max(0,entries.findIndex(entry => entry.textContent === chosen)));
    }
    function filter() {
      const id = ++revision, query = box.value.trim();
      clearTimeout(wait); selected = 0; flows = []; draw();
      wait = setTimeout(async () => {
        if (!dialog.open || !dashboard.hasToken()) return;
        try {
          const result = await api("workflows/list",{summary:true,offset:0,limit:16,query});
          if (!dialog.open || id !== revision) return;
          flows = (result.workflows || []).map(row => ({name:row.name,glyph:"guide",hint:"常用任务",
            fn:() => window.rmgTerminalGuide({workflow_id:row.id})}));
          draw();
        } catch { /* Action and device search remain available offline. */ }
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
    filter(); box.focus();
  }
  function combo(event) {
    if (!(isMac ? event.metaKey && !event.ctrlKey : event.ctrlKey && !event.metaKey) ||
        event.getModifierState?.("AltGraph") || event.isComposing) return "";
    const key = /^Key[A-Z]$/.test(event.code) ? event.code.slice(-1) : event.key;
    return (event.shiftKey ? "Shift+" : "") + (event.altKey ? "Alt+" : "") + key;
  }
  function clear() {
    if (direct.clearLocal()) flash("已清空本地屏幕，记录仍可搜索。");
    else flash("请先退出全屏应用。",true);
  }
  function take(event) { event.preventDefault(); event.stopImmediatePropagation(); }
  document.addEventListener("keydown", event => {
    if (event.isComposing || event.keyCode === 229 || event.defaultPrevented || !dashboard.hasToken()) return;
    if (popupElement && event.key === "Escape") { take(event); closePopup(true); return; }
    const dialog = document.querySelector("dialog[open]");
    const inObserver = $("term-peer").contains(event.target);
    if (dialog && !(inObserver && dialog.classList.contains("term-observation"))) return;
    if ((event.ctrlKey || event.metaKey) && !event.altKey && ["+","=","-","0"].includes(event.key)) {
      const state = current();
      const settings = popupOpener === styleButton && popupElement?.contains(event.target);
      if (state.visible && state.id && (settings || layout.contains(event.target) || event.target === document.body)) {
        take(event);
        zoom(event.key === "0" ? 0 : event.key === "-" ? -1 : 1, inObserver);
      }
      return;
    }
    if (dialog) return;
    const key = combo(event);
    if (key && key === shortcut("palette")) { take(event); if (!event.repeat) palette(); return; }
    const state = current();
    if (!state.visible || !state.id || !layout.contains(event.target) && event.target !== document.body) return;
    const raw = $("session-terminal").contains(event.target);
    const editing = !raw && (["INPUT","TEXTAREA","SELECT"].includes(event.target.tagName) || event.target.isContentEditable);
    if (event.key === "Escape" && !raw && !editing && !event.shiftKey && !event.altKey && !event.metaKey && !event.ctrlKey) {
      if (inspector.isOpen()) { take(event); inspector.close(); }
      else if (panes.isFocused() && !document.fullscreenElement) { take(event); panes.focus(false); }
      return;
    }
    if (!key || editing) return;
    if (key === "Shift+C") {
      const value = direct.getSelection() || panes.copyPeer();
      if (value) { take(event); copyText(value); }
      return;
    }
    if (key === "Shift+V" && state.owns && raw) { take(event); paste(event); return; }
    const found = Object.keys(shortcutMap).find(id => shortcut(id) === key);
    if (found) {
      take(event);
      if (!event.repeat || ["next","prev"].includes(found)) shortcutMap[found][2]();
    }
  },true);
  async function paste(event) {
    const initial = current();
    if (!event.isTrusted || !initial.owns || initial.busy || !initial.record) return;
    let value;
    try { value = await navigator.clipboard.readText(); }
    catch { flash("无法读取剪贴板，请用系统粘贴快捷键。",true); return; }
    const state = current();
    if (state.id !== initial.id || !state.visible || !state.owns || state.record?.control_changed_at !== initial.record.control_changed_at ||
        state.record.input_generation !== initial.record.input_generation || state.record.cursor !== initial.record.cursor) {
      flash("终端状态已变化，未粘贴。",true); return;
    }
    if (!value || editor.reviewPaste(event,value)) return;
    if (!direct.inject(event,value,true)) flash("输入未发送，请先核对终端状态。",true);
  }
  function detect(event) {
    const row = direct.lineAt(event);
    if (!row) return null;
    for (const match of row.text.matchAll(/(?:https?:\/\/|(?:\.{0,2}|~)\/)[^\s<>"'|]+/gu)) {
      if (match.index > 0 && !/[\s(=:\[]/.test(row.text[match.index-1])) continue;
      if (match.index > row.index || match.index + match[0].length <= row.index) continue;
      const text = match[0].replace(/[.,;:!?)\]}，。；）]+$/u,"");
      if (!text || privateText(text)) continue;
      if (!text.startsWith("http")) return {text,path:true};
      try {
        const url = new URL(text);
        if (!url.username && !url.password && ["http:","https:"].includes(url.protocol)) return {text,url};
      } catch {}
    }
    return null;
  }
  function findInput() {
    const id = current().id;
    // Finish closing the menu before opening the keyboard-accessible finder.
    requestAnimationFrame(() => {
      if (current().visible && current().id === id && ctx.hasInputs()) ctx.showInputs();
    });
  }
  function showMenu(node, event, context = false) {
    const panel = popup(node,"终端操作",context ? event : null);
    if (!panel) return;
    const action = (name,glyph,fn,shortcutId) => {
      const item = button(name, ev => { closePopup(); fn(ev); },glyph,true);
      if (shortcutId) item.append(el("small",displayShortcut(shortcutId)));
      panel.append(item);
    };
    const addDivider = () => panel.append(el("hr"));
    if (context) {
      const text = direct.getSelection();
      const hit = detect(event);
      if (text) {
        action("复制","copy",() => copyText(text));
        if (!privateText(text) && text.length <= 256 && !text.includes("\n")) {
          action("搜索选中内容","search",() => inspector.search(text));
        }
        if (!$("session-agent-analyze").hidden && !privateText(text)) {
          action("分析选中内容","agent",() => window.rmgAgentRuns.open({intent:"terminal",selection:text,
            label:current().record?.target,refs:{session_id:current().id}}));
        }
      }
      if (current().owns) action("粘贴","edit",paste);
      action("全选","list",() => direct.selectAll());
      if (hit) {
        action(hit.path ? "复制文件路径" : "复制链接","copy",() => copyText(hit.text));
        if (hit.url) action("打开 " + hit.url.host,"window",() => window.open(hit.url.href,"_blank","noopener,noreferrer"));
      }
      addDivider();
      if (current().record?.state === "open") action("写命令","terminal",() => editor.open(),"edit");
      action("搜索输出","search",() => inspector.toggle("output"),"search");
    } else {
      action("快速访问","command",palette,"palette");
      const activeSession = current().id;
      if (activeSession) for (const row of window.rmgExtensions?.actions("terminal.actions") || []) {
        action(row.title, "terminal", () => window.rmgExtensions.open(row, {session_id:activeSession}));
      }
      action("选择设备新建终端…","terminal",() => ctx.openPicker());
      action("设置标签","pin",panes.activeMenu);
      action("在新窗口打开","window",() => panes.separate());
      action(panes.peer() ? "收起分屏" : "分屏","split",panes.splitChoice,"split");
      if (panes.peer()) action("切换主窗大小","restore",panes.maximize);
      if (document.fullscreenEnabled) action(document.fullscreenElement ? "退出全屏" : "全屏","focus",panes.fullscreen);
      addDivider();
      if (ctx.hasInputs()) action("查找 Agent 输入","history",findInput);
      action("交接时间线","timeline",() => inspector.toggle("timeline"));
      if (!$("session-activities").hidden) action("查看设备执行记录","history",() => $("session-activities").click());
      if (!$("session-agent-analyze").hidden && !$("session-agent-analyze").getClientRects().length) {
        action("让 Agent 分析","agent",() => $("session-agent-analyze").click());
      }
      if (!$("session-save-command").hidden) action("保存命令","mark",() => $("session-save-command").click());
      action("键盘快捷键","keyboard",shortcuts);
    }
    if (!direct.alternate()) action("清空本地屏幕","clear",clear,"clear");
  }
  const host = $("session-terminal");
  host.addEventListener("contextmenu",event => {
    if (event.shiftKey || !current().visible) return;
    event.preventDefault();
    showMenu(host,event,true);
  });
  host.addEventListener("pointerdown", event => { if (event.isTrusted && event.button === 0) dragging = true; });
  window.addEventListener("pointerup",() => {
    if (!dragging) return;
    const text = direct.getSelection();
    dragging = false;
    if (text && prefs.autoCopy && !privateText(text)) copyText(text,false);
  });
  window.addEventListener("pointercancel",() => { dragging = false; });
  function bindWheel(surface, peer = false) {
    let pixels = 0, lastWheel = 0;
    surface.addEventListener("wheel",event => {
      if (!(event.ctrlKey || event.metaKey) || !event.deltaY) return;
      take(event);
      // Preserve discrete wheel ticks. Accumulate the small fractional events
      // from a precision trackpad without dropping a quick change of direction.
      const delta = event.deltaY;
      if (event.timeStamp - lastWheel > 160 || pixels * delta < 0) pixels = 0;
      lastWheel = event.timeStamp;
      if (!event.deltaMode && Math.abs(delta) < 8) {
        pixels += delta;
        if (Math.abs(pixels) < 8) return;
      }
      pixels = 0;
      zoom(delta < 0 ? 1 : -1, peer);
    },{capture:true,passive:false});
  }
  function bindZoom(surface, peer) {
    bindWheel(surface,peer);
    let pinch;
    const distance = ([a,b]) => Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);
    surface.addEventListener("touchstart",event => {
      const touches = event.touches;
      pinch = touches.length === 2 && [...touches].every(t => surface.contains(t.target))
        ? {distance:distance(touches),size:zoomSize(peer)} : null;
    },{passive:true});
    surface.addEventListener("touchmove",event => {
      if (!pinch?.distance || event.touches.length !== 2) return;
      take(event);
      const next = clampSize(pinch.size * distance(event.touches) / pinch.distance);
      const amount = next - zoomSize(peer);
      if (amount) zoom(amount,peer);
    },{capture:true,passive:false});
    for (const name of ["touchend","touchcancel"]) surface.addEventListener(name,() => { pinch = null; });
  }
  bindZoom(host,false);
  bindZoom($("term-peer-host"),true);
  bindWheel(styleButton);

  const keys = $("term-keys");
  let ctrl = false;
  const modifier = button("Ctrl", () => {
    ctrl = !ctrl;
    modifier.setAttribute("aria-pressed",String(ctrl));
    direct.focus();
  });
  function clearCtrl() { ctrl = false; modifier.setAttribute("aria-pressed","false"); }
  clearCtrl();
  keys.append(modifier);
  for (const [name,value] of [["Esc","\x1b"],["Tab","\t"],["↑","\x1b[A"],["↓","\x1b[B"],["←","\x1b[D"],["→","\x1b[C"],
    ["Home","\x1b[H"],["End","\x1b[F"],["Ctrl+C","\x03"]]) {
    const key = button(name, event => {
      clearCtrl();
      if (!direct.inject(event,value)) flash("请先核对当前控制权，按键未发送。",true);
    });
    keys.append(key);
  }
  keys.addEventListener("pointerdown", event => {
    if (event.target.closest("button")) event.preventDefault();
  });
  function chord(event,value) {
    if (!ctrl || !host.contains(event.target)) return;
    clearCtrl();
    if (!event.isTrusted || !/^[A-Za-z]$/.test(value)) return;
    take(event);
    direct.inject(event,String.fromCharCode(value.toUpperCase().charCodeAt(0) - 64));
  }
  host.addEventListener("keydown",event => {
    if (!event.isComposing && event.key.length === 1) chord(event,event.key);
  },true);
  host.addEventListener("beforeinput",event => {
    if (!event.isComposing && event.cancelable) chord(event,event.data || "");
  },true);
  function toolbar() {
    const hint = el("kbd",displayShortcut("palette"));
    hint.hidden = !shortcut("palette");
    label($("term-palette-open"),"快速访问","search",true).append(hint);
    $("term-palette-open").hidden = false;
    $("term-palette-open").addEventListener("click", palette);
    label($("term-more"),"更多终端操作","more");
    $("term-more").addEventListener("click",event => showMenu(event.currentTarget,event));
    for (const [id,glyph,text] of [["term-compose","terminal","写命令"],["term-blocks","blocks","命令块"],
      ["term-search","search","搜索输出"],["session-agent-analyze","agent","让 Agent 分析"]]) {
      label($(id),text,glyph,true);
      if (id.startsWith("term-")) $(id).hidden = false;
    }
    $("term-compose").addEventListener("click", () => editor.toggle());
    $("term-blocks").addEventListener("click", () => inspector.toggle("blocks"));
    $("term-search").addEventListener("click", () => inspector.toggle("output"));
    $("session-find-button").hidden = true;
    styleButton.hidden = false;
    styleButton.addEventListener("click",typography);
    dark.addEventListener("change",() => { if (prefs.theme === "auto") apply(false); });
    apply(false);
  }
  function render() {
    const {record,owns,id,visible} = current();
    panes.render();
    if (visible && id) {
      keys.hidden = !coarse.matches || !owns || editor.isOpen();
      if (!owns) clearCtrl();
      editor.render();
      $("term-compose").hidden = record?.state !== "open";
    }
  }
  let watchTimer;
  async function watchHidden() {
    const initial = current();
    if (!document.hidden || !initial.id || !prefs.notify || !dashboard.hasToken() || initial.record?.state !== "open") return;
    try {
      const value = await call("blocks",{session_id:initial.id,limit:6});
      if (!document.hidden || current().id !== initial.id) return;
      for (const item of value.blocks) {
        if (item.finished_at > seenAt && (item.state !== "succeeded" || item.finished_at - item.started_at >= 10)) {
          notify(initial.record,"共享终端命令" + status(item) + "，请核对原始记录。");
          seenAt = item.finished_at;
          break;
        }
      }
      const session = await api("sessions/" + encodeURIComponent(initial.id));
      if (current().id !== initial.id || !document.hidden) return;
      if (session.state !== "open" || session.handoff?.requests?.length > (initial.record.handoff?.requests?.length || 0)) {
        notify(initial.record,session.state !== "open" ? "终端已断开。" : "有对话等待交接。");
        return;
      }
    } catch { /* Alerts never replace observation or request recovery. */ }
    if (document.hidden) watchTimer = setTimeout(watchHidden,8000);
  }
  document.addEventListener("visibilitychange", () => {
    clearTimeout(watchTimer);
    if (document.hidden && prefs.notify) {
      seenAt = Date.now() / 1000;
      watchTimer = setTimeout(watchHidden,5000);
    }
  });
  function changing() {
    dragging = false;
    stamps.reset();
    float.hidden = true;
    clearCtrl();
    closePopup();
    editor.changing();
    inspector.close(false);
    lastOp = null;
    lastEvent = 0;
  }
  function observe(record, log, events) {
    const relevant = events.filter(row => row.sequence > lastEvent);
    if (relevant.length) lastEvent = relevant.at(-1).sequence;
    const receipt = relevant.findLast(row => row.command_receipt)?.command_receipt;
    if (receipt) lastOp = receipt;
    const flag = $("term-blocks");
    if (receipt || !lastOp) {
      const text = lastOp ? status(lastOp) : "";
      if (flag.dataset.result !== text) {
        flag.querySelector("small")?.remove();
        if (text) flag.append(el("small",text));
        flag.dataset.result = text;
        flag.dataset.commandTone = lastOp?.state || "";
        if (text) window.rmgMotion?.reveal(flag.lastElementChild,"status");
      }
    }
    stamps.observe(relevant);
    inspector.observe(record,log,relevant);
    editor.observe(record,relevant);
  }
  toolbar();
  coarse.addEventListener("change",render);
  window.addEventListener("pagehide", () => clearTimeout(watchTimer));
  document.addEventListener("rmg:check-console-lock",event => {
    if (editor.unfinished()) event.detail.dirty = true;
  });
  document.addEventListener("rmg:console-lock",() => {
    stamps.reset(); closePopup(); editor.reset(); inspector.close(false); panes.watch(null);
  });
  queueMicrotask(() => {
    // Restoring a read locator must survive a subsequent wide → narrow resize.
    if (current().id) layout.dataset.sessionScreen = "detail";
    render();
  });
  return {sessions:panes.sessions, last:panes.last, showList:panes.showList, viewed:panes.viewed, changing, render, observe, reviewPaste:editor.reviewPaste,
    pending:editor.pending, sending:editor.sending, unfinished:editor.unfinished};
};
