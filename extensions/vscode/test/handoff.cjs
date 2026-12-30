"use strict";
// Test only. An independent browser and VS Code extension host use the actual
// isolated manager. No personal UI, device, credentials or saved browser state.
const assert = require("node:assert/strict");
const path = require("node:path");
const {promisify} = require("node:util");
const run = promisify(require("node:child_process").execFile);
const {chromium} = require("../../../scripts/browser/node_modules/playwright");

async function sample(frame,page,selector,key,n) {
  await frame.evaluate(({selector,key})=>{
    const root=document.querySelector(selector);
    const count=()=>root.textContent.split(key).length-1;
    const before=count(), keys=[], samples=[], blocks=[];
    const observeBlocks=entries=>entries.forEach(e=>blocks.push([e.startTime,e.startTime+e.duration]));
    const longTasks=PerformanceObserver.supportedEntryTypes.includes("longtask") ?
      new PerformanceObserver(list=>observeBlocks(list.getEntries())) : null;
    longTasks?.observe({type:"longtask"});
    const capture=e=>{if(e.key===key&&e.isTrusted)keys.push(performance.now());};
    const observer=new MutationObserver(()=>{
      const visible=count()-before, now=performance.now();
      while(samples.length<Math.min(keys.length,visible))samples.push(now-keys[samples.length]);
    });
    window.addEventListener("keydown",capture,true);
    observer.observe(root,{subtree:true,childList:true,characterData:true});
    window.rmgSample={samples,end(){
      window.removeEventListener("keydown",capture,true);
      observer.disconnect();
      if(longTasks){observeBlocks(longTasks.takeRecords());longTasks.disconnect();}
      const slow=samples.flatMap((ms,i)=>ms>75 ? [i] : []);
      const blocked=slow.filter(i=>blocks.some(([start,end])=>start<=keys[i]+samples[i] && end>=keys[i]));
      return {samples,typed:keys.length,echoed:count()-before,slow:slow.length,blocked:longTasks?blocked.length:null};
    }};
  },{selector,key});
  await page.keyboard.type(key.repeat(n),{delay:25});
  await frame.waitForFunction(n=>window.rmgSample.samples.length===n,n,{timeout:15000});
  const result=await frame.evaluate(()=>window.rmgSample.end());
  assert.equal(result.typed,n);
  assert.equal(result.echoed,n);
  const timings=result.samples.sort((a,b)=>a-b);
  const percentile=p=>Number(timings[Math.ceil(n*p)-1].toFixed(1));
  return {count:n,p50:percentile(.5),p95:percentile(.95),p99:percentile(.99),max:percentile(1),
    above75:result.slow,overlapLongTask:result.blocked};
}

