// Both terminal surfaces use the same local zoom and one outstanding page.
// While the user is reading history, leave the next page unacknowledged in
// this window. The manager owns the backlog, including any retention gaps.
function terminalViewport(term,fit,api,draw,onFollow) {
  "use strict";
  const $ = id => document.getElementById(id);
  const screen = $("screen"), bottom = $("bottom"), number = $("font-size");
  const defaultSize = Math.max(10,Math.min(32,term.options.fontSize || 16));
  let following = true, waiting, delta = 0, scheduled = 0;
  function resize() {
    if (!screen.clientWidth || !screen.clientHeight) return;
    const dimensions = fit.proposeDimensions();
    if (dimensions && dimensions.cols >= 2 && dimensions.rows >= 1 &&
        (dimensions.cols !== term.cols || dimensions.rows !== term.rows)) fit.fit();
  }
  function zoom(size) {
    size = Math.max(10,Math.min(32,size));
    const live = term.buffer.active.viewportY >= term.buffer.active.baseY;
    if (size !== term.options.fontSize) {
      term.options.fontSize = size;
      resize();
      if (live) term.scrollToBottom();
    }
    if (number) {
      number.textContent = String(size);
      number.title = "字号 " + size + " px，点击还原到 " + defaultSize + " px";
      $("font-down").disabled = size === 10;
      $("font-up").disabled = size === 32;
    }
    api.setState?.({fontSize:size});
  }
  const saved = api.getState?.()?.fontSize;
  zoom(Number.isInteger(saved) ? saved : defaultSize);
  if (number) {
    $("font-down").onclick = () => zoom(term.options.fontSize-1);
    number.onclick = () => zoom(defaultSize);
    $("font-up").onclick = () => zoom(term.options.fontSize+1);
  }
  screen.addEventListener("keydown",event=>{
    if ((!event.ctrlKey && !event.metaKey) || event.altKey || event.isComposing) return;
    if (!["-","=","+","0"].includes(event.key)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    zoom(event.key==="0" ? defaultSize : term.options.fontSize+(event.key==="-" ? -1 : 1));
  },true);
  screen.addEventListener("wheel",event=>{
    if ((!event.ctrlKey && !event.metaKey) || !event.deltaY || event.altKey) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    delta += Math.sign(-event.deltaY);
    if (!scheduled) scheduled = requestAnimationFrame(()=>{
      scheduled = 0;
      zoom(term.options.fontSize+Math.sign(delta));
      delta = 0;
    });
  },{passive:false,capture:true});
  new ResizeObserver(resize).observe(screen);
  function follow() {
    following = term.buffer.active.viewportY >= term.buffer.active.baseY;
    bottom.hidden = following;
    if (following && waiting) {
      const page = waiting;
      waiting = undefined;
      bottom.textContent = "回到最新";
      draw(page);
    }
    onFollow(following);
  }
  term.onScroll(follow);
  bottom.onclick = () => { term.scrollToBottom(); follow(); term.focus(); };
  return {
    resize,
    reset() { waiting = undefined; following = bottom.hidden = true; bottom.textContent = "回到最新"; },
    accept(m) {
      if (following) draw(m);
      else {
        waiting = m;
        if (m.page.data || m.page.gap) bottom.textContent = "查看新输出";
      }
    }
  };
}
