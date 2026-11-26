/* Incremental, read-only terminal text projection. Raw logs remain unchanged.
 * This is a line-oriented display, not a full VT screen or an input terminal.
 */
(() => {
  "use strict";

  const DEFAULT_LIMIT = 600000;
  const MAX_PARAMETER_CHARS = 256;
  const MAX_MOVEMENT = 10000;
  const MAX_RETAINED_ROWS = 10000;

  function createView(element, options = {}) {
    const requested = Number(options.maxChars ?? DEFAULT_LIMIT);
    const maxChars = Number.isFinite(requested) ? Math.max(1, Math.min(DEFAULT_LIMIT, Math.floor(requested))) : DEFAULT_LIMIT;
    const maxMovement = Math.min(MAX_MOVEMENT, maxChars);
    const maxRows = Math.min(MAX_RETAINED_ROWS, maxChars + 1);
    let lines, first, row, column, saved, units;
    let state, parameters, stringKind, pendingHigh;

    function line() { return {cells: [], first: 0, units: 0}; }
    function length(item) { return item.cells.length - item.first; }
    function parserReset() { state = "text"; parameters = ""; stringKind = ""; pendingHigh = ""; }
    function compact() {
      if (first > 1024 && first * 2 > lines.length) {
        lines = lines.slice(first); row -= first;
        if (saved) saved.row = Math.max(0, saved.row - first);
        first = 0;
      }
    }
    function prune() {
      while ((units > maxChars || lines.length - first > maxRows) && first < lines.length - 1) {
        units -= lines[first].units + 1;
        lines[first++] = null;
        row = Math.max(first, row);
        if (saved) saved.row = Math.max(first, saved.row);
      }
      const item = lines[first];
      let removed = 0;
      while (units > maxChars && item.first < item.cells.length) {
        const size = item.cells[item.first].length;
        item.cells[item.first++] = null;
        item.units -= size; units -= size; removed++;
      }
      if (removed) {
        if (row === first) column = Math.max(0, column - removed);
        if (saved?.row === first) saved.column = Math.max(0, saved.column - removed);
        if (item.first > 4096 && item.first * 2 > item.cells.length) {
          item.cells = item.cells.slice(item.first); item.first = 0;
        }
      }
      compact();
    }
    function replace(item, cells) {
      units -= item.units;
      item.cells = cells; item.first = 0;
      item.units = cells.reduce((total, cell) => total + cell.length, 0);
      units += item.units;
    }
    function ensureRow(index) {
      // Keep an extra row only long enough for prune() to scroll the old one.
      // Repeated large cursor jumps cannot create hundreds of thousands of rows.
      index = Math.max(first, Math.min(first + maxRows, index));
      while (lines.length <= index) { lines.push(line()); units++; }
      row = index; prune();
    }
    function put(character) {
      const item = lines[row];
      // Cursor movements may introduce blanks, but never an unbounded sparse array.
      column = Math.min(column, length(item) + maxMovement, maxChars);
      while (length(item) < column) { item.cells.push(" "); item.units++; units++; }
      const index = item.first + column;
      const previous = item.cells[index] || "";
      item.cells[index] = character;
      item.units += character.length - previous.length;
      units += character.length - previous.length;
      column++; prune();
    }
    function newline() {
      ensureRow(row + 1);
      // Non-PTY logs can contain bare LF; keep their lines readable as well.
      column = 0;
    }
    function clearLine(mode) {
      const item = lines[row];
      const cells = item.cells.slice(item.first);
      if (mode === 0) cells.splice(column);
      else if (mode === 1) {
        const end = Math.min(column + 1, maxChars);
        while (cells.length < end) cells.push(" ");
        cells.fill(" ", 0, end);
      } else if (mode === 2) cells.length = 0;
      replace(item, cells); prune();
    }
    function clearDisplay(mode) {
      if (mode === 2 || mode === 3) {
        lines = [line()]; first = row = column = units = 0; saved = null;
      } else if (mode === 0) {
        clearLine(0);
        for (let index = row + 1; index < lines.length; index++) units -= lines[index].units + 1;
        lines.length = row + 1;
      } else if (mode === 1) {
        for (let index = first; index < row; index++) replace(lines[index], []);
        clearLine(1);
      }
    }
    function applyCsi(final) {
      // Only numeric parameters affect this text view. Private modes, colours,
      // queries and unsupported extensions are consumed without side effects.
      if (!/^[0-9;]*$/.test(parameters)) return;
      const values = parameters.split(";").map(value => {
        const number = Number(value);
        return Number.isFinite(number) ? Math.min(maxMovement, number) : maxMovement;
      });
      const count = values[0] || 1;
      const position = value => Math.max(0, (value || 1) - 1);
      const item = lines[row];
      if (final === "A") row = Math.max(first, row - count);
      else if (final === "B" || final === "e") ensureRow(row + count);
      else if (final === "C" || final === "a") column = Math.min(maxChars, column + count);
      else if (final === "D") column = Math.max(0, column - count);
      else if (final === "E") { ensureRow(row + count); column = 0; }
      else if (final === "F") { row = Math.max(first, row - count); column = 0; }
      else if (final === "G" || final === "`") column = position(values[0]);
      else if (final === "H" || final === "f") { ensureRow(first + position(values[0])); column = position(values[1]); }
      else if (final === "d") ensureRow(first + position(values[0]));
      else if (final === "J") clearDisplay(values[0] || 0);
      else if (final === "K") clearLine(values[0] || 0);
      else if (final === "s") saved = {row, column};
      else if (final === "u" && saved) { ensureRow(saved.row); column = Math.min(maxChars, saved.column); }
      else if (final === "P" || final === "@" || final === "X") {
        const cells = item.cells.slice(item.first);
        if (final === "P") cells.splice(column, count);
        else {
          const end = Math.min(maxChars, column + count);
          while (cells.length < column) cells.push(" ");
          if (final === "@") cells.splice(column, 0, ...Array(end - column).fill(" "));
          else { while (cells.length < end) cells.push(" "); cells.fill(" ", column, end); }
          // Inserting blanks must not grow a single row past the display budget.
          if (cells.length > maxChars) cells.length = maxChars;
        }
        replace(item, cells); prune();
      }
    }
    function consume(character) {
      const code = character.codePointAt(0);
      if (code === 0x18 || code === 0x1a) { state = "text"; parameters = ""; return; }
      if (state === "string" || state === "stringEscape") {
        if (code === 0x9c || stringKind === "osc" && code === 7 || state === "stringEscape" && character === "\\") {
          state = "text"; stringKind = "";
        } else if (code === 0x1b) state = "stringEscape";
        else state = "string";
        return; // Never retain a string control's payload, however long it is.
      }
      if (code === 0x1b) { state = "escape"; parameters = ""; return; }
      if (code === 0x9b) { state = "csi"; parameters = ""; return; }
      if ([0x90, 0x98, 0x9d, 0x9e, 0x9f].includes(code)) {
        state = "string"; stringKind = code === 0x9d ? "osc" : "other"; return;
      }
      if (state === "escape") {
        if (character === "[") state = "csi";
        else if ("]P_^X".includes(character)) { state = "string"; stringKind = character === "]" ? "osc" : "other"; }
        else if (code >= 0x20 && code <= 0x2f) state = "escapeIntermediate";
        else {
          state = "text";
          if (character === "7") saved = {row, column};
          else if (character === "8" && saved) { ensureRow(saved.row); column = saved.column; }
          else if (character === "D" || character === "E") newline();
          else if (character === "M") row = Math.max(first, row - 1);
          else if (character === "c") clearDisplay(2);
        }
        return;
      }
      if (state === "escapeIntermediate") {
        if (code >= 0x30 && code <= 0x7e) state = "text";
        return;
      }
      if (state === "csi" || state === "csiDiscard") {
        if (code >= 0x40 && code <= 0x7e) {
          if (state === "csi") applyCsi(character);
          state = "text"; parameters = "";
        } else if (code >= 0x20 && code <= 0x3f && state === "csi") {
          if (parameters.length < MAX_PARAMETER_CHARS) parameters += character;
          else { state = "csiDiscard"; parameters = ""; }
        }
        return;
      }
      if (character === "\r") column = 0;
      else if (character === "\n" || character === "\v" || character === "\f") newline();
      else if (character === "\b") column = Math.max(0, column - 1);
      else if (character === "\t") column = Math.min(maxChars, (Math.floor(column / 8) + 1) * 8);
      else if (code === 0x84 || code === 0x85) newline();
      else if (code === 0x8d) row = Math.max(first, row - 1);
      else if (code >= 0x20 && !(code >= 0x7f && code <= 0x9f)) put(character);
    }
    function render() {
      element.textContent = lines.slice(first).map(item => item.cells.slice(item.first).join("")).join("\n");
    }
    function write(raw) {
      let text = pendingHigh + String(raw ?? ""); pendingHigh = "";
      // A JavaScript log page may split a UTF-16 surrogate pair as well as ANSI.
      if (text.length && /[\uD800-\uDBFF]/.test(text.at(-1))) { pendingHigh = text.at(-1); text = text.slice(0, -1); }
      for (const character of text) consume(character);
      render();
    }
    function reset(initialText = "") {
      lines = [line()]; first = row = column = units = 0; saved = null;
      parserReset(); write(initialText);
    }
    function breakStream(message) {
      parserReset(); saved = null;
      row = lines.length - 1; column = length(lines[row]);
      if (column) newline();
      // The marker is local text, not part of the remote control stream.
      for (const character of String(message ?? "")) {
        if (character === "\n" || character === "\r") newline();
        else if (character.codePointAt(0) >= 0x20 && !/[\u007f-\u009f]/.test(character)) put(character);
      }
      newline(); render();
    }
    reset();
    // A command marker can change the display element halfway through an OSC
    // or CSI. Continue consuming the same wire stream on an empty set of rows.
    if (options.continuation) ({state, parameters, stringKind, pendingHigh} = options.continuation);
    function continuation() { return {state, parameters, stringKind, pendingHigh}; }
    return Object.freeze({write, reset, breakStream, continuation});
  }
  globalThis.RmgTerminalText = Object.freeze({createView});
})();
