"use strict";

// Paint only at command anchors that the manager tied to a framed execution.
// Never parse a prompt, inject escape sequences or put labels into copyable
// terminal text. A native app gets the whole screen, including the last cell.
window.rmgTerminalStamps = function ({direct,inspector}) {
  const {status} = window.rmgTerminalKit;
  const receipts = new Map(), active = new Map();
  let enabled = true, host;
  function remove(key,entry) {
    entry.row.removeAttribute("data-rmg-receipt");
    entry.button.remove();
    active.delete(key);
  }
  function clear() {
    for (const [key,entry] of active) remove(key,entry);
  }
  function create(key,row,screen) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "term-stamp";
    button.dataset.receiptId = key;
    // The keyboard equivalent is the ordered, fully accessible block list.
    // Avoid hundreds of extra tab stops as the buffer scrolls.
    button.tabIndex = -1;
    for (const type of ["pointerdown","mousedown","touchstart"]) {
      button.addEventListener(type,event => event.stopPropagation());
    }
    button.addEventListener("click",event => {
      event.stopPropagation();
      inspector.focusBlock(key);
    });
    screen.append(button);
    const entry = {row,button};
    active.set(key,entry);
    return entry;
  }
  function paint(term,anchors) {
    const buffer = term?.buffer.active;
    if (!enabled || !anchors.size || buffer?.type !== "normal" || term.options.screenReaderMode) {
      if (active.size) clear();
      return;
    }
    if (host?.parent !== term.element) {
      clear();
      const screen = term.element.querySelector(".xterm-screen");
      host = {parent:term.element,screen,rows:screen?.querySelector(".xterm-rows")};
    }
    if (!host.rows) return;
    const first = buffer.viewportY, end = first + term.rows;
    for (const [key,entry] of active) {
      const anchor = anchors.get(key);
      if (!anchor || anchor.isDisposed || entry.row !== host.rows.children[anchor.line - first]) remove(key,entry);
    }
    for (const [key,marker] of anchors) {
      if (marker.isDisposed || marker.line < first || marker.line >= end) continue;
      const line = marker.line - first, row = host.rows.children[line];
      const info = receipts.get(key);
      if (!info || !row) continue;
      const entry = active.get(key) || create(key,row,host.screen);
      const {button} = entry;
      if (entry.info !== info) {
        entry.info = info;
        const state = info.receipt.state;
        row.dataset.rmgReceipt = state;
        button.dataset.tone = state;
        const label = status(info.receipt);
        button.dataset.caption = label;
        button.dataset.actor = info.actor ? info.actor + "  ·  " : "";
        button.title = [info.actor,label,"查看命令与输出"].filter(Boolean).join(" · ");
        button.setAttribute("aria-label",button.title);
      }
      if (entry.rows !== term.rows || entry.index !== line) {
        entry.index = line;
        entry.rows = term.rows;
        button.style.top = 100 * line / term.rows + "%";
        button.style.height = 100 / term.rows + "%";
      }
      // Reserve the right edge only if there are enough genuinely blank
      // cells. Treat full-width, ANSI backgrounds and the cursor as occupied.
      const text = buffer.getLine(marker.line);
      let blank = 0;
      if (text && marker.line !== buffer.baseY + buffer.cursorY) {
        for (let at = term.cols - 1; at >= 0 && blank < 44; --at) {
          const cell = text.getCell(at);
          if (!cell || cell.getWidth() !== 1 || cell.getChars() || !cell.isBgDefault()) break;
          ++blank;
        }
      }
      const compact = blank < 42, hidden = blank < 22 || term.options.fontSize < 12;
      if (button.hidden !== hidden) button.hidden = hidden;
      if (entry.compact !== compact) {
        button.classList.toggle("is-compact",compact);
        entry.compact = compact;
      }
    }
  }
  direct.setCommandLayer(paint);
  return {
    observe(events) {
      let changed = false;
      for (const row of events) {
        const receipt = row.command_receipt;
        if (!receipt?.id || row.command_hidden || row.mode !== "shell") continue;
        const previous = receipts.get(receipt.id);
        if (row.kind !== "input" && !previous) continue;
        const actor = previous?.actor || row.actor?.name || (row.actor?.kind === "console" ? "控制台" : "Agent");
        receipts.set(receipt.id,{receipt,actor});
        if (receipts.size > 4096) receipts.delete(receipts.keys().next().value);
        changed = true;
      }
      if (changed) direct.refreshCommands();
    },
    show(value) { enabled = value; direct.refreshCommands(); },
    reset() { clear(); host = null; receipts.clear(); }
  };
};