module.exports=async({p,kind,lab,profile,root,bridge,out,open,find,press,shot,dialog,close,stage})=>{
  assert.ok(process.platform==="win32"&&["windows","bridge"].includes(kind));
  assert.ok(bridge ? /^bridge-[a-f0-9]{12}$/.test(profile) : /^preview-[a-f0-9]{12}$/.test(profile)&&root===out);
  assert.equal(out,path.resolve(__dirname,"../../../.test-state/vscode",profile));
  assert.ok(/^[a-f0-9]{32}$/.test(lab.session));
  const fixture=async args=>{
    const common=["--json","--no-autostart","--home",bridge ? root+"/state" : path.join(root,"state")];
    const exe=bridge ? path.join(process.env.SystemRoot,"System32","wsl.exe") :
      path.resolve(__dirname,"../../../.venv/Scripts/python.exe");
    const prefix=bridge ? ["--distribution",bridge.distribution,"--user",bridge.user,"--cd","/","--exec",root+"/install/bin/rmg"] :
      ["-I","-m","remote_mng"];
    const {stdout}=await run(exe,[...prefix,...common,...args],{cwd:out,windowsHide:true,timeout:30000});
    return JSON.parse(stdout);
  };
  stage("fixture");
  const original=await fixture(["session","get",lab.session]);
  assert.ok(original.id===lab.session && original.target==="lab-console" && original.protocol==="telnet" &&
    original.state==="open" && original.shared && original.control_state==="unclaimed");
  const target=await fixture(["target","get",original.target]);
  assert.equal(target.config.host,"127.0.0.1");
  const browser=await chromium.launch({executablePath:process.env.RMG_BROWSER_EXECUTABLE||undefined});
  try {
    stage("open original");
    const web=await browser.newPage({viewport:{width:1300,height:840}});
    web.setDefaultTimeout(18000);
    // Forward the test-only launch to the disposable browser without
    // extracting, persisting, logging or returning authentication material.
    const launch=await fixture(["ui","--no-open","--session",lab.session]);
    assert.ok(launch.destination.session===lab.session && launch.scope==="personal_local_console" &&
      /^http:\/\/127\.0\.0\.1:\d+\/ui\/#/.test(launch.url));
    await web.goto(launch.url);
    const screen=web.locator("#session-terminal");
    await screen.getByText("仅回显",{exact:false}).first().waitFor();
    await open("共享终端 "+lab.session.slice(0,7));
    const t=await find("body",text=>text.includes("lab-console")&&text.includes("仅观察"));
    if(await t.locator("header .identity button").first().getAttribute("title")!==lab.session)throw new Error("Wrong echo session");
    stage("verification code");
    await press(t,"配对此窗口");
    const ticket=t.locator("#pairing");
    await ticket.waitFor();
    const code=(await ticket.textContent()).match(/核对 ([0-9A-F]{8})/)[1];
    await web.locator("#editor-access").click();
    const row=web.locator("#editor-access-list section").filter({hasText:lab.session});
    assert.ok((await row.innerText()).includes(code));
    await row.getByRole("button",{name:"允许此窗口"}).click();
    const details=await web.locator("#action-description").innerText();
    assert.ok(details.includes(code)&&details.includes(lab.session)&&details.includes("lab-console"));
    await web.locator("#action-confirm").click();
    await row.getByText("撤销配对").waitFor();
    stage("paired observer");
    await t.locator("#main[data-action=claim]").waitFor();
    const view=await fixture(["session","get",lab.session]);
    assert.equal(view.control_state,"unclaimed");
    assert.equal(view.cursor,original.cursor);
    await web.locator("#editor-access-close").click();
    await p.bringToFront();
    stage("explicit claim");
    await t.locator("#main").click();
    await t.locator("#main[data-action=release]").waitFor();
    assert.ok(!await dialog.isVisible());
    const claimed=await fixture(["session","get",lab.session]);
    assert.equal(claimed.id,original.id);
    assert.equal(claimed.target,original.target);
    assert.equal(claimed.cursor,original.cursor);
    assert.notEqual(claimed.control_state,"unclaimed");
    stage("VS Code echo");
    await t.locator("#screen").click({position:{x:45,y:40}});
    await p.keyboard.type("editor-");
    await t.locator(".xterm-rows").getByText("editor-",{exact:false}).first().waitFor();
    const editor=await sample(t,p,".xterm-rows","q",200);
    await p.keyboard.press("Enter");
    await t.locator(".xterm-rows").getByText("lab@board",{exact:false}).last().waitFor();
    await shot("typing");
    const written=await fixture(["session","get",lab.session]);
    assert.ok(written.cursor>original.cursor+200);
    stage("revoke while writing");
    await web.locator("#editor-access").click();
    await row.getByText("撤销配对").click();
    await t.locator("#main[data-action=pair]").waitFor();
    await p.bringToFront();
    await t.locator("#screen").click({position:{x:45,y:40}});
    await p.keyboard.type("not-delivered");
    await p.waitForTimeout(480);
    const after=await fixture(["session","get",lab.session]);
    assert.equal(after.cursor,written.cursor);
    assert.notEqual(after.control_state,"unclaimed");
    stage("browser takeover");
    await web.locator("#editor-access-close").click();
    await web.locator("#session-claim").click();
    const approve=web.locator("#action-confirm");
    const release=web.locator("#session-release");
    await web.locator("#session-release:visible, #action-confirm:visible").first().waitFor();
    if(await approve.isVisible())await approve.click();
    stage("browser owns");
    await release.waitFor();
    await screen.click({position:{x:130,y:44}});
    stage("browser echo");
    const dashboard=await sample(web,web,"#session-terminal .xterm-rows","z",200);
    await web.keyboard.press("Enter");
    await t.locator(".xterm-rows").getByText("zzzzzz",{exact:false}).first().waitFor();
    const observed=await fixture(["session","get",lab.session]);
    assert.ok(observed.cursor>after.cursor+200);
    await close();
    console.log("Loopback keydown to visible echo in ms",{editor,dashboard});
    return {editor,dashboard,pairedOnlyObserved:true,revocationBlockedWrites:true,sharedSession:true};
  } finally { await browser.close(); }
};
