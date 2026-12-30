(() => {
  "use strict";
  const api = acquireVsCodeApi(), id = document.currentScript.nonce;
  const form = document.querySelector("form"), notice = document.querySelector('[role="alert"]');
  const review = document.querySelector('[type="submit"]');
  function visible() {
    for (const row of form.querySelectorAll("[data-when]")) {
      const parent = form.elements.namedItem(row.dataset.when);
      row.hidden = parent.disabled || parent.value !== row.dataset.is;
      row.querySelector("input,textarea,select").disabled = row.hidden;
    }
  }
  form.addEventListener("change",visible);
  form.addEventListener("invalid",event => {
    const section = event.target.closest("details");
    if (section) section.open = true;
  },true);
  form.addEventListener("keydown",event=>{
    if (event.key==="Enter" && (event.ctrlKey || event.metaKey) && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  form.addEventListener("submit",e => {
    e.preventDefault();
    if (!e.isTrusted || review.disabled) return;
    notice.textContent = "正在核对…";
    review.disabled = true;
    api.postMessage({id,type:"review",values:Object.fromEntries(new FormData(form))});
  });
  document.getElementById("alternate")?.addEventListener("click",e=>{
    if (!e.isTrusted || review.disabled) return;
    review.disabled = true;
    api.postMessage({id,type:"alternate",values:Object.fromEntries(new FormData(form))});
  });
  document.getElementById("cancel").onclick = e => { if (e.isTrusted) api.postMessage({id,type:"cancel"}); };
  window.addEventListener("message",({data}) => {
    notice.textContent = data.notice || "";
    review.disabled = false;
    const control = data.field && form.elements.namedItem(data.field);
    if (control) {
      const section = control.closest("details");
      if (section) section.open = true;
      control.focus();
    } else review.focus({preventScroll:true});
  });
  visible();
})();
