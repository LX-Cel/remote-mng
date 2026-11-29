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

(() => {
  const css = globalThis.CSS;
  if (!css?.supports?.("mask-composite", "exclude")) return;
  if (!css.supports("backdrop-filter", "blur(1px)") && !css.supports("-webkit-backdrop-filter", "blur(1px)")) return;
  const main = document.getElementById("main-content");
  const shell = main?.closest(".shell");
  if (!shell) return;

  const surfaces = ".glass-surface";
  const fineMotion = matchMedia("(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)");
  const solidMaterials = matchMedia("(prefers-reduced-transparency: reduce), (prefers-contrast: more), (forced-colors: active)");
  let rim = null;
  let frame = null;

  function project(card, event) {
    const rect = card.getBoundingClientRect();
    const {width, height} = rect;
    if (!width || !height) return null;
    const x = event.clientX - rect.left - width / 2;
    const y = event.clientY - rect.top - height / 2;
    if (Math.abs(x) > width / 2 + 10 || Math.abs(y) > height / 2 + 10) return null;

    const cssRadius = parseFloat(getComputedStyle(card).borderTopRightRadius) || 0;
    const radius = Math.min(cssRadius, width / 2, height / 2);
    const straightX = width / 2 - radius;
    const straightY = height / 2 - radius;
    const cornerX = Math.abs(x) - straightX;
    const cornerY = Math.abs(y) - straightY;
    const distance = Math.hypot(Math.max(0, cornerX), Math.max(0, cornerY))
      + Math.min(0, Math.max(cornerX, cornerY)) - radius;
    const innerRange = Math.min(32, Math.min(width, height) * 0.4);
    const proximity = distance <= 0 ? (innerRange + distance) / (innerRange * 0.75) : (10 - distance) / 7;
    const t = Math.min(1, Math.max(0, proximity));
    if (!t) return null;

    const arc = Math.PI * radius / 2;
    const quarter = straightX + arc + straightY;
    const perimeter = 4 * quarter;
    // Measure clockwise from the top midpoint, keeping the straight edges tangent to each corner.
    let offset;
    if (cornerX > 0 && cornerY > 0) {
      offset = straightX + radius * Math.atan2(cornerX, cornerY);
    } else if (cornerX <= cornerY) {
      offset = Math.abs(x);
    } else {
      offset = quarter - Math.abs(y);
    }
    if (y > 0) offset = 2 * quarter - offset;
    if (x < 0) offset = perimeter - offset;
    return {card, rect, radius, straightX, arc, quarter, perimeter, offset: offset % perimeter, strength: t * t * (3 - 2 * t)};
  }

  function placeRim() {
    const {path, position} = rim;
    const {card, rect: {width, height}, radius, straightX, arc, quarter, perimeter} = path;
    const right = position <= 2 * quarter;
    const top = position <= quarter || position >= 3 * quarter;
    // Reflect the same straight-arc-straight path into the corresponding quarter.
    const half = right ? position : perimeter - position;
    const offset = top ? half : 2 * quarter - half;
    let x = width;
    let y = radius + offset - straightX - arc;
    if (offset < straightX) {
      x = width / 2 + offset;
      y = 0;
    } else if (offset < straightX + arc) {
      const angle = (offset - straightX) / radius;
      x = width - radius + radius * Math.sin(angle);
      y = radius * (1 - Math.cos(angle));
    }
    card.style.setProperty("--glass-light-x", `${(right ? x : width - x) / width * 100}%`);
    card.style.setProperty("--glass-light-y", `${(top ? y : height - y) / height * 100}%`);
  }

  function clearRim() {
    if (frame !== null) cancelAnimationFrame(frame);
    frame = null;
    rim?.path.card.style.removeProperty("--glass-rim-strength");
    rim = null;
  }

  function advanceRim(time) {
    frame = null;
    const {path, position, lastTime} = rim;
    if (!path.card.isConnected || path.card.closest("[hidden]")) {
      clearRim();
      return;
    }
    const {offset, perimeter} = path;
    // Take the shortest route around the closed perimeter, including across the top midpoint.
    const half = perimeter / 2;
    const delta = (offset - position + perimeter + half) % perimeter - half;
    if (Math.abs(delta) < 0.2) {
      rim.position = offset;
    } else {
      const elapsed = Math.max(0, Math.min(time - lastTime, 32));
      const step = delta * (1 - Math.exp(-elapsed / 46));
      rim.position = (position + step + perimeter) % perimeter;
      rim.lastTime = time;
      frame = requestAnimationFrame(advanceRim);
    }
    placeRim();
  }

  function updateRim(event) {
    if (event.pointerType === "touch" || !fineMotion.matches || solidMaterials.matches) {
      clearRim();
      return;
    }
    const hovered = event.target.closest(surfaces);
    let path = hovered && project(hovered, event);
    if (!hovered) {
      for (const card of main.querySelectorAll(surfaces)) {
        const nearby = project(card, event);
        if (nearby && nearby.strength > (path?.strength ?? 0)) path = nearby;
      }
    }
    if (!path) {
      clearRim();
      return;
    }
    const {card, rect, radius, offset, strength} = path;
    const previous = rim?.path;
    if (previous?.card !== card || previous.rect.width !== rect.width || previous.rect.height !== rect.height || previous.radius !== radius) {
      clearRim();
      const scene = shell.getBoundingClientRect();
      const zoom = 1.045;
      card.style.setProperty("--glass-rim-size", `${scene.width * zoom}px ${scene.height * zoom}px`);
      card.style.setProperty("--glass-rim-position", `${(scene.left - rect.left) * zoom + 7}px ${(scene.top - rect.top) * zoom + 5}px`);
      rim = {path, position: offset, lastTime: 0};
      placeRim();
    } else {
      rim.path = path;
      if (frame === null && rim.position !== offset) {
        rim.lastTime = performance.now();
        frame = requestAnimationFrame(advanceRim);
      }
    }
    card.style.setProperty("--glass-rim-strength", String(strength));
  }

  main.addEventListener("pointermove", updateRim, {passive: true});
  main.addEventListener("pointerleave", clearRim);
  main.addEventListener("pointercancel", clearRim);
  window.addEventListener("blur", clearRim);
  window.addEventListener("resize", clearRim);
  fineMotion.addEventListener("change", clearRim);
  solidMaterials.addEventListener("change", clearRim);
})();
