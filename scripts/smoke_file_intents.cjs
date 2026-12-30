"use strict";

const chooseActivityKind = require("./browser/activity-kind.cjs");

const assert = require("node:assert/strict");
const {createHash} = require("node:crypto");
const fs = require("node:fs/promises");
const path = require("node:path");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");
const deviceCommand = require("./browser/device-command.cjs");

const file = (name, content = name) => ({name, mimeType: "application/octet-stream", buffer: Buffer.from(content)});
const recordButton = (page, id) => page.locator('#activity-list [data-activity-id="' + id + '"]')
  .getByRole("button", {name: "查看传输详情", exact: true});
const receipt = (page, id) => page.locator('#files-active-receipt[data-transfer-id="' + id + '"]');

async function navigate(page, view) {
  const visible = page.locator('[data-page="' + view + '"]');
  if (await visible.isVisible()) return;
  await page.locator('[data-view="' + view + '"]').click();
  await visible.waitFor();
}

async function selectDevice(page, target) {
  await navigate(page, "devices");
  const pane = page.locator("#device-workspace-detail");
  const heading = pane.getByRole("heading", {name: target, exact: true});
  if (!await heading.isVisible()) {
    const back = page.locator("#device-workspace-back");
    if (await back.isVisible()) await back.click();
    await page.locator('[data-device-name="' + target + '"]').getByRole("button", {name: target}).click();
  }
  await heading.waitFor();
  return pane;
}

async function openTransfer(page, target) {
  const pane = await selectDevice(page, target);
  const button = pane.getByRole("button", {name: "传文件", exact: true});
  await button.click();
  await page.locator("#files-dialog[open]").waitFor();
  await page.locator("#files-device-name", {hasText: target}).waitFor();
  await page.waitForFunction(() => document.getElementById("files-target-note").textContent !== "正在读取设备配置…");
  await page.locator("#files-workspace:visible, #files-active-receipt:visible").first().waitFor();
  assert.equal(await page.locator('[data-page="devices"]').isVisible(), true);
  return button;
}

async function closeTransfer(page) {
  await page.locator("#files-close").click();
  await page.locator("#files-dialog").waitFor({state: "hidden"});
}

async function checkMonitorDraft(page) {
  const pane = await selectDevice(page, "file-a");
  // Neither a login probe nor an interactive session is authorized by this fixture.
  const actions = pane.locator(".device-row-actions");
  assert.equal(await actions.getByRole("button", {name: /测试连接|打开终端|准备终端/}).count(), 0);
  assert.equal(await actions.locator(".device-primary:visible").innerText(), "传文件");
  const open = page.locator("#term-palette-open");
  await deviceCommand(page,"查看监测记录");
  const status = page.locator("#monitor-dialog[open]");
  await status.getByRole("button", {name:"监测设置", exact:true}).click();
  const form = status.locator(".monitor-settings");
  const paths = form.getByLabel("采集日志的文件", {exact:true});
  assert.equal(await paths.isVisible(), false);
  await form.getByRole("checkbox").check();
  await paths.fill("/tmp/保留.log");
  await form.getByRole("button", {name:"添加 openUBMC 常用日志"}).click();
  assert.ok((await paths.inputValue()).startsWith("/tmp/保留.log\n"));
  await form.getByRole("button", {name:"撤销添加"}).click();
  assert.equal(await paths.inputValue(), "/tmp/保留.log");
  await page.keyboard.press("Escape");
  await status.getByRole("button", {name:/未保存/}).waitFor();
  await page.keyboard.press("Escape");
  await page.locator("#action-cancel").click();
  await form.waitFor();
  assert.equal(await paths.inputValue(), "/tmp/保留.log");
  await form.getByRole("button", {name:"还原设置"}).click();
  assert.equal(await paths.isVisible(), false);
  await form.getByRole("combobox").selectOption("30");
  await form.getByRole("button", {name:"保存监测设置"}).click();
  await status.getByText("监测设置已保存。", {exact:true}).filter({visible:true}).waitFor();
  await page.keyboard.press("Escape");
  await open.and(page.locator(":focus")).waitFor();
  await deviceCommand(page,"查看监测记录");
  await status.getByRole("button", {name:"监测设置", exact:true}).click();
  assert.equal(await form.getByRole("combobox").inputValue(), "30");
  await page.keyboard.press("Escape");
  await page.keyboard.press("Escape");
  await open.and(page.locator(":focus")).waitFor();
  await deviceCommand(page,"导出此设备");
  const review = page.locator("#device-export-dialog[open]");
  await review.getByRole("button", {name:"下载 JSON", exact:true}).waitFor();
  assert.equal(await review.locator("#device-export-reviewed li.device-package-row").count(), 1);
  assert.equal(await review.locator("#device-export-reviewed strong").first().textContent(), "file-a");
  await review.getByRole("button", {name:"修改选择", exact:true}).click();
  assert.ok(await review.getByRole("checkbox", {name:"file-a",exact:true}).isChecked());
  await page.keyboard.press("Escape");
  await review.waitFor({state:"hidden"});
  await open.and(page.locator(":focus")).waitFor();
}

