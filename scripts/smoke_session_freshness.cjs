"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
const execFile = require("node:util").promisify(require("node:child_process").execFile);
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");

async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert.ok(["127.0.0.1", "localhost", "[::1]"].includes(url.hostname));
  const browser = await chromium.launch({executablePath: process.env.RMG_CHROME_PATH});
  let recordFailure;
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(15000);
    await page.context().route("**/*", route => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
    await page.goto(url.toString());
    await page.waitForFunction(() => window.rmgDashboard?.hasToken());
    const admin = await page.evaluate(() => window.rmgDashboard.api("admin"));
    assert.equal(path.resolve(admin.paths.home), path.resolve(process.env.RMG_SMOKE_HOME));
    recordFailure = observeFailure(page, "session-freshness");

    const listPath = "**/ui/api/sessions?**";
    const count = page.locator("#session-count");
    await page.locator('[data-view="sessions"]').click();
    await page.waitForFunction(() => document.querySelector("#session-count").textContent === "0 个当前连接");
    await page.locator("#session-empty-title").getByText("暂无当前连接", {exact: true}).waitFor();
    const quick = page.getByRole("button", {name:"连接 freshness-loopback", exact:true});
    await quick.waitFor();
    await page.setViewportSize({width: 390, height: 844});
    await quick.waitFor();
    await page.setViewportSize({width: 1280, height: 800});
    assert.equal(await page.locator("#session-list .empty").isVisible(), false);
    assert.equal(await page.locator("#session-list-checked").isVisible(), false);

    // Capture an old zero from the real manager, then stop delivering list responses.
    let capture;
    const firstRoute = new Promise(resolve => { capture = resolve; });
    let hold = true;
    await page.route(listPath, route => {
      if (hold) capture(route);
      else return route.continue();
    });
    await page.route(/\/ui\/api\/overview\?scope=workspace$/, () => {});
    const stalledOverview = page.waitForRequest(/\/ui\/api\/overview\?scope=workspace$/);
    await page.locator("#refresh-workspace").click();
    const original = await firstRoute;
    const zero = await original.fetch();
    assert.equal((await zero.json()).result.active_total, 0);
    const result = await execFile(process.env.RMG_SMOKE_CLI,
      ["--home", process.env.RMG_SMOKE_HOME, "--json", "session", "open", "freshness-loopback",
        "--client-id", "freshness-agent", "--request-id", "freshness-first"], {timeout: 15000});
    const id = JSON.parse(result.stdout).id;
    assert.ok(id);
    await page.waitForFunction(() => document.querySelector("#session-list-error").textContent.includes("超时"));
    assert.equal(await count.textContent(), "状态待确认");
    assert.match(await page.locator("#session-list-checked").textContent(), /上次确认/);
    assert.equal(await page.locator("#session-list-checked").isVisible(), true);
    assert.equal(await page.locator("#session-list .empty").count(), 0);

    // An independently stalled overview must not prevent a later list poll.
    await stalledOverview;
    hold = false;
    await page.locator(`[data-tab-id="${id}"]`).waitFor();
    await page.locator("#term-list-toggle").click();
    await page.locator(`[data-session-id="${id}"]`).waitFor();
    assert.equal(await count.textContent(), "1 个当前连接");
    assert.ok(!(await page.locator("#session-list-error").isVisible()));
    assert.ok(!(await page.locator("#session-list-checked").isVisible()));
    await original.fulfill({response: zero});
    assert.equal(await count.textContent(), "1 个当前连接");

    // A direct retry can also replace a slow GET without waiting for its deadline.
    hold = true;
    const slow = new Promise(resolve => { capture = resolve; });
    await page.locator("#refresh-workspace").click();
    await slow;
    hold = false;
    const reread = page.waitForResponse(response => new URL(response.url()).pathname === "/ui/api/sessions" && response.ok(), {timeout: 2500});
    await page.locator("#refresh-workspace").click();
    await reread;
    assert.equal(await count.textContent(), "1 个当前连接");
    console.log("Chromium passed: a timed-out zero becomes unknown and recovers the real Agent session during a stalled overview; manual retry reads again.");
  } catch (error) {
    await recordFailure?.();
    throw error;
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(String(error.stack || error).replace(/https?:\/\/[^\s)"']+/g, "[local URL]"));
  process.exitCode = 1;
});
