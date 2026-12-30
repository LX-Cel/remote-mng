"use strict";
// Run against a real, private Chromium context with the packaged webview CSP.
const {test,before,after} = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const {chromium} = require("../../../scripts/browser/node_modules/playwright");
const {panels,fixture,extension,origin,vscode} = require("./host.cjs");
const {terminal} = require("../dist/terminal");
const {Pages,act} = require("../dist/ui");
const {form} = require("../dist/form");

let browser;
before(async()=>{ browser = await chromium.launch({executablePath:process.env.RMG_BROWSER_EXECUTABLE || undefined}); });
after(async()=>{ await browser?.close(); });

async function render(t,panel) {
  const p = await browser.newPage({viewport:{width:700,height:500}});
  p.setDefaultTimeout(4000);
  const errors = [];
  p.on("pageerror",e => errors.push(e.message));
  p.on("console",m => { if (m.type()==="error") errors.push(m.text()); });
  await p.route("**/*",route=>{
    const url = new URL(route.request().url());
    assert.equal(url.origin,origin);
    if (url.pathname === "/") return route.fulfill({contentType:"text/html",body:panel.webview.html});
    if (url.pathname === "/favicon.ico") return route.fulfill({status:204,body:""});
    assert.match(url.pathname,/^\/(dist\/terminal|media)\/[\w.-]+\.(?:js|css)$/);
    return route.fulfill({path:path.join(extension.fsPath,url.pathname)});
  });
  await p.addInitScript(()=>{
    window.messages = [];
    window.acquireVsCodeApi = ()=>({postMessage:m=>window.messages.push(m)});
  });
  await p.goto(origin);
  t.after(async()=>{ panel.dispose(); await p.close(); assert.deepEqual(errors,[]); });
  return p;
}
async function deliver(p,m) {
  await p.evaluate(m=>new Promise(resolve=>{
    window.postMessage(m,"*");
    requestAnimationFrame(()=>requestAnimationFrame(()=>resolve()));
  }),m);
}
const sent = p=>p.evaluate(()=>window.messages.filter(m=>m.type==="input").map(m=>m.data));
async function setup(t) {
  await terminal(fixture(),{id:"lab"});
  const panel = panels.at(-1);
  const p = await render(t,panel);
  await p.waitForFunction(()=>window.messages.some(m=>m.type==="ready"));
  await deliver(p,{type:"reset"});
  await deliver(p,{type:"output",page:{offset:0,data:"设备就绪\r\n$ "},frame:"first",live:true});
  await p.waitForFunction(()=>window.messages.some(m=>m.type==="drawn" && m.frame==="first"));
  const state = {type:"state",frame:"first",writer:"空闲",offset:12,event:1,mode:"空闲",mine:false,active:true,
    action:"claim",title:"接管终端",inputToken:"lease-a",canInput:true};
  await deliver(p,state);
  const focus = ()=>p.locator("#screen").click({position:{x:36,y:30}});
  await focus();
  return {p,state,focus};
}
async function waitInput(p,n) {
  await p.waitForFunction(n=>window.messages.filter(m=>m.type==="input").length>=n,n);
}
test("idle typing coalesces only after receipt, loss and lease change discard unsent input",async t=>{
  const {p,state,focus} = await setup(t);
  await p.keyboard.press("a");
  await waitInput(p,1);
  await p.keyboard.type("bc");
  assert.deepEqual(await sent(p),["a"]);
  const owned = {...state,mine:true,writer:"你正在输入",inputToken:"lease-b"};
  await deliver(p,owned);
  await deliver(p,{type:"ack",ok:true});
  await waitInput(p,2);
  assert.deepEqual(await sent(p),["a","bc"]);
  await p.keyboard.type("stale");
  await deliver(p,{...state,inputToken:"lease-c"});
  await deliver(p,{type:"ack",ok:true});
  await focus();
  await p.keyboard.press("x");
  await waitInput(p,3);
  await p.keyboard.type("lost");
  await deliver(p,{type:"lost",message:"通道断开"});
  await deliver(p,{type:"ack",ok:true});
  assert.deepEqual(await sent(p),["a","bc","x"]);
  assert.equal(await p.locator("#main").innerText(),"重新观察原终端");
});
test("synthetic keys, automatic terminal replies and read-only text cannot cause input",async t=>{
  const {p,state,focus} = await setup(t);
  const area = p.locator(".xterm-helper-textarea");
  await area.dispatchEvent("keydown",{key:"x",code:"KeyX",keyCode:88,bubbles:true});
  await area.dispatchEvent("input",{inputType:"insertText",data:"bad",bubbles:true});
  await p.keyboard.press("a");
  await waitInput(p,1);
  await deliver(p,{...state,mine:true});
  await deliver(p,{type:"ack",ok:true});
  await deliver(p,{type:"output",page:{offset:12,data:"\x1b[5n\x1b[6n\x1b[c\x1b]52;c;YmFk\x07"},frame:"next",live:true});
  await p.waitForFunction(()=>window.messages.some(m=>m.frame==="next" && m.type==="drawn"));
  await deliver(p,{...state,canInput:false,inputToken:""});
  await focus();
  await p.keyboard.type("readonly");
  await p.keyboard.press("Enter");
  assert.deepEqual(await sent(p),["a"]);
});
test("Chinese composition, Enter and reviewed multiline paste stay ordered",async t=>{
  const {p,state} = await setup(t);
  await deliver(p,{...state,mine:true});
  const session = await p.context().newCDPSession(p);
  await session.send("Input.imeSetComposition",{text:"中文",selectionStart:2,selectionEnd:2});
  await session.send("Input.insertText",{text:"中文"});
  await waitInput(p,1);
  await deliver(p,{type:"ack",ok:true});
  await p.keyboard.press("Enter");
  await waitInput(p,2);
  await deliver(p,{type:"ack",ok:true});
  assert.deepEqual(await sent(p),["中文","\r"]);
  await p.context().grantPermissions(["clipboard-write","clipboard-read"],{origin});
  await p.evaluate(()=>navigator.clipboard.writeText("first\nsecond"));
  await p.keyboard.press("Control+v");
  await waitInput(p,3);
  assert.equal(await p.evaluate(()=>window.messages.filter(m=>m.type==="input").at(-1).paste),true);
  assert.deepEqual(await sent(p),["中文","\r","first\rsecond"]);
});

