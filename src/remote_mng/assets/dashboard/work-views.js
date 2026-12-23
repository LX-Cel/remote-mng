"use strict";

(() => {
  const MAX_VISIBLE_CHOICES = 4;
  const fields = new Map();
  const openers = new WeakMap();
  const narrow = matchMedia("(max-width: 920px)");

  function showScreen(id, screen, opener = null) {
    const workspace = document.getElementById(id);
    if (!workspace) return;
    if (opener?.dataset?.workFocusKey) openers.set(workspace, opener.dataset.workFocusKey);
    if (workspace.dataset.workScreen === screen) return;
    workspace.dataset.workScreen = screen;
    workspace.dispatchEvent(new CustomEvent("rmg:work-screen", {detail: screen}));
    if (narrow.matches) {
      const anchor = workspace.querySelector(screen === "detail" ? "[data-work-back]" : ".work-list > .panel-heading");
      window.rmgMotion?.reveal(anchor, screen === "detail" ? "forward" : "back");
    }
  }

  function sync(id) {
    const field = fields.get(id);
    if (!field) return;
    const {control, group, required} = field;
    const choices = Array.from(control.options).filter(option => option.value !== "").map(option => ({
      value: option.value, label: option.dataset.workLabel || option.textContent, disabled: option.disabled,
    }));
    const useButtons = choices.length <= MAX_VISIBLE_CHOICES && (choices.length > 0 || Boolean(control.dataset.workEmpty));
    const focused = group.contains(document.activeElement) ? document.activeElement : null;
    control.hidden = Boolean(useButtons);
    control.required = required && !useButtons;
    group.hidden = !useButtons;
    if (!useButtons) {
      if (focused) control.focus({preventScroll: true});
      return;
    }

    const single = control.hasAttribute("data-work-single") && choices.length === 1 && control.value === choices[0].value;
    const signature = JSON.stringify([choices, single]);
    if (field.signature !== signature) {
      field.signature = signature;
      const buttons = single ? [] : choices.map(({value, label, disabled}) => {
        const item = document.createElement("button");
        item.type = "button";
        item.dataset.workValue = value;
        item.textContent = label;
        item.title = label;
        item.disabled = disabled;
        item.addEventListener("click", () => {
          if (control.disabled || item.disabled || control.value === value) return;
          control.value = value;
          control.dispatchEvent(new Event("input", {bubbles: true}));
          control.dispatchEvent(new Event("change", {bubbles: true}));
        });
        return item;
      });
      if (single) {
        const value = document.createElement("span");
        value.className = "work-choice-value";
        value.textContent = choices[0].label;
        group.replaceChildren(value);
        if (focused) { group.tabIndex = -1; group.focus({preventScroll: true}); }
      } else if (!buttons.length) {
        const item = document.createElement("button");
        item.type = "button";
        item.dataset.workEmptyChoice = "";
        item.textContent = control.dataset.workEmpty;
        item.addEventListener("click", () => {
          const tab = control.dataset.workEmptyTab;
          const target = tab === "devices" ? document.getElementById("test-run-target")?.value : undefined;
          document.dispatchEvent(new CustomEvent("rmg:open-testing", {detail: {tab, target}}));
        });
        buttons.push(item);
      }
      if (!single) group.replaceChildren(...buttons);
      if (focused && !single) {
        const matching = buttons.find(item => !item.disabled && item.dataset.workValue === focused.dataset.workValue);
        (matching || buttons.find(item => !item.disabled))?.focus({preventScroll: true});
      }
    }
    for (const item of group.querySelectorAll("button[data-work-value]")) {
      const choice = choices.find(option => option.value === item.dataset.workValue);
      item.disabled = control.disabled || choice.disabled;
      item.setAttribute("aria-pressed", String(control.value === choice.value));
    }
    if (group.hasAttribute("data-segments")) window.rmgMotion?.segment?.(group);
  }

  for (const control of document.querySelectorAll("select[data-work-choices]")) {
    const group = document.createElement("div");
    group.className = "work-choices";
    if (["task-state", "test-run-state", "log-stream"].includes(control.id)) group.dataset.segments = "";
    group.dataset.workFor = control.id;
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", control.dataset.workChoices);
    control.after(group);
    fields.set(control.id, {control, group, required: control.required});
    control.addEventListener("change", () => sync(control.id));
    new MutationObserver(() => sync(control.id)).observe(control, {
      childList: true, attributes: true, subtree: true, attributeFilter: ["disabled", "label"],
    });
    sync(control.id);
  }

  document.addEventListener("click", event => {
    const returnButton = event.target.closest?.("[data-work-focus]");
    if (!returnButton) return;
    const id = returnButton.dataset.workBack;
    const workspace = id && document.getElementById(id);
    if (workspace) showScreen(id, "list");
    const key = workspace && openers.get(workspace);
    const opener = key && [...workspace.querySelectorAll("[data-work-focus-key]")].find(item => item.dataset.workFocusKey === key);
    const preferred = opener || document.getElementById(returnButton.dataset.workFocus);
    const destination = preferred?.getClientRects().length ? preferred :
      workspace?.querySelector(".work-list .panel-heading button:enabled, .work-list [data-work-focus-key], #task-list-title");
    destination?.scrollIntoView({block: "nearest"});
    destination?.focus({preventScroll: true});
  });

  window.rmgWorkViews = {sync, showScreen};
})();
