"use strict";

const chooseActivityKind = require("./browser/activity-kind.cjs");

const observeFailure = require("./browser/failure-evidence.cjs");
let writeFailure;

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

  const legacy = new URL(page.url());
  legacy.searchParams.set("view", "testing");
  legacy.searchParams.set("test", "run-a");
  legacy.searchParams.delete("pane");
  await page.goto(legacy.href);
  await page.locator("#test-detail-subtitle", {hasText: "run-a"}).waitFor();
  const resolved = new URL(page.url()).searchParams;
  assert.equal(resolved.get("view"), "tasks");
  assert.equal(resolved.get("pane"), "tests");
  assert.deepEqual(writes, []);
  await page.locator('[data-run-id="run-a"]').click();
  const detail = page.locator("#test-run-detail");
  const eventsButton = detail.getByRole("button", {name:"查看状态变化与完整记录",exact:true});
  await eventsButton.scrollIntoViewIfNeeded();
  const size = await detail.boundingBox();
  await eventsButton.click();
  const eventsDialog = page.getByRole("dialog", {name:"状态变化与完整记录",exact:true});
  await eventsDialog.locator("#test-events").waitFor();
  assert.deepEqual(await detail.boundingBox(),size);
  await eventsDialog.getByRole("button", {name:"返回",exact:true}).click();
  await eventsDialog.waitFor({state:"hidden"});
  assert(await eventsButton.evaluate(control=>control===document.activeElement));
  assert.deepEqual(writes, []);
  await page.locator("#test-resolve").click();
  await page.locator("#test-resolve-note").fill("Reviewed A");
  await page.locator("#test-resolve-confirm").check();
  const requested = page.waitForRequest(request => new URL(request.url()).pathname.endsWith("/runs/run-b"));
  await page.locator('[data-run-id="run-b"]').dispatchEvent("click");
  try {
    await requested;
    await page.locator("#test-resolve-dialog").waitFor({state:"hidden"});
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
  const select = async sid => {
    const tab = page.locator('#term-tabs [data-tab-id="' + sid + '"]');
    if (await tab.isVisible()) await tab.click();
    else await page.locator('#session-list button[data-session-id="' + sid + '"]').click();
  };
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
  const confirmation = page.locator("#action-dialog[open] #action-confirm");
  if (await confirmation.isVisible()) await confirmation.click();
  await page.locator("#session-owner", {hasText: "你正在操作"}).waitFor();
  const info = page.locator("#session-options-open");
  const dialog = page.locator("#session-options");
  await info.click();
  await page.locator("#session-draft-mode").click();
  const draft = page.locator("#session-input");
  await draft.fill("receipt-once");
  await page.locator("#session-options-close").click();
  await info.and(page.locator(":focus")).waitFor();
  assert.equal(sends, 0);
  await info.click();
  assert.equal(await draft.inputValue(), "receipt-once");
  await page.locator("#session-send").click();
  await page.locator("#session-options-feedback", {hasText: "结果未确认"}).waitFor();
  await page.locator("#session-options-close").click();
  await select(other);
  await select(original);
  await dialog.waitFor({state: "hidden"});
  assert.equal(await info.textContent(), "查询命令回执");
  await info.click();
  await page.locator("#session-retry").waitFor();
  assert.ok(await page.locator("#session-send").isDisabled());
  const saved = await page.evaluate(() => JSON.stringify(sessionStorage));
  assert.ok(saved.includes(rid) && !saved.includes("receipt-once"));
  await page.reload();
  await page.locator('[data-view="sessions"]').click();
  await select(original);
  await dialog.waitFor({state: "hidden"});
  await info.click();
  await page.locator("#session-retry").click();
  await page.locator("#session-options-feedback", {hasText: "发送结果仍待核实"}).waitFor();
  await page.locator("#session-retry").click();
  await page.locator("#session-retry").waitFor({state: "hidden"});
  assert.deepEqual({sends, claims, lookups}, {sends: 1, claims: 1, lookups: 2});
}