async function checkEmptyRecords(page) {
  await navigate(page, "tasks");
  if (!await page.locator("#device-activities").isVisible()) await page.locator("#task-activities").click();
  await page.locator("#activity-count", {hasText:"还没有执行记录"}).waitFor();
  assert.equal(await page.locator("#activity-query").isVisible(), false);
  assert.equal(await page.locator("#draft-choose").isVisible(), false);
  assert.ok(await page.locator("#activity-refresh").isHidden());
  assert.ok(await page.locator("#refresh-workspace").isVisible());
}

async function backdropPosition(page) {
  const box = await page.locator("#files-dialog").boundingBox();
  assert.ok(box && box.x > 0, "The desktop drawer has a visible backdrop");
  return {x: box.x / 2, y: box.y + 8};
}

async function checkBackdropDismissal(page) {
  const opener = await openTransfer(page, "file-a");
  const dialog = page.locator("#files-dialog");
  const box = await dialog.boundingBox(), outside = await backdropPosition(page);
  await page.mouse.click(box.x + 8, box.y + 8);
  assert.ok(await dialog.isVisible(), "Clicking drawer padding keeps it open");
  await page.mouse.move(box.x + 8, box.y + 8);
  await page.mouse.down();
  await page.mouse.move(outside.x, outside.y);
  await page.mouse.up();
  assert.ok(await dialog.isVisible(), "Dragging from the drawer onto the backdrop keeps it open");
  await page.evaluate(() => {
    document.addEventListener("click", event => {
      document.body.dataset.drawerBackdropClick = String(event.target.id === "files-dialog");
    }, {capture: true, once: true});
  });
  await page.mouse.click(outside.x, outside.y);
  await dialog.waitFor({state: "hidden"});
  assert.equal(await page.locator("body").getAttribute("data-drawer-backdrop-click"), "true");
  await opener.and(page.locator(":focus")).waitFor();
}

async function chooseUpload(page) {
  const panel = page.locator("#files-upload-panel");
  const action = page.locator('[data-files-direction="upload"]');
  if (!await panel.isVisible()) {
    if (!await action.isVisible()) await chooseFiles(page);
    await action.click();
  }
  await panel.waitFor();
}

async function chooseFiles(page) {
  for (const selector of ["#files-relay-result-back", '[data-files-direction="browse"]', "#files-relay-back", "#files-relay-narrow-back"]) {
    const back = page.locator(selector);
    if (await back.isVisible()) {
      await back.click();
      break;
    }
  }
}

async function browseTmp(page, refresh = false) {
  const folder = page.locator("#files-path");
  if (!await page.locator("#files-browser-content").isVisible()) {
    await page.locator("#files-toggle-browser").click();
    if (await folder.inputValue() === "/tmp") return;
  }
  if (!refresh && await folder.inputValue() === "/tmp" && await page.locator("#files-table-wrap").isVisible()) return;
  const edit = page.locator("#files-source-path-edit");
  await folder.or(edit).filter({visible: true}).first().waitFor();
  if (!await folder.isVisible() && await edit.isVisible()) await edit.click();
  if (await folder.inputValue() !== "/tmp") await folder.fill("/tmp");
  await page.locator("#files-browse").click();
}

