"use strict";

// Use the same home from the browser and the installed CLI. No browser tokens cross that boundary.
const assert = require("node:assert/strict");
const {execFileSync} = require("node:child_process");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");

function cli(...args) {
  const env = {...process.env};
  delete env.RMG_UI_URL;
  return JSON.parse(execFileSync(env.RMG_SMOKE_CLI, ["--json", "extension", ...args], {env, encoding:"utf8"}));
}

async function keyboardContext(page, panel) {
  // Hold the real workflow reply until the user has selected the terminal variant of the same action.
  const sid = JSON.parse(process.env.RMG_SMOKE_SESSIONS)[0];
  await page.locator("button[data-view=sessions]").first().click();
  const tab = page.locator('#term-tabs [data-tab-id="' + sid + '"]');
  if (await tab.isVisible()) await tab.click();
  else await page.locator('#session-list button[data-session-id="' + sid + '"]').click();
  const id = "sample-palette.inspect";
  let resume;
  const hold = new Promise(resolve => { resume = resolve; });
  const intercept = async route => {
    if (route.request().postDataJSON().query !== id) return route.continue();
    const response = await route.fetch();
    const json = await response.json();
    json.result.workflows.push({id:"task-late", name:"延迟匹配的任务"});
    await hold;
    await route.fulfill({response, json});
  };
  await page.route("**/ui/api/workflows/list", intercept);
  await page.locator("#term-palette-open").click();
  const query = page.locator(".term-palette input");
  const rows = page.locator("#term-palette-results [role=option]");
  await query.fill("同名操作");
  assert.equal(await rows.count(), 3);
  const list = page.waitForRequest(request => request.url().endsWith("/workflows/list") &&
    request.postDataJSON().query === id);
  await query.fill(id);
  await list;
  const previous = await rows.nth(1).elementHandle();
  try {
    assert.equal(await rows.count(), 2);
    await query.press("ArrowDown");
    assert.equal(await rows.nth(1).getAttribute("aria-selected"), "true");
  } finally { resume(); }
  await rows.getByText("延迟匹配的任务").waitFor();
  await page.unroute("**/ui/api/workflows/list", intercept);
  assert.equal(await rows.nth(1).getAttribute("aria-selected"), "true", "Late task results changed the selected context");
  assert.equal(await query.getAttribute("aria-activedescendant"), await rows.nth(1).getAttribute("id"));
  assert(await previous.evaluate(el => el.isConnected), "Appending tasks must not move keyboard or pointer focus");
  const hints = (await rows.locator("small").allTextContents()).slice(0, 2);
  assert(hints[0].includes("工作区") && hints[1].includes("终端") && hints.every(hint => hint.includes(id)));
  for (const [mode, width] of [["light",1280],["dark",320]]) {
    await page.emulateMedia({colorScheme:mode});
    await page.setViewportSize({width,height:800});
    const colors = await rows.evaluateAll(async items => {
      await Promise.allSettled(items.flatMap(el => el.getAnimations().map(a => a.finished)));
      return items.map(el => getComputedStyle(el).backgroundColor);
    });
    assert.notEqual(colors[0], colors[1], "The current keyboard selection must be visible");
    assert(await rows.nth(1).evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    if (process.env.RMG_EXTENSION_SHOTS) await page.locator(".term-palette").screenshot({
      path:process.env.RMG_EXTENSION_SHOTS + "/scope-" + mode + ".png",
    });
  }
  await page.emulateMedia({colorScheme:"light"});
  await page.setViewportSize({width:1280,height:800});
  await query.press("Enter");
  assert((await panel.locator("p").first().innerText()).includes(id));
  await panel.getByRole("button", {name:"同名操作",exact:true}).click();
  await panel.getByText("已完成").waitFor();
  const receipt = cli("history").runs[0];
  assert.equal(receipt.action, id);
  assert.equal(receipt.context.session_id, sid);
  await page.keyboard.press("Escape");
}

async function exercise(page) {
  const errors = [];
  page.on("pageerror", error => errors.push(error.name));
  page.setDefaultTimeout(8000);
  await page.goto(process.env.RMG_UI_URL);
  const panel = page.locator(".extension-sheet");
  const start = async () => {
    await page.locator("#term-palette-open").click();
    await page.locator(".term-palette input").fill("Echo");
    await page.locator("#term-palette-results [role=option]").filter({hasText:"Echo"}).first().click();
    await panel.waitFor();
  };
  await page.locator("[data-rmg-actions='device.adapters'] button").waitFor({state:"attached"});
  // Generated menu labels and titles with collapsed whitespace can coincide in plain HTML.
  assert.deepEqual(await page.evaluate(() => {
    const rows = ["更多任务操作", "查看  结果", "常用功能", "查看 结果"].map((title, i) => ({
      action:"example.item-" + i, extension:"example", title,
    }));
    return window.rmgExtensions.shortcuts("task.actions", () => {}, rows).map(item => item.title);
  }), ["更多任务操作 · example.item-0","查看 结果 · example.item-1","更多任务操作"]);
  await start();
  const text = "中文回执 <strong>内容</strong>";
  let submissions = 0;
  await page.route("**/ui/api/extensions/run", async route => {
    submissions++;
    if (submissions === 1) {
      await route.fetch();
      return route.abort("failed");
    }
    return route.continue();
  });
  await panel.getByLabel("Text").fill(text);
  const recovering = page.waitForRequest(request => request.url().endsWith("/extensions/get"));
  await panel.getByRole("button", {name:"Echo", exact:true}).click();
  await panel.locator("progress").waitFor();
  await recovering;
  await panel.getByRole("button", {name:"关闭"}).click();
  await page.goto("about:blank");
  await page.goto(process.env.RMG_UI_URL);
  await page.locator("[data-rmg-actions='device.adapters'] button").waitFor({state:"attached"});
  await start();
  await panel.getByText(text).waitFor();
  if (process.env.RMG_EXTENSION_SHOTS) await panel.screenshot({path:process.env.RMG_EXTENSION_SHOTS + "/echo.png"});
  assert.equal(await panel.locator("strong").count(), 0);
  const journal = cli("history").runs;
  assert.equal(journal.length, 1);
  assert.equal(submissions, 1);
  assert.equal(cli("get", journal[0].request_id).output.message, text);
  assert.equal(await panel.getByLabel("Text").isVisible(), false);
  await panel.getByRole("button", {name:"重新填写"}).click();
  // Keep the cancelled action's last long poll in flight while a new action starts.
  let release;
  const hold = new Promise(resolve => { release = resolve; });
  await page.route("**/ui/api/extensions/get", async route => {
    const response = await route.fetch();
    await hold;
    await route.fulfill({response});
  }, {times:1});
  const oldLookup = page.waitForRequest(request => request.url().endsWith("/extensions/get"));
  await panel.getByRole("button", {name:"Echo",exact:true}).click();
  await oldLookup;
  await panel.getByRole("button", {name:"停止"}).click();
  await panel.getByText("已停止").waitFor();
  assert.equal(cli("history").runs[0].state, "cancelled");
  // A runtime may disappear after discovery. A definitive refusal has no journal entry.
  let lookups = 0;
  page.on("request", request => { if (request.url().endsWith("/extensions/get")) lookups++; });
  await page.route("**/ui/api/extensions/run", route => route.fulfill({
    status: 400, json: {ok:false, error:{code:"extension_runtime_missing",
      message:"缺少扩展运行环境", details:{business_input:"not_sent"}}},
  }), {times:1});
  await panel.getByLabel("Text").fill("保持输入");
  await panel.getByRole("button", {name:"Echo",exact:true}).click();
  await panel.getByText("未完成 · 缺少扩展运行环境").waitFor();
  assert.equal(lookups, 0);
  assert.equal(await panel.getByLabel("Text").inputValue(), "保持输入");
  assert(await panel.getByRole("button", {name:"Echo",exact:true}).isEnabled());
  const currentLookup = page.waitForRequest(request => request.url().endsWith("/extensions/get"));
  await panel.getByRole("button", {name:"Echo",exact:true}).click();
  try { await currentLookup; } finally { release(); }
  await panel.getByText("已完成").waitFor();
  await panel.getByText("保持输入", {exact:true}).waitFor();
  assert.equal(cli("history").runs.length, 3);
  await page.keyboard.press("Escape");
  await start();
  await panel.getByLabel("Text").waitFor();
  // A rejection may arrive after closing the dialog, even after it is reopened.
  let releaseRejection;
  const queued = new Promise(resolve => { releaseRejection = resolve; });
  await page.route("**/ui/api/extensions/run", async route => {
    await queued;
    await route.fulfill({status:400,json:{ok:false,error:{code:"extension_runtime_missing",
      message:"运行环境已变化",details:{business_input:"not_sent"}}}});
  }, {times:1});
  const submitted = page.waitForRequest(request => request.url().endsWith("/extensions/run"));
  await panel.getByRole("button", {name:"Echo",exact:true}).click();
  await submitted;
  await page.keyboard.press("Escape");
  await start();
  releaseRejection();
  await panel.getByText("未完成 · 运行环境已变化").waitFor();
  assert(await panel.getByLabel("Text").isEnabled());
  await page.keyboard.press("Escape");
  await start();
  assert(await panel.getByLabel("Text").isVisible());
  // This process exits after accepting a request. Never retry it in the background.
  await panel.getByLabel("Text").fill("no-reply");
  await panel.getByRole("button", {name:"Echo",exact:true}).click();
  await panel.getByText(/结果待核实/).waitFor();
  const uncertain = cli("history").runs.find(run => run.state === "unknown");
  assert(uncertain);
  await page.keyboard.press("Escape");
  await start();
  await panel.getByText(new RegExp(uncertain.request_id)).waitFor();
  const choose = name => panel.getByRole("button", {name,exact:true}).click();
  await choose("另开请求");
  await choose("返回原记录");
  await panel.getByText(/结果待核实/).waitFor();
  await choose("另开请求");
  await choose("保留原记录，另开新请求");
  assert.equal(await panel.getByLabel("Text").inputValue(), "Hello");
  assert.equal(cli("history").runs.length, 4);
  await panel.getByLabel("Text").fill("新的输入");
  await choose("Echo");
  await panel.getByText("已完成").waitFor();
  const history = cli("history").runs;
  assert.equal(history.length, 5);
  assert.equal(history.find(run => run.request_id === uncertain.request_id).state, "unknown");
  await page.keyboard.press("Escape");
  await keyboardContext(page, panel);
  await page.locator("button[data-view=devices]").first().click();
  await page.setViewportSize({width:375,height:700});
  assert.equal(await page.getByRole("button", {name:"Device profile"}).count(), 0);
  await page.locator("#add-device").click();
  const routes = await page.locator("#device-route [data-transport]").allTextContents();
  assert.equal(routes.length, 2);
  assert(routes.some(title => title.includes("first-route.connect")) && routes.some(title => title.includes("second-route.connect")),
         "Connection routes need distinct names even for the same title and version");
  await page.getByRole("button", {name:"Device profile"}).click();
  await panel.getByLabel("Address").fill("127.0.0.1");
  const apply = panel.getByRole("button", {name:"填入新增设备"});
  if (process.env.RMG_EXTENSION_SHOTS) {
    await panel.evaluate(el => Promise.allSettled(el.getAnimations().map(a => a.finished)));
    await page.screenshot({path:process.env.RMG_EXTENSION_SHOTS + "/adapter.png"});
  }
  assert(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
  await apply.click();
  const host = page.locator("#device-host");
  await panel.waitFor({state:"detached"});
  await host.waitFor();
  assert.equal(await host.inputValue(), "127.0.0.1");
  cli("disable", "sample-adapter");
  await page.locator("[data-rmg-actions='device.adapters'] button").waitFor({state:"detached",timeout:15000});
  assert.equal(await host.inputValue(), "127.0.0.1");
  await page.goto("about:blank");
  for (let i = 0; i < 3; i++) cli("enable", "adapters-" + i);
  await page.setViewportSize({width:320,height:700});
  await page.goto(process.env.RMG_UI_URL);
  await page.locator("button[data-view=devices]").first().click();
  await page.locator("#add-device").click();
  await page.waitForFunction(() => window.rmgExtensions?.actions("device.adapters").length === 96);
  const adapters = page.locator("[data-rmg-actions='device.adapters']");
  const heading = page.locator("#device-editor-title");
  const aligned = () => heading.evaluate(el => el.getBoundingClientRect().height < parseFloat(getComputedStyle(el).fontSize) * 2);
  assert(await aligned(), "The editor title must still fit on one line with many templates");
  assert.equal(await adapters.getByRole("button").count(), 1);
  if (process.env.RMG_EXTENSION_SHOTS) await page.screenshot({path:process.env.RMG_EXTENSION_SHOTS + "/add.png"});
  const more = adapters.getByRole("button", {name:"选择模板"});
  await more.click();
  const chooser = page.getByRole("dialog", {name:"选择模板"});
  const search = chooser.getByRole("combobox");
  await chooser.getByRole("option", {name:"下一页"}).click();
  assert.equal(await chooser.getByRole("option", {name:"上一页"}).count(), 1);
  assert.equal(await chooser.getByRole("option", {name:"备用入口"}).count(), 2);
  assert(await search.evaluate(el => document.activeElement === el));
  await search.fill("备用入口");
  assert.equal(await chooser.getByRole("option").count(), 2);
  await chooser.evaluate(el => Promise.allSettled(el.getAnimations().map(a => a.finished)));
  assert(await chooser.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
  if (process.env.RMG_EXTENSION_SHOTS) await page.screenshot({path:process.env.RMG_EXTENSION_SHOTS + "/choices.png"});
  await search.press("Escape");
  assert(await more.evaluate(el => document.activeElement === el));
  await more.click();
  await search.fill("adapters-2.profile-95");
  await search.press("Enter");
  await panel.getByLabel("Address").fill("127.0.0.2");
  await panel.getByRole("button", {name:"填入新增设备"}).click();
  await panel.waitFor({state:"detached"});
  assert.equal(await host.inputValue(), "127.0.0.2");
  assert.equal(cli("history").runs[0].action, "adapters-2.profile-95");
  await page.goto("about:blank");
  await page.setViewportSize({width:1280,height:820});
  await page.goto(process.env.RMG_UI_URL);
  await page.waitForFunction(() => window.rmgExtensions?.actions("workflow.steps").length > 0);
  const steps = await page.evaluate(() => window.rmgExtensions.actions("workflow.steps").map(row => row.action).sort());
  assert.deepEqual(steps,
    ["sample-action.echo","sample-choice.echo","sample-flag.echo","sample-receipt.echo"]);
  await page.locator("button[data-view=operations]").first().click();
  const editor = page.locator("#workflow-space");
  const click = name => editor.getByRole("button", {name,exact:true}).click();
  await click("添加任务");
  await editor.getByLabel("任务类型").selectOption("manual");
  await editor.getByLabel("工作流名称").fill("扩展回执");
  const receipt = editor.getByRole("button",{name:"Transfer info",exact:true});
  assert.equal(await receipt.count(), 0);
  await click("传文件");
  assert.equal(await editor.locator("[data-wf-extension]").count(),3);
  await click("更多扩展步骤");
  const sourcePicker = page.getByRole("dialog", {name:"更多扩展步骤"});
  await sourcePicker.getByRole("option", {name:"Transfer info"}).click();
  const source = editor.getByLabel("证据来源", {exact:true});
  assert.equal(await source.inputValue(), await editor.locator("[data-wf-step]").first().getAttribute("data-wf-step"));
  assert.equal(await editor.getByLabel("命令",{exact:true}).count(), 0);
  await click("移除这一步");
  await click("移除这一步");
  await click("Echo");
  const entry = editor.getByLabel("Text",{exact:true});
  await entry.fill("可复用");
  await click("Choose format");
  await entry.fill("固定参数");
  const mode = editor.getByRole("combobox", {name:/Mode/});
  const toggle = index => editor.locator("[data-wf-step]").nth(index).click();
  await toggle(0);
  await toggle(1);
  if (process.env.RMG_EXTENSION_SHOTS) await editor.screenshot({path:process.env.RMG_EXTENSION_SHOTS + "/choice.png"});
  assert.equal(await mode.inputValue(), "");
  await toggle(0);
  await click("保存工作流");
  await mode.waitFor();
  assert.equal(await mode.inputValue(), "");
  assert.equal(await entry.inputValue(), "固定参数");
  await mode.selectOption({label:"long"});
  await click("Remember flag");
  assert.equal(await editor.getByRole("checkbox", {name:"Flag"}).isChecked(), false);
  await click("保存工作流");
  await click("核对运行");
  const plan = editor.locator(".wf-command-list:visible");
  await plan.getByText(/sample-choice\.echo/).waitFor();
  const review = await plan.innerText();
  if (process.env.RMG_EXTENSION_SHOTS) await plan.screenshot({path:process.env.RMG_EXTENSION_SHOTS + "/plan.png"});
  for (const expected of ["sample-action.echo", "1.0.0", "可复用", "固定参数", "long", "flag = false"])
    assert(review.includes(expected));
  await click("取消运行");
  await click("编辑步骤");
  assert.equal(await entry.inputValue(), "可复用");
  await click("编辑依赖与条件");
  assert.equal(await entry.inputValue(), "可复用");
  await click("Choose format");
  await entry.fill("详细配置");
  await toggle(0);
  await click("保存工作流");
  await mode.waitFor();
  assert.equal(await mode.inputValue(), "");
  assert.equal(await entry.inputValue(), "详细配置");
  assert.equal(await editor.getByLabel("命令",{exact:true}).count(), 0);
  assert.deepEqual(errors, []);
  console.log("OK extensions: discovery, recovery, explicit new request, CLI receipt, cancel, text, delayed keyboard selection, 96 templates, keyboard paging, device draft, narrow window, disable, workflow create and reopen");
}

(async()=>{
  const browser = await chromium.launch({headless:true});
  try {
    await exercise(await browser.newPage({viewport:{width:1280,height:800}}));
  } finally {
    await browser.close();
  }
})().catch(error=>{
  console.error(String(error.message).split("\n").slice(0,4).join("\n").replace(/https?:\/\/.*/g,"[local]"));
  process.exitCode = 1;
});
