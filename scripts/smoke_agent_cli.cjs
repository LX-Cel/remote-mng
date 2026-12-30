"use strict";
// No injected fixtures in the browser. Save through the regular editor and read back via the manager.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "./browser/node_modules/playwright");
const options = JSON.parse(fs.readFileSync(0, "utf8"));
const evidence = name => path.join(options.evidence, name);
const records = [];
let stage = "open", browser, page;
async function check() {
  browser = await chromium.launch({headless:true});
  page = await browser.newPage({viewport:{width:1270,height:920}});
  const errors = [];
  page.on("pageerror", e => errors.push(e.name));
  page.setDefaultTimeout(9000);
  const origin = "http://127.0.0.1:" + options.port;
  await page.route("**/*", route => new URL(route.request().url()).origin === origin ? route.continue() : route.abort());
  await page.goto(origin + "/ui/#token=" + options.token);
  const api = (route,body) => page.evaluate(([url,b]) =>
    window.rmgDashboard.api(url,b ? "POST" : "GET",b), [route,body]);
  const flows = async () => (await api("workflows/list",{})).workflows;
  const panel = page.locator("#workflow-space");
  const button = name => panel.getByRole("button",{name,exact:true});
  const shot = name => page.screenshot({path:evidence(name+".png"),animations:"disabled"});
  const output = async id => (await api("agent-runs/"+id)).output;
  async function waitOutput(id, regex) {
    for(let i=0;i<120;i++) {
      const text=(await output(id)).replace(/\x1b\[[0-?]*[ -/]*[@-~]/g,"").replace(/\s/g,"");
      if (regex.test(text)) return text;
      if (i===25) console.log("waiting",regex.source,"screen",text.length,"exit",/exit/.test(text),"trust",/trust/.test(text));
      await page.waitForTimeout(200);
    }
    throw new Error("Missing expected prompt");
  }
  const startResponse = () => page.waitForResponse(r =>
    r.url().endsWith("/api/agent-runs") && r.request().method()==="POST");
  const setWidth = async (width,height) => {
    await page.setViewportSize({width,height});
    await page.waitForTimeout(300);
    assert(await page.evaluate(()=>[document.documentElement, ...document.querySelectorAll("dialog[open], dialog[open] .ac-content")]
      .every(node=>node.scrollWidth<=node.clientWidth+1)));
  };
  const manage = async row => {
    const toggle = row.locator('[data-agent-action="manage"]');
    if (await toggle.getAttribute("aria-expanded") !== "true") await toggle.click();
    await row.locator(".ac-management").waitFor();
  };
  const verifyReply = async row => {
    await manage(row);
    await row.locator('[data-agent-action="test"]').click();
  };
  const closeResult = async () => {
    await page.locator("#agent-run-dialog header button").click();
    await page.locator("#agent-run-dialog").waitFor({state:"hidden"});
  };
  const mainRow = page.locator(options.real ? '[data-agent-profile="claude"]' : '[data-agent-profile^="custom-"]').first();
  const add = async command => {
    await page.locator("#agent-cli-add").click();
    assert(await page.locator("#agent-cli-command").evaluate(input=>input===document.activeElement));
    assert(await page.locator("#agent-cli-save").isDisabled());
    assert(await page.locator("#agent-cli-name").isHidden());
    const top = () => page.locator("#agent-cli-command").evaluate(node=>node.offsetParent.offsetTop + node.offsetTop);
    const before = await top();
    await page.fill("#agent-cli-command",command);
    await page.waitForSelector("#agent-cli-save:enabled");
    await page.focus("#agent-cli-command");
    await page.keyboard.down("Enter");
    await page.keyboard.down("Enter");
    await page.keyboard.up("Enter");
    assert.ok(await page.locator("#agent-cli-detection:focus").isVisible());
    assert.ok(await page.locator("#agent-cli-save").isVisible());
    if (command === "codeagent" && process.platform === "win32") assert(Math.abs(await top()-before)<2);
    assert.equal(await page.inputValue("#agent-cli-mode"),"interactive");
    assert.equal(await page.inputValue("#agent-cli-name"),"");
  };
  const save = async () => {
    await page.click("#agent-cli-save");
    await page.locator("#agent-cli-editor").waitFor({state:"hidden"});
  };
  const ready = async run => {
    const tty=page.locator("#agent-terminal textarea");
    await tty.waitFor({state:"attached"});
    if (!options.real) {
      await waitOutput(run.id,/CODEAGENT_READY/);
      await page.locator("#agent-terminal .xterm-rows").getByText("中文终端已就绪",{exact:false}).first().waitFor();
      return;
    }
    // Only the sterile, dedicated temporary work directory just created by this test.
    const text=await waitOutput(run.id,/trustthisfolder|shift\+tabtocycle|foragents|forshortcuts/i);
    if (/trustthisfolder/i.test(text)) {
      // Claude versions differ in order and numbering. Check the live selection,
      // never an old highlighted line in the raw terminal transcript.
      const screen = () => document.querySelector("#agent-terminal .xterm-rows").textContent.replace(/\s/g,"");
      await page.waitForFunction(() => {
        const view = document.querySelector("#agent-terminal .xterm-rows").textContent.replace(/\s/g,"");
        return /rmg-agent-[\w-]+[\\/]workspace/i.test(view) && /Yes,Itrustthisfolder/i.test(view) &&
          /No,exit/i.test(view) && /❯(?:\d+\.)?(?:Yes,Itrustthisfolder|No,exit)/i.test(view);
      });
      // The CLI can paint its trust chooser before it enables key handling.
      await page.waitForTimeout(1200);
      const current = await page.evaluate(screen);
      await shot(run.intent+"-trust-dialog");
      await tty.focus();
      if (/❯(?:\d+\.)?No,exit/i.test(current)) {
        await page.keyboard.press(/No,exit.*Yes,Itrustthisfolder/i.test(current) ? "ArrowDown" : "ArrowUp");
      }
      await page.waitForFunction(() => /❯(?:\d+\.)?Yes,Itrustthisfolder/i.test(
        document.querySelector("#agent-terminal .xterm-rows").textContent.replace(/\s/g,"")));
      await page.waitForTimeout(300);
      await shot(run.intent+"-trust-selected");
      await page.keyboard.press("Enter");
    }
    await waitOutput(run.id,/shift\+tabtocycle|foragents|forshortcuts/i);
  };
  stage = "initial";
  assert.equal((await flows()).length,0);
  const modes=options.mode==="both" ? ["batch","interactive"] : [options.mode];
  if (!options.real || options.checksOnly) {
    await page.locator('[data-view="settings"]').click();
    await page.waitForSelector("#agent-cli-list > *");
  }
  if (!options.real) {
    stage = "custom profile";
    await page.locator("#agent-cli-add").click();
    await page.fill("#agent-cli-command","temporary");
    await page.keyboard.press("Escape");
    await page.locator("#action-cancel").click();
    assert.equal(await page.inputValue("#agent-cli-command"),"temporary");
    await page.fill("#agent-cli-command","");
    await page.keyboard.press("Escape");
    await page.locator("#agent-cli-editor").waitFor({state:"hidden"});
    await add("codeagent");
    assert(await page.isChecked("#agent-cli-default"));
    await shot("add-command");
    await setWidth(390,844);
    await shot("mobile-command");
    await page.emulateMedia({colorScheme:"dark",reducedMotion:"reduce"});
    await page.click("#agent-cli-more");
    await setWidth(360,780);
    assert.equal(await page.locator("#agent-cli-editor").evaluate(node=>node.getAnimations({subtree:true}).length),0);
    await shot("mobile-command-detail-dark");
    await page.click("#agent-cli-more");
    await page.emulateMedia({colorScheme:"light",reducedMotion:"no-preference"});
    await setWidth(1270,920);
    // A failed save cannot dispose of the draft, even if Escape arrives mid-write.
    const intercepted = new Promise(resolve => page.route("**/ui/api/agent-cli/save", resolve, {times:1}));
    await page.click("#agent-cli-save");
    const held = await intercepted;
    await page.keyboard.press("Escape");
    assert.ok(await page.locator("#agent-cli-editor[open]").isVisible());
    await held.fulfill({status:409, json:{ok:false, error:{message:"模拟保存失败"}}});
    await page.waitForSelector("#agent-cli-save:enabled");
    assert.equal(await page.inputValue("#agent-cli-command"),"codeagent");
    await save();
    const list=await api("agent-cli");
    const profile=list.profiles.find(p=>p.command==="codeagent");
    assert.equal(list.default_id,profile.id);
    assert.equal(profile.mode,"interactive");
    assert.equal(profile.name,"codeagent");
    assert.deepEqual(profile.env_names,[]);
    assert.equal(profile.cwd,"");
    assert.equal(profile.interactive_args,"");
    assert.equal(profile.batch_args,"");
    assert.equal(profile.use_shell,Boolean(profile.shell));
    if(profile.use_shell) {
      assert(profile.launcher.endsWith("/bin/codeagent"));
      assert(profile.target.endsWith("/codeagentcli/codeagent"));
      assert.equal(profile.argv[0],profile.launcher);
    }
  }
  const profiles=(await api("agent-cli")).profiles;
  const profile=profiles.find(p=>options.real ? p.id==="claude" : p.name==="codeagent");
  assert(profile?.available);
  const checks=[], recovery={};
  if (!options.real || options.checksOnly) {
    assert(!profile.launched && !profile.verified);
    stage = "test startup";
    const started=startResponse();
    await manage(mainRow);
    await mainRow.locator('[data-agent-action="launch"]').click();
    const run=(await (await started).json()).result;
    assert.equal(run.intent,"launch");
    await ready(run);
    assert.equal(await page.locator("#agent-send").count(),0);
    if (!options.real) {
      const state=page.locator("#agent-run-dialog .ac-pill");
      await state.getByText("等待确认",{exact:true}).waitFor();
      // Polling an unchanged stream should not restart motion or re-announce the same text.
      const mutations=await state.evaluate(async element=>{
        let total=0;
        const observer=new MutationObserver(records=>total+=records.length);
        observer.observe(element,{subtree:true,childList:true,characterData:true,attributes:true});
        await new Promise(resolve=>setTimeout(resolve,520));
        observer.disconnect();
        return total;
      });
      assert.equal(mutations,0);
    }
    await shot("test-startup");
    await page.click("#agent-launched");
    await page.waitForSelector("#agent-result");
    assert((await page.locator("#agent-result").innerText()).includes("已确认启动"));
    const checked=(await api("agent-cli")).profiles.find(p=>p.id===profile.id);
    assert(checked.launched && !checked.verified);
    const launched=await api("agent-runs/"+run.id);
    assert.equal(launched.state,"succeeded");
    assert.equal(launched.sent,false);
    checks.push({intent:launched.intent,mode:launched.mode,state:launched.state,sent:launched.sent});
    if (!options.real) {
      await page.locator("#agent-run-dialog").getByRole("button",{name:"验证回传",exact:true}).click();
      await page.waitForSelector("#agent-confirm");
      assert.equal((await api("agent-runs")).runs.length,1);
    }
    console.log("startup confirmed, no request sent");
    await closeResult();
    for (const mode of modes) {
      stage="verify return "+mode;
      await verifyReply(mainRow);
      if (profile.mode!==mode) await page.click('[data-agent-switch="'+mode+'"]');
      await page.waitForSelector("#agent-confirm");
      const response=startResponse();
      await page.click("#agent-confirm");
      const task=(await (await response).json()).result;
      assert.equal(task.intent,"test");
      assert.equal(task.mode,mode);
      if(mode==="interactive") {
        await ready(task);
        assert.equal((await api("agent-runs/"+task.id)).sent,false);
        await page.click("#agent-send");
      }
      await page.locator("#agent-result").waitFor({timeout:125000});
      const result=await api("agent-runs/"+task.id);
      console.log("verified return",mode,result.state,result.result?.kind,result.error||"");
      await shot("verify-"+mode);
      assert.equal(result.state,"succeeded");
      assert.equal(result.result.kind,"analysis");
      assert((await page.locator("#agent-result").innerText()).includes("回传验证通过"));
      assert((await api("agent-cli")).profiles.find(p=>p.id===profile.id).verified_modes.includes(mode));
      checks.push({intent:result.intent,mode,state:result.state,kind:result.result.kind});
      await closeResult();
    }
    assert.equal((await flows()).length,0);
  }
  function finish() {
    assert.deepEqual(errors,[]);
    fs.writeFileSync(evidence("result.json"),JSON.stringify({agent:profile.name,checks,records,recovery,errors},null,2));
    console.log("passed",modes.join(","));
  }
  if (options.checksOnly) return finish();
  if (!options.real) {
    stage="optional probe";
    await manage(mainRow);
    await mainRow.locator('[data-agent-action="edit"]').focus();
    await page.keyboard.press("Escape");
    await mainRow.getByRole("button",{name:"管理 codeagent",exact:true}).and(page.locator(":focus")).waitFor();
    assert(await mainRow.locator(".ac-management").isHidden());
    await manage(mainRow);
    await page.click("#agent-cli-refresh");
    await page.waitForSelector("#agent-cli-refresh:enabled");
    assert(await mainRow.locator('[data-agent-action="edit"]').isVisible());
    await mainRow.locator('[data-agent-action="edit"]').click();
    await page.click("#agent-cli-more");
    await page.click("#agent-cli-probe");
    await page.getByRole("button",{name:"运行并读取帮助",exact:true}).click();
    await page.waitForFunction(()=>document.querySelector("#agent-cli-args")?.value.includes("{prompt}"));
    await page.selectOption("#agent-cli-mode","interactive");
    assert.equal(await page.inputValue("#agent-cli-args"),"");
    await save();
  }
  await page.locator('[data-view="operations"]').click();
  for (const mode of modes) {
    const editing = records.length>0;
    stage = "compose "+mode;
    if (!editing) await button("让 Agent 创建").first().click();
    else {
      await page.click("#refresh-workspace");
      await page.locator("#refresh-workspace:enabled").waitFor();
      assert.equal(await panel.locator("#wf-current-title").innerText(),records[0].name);
      assert.equal(await panel.locator("[data-wf-use]:visible").count(),0);
      await button("更多操作").click();
      await button("让 Agent 修改").click();
    }
    await panel.getByRole("textbox").first().fill(editing ?
      "仅把原任务的名称改成“核对设备信息”，其余内容保持原样。" :
      "新建一个名为“查看磁盘空间”的任务，在一台 Linux 设备上只执行 df -h，设备在运行前选择。");
    const picker=panel.locator("[data-agent-select]"), callMode=panel.locator("[data-agent-mode]");
    await page.waitForFunction(()=>document.querySelector("[data-agent-select]")?.options.length);
    if(!options.real) {
      assert.equal(await picker.inputValue(),profile.id);
      assert(await picker.isHidden() && await callMode.isHidden());
      if (!editing) await shot("compose-default");
    }
    if(await picker.inputValue()!==profile.id) {
      if(await picker.isHidden()) await panel.locator("[data-agent-change]").click();
      await picker.selectOption(profile.id);
    }
    if(await callMode.inputValue()!==mode) {
      if(await callMode.isHidden()) await panel.locator("[data-agent-change]").click();
      await callMode.selectOption(mode);
    }
    await panel.locator("[data-agent-preview]").click();
    await page.locator("#agent-confirm").waitFor();
    if (!options.real) {
      const summary = await page.locator("#agent-run-dialog .ac-box").first().innerText();
      assert(summary.includes("启动命令  codeagent") && !summary.includes("node.exe"));
      if (!editing) {
        const goal = panel.getByRole("textbox").first();
        const text = await goal.inputValue();
        await page.getByRole("button",{name:"返回修改",exact:true}).click();
        await page.locator("#agent-run-dialog").waitFor({state:"hidden"});
        assert(await goal.evaluate(node=>node===document.activeElement));
        assert.equal(await goal.inputValue(),text);
        assert.equal(await callMode.inputValue(),mode);
        await panel.locator("[data-agent-preview]").click();
        await page.locator("#agent-confirm").waitFor();
      }
    }
    await shot(mode+"-preview");
    stage="confirm "+mode;
    const started=startResponse();
    await page.click("#agent-confirm");
    const run=(await (await started).json()).result;
    assert.equal(run.mode,mode);
    if(mode==="interactive") {
      stage="interactive ready";
      await ready(run);
      await page.setViewportSize({width:910,height:800});
      await page.waitForTimeout(500);
      await page.setViewportSize({width:1270,height:920});
      await page.waitForTimeout(500);
      await shot("interactive-session");
      stage="send once";
      assert.equal((await api("agent-runs/"+run.id)).sent,false);
      await page.click("#agent-send");
    }
    stage="result "+mode;
    await page.locator("#agent-result").waitFor({timeout:125000});
    const final=await api("agent-runs/"+run.id);
    console.log(mode,final.state,final.result?.kind,final.error||"");
    assert.equal(final.state,"succeeded");
    assert.equal(final.result.kind,"draft");
    await shot(mode+"-draft");
    const doc=final.result.definition;
    assert.equal(doc.name,editing?"核对设备信息":"查看磁盘空间");
    assert.equal(doc.steps[0].action,"df -h");
    assert.equal(doc.steps.length,1);
    if (editing) assert.equal((await flows())[0].revision,1);
    else assert.equal((await flows()).length,0);
    stage="save "+mode;
    const saved=page.waitForResponse(r=>r.url().endsWith("/workflows/save"));
    if (options.real || mode==="batch") await page.click("#agent-save");
    else {
      await page.click("#agent-adopt");
      await panel.getByLabel("工作流名称",{exact:true}).waitFor();
      await button("保存工作流").click();
    }
    assert.equal((await (await saved).json()).ok,true);
    await button("核对运行").waitFor();
    const list=await flows();
    assert.equal(list.length,1);
    if (editing) assert.equal(list[0].id,records[0].workflow);
    const full=await api("workflows/get",{id:list[0].id});
    assert.equal(full.definition.steps[0].action,"df -h");
    assert.equal(full.definition.name,doc.name);
    assert.equal(full.revision,editing?2:1);
    records.push({mode,workflow:full.id,revision:full.revision,name:full.definition.name,kind:final.result.kind});
  }
  if (!options.real) {
    stage="startup exit 126";
    await page.locator('[data-view="settings"]').click();
    await mainRow.waitFor();
    if (records.some(record => record.revision === 2)) {
      stage = "late workflow response after changing requirements";
      await page.click("#agent-cli-history");
      const edit = page.locator("#agent-history .ac-profile").filter({hasText:"修改常用任务"}).first();
      const held = new Promise(resolve => page.route("**/ui/api/workflows/get", resolve, {times:1}));
      await edit.getByRole("button", {name:"查看结果"}).click();
      const lookup = await held;
      const dialog = page.locator("#agent-run-dialog");
      await dialog.getByRole("button", {name:"调整需求"}).click();
      await dialog.locator("textarea").fill("新的要求");
      const consumed = page.waitForResponse(r => r.url().endsWith("/workflows/get"));
      await lookup.continue();
      await (await consumed).finished();
      await page.evaluate(() => new Promise(requestAnimationFrame));
      assert.equal(await dialog.locator("textarea").inputValue(), "新的要求");
      assert.equal(await dialog.locator("#agent-save, #agent-adopt, .ac-steps").count(), 0);
      await page.keyboard.press("Escape");
      await page.click("#action-confirm");
      await dialog.waitFor({state:"hidden"});
    }
    stage="startup exit 126";
    await add(options.denied);
    await page.click("#agent-cli-more");
    await page.fill("#agent-cli-name","旧版入口");
    assert(!(await page.isChecked("#agent-cli-default")));
    await save();
    assert.equal((await api("agent-cli")).default_id,profile.id);
    const denied=page.locator('[data-agent-profile^="custom-"]').last();
    await page.waitForFunction(()=>document.querySelectorAll('[data-agent-profile^="custom-"]').length===2);
    for (const mode of modes) {
      stage="verify exit 126 "+mode;
      await verifyReply(denied);
      if (mode==="batch") await page.click('[data-agent-switch="batch"]');
      const start=startResponse();
      await page.click("#agent-confirm");
      const run=(await (await start).json()).result;
      await page.waitForSelector("#agent-result");
      const failure=await api("agent-runs/"+run.id);
      assert.equal(failure.mode,mode);
      assert.equal(failure.state,"failed");
      assert.equal(failure.diagnosis.code,126);
      assert((await page.locator("#agent-result").innerText()).includes("126"));
      await closeResult();
    }
    stage="startup exit 126";
    await denied.locator('[data-agent-action="launch"]').click();
    await page.waitForSelector("#agent-result");
    await page.getByRole("button",{name:"查看启动详情"}).click();
    assert((await page.locator("#agent-result").innerText()).includes("126"));
    await shot("exit-126");
    recovery.exit126=["launch",...modes];
    await page.getByRole("button",{name:"编辑启动命令"}).click();
    await page.fill("#agent-cli-command","codeagent");
    assert(await page.isDisabled("#agent-cli-save"));
    await save();
    await page.locator("#agent-run-dialog").waitFor({state:"hidden"});
    const repaired=(await api("agent-cli")).profiles.find(p=>p.id!==profile.id && p.command==="codeagent");
    assert(repaired.available);
    assert.equal(repaired.use_shell,Boolean(repaired.shell));
    const retry=startResponse();
    await denied.locator('[data-agent-action="launch"]').click();
    await ready((await (await retry).json()).result);
    recovery.correctedCommand=repaired.command;
    recovery.shell=repaired.use_shell;
    console.log("exit 126 diagnosed and corrected without losing the default");
    await page.click("#agent-launched");
    await page.waitForSelector("#agent-result");
    await closeResult();
    stage="connection lost";
    await verifyReply(mainRow);
    await page.waitForSelector("#agent-confirm");
    const posts=[];
    page.on("request",r=>{if(r.method()==="POST") posts.push(new URL(r.url()).pathname);});
    const count = path=>posts.filter(p=>p.endsWith(path)).length;
    const loseResponse=()=>page.route("**/ui/api/agent-runs",async route=>{
      if(route.request().method()==="POST"){
        await route.fetch();
        await route.abort();
      } else await route.continue();
    },{times:1});
    await loseResponse();
    await page.click("#agent-confirm");
    await page.waitForSelector("#agent-cancel");
    await page.getByText("CODEAGENT_READY",{exact:false}).first().waitFor();
    assert.equal(count("/agent-runs"),1);
    assert.equal(count("/lookup"),1);
    assert.equal(count("/send"),0);
    await page.click("#agent-cancel");
    await page.click("#action-confirm");
    await page.waitForSelector("#agent-result");
    assert.equal(count("/cancel"),1);
    recovery.automaticLookup={starts:count("/agent-runs"),lookups:count("/lookup"),sends:count("/send")};
    await closeResult();
    stage="response and lookup both lost";
    posts.length=0;
    await verifyReply(mainRow);
    await page.waitForSelector("#agent-confirm");
    await loseResponse();
    await page.route("**/ui/api/agent-runs/lookup",route=>route.abort(),{times:1});
    await page.click("#agent-confirm");
    await page.getByRole("button",{name:"查询原任务"}).waitFor();
    await page.reload();
    await page.click("#agent-cli-history");
    await page.getByRole("button",{name:"查看进度"}).first().click();
    await page.waitForSelector("#agent-cancel");
    await page.getByText("CODEAGENT_READY",{exact:false}).first().waitFor();
    assert.equal(count("/agent-runs"),1);
    assert.equal(count("/lookup"),2);
    await setWidth(390,844);
    await shot("mobile-resume");
    await page.click("#agent-cancel");
    await page.click("#action-confirm");
    await page.waitForSelector("#agent-result");
    assert((await page.locator("#agent-result").innerText()).includes("已停止"));
    assert.equal(count("/cancel"),1);
    assert.equal(count("/send"),0);
    recovery.responseLost={starts:count("/agent-runs"),lookups:count("/lookup"),cancellations:count("/cancel"),sends:count("/send")};
    console.log("resumed original request after response loss, cancelled without replay");
  }
  finish();
}
check().catch(async e=>{
  console.error("Failed stage:",stage,e.name,e.stack.split("\n").find(s=>s.includes("smoke_agent_cli.cjs")&&s.includes(" at ")));
  if (page) await page.screenshot({path:evidence("failure.png")}).catch(()=>{});
  process.exitCode=1;
}).finally(async()=>browser?.close());
