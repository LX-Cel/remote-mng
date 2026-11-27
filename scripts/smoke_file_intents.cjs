"use strict";

const assert = require("node:assert/strict");
const {createHash} = require("node:crypto");
const fs = require("node:fs/promises");
const path = require("node:path");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");

async function checkDraft(page) {
  const input = page.locator("#files-input"), destination = page.locator("#files-destination");
  const overwrite = page.locator("#files-overwrite"), target = page.locator("#files-target");
  const file = name => ({name, mimeType: "application/octet-stream", buffer: Buffer.from(name)});
  await target.selectOption("file-a");
  await page.getByRole("button", {name: "SCP", exact: true}).click();
  assert.equal(await page.locator("#files-protocol").inputValue(), "scp");
  assert.match(await page.locator("#files-protocol-note").innerText(), /不校验/);
  await page.getByRole("button", {name: "SFTP", exact: true}).click();
  await input.setInputFiles(file("first.bin"));
  await overwrite.check();
  await input.setInputFiles(file("second.bin"));
  assert.equal(await overwrite.isChecked(), false);
  assert.equal(await destination.inputValue(), "/tmp/second.bin");
  await overwrite.check();
  await destination.fill("/tmp/renamed.bin");
  assert.equal(await overwrite.isChecked(), false);
  await overwrite.check();
  await target.selectOption("file-b");
  assert.equal(await overwrite.isChecked(), false);

  let release;
  const hold = new Promise(resolve => { release = resolve; });
  await page.route("**/ui/api/files/list", async route => {
    const result = await route.fetch();
    await hold;
    await route.fulfill({response: result});
  });
  const reading = page.waitForRequest(r => r.url().endsWith("/ui/api/files/list"));
  await page.locator("#files-browse").click();
  try {
    await reading;
    await input.setInputFiles(file("third.bin"));
  } finally { release(); }
  await page.locator("#files-table-wrap").waitFor();
  assert.equal(await destination.inputValue(), "/tmp/third.bin");
  await overwrite.check();
  await page.locator("#files-dropzone").evaluate(zone => {
    const drop = new Event("drop", {bubbles: true, cancelable: true});
    Object.defineProperty(drop, "dataTransfer", {value: {items: [{webkitGetAsEntry: () => ({isDirectory: true})}]}});
    zone.dispatchEvent(drop);
  });
  assert.equal(await page.locator("#files-upload").isDisabled(), true);
  assert.equal(await overwrite.isChecked(), false);
  assert.equal(await input.inputValue(), "");
  await target.selectOption("file-a");
}

async function checkLostReceipts(page, home) {
  const starts = [], queries = [], files = [];
  await page.route("**/ui/api/files/transfers", async route => {
    if (route.request().method() !== "POST") return route.continue();
    const body = route.request().postDataJSON();
    const response = await route.fetch();
    const accepted = await response.json();
    starts.push({body, operation: accepted.result?.operation_id});
    await route.abort("failed");
  });
  page.on("request", req => {
    const url = new URL(req.url());
    if (url.pathname.startsWith("/ui/api/files/requests/")) queries.push(url.pathname.split("/").pop());
  });
  const file = name => ({name, mimeType: "application/octet-stream", buffer: Buffer.from(name)});
  const input = page.locator("#files-input"), overwrite = page.locator("#files-overwrite");
  for (const name of ["original.bin", "next.bin"]) {
    await input.setInputFiles(file(name));
    await overwrite.check();
    await page.locator("#files-upload").click();
    await page.locator("#action-dialog[open] #action-confirm").click();
    await page.locator("#files-query:not(:disabled)").waitFor();
    const {body, operation} = starts.at(-1);
    assert.ok(operation);
    assert.deepEqual([body.target, body.remote_path, body.overwrite], ["file-a", "/tmp/" + name, true]);
    if (name === "next.bin") {
      // Same filename is not enough to identify a draft: replace the File object.
      await input.setInputFiles({...file(name), buffer: Buffer.from("a new draft")});
    }
    await page.locator("#files-query").click();
    await page.locator("#files-pending").waitFor({state: "hidden"});
    assert.equal(queries.at(-1), body.request_id);
    await page.waitForFunction(id => document.querySelector(
      '#files-history [data-transfer-id="' + id + '"] .badge')?.textContent === "传输完成", operation);
    const bytes = await fs.readFile(path.join(path.dirname(home), "file-device", "tmp", name));
    assert.equal(bytes.toString(), name);
    assert.equal(await overwrite.isChecked(), false);
    if (name === "original.bin") {
      assert.equal(await input.inputValue(), "");
      assert.equal(await page.locator("#files-upload").isDisabled(), true);
    } else {
      assert.equal(await page.locator("#files-upload").isEnabled(), true);
      assert.match(await page.locator("#files-selected").textContent(), /next\.bin/);
    }
    files.push(operation);
  }
  assert.equal(starts.length, 2);
  assert.equal(new Set(files).size, 2);
  assert.equal(queries.length, 2);

  // The receiver's original upload remains discoverable while the next draft is unsent.
  const original = starts[0];
  await page.locator('[data-view="tasks"]').click();
  assert.equal(await page.locator("#action-dialog").evaluate(dialog => dialog.open), false);
  await page.getByRole("button", {name:"查找全部操作", exact:true}).click();
  await page.locator("#activity-kind").selectOption("transfer");
  await page.locator("#activity-query").fill(original.body.request_id);
  const activity = page.locator(`#activity-list [data-activity-id="${original.operation}"]`);
  await activity.getByRole("button", {name:"查看传输详情", exact:true}).click();
  const detail = page.locator(`#files-history [data-transfer-id="${original.operation}"] details[open] pre`);
  await detail.waitFor();
  assert.equal(await page.locator("#files-history-search").inputValue(), original.operation);
  const record = JSON.parse(await detail.innerText());
  assert.equal(record.operation_id || record.id, original.operation);
  assert.equal(record.remote_path, "/tmp/original.bin");
  assert.equal(await fs.readFile(path.join(path.dirname(home), "file-device", "tmp", "next.bin"), "utf8"), "next.bin");
  await checkDispatchTransition(page, original);
  assert.equal(starts.length, 2);
}

