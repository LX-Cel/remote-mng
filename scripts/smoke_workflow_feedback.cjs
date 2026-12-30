"use strict";

const assert = require("node:assert/strict");
const {randomUUID} = require("node:crypto");
const fs = require("node:fs/promises");
const path = require("node:path");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");

let browser, captureFailure, stage = "启动";

async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert(["localhost", "127.0.0.1", "[::1]"].includes(url.hostname));
  browser = await chromium.launch({headless:true, ...(process.env.RMG_CHROME_PATH ? {executablePath:process.env.RMG_CHROME_PATH} : {})});
  const page = await browser.newPage();
  page.setDefaultTimeout(12000);
  await page.route("**/*", route => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
  await page.goto(url.href);
  captureFailure = observeFailure(page, "workflow-feedback");
  const errors = [];
  page.on("pageerror", e => errors.push(e.name));
  const panel = page.locator("#workflow-space");
  const button = name => panel.getByRole("button", {name, exact:true});
  const tab = name => panel.getByRole("tab", {name, exact:true}).or(button(name));
  const stepButton = id => panel.locator('[data-wf-select-step="' + id + '"]');
  const directory = panel.locator(".wf-directory");
  const runStatus = label => panel.locator(".wf-run > p").filter({hasText:label});
  const call = (action, body) => page.evaluate(({action, body}) =>
    window.rmgDashboard.api("workflows/" + action, "POST", body), {action, body});

  async function openFlow(id) {
    await page.goto(url.href);
    await page.locator('[data-view="operations"]').click();
    await panel.locator('[data-wf-use="' + id + '"]').click();
    await directory.evaluate(node => {window.workflowFixtureDirectory = node;});
  }
  async function sameWorkArea(id) {
    assert(await directory.evaluate(node => node === window.workflowFixtureDirectory),
      "Workflow actions must keep the mounted directory");
    assert(await page.locator('[data-page="operations"]').isVisible());
    assert.equal(await panel.locator('[data-wf-use="' + id + '"]').count(), 1);
  }
  async function launch(id) {
    await openFlow(id);
    await button("核对运行").click();
    await sameWorkArea(id);
    await button("确认并运行").click();
    await sameWorkArea(id);
  }
  async function save(name, roles, steps, bindings, version=2) {
    const definition = {format:"remote-mng.workflow", version, name, roles, steps, requires:[], description:""};
    const saved = await call("save", {definition, request_id:randomUUID()});
    return call("bind", {id:saved.id, revision:saved.revision, bindings});
  }
  const latest = async id => {
    const {runs} = await call("runs", {id});
    return call("status", {run_id:runs[0].id});
  };
  const received = process.env.RMG_WORKFLOW_RECEIVED;
  const counts = async () => JSON.parse(await fs.readFile(process.env.RMG_WORKFLOW_LEDGER, "utf8"));
  const step = (id, kind, role, needs, other) => ({id, kind, role, label:id, needs, when:"success", ...other});
  const deploy = await save("双机恢复", [
    {key:"dev", kind:"device", label:"开发机"}, {key:"lab", kind:"device", label:"测试机"},
  ], [
    step("build", "remote", "dev", [], {label:"编译安装包", action:"build-ctp", produces:"/opt/ctp.tgz"}),
    step("send", "transfer", "lab", ["build"], {label:"传包到测试机", from_role:"dev", source:"{{steps.build.output}}", destination_dir:"/drop"}),
    step("unpack", "remote", "lab", ["send"], {label:"解压安装包", action:"unpack-ctp"}),
    step("load", "remote", "lab", ["unpack"], {label:"启动 CTP", action:"load-ctp"}),
  ], {dev:"compiler", lab:"receiver"});
  stage = "传输同名冲突，核对目标内容及停步位置";
  await launch(deploy.id);
  const conflict = panel.locator('[data-wf-conflict="send"]');
  await conflict.waitFor();
  const choices = [button("保留现有文件并停止"), button("仅覆盖这一次并继续")];
  const treatments = [];
  for (const choice of choices) {
    assert(await choice.isVisible() && await choice.isEnabled());
    treatments.push(await choice.evaluate(element => {
      const css = getComputedStyle(element);
      return [css.color, css.backgroundColor, css.borderColor, css.fontWeight, css.minHeight];
    }));
  }
  assert.deepEqual(treatments[0], treatments[1], "Both conflict decisions should have equal visual emphasis");
  const message = await conflict.innerText();
  for (const text of ["compiler", "/opt/ctp.tgz", "receiver", "/drop/ctp.tgz"]) assert(message.includes(text), message);
  assert.equal(await button("确认并继续").count(), 0);
  if (process.env.RMG_WORKFLOW_SCREENSHOTS) {
    await fs.mkdir(process.env.RMG_WORKFLOW_SCREENSHOTS,{recursive:true});
    await panel.screenshot({path:path.join(process.env.RMG_WORKFLOW_SCREENSHOTS,"transfer-conflict.png")});
  }
  const pair = conflict.locator(".wf-file-pair > div");
  const rectangles = () => pair.evaluateAll(files => files.map(file => file.getBoundingClientRect().toJSON()));
  assert.equal(await pair.count(), 2);
  const [source, target] = await rectangles();
  assert.equal(source.top, target.top);
  assert(source.right <= target.left, "Desktop should place the files side by side");
  const desktop = page.viewportSize();
  await page.setViewportSize({width:390, height:844});
  const [mobileSource, mobileTarget] = await rectangles();
  assert.equal(mobileSource.left, mobileTarget.left);
  assert(mobileSource.bottom <= mobileTarget.top, "Narrow screens should place the receiving file below the sending file");
  assert(await panel.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
  if (process.env.RMG_WORKFLOW_SCREENSHOTS) {
    await conflict.screenshot({path:path.join(process.env.RMG_WORKFLOW_SCREENSHOTS,"transfer-conflict-narrow.png")});
  }
  await page.setViewportSize(desktop);
  assert.equal(await fs.readFile(received,"utf8"), "previous package");
  const original = await latest(deploy.id);
  const pending=original.steps[1];
  assert.equal(original.state,"waiting");
  assert.equal(pending.state,"waiting");
  assert.deepEqual(await counts(), [["compiler", "build-ctp"]]);

  stage = "从待处理事项定位原运行里的同名文件步骤";
  const statusPath = "**/ui/api/workflows/status";
  await page.route(statusPath, async route => {
    const response = await route.fetch();
    const data = await response.json();
    // The earlier step could become a candidate between reading the list and opening the run.
    if (data.result?.id === original.id) data.result.steps[0].state = "waiting";
    await route.fulfill({response, json:data});
  });
  const pendingViewport = {width:390, height:844};
  await page.setViewportSize(pendingViewport);
  try {
    await page.locator("#workspace-pending-toggle").click();
    const pendingCard = page.locator("#attention .pending-row").filter({hasText:"双机恢复"});
    await pendingCard.getByRole("button", {name:"处理同名文件"}).click();
    await conflict.waitFor();
    assert.equal(await stepButton("send").getAttribute("aria-pressed"), "true");
    assert(await panel.locator(".wf-run-inspector").evaluate(node => document.activeElement === node),
      "Opening a pending step on narrow screens should focus its inspector");
    const topbar = await page.locator(".workspace > .topbar").boundingBox();
    for (const choice of choices) {
      const bounds = await choice.boundingBox();
      assert(bounds.y >= topbar.y + topbar.height && bounds.y + bounds.height <= pendingViewport.height,
        "Both conflict decisions should be in view");
    }
  } finally {
    await page.unroute(statusPath);
    await page.setViewportSize(desktop);
  }

  stage = "重开原记录，覆盖一次，丢回执后查回原运行";
  await openFlow(deploy.id);
  await tab("运行记录").click();
  const waitingHistory=panel.locator('[data-wf-history-record="'+original.id+'"]');
  await waitingHistory.getByText(/等待选择是否覆盖.*receiver.*\/drop\/ctp.tgz/).waitFor();
  await waitingHistory.getByRole("button",{name:"处理同名文件"}).click();
  await conflict.waitFor();
  let decisions=0;
  await page.route("**/ui/api/workflows/resolve-conflict", async route=>{
    decisions++;
    assert.deepEqual(route.request().postDataJSON(),{run_id:original.id,step_id:"send",expected_request_id:pending.resource.request_id,
      conflict_id:pending.conflict.id,decision:"overwrite"});
    assert((await route.fetch()).ok());
    await route.abort("failed");
  });
  await button("仅覆盖这一次并继续").click();
  const unpack = panel.locator('[data-wf-diagnostic="unpack"]');
  await unpack.waitFor();
  assert.equal(await panel.locator("[data-wf-decision]").count(), 0);
  await stepButton("send").click();
  await panel.getByText(/已按本次选择覆盖接收端文件。/).waitFor();
  assert.equal(decisions,1);
  await page.unroute("**/ui/api/workflows/resolve-conflict");
  assert.equal(await fs.readFile(received,"utf8"),"build-1");
  await stepButton("unpack").click();
  assert((await unpack.innerText()).includes("archive header is invalid"));
  if (process.env.RMG_WORKFLOW_SCREENSHOTS) {
    await fs.mkdir(process.env.RMG_WORKFLOW_SCREENSHOTS,{recursive:true});
    await panel.screenshot({path:path.join(process.env.RMG_WORKFLOW_SCREENSHOTS,"unpack-failed.png")});
  }
  assert((await latest(deploy.id)).steps[3].state === "skipped");
  assert.deepEqual(await counts(), [["compiler","build-ctp"], ["receiver","publish /drop/ctp.tgz"], ["receiver","unpack-ctp"]]);

  stage = "从失败处编辑命令，新修订不能套用旧重试";
  await panel.locator('[data-wf-edit-step="unpack"]').click();
  await sameWorkArea(deploy.id);
  await panel.getByRole("textbox", {name:"命令", exact:true}).fill("unpack-fixed");
  await button("保存工作流").click();
  await button("核对运行").waitFor();
  await tab("运行记录").click();
  await button("查看").click();
  await panel.locator("[data-wf-restart]").waitFor();
  assert.equal(await panel.locator("[data-wf-retry]").count(), 0);
  const past = await call("status", {run_id:original.id});
  assert(past.revision_changed && !past.retryable_step);
  assert.equal(past.definition.steps[2].action, "unpack-ctp");
  await panel.locator("[data-wf-restart]").click();
  await button("确认并运行").waitFor();
  assert((await panel.locator(".wf-run-preview").innerText()).includes("unpack-fixed"));
  assert.equal((await call("runs", {id:deploy.id})).total, 1);
  await button("确认并运行").click();
  await conflict.waitFor();
  await button("仅覆盖这一次并继续").click();
  await runStatus("已完成").waitFor();
  assert.equal((await latest(deploy.id)).state, "succeeded");

  stage = "目标已写入但 SFTP 回执丢失，只核对原请求";
  await fs.writeFile(process.env.RMG_WORKFLOW_DROP_ACK, "drop once");
  await launch(deploy.id);
  await conflict.waitFor();
  await button("仅覆盖这一次并继续").click();
  await panel.locator('[data-wf-inspect="send"]').waitFor();
  const uncertain = await latest(deploy.id);
  assert.equal(uncertain.state, "unknown");
  assert.equal(await panel.locator("[data-wf-retry]").count(), 0);
  await panel.locator('[data-wf-inspect="send"]').click();
  await page.getByText("已核对原请求，工作流的最终结果仍待核实。",{exact:true}).waitFor();
  await button("查看上传记录").click();
  await panel.locator('[data-wf-diagnostic="send"]').getByRole("button",{name:"传输编号与校验记录",exact:true}).waitFor();
  const found = await call("request-get", {id:deploy.id, request_id:uncertain.request_id});
  assert.equal(found.id, uncertain.id);
  assert(/^build-/.test(await fs.readFile(received,"utf8")));
  const commands = await counts();
  assert.equal(commands.filter(([,c]) => c === "build-ctp").length, 3);
  assert.equal(commands.filter(([,c]) => c === "publish /drop/ctp.tgz").length, 3);
  assert.equal(commands.filter(([,c]) => c === "load-ctp").length, 1);

  stage = "保留现有文件，停止当前运行，后续命令没有派发";
  const retained=await fs.readFile(received);
  await launch(deploy.id);
  await conflict.waitFor();
  await button("保留现有文件并停止").click();
  await runStatus("已停止").waitFor();
  assert.equal(await panel.locator("[data-wf-decision]").count(), 0);
  assert.equal(await stepButton("send").getAttribute("aria-pressed"), "true");
  await panel.getByText("已保留接收端现有文件，本次运行已停止。",{exact:true}).waitFor();
  assert.equal((await latest(deploy.id)).state,"stopped");
  assert.deepEqual(await fs.readFile(received),retained);
  assert.deepEqual(await counts(),[...commands,["compiler","build-ctp"]]);

  const project = path.join(process.env.RMG_SMOKE_HOME, "compile-project");
  await fs.mkdir(project);
  stage = "旧版上传在原目标又被改动时重新询问，仍覆盖以运行时保留的源文件";
  const legacySource = path.join(project, "from-build.tgz");
  await fs.writeFile(legacySource,"original source snapshot");
  const legacy = await save("旧版传包", [
    {key:"p",kind:"workspace",label:"编译项目"}, {key:"lab",kind:"device",label:"测试机"},
  ], [step("send","transfer","lab",[],{workspace:"p",source:"from-build.tgz",destination:"/drop/ctp.tgz"})],
    {p:project,lab:"receiver"},1);
  await openFlow(legacy.id);
  await button("核对运行").click();
  await button("确认并运行").click();
  await conflict.waitFor();
  const previous=(await latest(legacy.id)).steps[0].conflict;
  assert.equal(previous.destination_path,"/drop/ctp.tgz");
  await fs.writeFile(legacySource,"changed on sender");
  await fs.writeFile(received,"changed on receiver");
  await button("仅覆盖这一次并继续").click();
  await conflict.getByText("接收端文件已变化，请重新核对。",{exact:true}).waitFor();
  const changed=(await latest(legacy.id)).steps[0].conflict;
  assert.notEqual(changed.id,previous.id);
  assert.notEqual(changed.destination_sha256,previous.destination_sha256);
  assert.equal(changed.source_sha256,previous.source_sha256);
  assert.equal(await fs.readFile(received,"utf8"),"changed on receiver");
  await button("仅覆盖这一次并继续").click();
  await runStatus("已完成").waitFor();
  assert.equal(await fs.readFile(received,"utf8"),"original source snapshot");
  assert.equal((await counts()).filter(([,c])=>c==="publish /drop/ctp.tgz").length,4);

  stage = "长编译错误不打开详情即可定位，并能跨页搜索原日志";
  await fs.writeFile(path.join(project, "compile.cjs"), [
    "const err='fatal: sdk.ready missing\\n';",
    "const pad=65533-Buffer.byteLength(err);",
    "process.stderr.write(err + 'warn\\n'.repeat(Math.floor(pad/5)) + ' '.repeat(pad%5) + '包校验 retained-diagnostic-in-middle\\n' + 'more\\n'.repeat(16000) + 'final-build-line\\n');",
    "process.exitCode=23;",
  ].join("\n"));
  const build = await save("长编译日志", [{key:"p", kind:"workspace", label:"构建项目"}], [
    step("compile", "local", "p", [], {action:"echo start\nnode compile.cjs", command_mode:"checked"}),
    step("after", "local", "p", ["compile"], {action:"echo later"}),
  ], {p:project});
  await launch(build.id);
  const diagnostic = panel.locator('[data-wf-diagnostic="compile"]');
  await diagnostic.waitFor();
  const visible = await diagnostic.innerText();
  for (const value of ["sdk.ready missing", "node compile.cjs", "23", project]) assert(visible.includes(value), visible);
  const toggleLog=panel.locator('[data-wf-log="compile"]');
  await toggleLog.scrollIntoViewIfNeeded();
  const beforeLog = await panel.locator(".wf-run").boundingBox();
  await toggleLog.click();
  await sameWorkArea(build.id);
  assert.deepEqual(await panel.locator(".wf-run").boundingBox(),beforeLog);
  const streams = panel.getByRole("group", {name:"日志来源", exact:true});
  stage = "运行步骤只显示一组序号，日志选项在桌面和窄屏都保持横排";
  const desktopSize = page.viewportSize();
  for (const size of [desktopSize, {width:320,height:780}]) {
    await page.setViewportSize(size);
    const numbers = await panel.locator(".wf-run-steps").evaluate(list => ({
      marker: getComputedStyle(list).listStyleType,
      numbers: [...list.querySelectorAll(".wf-step-number")].map(number => number.textContent),
    }));
    assert.deepEqual(numbers, {marker:"none", numbers:["1","2"]});
    const choices = await streams.locator("label").evaluateAll(items => items.map(label => {
      const radio = label.querySelector("input");
      const range = new Range();
      range.selectNodeContents(label.querySelector("span"));
      return {size:radio.getBoundingClientRect().width, lines:range.getClientRects().length};
    }));
    assert.equal(choices.length, 2);
    assert(choices.every(choice => choice.size >= 12 && choice.size <= 18 && choice.lines === 1),
      JSON.stringify(choices));
  }
  await page.setViewportSize(desktopSize);
  stage = "原日志分页、搜索和返回";
  await streams.getByRole("radio", {name:"错误输出", exact:true}).check();
  await panel.locator("[data-wf-log-first]").click();
  await panel.locator("[data-wf-log-output]").filter({hasText:"sdk.ready missing"}).waitFor();
  await panel.locator("[data-wf-log-last]").click();
  await panel.locator("[data-wf-log-output]").filter({hasText:"final-build-line"}).waitFor();
  const query = panel.locator("[data-wf-log-query]");
  await query.fill("包校验 retained-diagnostic-in-middle"); await query.press("Enter");
  await panel.locator("[data-wf-log-output] mark").filter({hasText:"包校验 retained-diagnostic-in-middle"}).waitFor();
  const logDialog=panel.getByRole("dialog",{name:"原日志",exact:true});
  assert.equal(await toggleLog.getAttribute("aria-haspopup"),"dialog");
  await page.keyboard.press("Escape");
  await streams.waitFor({state:"hidden"});
  assert(await toggleLog.evaluate(control=>control===document.activeElement));
  await toggleLog.click();
  await streams.waitFor();
  await logDialog.getByRole("button",{name:"返回",exact:true}).click();
  assert(await toggleLog.evaluate(control=>control===document.activeElement));
  await diagnostic.waitFor();
  await sameWorkArea(build.id);

  stage = "第一步工作目录填错，在本次运行里直接修正";
  const typo = await save("目录检查", [{key:"p", kind:"workspace", label:"开发项目"}], [
    step("here", "local", "p", [], {action:"echo here", cwd:"misspelled-dir"}),
  ], {p:project});
  await openFlow(typo.id);
  await button("核对运行").click();
  await button("调整本次配置").click();
  const pathDialog = page.getByRole("dialog");
  const badCwd = pathDialog.getByRole("textbox", {name:"工作目录", exact:true});
  await badCwd.waitFor();
  assert.equal(await badCwd.inputValue(), "misspelled-dir");
  assert(await badCwd.evaluate(node=>node===document.activeElement));
  assert.equal((await call("runs",{id:typo.id})).total,0);
  await badCwd.fill(".");
  await pathDialog.getByRole("button", {name:"使用此路径"}).click();
  await button("核对运行").click();
  await button("确认并运行").waitFor();
  assert.equal((await call("get",{id:typo.id})).definition.steps[0].cwd,"misspelled-dir");
  assert.equal((await call("runs",{id:typo.id})).total,0);
  await button("取消运行").click();
  await button("编辑这一步").click();
  await button("更多命令设置").click();
  const commandSettings=panel.getByRole("dialog",{name:"更多命令设置",exact:true});
  assert.equal(await commandSettings.locator('[data-wf-field="cwd"]').inputValue(),"misspelled-dir");
  await commandSettings.getByRole("button",{name:"返回",exact:true}).click();

  stage = "从已完成的工作流打开原终端，保留原始屏幕并铺满查看区域";
  await page.setViewportSize({width:1728, height:1040});
  const sessionRecord = id => page.evaluate(id =>
    window.rmgDashboard.api("sessions/" + encodeURIComponent(id)), id);
  async function openStepSession(step, id) {
    await stepButton(step).click();
    await button("打开此终端").click();
    await page.locator('[data-page="sessions"]').waitFor();
    await page.waitForFunction(id =>
      document.querySelector('#session-list [aria-pressed="true"]')?.dataset.sessionId === id, id);
  }
  let writerRequests = 0;
  page.on("request", request => {
    if (request.method() === "POST" && /\/sessions\/[^/]+\/(claim|resize)$/.test(new URL(request.url()).pathname)) writerRequests++;
  });
  const foreground = await save("工作流终端", [{key:"lab", kind:"device", label:"测试机"}], [
    step("screen", "session", "lab", [], {action:"show-workflow-screen", expect:"WORKFLOW SCREEN", timeout:5}),
  ], {lab:"receiver"});
  await launch(foreground.id);
  await runStatus("已完成").waitFor();
  const completed = await latest(foreground.id);
  assert.equal(completed.state, "succeeded");
  const originalSession = completed.steps[0].resource.session_id;
  assert.ok(originalSession);
  await openStepSession("screen", originalSession);
  const terminal = page.locator("#session-terminal");
  const rows = terminal.locator(".xterm-rows > div");
  const layoutIssues = [];
  await terminal.getByText("WORKFLOW SCREEN 80x24", {exact:false}).waitFor();
  assert.equal(await terminal.getAttribute("data-grid"), "fixed");
  assert.equal(await rows.count(), 24);
  const size = await terminal.evaluate(host => {
    const parent = host.parentElement;
    const style = getComputedStyle(parent);
    return {width:host.getBoundingClientRect().width,
      available:parent.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight),
      height:host.getBoundingClientRect().height, expectedHeight:Math.min(660, Math.max(220, innerHeight * 0.56))};
  });
  assert(size.width >= size.available - 2 && size.height >= size.expectedHeight - 2,
    "The terminal surface must use its panel's available width and height: " + JSON.stringify(size));
  await rows.last().filter({hasText:"#"}).waitFor();
  assert.equal((await rows.last().textContent()).indexOf("#"), 79, "Fixed renderer must retain the last native cell");
  const keyboard = terminal.locator(".xterm-helper-textarea");
  await keyboard.focus();
  await terminal.locator(".xterm-cursor").waitFor();
  async function checkNativeCanvas(expectWidthLimit = false) {
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
    const canvas = await terminal.evaluate(host => {
      const style = getComputedStyle(host), box = host.getBoundingClientRect();
      const grid = host.querySelector(".xterm-screen").getBoundingClientRect();
      const cursor = host.querySelector(".xterm-cursor").getBoundingClientRect();
      const last = host.querySelector(".xterm-rows > div:last-child");
      const range = document.createRange();
      range.selectNodeContents(last);
      const mark = range.getBoundingClientRect();
      const inside = rect => rect.width > 0 && rect.height > 0 && rect.left >= box.left &&
        rect.top >= box.top && rect.bottom <= box.top + host.clientHeight + 1 && rect.right <= box.left + host.clientWidth + 1;
      return {width:grid.width, height:grid.height, font:parseFloat(getComputedStyle(last).fontSize),
        background:getComputedStyle(host).backgroundColor,
        spareX: host.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) - grid.width,
        spareY: host.clientHeight - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom) - grid.height,
        complete: inside(cursor) && inside(mark) && last.textContent.indexOf("#") === 79,
        scroll: host.scrollHeight > host.clientHeight || host.scrollWidth > host.clientWidth};
    });
    // Grow uniformly until the first limiting edge. Physical row heights round to whole pixels.
    assert(canvas.spareX >= -1 && canvas.spareY >= -1 && !canvas.scroll && canvas.complete,
      "80×24 grid, cursor and final glyph must fit without scrolling: " + JSON.stringify(canvas));
    assert.equal(canvas.background,"rgb(16, 26, 41)");
    // A narrower but taller window can fit a larger font on Windows. Check
    // the next actual size against the original space, before scrollbars.
    if (canvas.font < 32) {
      const waitForFont = size => page.waitForFunction(expected =>
        parseFloat(getComputedStyle(document.querySelector("#session-terminal .xterm-rows")).fontSize) === expected, size);
      await keyboard.press("Control+=");
      await waitForFont(canvas.font + 1);
      const next = await terminal.locator(".xterm-screen").boundingBox();
      const wider = next.width > canvas.width + canvas.spareX - 1;
      assert(wider || next.height > canvas.height + canvas.spareY, "Automatic fit must choose the largest readable size");
      if (expectWidthLimit) assert(wider, "The next size must exceed the width of a tall panel");
      await keyboard.press("Control+0");
      await waitForFont(canvas.font);
    }
    return canvas;
  }
  const nativeCanvas = await checkNativeCanvas();
  await page.setViewportSize({width:1400, height:1140});
  await checkNativeCanvas(true);
  await page.setViewportSize({width:390, height:844});
  assert(await terminal.evaluate(host =>
    host.scrollWidth > host.clientWidth && document.documentElement.scrollWidth <= innerWidth + 1),
    "The original wider grid must scroll inside the viewer on a narrow page");
  assert.equal(await rows.count(), 24);
  await page.setViewportSize({width:1728, height:1040});
  await page.waitForFunction(width =>
    Math.abs(document.querySelector("#session-terminal .xterm-screen").getBoundingClientRect().width - width) <= 1,
  nativeCanvas.width);
  await rows.last().filter({hasText:"#"}).waitFor();
  assert.equal(await rows.count(), 24);
  assert.equal((await rows.last().textContent()).indexOf("#"), 79);
  assert.deepEqual(await checkNativeCanvas(), nativeCanvas, "Returning to the original layout must restore its grid");

  stage = "工作流普通输出重绘一行后按查看宽度换行，保持远端原始尺寸";
  const shell = await save("工作流普通终端", [{key:"lab", kind:"device", label:"测试机"}], [
    step("plain", "session", "lab", [], {action:"show-workflow-shell", expect:"TAIL-ONE-LINE", timeout:5}),
  ], {lab:"receiver"});
  await launch(shell.id);
  await runStatus("已完成").waitFor();
  const plain = await latest(shell.id);
  const plainSession = plain.steps[0].resource.session_id;
  assert.notEqual(plainSession, originalSession);
  const before = await sessionRecord(plainSession);
  await openStepSession("plain", plainSession);
  await rows.filter({hasText:"TAIL-ONE-LINE"}).waitFor();
  assert.equal(await rows.filter({hasText:"workflow history> "}).count(), 0, "Clear-to-end must erase the previous shell prompt");
  const redraw = {grid:await terminal.getAttribute("data-grid"), rows:await rows.count(),
    wideLine:await rows.filter({hasText:/WORKFLOW SHELL 80x24 x+ TAIL-ONE-LINE/}).count() === 1};
  if (redraw.grid !== "fit" || redraw.rows <= before.rows || !redraw.wideLine) {
    layoutIssues.push("A short line redraw must still let wide plain output fit the observer: " + JSON.stringify(redraw));
  }
  const after = await sessionRecord(plainSession);
  assert.deepEqual([after.cols, after.rows], [before.cols, before.rows]);

  stage = "从工作流运行记录重开已断开的原终端";
  await fs.writeFile(process.env.RMG_WORKFLOW_CLOSE_SCREEN, "close fixture channel");
  await page.waitForFunction(async id =>
    (await window.rmgDashboard.api("sessions/" + encodeURIComponent(id))).state === "disconnected", originalSession, {polling:200});
  await openFlow(foreground.id);
  await tab("运行记录").click();
  await panel.locator('[data-wf-history-record="'+completed.id+'"]').getByRole("button", {name:"查看", exact:true}).click();
  await openStepSession("screen", originalSession);
  await page.locator("#term-list-toggle").click();
  await page.locator('[data-session-scope="disconnected"][aria-pressed="true"]').waitFor();
  await page.locator("#term-list-toggle").click();
  await terminal.getByText("WORKFLOW SCREEN 80x24", {exact:false}).waitFor();
  assert.equal(await rows.count(), 24);
  assert.equal(writerRequests, 0, "Opening any original workflow terminal must never claim or resize its PTY");
  stage = "工作流终端内容宽度与重绘";
  assert.deepEqual(layoutIssues, [], "Workflow terminal rendering");

  stage = "新建并运行一条设备命令";
  await page.locator('[data-view="operations"]').click();
  await button("添加任务").click();
  const form=panel.locator("form.wf-template");
  await form.locator('[data-wf-template-field="target"]').selectOption("receiver");
  await form.locator('[data-wf-template-field="name"]').fill("单步启动验证");
  await form.locator('[data-wf-template-field="action"]').fill("load-ctp");
  if (process.env.RMG_WORKFLOW_SCREENSHOTS) {
    await panel.screenshot({path:path.join(process.env.RMG_WORKFLOW_SCREENSHOTS,"single-command.png")});
  }
  const beforeSingle = await counts();
  await button("保存任务").click();
  await button("确认并运行").waitFor();
  const single = (await call("list")).workflows.find(item => item.name === "单步启动验证");
  const {definition} = await call("get", {id:single.id});
  assert.deepEqual(definition.steps.map(s => [s.kind,s.action]), [["remote","load-ctp"]]);
  assert.equal(await button("再次运行").count(),0);
  assert.deepEqual(await counts(), beforeSingle, "Creating, binding and previewing a command must not dispatch it");
  await button("确认并运行").click();
  await runStatus("已完成").waitFor();
  const singleRun = await latest(single.id);
  assert.equal(singleRun.state,"succeeded");
  assert.deepEqual((await call("get", {id:single.id})).bindings, {target:"receiver"});
  assert.deepEqual(await counts(), [...beforeSingle, ["receiver","load-ctp"]]);
  assert.equal(await button("再次运行").count(),0);
  stage="只读命令自动命名、已核对的命令单击重跑";
  await button("添加任务").click();
  await form.locator('[data-wf-template-field="target"]').selectOption("receiver");
  await form.locator('[data-wf-template-field="action"]').fill("uname -a");
  await button("保存任务").click();
  await button("确认并运行").click();
  await runStatus("已完成").waitFor();
  const readTask=(await call("list")).workflows.find(item=>item.name==="uname");
  const old=(await latest(readTask.id)).id;
  await button("再次运行").click();
  await panel.locator('.wf-run:not([data-wf-run-id="'+old+'"])[data-wf-run-id]').waitFor();
  await runStatus("已完成").waitFor();
  assert.equal((await call("runs",{id:readTask.id})).total,2);
  assert.equal(await button("查看验证与差异").count(),0);
  await button("全部任务").click();
  await panel.locator(".task-card").filter({hasText:"uname"}).getByRole("button",{name:"再次运行"}).click();
  await runStatus("已完成").waitFor();
  assert.equal((await call("runs",{id:readTask.id})).total,3);
  assert.deepEqual(errors, []);
  console.log("Workflow terminal geometry: " + JSON.stringify({nativeCanvas, redraw}));
  console.log("Workflow failure, logs, original receipts, rerun, device command counts and linked terminals verified.");
}

main().catch(async error => {
  if (captureFailure) await captureFailure();
  console.error(stage + ": " + String(error.stack||error.message).replace(/token=[^&\s"']+/g,"token=<redacted>"));
  process.exitCode = 1;
}).finally(async () => { if (browser) await browser.close(); });
