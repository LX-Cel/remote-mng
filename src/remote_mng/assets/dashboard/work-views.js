"use strict";

(() => {
  const MAX_VISIBLE_CHOICES = 4;
  const fields = new Map();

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

    const signature = JSON.stringify(choices);
    if (field.signature !== signature) {
      field.signature = signature;
      const buttons = choices.map(({value, label, disabled}) => {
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
      if (!buttons.length) {
        const item = document.createElement("button");
        item.type = "button";
        item.dataset.workEmptyChoice = "";
        item.textContent = control.dataset.workEmpty;
        item.addEventListener("click", () => document.querySelector(`[data-test-tab="${control.dataset.workEmptyTab}"]`)?.click());
        buttons.push(item);
      }
      group.replaceChildren(...buttons);
      if (focused) {
        const matching = buttons.find(item => !item.disabled && item.dataset.workValue === focused.dataset.workValue);
        (matching || buttons.find(item => !item.disabled))?.focus({preventScroll: true});
      }
    }
    for (const item of group.querySelectorAll("button[data-work-value]")) {
      const choice = choices.find(option => option.value === item.dataset.workValue);
      item.disabled = control.disabled || choice.disabled;
      item.setAttribute("aria-pressed", String(control.value === choice.value));
    }
  }

  for (const control of document.querySelectorAll("select[data-work-choices]")) {
    const group = document.createElement("div");
    group.className = "work-choices";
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
    const destination = document.getElementById(returnButton.dataset.workFocus);
    destination?.scrollIntoView({block: "nearest"});
    destination?.focus({preventScroll: true});
  });

  window.rmgWorkViews = {sync};
})();
