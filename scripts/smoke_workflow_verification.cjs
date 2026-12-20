"use strict";

// End-to-end test through the editor, local commands, managed SSH queue and original report.
const assert = require("node:assert/strict");
const path = require("node:path");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");

let stage = "launch", scenario;
async function verify(browser, url, width, outcome) {
  scenario = width + "/" + outcome;
  const page = await browser.newPage({viewport: {width, height: 880}});
  let errors = 0, saves = 0, submits = 0;
  const project = process.env.RMG_SMOKE_PROJECT;
  const panel = page.locator("#workflow-space");
  const button = name => panel.getByRole("button", {name, exact: true});
  const field = name => panel.locator('[data-wf-field="' + name + '"]');
  page.setDefaultTimeout(15000);
  page.on("pageerror", () => errors++);
  await page.route("**/*", route => {
    const request = route.request(), address = new URL(request.url());
    if (address.origin !== url.origin) return route.abort();
    if (request.method() === "POST") {
      if (address.pathname === "/ui/api/workflows/save") saves++;
      if (address.pathname === "/ui/api/workflows/run") submits++;
    }
    return route.continue();
  });
  try {
    stage = "new workflow";
    await page.goto(url.href);
    const tab = page.locator('[data-view="operations"]');
    if (!await tab.isVisible()) await page.locator("#navigation-toggle").click();
    await tab.click();
    await button("新建工作流").click();
    await button("手动创建").click();
    await panel.getByLabel("工作流名称").fill("构建与测试 " + scenario);

    stage = "capture build ID";
    await panel.locator('[data-wf-add="command"]').click();
    await panel.getByLabel(/本机项目目录/).fill(project);
    await field("action").fill("echo 'v1.2.3+release'");
    await field("verify_version_from").selectOption("capture");

    stage = "verify version";
    await panel.locator('[data-wf-add="command"]').click();
    await field("action").fill(outcome === "mismatch" ? "echo 'v1.2.2+old'" : "echo 'v1.2.3+release'");
    await field("verify_version_from").selectOption("match:step_1");

    stage = "managed test";
    await panel.locator('[data-wf-add="test"]').click();
    await panel.getByText("sim-ssh · 127.0.0.1", {exact: true}).click();
    await field("test").selectOption("sim-prbs");
    await panel.locator("[data-wf-test-param=duration]").fill("0.08");
    await panel.locator("[data-wf-test-param=outcome]").selectOption({label: outcome === "fail" ? "fail" : "pass"});
    assert.equal(saves, 0);
    await button("保存工作流").click();

    stage = "review before submit";
    await button("核对并运行").click();
    const preview = panel.locator(".wf-run-preview");
    await preview.getByText("TI RUN", {exact: false}).first().waitFor();
    await preview.getByText("核验运行版本", {exact: false}).first().waitFor();
    assert.equal(saves, 1);
    assert.equal(submits, 0);
    await button("确认并运行").click();

    stage = "workflow result";
    const inspector = panel.locator(".wf-run-inspector");
    await panel.locator(".wf-run-status").filter({hasText: outcome === "pass" ? "已完成" : "失败"}).waitFor();
    assert.equal(submits, 1);
    if (outcome === "mismatch") {
      await inspector.filter({hasText: "版本不一致"}).waitFor();
      await inspector.filter({hasText: "v1.2.2+old"}).waitFor();
      await panel.locator('[data-wf-select-step="step_3"]').filter({hasText: "跳过"}).waitFor();
    } else {
      stage = "business verdict";
      await inspector.filter({hasText: "sim-prbs · " + (outcome === "fail" ? "未通过" : "通过")}).waitFor();
      await panel.locator('[data-wf-select-step="step_2"]').click();
      await inspector.filter({hasText: "与第 1 步版本一致 · v1.2.3+release"}).waitFor();
      await panel.locator('[data-wf-select-step="step_3"]').click();
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1));
      stage = "original report";
      await button("查看原测试与报告").click();
      await page.locator("#test-detail-title").filter({hasText: "sim-prbs"}).waitFor();
      const id = await page.evaluate(() => window.rmgNavigation.testing.id);
      assert.match(id, /^[a-f0-9]{32}$/);
      await page.waitForFunction(key => document.getElementById("test-events").textContent.includes(key), id);
    }
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1));
    assert.equal(errors, 0);
  } finally {
    await page.close();
  }
}

async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert.equal(url.hostname, "127.0.0.1");
  assert(path.isAbsolute(process.env.RMG_SMOKE_PROJECT));
  const browser = await chromium.launch({headless: true,
    ...(process.env.RMG_CHROME_PATH ? {executablePath: process.env.RMG_CHROME_PATH} : {})});
  try {
    for (const [width, outcome] of [[1280, "pass"], [390, "pass"], [1280, "mismatch"], [390, "fail"]]) {
      await verify(browser, url, width, outcome);
    }
    console.log("Workflow version gates and managed test reports passed");
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  // A Playwright stack may contain the private dashboard fragment.
  console.error("Workflow verification failed", scenario, stage, error.name);
  process.exitCode = 1;
});
