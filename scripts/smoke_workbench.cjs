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
  captureFailure = observeFailure(page, "workbench");
  const panel = page.locator("#workflow-space");
  const button = name => panel.getByRole("button", {name, exact:true});
  const dialog = page.locator(".wb-dialog[open]");
  const deliveries = async () => JSON.parse(await fs.readFile(process.env.RMG_WORKFLOW_LEDGER,"utf8"));
  const pair = [["compiler", "build-ctp"], ["receiver", "load-ctp"]];
  const snapshot = async label => {
    const dir = process.env.RMG_BROWSER_EVIDENCE;
    if (!dir) return;
    await fs.mkdir(dir, {recursive:true});
    await page.screenshot({path:path.join(dir, "workbench-" + label + ".png"), animations:"disabled"});
  };

  stage = "选择操作";
  await page.locator('[data-view="tasks"][data-pane="activity"]').click();
  await page.getByRole("button", {name:"选记录建任务", exact:true}).click();
  await page.locator(".wb-select").first().waitFor();
  assert.equal(await page.locator(".wb-select").count(), 2);
  for (const row of await page.locator(".wb-select").all()) await row.check();
  await page.getByRole("button", {name:"预览任务（2）", exact:true}).click();
  stage = "预览";
  await dialog.locator(".wb-steps").waitFor();
  assert.deepEqual(await dialog.locator("code").allTextContents(), pair.map(item => item[1]));
  await snapshot("preview");
  await dialog.getByText("编辑完整步骤").click();
  stage = "编辑";
  await button("保存工作流").click();
  for (let n = 1; n <= 2; n++) {
    stage = "预检" + n;
    if (n === 2) {
      await page.reload();
      await page.locator('[data-view="operations"]').click();
      await panel.locator("[data-wf-use]").first().click();
    }
    await button("核对并运行").click();
    await button("确认并运行").waitFor();
    assert.deepEqual(await deliveries(), Array(n).fill(pair).flat());
    stage = "执行" + n;
    await button("确认并运行").click();
    await panel.locator(".wf-run-status").filter({hasText:"已完成"}).waitFor();
    stage = "对比" + n;
    await button("查看验证与差异").click();
    await dialog.getByText(n === 1 ? "此前没有已成功结束的运行。" : "已记录的对比项没有变化。").waitFor();
    await dialog.getByText("交互测试 未评估").waitFor();
    for (const [name] of pair) assert((await dialog.locator(".wb-steps").innerText()).includes(name));
    if (n === 2) {
      await snapshot("comparison");
      await page.setViewportSize({width:390, height:844});
      await snapshot("mobile");
      assert(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth + 1 &&
        node.querySelector(".wb-body").scrollWidth <= node.querySelector(".wb-body").clientWidth + 1));
    }
    await page.keyboard.press("Escape");
    assert.deepEqual(await deliveries(), Array(n+1).fill(pair).flat());
  }
  stage = "直接查看原运行";
  const result = await page.evaluate(() => window.rmgDashboard.api("workflows/runs", "POST", {}));
  const linked = new URL(url);
  linked.searchParams.set("view", "operations");
  linked.searchParams.set("run", result.runs[0].id);
  await page.goto(linked.href);
  await button("查看验证与差异").click();
  await dialog.getByText("已记录的对比项没有变化。").waitFor();
  assert.deepEqual(await deliveries(), Array(3).fill(pair).flat());
  assert.deepEqual(errors, []);
  console.log("Workflows from SSH history, device comparison and read-only preview passed.");
}
main().catch(async err => {
  console.error("Workbench failure", stage, err.name);
  if (captureFailure) await captureFailure(stage, err);
  process.exitCode = 1;
}).finally(async () => { if (browser) await browser.close(); });
