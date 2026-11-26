"use strict";

const assert = require("node:assert/strict");
const {execFile} = require("node:child_process");
const {promisify} = require("node:util");
const {performance} = require("node:perf_hooks");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");

const run = promisify(execFile);

async function rmg(...args) {
  let processResult;
  try {
    processResult = await run(process.env.RMG_SMOKE_CLI, [
      "--json", "--home", process.env.RMG_SMOKE_HOME,
      "--client-id", "shared-terminal-agent", "--client-name", "Build Agent",
      ...args
    ], {env: process.env, timeout: 15000, windowsHide: true});
  } catch (error) {
    // Do not put the argument vector or a terminal control token in test output.
    const code = typeof error.code === "number" ? error.code : "unavailable";
    throw new Error("Isolated CLI operation failed (" + args.slice(0, 2).join(" ") + "): " + code);
  }
  return JSON.parse(processResult.stdout);
}

async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert.equal(url.hostname, "127.0.0.1");
  const session = await rmg("session", "open", "shared-pty", "--request-id", "shared-pty-open");
  const id = session.id;
  const browser = await chromium.launch({executablePath: process.env.RMG_CHROME_PATH});
  const context = await browser.newContext({viewport: {width: 1440, height: 940}});
  const page = await context.newPage();
  page.setDefaultTimeout(12000);
  const failure = observeFailure(page, "shared-terminal");
  try {
    await page.addInitScript(() => {
      window.fixtureCspErrors = [];
      document.addEventListener("securitypolicyviolation", event => window.fixtureCspErrors.push(event.effectiveDirective));
    });
    await page.route("**/*", route => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
    await page.goto(url.href);
    await page.locator('[data-view="sessions"]').click();
    await page.locator('[data-session-id="' + id + '"]').click();

    const viewport = page.locator("#session-terminal");
    const keyboard = viewport.locator("textarea.xterm-helper-textarea");
    const screen = viewport.locator(".xterm-rows");
    await screen.getByText("READY", {exact: false}).waitFor();
    await rmg("session", "step", id, "agent-before", "--request-id", "before-handoff",
      "--expect", "RESULT agent-before", "--timeout", "5", "--token", session.control_token);
    await screen.getByText("RESULT agent-before", {exact: false}).waitFor();
    const seen = await rmg("session", "observe", id, "--limit", "16384");
    assert.ok(seen.output.data.includes("RESULT agent-before"));

    const watcher = await context.newPage();
    await watcher.route("**/*", route => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
    await watcher.goto(url.href);
    await watcher.locator('[data-view="sessions"]').click();
    await watcher.locator('[data-session-id="' + id + '"]').click();
    const spectator = watcher.locator("#session-terminal .xterm-rows");
    await spectator.getByText("RESULT agent-before", {exact: false}).waitFor();
    await page.bringToFront();

    const claim = page.locator("#session-claim");
    if (!(await claim.isVisible())) await page.locator("#session-controls > summary").click();
    await claim.click();
    await page.locator("#action-confirm").click();
    await page.locator("#session-owner").getByText("由此页面控制", {exact: true}).waitFor();
    await keyboard.focus();
    const tabStart = performance.now();
    await page.keyboard.press("Tab");
    await screen.getByText("TAB-KEY", {exact: false}).waitFor();
    const tabMs = Math.round(performance.now() - tabStart);
    await page.keyboard.press("ArrowUp");
    await screen.getByText("HISTORY-KEY", {exact: false}).waitFor();
    await page.keyboard.press("Control+c");
    await screen.getByText("INTERRUPTED", {exact: false}).waitFor();

    await page.keyboard.type("human-");
    await keyboard.evaluate(async input => {
      input.dispatchEvent(new CompositionEvent("compositionstart"));
      input.value = "zhongwen";
      input.dispatchEvent(new CompositionEvent("compositionupdate", {data: input.value}));
      await new Promise(resolve => setTimeout(resolve, 0));
      input.value = "中文";
      input.dispatchEvent(new CompositionEvent("compositionend", {data: input.value}));
      await new Promise(resolve => setTimeout(resolve, 0));
    });
    await page.keyboard.press("Enter");
    await screen.getByText("RESULT human-中文", {exact: false}).waitFor();
    await spectator.getByText("RESULT human-中文", {exact: false}).waitFor();
    assert.notEqual(await watcher.locator("#session-owner").textContent(), "由此页面控制");
    await watcher.close();
    // The clipboard event exercises xterm's browser paste path without reading
    // or replacing the user's desktop clipboard.
    async function paste(text) {
      await keyboard.evaluate((input, value) => {
        const clipboard = new DataTransfer();
        clipboard.setData("text/plain", value);
        input.dispatchEvent(new ClipboardEvent("paste", {bubbles: true, clipboardData: clipboard}));
      }, text);
    }
    await paste("human-paste");
    await page.keyboard.press("Enter");
    await screen.getByText("RESULT human-paste", {exact: false}).waitFor();

    let droppedReply = false;
    await page.route("**/sessions/*/input", async route => {
      if (droppedReply) return route.continue();
      const response = await route.fetch();
      assert.equal(response.status(), 200);
      droppedReply = true;
      await route.abort();
    });
    await paste("human-receipt\r");
    await page.locator("#session-direct-query").click();
    await page.getByText("已核实，原输入已发送。", {exact: true}).waitFor();
    assert.ok(droppedReply);
    await screen.getByText("RESULT human-receipt", {exact: false}).waitFor();
    await keyboard.focus();
    await page.keyboard.type("screen");
    await page.keyboard.press("Enter");
    await screen.getByText("FULL-SCREEN", {exact: false}).waitFor();
    assert.equal(await screen.getByText("RESULT human-中文", {exact: false}).count(), 0);
    await page.keyboard.type("quit-screen");
    await page.keyboard.press("Enter");
    await screen.getByText("NORMAL-SCREEN", {exact: false}).waitFor();
    await page.locator("#session-release").click();
    await page.locator("#session-owner").getByText("仅观察", {exact: true}).waitFor();
    const restored = await rmg("session", "claim", id);
    assert.equal(restored.id, id);
    const handoff = await rmg("session", "observe", id, "--offset", String(seen.output.next_offset),
      "--after-event", String(seen.next_event), "--limit", "16384");
    assert.ok(handoff.output.data.includes("RESULT human-中文"));
    assert.ok(handoff.events.some(event => event.kind === "input" && event.mode === "direct" && event.actor.kind === "console"));
    assert.ok(handoff.events.some(event => event.kind === "release" && event.actor.kind === "console"));
    assert.ok(handoff.events.some(event => event.kind === "claim" && event.actor.id === "shared-terminal-agent"));
    await rmg("session", "step", id, "agent-after", "--request-id", "after-handoff",
      "--expect", "RESULT agent-after", "--timeout", "5", "--token", restored.control_token);
    await screen.getByText("RESULT agent-after", {exact: false}).waitFor();

    await rmg("session", "step", id, "disable-echo", "--request-id", "disable-echo",
      "--expect", "ECHO DISABLED", "--timeout", "5", "--token", restored.control_token);
    await screen.getByText("ECHO DISABLED", {exact: false}).waitFor();
    await rmg("session", "step", id, "agent-no-echo", "--request-id", "silent-command",
      "--expect", "QUIET RESULT", "--timeout", "5", "--token", restored.control_token);
    await screen.getByText("QUIET RESULT", {exact: false}).waitFor();
    assert.ok(!(await screen.textContent()).includes("agent-no-echo"));
    const latestCommand = page.locator("#session-agent-command");
    await latestCommand.getByText("agent-no-echo", {exact: true}).waitFor();

    await rmg("session", "step", id, "synthetic-sensitive-input", "--request-id", "silent-sensitive",
      "--expect", "QUIET RESULT", "--timeout", "5", "--sensitive", "--token", restored.control_token);
    await latestCommand.getByText("敏感命令已隐藏", {exact: true}).waitFor();
    assert.ok(!(await page.locator("#session-agent-commands").textContent()).includes("synthetic-sensitive-input"));

    const telnet = await rmg("session", "open", "shared-telnet", "--request-id", "shared-telnet-open");
    await page.locator("#refresh-sessions").click();
    await page.locator('[data-session-id="' + telnet.id + '"]').click();
    await screen.getByText("TELNET-READY", {exact: false}).waitFor();
    if (!(await claim.isVisible())) await page.locator("#session-controls > summary").click();
    await claim.click();
    await page.locator("#action-confirm").click();
    await page.locator("#session-owner").getByText("由此页面控制", {exact: true}).waitFor();
    await keyboard.focus();
    await page.keyboard.type("human-telnet");
    await page.keyboard.press("Enter");
    await screen.getByText("RESULT human-telnet", {exact: false}).waitFor();
    assert.deepEqual(await page.evaluate(() => window.fixtureCspErrors), []);
    console.log("Agent command remains visible without remote echo, and sensitive input stays hidden.");
    console.log(`Shared terminal: SSH and Telnet, Chinese IME, paste, original receipt recovery, alternate buffer, two live observers/controllers, human audit, same-session handoff. Loopback Tab to display: ${tabMs} ms.`);
  } catch (error) {
    await failure();
    throw error;
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(String(error.stack || error).replace(/https?:\/\/[^\s)"']+/g, "[local URL]"));
  process.exitCode = 1;
});
