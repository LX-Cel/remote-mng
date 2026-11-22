"use strict";

const assert = require("node:assert/strict");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");

async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert.equal(url.hostname, "127.0.0.1");
  const browser = await chromium.launch({executablePath: process.env.RMG_CHROME_PATH});
  const page = await browser.newPage({viewport: {width: 1440, height: 900}, hasTouch: true});
  page.setDefaultTimeout(12000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const failure = observeFailure(page, "device-groups");
  try {
    await page.goto(url.href);
    await page.locator('[data-view="devices"]').click();
    const group = name => page.locator("#device-list .device-group")
      .filter({has: page.getByRole("button", {name, exact: true})});
    const toggle = name => group(name).getByRole("button", {name, exact: true});
    const row = alias => page.locator('[data-device-name="' + alias + '"]');
    const bmc = row("sample-bmc"), mainNode = row("sample-main");
    const dialog = page.locator("#device-group-dialog");

    await bmc.waitFor();
    assert.equal(await page.locator("#device-list .device-group").count(), 0);
    await page.locator("#new-device-group").click();
    assert.ok(await page.locator("#group-name").evaluate(element => document.activeElement === element));
    await page.locator("#group-name").fill("样机 A");
    await dialog.getByRole("checkbox", {name: /sample-bmc/}).check();
    await dialog.getByRole("checkbox", {name: /sample-main/}).check();
    await page.locator("#group-submit").click();
    await dialog.waitFor({state: "hidden"});
    await group("样机 A").locator('[data-device-name="sample-main"]').waitFor();
    assert.match(await group("样机 A").locator(".group-count").innerText(), /2 个连接/);

    await toggle("样机 A").focus();
    await page.keyboard.press("Enter");
    await mainNode.waitFor({state: "hidden"});
    await page.locator("#device-search").fill("127.0.0.2");
    await mainNode.waitFor();
    await bmc.waitFor({state: "hidden"});
    await page.locator("#device-search").fill("样机 A");
    await bmc.waitFor();
    await page.locator("#device-protocol-filter").selectOption("ssh");
    await mainNode.waitFor();
    await bmc.waitFor({state: "hidden"});
    await page.locator("#device-protocol-filter").selectOption("all");
    await page.locator("#device-search").clear();
    await mainNode.waitFor({state: "hidden"});

    await page.setViewportSize({width: 390, height: 844});
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    await toggle("样机 A").tap();
    await bmc.waitFor();
    await group("样机 A").locator(".group-menu > summary").tap();
    await group("样机 A").getByRole("button", {name: "重命名", exact: true}).tap();
    await page.locator("#group-name").fill("联调样机");
    await page.locator("#group-submit").tap();
    await toggle("联调样机").waitFor();
    await group("联调样机").locator(".group-menu > summary").tap();
    await group("联调样机").getByRole("button", {name: "解散分组", exact: true}).tap();
    assert.match(await dialog.locator("#group-description").innerText(), /2 个连接将移至未分组/);
    await page.locator("#group-cancel").tap();
    await toggle("联调样机").waitFor();
    await group("联调样机").locator(".group-menu > summary").tap();
    await group("联调样机").getByRole("button", {name: "解散分组", exact: true}).tap();
    await page.locator("#group-submit").tap();
    await group("联调样机").waitFor({state: "detached"});
    await bmc.waitFor();
    await mainNode.waitFor();
    assert.deepEqual(errors, []);
    console.log("Verified device groups in Chromium (multi-select, search, filtering, keyboard, touch and dissolution)");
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
