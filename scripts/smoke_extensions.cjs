"use strict";

// Use the same home from the browser and the installed CLI. No browser tokens cross that boundary.
const assert = require("node:assert/strict");
const {execFileSync} = require("node:child_process");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");

function cli(...args) {
  const env = {...process.env};
  delete env.RMG_UI_URL;
  return JSON.parse(execFileSync(env.RMG_SMOKE_CLI, ["--json", "extension", ...args], {env, encoding:"utf8"}));
}

async function exercise(page) {
  const errors = [];
  page.on("pageerror", error => errors.push(error.name));
  page.setDefaultTimeout(8000);
  await page.goto(process.env.RMG_UI_URL);
  const panel = page.locator(".extension-sheet");
  const start = async () => {
    await page.locator("#term-palette-open").click();
    await page.locator(".term-palette input").fill("Echo");
    await page.locator("#term-palette-results [role=option]").filter({hasText:"Echo"}).first().click();
    await panel.waitFor();
  };
  await page.locator("[data-rmg-actions='device.adapters'] button").waitFor({state:"attached"});
  await start();
  const text = "中文回执 <strong>内容</strong>";
  let submissions = 0;
  await page.route("**/ui/api/extensions/run", async route => {
    submissions++;
    if (submissions === 1) {
      await route.fetch();
      return route.abort("failed");
    }
    return route.continue();
  });
  await panel.getByLabel("Text").fill(text);
  const recovering = page.waitForRequest(request => request.url().endsWith("/extensions/get"));
  await panel.getByRole("button", {name:"Echo", exact:true}).click();
  await panel.locator("progress").waitFor();
  await recovering;
  await panel.getByRole("button", {name:"关闭"}).click();
  await page.goto("about:blank");
  await page.goto(process.env.RMG_UI_URL);
  await page.locator("[data-rmg-actions='device.adapters'] button").waitFor({state:"attached"});
  await start();
  await panel.getByText(text).waitFor();
  if (process.env.RMG_EXTENSION_SHOTS) await panel.screenshot({path:process.env.RMG_EXTENSION_SHOTS + "/echo.png"});
  assert.equal(await panel.locator("strong").count(), 0);
  const journal = cli("history").runs;
  assert.equal(journal.length, 1);
  assert.equal(submissions, 1);
  assert.equal(cli("get", journal[0].request_id).output.message, text);
  assert.equal(await panel.getByLabel("Text").isVisible(), false);
  await panel.getByRole("button", {name:"重新填写"}).click();
  await panel.getByRole("button", {name:"Echo",exact:true}).click();
  await panel.getByRole("button", {name:"停止"}).click();
  await panel.getByText("已停止").waitFor();
  assert.equal(cli("history").runs[0].state, "cancelled");
  await page.keyboard.press("Escape");
  await page.locator("button[data-view=devices]").first().click();
  await page.setViewportSize({width:375,height:700});
  assert.equal(await page.getByRole("button", {name:"Device profile"}).count(), 0);
  await page.locator("#add-device").click();
  await page.getByRole("button", {name:"Device profile"}).click();
  await panel.getByLabel("Address").fill("127.0.0.1");
  const apply = panel.getByRole("button", {name:"填入新增设备"});
  if (process.env.RMG_EXTENSION_SHOTS) {
    await panel.evaluate(el => Promise.allSettled(el.getAnimations().map(a => a.finished)));
    await page.screenshot({path:process.env.RMG_EXTENSION_SHOTS + "/adapter.png"});
  }
  assert(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
  await apply.click();
  const host = page.locator("#device-host");
  await panel.waitFor({state:"detached"});
  await host.waitFor();
  assert.equal(await host.inputValue(), "127.0.0.1");
  cli("disable", "sample-adapter");
  await page.locator("[data-rmg-actions='device.adapters'] button").waitFor({state:"detached",timeout:15000});
  assert.equal(await host.inputValue(), "127.0.0.1");
  assert.deepEqual(errors, []);
  console.log("OK extensions: discovery, recovery, CLI receipt, cancel, text, device draft, narrow window, disable");
}

(async()=>{
  const browser = await chromium.launch({headless:true});
  try {
    await exercise(await browser.newPage({viewport:{width:1280,height:800}}));
  } finally {
    await browser.close();
  }
})().catch(error=>{
  console.error(String(error.message).split("\n").slice(0,4).join("\n").replace(/https?:\/\/.*/g,"[local]"));
  process.exitCode = 1;
});