async function testDirectInputRecoveryOnNarrowScreen(page, [original, other]) {
  const rid = "unconfirmed-direct-receipt";
  await page.evaluate(([id, receipt]) => sessionStorage.setItem(
    "rmg.terminal.direct-receipts", JSON.stringify([[id, receipt]]),
  ), [original, rid]);
  const lookup = "**/ui/api/sessions/" + original + "/inputs/" + rid;
  let reads = 0, writes = 0;
  function countWrites(req) {
    if (req.method() === "POST" && new URL(req.url()).pathname.endsWith("/input")) writes++;
  }
  const queryReceipt = route => {
    reads++;
    assert.equal(route.request().method(), "GET");
    if (reads === 1) {
      return route.fulfill({json: {ok: true, result: {id: original, request_id: rid, written: false, outcome: "unknown"}}});
    }
    return route.fulfill({json: {ok: true, result: {id: original, request_id: rid, written: true}}});
  };
  await page.route(lookup, queryReceipt);
  page.on("request", countWrites);
  try {
    await page.setViewportSize({width: 390, height: 844});
    await page.reload();
    const row = id => page.locator('#session-list [data-session-id="' + id + '"]');
    const back = page.locator("#session-list-back");
    const query = page.getByRole("button", {name: "查询原输入"});
    const resume = page.getByRole("button", {name: "返回当前会话"});
    // Reload must restore the same detail view even on a narrow screen.
    await query.waitFor();
    assert.equal(await row(original).getAttribute("aria-pressed"), "true");
    await back.click();
    // Restored receipts are uncertain, not in flight. Only the affected
    // terminal is paused. It must stay discoverable after visiting another.
    await row(original).getByText("输入待核实").waitFor();
    await row(other).click();
    await page.locator("#session-title", {hasText: "receipt-b"}).waitFor();
    await query.waitFor({state: "hidden"});
    assert.equal(await row(other).getAttribute("aria-pressed"), "true");
    assert.equal(reads, 1, "Restored input should have one automatic read");
    await back.click();
    await row(original).getByText("输入待核实").waitFor();
    await row(original).focus();
    await page.keyboard.press("Enter");
    await page.locator("#session-title:focus").waitFor();
    await query.click();
    await query.waitFor({state: "hidden"});
    await back.click();
    await row(original).getByText("输入待核实").waitFor({state: "hidden"});
    await resume.waitFor({state: "hidden"});
    await row(other).click();
    await page.locator("#session-title", {hasText: "receipt-b"}).waitFor();
    assert.equal(reads, 2);
    assert.equal(writes, 0);
  } finally {
    page.off("request", countWrites);
    await page.unroute(lookup, queryReceipt);
    await page.setViewportSize({width: 1440, height: 900});
  }
}

async function navigate(page, view) {
  const tab = page.locator('[data-view="' + (view === "testing" ? "tasks" : view) + '"]');
  await tab.click();
  if (view === "tasks") await page.locator('[data-workspace-switch="tasks"] [data-pane="archive"]').click();
  if (view === "testing") await page.locator('[data-workspace-switch="tasks"] [data-open-testing="run"]').click();
  await page.locator('[data-page="' + view + '"]').waitFor();
}