async function checkDownload(page, home) {
  const expected = "loopback file download";
  const filename = "loopback.txt";
  await fs.writeFile(path.join(path.dirname(home), "file-device", "tmp", filename), expected);
  await page.locator("#files-browse").click();
  await page.getByRole("button", {name:"下载 /tmp/" + filename}).click();
  assert.equal(await page.locator("#action-dialog").evaluate(dialog => dialog.open), false);
  const save = page.locator("#files-active-receipt-save");
  await save.waitFor();
  assert.match(await page.locator("#files-active-receipt-status").innerText(), /可保存到电脑/);
  const [download] = await Promise.all([page.waitForEvent("download"), save.click()]);
  assert.equal(download.suggestedFilename(), filename);
  assert.equal(await fs.readFile(await download.path(), "utf8"), expected);
}

async function checkDispatchTransition(page, original) {
  const requestId = original.body.request_id, operationId = original.operation;
  const pendingId = "console-file-request-" + createHash("sha256").update(requestId).digest("hex");
  // Deliver snapshots from just before dispatch. The final history, record IDs
  // and device file come from the real upload, with no second transfer request.
  await page.route("**/ui/api/activities?**", async route => {
    if (new URL(route.request().url()).searchParams.get("query") !== requestId) return route.continue();
    const response = await route.fetch(), body = await response.json();
    const item = body.result.items.find(record => record.id === operationId);
    Object.assign(item, {id: pendingId, record_kind: "console_file_request", state: "pending", status_group: "active"});
    await route.fulfill({response, json: body});
  });
  let pendingHistory = false;
  await page.route("**/ui/api/files/transfers?**", async route => {
    if (!pendingHistory || new URL(route.request().url()).searchParams.get("query") !== requestId) return route.continue();
    const response = await route.fetch(), body = await response.json();
    const item = body.result.transfers.find(record => record.operation_id === operationId);
    Object.assign(item, {id: pendingId, state: "pending", operation_id: null});
    await route.fulfill({response, json: body});
  });
  const detail = id => page.locator(`#files-history [data-transfer-id="${id}"] details[open]`);
  for (const stillPending of [false, true]) {
    pendingHistory = stillPending;
    await page.locator('[data-view="tasks"]').click();
    await page.getByRole("button", {name:"查找全部操作", exact:true}).click();
    await page.locator("#activity-query").fill(requestId);
    await page.locator(`#activity-list [data-activity-id="${pendingId}"]`)
      .getByRole("button", {name:"查看传输详情", exact:true}).click();
    if (stillPending) {
      await detail(pendingId).waitFor();
      pendingHistory = false;
      await page.locator("#files-refresh").click();
    }
    await detail(operationId).waitFor();
    assert.equal(await page.locator("#files-history-search").inputValue(), requestId);
    const result = JSON.parse(await detail(operationId).locator("pre").innerText());
    assert.deepEqual([result.request_id, result.operation_id, result.state], [requestId, operationId, "succeeded"]);
  }
}

async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert.ok(["127.0.0.1", "localhost", "[::1]"].includes(url.hostname));
  const browser = await chromium.launch({executablePath: process.env.RMG_CHROME_PATH});
  let failure;
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(15000);
    await page.context().route("**/*", route => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
    await page.goto(url.toString());
    await page.waitForFunction(() => window.rmgDashboard?.hasToken());
    const admin = await page.evaluate(() => window.rmgDashboard.api("admin"));
    assert.equal(path.resolve(admin.paths.home), path.resolve(process.env.RMG_SMOKE_HOME));
    failure = observeFailure(page, "file-intents");
    await page.locator('[data-view="files"]').click();
    await checkDraft(page);
    await checkDownload(page, admin.paths.home);
    await checkLostReceipts(page, admin.paths.home);
    console.log("Chromium passed: confirmed overwrite, one-click SFTP download and verified browser save, independent recovery of lost upload receipts, and original record lookup without resubmission");
  } catch (error) {
    await failure?.();
    throw error;
  } finally { await browser.close(); }
}
main().catch(error => {
  console.error(String(error.stack || error).replace(/https?:\/\/[^\s)"']+/g, "[local URL]"));
  process.exitCode = 1;
});