async function checkDraftAndDeviceIsolation(page, base) {
  await fs.writeFile(path.join(base, "file-device", "tmp", "a-private.txt"), "A only");
  await fs.writeFile(path.join(base, "other-file-device", "tmp", "b-private.txt"), "B only");
  const opener = await openTransfer(page, "file-a");
  await chooseUpload(page);
  const input = page.locator("#files-input"), destination = page.locator("#files-destination");
  const preview = page.locator("#files-upload-destination");
  const advanced = page.locator("#files-protocol-group > .detail-view-trigger");
  await advanced.click();
  await page.getByRole("button", {name: "SCP", exact: true}).click();
  assert.equal(await page.locator("#files-protocol").inputValue(), "scp");
  assert.match(await page.locator("#files-protocol-note").innerText(), /不.*校验/);
  await page.getByRole("button", {name: "SFTP", exact: true}).click();
  await page.locator("#files-protocol-group .detail-view-back").click();
  const writes = [];
  const watch = req => {
    if(req.method() === "POST" && /\/ui\/api\/files\/(uploads?|transfers)(?:\/|$)/.test(new URL(req.url()).pathname))
      writes.push(new URL(req.url()).pathname);
  };
  page.on("request",watch);
  const selected = await page.evaluateHandle(() => {
    const data = new DataTransfer();
    data.items.add(new File(["pending"],"draft.bin"));
    return data;
  });
  await page.locator("#files-dropzone").dispatchEvent("drop",{dataTransfer:selected});
  await selected.dispose();
  await page.locator("#files-selected").filter({hasText:"draft.bin"}).waitFor({timeout:2000});
  await destination.fill("/incoming");
  assert.match(await preview.textContent(), /\/incoming\/draft\.bin/);
  assert.deepEqual(writes, [], "a drop in the upload form must wait for the chosen directory and submit");
  page.off("request",watch);
  await destination.fill("/tmp");
  await input.setInputFiles(file("first.bin"));
  assert.equal(await destination.inputValue(), "/tmp");
  assert.match(await preview.textContent(), /\/tmp\/first\.bin/);
  await destination.fill("/incoming");
  await input.setInputFiles(file("second.bin"));
  assert.match(await preview.textContent(), /\/incoming\/second\.bin/);
  assert.equal(await page.locator("#files-browser-content").isVisible(), false);
  await page.locator("#files-toggle-browser").click();
  await page.locator("#files-table-wrap").waitFor();
  assert.equal(await page.locator("#files-upload-panel").isVisible(), false, "The directory picker replaces the upload form");
  await page.locator("#files-source-path-edit").click();
  assert.ok(await page.locator("#files-path").isVisible());
  assert.equal(await page.locator("#files-table-wrap").isVisible(), false, "Editing the path replaces the directory list");
  await page.locator("#files-source-path-edit").click();
  await page.locator("#files-toggle-browser").click();
  await page.locator("#files-upload-panel").waitFor();
  assert.equal(await destination.inputValue(), "/incoming");
  assert.match(await preview.textContent(), /\/incoming\/second\.bin/);
  await chooseFiles(page);

  let release, responded;
  const gate = new Promise(resolve => { release = resolve; });
  const staleResponse = new Promise(resolve => { responded = resolve; });
  const holdA = async route => {
    if (route.request().postDataJSON().target !== "file-a") return route.continue();
    try {
      const result = await route.fetch();
      await gate;
      await route.fulfill({response: result});
    } catch (error) {
      if (!/Route is already handled/.test(error.message)) throw error;
    } finally { responded(); }
  };
  await page.route("**/ui/api/files/list", holdA);
  const reading = page.waitForRequest(req => req.url().endsWith("/ui/api/files/list") && req.postDataJSON().target === "file-a");
  try {
    await browseTmp(page, true);
    await reading;
    await closeTransfer(page);
    await opener.and(page.locator(":focus")).waitFor();
    await openTransfer(page, "file-b");
    await chooseUpload(page);
    assert.equal(await input.inputValue(), "", "A draft must never appear for B");
    assert.equal(await destination.inputValue(), "/tmp");
    assert.equal(await page.locator("#files-browser-content").isVisible(), false);
    await chooseFiles(page);
    await browseTmp(page);
    const entries = page.locator("#files-entries");
    await entries.getByText("b-private.txt", {exact: true}).waitFor();
    release();
    await staleResponse;
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal(await entries.getByText("a-private.txt", {exact: true}).count(), 0);
    assert.ok(await entries.getByText("b-private.txt", {exact: true}).isVisible());
  } finally {
    release();
    await page.unroute("**/ui/api/files/list", holdA);
  }

  await chooseUpload(page);
  await input.setInputFiles(file("third.bin"));
  await page.locator("#files-dropzone").evaluate(zone => {
    const drop = new Event("drop", {bubbles: true, cancelable: true});
    Object.defineProperty(drop, "dataTransfer", {value: {items: [{webkitGetAsEntry: () => ({isDirectory: true})}]}});
    zone.dispatchEvent(drop);
  });
  assert.equal(await page.locator("#files-upload").isEnabled(), true);
  assert.match(await page.locator("#files-selected").textContent(),/third.bin/);
  assert.match(await input.inputValue(), /third\.bin$/);
  await closeTransfer(page);
}