test("keyboard focus remains on the same record after inserts, scroll is contained at 320px",async t=>{
  const pages = new Pages(extension);
  let names = ["设备 A","设备 B"];
  const selected = [];
  pages.show("list","设备",async()=>({
    kicker:"开发机 / 工程",title:"设备",status:"就绪",facts:[["摘要","a".repeat(128)]],
    sections:[{title:"设备列表",rows:names.map(title=>({title,actions:[act("打开",()=>selected.push(title))]}))},
      {title:"原始命令",code:'echo $(date) && printf "<span>word</span>"'},{title:"核对",collapsed:true,note:"内容"}]
  }));
  const panel = panels.at(-1);
  const p = await render(t,panel);
  await p.setViewportSize({width:320,height:520});
  async function update() {
    await panel.webview.receive({type:"ready"});
    await deliver(p,panel.outbox.at(-1));
  }
  await update();
  assert.equal(await p.locator("pre").textContent(),'echo $(date) && printf "<span>word</span>"');
  await p.getByText("编号与校验信息",{exact:true}).click();
  assert.equal(await p.getByRole("button",{name:"复制摘要"}).count(),1);
  await p.getByText("核对",{exact:true}).click();
  await p.getByRole("button",{name:"打开"}).last().focus();
  names.unshift("新增");
  await update();
  assert.equal(await p.evaluate(()=>document.activeElement.closest("article")?.querySelector("h3").textContent),"设备 B");
  assert.equal(await p.locator("details[open]").count(),2);
  assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth),320);
  await p.keyboard.press("Enter");
  await p.keyboard.press("Enter");
  const messages = await p.evaluate(()=>window.messages.filter(m=>m.type==="action"));
  assert.equal(messages.length,1);
  assert.equal(await p.locator("main").getAttribute("aria-busy"),"true");
  await panel.webview.receive(messages[0]);
  assert.deepEqual(selected,["设备 B"]);
  const refreshed=panel.outbox.at(-1);
  assert.equal(refreshed.complete,true);
  await deliver(p,refreshed);
  assert.equal(await p.locator("main").getAttribute("aria-busy"),"false");
  assert.equal(await p.locator('[aria-disabled="true"]').count(),0);
  await panel.webview.receive(messages[0]);
  assert.deepEqual(selected,["设备 B"]);
});
test("forms handle hidden inputs, advanced fields, stale submissions, and host validation",async t=>{
  const submitted = [];
  const fields = [
    {label:"终端",name:"type",options:[["ssh","SSH"],["telnet","Telnet"]]},
    {label:"用户名",name:"user",required:true,when:["type","ssh"]},
    {label:"绑定设备",name:"device",initial:"板卡 A",locked:true},
    {label:"脚本",name:"script",lines:3,initial:'echo "$(date)"\n<&>'}];
  form(fixture(),"连接","核对目标",[{title:"设备",fields},{title:"高级",advanced:true,
    fields:[{name:"port",label:"端口",required:true,type:"number",min:1,max:65535}]}],"预览",
    async data=>{ submitted.push(data);return false; });
  const panel = panels.at(-1);
  const p = await render(t,panel);
  await p.setViewportSize({width:320,height:680});
  await p.getByLabel("用户名").fill("old");
  await p.getByLabel("终端").selectOption("telnet");
  assert.equal(await p.getByLabel("用户名").isVisible(),false);
  const submit = p.getByRole("button",{name:"预览"});
  await submit.click();
  assert.equal(await p.getByLabel("端口").isVisible(),true);
  await p.getByLabel("端口").fill("2323");
  await submit.click();
  const m = await p.evaluate(()=>window.messages.at(-1));
  assert.equal(m.type,"review");
  assert.equal(m.values.user,undefined);
  assert.equal(m.values.script,'echo "$(date)"\n<&>');
  await panel.webview.receive({...m,id:"old"});
  await panel.webview.receive({...m,values:{...m.values,port:"65536"}});
  assert.equal(submitted.length,0);
  assert.match(panel.outbox.at(-1).notice,/端口/);
  await panel.webview.receive({...m,values:{...m.values,device:"其他",user:"bad",extra:"ignored"}});
  assert.equal(submitted.length,1);
  assert.deepEqual({...submitted[0]},{type:"telnet",port:"2323",user:"",device:"板卡 A",script:m.values.script});
  assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth),320);
});

