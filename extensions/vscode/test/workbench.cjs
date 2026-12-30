"use strict";
// Opt in on a newly created, disposable desktop profile. Never use a personal editor window.
const {chromium}=require("../../../scripts/browser/node_modules/playwright");
const fs=require("node:fs");
const path=require("node:path");
const crypto=require("node:crypto");

const [profile,kind,...selected]=process.argv.slice(2);
const hosts={windows:"Windows",wsl:"WSL",ssh:"Remote SSH",bridge:"Windows → WSL"};
const base=path.resolve(__dirname,"../../../.test-state/vscode");
const phases=["environment","proof","terminal","files","task","verify","deploy","batch","recover","background","timing","mismatch","monitor","relay","conflict","ti","independent","catalog","coding","split","template","positions","maintenance","roles","usability","binding"];
let stage="input";
function requireLab(ok) { if(!ok)throw new Error("fixture mismatch"); }
function has(text,...values){return values.every(item=>text.includes(item));}

async function smoke(){
  requireLab(/^[a-z][a-z0-9-]{1,50}$/.test(profile)&&Object.hasOwn(hosts,kind));
  requireLab(selected.every(name=>phases.includes(name)||name==="handoff"));
  const out=path.join(base,profile);
  requireLab(fs.realpathSync(out)===out);
  const lab=JSON.parse(fs.readFileSync(path.join(out,"lab.json"),"utf8"));
  const paths=kind==="windows"?path.win32:path.posix;
  const bridge=kind==="bridge" ? lab.bridge : undefined;
  const root=bridge ? bridge.root : paths.dirname(lab.project);
  if(kind==="bridge") {
    requireLab(/^bridge-[a-f0-9]{12}$/.test(profile) && bridge && /^wf-[a-f0-9]{32}$/.test(bridge.webTask));
    requireLab(root==="/home/"+bridge.user+"/.test-state/remote-mng-vscode/"+profile);
    requireLab(paths.dirname(lab.project).endsWith("/.test-state/vscode/"+profile));
  }
  requireLab(paths.isAbsolute(root)&&root.split(paths.sep).includes(".test-state")&&paths.basename(lab.project)==="工程 A");
  requireLab(/^wf-[a-f0-9]{32}$/.test(lab.task));
  for(const id of [lab.run,lab.session]) requireLab(/^[a-f0-9]{32}$/.test(id));
  const binary=fs.readFileSync(path.join(base,"remote-mng-dev.vsix"));
  const digest=crypto.createHash("sha256").update(binary).digest("hex");
  const profileDir=path.join(out,"profile");
  const port=fs.readFileSync(path.join(profileDir,"DevToolsActivePort"),"utf8").split(/\r?\n/)[0];
  requireLab(/^\d{4,5}$/.test(port)&&Number(port)<65536);
  const settings=JSON.parse(fs.readFileSync(path.join(profileDir,"User/settings.json"),"utf8").replace(/^\uFEFF/,""));
  requireLab(settings["telemetry.telemetryLevel"]==="off"&&[false,"off"].includes(settings["extensions.autoUpdate"]));
  const matchPath=(text,item)=>kind==="windows"?text.toLowerCase().includes(item.toLowerCase()):text.includes(item);
  stage="isolated window";
  const browser=await chromium.connectOverCDP("http://127.0.0.1:"+port,{timeout:5000});
  const pages=browser.contexts().flatMap(c=>c.pages()).filter(p=>p.url().includes("/workbench/"));
  requireLab(pages.length===1);
  const p=pages[0];
  p.setDefaultTimeout(15000);
  requireLab((await p.title()).includes("工程 A"));
  const sidebar=()=>find("main [data-area]",()=>true,45000);
  const exact=(parent,text)=>parent.getByText(text,{exact:true}).first();
  const home=async()=>{
    const f=await sidebar();
    for(let n=0;n<4;n++){
      if(await f.locator('[data-area="home"]').isVisible()) return f;
      await f.getByRole("button",{name:/^返回/}).first().click();
      await f.locator("main[aria-busy=false]").waitFor();
    }
    throw new Error("Could not return to the sidebar home");
  };
  const open=async text=>{
    const area=text==="lab-source"||text==="lab-console"||text.startsWith("共享终端")?"全部设备与终端":
      text==="按原编号找回"?"执行记录":text.startsWith("回环演示")?"常用任务":"上板验证";
    const side=await home();
    await exact(side,area).click();
    const entry=text==="共享终端 "+lab.session.slice(0,7) ?
      side.locator('button[title*="'+lab.session+'"]') : exact(side,text);
    await entry.waitFor({timeout:40000});
    await entry.click();
    if(["A","B","C"].includes(text)) {
      await side.locator('[data-area="inspect"]').waitFor({timeout:45000});
      if(text==="A") {
        await exact(side,"查看完整报告").waitFor();
        await shot("compact");
      }
      await press(side,"板卡与历史");
    }
  };
  const shot=async label=>{
    await p.mouse.move(3,3);
    await p.waitForTimeout(200);
    await p.screenshot({path:path.join(out,label+".png")});
  };
  const delay=ms=>p.waitForTimeout(ms);
  const dialog=p.locator(".monaco-dialog-box");
  const quick=p.locator(".quick-input-widget");
  const marker=name=>path.join(out,"desktop-"+name+".json");
  const read=name=>JSON.parse(fs.readFileSync(marker(name),"utf8"));
  const find=async (selector,check,timeout=30000)=>{
    const end=Date.now()+timeout;
    while(Date.now()<end){
      const frames=p.frames().filter(f=>f.url().includes("fake.html")).reverse();
      for(const f of frames){
        try {
          const view=f.locator(selector);
          if(await view.isVisible()&&check(await view.innerText({timeout:500})))return f;
        }catch{ /* A newly revealed webview can replace its initial document. */ }
      }
      await delay(100);
    }
    if(stage.startsWith("usability:")||["files","task","monitor","ti"].includes(stage)||stage.startsWith("roles:"))await shot("view-failure");
    throw new Error("webview did not match");
  };
  const view=(...needles)=>find("main:not(:has([data-area]))",text=>has(text,...needles));
  const offer=async(f,name)=>{
    const visible=f.getByRole("button",{name,exact:true}).first();
    if(!await visible.isVisible()){
      const more=f.locator("details.more").filter({has:f.getByText(name,{exact:true})}).first();
      await more.locator("summary").first().click();
    }
    return visible;
  };
  const press=async(f,name)=>(await offer(f,name)).click();
  const header=async f=>f.locator("header").innerText();
  const close=async()=>{
    const tabs=p.locator(".tabs-container .tab");
    const count=await tabs.count();
    await p.locator(".tabs-container .tab.active .action-label[class*=codicon-close]").first().click();
    await delay(480);
    requireLab((await tabs.count())<count);
  };
  const fact=async(f,name)=>{
    if(name==="本轮 TI")return (await f.locator("header .round-info span").filter({hasText:/^本轮 TI/}).innerText()).replace(/^本轮 TI · /,"").trim();
    const field=f.locator("header dl div").filter({has:f.getByText(name,{exact:true})});
    // Check the exact field, including collapsed technical identifiers. Never match the JSON attachment.
    return (await field.locator("dd").textContent()).trim();
  };
  const deviceCommand=async(label,name)=>{
    await p.keyboard.press("Control+Shift+p");
    const input=quick.locator("input:visible").first();
    await input.fill(">remote-mng: "+label);
    const command=quick.locator(".monaco-list-row").filter({hasText:label}).first();
    await command.waitFor();
    requireLab((await command.innerText()).includes("remote-mng"));
    await command.click();
    await exact(quick,name).click();
  };
  const prove=async()=>{
    stage="find original Agent run";
    await open("A");
    const a=await view("smoke","查看证据");
    const row=a.locator("article").filter({hasText:lab.run});
    await row.getByRole("button",{name:"查看证据",exact:true}).click();
    const r=await view("A · smoke","实际回读","执行证据");
    requireLab(has(await header(r),"验证通过",hosts[kind],"demo-v2","本轮 TI"));
    requireLab(await fact(r,"运行编号")===lab.run);
    await shot("original");
    await close();
    await close();
  };
  const confirmLab=async(phase,label,...expected)=>{
    const message=await dialog.innerText();
    requireLab(has(message,label,...expected));
    fs.writeFileSync(path.join(out,phase+".sent"),digest,{flag:"wx",mode:0o600});
    await exact(dialog,label).click();
  };
  const showProjectFile=async()=>{
    await p.locator(".editor-group-container").first().click({position:{x:48,y:188}});
    await p.keyboard.press("Control+p");
    await quick.locator("input:visible").first().waitFor();
    await p.keyboard.insertText(".remote-mng/smoke.json");
    const file=quick.locator(".monaco-list-row").filter({hasText:"smoke.json"}).first();
    await file.waitFor();
    requireLab((await file.innerText()).includes(".remote-mng"));
    await file.click();
    const tab=p.locator(".tabs-container .tab.active").filter({hasText:"smoke.json"});
    await tab.waitFor();
    return tab;
  };
  const actions={
    environment:async()=>{
      await p.locator('.activitybar [aria-label="remote-mng"]').first().click();
      const title="核对 "+hosts[kind];
      const side=await sidebar();
      if(bridge) {
        stage="select WSL in a local window";
        await exact(side,"选择管理器").click();
        await exact(quick,"指定 WSL 账户与目录…").waitFor();
        requireLab(has(await quick.innerText(),"Windows 本机","WSL · "+bridge.distribution,"Remote SSH"));
        await exact(quick,"指定 WSL 账户与目录…").click();
        await exact(quick,bridge.distribution).click();
        for(const [field,value] of [["Linux 账户",bridge.user],["WSL 安装根目录",root+"/install"],["WSL 状态目录",""]]) {
          stage="WSL custom "+field;
          await quick.getByText(new RegExp(field)).first().waitFor();
          const input=quick.locator("input:visible").first();
          await input.fill(value);
          await input.press("Enter");
        }
        stage="WSL verify mapped project";
        await dialog.waitFor();
        requireLab(has(await dialog.innerText(),bridge.distribution,bridge.user,lab.project,profile));
      } else await side.getByText(new RegExp("^"+title)).first().click();
      const warning=await dialog.innerText();
      requireLab(has(warning,title.slice(3),"核对并使用")&&matchPath(warning,paths.join(root,"install"))&&
        matchPath(warning,paths.join(root,"state")));
      if(bridge) await shot("connection");
      await exact(dialog,"核对并使用").click();
      await exact(side,"上板验证").waitFor({timeout:45000});
      await shot("sidebar");
      if(bridge) {
        stage="same task as the dashboard";
        requireLab(has(await side.locator("main").innerText(),bridge.distribution,bridge.user));
        await exact(side,"常用任务").click();
        await exact(side,"来自网页的任务").click();
        const web=await view("来自网页的任务","尚未绑定","任务步骤");
        requireLab(await fact(web,"任务编号")===bridge.webTask);
        await shot("shared-task");
        await close();
        await home();
      }
      return {installation:true,webTask:bridge?.webTask};
    },
    usability:async()=>{
      // This loopback-only endpoint has no listener. Saving must not try to connect.
      const endpoint="telnet 127.0.0.87 12745",alias="验证机 87";
      const add=async(snapshot)=>{
        await press(await home(),"添加设备");
        stage="usability: connection form";
        const f=await view("设备地址、别名或连接命令","添加设备");
        requireLab(await f.locator("input:visible, select:visible, textarea:visible").count()===1);
        requireLab(!/测试连接|核对指纹|诊断与维护/.test(await f.locator("main").innerText()));
        const field=f.getByLabel("设备地址、别名或连接命令");
        await field.fill(endpoint);
        if(snapshot)await shot(snapshot);
        await field.press("Enter");
        stage="usability: saved overview";
        const d=await view("127.0.0.87","TELNET 终端","打开终端");
        requireLab(!await dialog.isVisible()&&!await quick.isVisible());
        requireLab(!/测试连接|核对指纹|诊断与维护/.test(await d.locator("main").innerText()));
        return d;
      };
      stage="usability: one field";
      const d=await add("single-line-enroll");
      await shot("simple-device");
      stage="usability: rename";
      await press(d,"重命名设备");
      const input=quick.locator("input:visible").first();
      await input.waitFor();
      await input.fill(alias);
      await p.keyboard.press("Enter");
      const renamed=await view(alias,"127.0.0.87","打开终端");
      const undo=p.getByRole("button",{name:"撤销改名",exact:true}).first();
      await undo.waitFor();
      await undo.click();
      await renamed.getByText(alias,{exact:true}).waitFor({state:"hidden"});
      await press(renamed,"重命名设备");
      await input.waitFor();
      await input.fill(alias);
      await p.keyboard.press("Enter");
      await view(alias,"打开终端");
      await close();
      stage="usability: same endpoint";
      const existing=await add();
      requireLab(has(await header(existing),alias,"127.0.0.87"));
      await (await home()).locator(".hardware [aria-current=page]").filter({hasText:alias}).waitFor();
      await shot("named-device");
      await close();
      return {oneField:true,rename:true,undo:true,duplicateLocated:true};
    },
    proof:async()=>{await prove();return {original:lab.run};},
    handoff:async()=>{
      // Explicit opt-in, only for the freshly provisioned echo-only fixture.
      const exercise=require("./handoff.cjs");
      return exercise({p,kind,lab,profile,root,bridge,out,open,find,press,shot,dialog,exact,close,
        stage:name=>{stage="handoff "+name;}});
    },
    terminal:async()=>{
      await open("共享终端 "+lab.session.slice(0,7));
      const t=await find("body",text=>has(text,"lab-console","仅观察"));
      requireLab(await t.locator("header .identity button").first().getAttribute("title")===lab.session);
      await t.locator("#main:not([disabled])").waitFor();
      requireLab((await t.locator("#mode").textContent()).includes("仅观察"));
      const before=await t.locator("#cursor").textContent();
      await t.locator("#screen").click({position:{x:35,y:33}});
      await p.keyboard.type("read-only");
      await p.keyboard.press("Enter");
      await delay(1500);
      const after=await t.locator("#cursor").textContent();
      requireLab(before&&before===after);
      await shot("observe");
      const screen=t.locator("#screen"),size=t.locator("#font-size");
      const box=await screen.boundingBox(),initial=Number(await size.textContent());
      for (const [key,want] of [["up",initial+1],["down",initial],["down",initial-1],["size",initial]]) {
        await t.locator("#font-"+key).click();
        const updated=await screen.boundingBox();
        requireLab(Number(await size.textContent())===want && box && updated &&
          ["x","y","width","height"].every(k=>Math.abs(box[k]-updated[k])<1));
        if(key==="up")await shot("zoomed");
      }
      requireLab(before===await t.locator("#cursor").textContent());
      await press(t,"在底部观察");
      const dock=await find("body:has(.dock)",v=>has(v,"lab-console","仅观察","展开终端"));
      await dock.locator("#screen .xterm").waitFor();
      await dock.locator("#screen").click({position:{x:25,y:20}});
      await p.keyboard.type("ignored");
      await p.keyboard.press("Enter");
      await delay(600);
      await shot("observer");
      await press(dock,"停止观察");
      await delay(400);
      requireLab(before===await t.locator("#cursor").textContent());
      await close();
      return {session:lab.session,unchanged:true};
    },
    files:async()=>{
      const side=await home();
      await exact(side,"文件传输").click();
      const transfer=await view("文件传输","新建传输","近期传输");
      await transfer.getByRole("tab",{name:"设备互传"}).click();
      requireLab(has(await transfer.getByRole("tabpanel").innerText(),hosts[kind],"选择源设备"));
      await shot("transfers");
      await close();
      await open("lab-source");
      const d=await view("lab-source","连接与服务","文件");
      requireLab(!/打开终端|SSH 终端|另开终端/.test(await d.locator("main").innerText()));
      await shot("device");
      await press(d,"文件");
      const files=await view("lab-source","上传至此目录","文件传输");
      if (!await files.locator("article").filter({hasText:"样例 01.pkg"}).count())
        await files.locator("article").filter({hasText:"文件"}).getByRole("button",{name:"打开目录"}).first().click();
      await files.locator("article").filter({hasText:"样例 01.pkg"}).first().waitFor({timeout:25000});
      requireLab(has(await files.locator("main").innerText(),"lab-source","/文件","样例 01.pkg","下载","设备间传送"));
      await shot("sftp");
      await close();
      await close();
      return {fixtureListed:true};
    },
    task:async()=>{
      await open("回环演示 · 构建与板端验证");
      const t=await view("回环演示 · 构建与板端验证","生成演示包","记录包版本");
      requireLab((await header(t)).includes(hosts[kind]));
      await shot("task");
      await press(t,"编辑任务");
      const editor=await view("草稿 · 尚未保存","任务步骤","保存任务");
      await editor.getByRole("tab",{name:/传输并核对文件/}).click();
      await press(editor,"编辑步骤");
      const inline=editor.locator(".inline-form");
      await inline.getByLabel("源位置").waitFor();
      const directory=inline.getByLabel("接收目录");
      const existing=await directory.inputValue();
      requireLab(existing.length>0);
      await shot("editor");
      await directory.fill("/discard-this-draft/");
      await press(editor,"取消");
      await inline.waitFor({state:"hidden"});
      const detail=editor.locator('[role="tabpanel"]:visible');
      requireLab((await detail.innerText()).includes(existing)&&!(await detail.innerText()).includes("discard-this-draft"));
      await close();
      await close();
      return {workflow:true,cancelledDraft:true};
    },
    mismatch:async()=>{
      await open("回环演示 · 构建与板端验证");
      const t=await view("最近运行","执行失败");
      requireLab(await fact(t,"任务编号")===lab.task);
      await t.locator("article").filter({hasText:"执行失败"}).getByRole("button",{name:"查看运行",exact:true}).first().click();
      const r=await view("版本不一致","预期","实际回读");
      requireLab(await fact(r,"运行编号")===lab.stale);
      requireLab(has(await header(r),"未运行")||has(await header(r),"已跳过"));
      requireLab((await fact(r,"预期版本"))!==(await fact(r,"实际回读")));
      await shot("mismatch");
      await close();
      await close();
      return {wrongVersion:lab.stale};
    },
    monitor:async()=>{
      await open("lab-console");
      await view("lab-console","TELNET 终端");
      await deviceCommand("查看设备监测","lab-console");
      const r=await view("设备监测","lab-console","采集时间","来源","本机终端");
      requireLab((await header(r)).includes(hosts[kind]));
      await shot("monitor");
      await close();
      await close();
      return {scope:true};
    },
    conflict:async()=>actions.relay(true),
    relay:async(conflict=false)=>{
      await open("lab-source");
      await press(await view("lab-source","连接与服务","文件"),"文件");
      const files=await view("lab-source","上传至此目录");
      if (!await files.locator("article").filter({hasText:"样例 01.pkg"}).count())
        await files.locator("article").filter({hasText:"文件"}).getByRole("button",{name:"打开目录"}).first().click();
      const row=files.locator("article").filter({hasText:"样例 01.pkg"});
      await row.waitFor({timeout:25000});
      const relay=row.getByRole("button",{name:"设备间传送"});
      if(!await relay.isVisible())await row.locator("details.more summary").click();
      await relay.click();
      await exact(quick,"lab-sink").click();
      await exact(quick,"接收目录").waitFor();
      const target=quick.locator("input:visible").first();
      requireLab(await target.inputValue()==="/");
      if(conflict) await target.fill("/接收");
      await p.keyboard.press("Enter");
      await confirmLab(conflict?"conflict":"relay","开始设备中转","lab-source","lab-sink","127.0.0.1",
        hosts[kind],"/文件/样例 01.pkg",conflict?"/接收/样例 01.pkg":"/样例 01.pkg");
      if(conflict){
        const compare=await view("目标已有同名文件","保留两份","覆盖原文件","/接收/样例 01 (2).pkg");
        const copy=compare.getByRole("radio",{name:/保留两份/});
        requireLab(await copy.isChecked());
        await compare.getByRole("radio",{name:/覆盖原文件/}).check();
        requireLab(await compare.getByRole("button",{name:"覆盖目标文件"}).isVisible() && !await dialog.isVisible());
        await copy.check();
        await shot("conflict");
        await press(compare,"发送副本到 lab-sink");
        await confirmLab("resolve-copy","发送副本到 lab-sink","/接收/样例 01 (2).pkg",
          ...["safe fixture","original fixture"].map(text=>crypto.createHash("sha256").update(text).digest("hex")));
      }
      const r=await view("设备中转","lab-sink","执行完成",conflict?"样例 01 (2).pkg":"样例 01.pkg","校验方式");
      requireLab(await fact(r,"SHA-256")===crypto.createHash("sha256").update("safe fixture").digest("hex"));
      await shot(conflict?"retained":"relay");
      const id=await fact(r,"操作编号");
      await close();
      await close();
      await close();
      return {id,verified:true};
    },
    ti:async()=>{
      await open("独立运行交互测试");
      await exact(quick,"sim-ssh").click();
      const f=await view("本轮参数","sim-ssh","预览命令与资源");
      await f.getByLabel("duration",{exact:true}).fill("0.15");
      await f.getByLabel("mode",{exact:true}).selectOption("async");
      await f.getByLabel("outcome",{exact:true}).selectOption("pass");
      await press(f,"预览命令与资源");
      const preview=await view("预检允许","回环模拟","sim-ssh","sim-prbs","TI RUN","开始测试");
      requireLab(has(await header(preview),"测试设备","127.0.0.1"));
      await shot("ti-preview");
      fs.writeFileSync(path.join(out,"ti.sent"),digest,{flag:"wx",mode:0o600});
      await press(preview,"开始测试");
      const result=await view("sim-prbs","本轮 TI 通过","本轮参数","执行证据");
      requireLab((await fact(result,"设备"))==="sim-ssh");
      const id=await fact(result,"运行编号");
      await shot("ti-result");
      await close();
      await close();
      return {id,current:true};
    },
    coding:async()=>{
      // Use the existing tester session for board A. Keep the editor and terminal independent.
      stage="coding: observe tester";
      const side=await home();
      await exact(side,"全部设备与终端").click();
      const tester=side.locator(".entry").filter({has:side.getByText("sim-ssh",{exact:true})});
      await tester.locator(".children .source").first().click();
      const t=await find("body:has(#main)",v=>has(v,"sim-ssh","仅观察"));
      await t.locator("#main:not([disabled])").waitFor();
      const id=await t.locator("header .identity button[title]").first().getAttribute("title");
      requireLab(/^[a-f0-9]{32}$/.test(id));
      await press(t,"在底部观察");
      const dock=await find("body:has(.dock)",v=>has(v,"sim-ssh","仅观察","展开终端","输入方"));
      await dock.locator("#screen .xterm").waitFor();
      await close();
      stage="coding: project file";
      const tab=await showProjectFile();
      stage="coding: side report";
      await exact(await home(),"上板验证").click();
      await exact(side,"A").click();
      const report=side.locator('[data-area="inspect"] .report');
      await report.getByText("验证通过",{exact:true}).waitFor({timeout:45000});
      requireLab(has(await report.innerText(),"demo-v2","本轮 TI","查看完整报告"));
      requireLab(await tab.isVisible()&&await dock.locator("#screen .xterm").isVisible());
      await shot("coding");
      await press(dock,"停止观察");
      await delay(500);
      await close();
      await home();
      return {editor:"smoke.json",target:"A",session:id};
    },
    split:async()=>{
      stage="split: project and editor groups";
      const tab=await showProjectFile();
      await tab.click();
      await p.keyboard.press("Control+2");
      await p.locator(".editor-group-container").nth(1).waitFor();
      const side=await home();
      await exact(side,"上板验证").click();
      stage="split: filter and open by keyboard";
      const input=side.getByRole("searchbox");
      await input.click();
      await p.keyboard.type("smoke");
      await exact(side,"A").waitFor();
      await p.keyboard.press("ArrowDown");
      const first=side.locator(".results .source:focus");
      requireLab(has(await first.innerText(),"A","smoke"));
      await p.keyboard.press("Enter");
      await side.locator('[data-area="inspect"] .report').getByText("验证通过",{exact:true}).waitFor({timeout:45000});
      const full=side.getByRole("button",{name:"查看完整报告"});
      await full.press("Enter");
      stage="split: preserve code and select a step";
      const r=await view("A · smoke","实际回读","执行证据");
      const width=await r.locator("body").evaluate(e=>innerWidth);
      requireLab(width>=320&&width<=600&&await tab.isVisible());
      const current=r.locator(".deck-list [aria-selected=true]");
      await current.waitFor();
      await shot("split");
      await current.press("Home");
      await p.keyboard.press("ArrowDown");
      requireLab(has(await current.innerText(),"记录包版本"));
      await p.keyboard.press("Enter");
      const back=r.getByRole("button",{name:"返回步骤列表"});
      await back.waitFor();
      await r.getByRole("tabpanel").getByText("记录包版本",{exact:true}).first().waitFor();
      requireLab(await back.evaluate(e=>e===document.activeElement));
      await shot("split-detail");
      await p.keyboard.press("Enter");
      requireLab(await current.evaluate(e=>e===document.activeElement)&&has(await current.innerText(),"记录包版本"));
      requireLab(await r.locator("body").evaluate(e=>e.scrollWidth<=innerWidth+1));
      stage="split: restore filtered board list";
      await side.getByRole("button",{name:/^返回/}).first().press("Enter");
      await input.waitFor();
      requireLab(await input.inputValue()==="smoke");
      await input.fill("");
      const details=p.locator(".tabs-container .tab.active").filter({hasText:"验证结果"});
      await details.locator(".action-label[class*=codicon-close]").first().click();
      await details.waitFor({state:"detached"});
      requireLab(await tab.isVisible());
      await tab.click();
      await close();
      await home();
      return {groupWidth:width,keyboard:true,restored:true};
    },
    template:async()=>{
      stage="template: new draft in disposable manager";
      requireLab(!fs.existsSync(path.join(out,"save-template.sent")));
      const side=await home();
      await exact(side,"常用任务").click();
      await side.getByRole("button",{name:"新建任务",exact:true}).click();
      await press(await view("常用命令","在哪里运行"),"其他任务类型");
      await exact(quick,"传包与人工核对").click();
      const e=await view("传包与人工核对","草稿 · 尚未保存","核对接收目录与文件摘要");
      await e.getByRole("tab",{name:/传包/}).first().click();
      await press(e,"编辑步骤");
      const form=e.locator(".inline-form");
      await form.getByLabel("源文件或上游产物").fill("fixture package.pkg");
      const folder=form.getByLabel("接收目录");
      await folder.fill("/接收");
      await folder.press("Control+Enter");
      await form.waitFor({state:"hidden"});
      const step=e.getByRole("tabpanel");
      requireLab(has(await step.innerText(),"fixture package.pkg","/接收","暂停并核对","目标设备"));
      stage="template: validate and save without execution";
      await press(e,"检查依赖");
      await exact(e,"结构校验通过").waitFor({timeout:30000});
      await shot("validated");
      fs.writeFileSync(path.join(out,"save-template.sent"),digest,{flag:"wx",mode:0o600});
      await press(e,"保存任务");
      const saved=await view("传包与人工核对","尚未绑定","选择设备与目录");
      const id=await fact(saved,"任务编号");
      requireLab(/^wf-[a-f0-9]{32}$/.test(id)&&id!==lab.task);
      await shot("saved");
      await close();
      await close();
      return {id,revision:1};
    },
    positions:async()=>{
      stage="positions: temporary workspace and device";
      const side=await home();
      await exact(side,"常用任务").click();
      await exact(side,"传包与人工核对").click();
      const saved=await view("传包与人工核对","尚未绑定","选择设备与目录");
      requireLab(await fact(saved,"任务编号")===read("template").id);
      await press(saved,"选择设备与目录");
      const f=await view("更换运行位置","工程目录","目标设备");
      requireLab(matchPath(await f.getByLabel("工程目录").inputValue(),lab.project));
      if(bridge)await f.getByLabel("工程目录").fill(path.join(out,"工程 A"));
      await f.getByLabel("目标设备").selectOption("lab-sink");
      await press(f,"继续");
      stage="positions: review paths";
      const paths=await view("核对本次路径和参数","目录与文件","预览实际步骤");
      const to=paths.getByLabel(/传包 · 接收目录/);
      // A different device must not inherit the previous remote directory.
      requireLab(await to.inputValue()===""&&await paths.getByLabel(/传包 · 来源文件/).inputValue()==="fixture package.pkg");
      await to.fill("/接收");
      await shot("paths");
      await press(paths,"预览实际步骤");
      const preview=await view("已预检 · 尚未运行","实际执行步骤","确认运行");
      const text=await preview.locator("main").textContent();
      requireLab(has(text,"lab-sink","fixture package.pkg","/接收","仅本次设置")&&matchPath(text,lab.project));
      await shot("preflight-task");
      await close();
      requireLab(has(await header(saved),"尚未绑定","传包与人工核对"));
      await close();
      return {preflight:true,savedBindings:false,destinationCleared:true};
    },
    binding:async()=>{
      stage="binding: one form reuses reviewed role identities";
      await open("A");
      const board=await view("smoke","核对绑定");
      await press(board,"核对绑定");
      const editor=await view("绑定设备","预览绑定","本机板卡名称");
      const fields=editor.locator("select");
      requireLab(await fields.count()===3);
      requireLab((await fields.evaluateAll(items=>items.map(i=>i.value))).join(",")==="demo-build,demo-loader,sim-ssh");
      requireLab(!(await fields.first().innerText()).includes("sim-ssh"));
      await editor.getByLabel(/本机板卡名称/).fill("回环验证板");
      await shot("binding");
      await press(editor,"预览绑定");
      stage="binding: review and save once";
      const review=await view("回环验证板","保存绑定","尚未保存");
      requireLab(has(await header(review),"demo-build","demo-loader","sim-ssh"));
      await press(review,"保存绑定");
      const saved=await view("回环验证板","已保存本机绑定","查看本机绑定");
      requireLab(!await dialog.isVisible());
      await press(saved,"查看本机绑定");
      await view("回环验证板","核对绑定","当前方案与设备的近期运行");
      await close();
      await close();
      await close();
      return {saved:true,started:false};
    },
    roles:async()=>{
      stage="roles: select a reviewed device in a multi-role run";
      const side=await home();
      await exact(side,"上板验证").click();
      await exact(side,"A").click();
      await side.getByRole("button",{name:"查看完整报告",exact:true}).click();
      const report=await view("A · smoke","验证通过","执行证据");
      const run=await fact(report,"运行编号");
      await press(report,"文件");
      await exact(quick,"sim-ssh").waitFor();
      requireLab(has(await quick.innerText(),"demo-loader","demo-build","sim-ssh"));
      await exact(quick,"sim-ssh").click();
      stage="roles: selected file view";
      const files=await find("header",v=>has(v,"sim-ssh","概览","终端")&&
        (v.includes("文件传输")||v.includes("文件通道未配置")));
      await press(files,"概览");
      stage="roles: tester and active terminal";
      const device=await view("sim-ssh","SSH 终端","连接与服务","另开终端");
      const original=read("coding").session;
      requireLab(has(await device.locator("main").innerText(),"回环 Agent"));
      await shot("tester");
      await press(device,"终端");
      const t=await find("body:has(#main)",v=>has(v,"sim-ssh","回环 Agent","仅观察"));
      requireLab(await t.locator("header .identity button").first().getAttribute("title")===original);
      await t.locator("#main:not([disabled])").waitFor();
      await t.locator(".xterm-rows").getByText(/RESULT.*PASS/).first().waitFor({timeout:15000});
      requireLab(await t.locator("#mode").textContent()==="仅观察");
      await t.locator("#commands .items").getByText("正在读取…").waitFor({state:"hidden"});
      await shot("tester-terminal");
      await t.getByRole("tab",{name:"命令记录"}).press("ArrowRight");
      await t.locator("#events").waitFor();
      requireLab(has(await t.locator("#events").innerText(),"接管终端","回环 Agent"));
      await shot("handoff");
      await p.keyboard.press("ArrowLeft");
      await t.locator("#commands").waitFor();
      await p.keyboard.press("Escape");
      await t.locator("#history").waitFor({state:"hidden"});
      requireLab(await t.locator("#toggle").evaluate(e=>e===document.activeElement));
      await p.keyboard.press("Enter");
      await t.locator("#history").waitFor();
      await close();
      await close();
      await close();
      requireLab(await fact(report,"运行编号")===run);
      await close();
      return {run,session:original,target:"sim-ssh"};
    },
    maintenance:async()=>{
      stage="maintenance: installation boundary";
      const side=await home();
      await press(side,"管理安装与设置");
      const settings=await view("管理安装与设置","管理器运行中","任务与环境");
      const fields=await header(settings);
      requireLab(matchPath(fields,paths.join(root,"state")) && matchPath(fields,paths.join(root,"install")));
      for (const [key,title,anchor] of [
        ["本机凭据","本机凭据","凭据引用"],
        ["备份、导入与恢复","配置与设备包","保存过的本机配置"],
        ["检查接入","Skill 与 MCP","此环境的接入位置"],
        ["过期本机日志","本机过期日志","范围与保留项"],
        ["过期文件暂存","过期文件暂存","范围与保留项"],
        ["任务记录","Agent 任务记录","已登记的任务"]
      ]) {
        stage="maintenance: "+key;
        await press(settings,key);
        const page=await view(title,anchor);
        requireLab((await header(page)).includes(hosts[kind]));
        if(key.startsWith("过期"))requireLab(!(await header(page)).includes("已执行清理"));
        await close();
      }
      stage="maintenance: sandbox refuses program changes";
      await press(settings,"更新与回退");
      const update=await find("header",v=>has(v,"更新与回退",hosts[kind])&&
        (v.includes("隔离开发环境")||v.includes("无法核验发行清单")));
      requireLab(!await update.getByRole("button",{name:/检查可用版本|选择回退版本|核对更新至/}).count());
      await close();
      await close();
      return {settings:7,preview:true,updateDisabled:true};
    },
    catalog:async()=>{
      // Only inspect settings, catalogs and draft fields. No installs, approvals, saved credentials or profile changes.
      stage="catalog: connection methods";
      let side=await home();
      await press(side,"添加设备");
      const entry=await view("设备地址、别名或连接命令","设置登录和端口");
      requireLab(await entry.locator("input:visible").count()===1);
      await press(entry,"设置登录和端口");
      const add=await view("设备名称","终端协议","添加设备");
      await add.getByLabel("终端协议").selectOption("telnet");
      requireLab(await add.getByLabel("Telnet 登录方式").inputValue()==="direct" &&
        !await add.getByLabel("SSH 用户",{exact:true}).isVisible() && !await add.getByLabel("Telnet 用户").isVisible());
      const fileRoute=add.locator('select[name="transfer"]');
      if(!await fileRoute.isVisible())await fileRoute.locator("xpath=ancestor::details/summary").click();
      await fileRoute.selectOption("dedicated");
      requireLab(await add.getByLabel("文件用户").isVisible());
      await shot("add-target");
      await press(add,"取消");
      await delay(400);
      stage="catalog: Helper scope";
      await open("lab-console");
      await view("lab-console","TELNET 终端");
      await deviceCommand("管理设备 Helper","lab-console");
      const helper=await view("Helper · lab-console","检查 Helper 状态","作业存储");
      requireLab((await header(helper)).includes("尚未检查"));
      await shot("helper");
      await close();
      await close();
      stage="catalog: settings";
      side=await home();
      await press(side,"管理安装与设置");
      const settings=await view("管理安装与设置","管理器运行中","任务与环境");
      const fields=await header(settings);
      requireLab(matchPath(fields,paths.join(root,"state")) && matchPath(fields,paths.join(root,"install")));
      await shot("settings");
      await press(settings,"常规设置");
      const form=await view("命令与日志","预览设置变更");
      await press(form,"取消");
      await delay(400);
      for(const [key,title,anchor] of [["管理模板","交互前台与操作模板","添加操作模板"],
        ["管理本机 Agent","本机 Agent","添加 Agent"],["测试与队列","测试与队列","判据与定义"],["任务与环境","常用任务","任务库"]]){
        stage="catalog: "+key;
        await press(settings,key);
        const library=await view(title,anchor);
        requireLab((await header(library)).includes(hosts[kind]));
        if(key==="测试与队列")await shot("queue");
        if(key==="任务与环境")await shot("library");
        await close();
      }
      await close();
      stage="catalog: history";
      side=await home();
      await exact(side,"执行记录").click();
      await exact(side,"查找全部记录").click();
      const records=await view("执行记录","筛选记录","按编号找回");
      await press(records,"筛选记录");
      const filters=await view("筛选执行记录","名称或编号","查找记录");
      await filters.getByLabel("操作类型").selectOption("workflow");
      await filters.getByLabel("状态",{exact:true}).selectOption("failed");
      await press(filters,"查找记录");
      const filtered=await find("main:not(:has([data-area]))",t=>has(t,"执行记录","执行失败","常用任务","筛选记录"));
      requireLab(has(await header(filtered),hosts[kind],"常用任务","执行失败"));
      await shot("history");
      await close();
      await close();
      return {deviceDraft:true,helper:true,settings:true,libraries:4,history:true};
    },
    independent:async()=>{
      await open("lab-console");
      const device=await view("lab-console","另开终端");
      requireLab(has(await device.locator("body").innerText(),"127.0.0.1","TELNET","已连接"));
      fs.writeFileSync(path.join(out,"independent.sent"),digest,{flag:"wx",mode:0o600});
      await press(device,"另开终端");
      requireLab(!await dialog.isVisible() && !await quick.isVisible());
      const t=await find("body",v=>has(v,"lab-console","仅观察","仅回显"));
      const id=await t.locator("header .identity button[title]").first().getAttribute("title");
      requireLab(/^[a-f0-9]{32}$/.test(id)&&id!==lab.session);
      await shot("independent");
      await close();
      await close();
      const result=await actions.terminal();
      return {second:id,original:result.session};
    },
    timing:async()=>{
      const prior=read("verify");
      await open("按原编号找回");
      await quick.waitFor();
      await p.keyboard.insertText(prior.request);
      await delay(400);
      requireLab((await quick.innerText()).includes(prior.request));
      await p.keyboard.press("Enter");
      const r=await view("实际回读","验证通过","本轮 TI");
      requireLab(await fact(r,"请求编号")===prior.request);
      requireLab(await fact(r,"运行编号")===prior.id);
      const refresh=await offer(r,"刷新原记录");
      // Observe the real Webview, without replacing its VS Code bridge or generating DOM events.
      await refresh.evaluate(button=>{
        const main=button.closest("main");
        window.readTimings=[];
        let current;
        button.addEventListener("click",e=>{
          if(!e.isTrusted)return;
          current={start:performance.now()};
          window.readTimings.push(current);
        },true);
        new MutationObserver(()=>{
          if(!current)return;
          const row=current;
          if(main.getAttribute("aria-busy")==="true"&&document.getElementById("status").textContent){
            row.dom=performance.now()-row.start;
            requestAnimationFrame(()=>{row.frame=performance.now()-row.start;});
          }else if(main.getAttribute("aria-busy")==="false"){
            row.complete=performance.now()-row.start;
          }
        }).observe(main,{attributes:true,attributeFilter:["aria-busy"]});
      });
      for(let i=0;i<30;i++){
        if(!await refresh.isVisible())await offer(r,"刷新原记录");
        await refresh.click();
        await r.waitForFunction(n=>{
          const sample=window.readTimings[n];
          return sample&&["frame","dom","complete"].every(k=>Number.isFinite(sample[k]));
        },i,{timeout:20000});
      }
      const samples=await r.evaluate(()=>window.readTimings);
      requireLab(samples.length===30&&samples.every(s=>s.frame<=s.complete));
      const p95=key=>+(samples.map(s=>s[key]).sort((a,b)=>a-b)[28]).toFixed(1);
      const timings={count:samples.length,busyDOM:p95("dom"),busyFrame:p95("frame"),read:p95("complete")};
      console.log("Refresh p95 ms",timings);
      await close();
      return {timings,samples};
    },
    recover:async()=>{
      const prior=read("verify");
      await open("按原编号找回");
      await quick.waitFor();
      await p.keyboard.insertText(prior.request);
      await delay(350);
      requireLab((await quick.innerText()).includes(prior.request));
      await p.keyboard.press("Enter");
      const r=await view("实际回读","验证通过","本轮 TI");
      requireLab(await fact(r,"请求编号")===prior.request);
      requireLab(await fact(r,"运行编号")===prior.id);
      await shot("recovered");
      await close();
      return {original:prior.id};
    }
  };
  for(const mode of ["verify","deploy","batch","background"]) actions[mode]=async()=>{
    const background=mode==="background";
    const batch=mode==="batch"||background,deploy=mode==="deploy",target=deploy?"C":"B";
    const button=batch?"按顺序验证 2 块板":deploy?"在 C 上部署并回读版本":"在 B 上加载并验证";
    if(batch){
      await open("多板验证");
      await exact(quick,"选择同一方案的 2–32 块板").waitFor();
      requireLab(has(await quick.innerText(),"sim-ssh","sim-telnet"));
      await quick.getByRole("checkbox",{name:/Toggle all checkboxes|切换所有复选框/}).click();
      await quick.getByRole("button",{name:/^OK$|^确定$/}).click();
    }else{
      await open(target);
      const action=deploy?"预检部署":"预检上板验证";
      await press(await view(action,deploy?"load":"smoke"),action);
    }
    stage=mode+" preview";
    const review=await view("预检就绪",button);
    const text=await review.locator("main").innerText();
    requireLab(matchPath(text,lab.project)&&has(text,"demo-build","demo-loader",hosts[kind],target,
      deploy?"load":"smoke",deploy?"不运行 TI":"sim-telnet",batch?"sim-ssh":"加载设备版本"));
    if(!deploy)requireLab(text.includes("TI RUN"));
    await shot(mode+"-preview");
    await press(review,button);
    const warn=await dialog.innerText();
    requireLab(has(warn,"工程 A","已派发",hosts[kind],target,button));
    // Never submit a second time if the CDP client loses the original result.
    fs.writeFileSync(path.join(out,mode+".sent"),digest,{flag:"wx",mode:0o600});
    stage=mode+" result";
    await exact(dialog,button).click();
    let record;
    if(background){
      const early=await view("逐板结果","多板验证");
      const request=await fact(early,"批次请求号");
      requireLab(/^vs-[a-f0-9-]{36}$/.test(request)&&read("batch").request!==request);
      const during=(await header(early)).includes("执行中");
      await shot("background-original");
      await close();
      await close();
      // The picker reads the local journal. It must have settled *before* a manual recovery.
      stage="background settlement";
      const end=Date.now()+50000;
      let settled=false;
      while(Date.now()<end){
        await delay(2400);
        await open("按原编号找回");
        await quick.waitFor();
        await p.keyboard.insertText(request);
        await delay(420);
        const text=await quick.innerText();
        requireLab(text.includes(request));
        if(text.includes("执行完成")){
          settled=true;
          break;
        }
        await p.keyboard.press("Escape");
        await delay(200);
      }
      requireLab(settled);
      await p.keyboard.press("Enter");
      const original=await view("逐板结果","执行完成");
      requireLab(await fact(original,"批次请求号")===request);
      requireLab(await original.locator(".batch-row[role=tab]").filter({hasText:"验证通过"}).count()===2);
      await shot("background-recovered");
      await close();
      return {request,closedWhileRunning:during,settled};
    }else if(batch){
      const r=await find("header",t=>has(t,"多板验证","执行完成"),75000);
      const tabs=r.locator(".batch-row[role=tab]");
      const rows=await tabs.allInnerTexts();
      requireLab(rows.length===2&&rows.every(row=>has(row,"demo-v2","验证通过")));
      for(let i=0;i<2;i++){
        await tabs.nth(i).click();
        const selected=r.locator('[role="tabpanel"]:visible');
        requireLab((await selected.textContent()).includes("包 SHA-256"));
        requireLab((await selected.innerText()).includes("查看单板报告"));
      }
      record={request:await fact(r,"批次请求号"),passed:2};
    }else{
      const verdict=deploy?"部署完成 · 未运行 TI":"验证通过";
      const r=await find("header",t=>has(t,verdict,target+" · "+(deploy?"load":"smoke"),"本轮 TI"),75000);
      requireLab(await fact(r,"预期版本")==="demo-v2"&&await fact(r,"实际回读")==="demo-v2");
      requireLab(await fact(r,"本轮 TI")===(deploy?"未运行":"通过"));
      const inspector=await sidebar();
      const compact=inspector.locator('[data-area="inspect"] .report');
      await compact.getByText(verdict,{exact:true}).waitFor({timeout:22000});
      requireLab(has(await compact.innerText(),"demo-v2","查看完整报告"));
      record={request:await fact(r,"请求编号"),id:await fact(r,"运行编号"),verdict};
      requireLab(/^[0-9a-f]{32}$/.test(record.id));
    }
    requireLab(/^vs-[a-f0-9-]{36}$/.test(record.request));
    await shot(mode+"-result");
    await close();
    await close();
    if(!batch)await close();
    return record;
  };
  if(selected.length && selected[0]!=="environment" && !p.frames().some(f=>f.url().includes("fake.html"))){
    // A fresh CDP client may not see webviews created before it attached. Only refresh this empty test workbench.
    requireLab((await p.locator(".tabs-container .tab").count())===0 && !await dialog.isVisible());
    await p.keyboard.press("Control+Shift+P");
    await quick.locator("input:visible").first().waitFor();
    await p.keyboard.insertText("Developer: Reload Webviews");
    await exact(quick,"Developer: Reload Webviews").click();
  }
  for(const phase of selected.length?selected:phases){
    stage=phase;
    if(phase!=="environment"){
      const env=read("environment");
      requireLab(env.kind===kind&&env.lab===lab.run&&env.digest===digest);
      if(phase!=="proof")requireLab(read("proof").original===lab.run);
    }
    const result=await actions[phase]();
    fs.writeFileSync(marker(phase),JSON.stringify({kind,lab:lab.run,digest,...result})+"\n",{mode:0o600});
    console.log("PASS "+phase);
  }
}
smoke().then(()=>process.exit(0)).catch(error=>{
  // Do not print the page, connection address, DOM fragments or authorization material.
  const line=String(error.stack).split("\n").filter(s=>!s.includes("at requireLab ")).find(s=>s.includes("workbench.cjs:"));
  console.error("Stopped at "+stage+" ("+error.name+", "+(line?.match(/workbench\.cjs:\d+/)?.[0]??"editor")+")");
  process.exit(1);
});
