"use strict";

// Exercise the same installed CLI, dashboard and SSH channel as a real Agent.
// Do not put credentials, URLs, terminal contents or child output in diagnostics.
const assert = require("node:assert/strict");
const {execFile} = require("node:child_process");
const {promisify} = require("node:util");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");
const run = promisify(execFile);

async function cli(...args) {
  const expected = typeof args[0] === "number" ? args.shift() : 0;
  let code = 0, stdout;
  try {
    ({stdout} = await run(process.env.RMG_SMOKE_CLI,
      ["--json", "--client-id", "collaboration-check", "--client-name", "Build Agent", ...args],
      {env: process.env, windowsHide: true, timeout: 20000}));
  } catch (err) {
    code = err.code;
    stdout = err.stdout;
  }
  assert.equal(code, expected, "unexpected CLI status: " + args[0]);
  try { return JSON.parse(stdout); } catch { throw Error("missing CLI receipt: " + args[0]); }
}

async function main() {
  const browser = await chromium.launch({executablePath: process.env.RMG_CHROME_PATH});
  const context = await browser.newContext({viewport:{width:1280, height:820}});
  context.setDefaultTimeout(10000);
  const page = await context.newPage();
  // Exercise the HTTP compatibility path and its request/receipt failure hooks.
  await page.route("**/sessions/*/live", route => route.abort());
  const evidence = observeFailure(page, "terminal-collaboration");
  const origin = new URL(process.env.RMG_UI_URL).origin;
  const errors = [];
  context.on("page", p => p.on("pageerror", () => errors.push("page")));
  page.on("pageerror", () => errors.push("page"));
  await context.route("**/*", r => new URL(r.request().url()).origin === origin ? r.continue() : r.abort());
  const open = async (tab, flag, selector) => {
    const response = await cli("ui", flag, selector, "--no-open");
    assert.ok(new URL(response.url).origin === origin);
    await tab.goto(response.url);
    assert.ok(!new URL(tab.url()).hash, "private launch fields must be scrubbed");
  };
  try {
    const id = (await cli("session", "shared", "shared-pty")).id;
    const sibling = (await cli("session", "open", "shared-telnet", "--request-id", "collab-telnet")).id;
    const receipt = await cli("session", "run", "shared-pty", "native-framed", "--confirm-posix",
      "--session", id, "--request-id", "collab-framed", "--timeout", "8");
    assert.equal(receipt.exit_code, 0);
    const ambiguous = await cli(2, "look");
    assert.equal(ambiguous.state, "selection_required");
    assert.ok(!ambiguous.output && ambiguous.candidates.length === 2);
    const displayed = page.waitForResponse(r => r.url().endsWith("/sessions/view") && r.ok());
    await open(page, "--session", id);
    await displayed;
    const panel = page.locator("#session-terminal");
    const screen = panel.locator(".xterm-rows");
    const owner = page.locator("#session-owner");
    await screen.getByText("FRAMED REAL OUTPUT", {exact:true}).waitFor();
    const initial = await cli("look");
    assert.equal(initial.session_id, id);
    assert.equal(initial.selected_by, "browser");
    assert.ok(initial.output.text.includes("FRAMED REAL OUTPUT"));
    assert.equal(initial.input_owner, "agent");
    await page.reload();
    await screen.getByText("FRAMED REAL OUTPUT", {exact:true}).waitFor();
    assert.equal(await page.locator("#session-input").inputValue(), "", "reload invented a pending draft");
    await owner.getByText("Build Agent 持有终端", {exact:true}).waitFor();
    const heading = page.locator(".session-heading");
    assert.equal(await heading.locator("#session-control button:visible").count(), 1);
    await page.locator("#session-type-hint").waitFor();
    const other = await context.newPage();
    await open(other, "--device", "shared-telnet");
    await other.locator('[data-device-name="shared-telnet"] [aria-current="true"]').waitFor();
    // A stale or inconsistent launch must not display another terminal or its controls.
    const stale = new URL((await cli("ui", "--session", sibling, "--no-open")).url);
    const fields = new URLSearchParams(stale.hash.slice(1));
    fields.set("device", "shared-pty");
    stale.hash = fields.toString();
    await other.goto(stale.href);
    await other.locator("#session-feedback", {hasText:"终端与指定设备不一致"}).waitFor();
    assert.equal(await other.locator("#session-claim").isVisible(), false);
    fields.set("session", "expired-session");
    stale.hash = fields.toString();
    await other.goto(stale.href);
    await other.locator("#session-feedback", {hasText:"找不到指定终端"}).waitFor();
    const shown = other.waitForResponse(r => r.url().endsWith("/sessions/view") && r.ok());
    await open(other, "--session", sibling);
    await shown;
    await other.locator("#session-title", {hasText:"shared-telnet"}).waitFor();
    if (await page.evaluate(() => !document.hidden)) assert.equal((await cli(2, "look")).state, "selection_required");
    await other.close();
    await page.bringToFront();

    await panel.locator(".xterm-screen").click();
    await page.keyboard.press("Control+c");
    assert.equal((await cli("look", "--session", id)).input_owner, "agent");
    const cdp = await context.newCDPSession(page);
    // Hold the first POST in transit while the user cancels a rapid edit.
    const inputPath = "**/sessions/" + id + "/input";
    let releasePost;
    const gate = new Promise(resolve => { releasePost = resolve; });
    await page.route(inputPath, async route => { await gate; await route.continue(); }, {times:1});
    const firstInput = page.waitForRequest(inputPath);
    await cdp.send("Input.imeSetComposition", {text:"zhong", selectionStart:5, selectionEnd:5});
    await cdp.send("Input.insertText", {text:"中文"});
    try {
      await firstInput;
      await page.keyboard.type("aborted-tail");
      await page.keyboard.press("Control+c");
      await page.keyboard.press("Enter");
      await page.locator("#session-feedback", {hasText:"首批输入可能已送达"}).waitFor();
    } finally { releasePost(); }
    await page.locator("#session-release:enabled").waitFor();
    await page.locator("#session-direct-ack").click();
    await panel.locator(".xterm-screen").click();
    await page.keyboard.type("first-input");
    await page.keyboard.press("Enter");
    await screen.getByText("RESULT 中文first-input", {exact:true}).waitFor();
    await owner.getByText("你正在操作", {exact:true}).waitFor();
    assert.equal((await cli("look", "shared-pty")).input_owner, "console");
    const watcher = await context.newPage();
    await open(watcher, "--session", id);
    await watcher.locator("#session-owner", {hasText:"其他页面正在操作"}).waitFor();
    await watcher.locator(".xterm-screen").click();
    await watcher.keyboard.type("blocked-input");
    await watcher.close();
    await page.bringToFront();

    await panel.locator(".xterm-screen").click();
    await page.keyboard.type("partial-line");
    await screen.getByText("partial-line", {exact:false}).last().waitFor();
    const release = page.locator("#session-release");
    await release.click();
    await page.locator("#action-description", {hasText:"未提交"}).waitFor();
    assert.ok(!(await page.locator("#action-description").textContent()).includes("partial-line"));
    await page.locator("#action-cancel").click();
    assert.equal((await cli("look", "--session", id)).input_owner, "console");
    await panel.locator(".xterm-screen").click();
    await page.keyboard.press("Enter");
    await screen.getByText("RESULT partial-line", {exact:true}).waitFor();
    await panel.locator(".xterm-screen").click();
    await page.keyboard.type("screen");
    await page.keyboard.press("Enter");
    await screen.getByText("FULL-SCREEN", {exact:false}).waitFor();
    await release.click();
    await page.locator("#action-description", {hasText:"全屏程序"}).waitFor();
    await page.locator("#action-cancel").click();
    await panel.locator(".xterm-screen").click();
    await page.keyboard.type("quit-screen");
    await page.keyboard.press("Enter");
    await screen.getByText("NORMAL-SCREEN", {exact:false}).last().waitFor();
    await release.click();
    await page.locator("#action-confirm", {hasText:"仍要归还给 Agent"}).click();
    await release.waitFor({state:"hidden"});
    assert.equal((await cli("session", "shared", "shared-pty", "--session", id)).id, id);
    assert.deepEqual(errors, []);
    console.log("Verified exact console destinations, ambiguity, read-only look, IME takeover, competing tab and reviewed handback.");
  } catch (e) {
    await evidence();
    throw e;
  } finally {
    await browser.close();
  }
}
main().catch(error => {
  console.error(String(error.stack).replace(/https?:\/\/\S+/g, "[private]"));
  process.exitCode = 1;
});
