"use strict";
// Run against a real, private Chromium context with the packaged webview CSP.
const {test,before,after} = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const {chromium} = require("../../../scripts/browser/node_modules/playwright");
const {panels,fixture,extension,origin} = require("./host.cjs");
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
  await p.locator("summary").click();
  await p.getByRole("button",{name:"打开"}).last().focus();
  names.unshift("新增");
  await update();
  assert.equal(await p.evaluate(()=>document.activeElement.closest("article")?.querySelector("h3").textContent),"设备 B");
  assert.equal(await p.locator("details").getAttribute("open"),"");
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