async function checkCollision(page, base) {
  const remote = path.join(base, "file-device", "tmp", "collision.bin");
  await fs.writeFile(remote, "existing");
  await openTransfer(page, "file-a");
  await chooseUpload(page);
  const destination = page.locator("#files-destination");
  assert.equal(await destination.inputValue(), "/incoming", "Switching devices preserves A's own draft");
  await destination.fill("/tmp");
  const original = page.waitForRequest(req => req.method() === "POST" && req.url().endsWith("/ui/api/files/transfers"));
  await page.locator("#files-input").setInputFiles(file("collision.bin", "replacement"));
  let releaseUpload;
  const uploadGate = new Promise(resolve => { releaseUpload = resolve; });
  await page.route("**/ui/api/files/uploads", async route => {
    await uploadGate;
    await route.continue();
  }, {times: 1});
  try {
    await page.locator("#files-upload").click();
    await page.locator("#files-staging").waitFor();
    const outside = await backdropPosition(page);
    await page.mouse.click(outside.x, outside.y);
    assert.ok(await page.locator("#files-staging").isVisible(), "Clicking the backdrop does not cancel a staging upload");
  } finally {
    releaseUpload();
  }
  const first = (await original).postDataJSON();
  assert.deepEqual([first.target, first.remote_path, first.overwrite], ["file-a", "/tmp/collision.bin", false]);
  const conflict = page.locator("#files-upload-conflict");
  await conflict.waitFor();
  assert.equal(await fs.readFile(remote, "utf8"), "existing");
  await conflict.getByRole("button", {name: "改名上传", exact: true}).click();
  const name = page.locator("#files-upload-name");
  assert.ok(await name.evaluate(input => input === document.activeElement));
  await name.fill("collision-copy.bin");
  await page.locator("#files-upload").click();
  await page.locator("#files-active-receipt-status", {hasText: "传输完成"}).waitFor();
  assert.equal(await fs.readFile(path.join(path.dirname(remote), "collision-copy.bin"), "utf8"), "replacement");
  assert.equal(await fs.readFile(remote, "utf8"), "existing");

  await page.locator("#files-input").setInputFiles(file("collision.bin", "replacement"));
  await page.locator("#files-upload").click();
  await conflict.waitFor();
  const overwrite = conflict.getByRole("button", {name: "覆盖并上传", exact: true});
  await overwrite.click();
  const confirmation = page.locator("#action-dialog[open]");
  await confirmation.waitFor();
  await confirmation.locator("#action-cancel").click();
  assert.equal(await fs.readFile(remote, "utf8"), "existing");

  const replacement = page.waitForRequest(req => req.method() === "POST" && req.url().endsWith("/ui/api/files/transfers"));
  await overwrite.click();
  await confirmation.locator("#action-confirm").click();
  const second = (await replacement).postDataJSON();
  assert.deepEqual([second.target, second.remote_path, second.overwrite], ["file-a", "/tmp/collision.bin", true]);
  assert.notEqual(second.request_id, first.request_id, "The confirmed overwrite is a new intent");
  await page.locator("#files-active-receipt-status", {hasText: "传输完成"}).waitFor();
  assert.equal(await fs.readFile(remote, "utf8"), "replacement");
  await closeTransfer(page);
}

async function checkDrop(page,base) {
  await openTransfer(page,"file-a");
  await chooseFiles(page);
  await browseTmp(page);
  await page.locator("#files-table-wrap:visible").waitFor();
  await page.waitForFunction(()=>!document.querySelector("#files-browse").disabled);
  const zone = page.locator("#files-browser-content");
  const remote = path.join(base,"file-device","tmp","拖放.bin");
  const posts = [];
  page.on("request", req=>{
    if (req.method()==="POST" && req.url().endsWith("/ui/api/files/transfers")) posts.push(req.postDataJSON());
  });
  const data = await page.evaluateHandle(() => {
    const transfer = new DataTransfer();
    transfer.items.add(new File(["dropped once"], "拖放.bin", {type:"application/octet-stream"}));
    return transfer;
  });
  await zone.dispatchEvent("drop",{dataTransfer:data});
  await data.dispose();
  await page.locator("#files-active-receipt[data-state=succeeded]").filter({hasText:"拖放.bin"}).waitFor({timeout:8000}).catch(async error=>{
    console.error({submitted:posts.length,state:await page.locator("#files-active-receipt").getAttribute("data-state"),
      notice:(await page.locator("#files-notice").textContent()).slice(0,90),selected:(await page.locator("#files-selected").textContent()).slice(0,50)});
    throw error;
  });
  assert.equal(await fs.readFile(remote,"utf8"),"dropped once");
  assert.deepEqual(posts.map(p=>[p.target,p.remote_path,p.overwrite]),[["file-a","/tmp/拖放.bin",false]]);
  assert.equal(await page.locator("#action-dialog[open]").count(),0);
  await closeTransfer(page);
}

