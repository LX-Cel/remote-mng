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
  assert.deepEqual(admin.targets,[]);
  assert.equal((await api("list")).total,0);
  writeFailure = observeFailure(page,"workflows");

  const panel = page.locator("#workflow-space");
  const button = name => panel.getByRole("button",{name,exact:true});
  const capture = async name => {
    const directory=process.env.RMG_WORKFLOW_SCREENSHOTS;
    if (directory) {
      await fs.mkdir(directory,{recursive:true});
      await panel.screenshot({path:path.join(directory,name+".png"),animations:"disabled"});
    }
  };
  async function createFlow() {
    await button("添加任务").click();
    await panel.getByLabel("任务类型").selectOption("manual");
  }
  async function workflowAction(name) {
    const more=button("更多操作");
    await more.waitFor();
    const menu=panel.getByRole("dialog",{name:"更多操作",exact:true});
    if(!await menu.isVisible())await more.click();
    await menu.getByRole("button",{name,exact:true}).click();
  }
  async function refreshDirectory() {
    await page.locator("#refresh-workspace").click();
    await page.locator("#refresh-workspace:not([aria-busy])").waitFor();
  }
  async function download() {
    const [file] = await Promise.all([page.waitForEvent("download"),button("下载工作流文件").click()]);
    return {name:file.suggestedFilename(), buffer:await fs.readFile(await file.path())};
  }
  async function importPreview(file) {
    await button("添加任务").click();
    await panel.getByLabel("任务类型").selectOption("import");
    await page.locator("#wf-import-file").setInputFiles({...file,mimeType:"application/octet-stream"});
    await button("导入为副本").waitFor();
  }

  stage = "从空库新建顺序工作流";
  await page.locator('[data-view="operations"]').click();
  await panel.getByRole("heading",{name:"还没有保存的任务",exact:true}).waitFor();
  await capture("01-library");
  const desktop=page.viewportSize();
  await page.setViewportSize({width:390,height:844});
  assert.equal(await panel.locator(".task-template:visible").count(),0);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await button("添加任务").click();
  await panel.locator('[data-wf-template="command"] textarea:focus').waitFor();
  assert.equal(await panel.getByLabel("任务类型").locator('option[value="build-deploy"]').count(),1);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await capture("01-create-mobile");
  const directoryButton=button("切换任务"), workArea=panel.locator(".wf-workarea");
  assert.equal(await directoryButton.count(),0);
  assert.equal(await panel.locator(".wf-directory:visible").count(),0);
  assert(await button("全部任务").isVisible());
  await page.setViewportSize(desktop);
  await button("全部任务").click();
  await createFlow();
  await panel.getByLabel("工作流名称").fill("核对交付清单");
  assert.equal(await button("添加任务").count(),0);
  assert.equal(await panel.locator(".wf-directory:visible").count(),0);
  assert.equal(await panel.locator("[data-wf-row]").count(),0);
  await button("添加人工确认").click();
  await panel.getByLabel("用途").fill("确认交付文件后保存本次记录。");
  for (const [kind,name,explanation] of [["confirm","核对目录","确认已经查看本次交付目录。"],["report","生成检查记录","已核对交付清单"]]) {
    if (kind === "report") await button("汇总结果").click();
    await panel.getByLabel("这一步做什么").fill(name);
    await panel.getByLabel("说明",{exact:true}).fill(explanation);
  }
  stage = "步骤换位、连续移除和撤销都保留内容";
  const orderedSteps = () => panel.locator("[data-wf-step] .wf-editor-step-title").allTextContents();
  await button("上移").click();
  assert.deepEqual(await orderedSteps(), ["生成检查记录","核对目录"]);
  await button("下移").click();
  await button("移除这一步").click();
  assert.deepEqual(await orderedSteps(), ["核对目录"]);
  assert.equal(await button("上移").count(), 0);
  await button("移除这一步").click();
  assert.deepEqual(await orderedSteps(), []);
  await button("撤销移除").press("Enter");
  await button("撤销移除").press("Enter");
  assert.deepEqual(await orderedSteps(), ["核对目录","生成检查记录"]);
  assert.equal(await panel.getByLabel("说明",{exact:true}).inputValue(), "已核对交付清单");
  await capture("02-editor");
  await button("保存工作流").click();
  await button("核对运行").waitFor();

  stage = "CLI 与人共享同一运行记录";
  const original = (await cli("list")).workflows[0];
  await workflowAction("操作手册");
  const handbook = page.locator("dialog.term-guide[open]");
  await handbook.getByText("核对目录",{exact:true}).waitFor();
  assert.equal(await handbook.locator("li").count(),2);
  const [file] = await Promise.all([
    page.waitForEvent("download"), handbook.getByRole("button",{name:"下载手册"}).click()
  ]);
  const outline = await fs.readFile(await file.path(),"utf8");
  assert( outline.includes("核对目录") && outline.includes("生成检查记录") && !outline.includes(home) );
  await page.keyboard.press("Escape");
  assert.equal((await api("runs",{id:original.id})).runs.length,0,"Reading a guide triggered a run");
  await button("编辑步骤").click();
  await button("编辑依赖与条件").click();
  await button("移除这一步").click();
  await button("撤销移除").click();
  assert.deepEqual(await orderedSteps(), ["核对目录","生成检查记录"]);
  await button("取消编辑").click();
  await button("核对运行").waitFor();
  const agentRun = await cli("run",original.id,"--revision",String(original.revision),"--request-id","browser-shared-agent-run");
  await button("运行记录").click();
  await button("查看").click();
  await panel.getByText("确认已经查看本次交付目录。",{exact:true}).waitFor();
  await capture("03-shared-run");
  await button("验证时间线").click();
  await handbook.getByText("等待人工确认",{exact:true}).waitFor();
  assert.equal(await handbook.getByRole("button",{name:"查看步骤",exact:true}).count(),2);
  await page.keyboard.press("Escape");
  assert.equal((await cli("status",agentRun.id)).state,"waiting");
  await button("确认并继续").click();
  await panel.locator(".wf-run > p").filter({hasText:"已完成"}).waitFor();
  assert.equal((await cli("status",agentRun.id)).state,"succeeded");
  await button("运行记录").click();
  await button("步骤").click();

  stage = "创建、重命名和移动工作流分组";
  const groupDialog=page.locator("dialog.wf-group-dialog");
  const groupButton=name=>groupDialog.getByRole("button",{name,exact:true});
  const flowRow=panel.locator('[data-wf-use="'+original.id+'"]');
  assert.equal(await panel.locator(".wf-directory:visible").count(),0,"Don't repeat the only task in a second list");
  await workflowAction("管理分组");
  await groupButton("新建分组").click();
  await groupDialog.getByLabel("分组名称").fill("发布整理");
  await groupButton("保存分组").click();
  await groupButton("重命名 发布整理").click();
  await groupDialog.getByLabel("分组名称").fill("交付分类");
  await groupButton("保存分组").click();
  await groupButton("重命名 交付分类").waitFor();
  await page.keyboard.press("Escape");
  await groupDialog.waitFor({state:"hidden"});
  assert.equal(await button("更多操作").evaluate(el=>el===document.activeElement),true);

  const moves=[];
  await page.route("**/ui/api/workflows/group-move",async route=>{
    moves.push(route.request().postDataJSON());
    if(moves.length!==1)return route.continue();
    assert((await route.fetch()).ok());
    await route.abort("failed");
  });
  await workflowAction("移动到分组");
  await groupDialog.getByRole("searchbox",{name:"搜索分组"}).fill("交付");
  await groupButton("交付分类").click();
  await groupButton("移动到所选分组").click();
  await groupButton("重试原分组操作").click();
  await groupDialog.waitFor({state:"hidden"});
  await page.unroute("**/ui/api/workflows/group-move");
  assert.equal(moves.length,2);
  assert.deepEqual(moves[0],moves[1]);
  const namedGroup=panel.getByRole("region",{name:"交付分类",exact:true});
  await namedGroup.locator('[data-wf-use="'+original.id+'"]').waitFor();
  assert.equal(await flowRow.getAttribute("aria-pressed"),"true");
  const groupSearch=panel.getByRole("searchbox",{name:"搜索任务、环境、设备或分组"});
  const groupSearchReply=page.waitForResponse(response=>response.url().endsWith("/workflows/list")&&
    response.request().postDataJSON().query==="交付分类");
  await groupSearch.fill("交付分类");
  await groupSearchReply;
  await flowRow.waitFor();
  await capture("03-grouped");
  await groupSearch.fill("");

  stage = "窄屏解散分组后保留工作流和运行记录";
  await page.setViewportSize({width:390,height:844});
  const beforeDialog=await workArea.boundingBox();
  await directoryButton.click();
  const directoryDialog=panel.getByRole("dialog",{name:"任务列表",exact:true});
  assert(await directoryDialog.getByRole("searchbox",{name:"搜索任务、环境、设备或分组"}).isVisible());
  assert.deepEqual(await workArea.boundingBox(),beforeDialog);
  await directoryDialog.getByRole("button",{name:"返回",exact:true}).click();
  assert(await directoryButton.evaluate(control=>control===document.activeElement));
  await directoryButton.click();
  await button("管理分组").click();
  await groupButton("解散 交付分类").click();
  await groupDialog.getByText("1 个工作流将移至「未分组」。工作流和运行记录保留。").waitFor();
  await groupButton("解散分组").click();
  await groupDialog.getByText("还没有分组。").waitFor();
  await page.keyboard.press("Escape");
  await groupDialog.waitFor({state:"hidden"});
  await panel.getByRole("region",{name:"未分组",exact:true}).locator('[data-wf-use="'+original.id+'"]').waitFor();
  assert.equal((await cli("get",original.id)).revision,original.revision);
  assert.equal((await cli("status",agentRun.id)).state,"succeeded");
  await page.setViewportSize({width:1240,height:920});

  stage = "丢失运行回执后重载，仅查询原请求";
  let runRequests=0, lostId;
  await page.route("**/ui/api/workflows/run",async route=>{
    runRequests++;
    const response=await route.fetch();
    assert(response.ok());
    lostId=(await response.json()).result.id;
    await route.abort("failed");
  });
  await button("核对运行").click();
  await button("确认并运行").click();
  await button("确认并继续").waitFor();
  // Re-enter with an unresolved request, as after a restart during submission.
  await page.evaluate(([workflow,request])=>{
    sessionStorage.setItem("remote-mng.workflow.pending.v1",JSON.stringify({[workflow]:request}));
  },[original.id,(await api("status",{run_id:lostId})).request_id]);
  await page.reload();
  await panel.locator("[data-wf-use]").first().click();
  await button("确认并继续").waitFor();
  const recoveredRun=panel.locator('[data-wf-run-id="'+lostId+'"]');
  await recoveredRun.waitFor();
  assert(!(await recoveredRun.innerText()).includes(lostId));
  const number=recoveredRun.getByRole("button",{name:"查看运行编号",exact:true});
  await number.click();
  await recoveredRun.getByText(lostId,{exact:true}).waitFor();
  await panel.getByRole("dialog",{name:"查看运行编号",exact:true}).getByRole("button",{name:"返回",exact:true}).click();
  assert(await number.evaluate(control=>control===document.activeElement));
  assert.equal(runRequests,1);
  assert.equal((await api("runs",{id:original.id})).total,2);
  await button("停止后续步骤").click();
  await page.locator("#action-confirm").click();
  await panel.locator(".wf-run > p").filter({hasText:"已停止"}).waitFor();
  await assert.rejects(cli("status",lostId), error =>
    error.code === 1 && JSON.parse(error.stdout).state === "stopped");
  await page.unroute("**/ui/api/workflows/run");
  await button("运行记录").click();

  stage = "延迟的旧运行结果不能盖住新选择";
  let release, intercepted;
  const gate=new Promise(resolve=>{release=resolve;});
  const ready=new Promise(resolve=>{intercepted=resolve;});
  await page.route("**/ui/api/workflows/status",async route=>{
    if(route.request().postDataJSON().run_id!==lostId)return route.continue();
    const response=await route.fetch();intercepted();await gate;
    await route.fulfill({response});
  });
  await panel.locator('[data-wf-history-record="'+lostId+'"]').getByRole("button").click();
  await ready;
  await panel.locator(".wf-run[aria-busy] .wf-reading").waitFor();
  await button("运行记录").click();
  await panel.locator('[data-wf-history-record="'+agentRun.id+'"]').getByRole("button").click();
  await panel.locator('[data-wf-run-id="'+agentRun.id+'"]').waitFor();
  const delivered=page.waitForResponse(r=>r.url().endsWith("/workflows/status")&&r.request().postDataJSON().run_id===lostId);
  release();await delivered;
  await page.evaluate(()=>new Promise(requestAnimationFrame));
  assert(await panel.locator('[data-wf-run-id="'+agentRun.id+'"]').isVisible());
  await page.unroute("**/ui/api/workflows/status");
  assert.equal(await panel.locator("#wf-history").count(),0, "The current run must not be pushed below the entire history");
  await button("返回运行列表").click();
  await panel.locator('[data-wf-history-run="'+agentRun.id+'"]:focus').waitFor();
  assert.equal(await panel.locator(".wf-run").count(),0);
  await button("步骤").click();
  await refreshDirectory();

  stage = "导入模板和导出实际文件";
  const paths=["scripts/check.sh","scripts/site.sh"];
  const sender=path.join(path.dirname(home),"sender-project"), receiver=path.join(path.dirname(home),"receiver-project");
  for(const dir of [sender,receiver])await fs.mkdir(path.join(dir,"scripts"),{recursive:true});
  const script="#!/bin/sh\necho shared-check\n";
  await fs.writeFile(path.join(sender,paths[0]),script);
  await fs.writeFile(path.join(sender,paths[1]),"# sender site\n");
  await fs.writeFile(path.join(receiver,paths[1]),"# receiver site\n");
  await createFlow();
  await panel.getByLabel("工作流名称").fill("发布准备");
  await button("运行命令").click();
  assert(await panel.getByLabel("命令",{exact:true}).evaluate(el=>el === document.activeElement));
  await button("用项目脚本").click();
  await panel.getByLabel("项目脚本的相对路径",{exact:true}).fill(paths[0]);
  await button("传文件").click();
  await panel.getByLabel("源文件",{exact:true}).fill("build/future.tar.gz");
  await panel.getByLabel("接收目录").fill("/tmp");
  await button("运行命令").click();
  const shellBlock="pwd\necho ready";
  await panel.getByLabel("命令",{exact:true}).fill(shellBlock);
  await panel.getByLabel("工作目录",{exact:true}).fill("/tmp");
  await page.setViewportSize({width:390,height:844});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth + 1));
  await capture("02-checklist");
  await page.setViewportSize({width:1240,height:920});
  await button("保存工作流").click();
  await button("核对运行").waitFor();
  assert(await panel.getByLabel("项目目录",{exact:true}).isHidden());
  const creator=(await cli("list")).workflows.find(r=>r.name==="发布准备");
  const authored=await cli("get",creator.id);
  assert.deepEqual(authored.bindings,{});
  assert.equal(authored.definition.version,2);
  assert.equal(authored.definition.steps[1].from_role,authored.definition.steps[0].role);
  assert.equal(authored.definition.steps[1].role,authored.definition.steps[2].role);
  assert.equal(authored.definition.steps[1].source,"build/future.tar.gz");
  assert.equal(authored.definition.steps[2].action,shellBlock);
  assert.equal(authored.definition.steps[2].command_mode,"checked");
  assert.equal(authored.definition.steps[2].cwd,"/tmp");
  assert.deepEqual(authored.definition.steps.map(s=>s.needs),[[],[authored.definition.steps[0].id],[authored.definition.steps[1].id]]);
  await button("更多操作").click();
  await button("更改默认位置").click();
  await panel.getByLabel("项目目录").fill(sender);
  await button("保存默认位置").click();
  await page.locator("#workflow-notice").filter({hasText:"已保存默认位置"}).waitFor();
  assert.deepEqual((await cli("get",creator.id)).bindings,{workspace:sender});
  await workflowAction("导出分享");
  await page.locator('#wf-export-mode input[value="bundle"]').click();
  assert((await download()).name.endsWith(".rmg-flow.zip"));
  assert.equal((await cli("runs","--id",creator.id)).total,0);
  await button("步骤").click();
  await refreshDirectory();
  // Native Node exit status and project-relative files work with both supported local shells.
  await fs.writeFile(path.join(receiver,"scripts","probe.cjs"), [
    "const fs=require('node:fs'), label=process.argv[2];",
    "fs.appendFileSync('attempts.txt',label+'\\n');",
    "if(label==='probe'&&!fs.existsSync('ready')){console.error('NOT_READY');process.exitCode=7;}",
  ].join("\n"));
  const localStep=(id,action,needs)=>({id,kind:"local",label:id,action,role:"project",needs,cwd:"scripts",command_mode:"checked",when:"success"});
  const template={format:"remote-mng.workflow",version:1,name:"现场检查",description:"核对项目和设备，再记录结果。",
    roles:[{key:"project",kind:"workspace",label:"项目目录"},{key:"device",kind:"device",label:"目标设备"}],requires:paths,
    steps:[{id:"review",kind:"confirm",label:"核对现场",action:"请核实项目目录及设备。",role:"",needs:[],when:"success"},
      localStep("prepare","node probe.cjs prepare",["review"]),
      localStep("probe","node probe.cjs probe\nnode probe.cjs verified",["prepare"]),
      localStep("finish","node probe.cjs finish",["probe"])]};
  await importPreview({name:"check.rmg-flow.json",buffer:Buffer.from(JSON.stringify(template))});
  assert.equal((await api("list")).total,2);
  assert((await panel.innerText()).includes(paths[1]));
  await button("导入为副本").click();
  await button("核对运行").waitFor();
  assert(await panel.getByLabel("项目目录",{exact:true}).isHidden());
  assert(await panel.getByLabel("目标设备",{exact:true}).isHidden());
  await workflowAction("导出分享");
  const definitionOnly=await download();
  assert(definitionOnly.name.endsWith(".rmg-flow.json"));
  assert.deepEqual(JSON.parse(definitionOnly.buffer),template);
  await page.locator('#wf-export-mode input[value="bundle"]').click();
  await panel.getByLabel(paths[1]).uncheck();
  await panel.getByLabel("读取脚本的项目目录").fill(sender);
  await capture("04-export-selected");
  const bundle=await download();
  assert(bundle.name.endsWith(".rmg-flow.zip"));
  assert.equal(bundle.buffer.subarray(0,2).toString(),"PK");
  await button("步骤").click();
  await refreshDirectory();

  stage = "接收方预览脚本、按自己的设备和目录运行";
  await importPreview(bundle);
  const scriptList=panel.getByRole("dialog",{name:"查看随包的 1 个脚本",exact:true});
  await button("查看随包的 1 个脚本").click();
  await scriptList.getByRole("button").filter({hasText:paths[0]}).click();
  assert((await panel.innerText()).includes("echo shared-check"));
  const scriptPreview=panel.getByRole("dialog",{name:/ B$/});
  await scriptPreview.getByRole("button",{name:"返回",exact:true}).click();
  await scriptPreview.waitFor({state:"hidden"});
  await scriptList.locator(":scope > .detail-view-heading > .detail-view-back").click();
  await panel.getByRole("button",{name:/个步骤与命令/}).click();
  await capture("05-import-review");
  await panel.getByRole("dialog",{name:/个步骤与命令/}).getByRole("button",{name:"返回",exact:true}).click();
  const before=await api("runs");
  await button("导入为副本").click();
  await panel.getByRole("heading",{name:"现场检查（副本）",exact:true}).waitFor();
  assert.equal((await api("runs")).total,before.total);
  await button("更多操作").click();
  await button("更改默认位置").click();
  assert.equal(await panel.getByLabel("项目目录").inputValue(),"");
  await panel.getByLabel("项目目录").fill(receiver);
  stage="导入工作流后添加首台设备，返回同一绑定表单";
  await button("去设备页").click();
  await page.locator("#add-device").click();
  await page.locator("#device-options-toggle").click();
  await page.locator("#device-name").fill("workflow-loopback");
  await page.locator("#device-protocol").selectOption("telnet");
  await page.locator("#device-host").fill("127.0.0.1");
  await page.locator("#device-port").fill("9");
  await page.locator('#device-save').click();
  await page.locator("#device-editor-panel").waitFor({state:"hidden"});
  await page.locator("#device-list").getByRole("heading",{name:"workflow-loopback",exact:true}).waitFor();
  await page.locator('[data-view="operations"]').click();
  assert.equal(await panel.getByLabel("项目目录").inputValue(),receiver);
  await panel.getByRole("group",{name:"目标设备"}).locator('input[value="workflow-loopback"]').click();
  await capture("06-bind-and-use");
  await button("保存默认位置").click();
  await page.locator("#workflow-notice").filter({hasText:"已保存默认位置"}).waitFor();
  const imported=(await cli("list")).workflows.find(r=>r.name==="现场检查（副本）");
  const saved=(await cli("get",imported.id));
  assert.deepEqual(saved.bindings,{project:receiver,device:"workflow-loopback"});
  assert.equal((await cli("runs","--id",imported.id)).total,0);
  await button("核对运行").click();
  await button("确认并运行").click();
  await button("确认并继续").waitFor();
  const accepted=(await cli("runs","--id",imported.id)).runs[0];
  const receipt=await cli("status",accepted.id);
  assert.deepEqual(receipt.bindings,{device:"workflow-loopback",project:receiver});
  assert.equal(receipt.script_sha256[paths[0]],require("node:crypto").createHash("sha256").update(script).digest("hex"));
  assert.deepEqual((await cli("get",imported.id)).attachments.map(a=>a.path),[paths[0]]);
  await cli("approve",receipt.id,"review");
  stage="就绪检查失败，修正后续办原运行，核对每步执行次数";
  const attempts=()=>fs.readFile(path.join(receiver,"scripts","attempts.txt"),"utf8");
  const retry=panel.locator('[data-wf-retry="probe"]');
  await retry.waitFor();
  assert.equal(await attempts(),"prepare\nprobe\n");
  const failed=await cli("status",receipt.id).catch(error=>{
    const record=JSON.parse(error.stdout);
    assert.equal(record.id,receipt.id);assert(["failed","partial"].includes(record.state));return record;
  });
  assert.equal(failed.retryable_step.id,"probe");
  assert.equal(failed.steps.find(s=>s.id==="finish").state,"skipped");
  const diagnosis=panel.locator('[data-wf-diagnostic="probe"]');
  assert((await diagnosis.innerText()).includes("NOT_READY"));
  assert((await diagnosis.innerText()).includes("node probe.cjs probe"));
  await fs.writeFile(path.join(receiver,"scripts","ready"),"ready");
  let retryCalls=0;
  await page.route("**/ui/api/workflows/retry",async route=>{
    retryCalls++;
    assert((await route.fetch()).ok());await route.abort("failed");
  });
  await retry.click();
  await page.locator("#action-confirm").click();
  await panel.locator(".wf-run > p").filter({hasText:"已完成"}).waitFor();
  assert.deepEqual((await api("runs",{id:imported.id})).runs.map(run=>run.id),[receipt.id]);
  await panel.locator('[data-wf-use="'+imported.id+'"] .wf-state[data-state="succeeded"]').waitFor();
  assert.equal(await attempts(),"prepare\nprobe\nprobe\nverified\nfinish\n");
  const resumed=await cli("status",receipt.id);
  assert.equal(retryCalls,1);
  assert.equal(resumed.steps.find(s=>s.id==="probe").attempts.length,1);
  await panel.locator('[data-wf-select-step="probe"]').click();
  await button("之前的执行记录（1）").waitFor();
  stage = "改目录不会悄悄绑定同名的新设备";
  await button("运行记录").click();
  await button("步骤").click();
  await button("更多操作").click();
  await button("更改默认位置").click();
  await panel.getByLabel("项目目录").waitFor();
  await command("target","add","workflow-loopback","--host","127.0.0.2","--protocol","telnet","--port","9");
  await panel.getByLabel("项目目录").fill(sender);
  await button("保存默认位置").click();
  await page.locator("#workflow-notice").filter({hasText:"原设备已变化或不可用"}).waitFor();
  assert.deepEqual((await cli("get",imported.id)).bindings,saved.bindings);
  await page.waitForFunction(()=>document.querySelector('[data-wf-role="device"]')?.value==="");
  assert.equal(await panel.getByLabel("项目目录").inputValue(),sender);
  assert(await button("保存默认位置").isDisabled(), "Changing a folder would erase a stale device binding");
  await panel.getByLabel("项目目录").press("Enter");
  assert.deepEqual((await cli("get",imported.id)).bindings,saved.bindings);
  await panel.getByRole("group",{name:"目标设备"}).locator('input[value="workflow-loopback"]').click();
  assert((await panel.getByRole("group",{name:"目标设备"}).locator("label:has(input:checked)").innerText()).includes("127.0.0.2"));
  await button("保存默认位置").click();
  await page.locator("#workflow-notice").filter({hasText:"已保存默认位置"}).waitFor();
  assert.notEqual((await cli("get",imported.id)).binding_generations.device,saved.binding_generations.device);

  stage = "两个项目有同名脚本，导出只使用上传步骤指定的项目";
  const sharedPath=paths[1];
  const multi={...template,name:"双项目传文件",requires:[sharedPath],
    roles:[{key:"a",kind:"workspace",label:"第一个项目"},{key:"b",kind:"workspace",label:"上传来源项目"},template.roles[1]],
    steps:[{id:"upload",kind:"transfer",label:"上传现场脚本",role:"device",workspace:"b",source:sharedPath,
      destination:"/tmp/site.sh",needs:[],when:"success"}]};
  const two=await api("save",{definition:multi,request_id:"two-projects"});
  let edited=await api("bind",{id:two.id,revision:two.revision,bindings:{b:receiver}});
  await refreshDirectory();
  await panel.locator('[data-wf-use="'+two.id+'"]').click();
  await workflowAction("导出分享");
  await page.locator('#wf-export-mode input[value="bundle"]').click();
  assert(await panel.getByRole("textbox",{name:"第一个项目",exact:true}).isHidden());
  assert(await panel.getByLabel("其余脚本来自哪个项目").isHidden());
  assert.equal(await panel.getByRole("textbox",{name:"上传来源项目",exact:true}).inputValue(),receiver);
  assert((await panel.innerText()).includes(sharedPath+"（上传来源项目）"));
  const actualBundle=await download();
  const inspected=await api("import-preview",{content_b64:actualBundle.buffer.toString("base64")});
  assert.equal(inspected.scripts[0].content,"# receiver site\n");
  assert.deepEqual((await cli("get",two.id)).bindings,{b:receiver});

  stage = "同一声明对应两个来源时阻止打包并保留绑定";
  multi.steps.push({...multi.steps[0],id:"upload_a",workspace:"a",when:"settled",needs:[]});
  edited=await api("save",{id:two.id,revision:edited.revision,definition:multi,request_id:"two-projects-conflict"});
  edited=await api("bind",{id:two.id,revision:edited.revision,bindings:{a:sender,b:receiver}});
  await button("步骤").click();
  await workflowAction("导出分享");
  await page.locator('#wf-export-mode input[value="bundle"]').click();
  await panel.getByText("多个项目使用同一路径：",{exact:false}).waitFor();
  assert(await button("下载工作流文件").isDisabled());
  assert.equal((await cli("get",two.id)).revision,edited.revision);
  await page.locator('#wf-export-mode input[value="flow"]').click();
  assert.deepEqual(JSON.parse((await download()).buffer),multi);
  stage = "复杂定义在完整编辑器中保留多项目与独立运行条件";
  await button("步骤").click();
  await button("编辑步骤").click();
  await panel.locator("form.wf-editor").waitFor();
  await panel.getByLabel("工作流名称").fill("现场双项目");
  await button("保存工作流").click();
  await button("核对运行").waitFor();
  const preserved=await cli("get",two.id);
  assert.deepEqual(preserved.definition,{...multi,name:"现场双项目"});
  assert.deepEqual(preserved.bindings,edited.bindings);

  stage = "Agent 制作、命名和修改后由人接手同一份定义";
  await refreshDirectory();
  await button("全部任务").click();
  await button("让 Agent 创建").click();
  const goal="把项目检查保存成工作流";
  await panel.getByRole("textbox").fill(goal);
  await button("全部任务").click();
  await button("让 Agent 创建").click();
  assert.equal(await panel.getByRole("textbox").inputValue(),goal);
  // Exercise the browser-denied clipboard fallback without touching the host clipboard.
  await page.evaluate(()=>Object.defineProperty(navigator.clipboard,"writeText",{
    configurable:true,value:async()=>{throw new DOMException("Denied","NotAllowedError");}
  }));
  const changeAgent=panel.locator("[data-agent-change]");
  if (await changeAgent.count()) {
    await panel.locator("[data-agent-preview]:enabled, [data-agent-select]:enabled").first().waitFor({state:"attached"});
    if (!await button("复制给 Agent").isVisible()) await changeAgent.click();
  }
  await button("复制给 Agent").click();
  const instructions=await panel.locator("textarea[readonly]").inputValue();
  assert(instructions.includes(goal));
  assert(!instructions.includes(url.hash.slice(7)));
  const argv=JSON.parse(instructions.split("\n").find(line=>line.startsWith("[")));
  assert.deepEqual(argv.slice(-3),["--home",home,"--json"]);
  async function agent(...args) {
    const result=await promisify(execFile)(argv[0],[...argv.slice(1),"workflow",...args],
      {encoding:"utf8",env:{...process.env,PYTHONIOENCODING:"utf-8"}});
    return JSON.parse(result.stdout);
  }
  const authoredFile=path.join(sender,"workflow.json");
  const fromAgent={format:"remote-mng.workflow",version:1,name:"项目检查",description:"Agent 根据项目生成",
    roles:[{key:"source",kind:"workspace",label:"项目目录"}],requires:[],
    steps:[{id:"inspect",kind:"local",role:"source",label:"检查版本",action:"echo check",needs:[],when:"success"}]};
  await fs.writeFile(authoredFile,JSON.stringify(fromAgent));
  const made=await agent("save","--file",authoredFile,"--request-id","agent-from-description");
  fromAgent.steps[0].action="echo updated-by-agent";
  await fs.writeFile(authoredFile,JSON.stringify(fromAgent));
  const revised=await agent("save","--file",authoredFile,"--id",made.id,"--revision",String(made.revision),
    "--request-id","agent-modify-project-check");
  assert.equal(made.id,revised.id);
  await refreshDirectory();
  await panel.locator('[data-wf-use="'+made.id+'"]').click();
  await button("编辑步骤").click();
  await panel.locator('[data-wf-step="inspect"]').click();
  assert.equal(await panel.getByLabel("命令",{exact:true}).inputValue(),fromAgent.steps[0].action);
  await panel.getByLabel("命令",{exact:true}).fill("echo reviewed-by-user");
  await button("保存工作流").click();
  await button("核对运行").waitFor();
  const reviewed=await agent("get",made.id);
  assert.equal(reviewed.revision,revised.revision+1);
  assert.deepEqual(reviewed.definition,{...fromAgent,steps:[{...fromAgent.steps[0],action:"echo reviewed-by-user"}]});
  assert.equal((await agent("runs","--id",made.id)).total,0);
  stage = "Agent 更新后保留人正在编辑的草稿，避免覆盖较新版本";
  await button("编辑步骤").click();
  await panel.locator('[data-wf-step="inspect"]').click();
  await panel.getByLabel("命令",{exact:true}).fill("echo stale-local-edit");
  const updatedDescription={...reviewed.definition,description:"更新后的项目检查"};
  await fs.writeFile(authoredFile,JSON.stringify(updatedDescription));
  await agent("save","--file",authoredFile,"--id",made.id,"--revision",String(reviewed.revision),"--request-id","agent-concurrent-edit");
  await button("保存工作流").click();
  await page.locator("#workflow-notice").filter({hasText:"已修改"}).waitFor();
  assert.equal(await panel.getByLabel("命令",{exact:true}).inputValue(),"echo stale-local-edit");
  assert.deepEqual((await agent("get",made.id)).definition,updatedDescription);
  await button("取消").click();
  await page.locator("#action-confirm").click();
  await panel.getByText(updatedDescription.description,{exact:true}).waitFor();
  stage = "首次运行临时选择项目目录，双方共用一次回执";
  await panel.locator('[data-wf-run-input="role:source"]').click();
  const runPicker=page.locator(".wf-run-picker");
  await runPicker.locator("input").fill(sender);
  await runPicker.getByRole("button",{name:"使用此目录",exact:true}).click();
  await button("核对运行").click();
  const [temporaryRunRequest]=await Promise.all([
    page.waitForRequest(request=>new URL(request.url()).pathname==="/ui/api/workflows/run"&&request.method()==="POST"),
    button("确认并运行").click()
  ]);
  const temporarySubmission=temporaryRunRequest.postDataJSON();
  assert.deepEqual(temporarySubmission.run_settings,{bindings:{source:sender},paths:{}});
  assert.match(temporarySubmission.review_token,/^[0-9a-f]{64}$/);
  await panel.locator(".wf-run > p").filter({hasText:"已完成"}).waitFor();
  const sharedRuns=await agent("runs","--id",made.id);
  assert.equal(sharedRuns.total,1);
  const shared=await agent("status",sharedRuns.runs[0].id);
  assert.equal(shared.state,"succeeded");
  assert.match(shared.steps[0].output,/reviewed-by-user/);
  assert(await panel.locator('[data-wf-run-id="'+shared.id+'"]').isVisible());
  assert.deepEqual(shared.bindings,{source:sender});
  assert.deepEqual((await agent("get",made.id)).bindings,{});
  await button("用这次配置运行").click();
  await panel.locator(".wf-run-config").getByText(sender,{exact:true}).waitFor();
  assert.equal((await agent("runs","--id",made.id)).total,1);
  await button("恢复默认").click();
  await panel.getByText("请先选择尚未配置的运行位置。",{exact:true}).waitFor();
  assert(await panel.locator('[data-wf-run-input="role:source"]').evaluate(item=>item===document.activeElement));
  assert(await button("核对运行").isDisabled());
  stage = "在清单选择两台不同设备，绑定随定义保存，修改目标时清除旧命令";
  await button("运行记录").click();
  await button("步骤").click();
  await refreshDirectory();
  for (const [name,host] of [["place-build","127.0.0.1"],["place-test","127.0.0.2"],["place-release","127.0.0.3"]]) {
    await command("target","add",name,"--host",host,"--protocol","ssh","--port","9");
  }
  await createFlow();
  await panel.getByLabel("工作流名称").fill("双设备交付");
  await button("运行命令").click();
  const where=panel.getByRole("group",{name:"在哪里运行",exact:true});
  const action=panel.getByLabel("命令",{exact:true});
  await where.locator('input[value="device:place-build"]').click();
  await panel.getByLabel("工作目录",{exact:true}).fill("/project");
  await action.fill("echo preparing\n./build.sh");
  await button("传文件").click();
  await panel.getByRole("group",{name:"传到哪里",exact:true}).locator('input[value="device:place-test"]').click();
  await panel.getByLabel("接收目录").fill("/tmp");
  await panel.getByLabel("源文件",{exact:true}).fill("/opt/ctp-*.tar.gz");
  await button("保存工作流").click();
  const wrongSource=panel.locator('[data-wf-field="source"][aria-invalid="true"]');
  await wrongSource.waitFor();
  assert(await wrongSource.evaluate(node=>node===document.activeElement));
  assert(!(await api("list")).workflows.some(w=>w.name==="双设备交付"));
  await panel.locator('[data-wf-file-source] input[value="{{steps.step_1.output}}"]').click();
  const inlinePattern=panel.locator('[data-wf-inline-produces="step_1"]');
  assert.equal(await inlinePattern.inputValue(),"/opt/ctp-*.tar.gz");
  const overwrite=panel.getByLabel("每次运行都允许覆盖同名文件");
  const transferOptions=panel.getByRole("dialog",{name:"传输选项",exact:true});
  await button("传输选项").click();
  await overwrite.check();
  await transferOptions.getByRole("button",{name:"返回",exact:true}).click();
  await panel.getByLabel("接收目录").fill("/tmp/incoming");
  await button("传输选项").click();
  assert.equal(await overwrite.isChecked(),false);
  await overwrite.check();
  await transferOptions.getByRole("button",{name:"返回",exact:true}).click();
  await button("运行命令").click();
  assert((await where.locator(".wf-choice:has(:checked)").innerText()).includes("place-test"));
  await action.fill("tar -xf ");
  await panel.getByRole("group",{name:"插入文件参数"}).getByRole("button",{name:/插入第 2 步收到的文件/}).click();
  assert.equal(await action.inputValue(),"tar -xf {{steps.step_2.output}}");
  assert.equal(await panel.getByRole("group",{name:"插入文件参数"}).getByRole("button").count(),1);
  await button("运行命令").click();
  await panel.getByLabel("工作目录",{exact:true}).fill("/tmp/ctp");
  await action.fill("./load.sh");
  await button("保存工作流").click();
  await button("核对运行").waitFor();
  const deployed=(await api("list")).workflows.find(w=>w.name==="双设备交付");
  const search = panel.getByRole("searchbox",{name:"搜索任务、环境、设备或分组"});
  await search.fill("place-test");
  await panel.locator('[data-wf-use="'+deployed.id+'"]').waitFor();
  await panel.locator("[data-wf-use]").last().waitFor();
  await page.waitForFunction(id=>{
    const rows=[...document.querySelectorAll("[data-wf-use]")];
    return rows.length===1 && rows[0].dataset.wfUse===id && rows[0].getAttribute("aria-pressed")==="true";
  },deployed.id);
  await search.clear();
  const savedPlaces=await cli("get",deployed.id);
  const [build,copy,unpack,load]=savedPlaces.definition.steps;
  assert.deepEqual(savedPlaces.bindings,{[build.role]:"place-build",[copy.role]:"place-test"});
  assert.equal(copy.from_role,build.role);assert.equal(unpack.role,copy.role);assert.equal(load.role,copy.role);
  assert.equal(build.timeout,3600);
  assert.equal(build.produces,"/opt/ctp-*.tar.gz");
  assert.equal(copy.overwrite,true);
  assert.deepEqual(savedPlaces.definition.roles.map(r=>r.kind),["device","device"]);
  await button("核对运行").click();
  await panel.locator(".wf-run-preview").getByText("./build.sh",{exact:false}).waitFor();
  const reviewedSteps=await panel.locator(".wf-run-preview").innerText();
  assert(reviewedSteps.includes("echo preparing") && reviewedSteps.includes("/tmp/incoming") && reviewedSteps.includes("允许覆盖同名文件"));
  assert.equal((await api("runs",{id:deployed.id})).total,0);
  await button("取消运行").click();
  stage = "临时选择接收设备和目录，核对后取消不保存默认值";
  const receiveDevice=panel.locator('[data-wf-run-input="role:'+copy.role+'"]');
  await receiveDevice.click();
  await runPicker.getByRole("searchbox").fill("place-release");
  await page.keyboard.press("Escape");
  await runPicker.waitFor({state:"hidden"});
  assert(await receiveDevice.evaluate(control=>control===document.activeElement));
  await receiveDevice.click();
  await runPicker.getByRole("searchbox").fill("place-release");
  await runPicker.getByRole("button",{name:/place-release/}).click();
  await panel.getByText("请填写尚未确认的路径。",{exact:true}).waitFor();
  assert(await button("核对运行").isDisabled());
  for(const [step,field,dir] of [[copy,"destination_dir","/srv/releases/incoming"],[load,"cwd","/srv/releases/ctp"]]){
    await panel.locator('[data-wf-run-input="path:'+step.id+':'+field+'"]').click();
    await runPicker.locator("input").fill(dir);
    await runPicker.getByRole("button",{name:"使用此路径",exact:true}).click();
    await runPicker.waitFor({state:"hidden"});
  }
  const transferRow=panel.locator('[data-wf-select-step="'+copy.id+'"]');
  assert((await transferRow.innerText()).includes("/srv/releases/incoming"));
  assert(!(await transferRow.innerText()).includes("/tmp/incoming"));
  await page.setViewportSize({width:390,height:844});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth + 1));
  await capture("08-temporary-route");
  await page.setViewportSize({width:1240,height:920});
  await button("核对运行").click();
  await panel.locator(".wf-run-preview").getByText("/srv/releases/incoming",{exact:false}).waitFor();
  assert((await panel.locator(".wf-run-preview").innerText()).includes("place-release"));
  assert.deepEqual((await cli("get",deployed.id)).bindings,savedPlaces.bindings);
  assert.deepEqual((await cli("get",deployed.id)).definition,savedPlaces.definition);
  await button("取消运行").click();
  await button("恢复默认").click();
  await panel.getByText("使用默认设备和目录。",{exact:true}).waitFor();
  assert.equal(await receiveDevice.locator("strong").innerText(),savedPlaces.bindings[copy.role]);
  assert((await transferRow.innerText()).includes("/tmp/incoming"));
  await button("编辑步骤").click();
  await panel.locator('form.wf-checklist [data-wf-step="'+load.id+'"]').click();
  await where.getByRole("radio",{name:/place-build/}).click();
  await page.locator("#action-confirm").click();
  assert.equal(await action.inputValue(),"");
  assert.equal(await panel.getByLabel("工作目录",{exact:true}).inputValue(),"");
  await button("取消").click();
  await page.locator("#action-confirm").click();
  await button("核对运行").waitFor();
  assert.deepEqual((await cli("get",deployed.id)).definition,savedPlaces.definition);
  await refreshDirectory();

  stage = "在预览核对传输位置，多文件中选择一个，丢回执时查询原运行";
  await fs.writeFile(path.join(sender,"make-packs.cjs"),[
    "const fs=require('node:fs');",
    "fs.appendFileSync('build-count','1');",
    "for(const f of ['one-alpha.tgz','one-beta.tgz'])fs.writeFileSync(f,f);"
  ].join("\n"));
  await fs.writeFile(path.join(sender,"one-older.tgz"),"older");
  const placeFlow={format:"remote-mng.workflow",version:2,name:"本次的包",description:"",requires:[],
    roles:[{key:"p",kind:"workspace",label:"编译项目"},{key:"q",kind:"workspace",label:"接收项目"}],
    steps:[{id:"pack",kind:"local",role:"p",label:"编译",action:"node make-packs.cjs",produces:"one-*.tgz",needs:[],when:"success"},
      {id:"send",kind:"transfer",role:"q",from_role:"p",label:"传包",source:"{{steps.pack.output}}",destination_dir:".",needs:["pack"],when:"success"}]};
  const pick=await api("save",{definition:placeFlow,request_id:"browser-choose-place-file"});
  await api("bind",{id:pick.id,revision:pick.revision,bindings:{p:sender,q:receiver}});
  await button("添加任务").click();
  await panel.getByLabel("任务类型").waitFor();
  await button("全部任务").click();
  await refreshDirectory();
  await panel.locator('[data-wf-use="'+pick.id+'"]').click();
  await button("核对运行").click();
  const preview=panel.locator(".wf-run-preview");
  await preview.getByRole("heading",{name:"核对本次运行"}).waitFor();
  for (const dir of [sender,receiver])assert((await preview.innerText()).includes(dir));
  assert.equal((await api("runs",{id:pick.id})).total,0);
  await button("确认并运行").click();
  const files=panel.getByRole("group",{name:"本次生成了多个文件"});
  await files.waitFor();
  const choices=await files.getByRole("radio").evaluateAll(options=>options.map(o=>o.value).filter(Boolean));
  assert.deepEqual(choices.map(p=>path.basename(p)).sort(),["one-alpha.tgz","one-beta.tgz"]);
  const chosen=choices.find(v=>path.basename(v)==="one-beta.tgz");
  const pendingRun=(await api("runs",{id:pick.id})).runs[0];
  const waitingRun=await api("status",{run_id:pendingRun.id});
  const fileRequest=waitingRun.steps[0].resource.request_id;
  let fileCalls=0;
  await page.route("**/ui/api/workflows/select-file",async route=>{
    fileCalls++;
    assert.deepEqual(route.request().postDataJSON(),{run_id:pendingRun.id,step_id:"pack",expected_request_id:fileRequest,path:chosen});
    assert((await route.fetch()).ok());
    await route.abort("failed");
  });
  await files.getByRole("radio",{name:chosen,exact:true}).click();
  await button("使用所选文件并继续").click();
  await panel.locator(".wf-run > p").filter({hasText:"已完成"}).waitFor();
  await panel.locator('[data-wf-select-step="send"]').click();
  await panel.getByText("收到文件："+path.join(receiver,"one-beta.tgz"),{exact:true}).waitFor();
  assert.equal(fileCalls,1);
  assert.equal(await fs.readFile(path.join(sender,"build-count"),"utf8"),"1");
  assert.equal(await fs.readFile(path.join(receiver,"one-beta.tgz"),"utf8"),"one-beta.tgz");
  await assert.rejects(fs.access(path.join(receiver,"one-alpha.tgz")));
  assert.deepEqual((await cli("runs","--id",pick.id)).runs.map(r=>r.id),[pendingRun.id]);
  stage = "旧版产物未修改时保留，改成绝对路径模式时升级";
  const legacy={...fromAgent,name:"旧版编译",steps:[{...fromAgent.steps[0],artifact:"out/app.tgz"}]};
  const prior=await api("save",{definition:legacy,request_id:"old-workflow-output"});
  await button("运行记录").click();
  await button("步骤").click();
  await refreshDirectory();
  await panel.locator('[data-wf-use="'+prior.id+'"]').click();
  await button("编辑步骤").click();
  await button("保存工作流").click();
  await button("核对运行").waitFor();
  assert.deepEqual((await cli("get",prior.id)).definition,legacy);
  await button("编辑步骤").click();
  await panel.locator('[data-wf-step="inspect"]').click();
  await panel.getByLabel("本步生成的文件（可选）").fill("/opt/app-*.tgz");
  await button("保存工作流").click();
  await button("核对运行").waitFor();
  const converted=(await cli("get",prior.id)).definition;
  assert.equal(converted.version,2);
  assert.equal(converted.steps[0].produces,"/opt/app-*.tgz");
  assert(!Object.hasOwn(converted.steps[0],"artifact"));

  stage = "删除工作流、恢复原请求并查看只读历史日志";
  const disposable=await api("save",{request_id:"browser-delete-example",definition:{
    ...fromAgent,name:"待删除的工作流",steps:[
      {id:"gate",kind:"confirm",label:"人工核对",role:"",action:"核对删除验证运行",needs:[],when:"success"},
      {...fromAgent.steps[0],action:'node -e "console.error(\'archived-workflow-log\');process.exit(7)"',needs:["gate"]},
    ],
  }});
  const bound=await api("bind",{id:disposable.id,revision:disposable.revision,bindings:{source:sender},request_id:"browser-delete-bind"});
  const blocked=await api("run",{id:bound.id,revision:bound.revision,request_id:"browser-delete-active-run"});
  const selectedDelete=panel.locator('[data-wf-use="'+bound.id+'"]');
  const dialog=page.locator("#action-dialog"), deleteRequests=[];
  const deleteUrl="**/ui/api/workflows/delete";
  await page.route(deleteUrl,async route=>{
    deleteRequests.push(route.request().postDataJSON());
    if(deleteRequests.length!==2)return route.continue();
    assert((await route.fetch()).ok());
    await route.abort("failed");
  });
  await refreshDirectory();
  await selectedDelete.click();
  const moreActions=button("更多操作");
  const moreDialog=panel.getByRole("dialog",{name:"更多操作",exact:true});
  await moreActions.waitFor();
  assert.equal(await button("删除工作流").isVisible(),false);
  await moreActions.click();
  assert.equal(await button("删除工作流").isVisible(),true);
  await moreDialog.getByRole("button",{name:"返回",exact:true}).click();
  await moreDialog.waitFor({state:"hidden"});
  await workflowAction("删除工作流");
  await dialog.getByRole("heading",{name:"删除「待删除的工作流」？"}).waitFor();
  for(const text of ["设备与目录绑定","脚本副本将永久删除","历史运行与日志保留"])
    assert((await dialog.innerText()).includes(text));
  assert(await dialog.getByRole("button",{name:"取消",exact:true}).evaluate(control=>control===document.activeElement));
  await page.keyboard.press("Escape");
  assert.equal(deleteRequests.length,0);
  assert(await button("删除工作流").evaluate(control=>control===document.activeElement));
  await workflowAction("删除工作流");
  await dialog.getByRole("button",{name:"永久删除工作流",exact:true}).click();
  await button("查看阻止删除的运行").click();
  await panel.locator('[data-wf-run-id="'+blocked.id+'"]').waitFor();
  await button("确认并继续").click();
  await panel.locator('[data-wf-retry="inspect"]').waitFor();
  await button("步骤").click();
  await workflowAction("删除工作流");
  await dialog.getByRole("button",{name:"永久删除工作流",exact:true}).click();
  await button("重试原删除请求").waitFor();
  await page.reload();
  await button("重试原删除请求").waitFor();
  await panel.locator('[data-wf-use="'+prior.id+'"]').click();
  await panel.getByRole("heading",{name:"旧版编译",exact:true}).waitFor();
  assert.equal(deleteRequests.length,2);
  await button("重试原删除请求").click();
  await page.locator("#workflow-notice").filter({hasText:"已删除「待删除的工作流」"}).waitFor();
  assert.equal(deleteRequests.length,3);
  assert.deepEqual(deleteRequests[1],deleteRequests[2]);
  assert.equal(await selectedDelete.count(),0);
  assert.equal(await panel.locator("#wf-current-title").innerText(),"旧版编译");
  await button("全部运行记录").click();
  await page.locator('[data-view="tasks"][aria-current="page"]').waitFor();
  assert.equal(await page.locator("#activity-kind").inputValue(),"workflow");
  await page.locator("#activity-query").fill(blocked.id);
  const historicRow=page.locator('[data-activity-kind="workflow"][data-activity-id="'+blocked.id+'"]');
  await historicRow.getByText("工作流已删除",{exact:true}).waitFor();
  if (process.env.RMG_WORKFLOW_SCREENSHOTS) {
    await page.locator("#device-activities").screenshot({path:path.join(process.env.RMG_WORKFLOW_SCREENSHOTS,"workflow-execution-records.png")});
  }
  await historicRow.getByRole("button",{name:"查看运行",exact:true}).click();
  await panel.getByText("工作流已删除 · 只读",{exact:true}).waitFor();
  assert.equal(await panel.locator("[data-wf-edit-step],[data-wf-retry],[data-wf-restart],[data-wf-tab=steps]").count(),0);
  await panel.locator('[data-wf-log="inspect"]').click();
  await panel.locator(".wf-log").getByText("archived-workflow-log",{exact:false}).waitFor();
  await capture("workflow-deleted-history");
  await panel.getByRole("dialog",{name:"原日志",exact:true}).getByRole("button",{name:"返回",exact:true}).click();
  await button("返回执行记录").click();
  await historicRow.getByRole("button",{name:"查看运行",exact:true}).waitFor();
  assert.equal(await page.locator("#activity-kind").inputValue(),"workflow");
  assert.equal(await page.locator("#activity-query").inputValue(),blocked.id);
  await historicRow.getByRole("button",{name:"查看运行",exact:true}).click();
  await button("运行记录").click();
  await panel.locator('[data-wf-history-record="'+blocked.id+'"]').getByText("工作流已删除",{exact:true}).waitFor();
  await page.unroute(deleteUrl);

  stage = "删除筛选后的唯一工作流时焦点回到空状态";
  const lone=await api("save",{request_id:"browser-delete-sole-result",definition:{...fromAgent,name:"唯一筛选结果"}});
  let deletionArrived, allowDeletion;
  const deletionReady=new Promise(resolve=>{deletionArrived=resolve;});
  const deletionGate=new Promise(resolve=>{allowDeletion=resolve;});
  await page.route(deleteUrl,async route=>{
    deletionArrived();
    await deletionGate;
    await route.continue();
  });
  await panel.getByRole("searchbox",{name:"搜索任务、环境、设备或分组"}).fill("唯一筛选结果");
  const loneSelection=panel.locator('[data-wf-use="'+lone.id+'"]');
  await loneSelection.click();
  await workflowAction("删除工作流");
  await dialog.getByRole("button",{name:"永久删除工作流",exact:true}).click();
  await deletionReady;
  await loneSelection.click();
  await panel.getByRole("heading",{name:"唯一筛选结果",exact:true}).waitFor();
  allowDeletion();
  await page.locator("#workflow-notice").filter({hasText:"已删除「唯一筛选结果」"}).waitFor();
  await page.unroute(deleteUrl);
  const emptyTitle=panel.getByRole("heading",{name:"搜索结果 0",exact:true});
  assert(await emptyTitle.evaluate(title=>title===document.activeElement));
  await button("清除搜索").click();
  await panel.getByRole("heading",{name:/已保存的任务 [1-9]/}).waitFor();
  assert.deepEqual(errors,[]);
  console.log("Workflow browser checks passed, including separate build/test device bindings, file selection and lost-receipt recovery with exactly one build and transfer.");
}

main().catch(async error=>{
  if(writeFailure)await writeFailure();
  // A Playwright navigation error may include the local console's access fragment.
  console.error(stage+": "+String(error.stack||error.message).replace(/token=[^&\s"']+/g,"token=<redacted>"));
  process.exitCode=1;
}).finally(async()=>{if(browser)await browser.close();});
