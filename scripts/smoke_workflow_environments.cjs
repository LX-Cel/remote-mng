"use strict";
const assert=require("node:assert/strict");
const {chromium}=require(process.env.RMG_PLAYWRIGHT_MODULE||"playwright");
const path=require("node:path"),fs=require("node:fs/promises");

async function main(){
  const url=new URL(process.env.RMG_UI_URL);assert.equal(url.hostname,"127.0.0.1");
  const browser=await chromium.launch({headless:true,...(process.env.RMG_CHROME_PATH?{executablePath:process.env.RMG_CHROME_PATH}:{})});
  const errors=[];
  try{
    const page=await browser.newPage({viewport:{width:1380,height:900}});
    page.setDefaultTimeout(8000);
    page.on("pageerror",e=>errors.push(e.name));
    const panel=page.locator("#workflow-space"),dialog=page.locator("dialog.wf-run-picker[open]");
    const button=(name,area=panel)=>area.getByRole("button",{name,exact:true});
    const api=(action,body)=>page.evaluate(({action,body})=>window.rmgDashboard.api("workflows/"+action,"POST",body),{action,body});
    const doc={format:"remote-mng.workflow",name:"联调任务",description:"",version:2,requires:[],
      roles:[{kind:"device",key:"dev",label:"编译机"},{kind:"device",key:"lab",label:"测试机"}],
      steps:[
        {id:"build",label:"编译",kind:"remote",action:"build-ctp",role:"dev",produces:"/opt/ctp.tgz",needs:[],when:"success"},
        {id:"ship",label:"传包",kind:"transfer",role:"lab",from_role:"dev",source:"{{steps.build.output}}",destination_dir:"/drop",needs:["build"],when:"success"},
        {id:"unpack",label:"解压",kind:"remote",role:"lab",action:"unpack-fixed",cwd:"/drop",needs:["ship"],when:"success"},
        {id:"load",label:"加载",kind:"remote",role:"lab",action:"load-ctp",cwd:"/drop/ctp",needs:["unpack"],when:"success",
          argument:{label:"模式",default_option:"debug",options:["release","debug"]}}
      ]};
    await page.goto(url.href);
    await page.locator('[data-view="devices"]').click();
    await page.evaluate(async()=>{
      const {api}=window.rmgDashboard;
      const board=(await api("admin")).targets.find(d=>d.name==="receiver");
      await api("admin/target.rename","POST",{name:board.name,display_name:"联调样机",
        expected_target_generation:board.target_generation});
    });
    const saved=await api("save",{definition:doc});
    const rec=await api("bind",{id:saved.id,revision:saved.revision,bindings:{dev:"compiler",lab:"receiver"}});
    const original=(await api("get",{id:rec.id})).definition;
    assert.deepEqual(original.steps.at(-1).argument,doc.steps.at(-1).argument);
    const open=async()=>{
      await page.locator('[data-view="operations"]').click();
      await panel.locator('[data-wf-use="'+saved.id+'"]').click();
      await button("关联目录").waitFor();
    };
    await open();
    await panel.locator('[data-wf-run-input="role:lab"]').click();
    const query=dialog.getByLabel("搜索设备");
    for(const term of ["联调样机","receiver"]){
      await query.fill(term);
      await dialog.locator(".wf-run-option").filter({hasText:"联调样机"}).waitFor();
      assert.equal(await dialog.locator(".wf-run-option").count(),1);
    }
    await page.keyboard.press("Escape");
    await dialog.waitFor({state:"hidden"});
    await button("关联目录").click();
    const links=dialog.locator("select");
    await links.nth(1).selectOption("ship.destination_dir");
    await links.nth(2).selectOption("ship.destination_dir");
    assert.equal(await dialog.locator("input:visible").last().inputValue(),"ctp");
    await button("应用目录关联",dialog).click();
    await dialog.waitFor({state:"hidden"});
    await panel.getByText("同步调整 2 处路径").click();
    const save=async(name,isDefault=false)=>{
      await button("另存环境").click();
      await dialog.getByLabel("环境名称").fill(name);
      if(isDefault)await dialog.getByRole("checkbox").check();
      await button("保存环境",dialog).click();
      await dialog.waitFor({state:"hidden"});
    };
    await save("样机 A");
    const input=panel.locator('[data-wf-run-input="path:ship:destination_dir"]');
    await input.click();
    await dialog.locator("input").fill("/srv/drop");
    await button("使用此路径",dialog).click();
    await dialog.waitFor({state:"hidden"});
    await button("本次参数").click();
    assert.equal(await dialog.getByLabel("模式").inputValue(),"debug");
    await dialog.getByLabel("模式").selectOption("release");
    await button("应用参数",dialog).click();
    await dialog.waitFor({state:"hidden"});
    await save("样机 B",true);
    const widths=()=>panel.locator(".wf-env-choices button").evaluateAll(nodes=>nodes.map(node=>node.offsetWidth));
    const beforeSwitch=await widths();
    await page.emulateMedia({colorScheme:"dark"});
    await button("样机 A").press("Enter");
    await panel.locator(".wf-run-config-path").getByText("/drop",{exact:true}).waitFor();
    assert.deepEqual(await widths(),beforeSwitch);
    assert.equal(await panel.locator(".wf-env-choices small:visible").count(),0);
    assert(await button("样机 A").evaluate(node=>node===document.activeElement));
    await button("样机 B · 默认").click();
    await panel.locator(".wf-run-config-path").getByText("/srv/drop",{exact:true}).waitFor();
    await panel.getByText("同步调整 2 处路径").click();
    await panel.getByText("加载 · /srv/drop/ctp",{exact:true}).waitFor();
    if(process.env.RMG_BROWSER_EVIDENCE){
      await fs.mkdir(process.env.RMG_BROWSER_EVIDENCE,{recursive:true});
      await panel.screenshot({path:path.join(process.env.RMG_BROWSER_EVIDENCE,"named-environments.png")});
    }
    await page.emulateMedia({colorScheme:"light"});
    await page.reload();
    await page.locator('[data-view="operations"]').click();
    await panel.locator('[data-wf-use="'+saved.id+'"]').click();
    await button("样机 B · 默认").waitFor();
    assert.equal(await button("样机 B · 默认").getAttribute("aria-pressed"),"true");
    await button("核对运行").press("Enter");
    const review=panel.locator(".wf-run-preview");
    await button("确认并运行").waitFor();
    const preview=await review.innerText();
    assert(preview.includes("/srv/drop/ctp")&&preview.includes("load-ctp release")&&!preview.includes("/drop/ctp/ctp"));
    await button("取消运行").click();
    await page.setViewportSize({width:390,height:844});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    await button("管理环境").click();
    await button("删除",dialog).first().click();
    assert(await button("取消",dialog).evaluate(node=>node===document.activeElement));
    await page.keyboard.press("Enter");
    assert.equal((await api("environments",{id:rec.id})).environments.length,2);
    await button("删除",dialog).first().click();
    await button("永久删除环境",dialog).press("Enter");
    await dialog.waitFor({state:"hidden"});
    assert.equal((await api("environments",{id:rec.id})).environments.length,1);
    assert.equal((await api("runs",{id:rec.id})).total,0);
    assert.deepEqual((await api("get",{id:rec.id})).definition,original);
    await api("save",{id:rec.id,revision:rec.revision,definition:{...original,name:"联调任务（修订）"},request_id:"rename-env-flow"});
    await page.setViewportSize({width:1380,height:900});
    await page.reload();
    await page.locator('[data-view="operations"]').click();
    await button("核对旧配置").click();
    await button("核对原始位置").waitFor();
    assert(await button("核对运行").isDisabled());
    await button("核对原始位置").click();
    await button("样机 B · 需更新").click();
    await dialog.getByText("/srv/drop",{exact:true}).waitFor();
    await button("应用到本次配置",dialog).click();
    await dialog.waitFor({state:"hidden"});
    await panel.locator(".wf-run-config-path").getByText("/srv/drop",{exact:true}).waitFor();
    assert.equal((await api("runs",{id:rec.id})).total,0);
    assert.deepEqual(errors,[]);
    console.log("Named environments: paths, switch, defaults, revision review, parameters, keyboard, mobile and no dispatch passed.");
  }finally{await browser.close();}
}
main().catch(error=>{console.error(error.name,error.stack?.match(/smoke_workflow_environments\.cjs:(\d+)/)?.[1]);process.exitCode=1;});
