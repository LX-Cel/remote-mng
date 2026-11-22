(() => {
  "use strict";
  let current = null;
  let pinned = false;
  let dismissTimer;
  let sequence = 0;

  function close() {
    clearTimeout(dismissTimer);
    if (!current) return;
    const {button, bubble} = current;
    bubble.hidePopover?.();
    bubble.hidden = true;
    button.setAttribute("aria-expanded", "false");
    current = null;
    pinned = false;
  }

  function position() {
    if (!current) return;
    const {button, bubble} = current;
    const anchor = button.getBoundingClientRect();
    const width = document.documentElement.clientWidth;
    const height = document.documentElement.clientHeight;
    if (!anchor.width || anchor.bottom <= 0 || anchor.top >= height) return close();
    const box = bubble.getBoundingClientRect();
    const top = anchor.bottom + box.height + 6 <= height ? anchor.bottom + 3 : anchor.top - box.height - 3;
    bubble.style.left = Math.max(6, Math.min(anchor.left, width - box.width - 6)) + "px";
    bubble.style.top = Math.max(4, top) + "px";
  }

  for (const marker of document.querySelectorAll(".info-tip[data-help]")) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "help-trigger";
    button.setAttribute("aria-label", marker.dataset.help);
    button.setAttribute("aria-expanded", "false");
    button.textContent = "ⓘ";
    const bubble = document.createElement("span");
    bubble.className = "help-bubble";
    bubble.id = "console-help-" + ++sequence;
    bubble.setAttribute("role", "tooltip");
    bubble.setAttribute("popover", "manual");
    bubble.hidden = true;
    bubble.textContent = marker.textContent.trim();
    button.setAttribute("aria-describedby", bubble.id);
    marker.removeAttribute("data-help");
    marker.replaceChildren(button, bubble);

    function show() {
      clearTimeout(dismissTimer);
      if (current?.button === button) return;
      close();
      current = {button, bubble};
      bubble.hidden = false;
      bubble.showPopover?.();
      button.setAttribute("aria-expanded", "true");
      position();
    }
    button.addEventListener("focus", show);
    button.addEventListener("blur", () => { if (current?.button === button) close(); });
    button.addEventListener("click", () => {
      if (current?.button === button && pinned) return close();
      show();
      pinned = true;
    });
    marker.addEventListener("pointerover", event => { if (event.pointerType !== "touch") show(); });
    marker.addEventListener("pointerout", event => {
      if (!pinned && current?.button === button && !marker.contains(event.relatedTarget)) {
        clearTimeout(dismissTimer);
        dismissTimer = setTimeout(() => {
          if (current?.button === button && document.activeElement !== button && !pinned) close();
        }, 180);
      }
    });
  }

  document.addEventListener("keydown", event => {
    if (current && event.key === "Escape") {
      const button = current.button;
      if (!button.getClientRects().length || (document.querySelector("dialog[open]") && !button.closest("dialog[open]"))) {
        close();
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      close();
    }
  }, true);
  document.addEventListener("pointerdown", event => {
    if (current && !current.button.parentElement.contains(event.target)) close();
  }, true);
  document.addEventListener("rmg:view-changed", close);
  document.addEventListener("scroll", position, true);
  window.addEventListener("resize", position);
})();