// Render production pages and handle messages on both sides of the VS Code bridge.
async function mount(t,panel=panels.at(-1)) {
  const p=await render(t,panel);
  async function flush() {
    const messages=await p.evaluate(()=>window.messages.splice(0));
    for (const message of messages) await panel.webview.receive(message);
    for (const result of panel.outbox.splice(0)) await deliver(p,result);
    return messages;
  }
  await flush();
  return {p,flush};
}
async function size(p,width,theme="light",height=870) {
  await p.setViewportSize({width,height});
  await p.evaluate(theme=>{document.body.className="vscode-"+theme;},theme);
  await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  const actual=await p.evaluate(()=>document.documentElement.scrollWidth);
  assert.equal(actual,width,"Horizontal overflow at "+width+" in "+theme);
}
async function proof(p,name) {
  if(process.env.RMG_CAPTURE_WEBVIEWS!=="1")return;
  const dir=path.resolve(__dirname,"../../../.test-state/vscode/apple-visual");
  require("node:fs").mkdirSync(dir,{recursive:true});
  await p.screenshot({path:path.join(dir,name+".png"),animations:"disabled"});
}
function sessionScope() {
  return {...fixture(),title:"WSL · Ubuntu  /  CTP-Firmware",nav:{open:async()=>{}},pages:new Pages(extension)};
}
const point={target:"板卡 B",target_generation:"test-board-generation",target_config_fingerprint:"a".repeat(64),key:"loader",label:"加载节点"};
const epoch=new Date(2026,11,26,14,31,30).getTime()/1000;
const run={
  id:"board-b",name:"完整上板验证",state:"failed",verdict:"fail",request_id:"receipt-01",revision:"13",
  verification:{mode:"verify",suite:"smoke",target:"板卡 B"},nodes:[point],tests_skipped:1,
  timeline:[
    {id:"build",kind:"local",label:"构建固件",state:"succeeded",started_at:epoch+0,finished_at:epoch+18},
    {id:"send",kind:"transfer",label:"传输校验",role:"loader",state:"succeeded",started_at:epoch+18,finished_at:epoch+24,
      delivered_file:"/out/board.pkg",sha256:"e".repeat(64),verification:"sha256",needs:["build"]},
    {id:"load",kind:"remote",label:"加载版本",role:"loader",state:"succeeded",started_at:epoch+24,finished_at:epoch+36,needs:["send"]},
    {id:"read",kind:"remote",label:"回读版本",role:"loader",state:"failed",started_at:epoch+36,finished_at:epoch+37,needs:["load"],
      version_id:"v2.4.0",expected_version:"v2.4.1",exit_code:0,version_matched:false,session_id:"shell-01"},
    {id:"ti",label:"TI 测试",role:"loader",kind:"test",state:"skipped",needs:["read"]}
  ]
};
const button=(p,name)=>p.getByRole("button",{name,exact:true});
test("report anchors the failure, carries version evidence, and keeps the selected step on refresh and narrow screens",async t=>{
  const {resultPage}=require("../dist/reports");
  const s=sessionScope();
  const opened=[];
  s.nav.open=async(key,ref)=>opened.push({key,ref});
  let reads=0,copied="";
  const previous=vscode.env;
  vscode.env={clipboard:{writeText:async value=>{copied=value;}}};
  t.after(()=>{vscode.env=previous;});
  s.pages.show("board","板卡 B",async()=>{ reads++; return resultPage(s,run,true); });
  const panel=panels.at(-1);
  const {p,flush}=await mount(t,panel);
  const selected=p.locator('[role=tabpanel]:visible');
  assert.equal(await p.locator("header mark").innerText(),"0");
  assert.match(await selected.innerText(),/加载版本.*执行完成/);
  assert.match(await selected.innerText(),/board.pkg/);
  await size(p,1170,"dark");
  await proof(p,"report-dark");
  await button(p,"复制当前步骤输出").click();
  await flush();
  assert.equal(reads,1);
  assert.match(copied,/实际回读.*v2.4.0/);
  await p.getByRole("tab",{name:/构建固件/}).click();
  await p.keyboard.press("ArrowDown");
  assert.match(await selected.innerText(),/传输校验/);
  await panel.webview.receive({type:"ready"});
  await flush();
  assert.match(await selected.innerText(),/传输校验/);
  for (const [w,theme] of [[940,"light"],[770,"dark"],[620,"light"],[470,"high-contrast"],[375,"high-contrast-light"],[320,"light"]])
    await size(p,w,theme);
  await p.getByRole("tab",{name:/回读版本/}).click();
  assert.match(await selected.innerText(),/实际回读/);
  await button(p,"返回步骤列表").click();
  assert.equal(await p.getByRole("tab",{name:/回读版本/}).getAttribute("aria-selected"),"true");
  await button(p,"文件").click();
  await flush();
  assert.deepEqual(opened,[{key:"filesHome",ref:{name:point.target,target_generation:point.target_generation,
    target_config_fingerprint:point.target_config_fingerprint}}]);
});

