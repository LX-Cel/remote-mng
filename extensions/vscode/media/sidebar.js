(() => {
  "use strict";
  const main = document.querySelector("main");
  // Keep each list's filter in this window only. A change of environment clears the filters.
  const filters = new Map();
  const area = () => main.querySelector("[data-area]")?.dataset.area;
  let query = "", wasFocused = false, selection = [0,0];
  function filter() {
    const term = query.trim().toLowerCase();
    const empty = main.querySelector(".empty");
    if (!empty) return;
    let found = false;
    for (const entry of main.querySelectorAll(".results .entry")) {
      const matches = (entry.textContent+" "+entry.querySelector("button").title).toLowerCase().includes(term);
      const parent = entry.closest(".subgroup");
      entry.hidden = !matches && !parent?.querySelector("summary").textContent.toLowerCase().includes(term);
      if (!entry.hidden) found = true;
    }
    for (const group of main.querySelectorAll(".subgroup")) {
      group.hidden = !group.querySelector(".entry:not([hidden])");
      if (term) {
        group.dataset.wasOpen ??= String(group.open);
        group.open = !group.hidden;
      } else if (group.dataset.wasOpen !== undefined) {
        group.open = group.dataset.wasOpen === "true";
        delete group.dataset.wasOpen;
      }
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
    if (main.querySelector(".welcome")) filters.clear();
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
