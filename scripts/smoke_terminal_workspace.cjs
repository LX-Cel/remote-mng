"use strict";

// Real browser, isolated CLI and loopback devices. Never log bearer links or
// terminal input. The optional screenshots contain only this suite's fixtures.
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const {execFile} = require("node:child_process");
const {promisify} = require("node:util");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");
const run = promisify(execFile);

async function cli(...args) {
  const expected = typeof args[0] === "number" ? args.shift() : 0;
  let code = 0, stdout;
  try {
    ({stdout} = await run(process.env.RMG_SMOKE_CLI, [
      "--json","--client-id","terminal-workspace","--client-name","Claude Code",...args
    ],{env:process.env, windowsHide:true, timeout:18000}));
  } catch (err) { code = err.code; stdout = err.stdout; }
  let result;
  try { result = JSON.parse(stdout); } catch { throw Error("Missing JSON receipt for " + args[0]); }
  assert.equal(code, expected, "unexpected CLI status for " + args[0] + " " +
    (result.error?.code || result.code || result.state || "unknown"));
  return result;
}

let stage = "startup";
async function main() {
  const browser = await chromium.launch({executablePath:process.env.RMG_CHROME_PATH});
  const context = await browser.newContext({viewport:{width:1440,height:900},colorScheme:"light"});
  context.setDefaultTimeout(9000);
  const page = await context.newPage();
  const origin = new URL(process.env.RMG_UI_URL).origin;
  assert.equal(new URL(origin).hostname,"127.0.0.1");
  const evidence = observeFailure(page,"terminal-workspace");
  const errors = [], writes = [], remote = [];
  await context.route("**/*", route => {
    if (new URL(route.request().url()).origin === origin) return route.continue();
    remote.push("external"); return route.abort();
  });
  page.on("pageerror",error => errors.push(error.name));
  page.on("request",request => {
    if (request.method() === "POST" && /\/sessions\/[^/]+\/(exec|write|input|claim|resize|interrupt|close)$/.test(new URL(request.url()).pathname)) {
      writes.push(new URL(request.url()).pathname.split("/").pop());
    }
  });
  await page.addInitScript(() => {
    window.fixtureViolations = [];
    document.addEventListener("securitypolicyviolation", event => {
      const source = event.sourceFile?.split(/[?#]/)[0].split("/").pop() || "inline";
      window.fixtureViolations.push([event.effectiveDirective, source, event.lineNumber, event.columnNumber, event.target?.tagName]);
    });
  });
  const field = id => page.locator("#" + id);
  const click = id => field(id).click();
  const frame = () => page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done()))));
  const capture = async name => {
    if (!process.env.RMG_BROWSER_EVIDENCE) return;
    await fs.mkdir(process.env.RMG_BROWSER_EVIDENCE,{recursive:true});
    await frame();
    await page.screenshot({path:path.join(process.env.RMG_BROWSER_EVIDENCE,"desk-" + name + ".png"),animations:"disabled"});
  };
  const button = (host,name) => host.getByRole("button",{name,exact:true});
  const size = () => field("session-terminal").boundingBox();
  const screen = field("session-terminal").locator(".xterm-rows");
  const key = field("session-terminal").locator("textarea");
  const fit = async (width,height) => {
    await page.setViewportSize({width,height});
    await page.waitForFunction(() => {
      const form = document.querySelector("#session-controls").getBoundingClientRect();
      const grid = document.querySelector("#session-terminal").getBoundingClientRect();
      return form.bottom <= innerHeight + 2 && form.width > 50 && grid.height > 60 &&
        document.documentElement.scrollWidth <= innerWidth + 1 &&
        document.documentElement.scrollHeight <= innerHeight + 1;
    });
  };
  try {
    const id = (await cli("session","shared","shared-pty")).id;
    const peer = (await cli("session","open","shared-telnet","--request-id","peer")).id;
    const submit = (command,rid,code) => cli(code,"session","run","shared-pty",command,"--confirm-posix",
      "--session",id,"--request-id",rid,"--timeout","8");
    const a = await submit("ctp-check --version","first",0);
    const b = await submit("ctp-check --version","second",0);
    const failure = await submit("ti-check","failure",1);
    assert.equal(failure.exit_code,1);
    assert.equal((await cli("terminal","compare",id,b.id)).baseline,a.id);
    const link = (await cli("ui","--session",id,"--no-open")).url;
    await page.goto(link);
    await screen.getByText(/回读版本不匹配/).waitFor();
    const tab = page.locator('[data-tab-id="' + id + '"]');
    const other = page.locator('[data-tab-id="' + peer + '"]');
    await other.waitFor();
    assert.ok(!new URL(page.url()).hash);
    assert.equal(await tab.getAttribute("aria-selected"),"true");
    const firstSize = await size();
    // Normal mode shares the sidebar with every other page. Only focus
    // mode (below) can claim the full browser viewport.
    const workspace = await page.locator(".workspace").boundingBox();
    assert.ok(firstSize.width >= workspace.width * .94, "terminal fills the available desktop width");
    assert.ok(firstSize.height >= workspace.height * .80, "terminal keeps the desktop rows visible");
    const inline = page.locator('[data-receipt-id="' + b.id + '"]');
    await inline.waitFor();
    assert.equal(await page.locator(".term-stamp").count(),3);
    await capture("default");
    await inline.click();
    await page.locator('[data-block-id="' + b.id + '"]').getByText(/build-42\.2/).waitFor();
    await click("term-blocks");
    stage = "typography";
    const original = await screen.locator(":scope > div").count();
    await key.focus();
    await page.keyboard.press("Control+=");
    await page.keyboard.press("Control+=");
    await page.waitForFunction(n => document.querySelector("#session-terminal .xterm-rows").childElementCount < n,original);
    assert.match(await field("term-type").textContent(),/18/);
    await click("term-type");
    // The settings popover is mounted under document.body. Its focused
    // zoom controls must not hand the keyboard back to browser page zoom.
    await field("term-larger").press("Control+=");
    await frame();
    assert.equal(await field("term-size-value").textContent(),"19 px");
    await field("term-larger").hover();
    await page.keyboard.down("Control");
    await page.mouse.wheel(0,120);
    await page.keyboard.up("Control");
    await field("term-size-value").filter({hasText:"18 px"}).waitFor();
    assert.equal(await field("term-size-value").textContent(),"18 px");
    await page.getByLabel("行距",{exact:true}).selectOption("1.15");
    await page.getByLabel("光标",{exact:true}).selectOption("bar");
    await page.getByLabel("配色",{exact:true}).selectOption("paper");
    await page.getByLabel("读屏优化").check();
    await inline.waitFor({state:"hidden"});
    await page.getByLabel("读屏优化").uncheck();
    await inline.waitFor();
    await capture("display");
    // Zooming all the way in and out should not lose the keyboard or
    // dismiss the menu when a window changes orientation at the limit.
    for (const [control,steps,expected,width] of [["term-larger",14,32,390],["term-smaller",22,10,1440]]) {
      await field(control).focus();
      for (let i=0; i<steps; ++i) await page.keyboard.press("Enter");
      assert.equal(await field(control).getAttribute("aria-disabled"),"true");
      await page.setViewportSize({width,height:760});
      await frame();
      assert.equal(await field(control).evaluate(el => document.activeElement === el),true);
      assert.equal(await field("term-size-value").textContent(),expected+" px");
    }
    await field("term-larger").focus();
    for (let i=0; i<8; ++i) await page.keyboard.press("Enter");
    await page.setViewportSize({width:390,height:760});
    await page.waitForFunction(() => {
      const panel = document.querySelector(".term-pop")?.getBoundingClientRect();
      return panel && panel.left >= 0 && panel.right <= innerWidth && panel.top >= 0 && panel.bottom <= innerHeight;
    });
    await page.keyboard.press("Escape");
    await page.setViewportSize({width:1440,height:900});
    await page.reload();
    await screen.getByText(/回读版本不匹配/).waitFor();
    assert.match(await field("term-type").textContent(),/18/);
    await click("term-type");
    await page.getByLabel("配色",{exact:true}).selectOption("graphite");
    await page.keyboard.press("Escape");
    await click("term-focus");
    const focused = await size();
    assert.ok(focused.width * focused.height >= 1440*900*.89, "focus area");
    await capture("focus");
    await click("term-focus");
    stage = "blocks";
    await click("term-blocks");
    const cards = page.locator(".term-block");
    await cards.nth(2).waitFor();
    assert.equal(await cards.count(),3);
    await cards.nth(1).locator(".term-block-toggle").click();
    await cards.nth(1).getByText(/build-42\.2/).waitFor();
    await capture("blocks");
    await button(cards.nth(1),"对比上次成功输出").click();
    const dialog = page.locator(".term-diff");
    await dialog.getByText(/build-42\.1/).waitFor();
    await dialog.getByText(/build-42\.2/).waitFor();
    await capture("compare");
    await page.keyboard.press("Escape");
    await cards.nth(1).locator("input").check();
    await cards.nth(2).locator("input").check();
    await button(field("term-block-group"),"保存为任务").click();
    await page.locator("dialog[open]").getByText("保存为常用任务",{exact:true}).first().waitFor();
    await page.keyboard.press("Escape");
    await button(field("term-block-group"),"取消选择").click();
    stage = "agent excerpt";
    await button(cards.nth(1),"让 Agent 分析").click();
    const agent = field("agent-run-dialog");
    await agent.getByText(/本机离线测试/).filter({visible:true}).first().waitFor();
    assert.ok(process.env.RMG_SMOKE_LOCAL_AGENT);
    assert.equal(await agent.locator("[data-agent-select]").inputValue(),process.env.RMG_SMOKE_LOCAL_AGENT);
    await button(agent,"预览发送内容").click();
    const selection = agent.locator("[data-agent-blocks]");
    await selection.filter({hasText:"build-42.2"}).waitFor();
    assert.doesNotMatch(await selection.innerText(),/build-42\.1|ti-check|回读版本不匹配/);
    await button(agent,"确认分析").click();
    await field("agent-result").getByText(/已查看所选记录/).waitFor();
    await agent.locator("header button").click();
    await agent.waitFor({state:"hidden"});
    assert.deepEqual(writes,[],"Agent analysis must never acquire control or write to the terminal");
    await button(cards.nth(1),"搜索此条输出").click();
    await field("term-query").fill("版本");
    await page.locator(".term-output-row").filter({hasText:"build-42.2"}).waitFor();
    assert.equal(await page.locator(".term-output-row").filter({hasText:"build-42.1"}).count(),0);
    await button(field("term-inspector"),"整个会话").click();
    stage = "search";
    await page.locator(".term-output-row").filter({hasText:"build-42.1"}).waitFor();
    await button(field("term-inspector"),"搜索选项").click();
    await page.getByLabel("正则",{exact:true}).check();
    await page.getByLabel("上下文",{exact:true}).selectOption("1");
    await page.getByLabel("排除行",{exact:true}).fill("加载");
    await field("term-query").fill("版本|ERROR");
    const hit = page.locator(".term-output-row").filter({hasText:"回读版本不匹配"});
    await hit.locator("mark").filter({hasText:"ERROR"}).waitFor();
    assert.deepEqual(await hit.locator("mark").allTextContents(),["ERROR","版本"]);
    await hit.locator("button").click();
    await hit.locator('[aria-pressed="true"]').waitFor();
    await capture("search");
    const marked = await cli("terminal","blocks",id);
    assert.equal(marked.bookmarks.length,1);
    await button(field("term-inspector"),"书签").click();
    await button(field("term-inspector"),"位置 " + marked.bookmarks[0]).click();
    await hit.waitFor();
    await button(field("term-inspector"),"时间线").click();
    await page.locator(".term-event").first().waitFor();
    await button(field("term-inspector"),"关闭终端记录").click();
    // The DOM changes before the manager receives the visible-pane hint.
    // Wait for that exact report, without retrying look or accepting another pane.
    const showPanes = async (action,main,other=undefined) => {
      const [ack] = await Promise.all([
        page.waitForResponse(response => {
          if (new URL(response.url()).pathname !== "/ui/api/sessions/view" || response.request().method() !== "POST") return false;
          const view = response.request().postDataJSON();
          return view.id === main && view.peer_id === other;
        }),
        action()
      ]);
      assert.ok(ack.ok(),"The manager must acknowledge the visible terminal selection");
    };
    stage = "split";
    await showPanes(() => click("term-split"),id,peer);
    await page.locator("#term-peer .xterm-rows").getByText("TELNET-READY",{exact:false}).waitFor();
    const views = await cli(2,"look");
    assert.equal(views.state,"selection_required","a split view must not suggest the wrong device");
    assert.equal(views.output,undefined);
    assert.equal((await cli("look","--session",id)).session_id,id);
    const paneSizes = () => page.evaluate(() => ["session-terminal","term-peer-host"].map(id =>
      parseFloat(getComputedStyle(document.querySelector("#"+id+" .xterm-rows")).fontSize)));
    const paneFonts = await paneSizes();
    assert.deepEqual(paneFonts,[18,18]);
    await field("term-peer-host").hover();
    await page.keyboard.down("Control");
    await page.mouse.wheel(0,-120);
    await page.keyboard.up("Control");
    await frame();
    assert.deepEqual(await paneSizes(),[18,19], "Zooming a read-only pane must leave the main grid alone");
    await key.press("Control+-");
    await frame();
    assert.deepEqual(await paneSizes(),[17,19]);
    await key.press("Control+=");
    await frame();
    assert.deepEqual(await paneSizes(),[18,19]);
    const sep = await field("term-divider").boundingBox();
    await page.mouse.move(sep.x+3,sep.y+18); await page.mouse.down();
    await page.mouse.move(sep.x+145,sep.y+18,{steps:14}); await page.mouse.up();
    assert.ok(Number(await field("term-divider").getAttribute("aria-valuenow")) > 54);
    await capture("split");
    await fit(692,340);
    await page.waitForFunction(() => document.getElementById("term-divider").getAttribute("aria-orientation") === "vertical");
    await field("term-divider").focus();
    for (let i=0; i<8; i++) await page.keyboard.press("ArrowRight");
    assert.ok((await field("term-peer").boundingBox()).width >= 220);
    assert.ok((await field("term-peer-header").boundingBox()).height < 50);
    await capture("compact-split");
    await click("term-search");
    await button(field("term-inspector"),"搜索选项").click();
    await field("term-query").fill("版本");
    await page.locator(".term-output-row mark").nth(2).waitFor();
    const sheet = page.locator(".term-inspector-sheet:modal");
    await sheet.waitFor();
    assert.ok((await sheet.locator(".term-lines").boundingBox()).height >= 90);
    await capture("compact-search");
    await context.grantPermissions(["clipboard-read","clipboard-write"],{origin});
    await button(sheet,"复制当前结果").click();
    await sheet.locator("#term-toast").filter({hasText:"已复制"}).waitFor();
    assert.match(await page.evaluate(() => navigator.clipboard.readText()),/版本/);
    await field("term-query").focus();
    await fit(320,568);
    assert.ok((await field("term-peer-host").boundingBox()).height >= 72);
    assert.equal(await field("term-query").inputValue(),"版本");
    await fit(1440,900);
    await sheet.waitFor({state:"hidden"});
    await field("term-query").and(page.locator(":focus")).waitFor();
    await page.keyboard.press("Escape");
    await field("term-divider").press("Enter");
    await click("term-axis");
    assert.equal(await field("term-divider").getAttribute("aria-orientation"),"horizontal");
    await showPanes(() => field("term-peer-name").dblclick(),peer);
    assert.ok(await field("session-terminal").isHidden());
    await page.locator(".term-observation:modal #term-peer-host").waitFor();
    assert.equal((await cli("look")).session_id,peer);
    // Clicking the gutter in a maximized observer must not leak the keyboard
    // into the covered main pane, or turn the shortcut into browser zoom.
    await field("term-peer-host").click({position:{x:4,y:4}});
    assert(await field("term-peer-host").locator("textarea").evaluate(el => el === document.activeElement && el.readOnly));
    await page.keyboard.press("Shift+Escape");
    await page.locator(".term-observation:modal #term-max:focus").waitFor();
    await field("term-peer-host").click({position:{x:4,y:4}});
    await page.keyboard.press("Control+=");
    await frame();
    assert.equal((await paneSizes())[1],20);
    await page.keyboard.press("Control+0");
    await frame();
    assert.equal((await paneSizes())[1],16);
    await page.keyboard.type("blocked-input");
    await showPanes(() => page.keyboard.press("Escape"),id,peer);
    await field("session-terminal").waitFor();
    assert.deepEqual(await paneSizes(),[18,16]);
    assert.equal(await field("term-max").evaluate(el => document.activeElement === el),true);
    await page.keyboard.press("Control+=");
    await frame();
    assert.deepEqual(await paneSizes(),[18,17],"After restoring, zoom must stay on the observer");
    assert.equal((await cli(2,"look")).state,"selection_required");
    await click("term-max");
    await click("term-max");
    await click("term-swap");
    await screen.getByText("TELNET-READY",{exact:false}).waitFor();
    await click("term-swap");
    await screen.getByText(/回读版本不匹配/).waitFor();
    await showPanes(() => click("term-unsplit"),id);
    assert.equal((await cli("look")).session_id,id);
    await tab.click({button:"right"});
    await button(page.locator(".term-pop"),"固定标签").click();
    await tab.press("F2");
    await page.getByLabel("本机标签名称").fill("验证台");
    await page.getByLabel("本机标签名称").press("Enter");
    await tab.filter({hasText:"验证台"}).waitFor();
    stage = "window";
    await click("term-more");
    const childOpened = page.waitForEvent("popup");
    await button(page.locator(".term-pop"),"在新窗口打开").click();
    const child = await childOpened;
    await child.locator("#session-terminal .xterm-rows").getByText(/回读版本不匹配/).waitFor();
    assert.equal(await child.evaluate(() => !window.opener && !location.hash),true);
    assert.equal(await child.locator("#session-release").isVisible(),false);
    await child.locator("body.term-focused").waitFor();
    await child.close();
    await page.bringToFront();
    assert.deepEqual(writes,[],"A reader must never submit input, resize or claim");
    stage = "palette";
    await page.keyboard.press("Control+Shift+P");
    await page.locator(".term-palette input").fill("验证台");
    await page.locator(".term-palette .term-results").getByText(/验证台/).waitFor();
    await page.locator(".term-palette input").press("Escape");
    await page.locator(".term-palette").waitFor({state:"hidden"});
    await page.keyboard.press("Control+Shift+P");
    await page.locator(".term-palette input").fill("写命令");
    await page.locator(".term-palette input").press("Enter");
    const warnsBeforeClose = () => page.evaluate(() =>
      !window.dispatchEvent(new Event("beforeunload",{cancelable:true})));
    assert.equal(await warnsBeforeClose(),false);
    await field("term-command").fill("ctp");
    assert.equal(await warnsBeforeClose(),true);
    await page.locator(".term-ghost").filter({hasText:"-check --version"}).waitFor();
    await field("term-command").press("Tab");
    assert.equal(await field("term-command").inputValue(),"ctp-check --version");
    await other.click();
    await screen.getByText("TELNET-READY",{exact:false}).waitFor();
    assert.equal(await warnsBeforeClose(),true,"A background draft needs the same protection");
    await tab.click();
    await screen.getByText(/回读版本不匹配/).waitFor();
    await click("term-compose");
    assert.equal(await field("term-command").inputValue(),"ctp-check --version");
    await field("term-command").fill("first\nsecond\nthird");
    await frame();
    const draftArea = await size();
    await field("term-command").press("Control+=");
    await frame();
    assert.deepEqual(await size(),draftArea,"Zoom must not grow a multi-line draft or shrink the terminal");
    await field("term-command").press("Control+-");
    await frame();
    assert.equal(await field("term-command").inputValue(),"first\nsecond\nthird");
    await field("term-command").fill("");
    assert.equal(await warnsBeforeClose(),false,"Clearing the restored draft must remove its warning");
    await field("term-command").press("Escape");
    await click("session-claim");
    await field("session-owner").getByText("你正在操作",{exact:true}).waitFor();
    assert.equal(await field("session-feedback").isVisible(),false,"owner label should be sufficient for a clean claim");
    stage = "paste";
    await page.waitForFunction(() => !document.querySelector("#session-release").disabled);
    await field("session-terminal-grid").click();
    await key.focus();
    await page.evaluate(() => navigator.clipboard.writeText("PASSWORD=example-not-a-real-secret"));
    await page.keyboard.press("Control+v");
    await field("term-toast").filter({hasText:"疑似凭据"}).waitFor();
    assert.equal(await field("term-command").isVisible(),false);
    assert.equal(writes.includes("input"),false);
    await page.evaluate(() => {
      document.addEventListener("paste",event => { window.trustedPaste = event.isTrusted; },{once:true,capture:true});
    });
    await page.evaluate(() => navigator.clipboard.writeText("must-not-send\nsecond line\n"));
    await page.keyboard.press("Control+v");
    await field("term-command").waitFor();
    assert.equal(await page.evaluate(() => window.trustedPaste),true);
    assert.equal(await field("term-command").inputValue(),"must-not-send\nsecond line");
    assert.equal(writes.includes("input"),false);
    await field("term-command").fill("native-framed");
    await capture("editor");
    stage = "recovery";
    let replies = 0;
    let finish;
    const blocked = new Promise(resolve => { finish = resolve; });
    await page.route("**/sessions/*/exec",async route => {
      const response = await route.fetch();
      replies++;
      assert.ok(response.ok());
      await blocked;
      await route.abort();
    },{times:1});
    if (!await field("term-run").isVisible()) {
      await button(field("term-editor"),"启用命令回执").click();
      await click("action-confirm");
      await field("term-run").waitFor();
    }
    await field("term-command").press("Control+Enter");
    await screen.getByText(/FRAMED REAL OUTPUT/).waitFor();
    const humanStamp = page.locator(".term-stamp[data-tone='succeeded'][title*='控制台']");
    await humanStamp.first().waitFor();
    await field("term-recovery").waitFor();
    await click("session-options-open");
    assert.equal(await field("session-send").isDisabled(),true);
    assert.equal(await field("prepare-submit").isDisabled(),true);
    await click("session-options-close");
    assert.equal(await field("session-release").isDisabled(),true);
    await field("session-terminal-grid").click();
    await page.keyboard.type("blocked-input");
    assert.equal(writes.includes("input"),false);
    let hold = true;
    await page.route("**/sessions/*/commands/*",route => hold ? route.abort() : route.continue());
    finish();
    await button(field("term-recovery"),"停止查询").waitFor();
    assert.ok(await page.evaluate(() => sessionStorage.getItem("rmg.terminal.editor-receipts") !== null));
    hold = false;
    assert.equal(await warnsBeforeClose(),false,"A saved receipt alone must not block recovery");
    await page.reload();
    await screen.getByText(/FRAMED REAL OUTPUT/).waitFor();
    await page.waitForFunction(() => !sessionStorage.getItem("rmg.terminal.editor-receipts"));
    await humanStamp.first().waitFor();
    assert.equal(await humanStamp.count(),1,"One command retains one inline receipt after recovery");
    assert.equal(replies,1);
    assert.ok(!(await page.evaluate(() => JSON.stringify([sessionStorage,localStorage]))).includes("must-not-send"));
    if (!await field("session-release").isVisible()) await click("session-claim");
    await field("session-owner").getByText("你正在操作",{exact:true}).waitFor();
    stage = "repeat editor";
    await click("term-compose");
    const edit = field("term-command");
    const dispatched = () => writes.filter(action => action === "exec" || action === "input" || action === "write").length;
    const beforeReview = dispatched();
    await edit.fill("rm should-stay-local");
    await page.locator("#term-run:enabled").waitFor();
    await edit.press("Control+Enter");
    await field("action-title").filter({hasText:"执行这条命令"}).waitFor();
    await page.keyboard.press("Escape");
    assert.equal(await edit.inputValue(),"rm should-stay-local");
    assert.equal(dispatched(),beforeReview,"Cancelling a risky command must not send any input");
    await edit.fill("check-first");
    await edit.press("Control+Enter");
    await screen.getByText("FIRST RECEIPT",{exact:false}).waitFor();
    await field("term-editor-note").filter({hasText:"成功"}).waitFor();
    assert.ok(await edit.evaluate(node => document.activeElement === node));
    await edit.fill("check-f");
    await page.locator(".term-ghost").filter({hasText:"irst"}).waitFor();
    await edit.fill("original draft");
    await edit.press("ArrowUp");
    assert.equal(await edit.inputValue(),"check-first");
    await edit.press("ArrowDown");
    assert.equal(await edit.inputValue(),"original draft");
    await edit.fill("check-second");
    await edit.press("Control+Enter");
    await screen.getByText("SECOND RECEIPT",{exact:false}).waitFor();
    await field("term-editor-note").filter({hasText:"成功"}).waitFor();
    await edit.fill("echo 中文验证\nprintf 'ready'\nfirst\nsecond\nthird\nlast");
    for (const [width,height] of [[320,568],[375,398],[640,360],[390,820]]) {
      await fit(width,height);
      const action = await field("term-run").boundingBox();
      assert.ok(action && action.y > 0 && action.y+action.height <= height,"Visible submit action in short editor");
      await page.waitForFunction(() => {
        const item = document.querySelector("#term-run");
        const rect = item.getBoundingClientRect();
        return item.contains(document.elementFromPoint(rect.left+rect.width/2,rect.top+rect.height/2));
      });
    }
    await edit.press("Escape");
    assert.equal(await field("term-toast").isVisible(),false);
    stage = "responsive";
    await page.emulateMedia({reducedMotion:"reduce",colorScheme:"dark"});
    for (const [width,height] of [[568,320],[667,375]]) {
      await page.setViewportSize({width,height});
      await page.keyboard.press("Control+Shift+P");
      const palette = page.locator(".term-palette[open]");
      await palette.locator("input").press("ArrowUp");
      await frame();
      assert.ok(await palette.evaluate(el => {
        const rect = el.getBoundingClientRect(), results = el.querySelector(".term-results");
        return rect.top >= 0 && rect.bottom <= innerHeight - 4 && el.scrollHeight <= el.clientHeight + 1 &&
          results.clientHeight > 60 && results.scrollHeight > results.clientHeight;
      }),"Keep the palette and search box in view in landscape");
      await page.keyboard.press("Escape");
      await palette.waitFor({state:"hidden"});
    }
    for (const [width,height] of [[1660,980],[915,730],[768,1024],[390,844],[320,680],[720,390],[1440,900]]) {
      await fit(width,height);
      await capture("fit-" + width);
      assert.equal(await field("session-terminal").evaluate(item => item.textContent.includes("\uFFFD")),false);
    }
    await click("term-blocks");
    await page.locator(".term-block").first().waitFor();
    await page.waitForFunction(() => !document.getAnimations().some(animation => animation.playState === "running"));
    await click("term-blocks");
    stage = "live-output";
    await click("term-search");
    const lines = page.locator(".term-output-row");
    await lines.filter({hasText:"FRAMED REAL OUTPUT"}).waitFor();
    await button(field("term-inspector"),"暂停跟随").click();
    await field("session-terminal-grid").click();
    await page.keyboard.type("log-fixture");
    await page.keyboard.press("Enter");
    await screen.getByText(/TRACE-DONE/).waitFor({timeout:18000});
    assert.equal(await lines.filter({hasText:"TRACE-DONE"}).count(),0);
    await button(field("term-inspector"),"跟随最新输出").click();
    await lines.filter({hasText:"TRACE-DONE"}).waitFor();
    const tailLines = await lines.allTextContents();
    await button(field("term-inspector"),"上一页").click();
    await lines.filter({hasText:"TRACE-11700"}).waitFor();
    assert.equal(await lines.filter({hasText:"TRACE-DONE"}).count(),0);
    await button(field("term-inspector"),"继续搜索").click();
    await lines.filter({hasText:"TRACE-DONE"}).waitFor();
    assert.deepEqual(await lines.allTextContents(),tailLines);
    await field("term-query").fill("TRACE-");
    await lines.filter({hasText:"TRACE-00000"}).waitFor();
    await button(field("term-inspector"),"继续搜索").click();
    await lines.filter({hasText:"TRACE-00180"}).waitFor();
    await button(field("term-inspector"),"上一页").click();
    await lines.filter({hasText:"TRACE-00000"}).waitFor();
    await field("term-query").fill("TRACE-11999");
    await lines.filter({hasText:"TRACE-11999"}).waitFor();
    await field("term-query").fill("");
    await lines.filter({hasText:"TRACE-DONE"}).waitFor();
    await field("session-terminal-grid").click();
    await page.keyboard.type("scroll-more");
    await page.keyboard.press("Enter");
    await lines.filter({hasText:"SCROLL-GREEN"}).waitFor();
    assert.ok((await lines.count()) <= 180);
    await click("term-search");
    await screen.getByText(/SCROLL-GREEN/).waitFor();
    stage = "long-scrollback";
    await click("term-split");
    await page.locator("#term-peer .xterm-rows").getByText("TELNET-READY",{exact:false}).waitFor();
    const boundary = await field("term-divider").boundingBox();
    const horizontal = boundary.width > boundary.height;
    const x = boundary.x + boundary.width / 2, y = boundary.y + boundary.height / 2;
    await page.mouse.move(x,y); await page.mouse.down();
    await page.evaluate(() => {
      const samples = window.frameSamples = [];
      let last;
      function sample(t) {
        if (last) samples.push(t-last);
        last = t;
        window.frameToken = requestAnimationFrame(sample);
      }
      window.frameToken = requestAnimationFrame(sample);
    });
    for (let i=1; i<=60; ++i) {
      const delta = 92*Math.sin(i*Math.PI/30);
      await page.mouse.move(x+(horizontal?0:delta),y+(horizontal?delta:0));
    }
    await page.mouse.up();
    const perf = await page.evaluate(() => {
      cancelAnimationFrame(window.frameToken);
      const times = window.frameSamples.sort((a,b) => a-b);
      const percentile = p => Number(times[Math.floor(times.length*p)]?.toFixed(1));
      return {frames:times.length,p50:percentile(.50),p95:percentile(.95),max:percentile(.999),
        slow:times.filter(t => t>34).length,
        rows:document.querySelectorAll("#term-stage .xterm-rows > div").length};
    });
    console.log("Resize with 12,000 lines, sampled frame times in ms",JSON.stringify(perf));
    assert.ok(perf.frames >= 20 && perf.rows < 250);
    await click("term-unsplit");
    await screen.getByText(/SCROLL-GREEN/).waitFor();
    await capture("long");
    assert.deepEqual(await page.evaluate(() => window.fixtureViolations),[]);
    assert.deepEqual(remote,[]);
    assert.deepEqual(errors,[]);
    console.log("Terminal workspace passed. Views, typography, split, receipts, search, comparison, handoff and mobile verified.");
  } catch (error) {
    await capture("failure").catch(() => {});
    await evidence().catch(() => {});
    throw error;
  } finally { await browser.close(); }
}
main().catch(error => {
  const safe = String(error.stack || error).replace(/https?:\/\/[^\s)"']+/g,"[local]").slice(0,950);
  console.error("Terminal workspace stage " + stage,safe);
  process.exitCode = 1;
});
