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
  stage = "initial";
  assert.equal((await flows()).length,0);
  if (!options.real) {
    stage = "custom profile";
    await page.locator('[data-view="settings"]').click();
    await page.locator("#agent-cli-add").click();
    await page.fill("#agent-cli-name","内部 codeagent");
    await page.fill("#agent-cli-command",options.command);
    await page.click("#agent-cli-inspect");
    await page.click("#agent-cli-probe");
    await page.getByRole("button",{name:"运行并读取帮助",exact:true}).click();
    await page.waitForFunction(()=>document.querySelector("#agent-cli-args")?.value.includes("{prompt}"));
    await page.click("#agent-cli-save");
    await page.locator("#agent-cli-editor").waitFor({state:"hidden"});
  }
  const profiles=(await api("agent-cli")).profiles;
  const profile=profiles.find(p=>options.real ? p.id==="claude" : p.name==="内部 codeagent");
  assert(profile?.available);
  await page.locator('[data-view="operations"]').click();
  const modes=options.mode==="both" ? ["batch","interactive"] : [options.mode];
  for (const mode of modes) {
    const editing = records.length>0;
    stage = "compose "+mode;
    if (!editing) await button("让 Agent 创建").first().click();
    else {
      await page.click("#refresh-workspace");
      await panel.locator("[data-wf-use]").first().click();
      await button("更多操作").click();
      await button("让 Agent 修改").click();
    }
    await panel.getByRole("textbox").first().fill(editing ?
      "仅把原任务的名称改成“核对设备信息”，其余内容保持原样。" :
      "新建一个名为“查看磁盘空间”的任务，在一台 Linux 设备上只执行 df -h，设备在运行前选择。");
    await panel.locator("[data-agent-select]").selectOption(profile.id);
    await panel.locator("[data-agent-mode]").selectOption(mode);
    await panel.locator("[data-agent-preview]").click();
    await page.locator("#agent-confirm").waitFor();
    await shot(mode+"-preview");
    stage="confirm "+mode;
    const started=page.waitForResponse(r=>r.url().endsWith("/api/agent-runs") && r.request().method()==="POST");
    await page.click("#agent-confirm");
    const run=(await (await started).json()).result;
    assert.equal(run.mode,mode);
    if(mode==="interactive") {
      stage="interactive ready";
      const tty=page.locator("#agent-terminal textarea");
      await tty.waitFor({state:"attached"});
      if(options.real) {
        // Only the sterile, dedicated temporary work directory just created by this test.
        const text=await waitOutput(run.id,/trustthisfolder|shift\+tabtocycle/i);
        if (/trustthisfolder/i.test(text) && /No,exit.*Yes,Itrustthisfolder/i.test(text)) {
          await page.waitForTimeout(1200);
          await shot("trust-dialog");
          await tty.focus();
          if (/❯No,exit/.test(text)) {
            await page.keyboard.press("ArrowDown");
            await waitOutput(run.id,/❯Yes,Itrustthisfolder/i);
          }
          await page.waitForTimeout(300);
          await shot("trust-selected");
          await page.keyboard.press("Enter");
        }
        await waitOutput(run.id,/shift\+tabtocycle|foragents|forshortcuts/i);
      } else await waitOutput(run.id,/CODEAGENT_READY/);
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
    await button("核对并运行").waitFor();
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
    stage="connection lost";
    await page.locator('[data-view="settings"]').click();
    await page.click('[data-agent-profile^="custom-"] [data-agent-action="test"]');
    await page.selectOption('[data-agent-mode]',"interactive");
    await page.click("[data-agent-preview]");
    await page.waitForSelector("#agent-confirm");
    const posts=[];
    page.on("request",r=>{if(r.method()==="POST") posts.push(new URL(r.url()).pathname);});
    const count = path=>posts.filter(p=>p.endsWith(path)).length;
    await page.route("**/ui/api/agent-runs",async route=>{
      if(route.request().method()==="POST"){
        await route.fetch();
        await route.abort();
      } else await route.continue();
    },{times:1});
    await page.click("#agent-confirm");
    await page.getByRole("button",{name:"查询原任务"}).waitFor();
    await page.reload();
    await page.click("#agent-cli-history");
    await page.getByRole("button",{name:"查看进度"}).first().click();
    await page.waitForSelector("#agent-cancel");
    await page.getByText("CODEAGENT_READY",{exact:false}).first().waitFor();
    assert.equal(count("/agent-runs"),1);
    assert.equal(count("/lookup"),1);
    await page.setViewportSize({width:390,height:844});
    await page.waitForTimeout(500);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    await shot("mobile-resume");
    await page.click("#agent-cancel");
    await page.click("#action-confirm");
    await page.waitForSelector("#agent-result");
    assert((await page.locator("#agent-result").innerText()).includes("已停止"));
    assert.equal(count("/cancel"),1);
    assert.equal(count("/send"),0);
    console.log("resumed original request after response loss, cancelled without replay");
  }
  assert.deepEqual(errors,[]);
  fs.writeFileSync(evidence("result.json"),JSON.stringify({agent:profile.name,records,errors},null,2));
  console.log("passed",records.map(x=>x.mode).join(","));
}
check().catch(async e=>{
  console.error("Failed stage:",stage,e.name,e.stack.split("\n").find(s=>s.includes("smoke_agent_cli.cjs")&&s.includes(" at ")));
  if (page) await page.screenshot({path:evidence("failure.png")}).catch(()=>{});
  process.exitCode=1;
}).finally(async()=>browser?.close());
