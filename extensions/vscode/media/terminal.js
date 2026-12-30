(() => {
  "use strict";
  const api = acquireVsCodeApi();
  const $ = id => document.getElementById(id);
  const screen = $("screen"), primary = $("main"), feedback = $("note");
  const value = (key, fallback) => getComputedStyle(document.body).getPropertyValue("--vscode-" + key).trim() || fallback;
  const colors = () => ({
    background:value("terminal-background",value("editor-background","#191b1d")),
    foreground:value("terminal-foreground",value("editor-foreground","#dedede")),
    cursor:value("terminalCursor-foreground",value("focusBorder","#67aeeb")),
    selectionBackground:value("terminal-selectionBackground","#6881a077")
  });
  const term = new Terminal({
    fontFamily:value("editor-font-family","monospace"),fontSize:parseInt(value("editor-font-size","14"),10),
    theme:colors(),scrollback:10000,cursorBlink:false,allowProposedApi:false,disableStdin:true,
    allowTransparency:false,screenReaderMode:document.body.classList.contains("vscode-using-screen-reader"),
    linkHandler:{activate:() => {},allowNonHttpProtocols:false}
  });
  const fit = new FitAddon.FitAddon();
  const display = RmgTerminalText.createShellDisplay();
  let state = {},inFlight = false,composition = null,keyEvent = null,claiming = false,buffer = "",scheduled = 0;
  let active = false,atBottom = true,visible = false,focusIntent = false;
  const post = (type, extra={}) => api.postMessage({type,frame:state.frame,inputToken:state.inputToken,...extra});
  let readOnlyHint = false;
  function tell(message, readOnly = false) {
    readOnlyHint = readOnly;
    if (feedback.textContent !== (message || "")) feedback.textContent = message || "";
  }
  const allowed = () => active && state.canInput && visible && focusIntent && document.hasFocus() && atBottom;
  function updateMode() {
    const permitted = allowed();
    term.options.disableStdin = !permitted;
    term.options.cursorBlink = !!(permitted && state.mine);
    if (!permitted) { composition = keyEvent = null; drop(); }
  }
  function drop() {
    if (scheduled) clearTimeout(scheduled);
    if (buffer) tell("输入环境已变化，未发送的按键已丢弃。");
    scheduled = 0;
    buffer = "";
  }
  function send() {
    scheduled = 0;
    if (!buffer || inFlight || composition) return;
    if (!allowed()) { drop(); return; }
    const data = buffer;
    buffer = "";
    inFlight = true;
    claiming = !state.mine;
    post("input",{data,cols:term.cols,rows:term.rows});
  }
  function source(event) {
    if (!event.isTrusted) { event.preventDefault(); event.stopImmediatePropagation(); return false; }
    return true;
  }
  screen.addEventListener("pointerdown",e => {
    if (source(e)) { focusIntent = true; updateMode(); }
  },true);
  screen.addEventListener("focusin",e => {
    if (source(e) && document.hasFocus()) { focusIntent = true; updateMode(); }
  },true);
  screen.addEventListener("focusout",() => { focusIntent = false; updateMode(); },true);
  // Bind input to an actual event dispatch. A recent keystroke cannot authorize
  // device status replies, mouse reporting, focus events or other xterm traffic.
  for (const event of ["keydown","keypress","keyup","beforeinput","input","compositionstart","compositionupdate","compositionend"]) {
    screen.addEventListener(event,e => {
      if (event === "compositionend") {
        const start = composition;
        composition = null;
        if (start && start.token === state.inputToken && e.data && (e.isTrusted || e.data === start.text)) {
          enqueue(e.data);
        }
        return;
      }
      if (!source(e)) return;
      if (event === "compositionstart" && allowed()) composition = {token:state.inputToken};
      if (composition && e.inputType === "insertCompositionText") composition.text = e.data;
      if (!composition && !e.isComposing && e.inputType === "insertText" && e.data) keyEvent = e;
      if (event === "keydown" && !allowed() && !e.ctrlKey && !e.altKey && !e.metaKey && e.key !== "Tab")
        tell(atBottom ? "当前仅观察。配对并接管后才能输入。" : "当前仅观察。回到最新输出后再输入。",true);
    },true);
  }
  screen.addEventListener("paste",e => {
    e.preventDefault();
    e.stopImmediatePropagation();
    if (!source(e) || !allowed() || inFlight || buffer) {
      tell("当前无法安全粘贴，未发送任何内容。");
      return;
    }
    const data = e.clipboardData?.getData("text/plain");
    if (!data) return;
    if (new TextEncoder().encode(data).length > 65536) { tell("一次最多粘贴 64 KiB。请分段核对。"); return; }
    inFlight = true;
    claiming = !state.mine;
    const text = data.replace(/\r?\n/g,"\r");
    post("input",{data:term.modes.bracketedPasteMode ? "\x1b[200~" + text + "\x1b[201~" : text,
      paste:true,cols:term.cols,rows:term.rows});
  },true);
  term.loadAddon(fit);
  term.open(screen);
  // No clipboard, link activation, title changes or automatic replies from terminal output.
  for (const code of [0,1,2,8,52]) term.parser.registerOscHandler(code,() => true);
  term.attachCustomKeyEventHandler(e => {
    if (!e.isTrusted) return false;
    if ((e.key.toLowerCase() === "v" && (e.ctrlKey || e.metaKey) && !e.altKey) ||
        (e.key === "Insert" && e.shiftKey)) return false;
    if (e.key === "Tab" && (e.ctrlKey || e.shiftKey || !allowed())) return false;
    if (e.ctrlKey && !e.altKey && e.key.toLowerCase() === "c" && term.hasSelection()) return false;
    return true;
  });
  term.onKey(({domEvent:e}) => {
    if (!e.isTrusted || e.isComposing || e.metaKey || composition) return;
    if (!state.mine && (e.ctrlKey || e.altKey) && !e.getModifierState("AltGraph")) return;
    keyEvent = e;
  });
  term.onData(data => {
    const e = keyEvent;
    keyEvent = null;
    if (!e || !e.isTrusted || e.eventPhase === Event.NONE || composition ||
        (e.inputType === "insertText" && data !== e.data)) return;
    enqueue(data);
  });
  function enqueue(data) {
    if (!allowed() || !data) return;
    if (buffer.length + data.length > 16000) { drop(); tell("输入过快，请核对回显后继续。"); return; }
    buffer += data;
    if (!scheduled && !inFlight && !composition) scheduled = setTimeout(send,0);
  }
  function announceSize() {
    if (active && state.mine && state.protocol==="SSH" && state.inputToken && !document.hidden)
      post("resize",{cols:term.cols,rows:term.rows});
  }
  const viewport = terminalViewport(term,fit,api,m=>{
    if (m.page.gap) { display.reset(); term.reset(); term.writeln("[… 缺失部分历史输出 …]"); }
    const text = display.projectPage(m.page,!m.live && m.page.eof,m.framed).data;
    const ack = () => { visible = true; post("drawn",{frame:m.frame}); };
    if (text) term.write(text,ack);
    else ack();
  },following => { atBottom = following; updateMode(); });
  const resize = viewport.resize;
  term.onResize(announceSize);
  new MutationObserver(() => {
    term.options.theme = colors();
    term.options.screenReaderMode = document.body.classList.contains("vscode-using-screen-reader");
  }).observe(document.body,{attributes:true,attributeFilter:["class","data-vscode-theme-id"]});
  $("find").onclick = e => { if (e.isTrusted) post("action",{action:"search"}); };
  term.onSelectionChange(()=>{ $("copy").disabled = !term.hasSelection(); });
  $("copy").onclick = async e=>{
    if (!e.isTrusted || !term.hasSelection()) return;
    try {
      await navigator.clipboard.writeText(term.getSelection());
      $("copy").title = "已复制";
      setTimeout(()=>{ $("copy").title = "复制所选输出"; },1800);
    } catch { tell("无法访问剪贴板，请使用系统复制快捷键。"); }
  };
  const narrow = matchMedia("(max-width:730px)");
  function showHistory(open) {
    $("history").hidden = !open;
    $("toggle").setAttribute("aria-expanded",String(open));
    if (open && narrow.matches) $("history").querySelector('[aria-selected="true"]').focus();
    resize();
  }
  function showTab(id) {
    for (const name of ["commands","events"]) {
      const button = $(name+"-tab");
      button.setAttribute("aria-selected",String(name===id));
      button.tabIndex = name===id ? 0 : -1;
      $(name).hidden = name!==id;
    }
    $(id+"-tab").focus();
  }
  for (const id of ["commands","events"]) {
    $(id+"-tab").onclick = ()=>showTab(id);
    $(id+"-tab").onkeydown = e=>{
      if (["ArrowRight","ArrowLeft","Home","End"].includes(e.key)) {
        e.preventDefault();
        showTab(e.key==="Home" ? "commands" : e.key==="End" ? "events" : id==="commands" ? "events" : "commands");
      }
    };
  }
  showHistory(!narrow.matches);
  narrow.addEventListener("change",e=>showHistory(!e.matches));
  $("toggle").onclick = ()=>showHistory($("history").hidden);
  $("history").onkeydown = e=>{
    if (e.key==="Escape") { showHistory(false); $("toggle").focus(); }
  };
  function renderHistory(m) {
    const list = $(m.type).querySelector(".items");
    const content = document.createDocumentFragment();
    if (!m.items.length) {
      const p = document.createElement("p");
      p.textContent = m.notice || (m.type==="commands" ? "暂无可关联的命令。" : "暂无交接记录。");
      content.append(p);
    }
    for (const item of m.items) {
      const button = document.createElement(item.key ? "button" : "div");
      button.className = "flat "+item.appearance;
      if (item.key) button.dataset.action = "block:"+item.key;
      const title = document.createElement("span"), detail = document.createElement("small");
      title.textContent = item.title;
      button.title = item.title;
      detail.textContent = [item.when,item.status].filter(Boolean).join(" · ");
      button.append(title,detail);
      content.append(button);
    }
    list.replaceChildren(content);
  }
  document.addEventListener("click",e => {
    const action = e.target.closest("button")?.dataset.action;
    if (action && e.isTrusted) post("action",{action});
  });
  window.addEventListener("blur",() => { focusIntent = false; updateMode(); });
  window.addEventListener("focus",updateMode);
  document.addEventListener("visibilitychange",() => {
    if (document.hidden) { focusIntent = false; updateMode(); }
    else { resize(); announceSize(); }
  });
  window.addEventListener("message",({data:m}) => {
    if (!m || !m.type) return;
    if (m.type === "commands" || m.type === "events") return renderHistory(m);
    if (m.type === "reset") {
      renderHistory({type:"commands",items:[],notice:"正在读取…"});
      renderHistory({type:"events",items:[]});
      state = {};
      inFlight = claiming = focusIntent = visible = false;
      viewport.reset(); atBottom = true;
      drop(); display.reset(); term.reset(); tell("");
      $("pairing").hidden = true;
      primary.disabled = true;
      $("writer").textContent = "正在核对原终端";
      updateMode();
    } else if (m.type === "output") {
      viewport.accept(m);
    } else if (m.type === "state") {
      if (state.inputToken && state.inputToken !== m.inputToken && !(inFlight && claiming && m.mine)) {
        focusIntent = false; composition = keyEvent = null; drop();
      }
      const newlyOwned = m.mine && (!state.mine || state.inputToken!==m.inputToken || !active);
      if (readOnlyHint && (state.action !== m.action || state.canInput !== m.canInput)) tell("");
      state = m; active = m.active;
      primary.disabled = false;
      primary.textContent = m.title;
      primary.dataset.action = m.action;
      $("connection").classList.toggle("live",!!m.connection);
      $("protocol").textContent = m.protocol || "";
      $("paired").textContent = m.paired || "";
      $("guidance").textContent = m.hint || m.mode;
      if (m.device && $("terminal-device") && $("terminal-device").textContent !== m.device) $("terminal-device").textContent = m.device;
      if (m.sessionName && $("session-name").textContent !== m.sessionName) $("session-name").textContent = m.sessionName;
      $("mode").textContent = m.mode + (m.gap ? " · 历史有缺口" : "");
      $("cursor").textContent = m.offset + " B · 事件 " + m.event;
      if ($("writer").textContent !== m.writer) $("writer").textContent = m.writer;
      $("pairing").textContent = m.pairing || "";
      $("pairing").hidden = !m.pairing;
      if (newlyOwned) { tell(""); announceSize(); }
      updateMode();
    } else if (m.type === "ack") {
      inFlight = claiming = false;
      if (!m.ok) { drop(); tell(m.message); } else { tell(""); send(); }
    } else if (m.type === "lost") {
      active = false; visible = false; inFlight = false; updateMode();
      $("pairing").hidden = true;
      $("writer").textContent = "已断开";
      $("connection").classList.remove("live");
      $("paired").textContent = "未配对";
      $("guidance").textContent = "连接中断，原输入不会自动重放。";
      $("mode").textContent = "输入已停止";
      primary.disabled = false;
      primary.textContent = "重新观察原终端";
      primary.dataset.action = "reconnect";
      tell(m.message);
    } else if (m.type === "note") tell(m.message);
    else if (m.type === "focus") { active = m.active; if (!active) focusIntent = false; else announceSize(); updateMode(); }
  });
  resize();
  post("ready");
})();
