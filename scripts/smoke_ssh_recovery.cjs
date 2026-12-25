"use strict";

const assert = require("node:assert/strict");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");

async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert.equal(url.hostname, "127.0.0.1");
  const browser = await chromium.launch({executablePath: process.env.RMG_CHROME_PATH});
  const page = await browser.newPage({viewport: {width: 1280, height: 720}});
  page.setDefaultTimeout(12000);
  const checkRequests = [];
  page.on("request", request => {
    const path = new URL(request.url()).pathname;
    if (path.endsWith("/connection-test") && request.method() === "POST") checkRequests.push(path);
  });
  const failure = observeFailure(page, "ssh-recovery");
  try {
    await page.goto(url.href);
    await page.locator('[data-view="devices"]').click();
    const row = page.locator('#device-workspace-detail');
    await row.getByRole("heading", {name: "restart-loopback", exact: true}).waitFor();
    await row.getByRole("button", {name: "更多操作", exact: true}).click();
    await page.locator("#device-tools-layer").getByRole("button", {name: "测试连接", exact: true}).click();
    const recover = row.getByRole("button", {name: "核对 SSH 指纹", exact: true});
    await recover.waitFor();
    const buttonBox = await recover.boundingBox();
    assert.ok(buttonBox.y >= 0 && buttonBox.y + buttonBox.height <= 720);
    assert.equal(checkRequests.length, 1);
    await recover.click();
    assert.equal(await page.locator("#hostkey-options").isVisible(), false);
    assert.equal(await page.locator("#hostkey-endpoint").inputValue(), "target");

    const panel = page.locator("#device-action-result");
    const current = process.env.RMG_SMOKE_NEW_FINGERPRINT;
    const previous = process.env.RMG_SMOKE_OLD_FINGERPRINT;
    await panel.getByText(current, {exact: true}).waitFor();
    assert.ok(await panel.getByText(previous, {exact: true}).isVisible());
    const input = panel.locator("#verified-hostkey-fingerprint");
    const approveReplacement = panel.locator("#replace-hostkey");
    assert.equal(await input.inputValue(), "");
    assert.equal(await approveReplacement.isChecked(), false);
    await input.fill(current);
    await approveReplacement.check();
    await panel.getByRole("button", {name: "预览保存主机身份", exact: true}).click();
    const confirm = page.locator("#change-dialog").getByRole("button", {name: "保存并重新测试", exact: true});
    await confirm.click();
    await row.getByText("连接成功", {exact: false}).waitFor();
    await row.getByRole("button", {name: "打开终端", exact: true}).waitFor();
    assert.equal(checkRequests.length, 2);
    assert.equal(await recover.count(), 0);
    console.log("Verified row-level SSH key recovery via Chromium and real loopback SSH");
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