async function testSettingsConflict(page) {
  await navigate(page, "settings");
  const toggleDefaults = page.locator("[data-setting=execution]");
  assert.ok(!await page.locator("#settings-log-limit").isVisible());
  await toggleDefaults.click();
  const cleanup = page.locator("#local-log-cleanup");
  assert.ok(!await page.locator("#local-log-days").isVisible());
  await cleanup.locator(".detail-view-trigger").click();
  await page.locator("#local-log-preview").click();
  await page.locator("#local-log-result", {hasText: "没有符合条件的日志"}).waitFor();
  await cleanup.locator(".detail-view-back").click();
  await page.locator("#local-log-days").waitFor({state: "hidden"});
  const agentPatch = timeout => page.evaluate(async value => {
    const admin = await window.rmgDashboard.api("admin");
    await window.rmgDashboard.api("admin/settings.patch", "POST", {
      expected_revision: admin.revision, dry_run: false, patch: {default_timeout: value},
    });
  }, timeout);
  await page.locator("#settings-log-limit").fill("12");
  await page.locator("[data-setting=configuration]").click();
  await page.locator("#settings-draft-state", {hasText: "有未保存的修改"}).waitFor();
  await toggleDefaults.click();
  assert.equal(await page.locator("#settings-log-limit").inputValue(), "12");
  await agentPatch(41);
  const save = page.locator('#settings-form button[type="submit"]');
  const write = page.waitForRequest(req => new URL(req.url()).pathname.endsWith("/settings.patch") && !req.postDataJSON().dry_run);
  // requestSubmit() without a submitter also covers keyboard/accessibility callers.
  await save.evaluate(button => button.form.requestSubmit());
  assert.deepEqual((await write).postDataJSON().patch, {local_log_max_bytes: 12 * 1048576});
  const receipt = page.locator("#settings-feedback");
  await receipt.filter({hasText: "设置已保存"}).waitFor();
  const current = () => page.evaluate(async () => (await window.rmgDashboard.api("admin")).settings);
  assert.equal((await current()).default_timeout, 41);
  assert.equal((await current()).local_log_max_bytes, 12 * 1048576);
  await page.locator("#settings-revert").click();
  await receipt.filter({hasText: "已撤销"}).waitFor();
  assert.equal((await current()).default_timeout, 41);
  assert.equal(await page.locator("#settings-log-limit").inputValue(), "64");
  await page.locator("#settings-timeout").fill("36");
  await agentPatch(47);
  await save.click();
  const conflict = page.locator("#action-dialog[open]");
  assert.match(await conflict.innerText(), /原值 41 秒，当前 47 秒，草稿 36 秒/);
  await conflict.locator("#action-cancel").click();
  assert.equal((await current()).default_timeout, 47);
  assert.equal(await page.locator("#settings-timeout").inputValue(), "36");
  await save.click();
  const applied = page.waitForResponse(res => new URL(res.url()).pathname.endsWith("/settings.patch") && !res.request().postDataJSON().dry_run);
  await conflict.locator("#action-confirm").click();
  await applied;
  await receipt.filter({hasText: "设置已保存"}).waitFor();
  assert.equal((await current()).default_timeout, 36);
  await agentPatch(48);
  await page.locator("#settings-revert").click();
  await page.locator("#settings-error").filter({hasText: "已在别处更新"}).waitFor();
  await page.locator("[data-setting=configuration]").click();
  assert.equal((await current()).default_timeout, 48);
}

async function testLegacyOverview(page) {
  const url = new URL(page.url());
  url.searchParams.set("view", "overview");
  url.searchParams.delete("pane");
  await page.goto(url.href);
  await page.locator("#workspace-pending-heading").waitFor();
  const resolved = new URL(page.url()).searchParams;
  assert.equal(resolved.get("view"), "tasks");
  assert.equal(resolved.get("pane"), "pending");
  await page.locator("[data-view='tasks']").click();
  await page.locator("#activity-list").waitFor();
  assert.equal(new URL(page.url()).searchParams.get("pane"), "activity");
  await page.goBack();
  await page.locator("#workspace-pending-heading").waitFor();

  const paths = "**/ui/api/{admin,overview}";
  const [admin, overview] = await page.evaluate(() =>
    Promise.all(["admin", "overview"].map(path => window.rmgDashboard.api(path))));
  const emptyTargets = route => route.fulfill({json: {ok: true, result: {
    ...(new URL(route.request().url()).pathname.endsWith("/admin") ? admin : overview),
    targets: [],
  }}});
  await page.route(paths, emptyTargets);
  try {
    await page.goto(url.href);
    await page.locator("#device-list-empty").waitFor();
    assert.equal(new URL(page.url()).searchParams.get("view"), "devices");
    assert.equal(new URL(page.url()).searchParams.has("pane"), false);
    assert.equal(await page.locator("#add-device").isVisible(), true);
  } finally {
    await page.unroute(paths, emptyTargets);
  }
}

async function testActivityNavigation(page) {
  for (const width of [1440, 390]) {
    await page.setViewportSize({width, height: 900});
    await navigate(page, "tasks");
    await page.locator("#page-heading").focus();
    await page.keyboard.press("/");
    await page.locator("#task-search:focus").waitFor();
    await page.locator("#task-activities").click();
    await page.locator("#page-heading").focus();
    await page.keyboard.press("/");
    const search = page.locator("#activity-query:focus");
    await search.waitFor();
    await search.fill("history-run");
    await chooseActivityKind(page, "test");
    // A repeated search leaves the previous rows in place, inert until the
    // matching response arrives. Scroll only the active result, as a user can.
    const row = page.locator("#activity-list:not([inert]) [data-activity-kind=test]").nth(9);
    const open = row.getByRole("button", {name: "查看运行"});
    await open.scrollIntoViewIfNeeded();
    const id = await row.getAttribute("data-activity-id");
    const original = await page.evaluate(desktop => desktop
      ? document.getElementById("workspace-stage").scrollTop : window.scrollY, width === 1440);
    assert.ok(original > 100, "The test record link should require scrolling");
    await open.click();
    await page.locator("#test-detail-subtitle", {hasText: id}).waitFor();
    await page.goBack();
    await row.waitFor();
    assert.equal(await page.locator("#activity-query").inputValue(), "history-run");
    assert.equal(await page.locator("#activity-kind").inputValue(), "test");
    await page.waitForFunction(({desktop, original}) => {
      const current = desktop ? document.getElementById("workspace-stage").scrollTop : window.scrollY;
      return Math.abs(current - original) <= 2;
    }, {desktop: width === 1440, original});
  }
  await page.setViewportSize({width: 1440, height: 900});
}

