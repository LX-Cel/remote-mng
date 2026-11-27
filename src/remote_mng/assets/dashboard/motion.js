"use strict";

(() => {
  const preference = window.matchMedia?.("(prefers-reduced-motion: reduce)");
  const running = new Map();
  let timing;

  function reveal(element, kind = "content") {
    if (!element?.animate || !preference) return;
    const previous = running.get(element);
    const progress = previous?.animation.effect.getComputedTiming().progress;
    previous?.animation.cancel();
    if (preference.matches || document.hidden || element.closest("[hidden]")) return;
    if (!timing) {
      const style = getComputedStyle(document.documentElement);
      timing = {
        feedback: parseFloat(style.getPropertyValue("--motion-feedback")),
        enter: parseFloat(style.getPropertyValue("--motion-enter")),
        ease: style.getPropertyValue("--motion-ease").trim(),
      };
    }
    if (!Number.isFinite(timing.feedback) || !Number.isFinite(timing.enter) || !timing.ease) return;
    const status = kind === "status";
    const opacity = progress == null ? (status ? .66 : .77) : 1 - (1 - previous.opacity) * (1 - progress);
    const x = progress == null ? (kind === "forward" ? 8 : kind === "back" ? -8 : 0) : previous.x * (1 - progress);
    const y = progress == null ? (kind === "content" ? 4 : 0) : previous.y * (1 - progress);
    const start = status ? {opacity} : {opacity, translate: `${x}px ${y}px`};
    const end = status ? {opacity: 1} : {opacity: 1, translate: "0 0"};
    const animation = element.animate([start, end], {
      duration: status ? timing.feedback : timing.enter, easing: timing.ease,
    });
    running.set(element, {animation, opacity, x: status ? 0 : x, y: status ? 0 : y});
    const forget = () => { if (running.get(element)?.animation === animation) running.delete(element); };
    animation.onfinish = animation.oncancel = forget;
  }

  function text(element, value, {animate = true} = {}) {
    if (!element || element.textContent === String(value)) return false;
    element.textContent = value;
    if (animate) reveal(element, "status");
    return true;
  }

  preference?.addEventListener?.("change", (event) => {
    if (event.matches) for (const {animation} of running.values()) animation.cancel();
  });
  window.rmgMotion = {reveal, text};
})();
