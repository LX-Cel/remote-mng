(() => {
  "use strict";
  const api = acquireVsCodeApi();
  const main = document.querySelector("main"), status = document.querySelector("#status");
  let frame = "", locked = false, html = "";
  // Refreshes can insert rows before the keyboard focus. Never move it to a different object.
  function actionKey(button) {
    if (!button?.matches("button[data-action]")) return "";
    const parent = button.closest("header,article");
    return JSON.stringify([button.textContent,
      parent?.closest("section,details")?.querySelector("h2,summary")?.textContent,
      parent?.querySelector("h1,h3")?.textContent,
      parent?.querySelector("small")?.textContent,
      parent?.querySelector("dl")?.textContent]);
  }
  const ready = () => {
    locked = false;
    status.textContent = "";
    main.setAttribute("aria-busy", "false");
    for (const button of main.querySelectorAll("button")) button.removeAttribute("aria-disabled");
  };
  window.addEventListener("message", ({data}) => {
    if (data.type === "idle") return ready();
    if (data.type !== "page" || (locked && data.complete !== true) || typeof data.content !== "string") return;
    frame = data.frame;
    if (html === data.content) {
      if (data.complete) ready();
      return;
    }
    const focused = document.activeElement;
    const key = actionKey(focused);
    const opened = [...main.querySelectorAll("details[open] summary")].map(e => e.textContent);
    const top = scrollY;
    html = data.content;
    // Only escaped, locally templated markup from the extension can reach this sink.
    main.innerHTML = html;
    for (const summary of main.querySelectorAll("details summary")) {
      if (opened.includes(summary.textContent)) summary.parentNode.open = true;
      if (focused.tagName === "SUMMARY" && summary.textContent === focused.textContent) summary.focus({preventScroll:true});
    }
    ready();
    if (key) {
      const matches = [...main.querySelectorAll("button[data-action]")].filter(node => actionKey(node) === key);
      if (matches.length === 1) matches[0].focus({preventScroll:true});
    }
    scrollTo(0,top);
  });
  main.addEventListener("click", event => {
    const button = event.target.closest("button[data-action]");
    if (!button || locked || !event.isTrusted) return;
    locked = true;
    main.setAttribute("aria-busy","true");
    status.textContent = "处理中…";
    for (const node of main.querySelectorAll("button")) node.setAttribute("aria-disabled","true");
    api.postMessage({type:"action",frame,index:Number(button.dataset.action)});
  });
  api.postMessage({type:"ready"});
})();