test("relay compare never resolves a radio choice on change, and pins the exact conflict on confirmation",async t=>{
  const {fileReport}=require("../dist/files");
  const s=sessionScope();
  const commands=[],warnings=[];
  const original=vscode.window.showWarningMessage;
  vscode.window.showWarningMessage=async(title,options,action)=>{warnings.push(options.detail); return action;};
  t.after(()=>{vscode.window.showWarningMessage=original;});
  const file={operation_id:"relay-01",state:"waiting",direction:"relay",target:"板卡 B",source_target:"板卡 A",
    source_remote_path:"/out/board.pkg",remote_path:"/opt/firmware/board.pkg",
    conflict:{id:"conflict-01",source_bytes:50541363,destination_bytes:50226790,source_sha256:"1".repeat(64),
      destination_sha256:"2".repeat(64),destination_path:"/opt/firmware/board.pkg",copy_candidate:"/opt/firmware/board (2).pkg"}};
  s.runtime={get:async()=>file,submit:async args=>commands.push(args)};
  fileReport(s,file);
  const {p,flush}=await mount(t);
  await size(p,1100);
  await proof(p,"relay-light");
  assert.equal(await p.getByRole("radio",{name:/保留两份/}).isChecked(),true);
  assert.equal(await button(p,"覆盖目标文件").count(),0);
  await p.getByRole("radio",{name:/覆盖原文件/}).check();
  assert.deepEqual(await flush(),[]);
  assert.deepEqual(commands,[]);
  await size(p,320,"dark");
  await button(p,"覆盖目标文件").click();
  await flush();
  assert.equal(warnings.length,1);
  assert.match(warnings[0],/无法撤销/);
  assert.ok(warnings[0].includes(file.remote_path)&&warnings[0].includes(file.conflict.destination_sha256));
  assert.deepEqual(commands,[["file","resolve","relay-01","overwrite","--conflict-id","conflict-01"]]);
});
test("task step edits stay inside the draft and preserve host validation, ordering and cancellation",async t=>{
  const {editTask,template}=require("../dist/author");
  const s=sessionScope(), definition=template("build");
  definition.name="完整上板验证";
  definition.steps[2].destination_dir="/opt/firmware/";
  editTask(s,{definition});
  const {p,flush}=await mount(t);
  await size(p,1150,"light");
  await p.getByRole("tab",{name:/传输产物/}).click();
  await button(p,"编辑步骤").click();
  await flush();
  await proof(p,"editor-light");
  await p.locator(".inline-form summary").click();
  assert.equal(await p.getByLabel("步骤编号").getAttribute("readonly"),"");
  await p.getByLabel("步骤名称").fill("传输校验");
  await p.getByLabel("前置步骤").fill("missing");
  await button(p,"更新草稿").click();
  await flush();
  assert.match(await p.getByRole("alert").innerText(),/不存在/);
  assert.equal(await p.getByLabel("步骤名称").inputValue(),"传输校验");
  await p.getByLabel("前置步骤").fill("version");
  await p.keyboard.press("Control+Enter");
  await flush();
  assert.equal(await p.locator(".inline-form").count(),0);
  assert.match(await p.locator("[role=tabpanel]:visible").innerText(),/传输校验/);
  await button(p,"下移").click();
  await flush();
  assert.match(await p.getByRole("tab").nth(3).innerText(),/传输校验/);
  const transfer=p.getByRole("tab",{name:/传输校验/});
  await transfer.press("Alt+ArrowUp");
  await flush();
  assert.match(await p.getByRole("tab").nth(2).innerText(),/传输校验/);
  assert.ok(await transfer.evaluate(el=>document.activeElement===el));
  await transfer.dragTo(p.getByRole("tab").last());
  await flush();
  assert.match(await p.getByRole("tab").last().innerText(),/传输校验/);
  assert.match(await p.locator("[role=tabpanel]:visible").innerText(),/version/);
  await size(p,320);
  await transfer.click();
  await button(p,"编辑步骤").click();
  await flush();
  await size(p,320,"high-contrast");
  await p.locator(".inline-form summary").click();
  await p.getByLabel("步骤名称").fill("临时标题");
  await button(p,"取消").click();
  await flush();
  assert.doesNotMatch(await p.locator("main").innerText(),/临时标题/);
  assert.equal(definition.steps[2].label,"传输产物");
});

test("sidebar keeps each filter with the list, opens the pinned report and routes its original session",async t=>{
  const {Sidebar}=require("../dist/sidebar"), {Item}=require("../dist/views"), {resultPage}=require("../dist/reports");
  const panel=vscode.window.createWebviewPanel(), s=sessionScope(), actions=[];
  s.root={name:"CTP-Firmware"};
  s.nav.observe=async id=>actions.push(["observe",id]);
  const hardware=["A","B","C"].map(name=>new Item("板卡 "+name,"chip","device",{name},"SSH"));
  const records=[new Item("回读版本","history","activity",{id:"read1"},"未通过")];
  const sidebar=new Sidebar(extension,{
    scope:()=>s,read:area=>area==="devices" ? hardware : area==="records" ? records : [],reveal:()=>{},
    open:async (key,data)=>actions.push([key,data])
  });
  t.after(()=>sidebar.dispose());
  sidebar.select("B");
  sidebar.resolveWebviewView(panel);
  const {p,flush}=await mount(t,panel);
  for(const width of [300,220,180,265])await size(p,width,"dark");
  await proof(p,"sidebar-home");
  assert.match(await p.locator("[aria-current=page]").innerText(),/板卡 B/);
  hardware.push(...["D","E","F","G"].map(name=>new Item("板卡 "+name,"chip","device",{name},"SSH")));
  sidebar.select("G");
  await flush();
  assert.equal(await p.locator(".hardware .entry").count(),6);
  assert.match(await p.locator("[aria-current=page]").innerText(),/板卡 G/);
  await button(p,"查找设备与终端").click();
  await flush();
  const search=p.getByRole("searchbox");
  await search.fill("不存在");
  assert.ok(await p.getByText("没有匹配项").isVisible());
  await search.fill("板卡 B");
  hardware.unshift(new Item("测试设备","chip","device",{name:"test"}));
  sidebar.select("B");
  await flush();
  assert.equal(await search.inputValue(),"板卡 B");
  assert.equal(await p.locator(".results button:visible").count(),1);
  await search.press("ArrowDown");
  await p.keyboard.press("Enter");
  await flush();
  assert.deepEqual(actions,[["device",{name:"B"}]]);
  await button(p,"返回工作区").click();
  await flush();
  await button(p,"执行记录").click();
  await flush();
  assert.equal(await search.inputValue(),"");
  await search.fill("回读");
  sidebar.inspect(resultPage(s,run,true),true);
  await flush();
  for(const [width,theme] of [[180,"light"],[240,"high-contrast"],[300,"dark"]])await size(p,width,theme);
  await proof(p,"sidebar-dark");
  assert.equal(await p.locator("mark").innerText(),"0");
  await button(p,"终端").click();
  await flush();
  await button(p,"查看完整报告").click();
  await flush();
  assert.deepEqual(actions.slice(1),[["observe","shell-01"],["boardReport",{id:"board-b"}]]);
  await button(p,"返回执行记录").click();
  await flush();
  assert.equal(await search.inputValue(),"回读");
});

