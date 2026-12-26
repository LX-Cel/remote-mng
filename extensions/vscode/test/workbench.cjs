"use strict";
// Opt in on a newly created, disposable desktop profile. Never use a personal editor window.
const {chromium}=require("../../../scripts/browser/node_modules/playwright");
const fs=require("node:fs");
const path=require("node:path");
const crypto=require("node:crypto");

const [profile,kind,...selected]=process.argv.slice(2);
const hosts={windows:"Windows",wsl:"WSL",ssh:"Remote SSH"};
const base=path.resolve(__dirname,"../../../.test-state/vscode");
const phases=["environment","proof","terminal","files","task","verify","deploy","batch","recover","background","timing","mismatch","monitor","relay","ti","independent"];
let stage="input";
function requireLab(ok) { if(!ok)throw new Error("fixture mismatch"); }
function has(text,...values){return values.every(item=>text.includes(item));}

async function smoke(){
  requireLab(/^[a-z][a-z0-9-]{1,50}$/.test(profile)&&Object.hasOwn(hosts,kind));
  requireLab(selected.every(name=>phases.includes(name)));
  const out=path.join(base,profile);
  requireLab(fs.realpathSync(out)===out);
  const lab=JSON.parse(fs.readFileSync(path.join(out,"lab.json"),"utf8"));
  const paths=kind==="windows"?path.win32:path.posix;
  const root=paths.dirname(lab.project);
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
  const side=p.locator(".sidebar");
  const exact=(parent,text)=>parent.getByText(text,{exact:true}).first();
  const open=async text=>{
    const area=text==="lab-source"||text==="lab-console"||text.startsWith("共享终端")?"设备与终端":text==="按原编号找回"?"执行记录":undefined;
    if(area){
      const list=side.locator('.monaco-list[aria-label="'+area+'"]');
      for(let i=0;i<6&&!await exact(side,text).isVisible();i++){
        await list.hover();
        await p.mouse.wheel(0,text==="lab-console"||text.startsWith("共享终端")?-850:850);
        await delay(280);
      }
    }
    await exact(side,text).click();
  };
  const shot=label=>p.screenshot({path:path.join(out,label+".png")});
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
    throw new Error("webview did not match");
  };
  const view=(...needles)=>find("main",text=>has(text,...needles));
  const press=(f,name)=>f.getByRole("button",{name,exact:true}).first().click();
  const header=async f=>f.locator("header").innerText();
  const close=async()=>{
    const tabs=p.locator(".tabs-container .tab");
    const count=await tabs.count();
    await p.locator(".tabs-container .tab.active .action-label[class*=codicon-close]").first().click();
    await delay(480);
    requireLab((await tabs.count())<count);
  };
  const fact=async(f,name)=>{
    const field=f.locator("header dl div").filter({has:f.getByText(name,{exact:true})});
    return (await field.locator("dd").innerText()).trim();
  };
  const prove=async()=>{
    stage="find original Agent run";
    await open("A");
    const a=await view("smoke",lab.run,"查看证据");
    const row=a.locator("article").filter({hasText:lab.run});
    await row.getByRole("button",{name:"查看证据",exact:true}).click();
    const r=await view(lab.run,"A · smoke","实际回读","执行证据");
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
  const actions={
    environment:async()=>{
      await p.locator('.activitybar [aria-label="remote-mng"]').first().click();
      const title="核对 "+hosts[kind];
      await side.getByText(new RegExp("^"+title)).first().click();
      const warning=await dialog.innerText();
      requireLab(has(warning,title.slice(3),"核对并使用")&&matchPath(warning,paths.join(root,"install"))&&
        matchPath(warning,paths.join(root,"state")));
      await exact(dialog,"核对并使用").click();
      await exact(side,"B").waitFor({timeout:35000});
      await shot("sidebar");
      return {installation:true};
    },
    proof:async()=>{await prove();return {original:lab.run};},
    terminal:async()=>{
      await open("共享终端 "+lab.session.slice(0,7));
      const t=await find("body",text=>has(text,"lab-console","仅观察",lab.session.slice(0,8)));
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
      await close();
      return {session:lab.session,unchanged:true};
    },
    files:async()=>{
      await open("lab-source");
      const d=await view("lab-source","浏览目录");
      await press(d,"浏览目录");
      await exact(quick,"文件").click();
      await exact(quick,"样例 01.pkg").waitFor();
      requireLab(has(await quick.innerText(),"lab-source","文件","样例 01.pkg"));
      await shot("sftp");
      await p.keyboard.press("Escape");
      await delay(300);
      await close();
      return {fixtureListed:true};
    },
    task:async()=>{
      await open("回环演示 · 构建与板端验证");
      const t=await view("回环演示 · 构建与板端验证","生成演示包","记录包版本");
      requireLab((await header(t)).includes(hosts[kind]));
      await shot("task");
      await close();
      return {workflow:true};
    },
    mismatch:async()=>{
      await open("回环演示 · 构建与板端验证");
      const t=await view("最近运行",lab.task,"执行失败");
      await t.locator("article").filter({hasText:"执行失败"}).getByRole("button",{name:"查看运行",exact:true}).first().click();
      const r=await view(lab.stale,"版本不一致","预期","实际回读");
      requireLab(has(await header(r),"未运行")||has(await header(r),"已跳过"));
      requireLab((await fact(r,"预期版本"))!==(await fact(r,"实际回读")));
      await shot("mismatch");
      await close();
      await close();
      return {wrongVersion:lab.stale};
    },
    monitor:async()=>{
      await open("lab-console");
      const d=await view("lab-console","查看监测");
      await press(d,"查看监测");
      const r=await view("设备监测","lab-console","采集时间","来源","本机终端");
      requireLab((await header(r)).includes(hosts[kind]));
      await shot("monitor");
      await close();
      await close();
      return {scope:true};
    },
    relay:async()=>{
      await open("lab-source");
      await press(await view("lab-source","浏览目录"),"浏览目录");
      await exact(quick,"文件").click();
      await exact(quick,"样例 01.pkg").click();
      await exact(quick,"传至另一台设备").click();
      await exact(quick,"lab-sink").click();
      await exact(quick,"接收目录").waitFor();
      const target=quick.locator("input:visible").first();
      requireLab(await target.inputValue()==="/");
      await p.keyboard.press("Enter");
      await confirmLab("relay","开始设备中转","lab-source","lab-sink","127.0.0.1",hosts[kind],"/文件/样例 01.pkg");
      const r=await view("设备中转","lab-sink","执行完成","样例 01.pkg","SHA-256");
      requireLab(await fact(r,"SHA-256")===crypto.createHash("sha256").update("safe fixture").digest("hex"));
      await shot("relay");
      const id=await fact(r,"操作编号");
      await close();
      await close();
      return {id,verified:true};
    },
    ti:async()=>{
      await open("独立运行交互测试");
      await exact(quick,"sim-ssh").click();
      await exact(quick,"sim-prbs").click();
      const f=await view("本轮参数","sim-ssh","预览命令与资源");
      await f.getByLabel("duration",{exact:true}).fill("0.15");
      await f.getByLabel("mode",{exact:true}).selectOption("async");
      await f.getByLabel("outcome",{exact:true}).selectOption("pass");
      await press(f,"预览命令与资源");
      const preview=await view("预检允许","回环模拟","sim-ssh","sim-prbs","TI RUN","提交本轮测试");
      requireLab(has(await header(preview),"不会传包或加载版本","127.0.0.1"));
      await shot("ti-preview");
      await press(preview,"提交本轮测试");
      await confirmLab("ti","提交本轮测试","sim-ssh","sim-prbs","127.0.0.1","TI RUN");
      const result=await view("sim-prbs","本轮 TI 通过","本轮参数","执行证据");
      requireLab((await fact(result,"设备"))==="sim-ssh");
      const id=await fact(result,"运行编号");
      await shot("ti-result");
      await close();
      await close();
      return {id,current:true};
    },
    independent:async()=>{
      await open("lab-console");
      await press(await view("lab-console","另开终端"),"另开终端");
      await exact(quick,"独立共享 Shell").click();
      await confirmLab("independent","新建终端","lab-console","127.0.0.1","TELNET","不发送额外命令");
      const t=await find("body",v=>has(v,"lab-console","仅观察","仅回显"));
      const id=await t.locator("header .identity span[title]").first().getAttribute("title");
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
      const r=await view(prior.id,prior.request,"验证通过");
      requireLab(await fact(r,"运行编号")===prior.id);
      const refresh=r.getByRole("button",{name:"刷新原记录",exact:true});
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
      const r=await view(prior.id,prior.request,"验证通过");
      requireLab(await fact(r,"运行编号")===prior.id);
      await shot("recovered");
      await close();
      return {original:prior.id};
    }
  };
  for(const mode of ["verify","deploy","batch","background"]) actions[mode]=async()=>{
    const background=mode==="background";
    const batch=mode==="batch"||background,deploy=mode==="deploy",target=deploy?"C":"B";
    const button=batch?"按顺序验证 2 块板":deploy?"部署并回读版本":"开始上板验证";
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
      const early=await view("逐板结果","批次请求号");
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
      const original=await view(request,"逐板结果","执行完成");
      requireLab((await original.locator("main").innerText()).split("验证通过").length===3);
      await shot("background-recovered");
      await close();
      return {request,closedWhileRunning:during,settled};
    }else if(batch){
      const r=await find("main",t=>has(t,"逐板结果","批次请求号","执行完成")&&t.split("验证通过").length===3,75000);
      const rows=await r.locator("section article").allInnerTexts();
      requireLab(rows.length===2&&rows.every(row=>has(row,"回读版本","demo-v2","包 SHA-256","验证通过")));
      record={request:await fact(r,"批次请求号"),passed:2};
    }else{
      const verdict=deploy?"部署完成 · 未运行 TI":"验证通过";
      const r=await find("header",t=>has(t,verdict,target+" · "+(deploy?"load":"smoke"),"本轮 TI"),75000);
      requireLab(await fact(r,"预期版本")==="demo-v2"&&await fact(r,"实际回读")==="demo-v2");
      requireLab(await fact(r,"本轮 TI")===(deploy?"未运行":"通过"));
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
