"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const {execFile} = require("node:child_process");
const {promisify} = require("node:util");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");

let stage = "隔离环境", writeFailure, browser;

async function main() {
  const home = path.resolve(process.env.RMG_SMOKE_HOME);
  const url = new URL(process.env.RMG_UI_URL);
  assert(["localhost","127.0.0.1","[::1]"].includes(url.hostname));
  browser = await chromium.launch({headless:true, ...(process.env.RMG_CHROME_PATH ? {executablePath:process.env.RMG_CHROME_PATH} : {})});
  const page = await browser.newPage({viewport:{width:1240,height:920}});
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on("pageerror", e => errors.push(e.name));
  await page.route("**/*", route => {
    const request = new URL(route.request().url());
    if (request.protocol === "blob:" || request.origin === url.origin) return route.continue();
    throw Error("Unexpected external request");
  });
  await page.goto(url.href);
  const api = (action, body={}) => page.evaluate(({action,body}) =>
    window.rmgDashboard.api("workflows/"+action,"POST",body),{action,body});
  const command = async (...args) => {
    const result = await promisify(execFile)(process.env.RMG_SMOKE_CLI,["--home",home,"--json",...args],{encoding:"utf8",env:{...process.env,PYTHONIOENCODING:"utf-8"}});
    return JSON.parse(result.stdout);
  };
  const cli=(...args)=>command("workflow",...args);
  const admin = await page.evaluate(() => window.rmgDashboard.api("admin"));
  assert.equal(path.resolve(admin.paths.home),home);
  assert.deepEqual(admin.targets.map(t=>[t.name,t.config.host]),[["workflow-loopback","127.0.0.1"]]);
  assert.equal((await api("list")).total,0);
  writeFailure = observeFailure(page,"workflows");

  const panel = page.locator("#workflow-space");
  const button = name => panel.getByRole("button",{name,exact:true});
  const capture = async name => {
    const directory=process.env.RMG_WORKFLOW_SCREENSHOTS;
    if (directory) {
      await fs.mkdir(directory,{recursive:true});
      await panel.screenshot({path:path.join(directory,name+".png")});
    }
  };
  async function download() {
    const [file] = await Promise.all([page.waitForEvent("download"),button("下载工作流文件").click()]);
    return {name:file.suggestedFilename(), buffer:await fs.readFile(await file.path())};
  }
  async function importPreview(file) {
    await button("导入工作流").click();
    await page.locator("#wf-import-file").setInputFiles({...file,mimeType:"application/octet-stream"});
    await button("导入为副本").waitFor();
  }

  stage = "从空库新建顺序工作流";
  await page.locator('[data-view="operations"]').click();
  await button("用示例创建").waitFor();
  await capture("01-library");
  await button("新建工作流").click();
  await panel.getByLabel("工作流名称").fill("核对交付清单");
  await panel.getByLabel("用途").fill("确认交付文件后保存本次记录。");
  for (const [kind,name,explanation] of [["confirm","核对目录","确认已经查看本次交付目录。"],["report","生成检查记录","已核对交付清单"]]) {
    await panel.getByLabel("添加的步骤类型").selectOption(kind);
    await button("＋ 添加一步").click();
    await panel.getByLabel("这一步做什么").fill(name);
    await panel.getByLabel("说明",{exact:true}).fill(explanation);
  }
  await capture("02-editor");
  await button("保存工作流").click();
  await button("运行工作流").waitFor();

  stage = "CLI 与人共享同一运行记录";
  const original = (await cli("list")).workflows[0];
  const agentRun = await cli("run",original.id,"--revision",String(original.revision),"--request-id","browser-shared-agent-run");
  await button("查看运行记录").click();
  await button("查看").click();
  await panel.getByText("确认已经查看本次交付目录。",{exact:true}).waitFor();
  await capture("03-shared-run");
  await button("确认并继续").click();
  await panel.locator(".wf-run > p").filter({hasText:"已完成"}).waitFor();
  assert.equal((await cli("status",agentRun.id)).state,"succeeded");
  await button("← 返回记录").click();
  await button("← 返回流程").click();

  stage = "丢失运行回执后重载，仅查询原请求";
  let runRequests=0, lostId;
  await page.route("**/ui/api/workflows/run",async route=>{
    runRequests++;
    const response=await route.fetch();
    assert(response.ok());
    lostId=(await response.json()).result.id;
    await route.abort("failed");
  });
  await button("运行工作流").click();
  await button("查询本次提交").waitFor();
  await page.reload();
  await panel.locator("[data-wf-use]").first().click();
  await button("查询本次提交").click();
  await button("确认并继续").waitFor();
  assert((await panel.innerText()).includes(lostId));
  assert.equal(runRequests,1);
  assert.equal((await api("runs",{id:original.id})).total,2);
  await button("停止后续步骤").click();
  await page.locator("#action-confirm").click();
  await panel.locator(".wf-run > p").filter({hasText:"已停止"}).waitFor();
  await assert.rejects(cli("status",lostId), error =>
    error.code === 1 && JSON.parse(error.stdout).state === "stopped");
  await page.unroute("**/ui/api/workflows/run");
  await button("← 返回记录").click();

  stage = "延迟的旧运行结果不能盖住新选择";
  let release, intercepted;
  const gate=new Promise(resolve=>{release=resolve;});
  const ready=new Promise(resolve=>{intercepted=resolve;});
  await page.route("**/ui/api/workflows/status",async route=>{
    if(route.request().postDataJSON().run_id!==lostId)return route.continue();
    const response=await route.fetch();intercepted();await gate;
    await route.fulfill({response});
  });
  await panel.locator("article").filter({hasText:lostId}).getByRole("button").click();
  await ready;
  await button("← 返回记录").click();
  await panel.locator("article").filter({hasText:agentRun.id}).getByRole("button").click();
  await panel.locator(".wf-run > p").filter({hasText:agentRun.id}).waitFor();
  const delivered=page.waitForResponse(r=>r.url().endsWith("/workflows/status")&&r.request().postDataJSON().run_id===lostId);
  release();await delivered;
  await page.evaluate(()=>new Promise(requestAnimationFrame));
  assert((await panel.locator(".wf-run > p").textContent()).includes(agentRun.id));
  await page.unroute("**/ui/api/workflows/status");
  await button("← 返回记录").click();
  await button("← 返回流程").click();
  await button("← 返回工作流").click();

  stage = "导入模板和导出实际文件";
  const paths=["scripts/check.sh","scripts/site.sh"];
  const sender=path.join(path.dirname(home),"sender-project"), receiver=path.join(path.dirname(home),"receiver-project");
  for(const dir of [sender,receiver])await fs.mkdir(path.join(dir,"scripts"),{recursive:true});
  const script="#!/bin/sh\necho shared-check\n";
  await fs.writeFile(path.join(sender,paths[0]),script);
  await fs.writeFile(path.join(sender,paths[1]),"# sender site\n");
  await fs.writeFile(path.join(receiver,paths[1]),"# receiver site\n");
  await button("新建工作流").click();
  await panel.getByLabel("工作流名称").fill("发布准备");
  await panel.getByLabel("添加的步骤类型").selectOption("local");
  await button("＋ 添加一步").click();
  await panel.getByLabel("执行内容").selectOption("script");
  await panel.getByLabel("项目脚本",{exact:true}).fill(paths[0]);
  await panel.getByLabel("添加的步骤类型").selectOption("remote");
  await button("＋ 添加一步").click();
  await panel.getByLabel("执行命令").fill("pwd");
  await button("保存工作流").click();
  await panel.getByLabel("项目目录").fill(sender);
  await button("仅保存绑定").click();
  await page.locator("#workflow-notice").filter({hasText:"已保存绑定"}).waitFor();
  const creator=(await cli("list")).workflows.find(r=>r.name==="发布准备");
  assert.deepEqual((await cli("get",creator.id)).bindings,{workspace:sender});
  await button("导出分享").click();
  await page.locator("#wf-export-mode").selectOption("bundle");
  assert((await download()).name.endsWith(".rmg-flow.zip"));
  assert.equal((await cli("runs","--id",creator.id)).total,0);
  await button("← 返回流程").click();
  await button("← 返回工作流").click();
  const template={format:"remote-mng.workflow",version:1,name:"现场检查",description:"核对项目和设备，再记录结果。",
    roles:[{key:"project",kind:"workspace",label:"项目目录"},{key:"device",kind:"device",label:"目标设备"}],requires:paths,
    steps:[{id:"review",kind:"confirm",label:"核对现场",action:"请核实项目目录及设备。",role:"",needs:[],when:"success"}]};
  await importPreview({name:"check.rmg-flow.json",buffer:Buffer.from(JSON.stringify(template))});
  assert.equal((await api("list")).total,2);
  assert((await panel.innerText()).includes(paths[1]));
  await button("导入为副本").click();
  await button("运行工作流").waitFor();
  assert.equal(await panel.getByLabel("项目目录").inputValue(),"");
  assert.equal(await panel.getByLabel("目标设备").inputValue(),"");
  await button("导出分享").click();
  const definitionOnly=await download();
  assert(definitionOnly.name.endsWith(".rmg-flow.json"));
  assert.deepEqual(JSON.parse(definitionOnly.buffer),template);
  await page.locator("#wf-export-mode").selectOption("bundle");
  await panel.getByLabel(paths[1]).uncheck();
  await panel.getByLabel("读取脚本的项目目录").fill(sender);
  await capture("04-export-selected");
  const bundle=await download();
  assert(bundle.name.endsWith(".rmg-flow.zip"));
  assert.equal(bundle.buffer.subarray(0,2).toString(),"PK");
  await button("← 返回流程").click();
  await button("← 返回工作流").click();

  stage = "接收方预览脚本、按自己的设备和目录运行";
  await importPreview(bundle);
  await panel.getByText("查看随包的 1 个脚本",{exact:true}).click();
  await panel.locator("summary").filter({hasText:paths[0]}).click();
  assert((await panel.innerText()).includes("echo shared-check"));
  await panel.locator("summary").filter({hasText:"个步骤与命令"}).click();
  await capture("05-import-review");
  const before=await api("runs");
  await button("导入为副本").click();
  await panel.getByRole("heading",{name:"现场检查（副本）",exact:true}).waitFor();
  assert.equal((await api("runs")).total,before.total);
  assert.equal(await panel.getByLabel("项目目录").inputValue(),"");
  await panel.getByLabel("目标设备").selectOption("workflow-loopback");
  await panel.getByLabel("项目目录").fill(receiver);
  await capture("06-bind-and-use");
  await button("仅保存绑定").click();
  await page.locator("#workflow-notice").filter({hasText:"已保存绑定"}).waitFor();
  const imported=(await cli("list")).workflows.find(r=>r.name==="现场检查（副本）");
  const saved=(await cli("get",imported.id));
  assert.deepEqual(saved.bindings,{project:receiver,device:"workflow-loopback"});
  assert.equal((await cli("runs","--id",imported.id)).total,0);
  await button("运行工作流").click();
  await button("确认并继续").waitFor();
  const accepted=(await cli("runs","--id",imported.id)).runs[0];
  const receipt=await cli("status",accepted.id);
  assert.deepEqual(receipt.bindings,{device:"workflow-loopback",project:receiver});
  assert.equal(receipt.script_sha256[paths[0]],require("node:crypto").createHash("sha256").update(script).digest("hex"));
  assert.deepEqual((await cli("get",imported.id)).attachments.map(a=>a.path),[paths[0]]);
  await cli("approve",receipt.id,"review");
  await panel.locator(".wf-run > p").filter({hasText:"已完成"}).waitFor();
  stage = "改目录不会悄悄绑定同名的新设备";
  await button("← 返回记录").click();
  await button("← 返回流程").click();
  await panel.getByLabel("项目目录").waitFor();
  await command("target","add","workflow-loopback","--host","127.0.0.2","--protocol","telnet","--port","9");
  await panel.getByLabel("项目目录").fill(sender);
  await button("仅保存绑定").click();
  await page.locator("#workflow-notice").filter({hasText:"设备身份已变化"}).waitFor();
  assert.deepEqual((await cli("get",imported.id)).bindings,saved.bindings);
  await panel.getByText("设备地址或身份已变更？",{exact:true}).click();
  await button("重新读取设备列表").click();
  await panel.getByText("设备地址或身份已变更？",{exact:true}).click();
  assert((await panel.getByLabel("目标设备").locator("option:checked").innerText()).includes("127.0.0.2"));
  await button("重新绑定当前选择").click();
  await page.locator("#action-confirm").click();
  await page.locator("#workflow-notice").filter({hasText:"已重新绑定"}).waitFor();
  assert.notEqual((await cli("get",imported.id)).binding_generations.device,saved.binding_generations.device);

  stage = "两个项目有同名脚本，导出只使用上传步骤指定的项目";
  const sharedPath=paths[1];
  const multi={...template,name:"双项目传文件",requires:[sharedPath],
    roles:[{key:"a",kind:"workspace",label:"第一个项目"},{key:"b",kind:"workspace",label:"上传来源项目"},template.roles[1]],
    steps:[{id:"upload",kind:"transfer",label:"上传现场脚本",role:"device",workspace:"b",source:sharedPath,
      destination:"/tmp/site.sh",needs:[],when:"success"}]};
  const two=await api("save",{definition:multi,request_id:"two-projects"});
  let edited=await api("bind",{id:two.id,revision:two.revision,bindings:{b:receiver}});
  await button("← 返回工作流").click();
  await panel.locator('[data-wf-use="'+two.id+'"]').click();
  await button("导出分享").click();
  await page.locator("#wf-export-mode").selectOption("bundle");
  assert(await panel.getByLabel("第一个项目",{exact:true}).isHidden());
  assert(await panel.getByLabel("其余脚本来自哪个项目").isHidden());
  assert.equal(await panel.getByLabel("上传来源项目",{exact:true}).inputValue(),receiver);
  assert((await panel.innerText()).includes(sharedPath+"（上传来源项目）"));
  const actualBundle=await download();
  const inspected=await api("import-preview",{content_b64:actualBundle.buffer.toString("base64")});
  assert.equal(inspected.scripts[0].content,"# receiver site\n");
  assert.deepEqual((await cli("get",two.id)).bindings,{b:receiver});

  stage = "同一声明对应两个来源时阻止打包并保留绑定";
  multi.steps.push({...multi.steps[0],id:"upload_a",workspace:"a",needs:["upload"]});
  edited=await api("save",{id:two.id,revision:edited.revision,definition:multi,request_id:"two-projects-conflict"});
  edited=await api("bind",{id:two.id,revision:edited.revision,bindings:{a:sender,b:receiver}});
  await button("← 返回流程").click();
  await button("导出分享").click();
  await page.locator("#wf-export-mode").selectOption("bundle");
  await panel.getByText("多个项目使用同一路径：",{exact:false}).waitFor();
  assert(await button("下载工作流文件").isDisabled());
  assert.equal((await cli("get",two.id)).revision,edited.revision);
  await page.locator("#wf-export-mode").selectOption("flow");
  assert.deepEqual(JSON.parse((await download()).buffer),multi);
  assert.deepEqual(errors,[]);
  console.log("Workflow browser checks passed (creation, shared CLI/UI history, lost receipt, switching, JSON/ZIP sharing and receiver bindings).");
}

main().catch(async error=>{
  if(writeFailure)await writeFailure();
  // A Playwright navigation error may include the local console's access fragment.
  console.error(stage+": "+String(error.message).replace(/token=[^&\s"']+/g,"token=<redacted>"));
  process.exitCode=1;
}).finally(async()=>{if(browser)await browser.close();});
