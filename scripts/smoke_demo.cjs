"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");

let browser, captureFailure, stage = "启动";
async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert(["localhost", "127.0.0.1", "[::1]"].includes(url.hostname));
  browser = await chromium.launch({headless:true, ...(process.env.RMG_CHROME_PATH ? {executablePath:process.env.RMG_CHROME_PATH} : {})});
  const page = await browser.newPage({viewport:{width:1280,height:840}});
  const errors = [];
  page.setDefaultTimeout(10000);
  page.on("pageerror", err => errors.push(err.name));
  await page.route("**/*", route => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
  await page.goto(url.href);
  captureFailure = observeFailure(page, "demo");
  const panel = page.locator("#workflow-space");
  const button = name => panel.getByRole("button", {name, exact:true});
  const dialog = page.locator(".wb-dialog[open]");
  const snapshot = async label => {
    const dir = process.env.RMG_BROWSER_EVIDENCE;
    if (!dir) return;
    await fs.mkdir(dir, {recursive:true});
    await page.screenshot({path:path.join(dir, "demo-" + label + ".png"), animations:"disabled"});
  };

  stage = "回读版本";
  await panel.locator('[data-wf-diagnostic="verify"]').waitFor();
  assert.equal(await panel.locator(".wf-run-inspector h3").count(),1, "A failure needs one step heading");
  assert.match(await panel.locator(".wf-run-status").innerText(), /失败.*第 5 步/);
  const reason = panel.locator(".wf-run-reason");
  assert.ok(await reason.isHidden());
  await snapshot("open");
  await button("查看验证与差异").click();
  await dialog.getByText("交互测试 未运行").waitFor();
  await dialog.getByText("demo-v2 → demo-v1", {exact:true}).waitFor();
  await snapshot("compare");
  await page.evaluate(() => Object.defineProperty(navigator, "clipboard", {value:undefined, configurable:true}));
  await dialog.getByText("复制给 Agent 的排查指令").click();
  const prompt = await dialog.locator("textarea").inputValue({timeout:5000});
  const argv = JSON.parse(prompt.split("\n")[1]);
  assert.equal(argv[argv.indexOf("--home") + 1], process.env.RMG_SMOKE_HOME);
  assert.equal(argv[argv.indexOf("report") + 1], url.searchParams.get("run"));
  assert(argv.includes("--baseline") && !prompt.includes("#token="));
  await page.keyboard.press("Escape");
  await button("查看验证与差异").click();
  await dialog.getByText("交互测试 未运行").waitFor();
  await page.setViewportSize({width:390,height:844});
  await snapshot("mobile");
  assert(await dialog.evaluate(node => node.querySelector(".wb-body").scrollWidth <= node.clientWidth + 1));
  await page.keyboard.press("Escape");
  await reason.waitFor();
  assert.match(await reason.innerText(), /版本不一致.*demo-v2.*demo-v1/);
  assert.ok((await reason.boundingBox()).y < (await panel.locator(".wf-run-actions").boundingBox()).y);
  await page.setViewportSize({width:1280,height:840});
  stage = "核对修正后的加载命令";
  await button("核对当前版本并重新运行").click();
  await panel.locator(".wf-run-preview").getByText("load-demo /in/board.pkg", {exact:false}).first().waitFor();
  await button("确认并运行").click();
  stage = "核对测试证据";
  await panel.locator(".wf-run-status").filter({hasText:"已完成"}).waitFor();
  await button("查看验证与差异").click();
  await dialog.getByText("交互测试 通过").waitFor();
  assert.equal(await dialog.locator(".wb-steps li").count(), 6);
  await snapshot("pass");
  assert.deepEqual(errors, []);
  console.log("Demo UI passed: stale version blocked, corrected build and original test verdict confirmed.");
}
main().catch(async err => {
  console.error("Demo failure", stage, err.name);
  if (captureFailure) await captureFailure();
  process.exitCode = 1;
}).finally(async () => { if (browser) await browser.close(); });
