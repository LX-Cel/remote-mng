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
    await row.getByRole("button", {name:"打开终端", exact:true}).click();
    await page.locator("#verified-hostkey-fingerprint").waitFor({timeout:4500});
    assert.equal(await page.locator('[data-page=sessions]').isVisible(), true);
    assert.equal(checkRequests.length, 0);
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
    await panel.getByRole("button", {name:"替换指纹并继续", exact:true}).click();
    assert.equal(await page.locator("#change-dialog").isVisible(),false);
    await page.locator("#device-password-new").waitFor({timeout:6000});
    assert(await page.locator("[data-page=sessions]").isVisible());
    await page.locator("#device-password-remember").uncheck();
    await page.locator("#device-password-new").fill("loopback-only");
    await page.locator("#device-password-new").press("Enter");
    await page.waitForFunction(() => document.querySelector("#session-terminal .xterm-rows")?.textContent.includes("recovered-ready>"));
    assert.equal(await page.locator("dialog[open]").count(),0);
    assert.equal(checkRequests.length,0);
    const probe = await page.evaluate(() => window.rmgDashboard.api("admin/hostkey.probe", "POST",
      {name:"restart-loopback", route:"target"}));
    assert(probe.trusted && probe.identity_state === "verified");
    await page.locator('[data-view="devices"]').click();
    const files = row.getByRole("button",{name:"传文件",exact:true});
    await files.click();
    await input.waitFor();
    assert.equal(await page.locator("#hostkey-endpoint").inputValue(),"transfer");
    assert.equal(await approveReplacement.count(),0);
    await page.keyboard.press("Escape");
    await page.locator("#device-maintenance").waitFor({state:"hidden"});
    await files.click();
    await input.waitFor();
    assert.equal(await page.locator("#hostkey-endpoint").inputValue(),"transfer");
    assert.equal(await input.inputValue(),"");
    await input.fill(process.env.RMG_SMOKE_FILE_FINGERPRINT);
    await input.press("Enter");
    await page.locator("#files-entries").getByText("独立文件通道.txt",{exact:true}).first().waitFor();
    await page.locator("#files-close").click();
    await files.click();
    await page.locator("#files-entries").getByText("独立文件通道.txt",{exact:true}).first().waitFor();
    assert.equal(await page.locator("#device-maintenance[open]").count(),0);
    assert.equal(checkRequests.length,0);
    await page.locator("#files-close").click();
    await page.locator('[data-device-name="z-file-hop"]').first().click();
    await row.getByRole("heading",{name:"z-file-hop",exact:true}).waitFor();
    await files.click();
    await page.locator("#device-password-new").waitFor({timeout:7000});
    const account = await page.locator("#device-password-dialog").innerText();
    assert.match(account,/文件跳板机/);
    assert(account.includes("fixture") && account.includes(process.env.RMG_GATEWAY_PORT));
    assert(!account.includes("file-only"));
    await page.locator("#device-password-remember").uncheck();
    await page.locator("#device-password-new").fill("loopback-only");
    await page.locator("#device-password-new").press("Enter");
    await page.locator("#files-entries").getByText("独立文件通道.txt",{exact:true}).first().waitFor();
    assert.equal(await page.locator("#device-password-dialog[open]").count(),0);
    assert.equal(checkRequests.length,0);
    console.log("Verified file gateway credentials and same-directory recovery");
    console.log("Verified SSH replacement once, repaired a missing password and independently verified SFTP without repeating a write");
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
