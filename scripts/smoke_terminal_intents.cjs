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
    const picker = page.locator("#session-open-picker"), search = page.locator("#session-target-search");
    const choices = page.locator("#session-device-choices");
    const dialog = page.getByRole("dialog", {name: "新建终端"});
    const choose = name => choices.locator('[data-session-device="' + name + '"]').getByRole("radio").check();
    await picker.click();
    await dialog.waitFor();
    assert.equal(await dialog.locator("select, details").count(), 0);
    await page.locator("#session-target-search:focus").waitFor();
    assert.equal(await device.inputValue(), "");
    assert.ok(await submit.isDisabled());
    await search.fill("no terminal matches");
    await page.getByText("没有匹配的设备。").waitFor();
    await search.press("Enter");
    assert.equal(await choices.getByRole("radio").count(), 0);
    assert.ok(await submit.isDisabled());
    await search.fill("board-a");
    assert.equal(await choices.getByRole("radio").count(), 1);
    await page.keyboard.down("Enter");
    await page.keyboard.down("Enter");
    await page.keyboard.up("Enter");
    assert.equal(await device.inputValue(), "board-a");
    assert.ok(await dialog.isVisible());
    assert.equal(await choices.getByRole("radio").evaluate(radio => radio === document.activeElement), true);
    await page.keyboard.press("Escape");
    await dialog.waitFor({state:"hidden"});
    await page.locator("#session-open-picker:focus").waitFor();
    await picker.click();
    assert.equal(await search.inputValue(), "");
    async function initialCommand(text) {
      if (!await advanced.isVisible()) await page.locator("#session-open-settings").click();
      assert.ok(await advanced.getByRole("radio", {name:"普通终端", exact:true}).isChecked());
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
        await picker.click({modifiers:["Shift"]});
      }
      return response;
    }

    assert.equal(await device.inputValue(), "board-a");
    await choose("board-a");
    await initialCommand("echo INTENT_ONLY_A");
    assert.ok((await open()).ok);
    assert.equal(await command.inputValue(), "");
    await choose("board-b");
    assert.equal(await command.inputValue(), "");
    assert.ok((await open()).ok);
    await initialCommand("echo INTENT_ONLY_B");
    assert.ok((await open()).ok);

    await choose("changing-board");
    await initialCommand("echo INTENT_STALE");
    // Replace the target after the browser submitted its reviewed configuration.
    await page.route("**/ui/api/sessions/open", async route => {
      execFileSync(process.env.RMG_SMOKE_CLI, ["--home", process.env.RMG_SMOKE_HOME,
        "--json", "target", "add", "changing-board", "--file", "-"], {input: process.env.RMG_REPLACEMENT_CONFIG});
      await route.continue();
    }, {times: 1});
    const rejected = await open();
    assert.equal(rejected.error?.code, "target_binding_changed");

    await choose("denied");
    assert.equal((await open()).error?.details?.open_outcome, "not_started");
    await page.waitForFunction(() => !document.querySelector("#session-open-submit").disabled);
    assert.equal(await retry.isVisible(), false);

    // Lose the refusal and its automatic lookup. Only a read can clear it.
    await page.route("**/ui/api/sessions/open", async route => {
      await route.fetch(); await route.abort("failed");
    }, {times: 1});
    let queries = 0;
    await page.route("**/ui/api/sessions/open/requests/*", route => {
      assert.equal(route.request().method(), "GET");
      return ++queries === 1 ? route.abort() : route.continue();
    });
    await submit.click();
    await retry.waitFor({state: "visible"});
    assert.equal(queries, 1);
    assert.ok(await submit.isDisabled());
    await retry.click();
    await page.waitForFunction(() => !document.querySelector("#session-open-submit").disabled);
    assert.equal(queries, 2);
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