async function testHistoryAndFocus(page) {
  // Simulate an update to the opened receipt between successive real history responses.
  let generation = 0;
  await page.route("**/ui/api/activities?**", async route => {
    const response = await route.fetch(), body = await response.json();
    const row = body.result.items.find(item => item.id === "history-file-000");
    if (row) row.label = "传输记录 " + ++generation;
    await route.fulfill({response, json: body});
  });
  for (const width of [1440, 390]) {
    await page.setViewportSize({width, height: 900});
    await navigate(page, "tasks");
    const taskBack = page.locator('[data-work-back="task-workspace"]');
    if (await taskBack.isVisible()) await taskBack.click();
    await page.locator('[data-work-for="task-state"]').getByRole("button", {name: "进行中"}).click();
    await page.locator("#task-search").fill("历史编译");
    await page.locator("#tasks").getByRole("button", {name: "下一页任务"}).click();
    await page.locator("#task-filter-count", {hasText: "51–100 / 101"}).waitFor();
    await page.locator("#task-search").fill("HISTORY-TASK-000");
    await page.locator("#tasks").getByRole("button", {name: /历史编译 000/}).click();
    await page.locator("#task-title", {hasText: "历史编译 000"}).waitFor();
    await page.locator("#task-filter-count", {hasText: "1–1 / 1"}).waitFor({state: "attached"});
    if (width === 390) {
      assert.equal(await page.locator("#task-search").isVisible(), false);
      await taskBack.click();
      assert.equal(await page.locator("#task-search").inputValue(), "HISTORY-TASK-000");
      assert.ok(await page.locator('#tasks [aria-pressed="true"]').evaluate(button => button === document.activeElement));
    }
    await navigate(page, "devices");
    const device = page.locator('[data-device-name="receipt-a"] button.device-summary');
    await device.waitFor({state:"attached"});
    // On a phone a device's history lives inside its detail, not above the full roster.
    if (await device.isVisible()) await device.click();
    await page.locator("#device-workspace-detail").getByRole("button",{name:"本设备记录",exact:true}).click();
    await page.locator("#activity-more-filters").click();
    assert.equal(JSON.parse(await page.locator("#activity-target").inputValue())[0],"receipt-a");
    await page.locator("#activity-target").selectOption("");
    await page.locator('#activity-more-filters[aria-expanded="true"]').click();
    await chooseActivityKind(page, "transfer");
    await page.locator("#activity-next:enabled").waitFor();
    const record = page.locator('#activity-list [data-activity-id="history-file-000"]');
    assert.equal(await record.count(), 0);
    await page.locator("#activity-query").fill("history-file-000");
    const identifier = record.getByRole("button", {name: "记录编号", exact: true});
    await identifier.click();
    const details = page.getByRole("dialog", {name: "记录编号", exact: true});
    for (let i = 0; i < 3; i++) {
      const previous = await record.locator("strong").textContent();
      await page.locator("#refresh-workspace").evaluate(button => button.click());
      await page.waitForFunction(old => {
        const title = document.querySelector('[data-activity-id="history-file-000"] strong');
        return title && title.textContent !== old;
      }, previous);
      assert.ok(await details.evaluate(d => d.open && d.querySelector("h2") === document.activeElement));
    }
    await details.getByRole("button", {name: "返回", exact: true}).click();
    await identifier.and(page.locator(":focus")).waitFor();
    const openRecord = record.getByRole("button", {name: "查看传输详情"});
    await openRecord.click();
    await page.locator('#files-dialog[open] #files-active-receipt[data-transfer-id="history-file-000"]').waitFor();
    assert.equal(await page.locator('[data-page="devices"]').isVisible(), true);
    await page.keyboard.press("Escape");
    await page.locator("#files-dialog").waitFor({state: "hidden"});
    await openRecord.and(page.locator(":focus")).waitFor();
    await page.locator("#close-device-activities").click();
    await navigate(page, "testing");
    const testBack = page.locator('[data-work-back="test-workspace"]');
    if (await testBack.isVisible()) await testBack.click();
    const tests = page.locator("#test-run-search");
    await tests.fill("");
    await page.locator("#test-history-next").waitFor();
    await tests.fill("history-run-000");
    await page.locator('[data-run-id="history-run-000"]').click();
    await page.locator("#test-detail-subtitle", {hasText: "history-run-000"}).waitFor();
    assert.equal(await page.locator("#test-launch").isVisible(), false);
    const evidence = page.locator("#test-evidence").getByRole("button", {name: "查看证据位置与校验摘要", exact: true}).first();
    await evidence.click();
    const evidenceView = page.getByRole("dialog", {name: "查看证据位置与校验摘要", exact: true});
    await evidenceView.waitFor();
    for (let i = 0; i < 3; i++) {
      const report = page.waitForResponse(res => new URL(res.url()).pathname.endsWith("/history-run-000/report"));
      await page.locator("#refresh-workspace").evaluate(b => b.click());
      await report;
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.ok(await evidenceView.evaluate(d => d.open && d.querySelector("h2") === document.activeElement));
    }
    await evidenceView.getByRole("button", {name: "返回", exact: true}).click();
    await evidence.and(page.locator(":focus")).waitFor();
    if (width === 390) {
      assert.equal(await tests.isVisible(), false);
      await testBack.click();
      assert.ok(await page.locator('[data-run-id="history-run-000"]').evaluate(button => button === document.activeElement));
    }
    await page.locator("#test-new-run").click();
    await page.locator("#test-launch").waitFor();
    assert.equal(await page.locator("#test-run-detail").isVisible(), false);
    assert.equal(await tests.inputValue(), "history-run-000");
    assert.equal(await page.locator('[data-run-id="history-run-000"]').getAttribute("aria-pressed"), "false");
  }
  await page.setViewportSize({width: 1440, height: 900});
}

