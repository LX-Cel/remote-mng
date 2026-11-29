"use strict";

const assert = require("node:assert/strict");
const {execFileSync} = require("node:child_process");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");

async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert.equal(url.hostname, "127.0.0.1");
  const browser = await chromium.launch({executablePath: process.env.RMG_CHROME_PATH});
  let failure;
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(12000);
    await page.context().route("**/*", route => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
    await page.goto(url.href);
    failure = observeFailure(page, "terminal-intents");
    await page.locator('[data-view="sessions"]').click();
    const device = page.locator("#session-target"), command = page.locator("#session-command");
    const submit = page.locator("#session-open-submit"), retry = page.locator("#session-open-retry");
    const advanced = page.locator("#session-opening-advanced");
    await page.locator("#session-opening > summary").click();
    async function initialCommand(text) {
      if (!await advanced.evaluate(details => details.open)) await advanced.locator("summary").click();
      await command.fill(text);
    }
    async function open() {
      const shared = !(await command.inputValue());
      const receipt = page.waitForResponse(r => new URL(r.url()).pathname === "/ui/api/sessions/open");
      await submit.click();
      const response = await (await receipt).json();
      if (response.ok) assert.equal(response.result.shared === true, shared);
      if (response.ok) {
        await page.waitForFunction(() => !document.querySelector("#session-opening").open);
        await page.locator("#session-opening > summary").click();
      }
      return response;
    }

    assert.equal(await device.inputValue(), "");
    assert.ok(await submit.isDisabled());
    await device.selectOption("board-a");
    await initialCommand("echo INTENT_ONLY_A");
    assert.ok((await open()).ok);
    assert.equal(await command.inputValue(), "");
    await device.selectOption("board-b");
    assert.equal(await command.inputValue(), "");
    assert.ok((await open()).ok);
    await initialCommand("echo INTENT_ONLY_B");
    assert.ok((await open()).ok);

    await device.selectOption("changing-board");
    await initialCommand("echo INTENT_STALE");
    // Replace the target after the browser submitted its reviewed configuration.
    await page.route("**/ui/api/sessions/open", async route => {
      execFileSync(process.env.RMG_SMOKE_CLI, ["--home", process.env.RMG_SMOKE_HOME,
        "--json", "target", "add", "changing-board", "--file", "-"], {input: process.env.RMG_REPLACEMENT_CONFIG});
      await route.continue();
    }, {times: 1});
    const rejected = await open();
    assert.equal(rejected.error?.code, "target_binding_changed");

    await device.selectOption("denied");
    assert.equal((await open()).error?.details?.open_outcome, "not_started");
    await page.waitForFunction(() => !document.querySelector("#session-open-submit").disabled);
    assert.equal(await retry.isVisible(), false);

    // Now drop the same definite refusal after dispatch. Only a receipt lookup may clear it.
    await page.route("**/ui/api/sessions/open", async route => {
      await route.fetch(); await route.abort("failed");
    }, {times: 1});
    await submit.click();
    await retry.waitFor({state: "visible"});
    assert.ok(await submit.isDisabled());
    await retry.click();
    await page.waitForFunction(() => !document.querySelector("#session-open-submit").disabled);
    assert.equal(await retry.isVisible(), false);
  } catch (error) {
    await failure?.();
    throw error;
  } finally {
    await browser.close();
  }
}
main().catch(error => {
  console.error(String(error.stack || error).replace(/https?:\/\/[^\s)"']+/g, "[local URL]"));
  process.exitCode = 1;
});
