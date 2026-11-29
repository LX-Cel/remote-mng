"use strict";

const assert = require("node:assert/strict");
const {execFile} = require("node:child_process");
const {writeFile} = require("node:fs/promises");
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
  const session = await rmg("session", "shared", "shared-pty");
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
    await page.getByRole("heading", {name: "共享终端", level: 2, exact: true}).first().waitFor();
    const selectedRow = page.locator('[data-session-id="' + id + '"]');
    await page.waitForFunction(id => document.querySelector('[data-session-id="' + id + '"]')?.getAttribute("aria-pressed") === "true", id);

    const viewport = page.locator("#session-terminal");
    const keyboard = viewport.locator("textarea.xterm-helper-textarea");
    const screen = viewport.locator(".xterm-rows");
    const transcript = page.locator("#session-transcript");
    const commandText = transcript.locator(".session-transcript-command-text");
    const replies = transcript.locator(".session-transcript-output");
    const traceMode = page.locator("#session-transcript-mode");
    const rawMode = page.locator("#session-direct-mode");
    const options = page.locator("#session-options > summary");
    const latest = page.locator("#session-agent-command");
    await screen.getByText("READY", {exact: false}).waitFor();
    await viewport.scrollIntoViewIfNeeded();
    const terminalSurface = await viewport.evaluate(host => {
      const root = host.querySelector(".xterm");
      const scroller = root.querySelector(".xterm-scrollable-element");
      const bounds = scroller.getBoundingClientRect();
      const bottom = root.getBoundingClientRect().bottom;
      const gap = bottom - bounds.bottom;
      return {
        gap,
        matchingBackground: getComputedStyle(host).backgroundColor === getComputedStyle(scroller).backgroundColor,
        clearBelowScreen: document.elementFromPoint(bounds.left + 1, bounds.bottom + gap / 2) === root,
      };
    });
    assert.ok(terminalSurface.gap > 0, "The Agent's PTY should remain shorter than this browser viewport");
    assert.ok(terminalSurface.matchingBackground && terminalSurface.clearBelowScreen,
      "The terminal background should fill the area below the PTY without an extra scrollable layer");
    assert.equal(await traceMode.isVisible(), true);
    assert.equal(await keyboard.evaluate(field => document.activeElement === field), false);
    await rmg("session", "step", id, "agent-before", "--request-id", "before-handoff",
      "--expect", "RESULT agent-before", "--timeout", "5", "--token", session.control_token);
    await latest.getByText("agent-before", {exact: true}).waitFor();
    await screen.getByText("RESULT agent-before", {exact: false}).waitFor();
    await options.click();
    await traceMode.click();
    await commandText.getByText("agent-before", {exact: true}).waitFor();
    await replies.getByText("RESULT agent-before", {exact: false}).waitFor();
    await rawMode.click();
    await screen.getByText("RESULT agent-before", {exact: false}).waitFor();
    await traceMode.click();
    await rmg("session", "step", id, "screen", "--request-id", "watch-alternate-enter",
      "--expect", "FULL-SCREEN", "--timeout", "5", "--token", session.control_token);
    await rawMode.click();
    await screen.getByText("FULL-SCREEN", {exact: false}).waitFor();
    assert.equal(await screen.getByText("RESULT agent-before", {exact: false}).count(), 0);
    await traceMode.click();
    await rmg("session", "step", id, "quit-screen", "--request-id", "watch-alternate-exit",
      "--expect", "NORMAL-SCREEN", "--timeout", "5", "--token", session.control_token);
    await replies.getByText("NORMAL-SCREEN", {exact: false}).waitFor();
    await rawMode.click();
    await screen.getByText("RESULT agent-before", {exact: false}).waitFor();
    await traceMode.click();
    const seen = await rmg("session", "observe", id, "--limit", "16384");
    assert.ok(seen.output.data.includes("RESULT agent-before"));

    const watcher = await context.newPage();
    await watcher.route("**/*", route => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
    await watcher.goto(url.href);
    const spectator = watcher.locator("#session-terminal .xterm-rows");
    await spectator.getByText("RESULT agent-before", {exact: false}).waitFor();
    await page.bringToFront();

    const claim = page.locator("#session-claim");
    await claim.click();
    await page.locator("#session-owner").getByText("你正在操作", {exact: true}).waitFor();
    await keyboard.focus();
    await screen.getByText(/TTY-SIZE \d+x\d+/).last().waitFor();
    const rowsBefore = await screen.locator(":scope > div").count();
    await page.setViewportSize({width: 1440, height: 660});
    await page.waitForFunction(before => document.querySelector(".xterm-rows").children.length < before, rowsBefore);
    const rowsAfter = await screen.locator(":scope > div").count();
    await screen.getByText(new RegExp("TTY-SIZE \\d+x" + rowsAfter + "\\b")).last().waitFor();
    assert.ok(await keyboard.evaluate(field => document.activeElement === field));
    await page.setViewportSize({width: 1440, height: 940});
    await page.waitForFunction(before => document.querySelector(".xterm-rows").children.length === before, rowsBefore);
    const tabStart = performance.now();
    await page.keyboard.press("Tab");
    await screen.getByText("TAB-KEY", {exact: false}).waitFor();
    const tabMs = Math.round(performance.now() - tabStart);
    await page.keyboard.press("ArrowUp");
    await screen.getByText("HISTORY-KEY", {exact: false}).waitFor();
    await page.keyboard.press("Control+c");
    await screen.getByText("INTERRUPTED", {exact: false}).waitFor();
    await page.keyboard.type("c");
    await screen.getByText("c", {exact: true}).waitFor();
    await page.keyboard.type("-live");
    await page.keyboard.press("Enter");
    await screen.getByText("RESULT c-live", {exact: false}).waitFor();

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
    assert.notEqual(await watcher.locator("#session-owner").textContent(), "你正在操作");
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
    await page.waitForFunction(() => !document.querySelector("#session-transcript-mode").disabled);

    const shortcut = page.locator("#session-terminal-hint").getByText("Shift+Esc 将焦点移出终端", {exact: true});
    await shortcut.waitFor();
    const footerGeometry = () => viewport.evaluate(terminal => {
      const bounds = terminal.getBoundingClientRect();
      return ["#session-terminal-hint span", "#session-screen-reader", "#session-options"].map(selector => {
        const element = document.querySelector(selector).getBoundingClientRect();
        return [element.left - bounds.left, element.top - bounds.bottom, element.width, element.height];
      });
    });
    const idleFooter = await footerGeometry();
    let releaseReply;
    const heldReply = new Promise(resolve => { releaseReply = resolve; });
    let droppedReply = false;
    await page.route("**/sessions/*/input", async route => {
      if (droppedReply) return route.continue();
      const response = await route.fetch();
      assert.equal(response.status(), 200);
      await heldReply;
      droppedReply = true;
      await route.abort();
    });
    try {
      await paste("human-receipt\r");
      // The delivered bytes are visible while the browser is still waiting for its receipt.
      await screen.getByText("RESULT human-receipt", {exact: false}).waitFor();
      assert.equal(await shortcut.isVisible(), true);
      assert.equal(await traceMode.isDisabled(), true);
      assert.deepEqual(await footerGeometry(), idleFooter,
        "Pending terminal input moved the shortcut, screen-reader toggle or activity panel");
      await page.keyboard.press("Shift+Escape");
      assert.ok(await viewport.evaluate(terminal => {
        const focus = document.activeElement;
        return focus instanceof HTMLElement && focus.id && !terminal.contains(focus);
      }), "Shift+Esc should move focus out of xterm while input is pending");
      assert.equal(await traceMode.isDisabled(), true);
    } finally { releaseReply(); }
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
    await screen.getByText("NORMAL-SCREEN", {exact: false}).last().waitFor();
    const pendingReturn = rmg("session", "wait-return", id, "--wait-timeout", "12");
    pendingReturn.catch(() => {});
    const owner = page.locator("#session-owner");
    await owner.getByText("你正在操作 · Claude 等待归还", {exact: true}).waitFor();
    await page.locator("#session-release").click();
    await owner.getByText("已归还 · 等待 Claude 接回", {exact: true}).waitFor();
    const returned = await pendingReturn;
    assert.equal(returned.state, "ready");
    assert.equal(returned.session_id, id);
    assert.equal(await page.locator("#session-feedback").isVisible(), false);
    const restored = await rmg("session", "claim", id);
    assert.equal(restored.id, id);
    await owner.getByText("Build Agent 已接回", {exact: true}).waitFor();
    const handoff = await rmg("session", "observe", id, "--offset", String(seen.output.next_offset),
      "--after-event", String(seen.next_event), "--limit", "16384");
    assert.ok(handoff.output.data.includes("RESULT human-中文"));
    assert.ok(handoff.events.some(event => event.kind === "input" && event.mode === "direct" && event.actor.kind === "console"));
    assert.ok(handoff.events.some(event => event.kind === "release" && event.actor.kind === "console"));
    assert.ok(handoff.events.some(event => event.kind === "claim" && event.actor.id === "shared-terminal-agent"));
    await rmg("session", "step", id, "agent-after", "--request-id", "after-handoff",
      "--expect", "RESULT agent-after", "--timeout", "5", "--token", restored.control_token);
    await rawMode.click();
    await screen.getByText("RESULT agent-after", {exact: false}).waitFor();

    await traceMode.click();
    await rmg("session", "step", id, "disable-echo", "--request-id", "disable-echo",
      "--expect", "ECHO DISABLED", "--timeout", "5", "--token", restored.control_token);
    await replies.getByText("ECHO DISABLED", {exact: false}).waitFor();
    const completion = rmg("session", "step", id, "agent-no-echo", "--request-id", "silent-command",
      "--expect", "QUIET EXEC COMPLETE", "--timeout", "10", "--token", restored.control_token);
    completion.catch(() => {});
    try {
      await commandText.getByText("agent-no-echo", {exact: true}).waitFor({timeout: 6500});
      await latest.getByText("agent-no-echo", {exact: true}).waitFor();
      assert.ok(!(await transcript.textContent()).includes("QUIET EXEC COMPLETE"));
      assert.ok(!(await screen.textContent()).includes("agent-no-echo"));
    } finally {
      await writeFile(process.env.RMG_SMOKE_ECHO_GATE, "", {flag: "wx"});
    }
    assert.ok((await completion).observation.matched);
    await replies.getByText("QUIET EXEC COMPLETE", {exact: false}).waitFor();
    const ordered = await transcript.textContent();
    assert.ok(ordered.indexOf("agent-no-echo") < ordered.indexOf("QUIET EXEC COMPLETE"));
    await rawMode.click();
    await screen.getByText("QUIET EXEC COMPLETE", {exact: false}).waitFor();
    assert.ok(!(await screen.textContent()).includes("agent-no-echo"));
    await traceMode.click();

    await rmg("session", "step", id, "synthetic-sensitive-input", "--request-id", "silent-sensitive",
      "--expect", "QUIET RESULT", "--timeout", "5", "--sensitive", "--token", restored.control_token);
    await commandText.getByText("敏感命令已隐藏", {exact: true}).waitFor();
    assert.ok(!(await transcript.textContent()).includes("synthetic-sensitive-input"));

    await rawMode.click();
    await rmg("session", "step", id, "scroll-fill", "--request-id", "scroll-fill",
      "--expect", "SCROLL-HISTORY-END", "--timeout", "5", "--token", restored.control_token);
    await screen.getByText("SCROLL-HISTORY-END", {exact: true}).waitFor();
    await viewport.scrollIntoViewIfNeeded();
    await viewport.locator(".xterm-screen").hover();
    await page.mouse.wheel(0, -360);
    const followOutput = page.getByRole("button", {name: "回到最新输出"});
    await followOutput.waitFor();
    await page.waitForFunction(() => !document.querySelector(".xterm-rows").textContent.includes("SCROLL-HISTORY-END"));
    const olderRows = await screen.locator(":scope > div").allTextContents();
    assert.ok(olderRows.some(row => row.includes("SCROLL-HISTORY-")));
    await rmg("session", "step", id, "scroll-more", "--request-id", "scroll-more",
      "--expect", "SCROLL-PLAIN", "--timeout", "5", "--token", restored.control_token);
    await latest.getByText("scroll-more", {exact: true}).waitFor();
    // The command receipt renders before the async xterm write.
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.deepEqual(await screen.locator(":scope > div").allTextContents(), olderRows);
    await followOutput.click();
    const colors = async rows => {
      const green = rows.getByText("SCROLL-GREEN", {exact: true});
      const plain = rows.getByText("SCROLL-PLAIN", {exact: true});
      await green.waitFor();
      return Promise.all([green.evaluate(node => getComputedStyle(node).color),
        plain.evaluate(node => getComputedStyle(node).color)]);
    };
    assert.deepEqual(await colors(screen), ["rgb(128, 204, 149)", "rgb(231, 237, 245)"]);
    assert.equal(await followOutput.isVisible(), false);
    const replay = await context.newPage();
    await replay.goto(url.href);
    assert.deepEqual(await colors(replay.locator("#session-terminal .xterm-rows")),
      ["rgb(128, 204, 149)", "rgb(231, 237, 245)"]);
    await replay.close();
    await page.bringToFront();

    const telnet = await rmg("session", "open", "shared-telnet", "--request-id", "shared-telnet-open");
    await page.locator("#refresh-sessions").click();
    assert.equal(await selectedRow.getAttribute("aria-pressed"), "true");
    const chooser = await context.newPage();
    await chooser.goto(url.href);
    await chooser.locator('[data-session-id="' + telnet.id + '"]').waitFor();
    assert.equal(await chooser.locator("#session-list [aria-pressed=true]").count(), 0);
    assert.equal(await chooser.locator("#session-empty-title").textContent(), "选择一个会话");
    await chooser.close();
    await page.locator('[data-session-id="' + telnet.id + '"]').click();
    await screen.getByText("TELNET-READY", {exact: false}).waitFor();
    await claim.click();
    await page.locator("#session-owner").getByText("你正在操作", {exact: true}).waitFor();
    assert.ok(await viewport.isVisible());
    await keyboard.focus();
    await page.keyboard.type("human-telnet");
    await page.keyboard.press("Enter");
    await screen.getByText("RESULT human-telnet", {exact: false}).waitFor();
    assert.deepEqual(await page.evaluate(() => window.fixtureCspErrors), []);
    console.log("The watch view shows the Agent command before the first remote output, then its actual output below it. Raw terminal contents and sensitive input stay separate.");
    console.log(`Shared terminal: stable shortcut and footer while input is pending, Shift+Esc focus escape, original receipt recovery, SSH resize ${rowsBefore} → ${rowsAfter} rows without moving focus, Telnet, Chinese IME, paste, alternate buffer, two live observers/controllers and same-session handoff. Loopback Tab to display: ${tabMs} ms.`);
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
