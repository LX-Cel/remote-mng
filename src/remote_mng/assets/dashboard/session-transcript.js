/* Read-only projection of the two independent session.observe cursors. */
(() => {
  "use strict";

  const BYTE_LIMIT = 256 * 1024, RETAIN_BYTES = 160 * 1024, COMMAND_LIMIT = 200;
  const BLOCK_CHARS = 8192;
  const validCursor = n => Number.isSafeInteger(n) && n >= 0;
  const byteWidth = c => c < 0x80 ? 1 : c < 0x800 ? 2 : c < 0x10000 ? 3 : 4;

  // The store returns complete UTF-8 characters. Wire cursors count bytes;
  // DOM string indices count UTF-16 code units (including surrogate pairs).
  function advance(text, index, bytes) {
    while (bytes > 0 && index < text.length) {
      const c = text.codePointAt(index);
      bytes -= byteWidth(c);
      index += c > 0xffff ? 2 : 1;
    }
    return index;
  }
  function byteLength(text) {
    let size = 0;
    for (const char of text) size += byteWidth(char.codePointAt(0));
    return size;
  }
  function element(tag, className, text) {
    const el = document.createElement(tag);
    el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
  }

  function create(host, {formatCommand}) {
    let blocks, commands, painted, lastSequence, end, position, floor, storedBytes, trimmed;
    let view, continuation, framedSession;
    function reset() {
      blocks = []; commands = []; painted = new Set();
      lastSequence = end = position = floor = storedBytes = 0;
      trimmed = false; view = continuation = null;
      framedSession = false;
      host.replaceChildren();
    }
    function appendPage(log) {
      const from = log.offset, to = log.next_offset;
      if (!validCursor(from) || !validCursor(to) || to < from || to <= end) return;
      let start = Math.max(from, end);
      const text = log.data || "";
      let index = advance(text, 0, start - from);
      while (index < text.length) {
        let stop = Math.min(index + BLOCK_CHARS, text.length);
        if (stop < text.length && /[\uD800-\uDBFF]/u.test(text[stop - 1])) stop--;
        const part = text.slice(index, stop);
        const next = stop === text.length ? to : start + byteLength(part);
        const tail = blocks.at(-1);
        if (tail && tail.end === start && tail.text.length + part.length <= BLOCK_CHARS) {
          tail.text += part; tail.end = next;
        } else {
          blocks.push({start, end: next, text: part});
        }
        storedBytes += next - start;
        index = stop; start = next;
      }
      // A rotated page may be empty. Its new origin still breaks the old
      // terminal parser and locates any inputs made within the missing range.
      if (!text && from > end) blocks.push({start: from, end: to, text: ""});
      end = to;
    }
    function write(text) {
      if (!text) return;
      if (!view) {
        const pre = element("pre", "session-transcript-output");
        host.append(pre);
        view = globalThis.RmgTerminalText.createView(pre, {continuation, shellDisplay: true});
      }
      view.write(text, false, framedSession);
    }
    function showCommand(item) {
      if (view) {
        view.write("", true, framedSession);
        continuation = view.continuation();
        // The card already separates the output into a new visual line.
        continuation.shellDisplay.lineHasText = false;
        view = null;
      }
      const card = element("div", "session-transcript-command");
      card.append(element("div", "session-transcript-command-meta", item.meta),
        element("code", "session-transcript-command-text", item.text));
      host.append(card); painted.add(item.sequence);
    }
    function paint(rebuild) {
      if (rebuild) {
        host.replaceChildren(); painted.clear(); position = floor; view = null;
        continuation = blocks[0]?.continuation || null;
        if (trimmed) host.append(element("div", "session-transcript-gap", "较早的记录已超出本页显示范围。"));
      }
      const marks = commands.filter(item => item.cursor <= end && !painted.has(item.sequence));
      let m = 0;
      for (const block of blocks) {
        if (block.end <= position) continue;
        if (block.start > position) {
          while (m < marks.length && marks[m].cursor < block.start) showCommand(marks[m++]);
          host.append(element("div", "session-transcript-gap",
            `日志已轮转，可用输出从 ${block.start} 字节处继续。`));
          view = continuation = null; position = block.start;
        }
        if (position === block.start) block.continuation = view?.continuation() || continuation;
        let i = advance(block.text, 0, position - block.start);
        while (m < marks.length && marks[m].cursor <= block.end) {
          const item = marks[m++];
          const cut = advance(block.text, i, item.cursor - position);
          write(block.text.slice(i, cut)); showCommand(item);
          i = cut; position = item.cursor;
        }
        write(block.text.slice(i)); position = block.end;
      }
      while (m < marks.length) showCommand(marks[m++]);
    }
    function update(log, events = [], finished = false, framed = false) {
      const follow = host.scrollHeight - host.scrollTop - host.clientHeight < 80;
      const oldTop = host.scrollTop, previousEnd = end;
      framedSession = framed;
      appendPage(log);
      let added = false, rebuild = false;
      for (const event of events) {
        if (!validCursor(event.sequence) || event.sequence <= lastSequence) continue;
        lastSequence = event.sequence;
        if (!validCursor(event.cursor) || event.cursor < floor) continue;
        const command = formatCommand(event);
        if (!command) continue;
        commands.push({cursor: event.cursor, sequence: event.sequence, text: command.text, meta: command.meta});
        added = true; rebuild ||= event.cursor < position;
      }
      if (added) commands.sort((a, b) => a.cursor - b.cursor || a.sequence - b.sequence);
      if (commands.length > COMMAND_LIMIT) {
        commands.splice(0, commands.length - Math.floor(COMMAND_LIMIT * 0.8));
        trimmed = rebuild = true;
      }
      if (previousEnd === end && !added) {
        if (finished) view?.write("", true, framedSession);
        return;
      }
      paint(rebuild);
      // Evict in batches. Checkpoints keep OSC/CSI payloads inert even when
      // the beginning of their control sequence has just been evicted.
      if (storedBytes > BYTE_LIMIT || blocks.length > 256) {
        while (blocks.length && (storedBytes > RETAIN_BYTES || blocks.length > 128)) {
          const oldest = blocks.shift();
          floor = oldest.end; storedBytes -= oldest.end - oldest.start;
        }
        commands = commands.filter(item => item.cursor >= floor);
        trimmed = true; paint(true);
      }
      if (finished) view?.write("", true, framedSession);
      host.scrollTop = follow ? host.scrollHeight : oldTop;
    }
    reset();
    return Object.freeze({update, reset});
  }
  globalThis.rmgSessionTranscript = Object.freeze({create});
})();
