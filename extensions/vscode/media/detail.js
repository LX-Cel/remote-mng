(() => {
  "use strict";
  const api = acquireVsCodeApi();
  const main = document.querySelector("main"), status = document.querySelector("#status");
  let frame = "", locked = false, html = "";
  // Only remember what the reader selected. Do not let an automatic selection
  // during a running job override a later failure or waiting approval.
  const choices = new Map();
  const scroll = new Map();
  const keyOf = el => el?.closest("[data-deck]")?.dataset.deck;
  const tabsIn = deck => Array.from(deck.querySelectorAll('[role="tab"]'));
  function activate(tab, manual, focus) {
    const deck = tab.closest("[data-deck]");
    if (manual) choices.set(keyOf(tab),tab.dataset.key);
    for (const node of tabsIn(deck)) {
      node.tabIndex = node === tab ? 0 : -1;
      node.setAttribute("aria-selected", String(node === tab));
      document.getElementById(node.getAttribute("aria-controls")).hidden = node !== tab;
    }
    if (focus) tab.focus();
  }
  const compact = matchMedia("(max-width:600px)");
  const detailMode = new Set();
  function showDetail(deck,visible) {
    deck.classList.toggle("detail-active",visible);
    if (visible) detailMode.add(deck.dataset.deck); else detailMode.delete(deck.dataset.deck);
    if (compact.matches) {
      const focus = visible ? deck.querySelector(".deck-back") : deck.querySelector('[aria-selected=true]');
      focus?.focus({preventScroll:true});
      deck.scrollIntoView({block:"start"});
    }
  }
  function actionKey(node) {
    if (!node?.matches("button,summary,pre,[role=tabpanel]")) return "";
    const parent = node.closest("article,header,.entry");
    return JSON.stringify([node.tagName,node.getAttribute("aria-label"),node.dataset.key,
      node.matches("button,summary") ? node.textContent : "",
      node.closest("section")?.querySelector("h2")?.textContent,
      parent?.dataset.key || parent?.querySelector("h1,h3")?.textContent,
      parent?.querySelector("small")?.textContent,
      parent?.querySelector("dl")?.textContent]);
  }
  function fields(form) {
    for (const row of form.querySelectorAll("[data-when]")) {
      const parent = form.elements.namedItem(row.dataset.when);
      row.hidden = !parent || parent.disabled || parent.value !== row.dataset.is;
      row.querySelector("input,textarea,select").disabled = row.hidden;
    }
  }
  function finishEdit(type) {
    const form = main.querySelector(".inline-form");
    if (!form || locked) return;
    const values = type === "apply" ? Object.fromEntries(new FormData(form)) : undefined;
    locked = true;
    main.setAttribute("aria-busy","true");
    form.inert = true;
    api.postMessage({type,frame,values});
  }
  function ready() {
    locked = false;
    status.textContent = "";
    main.setAttribute("aria-busy","false");
    for (const button of main.querySelectorAll("button[data-action]")) button.removeAttribute("aria-disabled");
  }
  function closeMenus(except, focus = false) {
    for (const menu of main.querySelectorAll("details.more[open]")) {
      if (menu.contains(except)) continue;
      menu.open = false;
      if (focus) menu.querySelector("summary").focus({preventScroll:true});
    }
  }
  function rememberScroll() {
    scroll.clear();
    for (const list of main.querySelectorAll(".deck-list,pre")) {
      if (list.scrollTop || list.scrollLeft)
        scroll.set(list.matches("pre") ? actionKey(list) : keyOf(list),[list.scrollLeft,list.scrollTop]);
    }
  }
  window.addEventListener("message", ({data}) => {
    if (data.type === "copied") {
      ready();
      frame = data.frame;
      status.classList.add("feedback");
      status.textContent = data.copied ? "已复制" : "无法访问剪贴板";
      setTimeout(()=>{ if (status.classList.contains("feedback") && frame===data.frame) status.textContent = ""; },1600);
      return;
    }
    if (data.type === "idle" || data.type === "invalid") {
      const form = main.querySelector(".inline-form");
      if (form) {
        form.inert = false;
        if (data.type === "invalid") {
          frame = data.frame;
          form.querySelector('[role="alert"]').textContent = data.notice;
          const control = form.elements.namedItem(data.field);
          if (control?.closest("details")) control.closest("details").open = true;
          (control || form.querySelector('[type=submit]')).focus();
        }
      }
      return ready();
    }
    if (data.type !== "page" || (locked && data.complete !== true) || typeof data.content !== "string") return;
    frame = data.frame;
    if (html === data.content) { if (data.complete) ready(); return; }
    const focused = document.activeElement;
    const key = actionKey(focused);
    const opened = new Set([...main.querySelectorAll("details[open] > summary")].map(actionKey));
    const lastArea = main.querySelector("[data-area]")?.dataset.area;
    const top = scrollY;
    rememberScroll();
    html = data.content;
    // Only escaped, locally templated markup from the extension can reach this sink.
    main.innerHTML = html;
    for (const deck of main.querySelectorAll("[data-deck]")) {
      const editor = deck.querySelector(".inline-form");
      if (editor) choices.set(deck.dataset.deck,editor.closest("[role=tabpanel]").dataset.key);
      const desired = choices.get(deck.dataset.deck);
      const tab = tabsIn(deck).find(t => t.dataset.key === desired);
      if (tab) activate(tab,false,false);
      if (editor || (tab && detailMode.has(deck.dataset.deck))) deck.classList.add("detail-active");
      const current = tab || deck.querySelector('[aria-selected=true]');
      const box = deck.querySelector(".deck-list");
      if (current && box && box.scrollHeight > box.clientHeight && !scroll.has(deck.dataset.deck))
        box.scrollTop = current.getBoundingClientRect().top - box.getBoundingClientRect().top - box.clientHeight/3;
    }
    for (const el of main.querySelectorAll("details > summary"))
      if (opened.has(actionKey(el))) el.parentNode.open = true;
    for (const list of main.querySelectorAll(".deck-list,pre")) {
      const pos = scroll.get(list.matches("pre") ? actionKey(list) : keyOf(list));
      if (pos) list.scrollTo(...pos);
    }
    ready();
    if (key) {
      const matches = [...main.querySelectorAll("button,summary,pre,[role=tabpanel]")]
        .filter(node => node.getClientRects().length && actionKey(node) === key);
      if (matches.length === 1) matches[0].focus({preventScroll:true});
    }
    const changed = main.querySelector("[data-area]")?.dataset.area !== lastArea;
    scrollTo(0,changed ? 0 : top);
    const form = main.querySelector(".inline-form");
    if (form) {
      fields(form);
      for (const el of main.querySelectorAll('button[data-action], [role="tab"]')) el.disabled = true;
      form.closest(".deck-detail").querySelector(".deck-back").hidden = true;
      const first = [...form.querySelectorAll("input:not(:read-only),textarea,select:not(:disabled)")]
        .find(control=>control.getClientRects().length);
      first?.focus({preventScroll:true});
      const panel = form.closest(".inspector").getBoundingClientRect();
      const top = first?.getBoundingClientRect().top ?? panel.top;
      if (panel.top<0 || top>innerHeight-120) scrollBy(0,panel.top-12);
    }
    if (moved) {
      const tab = [...main.querySelectorAll(".editor [role=tab]")].find(t=>t.dataset.key===moved);
      if (tab && document.hasFocus()) {
        tab.focus();
        status.classList.add("feedback");
        status.textContent = "已移至第 "+(tabsIn(tab.closest("[data-deck]")).indexOf(tab)+1)+" 步，前置依赖保持不变。";
        setTimeout(()=>{ if (frame===data.frame && !locked) status.textContent = ""; },1800);
      }
      moved = "";
    }
    main.dispatchEvent(new CustomEvent("rendered",{detail:{changed}}));
  });
  document.addEventListener("toggle",event=>{
    const more = event.target;
    if (!more.matches("details.more") || !more.open) return;
    more.classList.remove("above","from-left");
    const menu = more.querySelector(".menu");
    const rect = menu.getBoundingClientRect();
    if (rect.bottom>innerHeight-10 && rect.top>innerHeight/2) more.classList.add("above");
    if (menu.getBoundingClientRect().left<6) more.classList.add("from-left");
  },true);
  document.addEventListener("click",e=>closeMenus(e.target));
  document.addEventListener("focusin",e=>closeMenus(e.target));
  let dragging, moved = "";
  function move(tab, to) {
    const deck = tab.closest(".editor"), tabs = tabsIn(deck), from = tabs.indexOf(tab);
    if (locked || !tab.draggable || from===to || !tabs[to]) return;
    moved = tab.dataset.key;
    choices.set(keyOf(tab),moved);
    locked = true;
    main.setAttribute("aria-busy","true");
    api.postMessage({type:"reorder",frame,from,to});
  }
  const clearDrop = () => main.querySelectorAll("[data-drop]").forEach(el=>delete el.dataset.drop);
  main.addEventListener("dragstart",event=>{
    const tab = event.target.closest(".editor [draggable=true]");
    if (!tab || !event.isTrusted || locked || tab.disabled) return;
    dragging = tab;
    event.dataTransfer.effectAllowed = "move";
    // No names, paths, commands or row content in the OS drag payload.
    event.dataTransfer.setData("application/x-rmg-order","move");
  });
  function dropTarget(event) {
    if (!dragging || !event.isTrusted) return;
    const tab = event.target.closest(".editor [draggable=true]");
    if (!tab || tab.closest(".editor")!==dragging.closest(".editor")) return;
    event.preventDefault();
    return tab;
  }
  main.addEventListener("dragover",event=>{
    const tab = dropTarget(event);
    clearDrop();
    if (!tab || tab===dragging) return;
    tab.dataset.drop = tab.compareDocumentPosition(dragging)&Node.DOCUMENT_POSITION_FOLLOWING ? "before" : "after";
  });
  main.addEventListener("drop",event=>{
    const tab = dropTarget(event);
    if (tab) move(dragging,tabsIn(tab.closest(".editor")).indexOf(tab));
    clearDrop();
    dragging = undefined;
  });
  main.addEventListener("dragend",()=>{ dragging = undefined; clearDrop(); });
  document.addEventListener("keydown",event=>{
    if (event.key === "Escape") { closeMenus(null,true); return; }
    if (event.target.closest(".inline-form") && event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      event.target.form?.requestSubmit();
      return;
    }
    const tab = event.target.closest("[role=tab]");
    if (!tab || tab.disabled) return;
    const all = tabsIn(tab.closest("[data-deck]")), i = all.indexOf(tab);
    if (tab.draggable && event.altKey && ["ArrowDown","ArrowUp"].includes(event.key)) {
      event.preventDefault();
      if (event.isTrusted) move(tab,i+(event.key==="ArrowDown" ? 1 : -1));
      return;
    }
    const next = {ArrowUp:i-1,ArrowDown:i+1,ArrowLeft:i-1,ArrowRight:i+1,Home:0,End:all.length-1}[event.key];
    if (typeof next !== "number") return;
    event.preventDefault();
    activate(all[(next+all.length)%all.length],true,true);
  });
  main.addEventListener("invalid",event=>{
    const details = event.target.closest("details");
    if (details) details.open = true;
  },true);
  main.addEventListener("submit", event => {
    event.preventDefault();
    if (event.isTrusted && event.target.matches(".inline-form")) finishEdit("apply");
  });
  main.addEventListener("change", event => {
    if (event.target.form?.matches(".inline-form")) fields(event.target.form);
    const radio = event.target;
    if (!radio.matches('input[type="radio"][name="resolution"]')) return;
    for (const item of radio.closest(".file-review").querySelectorAll("[data-resolution]"))
      item.hidden = item.dataset.resolution !== radio.value;
  });
  main.addEventListener("click", event => {
    const tab = event.target.closest("[role=tab]");
    if (event.isTrusted && event.target.closest("[data-discard]")) return finishEdit("cancel");
    const back = event.target.closest(".deck-back");
    if (back) return showDetail(back.closest("[data-deck]"),false);
    if (tab && !tab.disabled) {
      activate(tab,true,false);
      if (compact.matches && tab.closest(".deck")) showDetail(tab.closest(".deck"),true);
      return;
    }
    const button = event.target.closest("button[data-action]");
    if (!button || locked || !event.isTrusted || button.closest("[hidden]")) return;
    closeMenus(null,true);
    locked = true;
    main.setAttribute("aria-busy","true");
    status.classList.remove("feedback");
    status.textContent = "处理中…";
    for (const node of main.querySelectorAll("button[data-action]")) node.setAttribute("aria-disabled","true");
    api.postMessage({type:"action",frame,index:Number(button.dataset.action)});
  });
  api.postMessage({type:"ready"});
})();