test("bottom observer accepts only read cursors, pauses while hidden, and never accepts a lease or terminal input",async t=>{
  const {Observer}=require("../dist/observer");
  const panel=vscode.window.createWebviewPanel(), observer=new Observer(), s=sessionScope();
  const calls=[], opened=[], session={id:"dock-sample",target:"板卡 B",state:"open",controller:"agent"};
  s.nav.open=async(...args)=>opened.push(args);
  s.runtime.get=async args=>{
    calls.push(args);
    if (args[1]==="get") return session;
    if (calls.length===2) return {session,next_event:2,output:{data:"已加载 board.pkg\r\n",offset:0,next_offset:20,eof:true}};
    return {session:{...session,state:"closed"},next_event:4,output:{data:"$ ",offset:24,gap:true,next_offset:26,eof:true}};
  };
  await observer.open(s,session.id);
  observer.resolveWebviewView(panel);
  t.after(()=>observer.dispose());
  const {p,flush}=await mount(t,panel);
  await p.waitForFunction(()=>window.messages.some(m=>m.type==="drawn"));
  await size(p,935,"dark",215);
  await proof(p,"observer-dark");
  assert.match(await p.locator("header").innerText(),/输入方 Agent/);
  await p.locator("#screen").click({position:{x:30,y:20}});
  await p.keyboard.type("test");
  assert.deepEqual(await sent(p),[]);
  const drawn=await p.evaluate(()=>window.messages.find(m=>m.type==="drawn"));
  for(const type of ["claim","pair","input","stop-fake"])await panel.webview.receive({...drawn,type});
  await panel.webview.receive({...drawn,frame:"stale"});
  assert.equal(calls.length,2);
  panel.hide();
  await flush();
  assert.equal(calls.length,2);
  panel.show();
  await new Promise(r=>setImmediate(r));
  await flush();
  await p.waitForFunction(()=>window.messages.some(m=>m.type==="drawn"));
  await flush();
  assert.match(await p.locator("#mode").innerText(),/历史有缺口.*会话已结束/);
  await size(p,320,"light",210);
  await button(p,"展开终端").click();
  await flush();
  assert.deepEqual(opened,[["terminal",{id:session.id}]]);
  await button(p,"停止观察").click();
  await flush();
  assert.deepEqual(calls,[
    ["session","get",session.id],
    ["session","observe",session.id,"--offset","0","--after-event","0","--wait","0"],
    ["session","observe",session.id,"--offset","20","--after-event","2","--wait","3"]
  ]);
  assert.equal(panel.webview.html,"");
});

test("changing transfer direction only changes the preview, including when the visible page refreshes",async t=>{
  const {fileHistory}=require("../dist/files"), s=sessionScope(), actions=[];
  s.runtime={get:async()=>({}),install:{host:{title:"SSH · dev-linux"}}};
  s.nav.open=async key=>actions.push(key);
  fileHistory(s);
  const {p,flush}=await mount(t);
  await size(p,1030);
  await p.getByRole("tab",{name:"设备互传"}).click();
  await proof(p,"transfers-light");
  assert.match(await p.getByRole("tabpanel").innerText(),/dev-linux/);
  await size(p,320,"dark");
  await p.getByRole("tab",{name:"设备互传"}).press("ArrowLeft");
  assert.deepEqual(await flush(),[]);
  await panels.at(-1).webview.receive({type:"ready"});
  await flush();
  assert.deepEqual(actions,[]);
  await button(p,"下载文件").click();
  await flush();
  assert.deepEqual(actions,["download"]);
});

test("batch identifies the failed readback, keeps row selection and never gives unstarted boards an invented outcome",async t=>{
  const {batchReport}=require("../dist/reports");
  const s=sessionScope(), requests=[];
  const request_id="batch-sample";
  const before=run.timeline.map(step=>({...step}));
  const summary={...run,id:"run-A",target:"板卡 A",request_id:"batch-a",
    verdict:"pass",state:"succeeded",test_verdict:"pass",tests_skipped:0,
    timeline:[],evidence:before.map(step=>({...step,state:"succeeded",...(step.id==="read" ?
      {version_matched:true,version_id:"v2.4.1"} : step.id==="ti" ? {started_at:epoch+37,finished_at:epoch+52} : {})}))};
  const batch={request_id,state:"failed",runs:[summary,{...run,target:"板卡 B",timeline:[],evidence:before}],not_started:["板卡 C"]};
  s.runtime={get:async args=>{requests.push(args);return batch;}};
  batchReport(s,{request_id});
  const {p,flush}=await mount(t);
  await size(p,1150,"dark");
  const tab=p.getByRole("tab",{name:/板卡 B/});
  const last=p.getByRole("tab",{name:/板卡 C/});
  assert.equal(await tab.getAttribute("aria-selected"),"true");
  assert.equal(await tab.locator("mark").innerText(),"0");
  assert.match(await tab.innerText(),/37 秒/);
  assert.match(await p.getByRole("tab",{name:/板卡 A/}).innerText(),/52 秒/);
  await proof(p,"batch-dark");
  assert.match(await last.innerText(),/未启动/);
  await last.click();
  assert.equal(await p.getByRole("tabpanel").getByRole("button").count(),0);
  assert.match(await p.getByRole("tabpanel").innerText(),/尚未派发/);
  summary.evidence[0].started_at=undefined;
  await panels.at(-1).webview.receive({type:"ready"});
  await flush();
  assert.equal(await last.getAttribute("aria-selected"),"true");
  assert.doesNotMatch(await p.getByRole("tab",{name:/板卡 A/}).innerText(),/52 秒/);
  for(const w of [890,720,650,480,320])await size(p,w,"light");
  await tab.click();
  assert.match(await p.getByRole("tabpanel").innerText(),/v2.4.0/);
  await button(p,"返回板卡列表").click();
  assert.equal(requests.length,2);
  for(const args of requests)assert.deepEqual(args,["verify","resume","--request-id",request_id,"--wait","0"]);
});

test("a shell without SFTP still opens the correct device and re-renders without another remote read",async t=>{
  const {filesHome}=require("../dist/files");
  const {Failure}=require("../dist/model");
  const s=sessionScope(), reads=[];
  const target={name:point.target,target_generation:point.target_generation,target_config_fingerprint:point.target_config_fingerprint};
  s.checked=async()=>target;
  s.runtime={install:{host:{title:"WSL · Ubuntu"}},get:async args=>{
    if(args[1]==="endpoint")return {available:true,host:"localhost",port:22};
    reads.push(args);
    throw new Failure("unsupported","ChannelOpenError");
  }};
  await filesHome(s,{name:target.name});
  const {p,flush}=await mount(t);
  await filesHome(s,{name:target.name});
  await flush();
  assert.equal(reads.length,1);
  assert.match(await p.locator("main").innerText(),/SFTP/);
  assert.doesNotMatch(await p.locator("main").innerText(),/ChannelOpenError|上传至此目录/);
  await p.getByRole("button",{name:"概览",exact:true}).waitFor();
});

