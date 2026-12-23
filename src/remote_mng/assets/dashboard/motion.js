"use strict";

(() => {
  const preference = window.matchMedia?.("(prefers-reduced-motion: reduce)");
  const running = new Map();
  let timing;

  function available() {
    if (preference && !preference.matches && !document.hidden) return true;
    // matches can change before the browser delivers the change event. Settle
    // the previous view now, even if the next reveal skips play() entirely.
    if (running.size) finish();
    return false;
  }

  function cancel(element) {
    const previous = running.get(element);
    if (!previous) return;
    running.delete(element);
    previous.cancel();
  }

  // Changes are committed by the caller. Cancelling a transition must never
  // delay focus, undo a change, or run the previous action's completion code.
  function play(element, frames, pace = "enter") {
    cancel(element);
    if (!available() || !element?.animate || !element.isConnected || element.closest("[hidden]")) return;
    if (!timing) {
      const style = getComputedStyle(document.documentElement);
      timing = {
        feedback: parseFloat(style.getPropertyValue("--motion-feedback")),
        enter: parseFloat(style.getPropertyValue("--motion-enter")),
        easing: style.getPropertyValue("--motion-ease").trim(),
      };
    }
    if (!Number.isFinite(timing[pace]) || !timing.easing) return;
    const animation = element.animate(frames, {duration: timing[pace], easing: timing.easing});
    running.set(element, animation);
    animation.onfinish = animation.oncancel = () => {
      if (running.get(element) === animation) running.delete(element);
    };
  }

  function reveal(element, kind = "content") {
    if (!available() || !element?.animate) return;
    const status = kind === "status";
    const surface = kind === "surface";
    const x = kind === "forward" ? 8 : kind === "back" ? -8 : 0;
    const start = {opacity: status ? .66 : surface ? .87 : .78}, end = {opacity: 1};
    if (!status && !surface) {
      start.translate = x + "px " + (x ? 0 : 4) + "px";
      end.translate = "0 0";
    }
    // Sample only on interruption. Reading a starting value after cancel()
    // would cause a one-frame jump when switching rapidly between views.
    if (running.has(element)) {
      const live = getComputedStyle(element);
      start.opacity = live.opacity;
      if (end.translate) start.translate = live.translate;
    }
    play(element, [start, end], status || surface ? "feedback" : "enter");
  }

  function text(element, value, {animate = true} = {}) {
    if (!element || element.textContent === String(value)) return false;
    element.textContent = value;
    if (animate) reveal(element, "status");
    return true;
  }

  // Capture only the items affected by a discrete move, never a whole list.
  // Measure the painted position before cancelling an in-flight reorder.
  function capture(elements) {
    if (!available()) return () => {};
    const nodes = Array.from(elements);
    const before = nodes.map(node => node?.getBoundingClientRect());
    return (changed = nodes) => {
      if (!available()) return;
      const next = Array.from(changed);
      next.forEach(cancel);
      const after = next.map(node => node?.getBoundingClientRect());
      next.forEach((node, i) => {
        const a = before[i], b = after[i];
        if (!a?.width || !b?.width || b.bottom < 0 || b.top > innerHeight) return;
        const dx = a.left - b.left, dy = a.top - b.top;
        if (Math.abs(dx) + Math.abs(dy) < .5) return;
        if (Math.abs(dx) > b.width || Math.abs(dy) > Math.min(320, innerHeight / 2)) {
          reveal(node, "status");
        } else {
          play(node, [{translate: dx + "px " + dy + "px"}, {translate: "0 0"}]);
        }
      });
    };
  }

  // Keep one highlight on the selected button. The labels, click areas and
  // focus rings never move. An interrupted change starts at the painted rect.
  const selections = new WeakMap();
  function segment(group) {
    const item = group?.querySelector?.(':scope > button:is([aria-pressed="true"],[aria-current="page"])');
    let marker = selections.get(group);
    if (!item) {
      if (marker) {
        cancel(marker);
        marker.remove();
      }
      return;
    }
    if (marker?.parentElement === item) return;
    if (!marker) {
      marker = document.createElement("span");
      marker.className = "segment-selection";
      marker.setAttribute("aria-hidden", "true");
      selections.set(group, marker);
    }
    const start = marker.isConnected && available() && marker.getBoundingClientRect();
    cancel(marker);
    item.prepend(marker);
    if (!start?.width) return;
    const end = marker.getBoundingClientRect();
    if (!end.width) return;
    if (Math.abs(start.y - end.y) > 2) return reveal(marker, "status");
    const dx = start.x - end.x + (start.width - end.width) / 2;
    if (Math.abs(dx) < .5) return;
    play(marker, [
      {transform: "translateX(" + dx + "px) scaleX(" + start.width / end.width + ")"},
      {transform: "none"},
    ], "feedback");
  }

  function finish() {
    for (const animation of running.values()) animation.cancel();
    running.clear();
  }
  preference?.addEventListener?.("change", finish);
  document.addEventListener("visibilitychange", finish);
  window.addEventListener("resize", finish, {passive: true});
  window.rmgMotion = {reveal, text, capture, segment};

  const sidebar = document.getElementById("workspace-navigation");
  if (!sidebar?.querySelector) return; // The independent update monitor uses only feedback.
  const marker = document.createElement("span");
  marker.className = "nav-selection";
  marker.setAttribute("aria-hidden", "true");
  function markNavigation() {
    const current = sidebar.querySelector('[aria-current="page"]');
    if (!current || marker.parentElement === current) return;
    const move = marker.isConnected && !sidebar.inert && capture([marker]);
    current.prepend(marker);
    if (move) move();
  }
  markNavigation();
  document.addEventListener("rmg:view-changed", event => {
    if (!event.detail.changed) return;
    markNavigation();
    // Opacity only: translating a page would move fixed menus and change
    // scroll extents. The selected marker and heading carry the direction.
    const page = document.querySelector("[data-page]:not([hidden])");
    if (page && !page.querySelector(".xterm:focus-within")) reveal(page, "surface");
  });
  document.addEventListener("change", event => {
    const input = event.target;
    if (event.isTrusted && input.matches?.('input:is([type="checkbox"],[type="radio"])')) {
      play(input, [{scale: ".88"}, {scale: "1"}], "feedback");
    }
  });
})();
