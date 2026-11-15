"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");

async function testRunSelection(page) {
  const records = ["run-a", "run-b"].map(id => ({
    id, test: "Test " + id, target: "lab", state: "needs_attention", verdict: "unknown", resource_held: true,
  }));
  let resumeDetail;
  const gate = new Promise(resolve => { resumeDetail = resolve; });
  const writes = [];
  await page.route("**/ui/api/testing/runs**", async route => {
    const req = route.request();
    const [, id, sub] = new URL(req.url()).pathname.split("/testing/")[1].split("/");
    const record = records.find(item => item.id === id);
    if (req.method() === "POST") {
      writes.push({id, sub, body: req.postDataJSON()});
      return route.fulfill({json: {ok: true, result: {}}});
    }
    if (id === "run-b" && !sub) await gate;
    const result = !id ? {runs: records} : sub === "logs" ? {data: "", eof: true, next_offset: 0}
      : sub === "report" ? {report: {metrics: {}}} : record;
    assert.ok(result);
    return route.fulfill({json: {ok: true, result}});
  });

  await page.locator('[data-view="testing"]').click();
  await page.locator('[data-run-id="run-a"]').click();
  await page.locator("#test-resolve").click();
  await page.locator("#test-resolve-note").fill("Reviewed A");
  await page.locator("#test-resolve-confirm").check();
  const requested = page.waitForRequest(request => new URL(request.url()).pathname.endsWith("/runs/run-b"));
  await page.locator('[data-run-id="run-b"]').click();
  try {
    await requested;
    await page.locator("#test-run-detail").waitFor({state: "hidden"});
    await page.locator("#test-resolve-form").dispatchEvent("submit");
    assert.equal(await page.locator("#test-resolve-confirm").isChecked(), false);
  } finally { resumeDetail(); }
  await page.locator("#test-detail-subtitle", {hasText: "run-b"}).waitFor();
  assert.deepEqual(writes, []);
  await page.locator("#test-resolve").click();
  await page.locator("#test-resolve-note").fill("Reviewed B");
  await page.locator("#test-resolve-confirm").check();
  const saved = page.waitForResponse(response => new URL(response.url()).pathname.endsWith("/runs/run-b/resolve"));
  await page.locator('#test-resolve-form button[type="submit"]').click();
  await saved;
  assert.deepEqual(writes, [{id: "run-b", sub: "resolve", body: {note: "Reviewed B", confirm: true, expected_state: "needs_attention"}}]);
}

async function testLostInput(page, [original, other]) {
  const select = async sid => page.locator("#session-list button").filter({hasText: sid}).click();
  let sends = 0, claims = 0, lookups = 0, rid;
  page.on("request", req => {
    if (req.method() === "POST" && new URL(req.url()).pathname.endsWith("/claim")) claims++;
  });
  await page.route("**/ui/api/sessions/" + original + "/write", async route => {
    if (++sends === 1) {
      rid = route.request().postDataJSON().request_id;
      const committed = await route.fetch();
      assert.equal((await committed.json()).result.written, true);
    }
    await route.abort("failed");
  });
  await page.route("**/ui/api/sessions/" + original + "/steps/*", async route => {
    assert.equal(route.request().method(), "GET");
    assert.equal(new URL(route.request().url()).pathname.split("/").pop(), rid);
    if (++lookups === 1) {
      return route.fulfill({json: {ok: true, result: {written: false, outcome: "unknown"}}});
    }
    return route.continue();
  });
  await page.locator('[data-view="sessions"]').click();
  await select(original);
  await page.locator("#session-claim").click();
  await page.locator("#action-dialog[open] #action-confirm").click();
  await page.locator("#session-input").fill("receipt-once");
  await page.locator("#session-send").click();
  await page.locator("#session-feedback", {hasText: "结果未确认"}).waitFor();
  await select(other);
  await select(original);
  await page.locator("#session-retry").waitFor();
  assert.ok(await page.locator("#session-send").isDisabled());
  const saved = await page.evaluate(() => JSON.stringify(sessionStorage));
  assert.ok(saved.includes(rid) && !saved.includes("receipt-once"));
  await page.reload();
  await page.locator('[data-view="sessions"]').click();
  await select(original);
  await page.locator("#session-retry").click();
  await page.locator("#session-feedback", {hasText: "发送结果仍待核实"}).waitFor();
  await page.locator("#session-retry").click();
  await page.locator("#session-retry").waitFor({state: "hidden"});
  assert.deepEqual({sends, claims, lookups}, {sends: 1, claims: 1, lookups: 2});
}

async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert.ok(["localhost", "127.0.0.1", "[::1]"].includes(url.hostname));
  const browser = await chromium.launch({executablePath: process.env.RMG_CHROME_PATH});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(12000);
    await page.context().route("**/*", route =>
      new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
    await page.goto(url.toString());
    await page.waitForFunction(() => window.rmgDashboard?.hasToken());
    const admin = await page.evaluate(() => window.rmgDashboard.api("admin"));
    assert.equal(path.resolve(admin.paths.home), path.resolve(process.env.RMG_SMOKE_HOME));
    await testRunSelection(page);
    await testLostInput(page, JSON.parse(process.env.RMG_SMOKE_SESSIONS));
    console.log("Chromium passed: delayed test selection, lost input, read-only lookup across reload");
  } finally { await browser.close(); }
}
main().catch(error => {
  console.error(String(error.stack || error).replace(/https?:\/\/[^\s)"']+/g, "[local URL]"));
  process.exitCode = 1;
});