test("opening files reads once, retains the snapshot across refresh, and addresses the exact listed path",async t=>{
  const {filesHome}=require("../dist/files");
  const s=sessionScope(), reads=[], opened=[];
  const target={name:point.target,target_generation:point.target_generation,target_config_fingerprint:point.target_config_fingerprint};
  const filename="中文 固件 ".repeat(20)+".tar.gz";
  s.nav.open=async (key,data)=>opened.push({key,data});
  s.checked=async()=>target;
  s.runtime={install:{host:{title:"WSL · Ubuntu"}},get:async args=>{
    if(args[1]==="endpoint") return {available:true,username:"files",host:"localhost",port:22};
    reads.push(args);
    return {...target,path:"/上次目录",entries:[{kind:"file",name:filename,path:"/上次目录/"+filename,size:203}],truncated:false};
  }};
  await filesHome(s,{name:point.target});
  const {p,flush}=await mount(t);
  assert.equal(reads.length,1);
  assert(reads[0].includes("--remember"));
  await panels.at(-1).webview.receive({type:"ready"});
  await flush();
  for(const [w,theme] of [[1100,"dark"],[701,"light"],[320,"high-contrast-light"]])await size(p,w,theme);
  assert.equal(reads.length,1);
  assert.deepEqual(reads[0].slice(0,4),["file","list",point.target,"--remember"]);
  assert.match(await p.locator("main").innerText(),/上次目录/);
  const row=p.locator("article[data-key]").first();
  await row.locator(".more summary").click();
  const menu=row.locator(".menu");
  await menu.waitFor();
  await p.waitForFunction(()=>document.querySelector("article[data-key] .menu").getBoundingClientRect().left>=0);
  const rect=await menu.boundingBox();
  assert.ok(rect.x>=0 && rect.x+rect.width<=320);
  await p.keyboard.press("Escape");
  assert.ok(!await menu.isVisible());
  await row.getByRole("button",{name:"下载",exact:true}).click();
  await flush();
  assert.deepEqual(opened,[{key:"download",data:{directory:"/上次目录",name:point.target,remote:"/上次目录/"+filename,reviewed:target}}]);
  assert.equal(reads.length,1);
});

test("a fresh accepted run follows the currently selected board without stealing a manually pinned record",async t=>{
  const {Sidebar}=require("../dist/sidebar"), {Item}=require("../dist/views"), {resultPage}=require("../dist/reports");
  const panel=vscode.window.createWebviewPanel(), s=sessionScope(), opened=[];
  const ref={target:"板卡 B",suite:"smoke",workflow_id:"suite-workflow"};
  const item=new Item(ref.target,"chip","boardHome",ref,"smoke");
  s.root={name:"CTP-Firmware"};
  s.project=()=>"test";
  s.targets=async()=>[];
  s.runtime={...s.runtime,get:async args=>args[0]==="project" ? {suites:[{suite:"smoke",targets:[ref],sha256:"recipe"}]}:{runs:[]}};
  const sidebar=new Sidebar(extension,{
    scope:()=>s,read:area=>area==="boards" ? [item] : [],reveal:()=>{},open:async (key,data)=>opened.push([key,data])
  });
  t.after(()=>sidebar.dispose());
  sidebar.resolveWebviewView(panel);
  const {p,flush}=await mount(t,panel);
  await button(p,"上板验证").click();
  await flush();
  await p.getByText("板卡 B",{exact:true}).click();
  await flush();
  const accepted={...run,workflow_id:ref.workflow_id,
    verification:{...run.verification,source:"project",recipe_sha256:"recipe"}};
  sidebar.followBoard(s,{...accepted,workflow_id:"elsewhere"});
  await flush();
  assert.ok(await p.getByText("暂无匹配记录").isVisible());
  sidebar.followBoard(s,accepted);
  await flush();
  assert.ok(await p.getByText("版本不一致",{exact:true}).isVisible());
  await button(p,"查看完整报告").click();
  await flush();
  sidebar.inspect(resultPage(s,{...accepted,id:"pinned-previous"},true),true);
  sidebar.followBoard(s,{...accepted,id:"newer"});
  await flush();
  await button(p,"查看完整报告").click();
  await flush();
  assert.deepEqual(opened,[["boardReport",{id:accepted.id}],["boardReport",{id:"pinned-previous"}]]);
});

