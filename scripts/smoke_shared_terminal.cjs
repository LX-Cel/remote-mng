"use strict";

const assert = require("node:assert/strict");
const {execFile} = require("node:child_process");
const {writeFile} = require("node:fs/promises");
const {promisify} = require("node:util");
const {performance} = require("node:perf_hooks");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");

const run = promisify(execFile);

const rmg = (...args) => invoke("shared-terminal-agent", 0, ...args);

async function invoke(actor, expected, ...args) {
  let processResult;
  try {
    processResult = await run(process.env.RMG_SMOKE_CLI, [
      "--json", "--home", process.env.RMG_SMOKE_HOME,
      "--client-id", actor, "--client-name", "Build Agent",
      ...args
    ], {env: process.env, timeout: 15000, windowsHide: true});
  } catch (error) {
    // Do not put the argument vector or a terminal control token in test output.
    const code = typeof error.code === "number" ? error.code : "unavailable";
    if (code === expected) return JSON.parse(error.stdout);
    throw new Error("Isolated CLI operation failed (" + args.slice(0, 2).join(" ") + "): " + code);
  }
  assert.equal(expected, 0, "The command should have been fenced");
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
      Object.defineProperty(navigator, "clipboard", {value: {
        writeText: async text => { window.fixtureHandoff = text; },
      }});
      document.addEventListener("securitypolicyviolation", event => window.fixtureCspErrors.push(event.effectiveDirective));
    });
    await page.route("**/*", route => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
    // Exercise the HTTP compatibility path and its request/receipt failure hooks.
    await page.route("**/sessions/*/live", route => route.abort());
    await page.goto(url.href);
    // The secondary heading changes from a placeholder to the selected device.
    await page.getByRole("heading", {name: "共享终端", level: 1, exact: true}).waitFor();
    await page.getByRole("heading", {name: "shared-pty", level: 2, exact: true}).waitFor();
    const selectedRow = page.locator('[data-session-id="' + id + '"]');
    await page.waitForFunction(id => document.querySelector('[data-session-id="' + id + '"]')?.getAttribute("aria-pressed") === "true", id);

    const viewport = page.locator("#session-terminal");
    const keyboard = viewport.locator("textarea.xterm-helper-textarea");
    const screen = viewport.locator(".xterm-rows");
    const cdp = await context.newCDPSession(page);
    async function metrics(width, height, deviceScaleFactor) {
      await cdp.send("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor, mobile:false});
      await page.waitForFunction(dpr => devicePixelRatio === dpr, deviceScaleFactor);
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    }
    async function assertCursorVisible() {
      await page.waitForFunction(() => {
        const host = document.getElementById("session-terminal");
        const cursor = host.querySelector(".xterm-cursor")?.getBoundingClientRect();
        const box = host.getBoundingClientRect();
        return cursor && cursor.width && cursor.left >= box.left && cursor.top >= box.top &&
          cursor.right <= box.left + host.clientWidth + 1 && cursor.bottom <= box.top + host.clientHeight + 1;
      });
    }
    async function findAgentInput(browserPage) {
      await browserPage.locator("#term-more").click();
      await browserPage.getByRole("button", {name:"查找 Agent 输入",exact:true}).click();
    }
    const commandHistory = page.locator("#session-command-history");
    const draftMode = page.locator("#session-draft-mode");
    const runFramed = (command, requestId, ...options) => rmg(
      "session", "run", "shared-pty", command, "--session", id, "--confirm-posix",
      "--request-id", requestId, "--timeout", "10", ...options,
    );
    await screen.getByText("READY", {exact: false}).waitFor();
    await viewport.scrollIntoViewIfNeeded();
    assert.equal(await viewport.getAttribute("data-grid"), "fit",
      "A regular SSH observer must fit before the first framed command");
    assert.ok(await viewport.evaluate(host => getComputedStyle(host).backgroundColor ===
      getComputedStyle(host.querySelector(".xterm-scrollable-element")).backgroundColor),
    "The terminal should retain its original background");
    assert.equal(await page.locator("#term-blocks").isVisible(),true);
    assert.equal(await page.locator("#session-find-button").isVisible(),false);
    assert.equal(await commandHistory.isVisible(), false);
    assert.equal(await keyboard.evaluate(field => document.activeElement === field), false);
    const nativeGrid = await rmg("session", "get", id);
    const framed = await runFramed("native-framed", "framed-with-echo");
    assert.equal(framed.exit_code, 0);
    await screen.getByText("FRAMED REAL OUTPUT", {exact: true}).waitFor();
    const visibleLines = await screen.locator(":scope > div").allTextContents();
    const inline = visibleLines.findIndex(row => row.trim() === "fixture> native-framed");
    assert.ok(inline >= 0);
    assert.equal(visibleLines[inline + 1]?.trim(), "FRAMED REAL OUTPUT");
    assert.equal(visibleLines.filter(row => row.includes("native-framed")).length, 1);
    assert.ok(!visibleLines.some(row => /RMG:|command printf/.test(row)));
    await page.waitForFunction(rows =>
      document.querySelector("#session-terminal").dataset.grid === "fit" &&
      document.querySelector(".xterm-rows").children.length > rows, nativeGrid.rows);
    const fittedEdges = await viewport.evaluate(host => ({
      rowOverflow: getComputedStyle(host.querySelector(".xterm-rows > div")).overflow,
      horizontalScroll: host.scrollWidth - host.clientWidth,
    }));
    assert.deepEqual(fittedEdges, {rowOverflow: "visible", horizontalScroll: 0},
      "The fitted terminal must keep the final glyph without outer horizontal overflow");
    const observedGrid = await rmg("session", "get", id);
    assert.equal(observedGrid.cols, nativeGrid.cols, "Viewer fitting must keep the remote columns");
    assert.equal(observedGrid.rows, nativeGrid.rows, "Viewer fitting must keep the remote rows");

    await rmg("session", "step", id, "agent-before", "--request-id", "before-handoff",
      "--expect", "RESULT agent-before", "--timeout", "5", "--token", session.control_token);
    await screen.getByText("RESULT agent-before", {exact: false}).waitFor();
    await page.locator('#term-tabs [aria-selected="true"]').click();
    await metrics(650, 540, 2);
    await page.locator("#session-list-back").click();
    await viewport.waitFor({state:"hidden"});
    await selectedRow.click();
    await viewport.waitFor();
    await screen.getByText("RESULT agent-before", {exact:false}).waitFor();
    await metrics(1440, 940, 1);
    await page.waitForFunction(rows => document.querySelector(".xterm-rows").children.length > rows, nativeGrid.rows);
    assert.equal((await rmg("session", "get", id)).cols, nativeGrid.cols);
    const shellOrigin = await viewport.evaluate(host => {
      const cell = host.querySelector(".xterm-screen").getBoundingClientRect();
      const box = host.getBoundingClientRect();
      return [cell.left - box.left, cell.top - box.top];
    });
    await rmg("session", "step", id, "screen", "--request-id", "watch-alternate-enter",
      "--expect", "FULL-SCREEN", "--timeout", "5", "--token", session.control_token);
    await screen.getByText("FULL-SCREEN", {exact: false}).waitFor();
    assert.equal(await viewport.getAttribute("data-grid"), "fixed", "Fall back before painting the alternate screen");
    assert.equal(await screen.locator(":scope > div").count(), nativeGrid.rows);
    assert.equal(await screen.getByText("RESULT agent-before", {exact: false}).count(), 0);
    const followOutput = page.getByRole("button", {name: "回到最新输出"});
    const geometry = () => viewport.evaluate(host => {
      const text = host.querySelector(".xterm-rows");
      const {x, y, width, height} = host.getBoundingClientRect();
      const grid = host.querySelector(".xterm-screen").getBoundingClientRect();
      return {frame:[x,y,width,height], color:getComputedStyle(host).backgroundColor,
        origin:[grid.left - x + host.scrollLeft, grid.top - y + host.scrollTop],
        size:parseFloat(getComputedStyle(text).fontSize), label:Number(document.getElementById("term-type").textContent),
        rows:text.childElementCount, scale:devicePixelRatio};
    });
    const settle = () => page.evaluate(() =>
      new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
    await settle();
    const initial = await geometry();
    assert.deepEqual(initial.origin, shellOrigin, "Entering a native application must preserve the shell origin");
    assert.equal(initial.color, "rgb(16, 26, 41)", "The background belongs to the full viewport, not the text grid");
    assert.equal(initial.size, initial.label, "Show the fitted size before the first zoom");
    assert(initial.size > 16 && initial.size < 32);
    const expectZoom = async (size, base = initial) => {
      await settle();
      assert.deepEqual(await geometry(), {...base,size,label:size}, "Only the text should zoom");
      await assertCursorVisible();
    };
    await keyboard.focus();
    await viewport.hover();
    await page.keyboard.down("Control");
    await page.mouse.wheel(0,-120);
    await page.keyboard.up("Control");
    await expectZoom(initial.size + 1);
    await page.keyboard.press("Control+-");
    await expectZoom(initial.size);
    await page.keyboard.press("Control+-");
    await expectZoom(initial.size - 1);
    // After shrinking, the unused bottom right still belongs to this terminal.
    const pane = await viewport.boundingBox();
    await page.mouse.click(pane.x + pane.width - 24, pane.y + pane.height - 24);
    assert(await keyboard.evaluate(el => el === document.activeElement));
    await page.keyboard.press("Control+-");
    await expectZoom(initial.size - 2);
    await page.keyboard.press("Control+0");
    await expectZoom(initial.size);
    // Trackpad micro-deltas add up, but a rapid reversal starts immediately.
    await viewport.evaluate(host => {
      for (const deltaY of [-2,-2,-2,-2,120,-120,120]) {
        const event = new WheelEvent("wheel",{ctrlKey:true,deltaY,cancelable:true});
        host.dispatchEvent(event);
        if (!event.defaultPrevented) throw new Error("Zoom escaped into the browser");
      }
    });
    await expectZoom(initial.size);
    await page.locator("#term-type").click();
    await page.locator("#term-smaller").click();
    await expectZoom(initial.size - 1);
    await page.locator("#term-larger").click();
    await expectZoom(initial.size);
    await page.locator("#term-size-value").click();
    const palette = page.getByLabel("配色",{exact:true});
    for (const [theme,color] of [["paper","rgb(248, 249, 251)"],["graphite","rgb(27, 28, 31)"],["midnight",initial.color]]) {
      await palette.selectOption(theme);
      await settle();
      assert.deepEqual(await geometry(),{...initial,color});
    }
    await page.keyboard.press("Escape");
    await expectZoom(initial.size);
    // Coarse-pointer targets reserve more toolbar space before the pinch.
    await cdp.send("Emulation.setTouchEmulationEnabled",{enabled:true,maxTouchPoints:2});
    await page.waitForFunction(() => matchMedia("(pointer:coarse)").matches);
    await settle();
    const touchBase = await geometry(), box = await viewport.boundingBox();
    const pinched = Math.round(touchBase.size * .75);
    const touch = (type, spread) => cdp.send("Input.dispatchTouchEvent",{type,touchPoints:spread ?
      [-1,1].map((sign,id) => ({id:id+1,x:box.x+box.width/2+sign*spread,y:box.y+box.height/2})) : []});
    await touch("touchStart",100);
    await touch("touchMove",75);
    await touch("touchCancel");
    await expectZoom(pinched,touchBase);
    await touch("touchStart",75);
    await touch("touchMove",100);
    await touch("touchEnd");
    await expectZoom(Math.round(pinched * 4/3),touchBase);
    await cdp.send("Emulation.setTouchEmulationEnabled",{enabled:false});
    await page.waitForFunction(() => !matchMedia("(pointer:coarse)").matches);
    await keyboard.press("Control+0");
    await expectZoom(initial.size);
    for (const [width, height, dpr] of [[1920,800,1], [840,1140,1], [390,740,2], [1440,940,1]]) {
      await metrics(width, height, dpr);
      await page.waitForFunction(() => {
        const host = document.querySelector("#session-terminal");
        const screen = host.querySelector(".xterm-screen").getBoundingClientRect();
        const frame = host.querySelector("#session-terminal-grid").getBoundingClientRect();
        const available = host.getBoundingClientRect();
        const style = getComputedStyle(host);
        return getComputedStyle(host).backgroundColor === "rgb(16, 26, 41)" &&
          Number(document.getElementById("term-type").textContent) === parseFloat(getComputedStyle(host.querySelector(".xterm-rows")).fontSize) &&
          Math.abs(screen.width - frame.width) <= 1 && Math.abs(screen.height - frame.height) <= 1 &&
          Math.abs(screen.left + host.scrollLeft - available.left - host.clientLeft - parseFloat(style.paddingLeft)) <= 1 &&
          Math.abs(screen.top + host.scrollTop - available.top - host.clientTop - parseFloat(style.paddingTop)) <= 1;
      });
      await assertCursorVisible();
      assert.equal(await screen.locator(":scope > div").count(), nativeGrid.rows);
      if (width === 390) {
        await viewport.evaluate(host => {host.scrollLeft = 0;});
        await followOutput.waitFor();
        await followOutput.click();
        await page.locator("#term-search:focus").waitFor();
        await assertCursorVisible();
      } else {
        await page.waitForFunction(() => {
          const host = document.querySelector("#session-terminal");
          return host.scrollWidth <= host.clientWidth && host.scrollHeight <= host.clientHeight;
        });
        await assertCursorVisible();
      }
    }
    assert.equal((await rmg("session", "get", id)).cols, nativeGrid.cols);
    await rmg("session", "step", id, "quit-screen", "--request-id", "watch-alternate-exit",
      "--expect", "NORMAL-SCREEN", "--timeout", "5", "--token", session.control_token);
    await screen.getByText("NORMAL-SCREEN", {exact: false}).waitFor();
    await screen.getByText("RESULT agent-before", {exact: false}).waitFor();
    await page.waitForFunction(() => document.querySelector("#session-terminal").dataset.grid === "fit");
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
    await page.waitForFunction(before => [...document.querySelector(".xterm-rows").children]
      .filter(line => line.textContent.includes("TTY-SIZE")).at(-1)?.textContent.trim().endsWith("x" + before), rowsBefore);
    const echo = "zoom-" + "中".repeat(29) + "文尾";
    await keyboard.focus();
    await paste(echo);
    await page.waitForFunction(text => document.querySelector(".xterm-rows").textContent.includes(text), echo);
    let settled;
    for (const [width, height, dpr] of [[390,660,2], [1320,850,1.25], [480,510,1.75], [1440,940,1]]) {
      const resized = page.waitForResponse(response =>
        response.url().endsWith("/sessions/" + id + "/resize") && response.ok());
      await metrics(width,height,dpr);
      settled = (await resized).request().postDataJSON();
      assert.equal(await screen.locator(":scope > div").count(), settled.rows);
      assert.equal((await screen.textContent()).split(echo).length, 2, "Live CJK echo must survive reflow exactly once");
      await assertCursorVisible();
      const caret = await viewport.evaluate(host => {
        const cursor = host.querySelector(".xterm-cursor").getBoundingClientRect();
        const ime = host.querySelector(".xterm-helper-textarea").getBoundingClientRect();
        return {width:ime.width, dx:Math.abs(cursor.left-ime.left), dy:Math.abs(cursor.top-ime.top)};
      });
      assert.ok(caret.width > 0 && caret.dx < 2 && caret.dy < 2,
        "IME must follow the cursor, including a wide character at the right margin: " + JSON.stringify({width,caret}));
      assert.ok(await keyboard.evaluate(input => document.activeElement === input));
    }
    const actualSize = await rmg("session", "get", id);
    assert.deepEqual([actualSize.cols,actualSize.rows], [settled.cols,settled.rows]);
    const cursorCell = await viewport.evaluate(host => {
      const grid = host.querySelector(".xterm-screen").getBoundingClientRect();
      const cursor = host.querySelector(".xterm-cursor").getBoundingClientRect();
      const ime = host.querySelector(".xterm-helper-textarea").getBoundingClientRect();
      return [Math.round(grid.width / ime.width), Math.round((cursor.left-grid.left)/ime.width),
        Math.abs(cursor.left-ime.left) < 2 && Math.abs(cursor.top-ime.top) < 2,
        host.scrollWidth <= host.clientWidth && host.scrollHeight <= host.clientHeight];
    });
    assert.deepEqual(cursorCell, [settled.cols, 67, true, true], "Cursor, IME and SSH grid must align after DPR changes");
    await page.keyboard.type("-ok");
    await page.waitForFunction(text => document.querySelector(".xterm-rows").textContent.includes(text + "-ok"), echo);
    await page.keyboard.press("Enter");
    await screen.getByText("RESULT " + echo + "-ok", {exact:false}).waitFor();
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
    await page.waitForFunction(() => !document.querySelector("#session-draft-mode").disabled);

    const shortcut = page.locator("#session-terminal-hint").getByText("Shift+Esc 将焦点移出终端", {exact: true});
    await shortcut.waitFor();
    const footerGeometry = () => viewport.evaluate(terminal => {
      const bounds = terminal.getBoundingClientRect();
      return ["#session-terminal-hint span", "#session-screen-reader", "#session-options-open"].map(selector => {
        const element = document.querySelector(selector).getBoundingClientRect();
        return [element.left - bounds.left, element.top - bounds.bottom, element.width, element.height];
      });
    });
    const idleFooter = await footerGeometry();
    let releaseReply;
    const heldReply = new Promise(resolve => { releaseReply = resolve; });
    let confirmAbort;
    const aborted = new Promise(resolve => { confirmAbort = resolve; });
    let droppedReply = false, posts = 0, heldRequest, releaseLookup;
    // Either the POST reply or the independent receipt lookup can restore
    // input. Hold both until the focus and pending-state assertions finish.
    const heldLookup = new Promise(resolve => { releaseLookup = resolve; });
    await page.route("**/sessions/*/inputs/*", async route => {
      if (!heldRequest || droppedReply) return route.continue();
      const reply = await route.fetch();
      const value = (await reply.json()).result;
      assert(value && value.request_id === heldRequest && value.id === id && value.written === true);
      await heldLookup;
      await route.fulfill({response:reply});
    });
    const readback = page.waitForResponse(response =>
      response.url().includes("/inputs/") && response.request().method() === "GET" && response.ok());
    await page.route("**/sessions/*/input", async route => {
      const body = route.request().postDataJSON();
      if (droppedReply || !body.data.includes("\r")) return route.continue();
      heldRequest = body.request_id;
      posts++;
      const response = await route.fetch();
      assert.equal(response.status(), 200);
      await heldReply;
      droppedReply = true;
      await route.abort();
      confirmAbort();
    });
    try {
      await paste("human-receipt");
      await page.keyboard.press("Enter");
      // The delivered bytes are visible while the browser is still waiting for its receipt.
      await screen.getByText("RESULT human-receipt", {exact: false}).waitFor();
      assert.equal(await shortcut.isVisible(), true);
      assert.equal(await draftMode.isDisabled(), true);
      assert.deepEqual(await footerGeometry(), idleFooter,
        "Pending terminal input moved the shortcut, screen-reader toggle or session information button");
      await page.keyboard.press("Shift+Escape");
      assert.ok(await viewport.evaluate(terminal => {
        const focus = document.activeElement;
        return focus instanceof HTMLElement && focus.id && !terminal.contains(focus);
      }), "Shift+Esc should move focus out of xterm while input is pending");
      assert.equal(await draftMode.isDisabled(), true);
      releaseLookup();
      await readback;
      await page.waitForFunction(() => !document.querySelector("#session-draft-mode").disabled);
      assert.equal(posts, 1);
      assert.equal(droppedReply, false);
    } finally { releaseLookup(); releaseReply(); }
    await aborted;
    await page.waitForFunction(() => !document.querySelector("#session-draft-mode").disabled);
    assert(await page.locator("#session-input-recovery").isHidden());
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
    await owner.getByText("你正在操作 · Agent 等待归还", {exact: true}).waitFor();
    await page.locator("#session-release").click();
    // This fixture's custom "fixture>" prompt after a full-screen program
    // is not proof that an ordinary shell is back in the foreground.
    await page.locator("#action-title", {hasText: "核对终端状态"}).waitFor();
    await page.locator("#action-confirm", {hasText: "仍要归还给 Agent"}).click();
    await owner.getByText("已归还 · 等待 Agent 接回", {exact: true}).waitFor();
    const returned = await pendingReturn;
    assert.equal(returned.state, "ready");
    assert.equal(returned.session_id, id);
    assert.equal(returned.handoff_summary.input_changed, true);
    assert.ok(returned.handoff_summary.to_offset > returned.handoff_summary.from_offset);
    assert.equal(await page.locator("#session-feedback").isVisible(), false);
    let restored = await rmg("session", "claim", id);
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
    await screen.getByText("RESULT agent-after", {exact: false}).waitFor();

    await rmg("session", "step", id, "disable-echo", "--request-id", "disable-echo",
      "--expect", "ECHO DISABLED", "--timeout", "5", "--token", restored.control_token);
    await screen.getByText("ECHO DISABLED", {exact: true}).waitFor();
    // Let the client time out first. The manager must reconcile exactly the
    // original command, even if the browser first cancels its takeover.
    const pendingCommand = await invoke("shared-terminal-agent", 2, "session", "run", "shared-pty",
      "agent-no-echo", "--session", id, "--confirm-posix", "--request-id", "silent-command", "--timeout", "0");
    assert.equal(pendingCommand.tracking, true);
    const queue = page.locator("#session-claim-after");
    try {
      await queue.waitFor();
      assert.ok(!await claim.isVisible());
      await page.getByRole("button", {name: "其他接管方式"}).click();
      assert.ok(await claim.isVisible());
      await page.keyboard.press("Escape");
      assert.ok(!await claim.isVisible());
      await screen.getByText("命令 › agent-no-echo", {exact: true}).waitFor({timeout: 6500});
      assert.ok(!(await screen.textContent()).includes("QUIET EXEC COMPLETE"));
      await queue.click();
      await owner.getByText("执行中 · 已预约接管", {exact: true}).waitFor();
      await queue.click();
      await queue.getByText("本条结束后接管", {exact: true}).waitFor();
      await queue.click();
      await owner.getByText("执行中 · 已预约接管", {exact: true}).waitFor();
    } finally {
      await writeFile(process.env.RMG_SMOKE_ECHO_GATE, "", {flag: "wx"});
    }
    await screen.getByText("QUIET EXEC COMPLETE", {exact: true}).waitFor();
    await owner.getByText("你正在操作", {exact: true}).waitFor();
    const completion = await rmg("session", "run-get", "shared-pty", "silent-command");
    assert.equal(completion.id, pendingCommand.id);
    assert.equal(completion.exit_code, 0);
    await page.locator("#session-release").click();
    await page.locator("#action-confirm", {hasText: "仍要归还给 Agent"}).click();
    await owner.getByText("已归还 · 等待 Agent 接回", {exact: true}).waitFor();
    restored = await rmg("session", "shared", "shared-pty", "--session", id);
    assert.equal(restored.id, id);
    await owner.getByText("Build Agent 已接回", {exact: true}).waitFor();
    const ordered = await screen.textContent();
    assert.equal(ordered.split("agent-no-echo").length, 2);
    assert.ok(ordered.indexOf("agent-no-echo") < ordered.indexOf("QUIET EXEC COMPLETE"));

    const sensitive = await runFramed("synthetic-sensitive-input", "silent-sensitive", "--sensitive");
    assert.equal(sensitive.exit_code, 0);
    await screen.getByText("命令 › 敏感命令已隐藏", {exact: true}).waitFor();
    assert.ok(!(await screen.textContent()).includes("synthetic-sensitive-input"));
    await findAgentInput(page);
    await commandHistory.locator('[data-command-id="' + sensitive.id + '"]').getByText("敏感命令已隐藏", {exact: true}).waitFor();
    await page.locator("#session-find-query").press("Escape");

    await rmg("session", "step", id, "scroll-fill", "--request-id", "scroll-fill",
      "--expect", "SCROLL-HISTORY-END", "--timeout", "5", "--token", restored.control_token);
    await screen.getByText("SCROLL-HISTORY-END", {exact: true}).waitFor();
    await viewport.scrollIntoViewIfNeeded();
    await viewport.locator(".xterm-screen").hover();
    await page.mouse.wheel(0, -360);
    await followOutput.waitFor();
    await page.waitForFunction(() => !document.querySelector(".xterm-rows").textContent.includes("SCROLL-HISTORY-END"));
    const olderRows = await screen.locator(":scope > div").allTextContents();
    assert.ok(olderRows.some(row => row.includes("SCROLL-HISTORY-")));
    // A smaller font exposes the bottom even though a reader scrolled up.
    // Restore their exact row, then check the first wheel tick after following
    // again, when the buffer and scrollbar can disagree without a visible jump.
    const zoomThroughBottom = async () => {
      for (let i = 0; i < 4; i++) {
        await keyboard.press("Control+-");
        await settle();
      }
      await screen.getByText("SCROLL-HISTORY-END", {exact:true}).waitFor();
      await keyboard.press("Control+=");
      await settle();
      await keyboard.press("Control+0");
      await settle();
    };
    await zoomThroughBottom();
    assert.deepEqual(await screen.locator(":scope > div").allTextContents(), olderRows, "Restore the same history after zoom");
    await followOutput.click();
    await zoomThroughBottom();
    await viewport.locator(".xterm-screen").hover();
    await page.mouse.wheel(0, -360);
    await followOutput.waitFor();
    await settle();
    assert.deepEqual(await screen.locator(":scope > div").allTextContents(), olderRows, "The next wheel tick must start at the live tail");
    await metrics(590, 590, 1.75);
    await page.waitForFunction(() => {
      const host = document.querySelector("#session-terminal");
      const rows = host.querySelector(".xterm-rows");
      return host.dataset.grid === "fit" && rows.getBoundingClientRect().height <= host.clientHeight &&
        rows.getBoundingClientRect().width <= host.clientWidth;
    });
    const narrowRows = await screen.locator(":scope > div").allTextContents();
    assert.ok(narrowRows.length < olderRows.length);
    assert.deepEqual(narrowRows, olderRows.slice(0, narrowRows.length), "Keep the first visible line on resize");
    const observedMore = page.waitForResponse(async response => {
      if (!response.url().includes("/sessions/" + id + "/observe?") || !response.ok()) return false;
      const payload = await response.json().catch(() => null);
      return Boolean(payload?.result?.output?.data?.includes("SCROLL-PLAIN"));
    });
    await rmg("session", "step", id, "scroll-more", "--request-id", "scroll-more",
      "--expect", "SCROLL-PLAIN", "--timeout", "5", "--token", restored.control_token);
    await observedMore;
    // Give the parser a render turn without altering the viewer's position.
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.deepEqual(await screen.locator(":scope > div").allTextContents(), narrowRows);
    await followOutput.click();
    await assertCursorVisible();
    await metrics(1440, 940, 1);
    await assertCursorVisible();
    const colors = async rows => {
      const green = rows.getByText("SCROLL-GREEN", {exact: true});
      const plain = rows.getByText("SCROLL-PLAIN", {exact: true});
      await green.waitFor();
      return Promise.all([green.evaluate(node => getComputedStyle(node).color),
        plain.evaluate(node => getComputedStyle(node).color)]);
    };
    assert.deepEqual(await colors(screen), ["rgb(128, 204, 149)", "rgb(231, 237, 245)"]);
    assert.equal(await followOutput.isVisible(), false);
    async function findInlineCommand(browserPage) {
      const primary = browserPage.locator("#session-terminal");
      await findAgentInput(browserPage);
      const query = browserPage.locator("#session-find-query");
      await query.fill("native-framed");
      const match = browserPage.locator('#session-command-history [data-command-id="' + framed.id + '"]');
      await match.getByText("退出码 0", {exact: true}).waitFor();
      await match.click();
      await browserPage.waitForFunction(() =>
        document.querySelector("#session-terminal .rmg-command-target")?.textContent.trim() === "fixture> native-framed");
      const lines = await primary.locator(".xterm-rows").locator(":scope > div").allTextContents();
      const line = lines.findIndex(row => row.trim() === "fixture> native-framed");
      assert.ok(line >= 0);
      assert.equal(lines[line + 1]?.trim(), "FRAMED REAL OUTPUT");
      assert.equal(lines.filter(row => row.includes("native-framed")).length, 1);
      assert.equal(await browserPage.locator("#session-command-history").isVisible(), false);
    }
    await findInlineCommand(page);
    const replay = await context.newPage();
    await replay.goto(url.href);
    assert.deepEqual(await colors(replay.locator("#session-terminal .xterm-rows")),
      ["rgb(128, 204, 149)", "rgb(231, 237, 245)"]);
    await findInlineCommand(replay);
    await replay.close();
    await page.bringToFront();

    // Cursor-addressed output can keep a scrollback buffer even when the
    // screen size is fixed. Zoom changes the pixel track but not the row count.
    await followOutput.click();
    await rmg("session", "step", id, "scroll-native", "--request-id", "scroll-native",
      "--expect", "NATIVE-END", "--timeout", "5", "--token", restored.control_token);
    await screen.getByText("NATIVE-END", {exact:true}).waitFor();
    assert.equal(await viewport.getAttribute("data-grid"), "fixed");
    const firstRow = screen.locator(":scope > div").first();
    const readRow = async () => Number(/^NATIVE-ROW-(\d+)/.exec(await firstRow.textContent())?.[1]);
    const liveRow = await readRow();
    assert.ok(Number.isFinite(liveRow));
    await viewport.locator(".xterm-screen").hover();
    await page.mouse.wheel(0, -180);
    await followOutput.waitFor();
    await settle();
    const beforeZoom = await readRow();
    for (const key of ["-", "-", "-", "-", "0"]) {
      await keyboard.press("Control+" + key);
      await settle();
      assert.equal(await readRow(), beforeZoom, "Keep the first visible row in a native grid");
    }
    const textBeforeWheel = await firstRow.textContent();
    await page.mouse.wheel(0, -180);
    await page.waitForFunction(text => document.querySelector(".xterm-rows > div").textContent !== text, textBeforeWheel);
    const moved = beforeZoom - await readRow();
    assert.ok(moved > 0 && Math.abs(moved - (liveRow - beforeZoom)) <= 1,
      "One wheel tick skipped " + moved + " native rows after zoom");
    await followOutput.click();
    await screen.getByText("NATIVE-END", {exact:true}).waitFor();
    // The panel padding is outside xterm. A wheel tick there should still
    // scroll local history with the same sensitivity as a tick over the text.
    await viewport.hover({position:{x:4, y:80}});
    await page.mouse.wheel(0, -180);
    await followOutput.waitFor();
    await settle();
    assert.equal(await readRow(), beforeZoom, "The entire pane should scroll as one terminal");
    await followOutput.click();

    await claim.click();
    await owner.getByText("你正在操作", {exact: true}).waitFor();
    await page.locator("#session-options-open").click();
    await page.locator("#session-copy-handoff").click();
    const safePrompt = await page.evaluate(() => window.fixtureHandoff);
    assert.ok(safePrompt.includes("session shared shared-pty --session " + id));
    assert.ok(!safePrompt.includes(restored.control_token));
    const destination = ["session", "shared", "shared-pty", "--session", id];
    const request = await invoke("new-conversation", 1, ...destination);
    assert.equal(request.error.code, "handoff_requested");
    const code = request.error.details.handoff_code;
    await page.getByRole("button", {name: "交给对话 " + code, exact: true}).click();
    await page.locator("#action-confirm").click();
    await page.locator("#action-title", {hasText: "核对终端状态"}).waitFor();
    const approve = page.locator("#action-confirm", {hasText: "仍要交给接续对话"});
    await approve.click();
    // Late output or a PTY repaint invalidates a handoff review. Only accept
    // another prompt when the manager explicitly reports that change.
    await page.waitForFunction(() => document.querySelector("#session-release").hidden ||
      document.querySelector("#action-dialog").open);
    if (await page.locator("#action-dialog").evaluate(dialog => dialog.open)) {
      assert.match(await page.locator("#action-description").innerText(), /上次确认后终端已有变化/);
      await approve.click();
    }
    await page.locator("#session-options-close").click();
    await page.locator("#session-release").waitFor({state: "hidden"});
    const successor = await invoke("new-conversation", 0, ...destination);
    assert.equal(successor.id, id);
    assert.equal(successor.handoff_summary.input_changed, false);
    assert.equal((await invoke("shared-terminal-agent", 1, "session", "shared", "shared-pty")).error.code, "shared_session_busy");
    console.log("Verified late shell completion, cancel/requeue, takeover without Ctrl+C and transfer to another conversation.");

    const telnet = await rmg("session", "open", "shared-telnet", "--request-id", "shared-telnet-open");
    await page.locator("#refresh-workspace").click();
    assert.equal(await selectedRow.getAttribute("aria-pressed"), "true");
    const chooser = await context.newPage();
    await chooser.goto(url.href);
    await chooser.locator('[data-session-id="' + telnet.id + '"]').waitFor();
    assert.equal(await chooser.locator("#session-list [aria-pressed=true]").count(), 0);
    await chooser.locator('[data-session-id="' + id + '"]').getByText("上次查看", {exact:true}).waitFor();
    assert.equal(await chooser.locator("#session-empty-title").textContent(), "选择一个会话");
    await chooser.close();
    await page.locator('[data-tab-id="' + telnet.id + '"]').click();
    await screen.getByText("TELNET-READY", {exact: false}).waitFor();
    await page.waitForFunction(() => document.querySelector("#session-terminal").dataset.grid === "fit");
    await metrics(590, 700, 2);
    await page.waitForFunction(() => {
      const host = document.querySelector("#session-terminal");
      const screen = host.querySelector(".xterm-screen").getBoundingClientRect();
      return screen.width <= host.clientWidth && screen.width > host.clientWidth - 48;
    });
    assert.equal((await rmg("session", "get", telnet.id)).cols, telnet.cols);
    await claim.click();
    await page.locator("#session-owner").getByText("你正在操作", {exact: true}).waitFor();
    assert.ok(await viewport.isVisible());
    await keyboard.focus();
    await page.keyboard.type("human-telnet");
    await page.keyboard.press("Enter");
    await screen.getByText("RESULT human-telnet", {exact: false}).waitFor();
    assert.deepEqual(await page.evaluate(() => window.fixtureCspErrors), []);
    console.log("Verified repeated viewport and DPR changes, list/detail switching, Chinese line reflow, IME alignment, PTY dimensions and detached scrollback.");
    console.log("The shared terminal shows original Agent commands once before real output, including no-echo and replay. The finder jumps to those rows without a second transcript.");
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
