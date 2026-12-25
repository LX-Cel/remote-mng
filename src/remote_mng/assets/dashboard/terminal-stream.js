"use strict";

// One local socket per active terminal. HTTP is the compatibility path for
// forwarded consoles and browsers which cannot upgrade. Only reads may retry.
window.rmgTerminalStream = function (api) {
  if (typeof WebSocket !== "function" || location.protocol !== "http:" || location.hostname !== "127.0.0.1" ||
      document.querySelector('meta[name="rmg-console-scope"]')?.content === "web_ide_console") return null;

  const protocol = "rmg.terminal.v1";
  let active, retryAt = 0;

  function close(channel = active, failed = false) {
    if (!channel || channel !== active) return;
    active = null;
    if (failed) retryAt = Date.now() + 30000;
    clearTimeout(channel.timer);
    channel.grant.abort();
    channel.resolve(false);
    for (const finish of channel.pending.values()) finish(null);
    channel.socket?.close();
  }

  function start(id) {
    if (active?.id === id) return;
    close();
    if (Date.now() < retryAt) return;
    const channel = active = {id, pending: new Map(), seq: 0, grant: new AbortController()};
    channel.ready = new Promise(resolve => { channel.resolve = resolve; });
    const path = "sessions/" + encodeURIComponent(id) + "/live";
    channel.timer = setTimeout(() => close(channel, true), 1500);
    api(path, {}, false, channel.grant.signal).then(({ticket, input_prefix}) => {
      if (channel !== active) return;
      channel.prefix = input_prefix;
      channel.next = 0;
      const socket = channel.socket = new WebSocket("ws://" + location.host + "/ui/api/" + path, [protocol, ticket]);
      socket.onopen = () => {
        if (socket.protocol !== protocol) return close(channel, true);
        clearTimeout(channel.timer);
        channel.resolve(true);
      };
      socket.onmessage = ({data}) => {
        let reply;
        try { reply = JSON.parse(data); } catch { return close(channel, true); }
        if (!Number.isSafeInteger(reply?.seq) || typeof reply.ok !== "boolean") return close(channel, true);
        channel.pending.get(reply.seq)?.(reply);
      };
      socket.onclose = socket.onerror = () => close(channel, true);
    }).catch(() => close(channel, true));
  }

  function send(channel, frame, timeout, signal) {
    const seq = ++channel.seq;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => close(channel, true), timeout);
      const abort = () => finish(null);
      function finish(reply) {
        clearTimeout(timer);
        signal?.removeEventListener("abort", abort);
        channel.pending.delete(seq);
        if (reply?.ok) return resolve(reply.result);
        // An interrupted observation can resume over HTTP at the last cursor.
        // For input, keep the original request ID and require receipt lookup.
        if (!reply && frame.kind === "observe") return resolve(null);
        const error = new Error(reply?.error?.message || "输入结果待核实。");
        error.code = reply?.error?.code;
        error.details = reply?.error?.details;
        reject(error);
      }
      signal?.addEventListener("abort", abort, {once: true});
      channel.pending.set(seq, finish);
      try { channel.socket.send(JSON.stringify({seq, ...frame})); }
      catch { close(channel, true); }
    });
  }

  return {
    start, close: () => close(),
    inputId(id) {
      if (active?.id !== id || active.socket?.readyState !== WebSocket.OPEN) return null;
      // The manager slides its reserved range forward during typing gaps.
      // Start a fresh sequence on reconnect or before the index wraps.
      if (!active.prefix || active.next >= 2 ** 32) {
        const nonce = crypto.getRandomValues(new Uint8Array(16));
        active.prefix = "key-" + Array.from(nonce, byte => byte.toString(16).padStart(2,"0")).join("");
        active.next = 0;
      }
      return active.prefix + "-" + (active.next++).toString(16).padStart(2,"0");
    },
    async observe(id, cursor, signal) {
      const channel = active;
      if (channel?.id !== id || !await channel.ready || signal.aborted || active !== channel) return null;
      return send(channel, {kind:"observe", ...cursor}, (cursor.wait + 3) * 1000, signal);
    },
    input(id, params, signal) {
      if (active?.id !== id || active.socket?.readyState !== WebSocket.OPEN) return null;
      return send(active, {kind:"input", params}, 8000, signal);
    }
  };
};