test("overview ignores stale sessions from a replaced board and never treats a live shell as a verified file channel",async t=>{
  const {device}=require("../dist/devices");
  const s=sessionScope(), opened=[], reads=[];
  const target={name:"board-"+("x".repeat(48)),target_generation:"rev-2",target_config_fingerprint:"d".repeat(64),
    config:{host:"2001:db8::20",protocol:"telnet",port:23,transfer:{username:"files"}}};
  const {name,target_generation,target_config_fingerprint}=target;
  const current={id:"1357abcd1234",target:name,target_generation,target_config_fingerprint,state:"open",shared:true};
  s.checked=async()=>target;
  s.nav.open=async(key,data)=>opened.push([key,data]);
  s.runtime={get:async args=>{
    reads.push(args[0]);
    if(args[0]==="monitor")return {...current,summary:{last_confirmed_at:epoch,system_logins:2,channels:{file:{state:"online"}}},stale:true};
    if(args[0]==="session")return {active:[current,{...current,id:"old-generation-1",target_generation:"rev-1"},
      {...current,id:"wrong-config-1",target_config_fingerprint:"c".repeat(64)}]};
    if(args[0]==="file")return {available:true,username:"file-user",host:"example.invalid",port:22};
    assert.fail("unexpected lookup");
  }};
  await device(s,{name});
  const {p,flush}=await mount(t);
  assert.deepEqual(reads,["file","session","monitor"]);
  const page=await p.locator("main").innerText();
  assert.match(page,/观测已过期/);
  assert.doesNotMatch(page,/尚未确认|1357abcd|观察原终端|后台作业/);
  assert.match(page,/共享终端/);
  assert.equal(await p.getByRole("button",{name:/^观察终端$|^终端$/}).count(),1);
  assert.equal(await p.getByRole("button",{name:/^传文件$|^文件$/}).count(),1);
  assert.doesNotMatch(page,/old-gene|wrong-co/);
  for(const [w,theme] of [[920,"light"],[600,"dark"],[320,"high-contrast"]])await size(p,w,theme);
  await button(p,"终端").click();
  await flush();
  await button(p,"文件").click();
  await flush();
  assert.deepEqual(opened,[["terminal",{id:current.id}],["filesHome",{name,target_generation,target_config_fingerprint}]]);
});

test("overview shows only available channels and one action opens a fresh shell",async t=>{
  const {device}=require("../dist/devices");
  const s=sessionScope(), opened=[];
  const target={name:"lab",target_generation:"gen",target_config_fingerprint:"fp",display_name:"开发板",
    config:{host:"local",protocol:"ssh",allowed_actions:["session"]}};
  s.deviceCount=1;
  s.groupCount=0;
  s.checked=async()=>target;
  s.nav.open=async(key,data)=>opened.push([key,data]);
  s.runtime={get:async args=>{
    if(args[0]==="monitor")return {...target,target:"lab",summary:{}};
    if(args[0]==="session")return {active:[]};
    assert.fail("no file endpoint lookup for a restricted account");
  }};
  await device(s,{name:"lab"});
  const {p,flush}=await mount(t);
  assert.doesNotMatch(await p.locator("main").innerText(),/文件|监测|作业|尚无近期记录|未采集/);
  assert.equal(await p.getByRole("button",{name:/切换设备/}).count(),0);
  await button(p,"打开终端").click();
  await flush();
  assert.deepEqual(opened,[["connect",{name:"lab",target_generation:"gen",target_config_fingerprint:"fp"}]]);
});

test("management retains long host paths and readable actions at narrow widths without performing a maintenance action",async t=>{
  const {manage}=require("../dist/settings");
  const s=sessionScope(), opened=[];
  const root="/workspace/"+("very-long-segment-".repeat(8))+"/install";
  s.runtime={install:{root,home:root+"/state",host:{account:"fixture-only"}},get:async args=>{
    if(args.join(" ")==="server status")return {running:true,pid:1000,version:"preview"};
    if(args.join(" ")==="settings get")return {revision:3};
    assert.fail("Unexpected access");
  }};
  s.nav.open=async key=>opened.push(key);
  manage(s);
  const {p,flush}=await mount(t);
  assert.ok((await p.locator("header").textContent()).includes(root+"/state"));
  for(const [w,theme] of [[1190,"light"],[770,"dark"],[380,"high-contrast"],[320,"high-contrast-light"]])await size(p,w,theme);
  for(const name of ["管理本机 Agent","更新与回退","任务与环境","测试与队列"]){
    await button(p,name).click();
    await flush();
  }
  assert.deepEqual(opened,["agents","maintenance","taskLibrary","testLibrary"]);
});

test("terminal history and keyboard tabs keep the original receipt and cannot send display text back to the shell", async t=>{
  const {p}=await setup(t);
  const title="echo <img src=unused> "+("long-argument-".repeat(16));
  await deliver(p,{type:"commands",items:[{key:"local-ref",appearance:"good",title,status:"已完成",when:"12:00"}]});
  await deliver(p,{type:"events",items:[{title:"预约接管",status:"等待归还",appearance:"info"}]});
  await size(p,1080,"dark");
  const item=p.locator("#commands .items button");
  assert.equal(await item.getAttribute("title"),title);
  assert.equal(await item.locator("img").count(),0);
  await item.click();
  assert.deepEqual(await p.evaluate(()=>window.messages.filter(m=>m.type==="action").map(m=>m.action)),["block:local-ref"]);
  await size(p,320,"high-contrast",650);
  assert.ok(await p.locator("#history").isHidden());
  await button(p,"显示或隐藏记录").click();
  await p.keyboard.press("ArrowRight");
  assert.equal(await p.getByRole("tab",{name:"交接记录"}).getAttribute("aria-selected"),"true");
  assert.match(await p.getByRole("tabpanel").innerText(),/预约接管/);
  await p.keyboard.press("Escape");
  assert.equal(await p.evaluate(()=>document.activeElement.id),"toggle");
  assert.deepEqual(await sent(p),[]);
});