async function testDocumentAnchor(page) {
  await navigate(page, "settings");
  await page.locator("[data-setting=execution]").click();
  const timeout = page.locator("#settings-timeout");
  const original = await timeout.inputValue();
  const draft = original === "29" ? "30" : "29";
  await timeout.fill(draft);
  await page.locator("[data-setting=configuration]").click();
  await page.locator("#logout").click();
  await page.locator("#action-dialog[open]").getByRole("button", {name: "继续编辑"}).click();
  assert.equal(await timeout.inputValue(), draft);
  assert.ok(await page.evaluate(() => window.rmgDashboard.hasToken()));
  await page.locator("[data-setting=execution]").click();
  await page.locator("#settings-revert").click();
  assert.equal(await timeout.inputValue(), original);
  await page.locator("[data-setting=configuration]").click();
  await page.locator(".skip-link").focus();
  await page.keyboard.press("Enter");
  await page.waitForFunction(() => location.hash === "#main-content");
  await page.reload();
  await page.waitForFunction(() => window.rmgDashboard?.hasToken());
  assert.ok(await page.evaluate(async () => Boolean((await window.rmgDashboard.api("admin")).revision)));
  await page.goBack();
  assert.ok(await page.evaluate(async () => Boolean((await window.rmgDashboard.api("admin")).revision)));
  await page.locator("#logout").click();
  await page.reload();
  await page.waitForFunction(() => window.rmgDashboard && !window.rmgDashboard.hasToken());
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
    writeFailure = observeFailure(page, "recovery");
    await testLegacyOverview(page);
    await testSettingsConflict(page);
    await testActivityNavigation(page);
    await testHistoryAndFocus(page);
    await navigate(page, "sessions");
    await page.reload();
    await testRunSelection(page);
    await testLostInput(page, JSON.parse(process.env.RMG_SMOKE_SESSIONS));
    await testDirectInputRecoveryOnNarrowScreen(page, JSON.parse(process.env.RMG_SMOKE_SESSIONS));
    await testDocumentAnchor(page);
    console.log("Chromium passed: legacy entry, settings conflict, archive search, focus across refresh, keyboard anchor, delayed selection and lost input on desktop and narrow screens");
  } catch (error) {
    await writeFailure?.();
    throw error;
  } finally { await browser.close(); }
}
main().catch(error => {
  console.error(String(error.stack || error).replace(/https?:\/\/[^\s)"']+/g, "[local URL]"));
  process.exitCode = 1;
});
