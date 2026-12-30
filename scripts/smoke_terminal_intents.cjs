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
    const viewport = page.viewportSize();
    const selectedVisible = () => page.waitForFunction(() => {
      const list = document.getElementById("session-device-choices");
      const item = list.querySelector("input:checked")?.closest("label")?.getBoundingClientRect();
      const frame = list.getBoundingClientRect();
      return item && item.top >= frame.top - 1 && item.bottom <= frame.bottom + 1;
    });
    for (const [width, height] of [[1440,900], [320,568], [320,290], [690,360]]) {
      await page.setViewportSize({width,height});
      await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
      const fits = await choices.evaluate(list => {
        const box = el => el.getBoundingClientRect();
        const modal = list.closest("dialog");
        const footer = box(document.getElementById("session-open-submit"));
        if (list.scrollWidth > list.clientWidth || modal.scrollWidth > modal.clientWidth ||
            list.parentElement.scrollHeight > list.parentElement.clientHeight + 1 ||
            footer.bottom > box(modal).bottom || list.scrollHeight <= list.clientHeight) return false;
        return [...list.children].every(label => {
          const row = box(label), name = box(label.querySelector("strong")), address = box(label.querySelector("small"));
          const badge = box(label.querySelector(".device-state"));
          return name.bottom < address.top && [name,address,badge].every(rect =>
            rect.top >= row.top && rect.bottom <= row.bottom && rect.left >= row.left && rect.right <= row.right) &&
            (badge.left >= Math.max(name.right,address.right) || badge.top >= address.bottom);
        });
      });
      assert(fits, "Device names, addresses, status and primary action must fit at " + width + "×" + height);
    }
    await page.setViewportSize(viewport);
    const searchY = (await search.boundingBox()).y;
    await search.fill("no terminal matches");
    await page.getByText("没有匹配的设备。").waitFor();
    assert(Math.abs((await search.boundingBox()).y - searchY) < 1, "Filtering must not move the search input");
    await search.press("Enter");
    assert.equal(await choices.getByRole("radio").count(), 0);
    assert.ok(await submit.isDisabled());
    await search.fill("rack-");
    await choices.getByRole("radio").last().check();
    await search.fill("");
    await selectedVisible();
    await page.setViewportSize({width:320,height:568});
    await selectedVisible();
    await page.locator("#session-open-settings").click();
    assert(await dialog.evaluate(el => el.scrollWidth === el.clientWidth));
    await page.setViewportSize({width:320, height:360});
    assert.equal(await advanced.getByRole("radio").count(), 0, "No template means no mode choice");
    await page.waitForFunction(() => {
      const field = document.getElementById("session-command").getBoundingClientRect();
      const area = document.getElementById("session-opening-advanced").getBoundingClientRect();
      return field.top >= area.top && field.bottom <= area.bottom;
    });
    await page.locator("#session-open-settings-back").click();
    await selectedVisible();
    await page.setViewportSize(viewport);
    await search.fill("board-a");
    assert.equal(await choices.getByRole("radio").count(), 1);
    assert.ok(await submit.isDisabled(), "A filtered-out selection cannot launch a session");
    assert.ok(await page.locator("#session-open-settings").isHidden(), "Settings must not restore a hidden device");
    assert.equal(await dialog.locator("form").evaluate(form => {
      form.requestSubmit();
      return form.querySelector("[type=submit]").getAttribute("aria-busy");
    }), null, "An implicit submit must not start an open request for the previous device");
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
      assert.equal(await advanced.locator("#session-profile").inputValue(), "");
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
    const repair = page.locator("#device-password-dialog");
    await repair.waitFor({state:"visible"});
    assert.match(await repair.locator("h2").innerText(), /输入登录密码.*denied/);
    await dialog.waitFor({state:"hidden"});
    await repair.getByRole("button",{name:"关闭"}).click();
    await repair.waitFor({state:"hidden"});
    await picker.click({modifiers:["Shift"]});
    await choose("denied");
    assert.ok(await submit.isEnabled());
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