test("connection picker stays available without Windows rmg and discloses the active WSL account at narrow widths",async t=>{
  const {Sidebar}=require("../dist/sidebar"),{Item}=require("../dist/views");
  const panel=vscode.window.createWebviewPanel(),s=sessionScope(),opened=[];
  const distro="Ubuntu-24.04-开发环境";
  s.root={name:"本地工程和几个非常长的目录 · 子模块"};
  s.runtime.install={bridge:{choice:{distribution:distro}},host:{title:"Windows → WSL",account:"editor"}};
  const sidebar=new Sidebar(extension,{scope:()=>s,read:()=>[],reveal(){},open:async key=>opened.push(key)});
  t.after(()=>sidebar.dispose());
  sidebar.reset(new Item("选择管理器","network","connection",{},"","未找到 Windows 受管安装。"));
  sidebar.resolveWebviewView(panel);
  const {p,flush}=await mount(t,panel);
  await size(p,184);
  await button(p,"选择管理器").click();
  await flush();
  assert.deepEqual(opened,["connection"]);
  sidebar.reset(new Item("重新核对版本","network","environment",{reason:"editor_incompatible"},"",
    "已找到 Ubuntu 的管理器 0.40.0，当前版本缺少完整的编辑器协议。"));
  await flush();
  assert.ok(await p.getByText("需要配套版本").isVisible());
  assert.match(await p.locator("main").innerText(),/0\.40\.0/);
  assert.equal(await button(p,"启动此环境的管理器").count(),0);
  sidebar.update();
  await new Promise(r=>setTimeout(r,90));
  await flush();
  for(const [width,theme] of [[180,"light"],[220,"high-contrast"],[255,"dark"],[320,"light"]])await size(p,width,theme);
  const manager=p.getByRole("button",{name:/选择管理器 · WSL · Ubuntu-24\.04-开发环境 .*editor/});
  await manager.focus();
  await manager.press("Enter");
  await flush();
  assert.deepEqual(opened,["connection","connection"]);
  assert.ok(await p.getByRole("button",{name:/选择工程与运行环境 · 本地工程/}).isVisible());
});


test("zoom stays inside the terminal and only a paired SSH writer can propose a new grid",async t=>{
  const {p,state,focus}=await setup(t);
  const sizes=()=>p.evaluate(()=>window.messages.filter(m=>m.type==="resize"));
  const size=async()=>Number(await p.locator("#font-size").innerText());
  const initial=await size();
  const rect=await p.locator("#screen").boundingBox();
  await p.keyboard.press("Control+=");
  assert.equal(await size(),initial+1);
  await p.mouse.wheel(0,50);
  assert.deepEqual(await sizes(),[]);
  await deliver(p,{...state,protocol:"TELNET",mine:true});
  await p.locator("#font-down").click();
  assert.equal(await size(),initial);
  assert.deepEqual(await sizes(),[]);
  await deliver(p,{...state,protocol:"SSH",inputToken:"second",mine:true});
  await focus();
  await p.keyboard.down("Control");
  await p.mouse.wheel(0,-120);
  await p.keyboard.up("Control");
  await p.waitForFunction(n=>Number(document.querySelector("#font-size").textContent)>n,initial);
  await p.keyboard.press("Control+0");
  assert.equal(await size(),initial);
  assert.ok((await sizes()).every(m=>m.inputToken==="second"&&m.cols>1&&m.rows>0));
  assert.ok((await sizes()).length>1);
  assert.deepEqual(await sent(p),[]);
  assert.deepEqual(await p.locator("#screen").boundingBox(),rect);
});

test("reading history holds exactly one page until back at the live edge",async t=>{
  const {p}=await setup(t);
  const send=(data,frame)=>deliver(p,{type:"output",page:{offset:12,data},frame,live:true});
  await send("read this\r\n".repeat(180),"history");
  const drawn=frame=>p.waitForFunction(f=>window.messages.some(m=>m.type==="drawn"&&m.frame===f),frame);
  await drawn("history");
  await p.mouse.wheel(0,-900);
  await p.locator("#bottom").waitFor({state:"visible"});
  await send("queued-output\r\n","waiting");
  assert.equal(await p.locator("#bottom").innerText(),"查看新输出");
  assert.equal(await p.evaluate(()=>window.messages.some(m=>m.type==="drawn"&&m.frame==="waiting")),false);
  await p.locator("#bottom").click();
  await drawn("waiting");
  assert.deepEqual(await sent(p),[]);
});


test("a full terminal ID reveals only that session and its parents, then restores group state",async t=>{
  const {Sidebar}=require("../dist/sidebar"), {Item,sessionItem}=require("../dist/views");
  const panel=vscode.window.createWebviewPanel(), s=sessionScope(), actions=[];
  const sessions=["session-number-a","session-number-b"].map(id=>sessionItem({id,target:"mock",shared:true}));
  const device=new Item("远端板","chip","device",{name:"mock"},"SSH","",sessions);
  const group=new Item("机架一","folder","",{},"1","",[device]);
  const sidebar=new Sidebar(extension,{
    scope:()=>s,read:area=>area==="devices" ? [group] : [],reveal:()=>{},
    open:async (key,data)=>actions.push([key,data])
  });
  t.after(()=>sidebar.dispose());
  sidebar.resolveWebviewView(panel);
  const {p,flush}=await mount(t,panel);
  await button(p,"查找设备与终端").click();
  await flush();
  const search=p.getByRole("searchbox");
  const details=p.locator(".subgroup");
  await search.fill("session-number-b");
  assert.equal(await details.evaluate(e=>e.open),true);
  assert.equal(await p.locator(".children button:visible").count(),1);
  assert.ok(!await p.getByText("没有匹配项").isVisible());
  await p.locator(".children button:visible").click();
  await flush();
  assert.deepEqual(actions,[["terminal",{id:"session-number-b"}]]);
  await search.fill("");
  assert.equal(await details.evaluate(e=>e.open),false);
  await details.locator("summary").click();
  await button(p,"返回工作区").click();
  await flush();
  await button(p,"查找设备与终端").click();
  await flush();
  assert.equal(await details.evaluate(e=>e.open),true);
});

test("read-only feedback never displaces the output or triggers a remote resize",async t=>{
  const {p,state,focus}=await setup(t);
  await deliver(p,{...state,canInput:false,inputToken:"",action:"pair",hint:"仅观察。"});
  await focus();
  const box=await p.locator("#screen").boundingBox();
  await p.keyboard.press("a");
  await p.locator("#note").getByText(/仅观察/).waitFor({timeout:3000});
  assert.deepEqual(await p.locator("#screen").boundingBox(),box);
  assert.deepEqual(await sent(p),[]);
  await deliver(p,{...state,paired:"已配对",hint:"聚焦后输入"});
  assert.equal(await p.locator("#note").innerText(),"");
  assert.ok(await p.locator("#guidance").isVisible());
});
