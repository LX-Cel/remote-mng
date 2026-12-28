(() => {
  "use strict";
  const api = acquireVsCodeApi(), key = document.currentScript.nonce;
  const $ = id => document.getElementById(id);
  const post = (type,frame) => api.postMessage({type,key,frame});
  const value = (name,fallback) => getComputedStyle(document.body).getPropertyValue("--vscode-"+name).trim() || fallback;
  const colors = () => ({
    background:value("terminal-background",value("editor-background","#191b1d")),
    foreground:value("terminal-foreground",value("editor-foreground","#dedede")),
    selectionBackground:value("terminal-selectionBackground","#6881a077")
  });
  const display = RmgTerminalText.createShellDisplay();
  const term = new Terminal({fontFamily:value("editor-font-family","monospace"),
    fontSize:parseInt(value("editor-font-size","14"),10),theme:colors(),scrollback:4000,disableStdin:true,
    screenReaderMode:document.body.classList.contains("vscode-using-screen-reader"),
    linkHandler:{activate:()=>{},allowNonHttpProtocols:false}});
  const fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open($("screen"));
  const resize = ()=>{
    const dim = fit.proposeDimensions();
    if (dim && dim.cols>=2 && dim.rows>=1) fit.fit();
  };
  new ResizeObserver(resize).observe($("screen"));
  new MutationObserver(()=>{
    term.options.theme = colors();
    term.options.screenReaderMode = document.body.classList.contains("vscode-using-screen-reader");
  }).observe(document.body,{attributes:true,attributeFilter:["class","data-vscode-theme-id"]});
  term.onScroll(()=>{ $("bottom").hidden = term.buffer.active.viewportY>=term.buffer.active.baseY; });
  $("bottom").onclick = ()=>term.scrollToBottom();
  document.querySelector("header").onclick = e=>{
    const action = e.target.closest("button")?.dataset.action;
    if (e.isTrusted && (action==="open" || action==="stop")) post(action);
  };
  let gap = false;
  window.addEventListener("message",({data:m})=>{
    if (m.type==="lost") { $("mode").textContent = m.message; $("writer").textContent = "已停止"; return; }
    if (m.type!=="output") return;
    gap ||= !!m.page.gap || !!m.page.log_truncated;
    $("mode").textContent = [gap ? "历史有缺口" : "", m.live ? "" : "会话已结束"].filter(Boolean).join(" · ");
    $("writer").textContent = "输入方 "+m.writer;
    if (m.page.gap) { display.reset(); term.reset(); term.writeln("[… 缺失部分历史输出 …]"); }
    const text = display.projectPage(m.page,!m.live && m.page.eof,m.framed).data;
    const ack = ()=>post("drawn",m.frame);
    if (text) term.write(text,ack);
    else ack();
  });
  resize();
  post("ready");
})();
