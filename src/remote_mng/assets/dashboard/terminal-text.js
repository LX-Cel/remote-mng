/* Incremental, read-only terminal text projection. Raw logs remain unchanged.
 * This is a line-oriented display, not a full VT screen or an input terminal.
 */
(() => {
  "use strict";

  const DEFAULT_LIMIT = 600000;
  const MAX_PARAMETER_CHARS = 256;
  const MAX_MOVEMENT = 10000;
  const MAX_RETAINED_ROWS = 10000;
  const FRAME_START = "\x1eRMG:";
  const ECHO_START = "command printf '\\036%s%s";
  const STTY = '"$(command stty -g 2>/dev/null)"';
  const MAX_FRAME = 1024;
  const MAX_COMMAND_ANCHORS = 4096;
  // A framed input is at most 3500 bytes before line wrapping.
  const MAX_ECHO = 8192;
  const FRAME = /^\x1eRMG:([a-f0-9]{32}):(BEGIN|READY:[A-Za-z]*:[^\x1e\x1f\r\n]*|END:[0-9]{1,3}:[A-Za-z]*:[^\x1e\x1f\r\n]*)\x1f$/;

  function wrappedLength(text, start, expected, backwards = false) {
    // Bash readline can repeat the last character after a bare CR at a wrap.
    // Keep both matches when that character is also the next expected one.
    const step = backwards ? -1 : 1;
    let positions = new Set([start]), partial = false;
    for (let index = backwards ? expected.length - 1 : 0;
      index >= 0 && index < expected.length; index += step) {
      const character = expected[index];
      const matched = new Set();
      for (const at of positions) {
        if (text[at] === character) matched.add(at + step);
        if (backwards) {
          if (text[at] === "\r" && text[at - 1] === character) matched.add(at - 2);
          if (text[at] === character && text[at - 1] === "\r" && text[at - 2] === character) matched.add(at - 3);
        } else if (at === text.length) {
          partial = true;
        } else if (index && text[at] === "\r") {
          if (text[at + 1] === character) matched.add(at + 2);
          const repeated = text[at + 1] === expected[index - 1];
          if (repeated && text[at + 2] === character) matched.add(at + 3);
          partial ||= at + 1 === text.length || repeated && at + 2 === text.length;
        }
      }
      if (!matched.size) return partial ? null : 0;
      positions = matched;
    }
    return backwards ? start - Math.min(...positions) : Math.max(...positions) - start;
  }

  function readFrame(text, start) {
    const prefix = text.slice(start, start + FRAME_START.length);
    if (prefix !== FRAME_START) return {length: FRAME_START.startsWith(prefix) ? null : 0};
    const candidate = text.slice(start, start + MAX_FRAME);
    const end = candidate.slice(1).search(/[\x1e\x1f\r\n]/) + 1;
    if (end === 0) return {length: candidate.length < MAX_FRAME ? null : 0};
    const match = FRAME.exec(candidate.slice(0, end + 1));
    return match ? {length: end + 1, nonce: match[1], kind: match[2].split(":")[0]} : {length: 0};
  }

  function echoControls(text, frame) {
    // Verify the generated echo against the nonce in the binary frame. The
    // same command-looking text in ordinary output is left alone.
    const end = /(?:\r?\n> )?\r?\n(\x1b\[\?2004l)?\r?$/.exec(text);
    if (!end) return null;
    const controls = end[1] || "";
    const wire = text.slice(0, end.index);
    const prefix = "'RMG:" + frame.nonce + ":'";
    if (frame.kind === "READY") {
      const ready = ECHO_START + ":%s:%s\\037' " + prefix + " 'READY' \"$-\" " + STTY;
      return wrappedLength(wire, 0, ready) === wire.length ? controls : null;
    }
    if (frame.kind !== "BEGIN") return null;
    const variable = "_rmg_rc_" + frame.nonce;
    const begin = ECHO_START + "\\037' " + prefix + " 'BEGIN'; eval ";
    const close = "; " + variable + "=$?; " + ECHO_START + ":%s:%s:%s\\037' " + prefix +
      " 'END' \"$" + variable + "\" \"$-\" " + STTY + "; unset " + variable;
    const first = wrappedLength(wire, 0, begin);
    const last = wrappedLength(wire, wire.length - 1, close, true);
    return first && last && wire.length > first + last ? controls : null;
  }

  function utf8Width(code) {
    return code < 0x80 ? 1 : code < 0x800 ? 2 : code < 0x10000 ? 3 : 4;
  }

  function commandPositions(text, pending, page) {
    const frames = page?.command_frames;
    const positions = new Map();
    if (!Array.isArray(frames) || !frames.length || !Number.isSafeInteger(page.offset)) return positions;
    let offset = page.offset, index = 0;
    for (const character of pending) offset -= utf8Width(character.codePointAt(0));
    const ordered = frames.filter(frame => Number.isSafeInteger(frame?.offset) && frame.offset >= offset &&
      typeof frame.id === "string" && frame.id).sort((left, right) => left.offset - right.offset);
    // The display parser indexes strings in UTF-16; the raw log uses UTF-8.
    // Translate the binding positions once, including a pending split marker.
    for (const frame of ordered) {
      while (offset < frame.offset && index < text.length) {
        const code = text.codePointAt(index);
        offset += utf8Width(code);
        index += code >= 0x10000 ? 2 : 1;
      }
      if (offset === frame.offset && text.startsWith(FRAME_START, index)) positions.set(index, frame);
    }
    return positions;
  }

  function commandEcho(binding) {
    if (binding.hidden === true) return "敏感命令已隐藏";
    if (typeof binding.command !== "string" || !binding.command) return "";
    // Only line breaks and tabs from the literal command may act as controls.
    return binding.command.replace(/[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/g,
      character => "\\u" + character.charCodeAt(0).toString(16).padStart(4, "0")).replaceAll("\n", "\r\n");
  }

  function createShellDisplay(checkpoint = {}) {
    let pending = checkpoint.pending || "";
    let activeNonce = checkpoint.activeNonce || null;
    const displayedCommands = new Set();
    // Reuse the plain-text VT parser for one thing: whether a visible line
    // needs a break before the next prompt. Forward the original ANSI bytes.
    const cursor = createView({textContent: ""}, {maxChars: 2, continuation: checkpoint.cursor,
      initialText: checkpoint.lineHasText ? "x" : ""});
    function project(raw, final, framedSession, page = null) {
      const text = pending + String(raw ?? "");
      const positions = page ? commandPositions(text, pending, page) : null;
      const starts = /[c\x1e]/g;
      const display = [], anchors = [];
      let from = 0, displayedChars = 0;
      pending = "";
      function emit(value) {
        if (!value) return;
        display.push(value); displayedChars += value.length; cursor.write(value);
      }
      function lineBreak() { if (cursor.lineHasText()) emit("\r\n"); }
      for (let candidate; (candidate = starts.exec(text));) {
        const start = candidate.index;
        let frameAt = start, echo = null;
        if (candidate[0] === "c") {
          const prefix = wrappedLength(text, start, ECHO_START);
          if (prefix === 0) continue;
          if (prefix === null) {
            if (final || activeNonce) continue;
            emit(text.slice(from, start)); pending = text.slice(start); from = text.length; break;
          }
          frameAt = text.indexOf("\x1e", start + prefix);
          if (frameAt < 0) {
            if (final || activeNonce || text.length - start >= MAX_ECHO) continue;
            emit(text.slice(from, start)); pending = text.slice(start); from = text.length; break;
          }
          if (frameAt - start >= MAX_ECHO) continue;
        } else if (!activeNonce && !framedSession && !page) continue;
        const frame = readFrame(text, frameAt);
        if (frame.length === null && !final) {
          emit(text.slice(from, start)); pending = text.slice(start); from = text.length; break;
        }
        if (!frame.length) continue;
        if (frame.kind === "END" && activeNonce !== frame.nonce) continue;
        const binding = frame.kind === "BEGIN" ? positions?.get(frameAt) : null;
        const command = binding?.nonce === frame.nonce ? commandEcho(binding) : "";
        if (frameAt !== start) {
          echo = echoControls(text.slice(start, frameAt), frame);
          if (echo === null) continue;
        } else if (!activeNonce && !framedSession && !command) continue;
        emit(text.slice(from, start));
        from = starts.lastIndex = frameAt + frame.length;
        // A matching byte sequence inside an ANSI control string belongs to
        // that string. Keep it exactly as sent and never insert local text there.
        if (cursor.continuation().state !== "text") {
          emit(text.slice(start, from));
          continue;
        }
        if (echo !== null) emit(echo);
        if (command && !displayedCommands.has(binding.id)) {
          displayedCommands.add(binding.id);
          if (displayedCommands.size > MAX_COMMAND_ANCHORS) displayedCommands.delete(displayedCommands.values().next().value);
          if (echo === null || !cursor.lineHasText()) {
            lineBreak();
            emit("命令 › ");
          }
          anchors.push({id: binding.id, index: displayedChars});
          emit(command);
          if (!command.endsWith("\r\n")) emit("\r\n");
        } else if (echo !== null || frame.kind === "BEGIN" || frame.kind === "END") {
          lineBreak();
        }
        activeNonce = frame.kind === "BEGIN" ? frame.nonce : null;
      }
      emit(text.slice(from));
      return {data: display.join(""), anchors};
    }
    function write(raw, final = false, framedSession = false) {
      return project(raw, final, framedSession).data;
    }
    function projectPage(page, final = false, framedSession = false) {
      return project(page.data, final, framedSession, page);
    }
    function reset() { pending = ""; activeNonce = null; displayedCommands.clear(); cursor.reset(); }
    function continuation() { return {pending, activeNonce, cursor: cursor.continuation(), lineHasText: cursor.lineHasText()}; }
    return Object.freeze({write, projectPage, reset, continuation});
  }

  // Match the bundled xterm's wide ranges for CJK, including extension planes.
  // Combining marks share a cell with their base even across output pages.
  function cellWidth(character) {
    const code = character.codePointAt(0);
    if (code < 0x300) return 1;
    if (/[\u1100-\u115f\u2329\u232a\u2e80-\u3029\u3030-\u303e\u3040-\u3098\u309b-\ua4cf]/u.test(character) ||
        /[\uac00-\ud7a3\uf900-\ufaff\ufe10-\ufe19\ufe30-\ufe6f\uff00-\uff60\uffe0-\uffe6]/u.test(character) ||
        /[\u{20000}-\u{2fffd}\u{30000}-\u{3fffd}]/u.test(character)) return 2;
    if (/[\p{Mn}\p{Me}\u1160-\u11ff\u200b-\u200f\u202a-\u202e\u2060-\u2063\u302e\u302f\ufeff]/u.test(character)) return 0;
    return 1;
  }

  function createView(element, options = {}) {
    const requested = Number(options.maxChars ?? DEFAULT_LIMIT);
    const maxChars = Number.isFinite(requested) ? Math.max(1, Math.min(DEFAULT_LIMIT, Math.floor(requested))) : DEFAULT_LIMIT;
    const maxColumns = maxChars * 2;
    const maxMovement = Math.min(MAX_MOVEMENT, maxColumns);
    const maxRows = Math.min(MAX_RETAINED_ROWS, maxChars + 1);
    let lines, first, row, column, saved, units;
    let state, parameters, stringKind, pendingHigh;
    const shellDisplay = options.shellDisplay ? createShellDisplay(options.continuation?.shellDisplay) : null;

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
      while (item.first < item.cells.length && (units > maxChars || item.cells[item.first] === "")) {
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
    // A wide glyph occupies [text, ""]. If an edit cuts through it, blank
    // both cells first so the unaffected side remains in its original column.
    function splitGlyph(cells, at) {
      if (cells[at] !== "") return 0;
      const delta = 2 - cells[at - 1].length;
      cells[at - 1] = cells[at] = " ";
      return delta;
    }
    function put(character) {
      const item = lines[row];
      const width = cellWidth(character);
      if (!width) {
        if (!column || column > length(item)) return;
        let index = item.first + column - 1;
        if (item.cells[index] === "") index--;
        item.cells[index] += character;
        item.units += character.length; units += character.length;
        prune();
        return;
      }
      // Cursor movements may introduce blanks, but never an unbounded sparse array.
      column = Math.min(column, length(item) + maxMovement, maxColumns);
      while (length(item) < column) { item.cells.push(" "); item.units++; units++; }
      const index = item.first + column;
      let delta = character.length;
      if (index < item.cells.length) {
        delta += splitGlyph(item.cells, index) + splitGlyph(item.cells, index + width);
        delta -= item.cells[index].length;
        if (width === 2) delta -= item.cells[index + 1]?.length || 0;
      }
      item.cells[index] = character;
      if (width === 2) item.cells[index + 1] = "";
      item.units += delta; units += delta;
      column += width; prune();
    }
    function newline() {
      ensureRow(row + 1);
      // Non-PTY logs can contain bare LF; keep their lines readable as well.
      column = 0;
    }
    function clearLine(mode) {
      const item = lines[row];
      const cells = item.cells.slice(item.first);
      if (mode === 0) {
        splitGlyph(cells, column);
        cells.splice(column);
      } else if (mode === 1) {
        const end = Math.min(column + 1, maxColumns);
        splitGlyph(cells, end);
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
      else if (final === "C" || final === "a") column = Math.min(maxColumns, column + count);
      else if (final === "D") column = Math.max(0, column - count);
      else if (final === "E") { ensureRow(row + count); column = 0; }
      else if (final === "F") { row = Math.max(first, row - count); column = 0; }
      else if (final === "G" || final === "`") column = position(values[0]);
      else if (final === "H" || final === "f") { ensureRow(first + position(values[0])); column = position(values[1]); }
      else if (final === "d") ensureRow(first + position(values[0]));
      else if (final === "J") clearDisplay(values[0] || 0);
      else if (final === "K") clearLine(values[0] || 0);
      else if (final === "s") saved = {row, column};
      else if (final === "u" && saved) { ensureRow(saved.row); column = Math.min(maxColumns, saved.column); }
      else if (final === "P" || final === "@" || final === "X") {
        const cells = item.cells.slice(item.first);
        splitGlyph(cells, column);
        const end = Math.min(maxColumns, column + count);
        if (final !== "@") splitGlyph(cells, end);
        if (final === "P") cells.splice(column, count);
        else {
          while (cells.length < column) cells.push(" ");
          if (final === "@") cells.splice(column, 0, ...Array(end - column).fill(" "));
          else { while (cells.length < end) cells.push(" "); cells.fill(" ", column, end); }
          // Inserting blanks must not grow a single row past the display budget.
          if (cells.length > maxColumns) {
            splitGlyph(cells, maxColumns);
            cells.length = maxColumns;
          }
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
      else if (character === "\t") column = Math.min(maxColumns, (Math.floor(column / 8) + 1) * 8);
      else if (code === 0x84 || code === 0x85) newline();
      else if (code === 0x8d) row = Math.max(first, row - 1);
      else if (code >= 0x20 && !(code >= 0x7f && code <= 0x9f)) put(character);
    }
    let dirty = false;
    function render() {
      dirty = true;
      if (!options.deferHidden || !element.hidden) flush();
    }
    function flush() {
      if (!dirty) return;
      dirty = false;
      element.textContent = lines.slice(first).map(item => item.cells.slice(item.first).join("")).join("\n");
    }
    function write(raw, final = false, framedSession = false) {
      let text = pendingHigh + (shellDisplay ? shellDisplay.write(raw, final, framedSession) : String(raw ?? "")); pendingHigh = "";
      // A JavaScript log page may split a UTF-16 surrogate pair as well as ANSI.
      if (text.length && /[\uD800-\uDBFF]/.test(text.at(-1))) { pendingHigh = text.at(-1); text = text.slice(0, -1); }
      for (const character of text) consume(character);
      render();
    }
    function reset(initialText = "") {
      lines = [line()]; first = row = column = units = 0; saved = null;
      if (options.deferHidden && element.hidden) element.textContent = "";
      parserReset(); shellDisplay?.reset(); write(initialText);
    }
    function breakStream(message) {
      parserReset(); shellDisplay?.reset(); saved = null;
      row = lines.length - 1; column = length(lines[row]);
      if (column) newline();
      // The marker is local text, not part of the remote control stream.
      for (const character of String(message ?? "")) {
        if (character === "\n" || character === "\r") newline();
        else if (character.codePointAt(0) >= 0x20 && !/[\u007f-\u009f]/.test(character)) put(character);
      }
      newline(); render();
    }
    // Initialise parser state without resetting a supplied display checkpoint.
    lines = [line()]; first = row = column = units = 0; saved = null;
    parserReset();
    write(options.initialText);
    // A command marker can change the display element halfway through an OSC
    // or CSI. Continue consuming the same wire stream on an empty set of rows.
    if (options.continuation) ({state, parameters, stringKind, pendingHigh} = options.continuation);
    function continuation() { return {state, parameters, stringKind, pendingHigh, shellDisplay: shellDisplay?.continuation()}; }
    function lineHasText() { return length(lines[row]) > 0; }
    return Object.freeze({write, reset, breakStream, continuation, lineHasText, flush});
  }
  function createGeometryGuard() {
    // A read-only viewport can reflow line-oriented output. Keep parser state
    // across pages so a split screen operation causes fallback before xterm
    // receives its final byte.
    let state = "text", sequence = "", fixed = false, alternate = false;
    // A row with an unknown column cannot be cleared safely at another width.
    let columns = 0, viewerMinimum = 0, clearingLine = false;
    function unsafe() { fixed = true; sequence = ""; return false; }
    function finishOsc() {
      if (!/^(?:[012];.*|8;[^;]*;.*)$/u.test(sequence)) return unsafe();
      state = "text"; sequence = "";
      return true;
    }
    function accept(data, nativeCols = 0) {
      if (fixed) return false;
      for (const character of data) {
        const code = character.codePointAt(0);
        const printable = code >= 0x20 && !(code >= 0x7f && code <= 0x9f);
        switch (state) {
          case "text":
            if (character === "\r") state = columns === 0 ? "text" : "cr";
            else if (character === "\x1b") state = "escape";
            else if (character === "\x9b") state = "csi";
            else if (character === "\x9d") state = "osc";
            else if (printable) {
              if (columns !== null) columns += code < 0x80 ? 1 : 2;
            } else if (character === "\t" || (character === "\n" && columns !== 0)) columns = null;
            else if (character !== "\n" && character !== "\x07") return unsafe();
            break;
          case "cr":
            if (character === "\n") { state = "text"; columns = 0; }
            else if (character !== "\r") {
              // A shell can clear its old prompt before repainting the row.
              // Leave the last column unused so neither grid can have wrapped.
              if ((character !== "\x1b" && character !== "\x9b") || columns === null ||
                  !Number.isSafeInteger(nativeCols) || columns >= nativeCols) return unsafe();
              clearingLine = true;
              state = character === "\x1b" ? "escape" : "csi";
            }
            break;
          case "escape":
            if (character === "[") state = "csi";
            else if (character === "]" && !clearingLine) state = "osc";
            else return unsafe();
            break;
          case "csi":
            if (code >= 0x40 && code <= 0x7e) {
              const color = character === "m" && /^[0-9;:]*$/.test(sequence);
              const displayMode = (character === "h" || character === "l") &&
                (sequence === "?2004" || sequence === "?25");
              // Bash readline can clear the blank suffix of an append-only
              // row. Any operation that moves into existing text is rejected.
              const clearSuffix = character === "K" && (sequence === "" || sequence === "0");
              if (clearingLine) {
                if (!clearSuffix) return unsafe();
                viewerMinimum = Math.max(viewerMinimum, columns + 1);
                columns = 0;
                clearingLine = false;
              } else if (!color && !displayMode && !clearSuffix) {
                alternate = character === "h" && /^\?(?:47|1047|1049)$/.test(sequence);
                return unsafe();
              }
              state = "text"; sequence = "";
            } else {
              if (!/[0-9;:?]/.test(character) || sequence.length >= MAX_PARAMETER_CHARS) return unsafe();
              sequence += character;
            }
            break;
          case "osc":
            if (character === "\x1b") state = "oscEscape";
            else if (character === "\x07" || character === "\x9c") {
              if (!finishOsc()) return false;
            } else {
              if (!printable || sequence.length >= 4096) return unsafe();
              sequence += character;
            }
            break;
          case "oscEscape":
            if (character !== "\\") return unsafe();
            if (!finishOsc()) return false;
            break;
        }
      }
      return true;
    }
    function reset() {
      state = "text"; sequence = ""; fixed = clearingLine = alternate = false;
      columns = viewerMinimum = 0;
    }
    return Object.freeze({accept, alternate: () => alternate, minimumColumns: () => viewerMinimum, reset});
  }

  globalThis.RmgTerminalText = Object.freeze({createView, createShellDisplay, createGeometryGuard});
})();
