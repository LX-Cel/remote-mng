"use strict";
const assert=require("node:assert/strict");
const {chromium}=require(process.env.RMG_PLAYWRIGHT_MODULE||"playwright");
const path=require("node:path"),fs=require("node:fs/promises");
let stage="start";
async function main(){
  const url=new URL(process.env.RMG_UI_URL);assert.equal(url.hostname,"127.0.0.1");
  const browser=await chromium.launch({headless:true,...(process.env.RMG_CHROME_PATH?{executablePath:process.env.RMG_CHROME_PATH}:{})});
  try{
    const page=await browser.newPage({viewport:{width:1440,height:900}});
    const errors=[];page.on("pageerror",e=>errors.push(e.name));
    page.setDefaultTimeout(8500);
    const panel=page.locator("#workflow-space"),modal=page.locator("dialog.task-move[open]");
    const button=(name,where=panel)=>where.getByRole("button",{name,exact:true});
    const api=(action,body)=>page.evaluate(({action,body})=>window.rmgDashboard.api("workflows/"+action,"POST",body),{action,body});
    const shot=async(name,area=panel)=>{
      if(!process.env.RMG_BROWSER_EVIDENCE)return;
      await fs.mkdir(process.env.RMG_BROWSER_EVIDENCE,{recursive:true});
      await area.screenshot({path:path.join(process.env.RMG_BROWSER_EVIDENCE,name+".png"),animations:"disabled"});
    };
    await page.goto(url.href);
    await page.locator('[data-view="devices"]').click();
    const create=async(name,actions,alias)=>{
      const steps=actions.map((step,i)=>({role:"lab",kind:"remote",when:"success",id:"cmd"+i,needs:i?["cmd"+(i-1)]:[],...step}));
      const definition={format:"remote-mng.workflow",name,description:"",version:2,requires:[],
        roles:[{kind:"device",key:"lab",label:"目标设备"}],steps};
      const saved=await api("save",{definition});
      return api("bind",{id:saved.id,revision:saved.revision,bindings:{lab:alias}});
    };
    const one=await create("更新开发板服务",[{label:"解压",action:"unpack-fixed",cwd:"/opt/ctp"},
      {label:"启动",action:"load-ctp",cwd:"/opt/ctp/bin"}],"compiler");
    const two=await create("检查安装包",[{label:"检查包",action:"cd /opt/ctp\nls /opt/ctp/app.tar.gz"}],"compiler");
    const three=await create("远程构建固件",[{label:"编译",action:"build-ctp"}],"compiler");
    const card=name=>panel.locator(".task-card").filter({hasText:name});
    await page.locator('[data-view="operations"]').click();
    stage="home move";
    const first=card(one.name);
    await button("更换"+one.name+"的设备或目录",first).click();
    await modal.getByLabel("设备",{exact:true}).selectOption("receiver");
    assert(await modal.getByRole("checkbox",{name:/确认在新设备/}).isVisible());
    await modal.getByLabel("工作目录",{exact:true}).fill("/srv/next");
    await modal.getByText("/srv/next/bin",{exact:true}).waitFor();
    await modal.getByRole("checkbox",{name:/保存为新环境/}).check();
    await modal.getByLabel("新环境名称").fill("联调板 B");
    await shot("task-move",modal);
    await button("仅保存环境",modal).click();
    await modal.waitFor({state:"hidden"});
    await button("联调板 B").waitFor();
    await button("全部任务").click();
    const picker=first.getByRole("combobox");
    await picker.waitFor();
    assert.equal(await picker.inputValue(),"");
    await picker.selectOption({label:"联调板 B"});
    await first.locator(".task-route").getByText("receiver").waitFor();
    await shot("task-home");
    stage="preflight only";
    let release;
    const delayed=new Promise(resolve=>{release=resolve;});
    const preflight="**/ui/api/workflows/preflight";
    await page.route(preflight,async route=>{await delayed;await route.continue();},{times:1});
    const pending=page.waitForRequest(preflight);
    await button("核对运行",first).click();
    const request=await pending;
    try{
      assert(request.postDataJSON().environment_id);
      assert(await panel.locator(".wf-run-config").evaluate(node=>node.inert));
    }finally{release();}
    const plan=panel.locator(".wf-run-preview");
    await button("确认并运行",plan).waitFor();
    const text=await plan.innerText();
    assert(text.includes("/srv/next/bin")&&text.includes("receiver")&&!text.includes("/opt/ctp"));
    await button("取消运行").click();
    stage="recheck named environment";
    await button("换设备或目录").click();
    const namedReview=page.waitForRequest(preflight);
    await button("核对运行",modal).click();
    assert.equal((await namedReview).postDataJSON().environment_id,request.postDataJSON().environment_id);
    await button("取消运行").click();
    await button("全部任务").click();
    await panel.getByRole("searchbox").fill("联调板 B");
    await card(three.name).waitFor({state:"detached"});
    await panel.getByRole("searchbox").clear();
    stage="split paths";
    await button("更换"+one.name+"的设备或目录",first).click();
    await modal.getByLabel("分别填写这些路径").check();
    await modal.getByLabel("工作目录",{exact:true}).fill("/incoming");
    await modal.getByLabel("启动 · 工作目录").fill("/srv/separate");
    await button("核对运行",modal).click();
    await button("确认并运行",plan).waitFor();
    assert((await plan.innerText()).includes("/srv/separate"));
    await button("取消运行").click();
    await button("全部任务").click();
    stage="unconfirmed destination";
    await button("详情",card(two.name)).click();
    await button("更换目标设备").click();
    await page.locator("dialog[open] .wf-run-option").filter({hasText:"receiver"}).click();
    await panel.locator(".wf-run-config").getByText("待填写",{exact:true}).waitFor();
    await button("换设备或目录").click();
    assert.equal(await modal.getByLabel("命令中的目录").inputValue(),"");
    assert(!await modal.locator("form").evaluate(form=>form.checkValidity()));
    await button("关闭",modal).click();
    await button("全部任务").click();
    stage="project absolute path";
    const project=path.dirname(process.env.RMG_WORKFLOW_LEDGER);
    const local=await api("save",{definition:{format:"remote-mng.workflow",name:"本机编译",description:"",
      version:2,requires:[],roles:[{kind:"workspace",key:"src",label:"构建项目"}],
      steps:[{id:"build",label:"本机构建",role:"src",kind:"local",action:"echo ok",cwd:path.join(project,"compiler"),
        needs:[],when:"success"}]}});
    await api("bind",{id:local.id,revision:local.revision,bindings:{src:project}});
    await page.locator("#refresh-workspace").click();
    await button("更换本机编译的设备或目录",card(local.name)).click();
    await modal.getByLabel("项目目录",{exact:true}).fill(path.join(project,"receiver"));
    const keep=modal.getByRole("checkbox",{name:/确认换项目/});
    assert(await keep.isVisible()&&!await modal.locator("form").evaluate(form=>form.checkValidity()));
    await modal.getByLabel("工作目录",{exact:true}).fill(".");
    assert(!await keep.isVisible()&&await modal.locator("form").evaluate(form=>form.checkValidity()));
    await button("关闭",modal).click();
    stage="incomplete preview";
    await page.route(preflight,async route=>{
      const response=await route.fetch(), json=await response.json();
      delete json.result.review_token;
      await route.fulfill({response,json});
    },{times:1});
    await button("核对运行",card(three.name)).click();
    await page.getByText("缺少有效的核对结果，请重新核对运行。").waitFor();
    assert(!await button("确认并运行",plan).isVisible());
    await button("全部任务").click();
    await page.setViewportSize({width:360,height:810});
    stage="compact and cd";
    await shot("task-home-narrow",page);
    assert(await panel.getByRole("heading",{name:"快速创建"}).evaluate(el=>{
      const rect=el.getBoundingClientRect();
      return el.contains(document.elementFromPoint(rect.left+4,rect.top+rect.height/2));
    }));
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    await button("更换"+two.name+"的设备或目录",card(two.name)).click();
    await modal.getByLabel("命令中的目录").fill("/tmp/new");
    await button("核对运行",modal).click();
    await button("确认并运行",plan).waitFor();
    assert((await plan.innerText()).includes("cd /tmp/new && ls /tmp/new/app.tar.gz"));
    await button("取消运行").click();
    await button("全部任务").click();
    assert.equal((await api("runs",{})).total,0);
    stage="confirmed run";
    await button("核对运行",card(three.name)).click();
    await button("确认并运行",plan).click();
    await panel.locator(".wf-run > p").filter({hasText:"已完成"}).waitFor();
    await button("全部任务").click();
    await card(three.name).getByRole("button",{name:/查看远程构建固件最近运行记录/}).click();
    await panel.locator(".wf-run > p").filter({hasText:"已完成"}).waitFor();
    assert.equal((await api("runs",{})).total,1);
    assert.deepEqual(errors,[]);
    console.log("Task home, saved environments, path grouping, literal cd, mobile and one verified loopback run passed.");
  }finally{await browser.close();}
}
main().catch(error=>{console.error(stage,error.name,error.stack?.match(/smoke_task_home\.cjs:(\d+)/)?.[1]);process.exitCode=1;});
