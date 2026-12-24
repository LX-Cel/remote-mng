"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const exec = require("node:util").promisify(require("node:child_process").execFile);
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");

let browser, failure, stage = "启动";
async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert.equal(url.hostname, "127.0.0.1");
  const cli = async (...args) => {
    stage = "CLI " + args[0];
    const result = await exec(process.env.RMG_SMOKE_CLI, ["--json", "--home", process.env.RMG_SMOKE_HOME,
      "--client-id", "capture-agent", "--client-name", "Build Agent", ...args], {windowsHide:true, timeout:15000});
    return JSON.parse(result.stdout);
  };
  const shell = await cli("session", "run", "shared-pty", "native-framed", "--confirm-posix", "--request-id", "capture-once");
  assert.equal(shell.exit_code, 0);
  const pageReview = await cli("workflow", "draft", "--review-only", shell.id);
  assert.equal(pageReview.items[0].reusable, true);
  assert.equal((await cli("workflow", "draft", shell.id)).review[0].confirm_shell, true);
  stage = "Chromium";
  browser = await chromium.launch({headless:true, executablePath:process.env.RMG_CHROME_PATH});
  const page = await browser.newPage({viewport:{width:1280, height:840}});
  const errors = [];
  page.setDefaultTimeout(10000);
  page.on("pageerror", err => errors.push(err.name));
  await page.route("**/*", route => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
  await page.goto(url.href);
  failure = observeFailure(page, "workflow-capture");
  const dialog = page.locator(".wb-dialog[open]");
  const panel = page.locator("#workflow-space");
  const button = name => panel.getByRole("button", {name, exact:true});
  const api = (endpoint, body) => page.evaluate(([name, data]) =>
    window.rmgDashboard.api(name, data ? "POST" : "GET", data), [endpoint, body]);
  async function saved(name) {
    await button("核对运行").waitFor();
    const result = await api("workflows/list", {query:name});
    assert.equal(result.workflows.length, 1);
    return api("workflows/get", {id:result.workflows[0].id});
  }
  async function snapshot(label) {
    const dir = process.env.RMG_BROWSER_EVIDENCE;
    if (!dir) return;
    await fs.mkdir(dir, {recursive:true});
    await page.screenshot({path:path.join(dir, "workflow-capture-" + label + ".png"), animations:"disabled"});
  }

  stage = "共享终端回执";
  await page.locator("#session-command-history .wb-capture").waitFor({state:"attached"});
  await page.locator("#term-more").click();
  await page.getByRole("button", {name:"查找 Agent 输入",exact:true}).click();
  const capture = page.locator("#session-command-history .wb-capture");
  await capture.waitFor();
  await snapshot("finder");
  await page.route("**/workbench/recent", route => route.abort(), {times:1});
  const unavailable = page.waitForEvent("requestfailed", request => request.url().endsWith("/workbench/recent"));
  await capture.click();
  await unavailable;
  await dialog.getByText("native-framed", {exact:true}).waitFor();
  await page.evaluate(() => Object.defineProperty(navigator, "clipboard", {value:undefined, configurable:true}));
  await dialog.getByText("复制给 Agent").click();
  const text = await dialog.getByLabel("手动复制起草指令").inputValue();
  assert.deepEqual(JSON.parse(text.split("\n")[1]).slice(-3), ["workflow","draft", shell.id]);
  assert(!text.includes("#token=") && !text.includes("native-framed"));
  await page.keyboard.press("Escape");
  await dialog.waitFor({state:"hidden"});
  await page.locator("#session-find-query").press("Escape");
  stage = "小屏从命令块复用，切页不残留模态层";
  await page.setViewportSize({width:390, height:844});
  await page.locator("#term-blocks").click();
  const sheet = page.locator("dialog.term-inspector-sheet:modal");
  await sheet.getByRole("button",{name:"保存为常用任务",exact:true}).click();
  await dialog.getByText("再选其他记录").click();
  await sheet.waitFor({state:"hidden"});
  assert.equal(await page.locator("dialog:modal").count(),0,"Page navigation must release the mobile inspector");
  await page.setViewportSize({width:1280,height:840});
  await page.locator(".wb-select:checked").waitFor();
  assert.equal(await page.locator(".wb-select:checked").inputValue(), shell.id);
  await page.locator("#draft-preview").click();
  await dialog.getByLabel("常用任务名称").fill("查看板卡");
  await dialog.getByLabel("工作目录").fill("/opt");
  await page.keyboard.press("Escape");
  await page.getByRole("button", {name:"继续填写"}).click();
  assert.equal(await dialog.getByLabel("工作目录").inputValue(), "/opt");
  await snapshot("shell");
  let releaseSave;
  const held=new Promise(resolve=>{releaseSave=resolve;});
  const saveEndpoint="**/ui/api/workflows/save";
  await page.route(saveEndpoint,async route=>{await held;await route.continue();},{times:1});
  const pendingSave=page.waitForRequest(saveEndpoint);
  await dialog.getByText("保存常用任务").click();
  await pendingSave;
  try {
    assert(await panel.getByText("正在保存「查看板卡」…",{exact:true}).isVisible());
    assert.equal(await panel.locator("[data-wf-title]").count(),0);
  } finally { releaseSave(); }
  const first = await saved("查看板卡");
  assert.equal(first.definition.steps[0].action, "native-framed");
  assert.equal(first.definition.steps[0].cwd, "/opt");
  assert.equal(first.bindings.device1, "shared-pty");

  stage = "手动命令仅使用明确选择的内容";
  await page.locator('[data-view="sessions"]').first().click();
  await page.locator("#session-claim").click();
  await page.locator("#session-owner").getByText("你正在操作", {exact:true}).waitFor();
  const tty = page.locator("#session-terminal");
  const keyboard = tty.locator("textarea.xterm-helper-textarea");
  await keyboard.focus();
  await page.keyboard.type("uname");
  await page.keyboard.press("Enter");
  const line = tty.locator(".xterm-rows > div").filter({hasText:"RESULT uname"});
  await line.waitFor();
  const writes = [];
  page.on("request", request => {
    if (request.method() === "POST" && (/\/sessions\/.+\/(?:input|write|step)$/.test(new URL(request.url()).pathname)
        || request.postData()?.includes("capture-private-example"))) writes.push("unexpected");
  });
  const manual = async () => {
    await page.locator("#term-more").click();
    await page.locator(".term-pop").getByRole("button", {name:"保存命令",exact:true}).click();
  };
  const command = dialog.getByLabel("命令（单行）");
  await manual();
  assert.equal(await command.inputValue(), "");
  await dialog.getByText(/没有执行回执，结果未核实/).waitFor();
  await dialog.getByText("关闭", {exact:true}).click();
  const point = await line.evaluate(row => {
    const walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
    let offset = row.textContent.indexOf("uname") + 2;
    while (walker.nextNode()) {
      const text = walker.currentNode;
      if (offset >= text.length) { offset -= text.length; continue; }
      const range = document.createRange();
      range.setStart(text, offset); range.setEnd(text, offset + 1);
      const rect = range.getBoundingClientRect();
      return {x:rect.x + rect.width / 2, y:rect.y + rect.height / 2};
    }
  });
  await page.mouse.dblclick(point.x, point.y);
  await manual();
  assert.equal(await command.inputValue(), "uname");
  await command.fill("echo ok\nwhoami");
  await dialog.getByText("保存常用任务").click();
  await dialog.getByText(/请只填写一行命令/).waitFor();
  await command.fill("echo token=capture-private-example");
  await dialog.getByText("编辑完整步骤").click();
  await dialog.getByText(/请移除后再保存/).waitFor();
  await command.fill("uname -a");
  await dialog.getByLabel("常用任务名称").fill("查看系统");
  await dialog.getByLabel("工作目录").fill("/opt");
  await snapshot("manual");
  stage = "保存回执丢失后重试同一请求";
  let originalSave;
  await page.route(saveEndpoint,async route=>{
    originalSave=route.request().postDataJSON().request_id;
    await route.fetch();
    await route.abort("failed");
  },{times:1});
  await dialog.getByText("保存常用任务").click();
  await panel.locator("[data-wf-title]").waitFor();
  assert.equal(await panel.locator("[data-wf-title]").inputValue(),"查看系统");
  const retry=page.waitForRequest(saveEndpoint);
  await button("保存工作流").click();
  assert.equal((await retry).postDataJSON().request_id,originalSave);
  const typed = await saved("查看系统");
  assert.equal(typed.definition.steps[0].action, "uname -a");
  assert.equal(typed.definition.steps[0].cwd, "/opt");
  assert.equal(typed.bindings.device, "shared-pty");
  assert.equal(writes.length, 0);

  stage = "记录跨设备原操作";
  await cli("exec", "compiler", "build-ctp", "--wait");
  const admin = await api("admin");
  const device = name => admin.targets.find(item => item.name === name);
  const source = device("compiler"), dest = device("receiver");
  const relay = await api("files/transfers", {request_id:"capture-ship", direction:"relay",
    source_target:source.name, source_remote_path:"/opt/ctp.tgz", target:dest.name, remote_path:"/ctp.tgz",
    expected_revision:admin.revision, expected_source_generation:source.target_generation,
    expected_target_generation:dest.target_generation, expected_source_config_fingerprint:source.target_config_fingerprint,
    expected_target_config_fingerprint:dest.target_config_fingerprint});
  await page.waitForFunction(async id => (await window.rmgDashboard.api("files/transfers/" + id)).state === "succeeded",
    relay.operation_id, {polling:100});
  await cli("exec", "receiver", "load-ctp", "--wait");
  const ledger = () => fs.readFile(process.env.RMG_WORKFLOW_LEDGER, "utf8");
  const before = await ledger();
  stage = "传包回执与近期组合建议";
  const recent = await page.evaluate(() => window.rmgWorkbench.recent());
  assert.equal(recent[0].detail, "编译 → 传包 → 命令");
  assert.equal(recent[0].ids[1], relay.operation_id);
  await page.locator('[data-view="tasks"][data-pane="activity"]').click();
  await page.locator('[data-activity-id="' + relay.operation_id + '"] [data-activity-receipt]').click();
  await page.locator("#files-save-task").click();
  await dialog.getByText("一起预览这 3 步").click();
  await dialog.getByText("load-ctp", {exact:true}).waitFor();
  assert.equal(await dialog.getByLabel("传输来源").inputValue(), "step1");
  await snapshot("recent");
  await dialog.getByText("关闭", {exact:true}).click();
  await page.locator('[data-view="operations"]').first().click();
  await panel.waitFor();
  const back = panel.locator(".task-back");
  if (await back.isVisible()) await back.click();
  const suggestion = panel.locator(".task-suggestion").filter({hasText:"compiler → receiver"});
  await suggestion.getByRole("button", {name:"核对并保存"}).click();
  assert.equal(await dialog.getByLabel("传输来源").inputValue(), "step1");
  await dialog.getByText("关闭", {exact:true}).click();
  stage = "从执行记录创建";
  await button("添加任务").click();
  await button("从执行记录创建").click();
  for (const label of ["build-ctp", "ctp.tgz", "load-ctp"]) await page.getByRole("checkbox", {name:new RegExp(label)}).check();
  await snapshot("selection");
  await page.locator("#draft-preview").click();
  await dialog.getByLabel("常用任务名称").fill("编译并加载");
  assert.equal(await dialog.getByLabel("传输来源").inputValue(), "step1");
  await dialog.getByLabel("传输来源").selectOption("");
  await dialog.getByText("保存常用任务").click();
  await dialog.getByText("请确认传输已有文件还是本次编译产物。").waitFor();
  await dialog.getByLabel("工作目录", {exact:true}).first().fill("/opt");
  await dialog.getByLabel("传输来源").selectOption("step1");
  assert.equal(await dialog.getByLabel("生成文件的绝对路径").inputValue(), "/opt/ctp.tgz");
  await dialog.getByRole("checkbox", {name:"更换编译目录时，生成文件路径一起调整"}).check();
  assert.equal(await dialog.getByLabel("目录关系").inputValue(), "");
  await dialog.getByLabel("目录关系").selectOption("step2");
  await dialog.getByLabel("接收目录下的子目录").fill("ctp");
  await snapshot("links");
  await page.setViewportSize({width:390, height:844});
  assert(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth + 1 &&
    node.querySelector(".wb-body").scrollWidth <= node.querySelector(".wb-body").clientWidth + 1));
  await snapshot("mobile");
  await page.setViewportSize({width:1280, height:840});
  stage = "保存关联并核对无重复执行";
  await dialog.getByText("保存常用任务").click();
  const {definition} = await saved("编译并加载");
  const [build, ship, load] = definition.steps;
  assert.equal(build.produces, "/opt/ctp.tgz");
  assert.equal(ship.source, "{{steps.step1.output}}");
  assert.equal(load.cwd, "/ctp");
  assert.deepEqual(definition.path_links, [{source:"step1.cwd", target:"step1.produces", suffix:"ctp.tgz"},
    {source:"step2.destination_dir", target:"step3.cwd", suffix:"ctp"}]);
  stage = "放弃交接时保留两份草稿";
  await button("添加任务").click();
  await button("手动创建").click();
  const editing = panel.locator("[data-wf-title]");
  await editing.fill("保留手动编辑");
  await page.locator('[data-view="tasks"][data-pane="activity"]').click();
  await page.locator("#draft-choose").click();
  await page.getByRole("checkbox", {name:/build-ctp/}).check();
  await page.locator("#draft-preview").click();
  await dialog.getByLabel("常用任务名称").fill("保留本次修改");
  await dialog.getByText("保存常用任务").click();
  await page.locator("#action-cancel").click();
  assert.equal(await dialog.getByLabel("常用任务名称").inputValue(), "保留本次修改");
  await dialog.getByText("关闭", {exact:true}).click();
  await page.locator("#action-confirm").click();
  assert.equal(await editing.inputValue(), "保留手动编辑");
  assert.equal((await api("workflows/list", {})).total, 3);
  assert.equal(await ledger(), before);
  assert.equal((await api("workflows/runs", {})).runs.length, 0);
  assert.deepEqual(errors, []);
  assert.equal(writes.length, 0);
  console.log("Reviewed terminal selection, transfer capture, recent groups, Agent handoff and artifact / directory links passed.");
}
main().catch(async error => {
  console.error("Workflow capture failure", stage, error.name, error.code, error.stack?.match(/smoke_workflow_capture\.cjs:\d+/)?.[0]);
  if (error.stdout) console.error("CLI", error.stdout.match(/"code":\s*"([a-z_]+)"/)?.[1]);
  if (failure) await failure();
  process.exitCode = 1;
}).finally(async () => { if (browser) await browser.close(); });