async function checkDownload(page) {
  await openTransfer(page, "file-a");
  await chooseFiles(page);
  await browseTmp(page);
  const file = page.locator("[data-file-select-source]").filter({hasText: "a-private.txt"});
  await file.click();
  assert.equal(await file.getAttribute("aria-pressed"), "true");
  await file.click();
  assert.equal(await file.getAttribute("aria-pressed"), "false");
  assert.equal(await page.locator("#files-source-actions").isVisible(), false);
  const [download] = await Promise.all([page.waitForEvent("download"), file.dblclick()]);
  assert.equal(await page.locator("#action-dialog").evaluate(dialog => dialog.open), false);
  const save = page.locator("#files-active-receipt-save");
  await save.waitFor();
  assert.match(await page.locator("#files-active-receipt-status").innerText(), /可保存到电脑/);
  assert.equal(download.suggestedFilename(), "a-private.txt");
  assert.equal(await fs.readFile(await download.path(), "utf8"), "A only");
  await closeTransfer(page);
}

async function showActivity(page, view, query) {
  await navigate(page, view);
  const action = page.locator(view === "tasks" ? "#task-activities" : "#open-device-activities");
  if (view === "devices" || !await page.locator("#device-activities").isVisible()) await action.click();
  await chooseActivityKind(page, "transfer");
  await page.locator("#activity-query").fill(query);
  // Rows remain in place but inert until the new search result has committed.
  await page.locator("#activity-list:not([inert])").waitFor({state: "attached"});
}

async function prepareRelay(page, filename) {
  await openTransfer(page, "file-a");
  await chooseFiles(page);
  await browseTmp(page, true);
  const file = page.locator("[data-file-select-source]").filter({hasText: filename});
  if (await file.getAttribute("aria-pressed") !== "true") await file.click();
  await page.locator("#files-send-selected").click();
  const changeTarget = page.locator("#files-change-target");
  if (await changeTarget.isVisible()) await changeTarget.click();
  const search = page.locator("#files-target-search");
  await search.fill("file-b");
  await page.locator('[data-file-relay-target="file-b"]').click();
  await page.locator('[data-file-relay-directory="/incoming"]').click();
  await page.locator("#files-relay-destination").filter({hasText: "file-b:/incoming/" + filename}).waitFor();
  return page.locator("#files-relay-send");
}

