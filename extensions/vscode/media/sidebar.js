(() => {
  "use strict";
  const main = document.querySelector("main");
  // Keep each list's filter in this window only. A change of environment clears the filters.
  const filters = new Map(), openGroups = new Map();
  const area = () => main.querySelector("[data-area]")?.dataset.area;
  let query = "", wasFocused = false, selection = [0,0];
  const groupKey = group => JSON.stringify([area(), group.dataset.group]);
  main.addEventListener("toggle",event=>{
    const group = event.target;
    if (!query.trim() && group.matches?.(".subgroup") && group.isConnected)
      openGroups.set(groupKey(group),group.open);
  },true);
  function filter() {
    const term = query.trim().toLowerCase();
    const empty = main.querySelector(".empty");
    if (!empty) return;
    // A matching session can be identifiable only by the full ID in its
    // tooltip. Keep its device and group visible without matching siblings.
    const match = node => (node.textContent+" "+node.title).toLowerCase().includes(term);
    const visit = (entry, inherited) => {
      const self = inherited || match(entry.querySelector(":scope > button"));
      let found = self;
      for (const child of entry.querySelectorAll(":scope > .children > .entry"))
        found = visit(child,self) || found;
      entry.hidden = !found;
      return found;
    };
    let found = false;
    for (const entry of main.querySelectorAll(".results > .entry")) found = visit(entry,false) || found;
    for (const group of main.querySelectorAll(".subgroup")) {
      const title = group.querySelector("summary");
      const matches = match(title);
      let visible = false;
      for (const entry of group.querySelectorAll(":scope > .entry")) visible = visit(entry,matches) || visible;
      group.hidden = !visible;
      const key = groupKey(group);
      if (!openGroups.has(key)) openGroups.set(key,group.open);
      group.open = term ? visible : openGroups.get(key);
      found ||= visible;
    }
    empty.hidden = found;
  }
  main.addEventListener("input",e=>{
    if (e.target.type !== "search") return;
    query = e.target.value;
    filters.set(area(),query);
    filter();
  });
  document.addEventListener("focusin",e=>{ wasFocused = e.target.type === "search"; });
  document.addEventListener("selectionchange",()=>{
    const el = document.activeElement;
    if (el?.type === "search") selection = [el.selectionStart,el.selectionEnd];
  });
  main.addEventListener("rendered",e=>{
    const input = main.querySelector("input[type=search]");
    if (main.querySelector(".welcome")) { filters.clear(); openGroups.clear(); }
    if (e.detail.changed) {
      query = filters.get(area()) ?? "";
      selection = [query.length,query.length];
      wasFocused = false;
      if (document.hasFocus()) (input ?? main.querySelector(".sidebar-head button"))?.focus({preventScroll:true});
    }
    if (!input) return;
    input.value = query;
    filter();
    if (wasFocused && document.hasFocus()) {
      input.focus({preventScroll:true});
      input.setSelectionRange(...selection);
    }
  });
  main.addEventListener("keydown",event=>{
    if (event.key==="Escape" && !query) main.querySelector(".sidebar-head button[aria-label^=返回]")?.focus();
    if (event.isComposing || !["ArrowDown","ArrowUp"].includes(event.key)) return;
    const items = [...main.querySelectorAll(".source,summary")].filter(n=>n.getClientRects().length);
    if (!items.length) return;
    const i = items.indexOf(event.target);
    if (event.target.type !== "search" && i === -1) return;
    event.preventDefault();
    if (event.key==="ArrowUp" && i===0 && main.querySelector(".filter input")) main.querySelector(".filter input").focus();
    else items[i===-1 ? 0 : (i+(event.key==="ArrowDown" ? 1 : -1)+items.length)%items.length].focus();
  });
})();
