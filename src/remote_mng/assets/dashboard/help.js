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
    const above = anchor.top - box.height - 3;
    const fitsBelow = anchor.bottom + box.height + 6 <= height;
    const top = (button.closest(".detail-view-dialog, .setting-field, fieldset") && above >= 6) || !fitsBelow ? above : anchor.bottom + 3;
    bubble.style.left = Math.max(6, Math.min(anchor.left, width - box.width - 6)) + "px";
    bubble.style.top = Math.max(4, top) + "px";
  }

  for (const marker of document.querySelectorAll?.(".info-tip[data-help]") || []) {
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
  window.addEventListener?.("resize", position);
})();

(() => {
  "use strict";
  const views = new WeakMap(), opened = new Set();
  let sequence = 0;
  const observer = typeof MutationObserver === "undefined" ? null : new MutationObserver(() => {
    for (const root of opened) if (!root.isConnected || root.closest("[hidden]")) setOpen(root, false);
  });

  function element(tag, className, label) {
    const result = document.createElement(tag);
    result.className = className;
    if (label) result.textContent = label;
    return result;
  }

  function notify(root, name) {
    if (typeof CustomEvent !== "undefined") root.dispatchEvent?.(new CustomEvent(name));
  }

  function disconnected(root, state) {
    if (!opened.delete(root)) return;
    if (!opened.size) observer?.disconnect();
    notify(root, "rmg:detail-close");
    if (state.origin?.isConnected && !state.origin.disabled &&
      (document.activeElement === document.body || state.panel.contains?.(document.activeElement))) {
      state.origin.focus({preventScroll: true});
    }
  }

  function setup(root) {
    if (views.has(root)) return views.get(root);
    const label = root.dataset.detailView || "详情";
    const children = Array.from(root.children);
    const trigger = element("button", "quiet detail-view-trigger", label);
    const panel = element("dialog", "detail-view-dialog");
    const header = element("header", "dialog-heading detail-view-heading");
    const title = element("h2", "", root.dataset.detailHeading || label);
    const back = element("button", "quiet detail-view-back", "返回");
    const content = element("div", "detail-view-content");
    const id = "detail-view-" + ++sequence;
    panel.id = id;
    title.id = id + "-title";
    title.tabIndex = -1;
    panel.setAttribute("aria-labelledby", title.id);
    trigger.type = back.type = "button";
    if (root.dataset.detailTriggerId) trigger.id = root.dataset.detailTriggerId;
    trigger.setAttribute("aria-haspopup", "dialog");
    trigger.setAttribute("aria-controls", id);
    header.append(title, back);
    content.append(...children);
    panel.append(header, content);
    root.replaceChildren(trigger, panel);
    const state = {trigger, panel, title, content};
    views.set(root, state);
    if (!Object.hasOwn(root.dataset, "detailManual")) {
      trigger.addEventListener("click", () => setOpen(root, true, {trigger}));
    }
    back.addEventListener("click", () => setOpen(root, false));
    panel.addEventListener("cancel", event => { event.preventDefault(); setOpen(root, false); });
    panel.addEventListener("close", () => { if (!panel.open) disconnected(root, state); });
    return state;
  }

  function setOpen(root, value, {trigger} = {}) {
    if (!root || (!value && !views.has(root))) return false;
    const state = setup(root);
    if (!value) {
      closeWithin(state.panel);
      if (state.panel.open) state.panel.close();
      disconnected(root, state);
      return false;
    }
    if (state.panel.open) return true;
    if (!state.backdrop && window.rmgDashboard?.onBackdropClick) {
      window.rmgDashboard.onBackdropClick(state.panel, () => setOpen(root, false));
      state.backdrop = true;
    }
    state.origin = trigger || document.activeElement || state.trigger;
    state.panel.showModal();
    state.title.focus({preventScroll: true});
    state.content.scrollTop = 0;
    if (!opened.size && document.body) {
      observer?.observe(document.body, {childList: true, subtree: true, attributes: true, attributeFilter: ["hidden"]});
    }
    opened.add(root);
    notify(root, "rmg:detail-open");
    return true;
  }

  function closeWithin(container) {
    for (const root of [...opened].reverse()) {
      if (!container || container.contains?.(root)) setOpen(root, false);
    }
  }

  window.rmgDetailViews = {
    disclosure(trigger, panel, {expanded = false, onToggle} = {}) {
      if (!panel.id) panel.id = "disclosure-" + ++sequence;
      trigger.setAttribute("aria-controls", panel.id);
      function setExpanded(expanded) {
        const changed = panel.hidden === expanded;
        panel.hidden = !expanded;
        trigger.setAttribute("aria-expanded", String(expanded));
        if (changed && expanded) window.rmgMotion?.reveal(panel);
        if (changed && !expanded && trigger === document.activeElement) window.rmgMotion?.reveal(trigger, "status");
        if (changed) onToggle?.(expanded);
      }
      function escape(event) {
        if (event.key !== "Escape" || panel.hidden || trigger.closest?.("[hidden]") || event.defaultPrevented || event.isComposing) return;
        event.preventDefault();
        event.stopPropagation();
        setExpanded(false);
        trigger.focus();
      }
      trigger.addEventListener("click", () => setExpanded(panel.hidden));
      for (const target of [trigger, panel]) target.addEventListener("keydown", escape);
      panel.hidden = !expanded;
      trigger.setAttribute("aria-expanded", String(expanded));
      return setExpanded;
    },
    create(label, ...children) {
      const root = element("div", "detail-view");
      root.dataset.detailView = label;
      root.append(...children);
      setup(root);
      return root;
    },
    setOpen,
    isOpen: root => Boolean(views.get(root)?.panel.open),
    trigger: root => setup(root).trigger,
    content: root => setup(root).content,
    closeWithin,
  };
  for (const root of document.querySelectorAll?.("[data-detail-view]") || []) setup(root);
  let showingInvalid = false;
  document.addEventListener("invalid", event => {
    if (showingInvalid) return;
    showingInvalid = true;
    queueMicrotask(() => { showingInvalid = false; });
    const ancestors = [];
    for (let parent = event.target?.parentElement; parent; parent = parent.parentElement) {
      if (views.has(parent) && !views.get(parent).panel.open) ancestors.unshift(parent);
    }
    for (const root of ancestors) setOpen(root, true, {trigger: views.get(root).trigger});
  }, true);
  document.addEventListener("close", event => closeWithin(event.target), true);
  document.addEventListener("rmg:before-view-change", () => closeWithin());
  document.addEventListener("rmg:console-lock", () => closeWithin());
})();