async function checkLiveRelay(page, base) {
  const payload = Buffer.alloc(192 * 1024, 193);
  const name = "relay-package.bin";
  const digest = createHash("sha256").update(payload).digest("hex");
  await fs.writeFile(path.join(base, "file-device", "tmp", name), payload);
  let accept, fail;
  const accepted = new Promise((resolve, reject) => { accept = resolve; fail = reject; });
  const initialPosts = [];
  let duplicateOperation;
  const loseRelayReply = async route => {
    if (route.request().method() !== "POST" || route.request().postDataJSON().direction !== "relay") return route.continue();
    try {
      const body = route.request().postDataJSON();
      initialPosts.push(body);
      const response = await (await route.fetch()).json();
      if (!response.ok) {
        await route.fulfill({json: response});
        accept(response);
        return;
      }
      const repeated = await (await route.fetch()).json();
      duplicateOperation = repeated.result?.operation_id;
      await route.abort("failed");
      accept(response);
    } catch (error) { fail(error); }
  };
  const transfersUrl = "**/ui/api/files/transfers";
  await page.route(transfersUrl, loseRelayReply);
  const gates = path.join(base, "relay-gates");
  const phases = [["reading", /读取/], ["sending", /发送/], ["verifying", /校验/]];
  let id, requestId;
  try {
    const submit = await prepareRelay(page, name);
    assert.equal(await page.locator("#files-dialog select").count(), 0);
    assert.match(await page.locator("#files-target-path").inputValue(), /^\/incoming\/?$/);
    await submit.click();
    const response = await accepted;
    assert.equal(response.ok, true, response.error?.message);
    id = response.result.operation_id;
    requestId = initialPosts[0].request_id;
    assert.ok(id);
    assert.equal(duplicateOperation, id, "The same relay intent must retain its receipt");
    const body = initialPosts[0];
    assert.deepEqual([body.source_target, body.source_remote_path, body.target, body.remote_path],
      ["file-a", "/tmp/" + name, "file-b", "/incoming/" + name]);
    await page.locator("#files-pending").waitFor({state:"hidden"});
    for (const [phase, label] of phases) {
      const detail = page.locator("#files-active-receipt-detail");
      await detail.filter({hasText: label}).waitFor();
      await page.locator("#files-relay-progress").waitFor();
      const value = await page.evaluate(oid => window.rmgDashboard.api("files/transfers/" + oid), id);
      assert.equal(value.progress.phase, phase);
      await fs.writeFile(path.join(gates, phase), "");
    }
    const result = receipt(page, id);
    await result.getByText("已发送到 file-b", {exact: true}).waitFor();
    await result.getByText(name, {exact: true}).waitFor();
    await result.getByText("/incoming", {exact: true}).waitFor();
    assert.match(await result.innerText(), /来自 file-a/);
    assert.ok(!(await result.innerText()).includes("/tmp/" + name), "The success summary should hide the full source path");
    const panel = page.locator("#files-dialog");
    assert.ok((await panel.boundingBox()).height < 400, "The completed relay must fit its content");
    const desktop = page.viewportSize();
    await page.setViewportSize({width: 320, height: 620});
    const narrow = await panel.boundingBox();
    assert.ok(narrow.x >= 0 && narrow.x + narrow.width <= 320 && narrow.y + narrow.height <= 620);
    assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
    assert.equal(await result.locator("details, summary, select").count(), 0);
    const detailsButton = result.getByRole("button", {name: "查看传输详情", exact: true});
    await detailsButton.click();
    const heading = panel.getByRole("heading", {name: "传输详情", exact: true});
    const details = result.locator("#files-receipt-technical");
    await heading.and(page.locator(":focus")).waitFor();
    assert.equal(await result.getByText(name, {exact: true}).isVisible(), false);
    assert.match(await details.innerText(), /file-a:\/tmp\//);
    assert.match(await details.innerText(), /file-b:\/incoming\//);
    assert.equal(await details.locator("#files-receipt-checksum").innerText(), digest);
    assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
    await details.getByRole("button", {name: "返回结果", exact: true}).click();
    await detailsButton.and(page.locator(":focus")).waitFor();
    await details.waitFor({state: "hidden"});
    await result.getByRole("button", {name: "继续传文件", exact: true}).click();
    const nextFile = page.locator("[data-file-select-source]").filter({hasText: name});
    assert.equal(await nextFile.getAttribute("aria-pressed"), "false");
    assert.ok(await nextFile.evaluate(button => document.activeElement === button));
    await page.setViewportSize(desktop);
    assert.equal(createHash("sha256").update(await fs.readFile(path.join(base, "other-file-device", "incoming", name))).digest("hex"), digest);
    assert.equal(initialPosts.length, 1, "Recovering an accepted request must not submit another relay");
  } finally {
    await page.unroute(transfersUrl, loseRelayReply);
    for (const [phase] of phases) await fs.writeFile(path.join(gates, phase), "");
  }

  await closeTransfer(page);
  for (const target of ["file-a", "file-b"]) {
    await selectDevice(page, target);
    await showActivity(page, "devices", name);
    assert.equal(JSON.parse(await page.locator("#activity-target").inputValue())[0], target);
    const row = page.locator('#activity-list [data-activity-id="' + id + '"]');
    await row.waitFor();
    assert.match(await row.innerText(), /file-a[\s\S]*file-b/);
    await recordButton(page, id).click();
    const recorded = receipt(page, id);
    await recorded.getByText("已发送到 file-b", {exact: true}).waitFor();
    assert.ok((await page.locator("#files-dialog").boundingBox()).height < 400);
    assert.equal(await recorded.getByRole("button", {name: "继续传文件"}).count(), 0);
    assert.equal(await page.locator("#files-workspace").isVisible(), false);
    await recorded.getByRole("button", {name: "查看传输详情", exact: true}).click();
    await recorded.locator("#files-receipt-destination").waitFor();
    await page.keyboard.press("Escape");
    await recorded.waitFor({state: "hidden"});
    await recordButton(page, id).and(page.locator(":focus")).waitFor();
    await page.locator("#close-device-activities").click();
  }
  await showActivity(page, "tasks", requestId);
  await recordButton(page, id).waitFor();
  assert.equal(await page.locator("#activity-list [data-activity-id]").count(), 1,
    "Both SFTP legs must be represented by one console record");
}

async function checkRelayConflict(page, base) {
  const name = "relay-collision.bin", from = "relay source", original = "keep me";
  const destination = path.join(base, "other-file-device", "incoming");
  await fs.writeFile(path.join(base, "file-device", "tmp", name), from);
  await fs.writeFile(path.join(destination, name), original);
  const submit = await prepareRelay(page, name);
  const accepted = page.waitForResponse(response => response.request().method() === "POST" &&
    response.url().endsWith("/ui/api/files/transfers") && response.request().postDataJSON().direction === "relay");
  await submit.click();
  const {result: transfer} = await (await accepted).json();
  assert.ok(transfer.operation_id);
  const keep = page.locator("#files-relay-keep");
  await keep.waitFor();
  assert.equal(await fs.readFile(path.join(destination, name), "utf8"), original);
  await keep.click();
  await receipt(page, transfer.operation_id).getByText("已发送到 file-b", {exact: true}).waitFor();
  const record = await page.evaluate(id => window.rmgDashboard.api("files/transfers/" + id), transfer.operation_id);
  const renamed = path.posix.basename(record.remote_path);
  assert.notEqual(renamed, name);
  await receipt(page, transfer.operation_id).getByText(renamed, {exact: true}).waitFor();
  assert.equal(path.posix.dirname(record.remote_path), "/incoming");
  assert.equal(await fs.readFile(path.join(destination, name), "utf8"), original);
  assert.equal(await fs.readFile(path.join(destination, renamed), "utf8"), from);
  await closeTransfer(page);
  const unchanged = "relay-already-present.bin";
  await fs.writeFile(path.join(base, "file-device", "tmp", unchanged), from);
  await fs.writeFile(path.join(destination, unchanged), from);
  await (await prepareRelay(page, unchanged)).click();
  await page.getByText("file-b 已有相同文件", {exact: true}).waitFor();
  await closeTransfer(page);
}

async function checkLostReceipts(page, base) {
  const starts = [], queries = [];
  let signalAccepted, dropOriginal;
  const originalAccepted = new Promise(resolve => { signalAccepted = resolve; });
  const holdOriginal = new Promise(resolve => { dropOriginal = resolve; });
  await page.route("**/ui/api/files/transfers", async route => {
    if (route.request().method() !== "POST") return route.continue();
    const body = route.request().postDataJSON();
    const accepted = await (await route.fetch()).json();
    starts.push({body, operation: accepted.result?.operation_id});
    if (body.remote_path === "/tmp/original.bin") {
      signalAccepted();
      await holdOriginal;
    }
    await route.abort("failed");
  });
  page.on("request", req => {
    const url = new URL(req.url());
    if (url.pathname.startsWith("/ui/api/files/requests/")) queries.push(url.pathname.split("/").pop());
  });
  const opener = await openTransfer(page, "file-a");
  await chooseUpload(page);
  const input = page.locator("#files-input");
  for (const name of ["original.bin", "next.bin"]) {
    const submitted = page.waitForRequest(req => req.method() === "POST" && req.url().endsWith("/ui/api/files/transfers"));
    await input.setInputFiles(file(name));
    await page.locator("#files-upload").click();
    await submitted;
    if (name === "original.bin") {
      // The real manager has started the transfer, but the browser has yet to receive its response.
      try {
        await originalAccepted;
        await closeTransfer(page);
        await opener.and(page.locator(":focus")).waitFor();
      } finally { dropOriginal(); }
      await openTransfer(page, "file-b");
      assert.equal(await page.locator("#files-pending").isVisible(), false);
      assert.equal(await receipt(page, starts[0].operation).isVisible(), false);
      await closeTransfer(page);
      await openTransfer(page, "file-a");
      await chooseUpload(page);
    }
    await page.waitForFunction(() => !document.querySelector("#files-active-receipt").hidden);
    const {body, operation} = starts.at(-1);
    assert.ok(operation);
    assert.deepEqual([body.target, body.remote_path, body.overwrite], ["file-a", "/tmp/" + name, false]);
    if (name === "next.bin") {
      // Reconciliation of the original request cannot remove a newer draft.
      await input.setInputFiles(file(name, "a new draft"));
    }
    await page.locator("#files-pending").waitFor({state: "hidden"});
    await receipt(page, operation).getByText("传输完成", {exact: true}).waitFor();
    assert.ok(queries.includes(body.request_id));
    assert.equal(await fs.readFile(path.join(base, "file-device", "tmp", name), "utf8"), name);
    if (name === "next.bin") {
      assert.ok(await page.locator("#files-upload").isEnabled());
      assert.match(await page.locator("#files-selected").textContent(), /next\.bin/);
    }
  }
  assert.equal(starts.length, 2);
  assert.notEqual(starts[0].operation, starts[1].operation);
  await page.locator("#files-clear").click();
  await closeTransfer(page);

  const original = starts[0];
  for (const view of ["devices", "tasks"]) {
    await showActivity(page, view, view === "devices" ? "original.bin" : original.body.request_id);
    const link = recordButton(page, original.operation);
    await link.click();
    await receipt(page, original.operation).waitFor();
    assert.equal(await page.locator('[data-page="' + view + '"]').isVisible(), true);
    assert.match(await page.locator("#files-device-name").innerText(), /file-a/);
    assert.match(await page.locator("#files-active-receipt-path").innerText(), /\/tmp\/original\.bin/);
    assert.equal(await page.locator("#files-workspace").isVisible(), false, "Record mode should not expose another transfer form");
    await closeTransfer(page);
    await link.and(page.locator(":focus")).waitFor();
    if (view === "devices") await page.locator("#close-device-activities").click();
  }
  await checkDispatchTransition(page, original);
  assert.equal(starts.length, 2, "Opening and observing records cannot resubmit uploads");
}

async function checkDispatchTransition(page, original) {
  const requestId = original.body.request_id, operationId = original.operation;
  const pendingId = "console-file-request-" + createHash("sha256").update(requestId).digest("hex");
  await page.route("**/ui/api/activities?**", async route => {
    if (new URL(route.request().url()).searchParams.get("query") !== requestId) return route.continue();
    const response = await route.fetch(), body = await response.json();
    const item = body.result.items.find(record => record.id === operationId);
    Object.assign(item, {id: pendingId, record_kind: "console_file_request", state: "pending", status_group: "active"});
    await route.fulfill({response, json: body});
  });
  let stale = true;
  await page.route("**/ui/api/files/requests/" + requestId, async route => {
    const response = await route.fetch(), body = await response.json();
    if (stale) Object.assign(body.result, {id: pendingId, state: "pending", operation_id: null});
    await route.fulfill({response, json: body});
  });
  await showActivity(page, "tasks", requestId);
  await recordButton(page, pendingId).click();
  await receipt(page, pendingId).waitFor();
  stale = false;
  await receipt(page, operationId).getByText("传输完成", {exact: true}).waitFor();
  await closeTransfer(page);
}

async function checkSmallViewport(page) {
  await page.setViewportSize({width: 320, height: 680});
  const opener = await openTransfer(page, "file-b");
  const dialog = page.locator("#files-dialog");
  await chooseUpload(page);
  for (const control of [dialog, page.locator("#files-close"), page.locator("#files-destination")]) {
    const box = await control.boundingBox();
    assert.ok(box && box.x >= 0 && box.x + box.width <= 321, "The transfer drawer and controls fit a 320 px screen");
  }
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await page.keyboard.press("Escape");
  await dialog.waitFor({state: "hidden"});
  await opener.and(page.locator(":focus")).waitFor();
  const submit = await prepareRelay(page, "relay-package.bin");
  assert.ok(await submit.isVisible());
  for (const control of [submit, page.locator("#files-close"), page.locator("#files-target-crumbs")]) {
    const box = await control.boundingBox();
    assert.ok(box && box.x >= 0 && box.x + box.width <= 321, "Relay controls fit a 320 px screen");
  }
  assert.equal(await dialog.locator("select").count(), 0);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await closeTransfer(page);
}

async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert.ok(["127.0.0.1", "localhost", "[::1]"].includes(url.hostname));
  const browser = await chromium.launch({executablePath: process.env.RMG_CHROME_PATH});
  let failure;
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 900}});
    page.setDefaultTimeout(15000);
    await page.context().route("**/*", route => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
    await page.goto(url.toString());
    await page.waitForFunction(() => window.rmgDashboard?.hasToken());
    const admin = await page.evaluate(() => window.rmgDashboard.api("admin"));
    assert.equal(path.resolve(admin.paths.home), path.resolve(process.env.RMG_SMOKE_HOME));
    failure = observeFailure(page, "file-intents");
    assert.equal(await page.locator('[data-view="files"]').count(), 0);
    const base = path.dirname(admin.paths.home);
    await checkEmptyRecords(page);
    await checkMonitorDraft(page);
    await checkBackdropDismissal(page);
    await checkDraftAndDeviceIsolation(page, base);
    await checkCollision(page, base);
    await checkDrop(page,base);
    await checkDownload(page);
    await checkLiveRelay(page, base);
    await checkRelayConflict(page, base);
    await checkLostReceipts(page, base);
    await checkSmallViewport(page);
    const legacy = new URL(url);
    legacy.searchParams.set("view", "files");
    await page.goto(legacy.href);
    await page.locator('[data-page="tasks"]').waitFor();
    await page.locator("#device-activities").waitFor();
    assert.equal(await page.locator("#activity-kind").inputValue(), "transfer");
    console.log("Chromium passed: empty history, monitor draft recovery, single-device export review, backdrop dismissal, upload and download, two-loopback relay phases, conflict, lost-receipt recovery, one record on both devices, 320px layout");
  } catch (error) {
    await failure?.();
    throw error;
  } finally { await browser.close(); }
}
main().catch(error => {
  console.error(String(error.stack || error).replace(/https?:\/\/[^\s)"']+/g, "[local URL]"));
  process.exitCode = 1;
});
