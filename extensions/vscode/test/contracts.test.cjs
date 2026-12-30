"use strict";
const assert = require("node:assert/strict");
const {test} = require("node:test");
const fs = require("node:fs/promises");
const path = require("node:path");
const {EventEmitter} = require("node:events");
const {PassThrough} = require("node:stream");
const {extension,fixture,vscode} = require("./host.cjs");
const {wire,Failure,errorMessage,verdict,publicData,display,identifier} = require("../dist/model");

test("task and history use the reviewed destination and session creation time", () => {
  const {taskLocation,activityTitle}=require("../dist/model");
  const task={devices:["constructor","lab"],target_display_names:{lab:"板 A"},
    environments:[{id:"other",devices:["qa"],target_display_names:{qa:"板 B"}}]};
  assert.equal(taskLocation(task),"constructor → 板 A");
  assert.equal(taskLocation({...task,default_environment_id:"other"}),"板 B");
  assert.equal(taskLocation({...task,default_environment_id:"gone"}),"待选择");
  const first={kind:"session",created_at:1700000000,updated_at:1700000040,target:"lab",target_display_name:"板 A"};
  assert.match(activityTitle(first),/板 A/);
  assert.notEqual(activityTitle(first),activityTitle({...first,created_at:1700000005}));
  assert.equal(activityTitle(first),activityTitle({...first,updated_at:1700000100}));
});
const {hostKind,hash,discover,inside,Runtime} = require("../dist/runtime");
const {Journal,lookup,outstanding} = require("../dist/journal");
const {Scope} = require("../dist/scope");
const {EditorPipe} = require("../dist/pipe");
const {resultPage} = require("../dist/reports");
const {testOutcome,parameterFields,parameterValues} = require("../dist/testing");
const {escape} = require("../dist/ui");

async function directory(t) {
  const parent = path.resolve(__dirname,"../../../.test-state/vscode/tests");
  await fs.mkdir(parent,{recursive:true});
  const root = await fs.mkdtemp(path.join(parent,"case-"));
  t.after(()=>fs.rm(root,{recursive:true,force:true}));
  return root;
}
const fails = code=>e=>e instanceof Failure && e.code===code;
const host = {kind:"ssh",title:"测试开发机",account:"user",authority:"ssh-remote+lab"};
const install = {host,home:"A",root:"tool",version:"0.0.1"};
const pending = e=>!e.state;
const rootUri = file=>new vscode.Uri(file,"vscode-remote",host.authority);

test("task creation binds the only reviewed device in the same request without execution", async()=>{
  const {createTask}=require("../dist/author");
  const scope=fixture(), seen=[];
  scope.targets=async()=>[
    {name:"board",target_generation:"gen1",binding_state:"available",display_name:"试验板",workflow_actions:["exec"]},
    {name:"only-files",target_generation:"gen2",binding_state:"available",workflow_actions:["download","upload"]},
    {name:"managed",target_generation:"gen3",binding_state:"available",workflow_actions:["test"]}
  ];
  scope.write=async(...args)=>{seen.push(args);return {id:"wf-greeting",revision:1}};
  scope.nav={open:async(...args)=>seen.push(args)};
  await createTask(scope);
  const panel=require("./host.cjs").panels.at(-1), page=panel.webview;
  assert.match(page.html,/试验板/);
  assert.doesNotMatch(page.html,/only-files|>managed/);
  assert.match(page.html,/value="board"[^>]*selected/);
  await page.receive({type:"review",id:page.html.match(/<script nonce="([^"]+)"/)[1],
    values:{target:"board",action:"uname -a\r\npwd",name:"",cwd:""}});
  assert.equal(seen.length,2);
  const [, ,args,, opts]=seen[0];
  assert.deepEqual(args,["workflow","save","--file","-","--binding","target=board","--expected-generation","target=gen1"]);
  assert.equal(JSON.parse(opts.input).steps[0].action,"uname -a\npwd");
  assert.equal(JSON.parse(opts.input).steps[0].command_mode,"checked");
  assert(!Object.hasOwn(JSON.parse(opts.input),"name"),"the manager assigns automatic names atomically");
  assert.deepEqual(seen[1],["task",{id:"wf-greeting",reviewRevision:1}]);
  assert.equal(panel.visible,false);
});

test("board binding reuses the project, matches eligible devices and needs only the reviewed save",async()=>{
  const {bindProject}=require("../dist/verification"), scope=fixture(), writes=[], pages=[];
  const suite={suite:"smoke",roles:[
    {kind:"workspace",key:"project",label:"工程"},
    {kind:"device",key:"loader",label:"加载"},
    {kind:"device",key:"tester",label:"验证"}
  ],role_actions:{loader:["exec","upload"],tester:["test"]},targets:[]};
  scope.project=()=>"/project";
  scope.targets=async()=>[
    {name:"board",display_name:"实验板",workflow_actions:["exec","upload"],target_generation:"gen1",binding_state:"available"},
    {name:"test",display_name:"测试入口",workflow_actions:["test"],target_generation:"gen2",binding_state:"available"}
  ];
  scope.checked=async({reviewed})=>reviewed;
  scope.runtime.get=async args=>{
    if(args[1]==="context")return {suites:[suite]};
    assert.equal(args[1],"bind");
    assert(args.includes("loader=board")&&args.includes("tester=test"));
    assert(args.includes("loader=gen1")&&args.includes("tester=gen2"));
    assert(!args.includes("--default")&&!args.includes("--review-token"));
    assert.equal(args[args.indexOf("--target")+1],"board");
    return {suite:"smoke",target:"board",devices:{loader:"board",tester:"test"},binding_id:"pin",
      binding_generations:{loader:"gen1",tester:"gen2"},review_token:"a".repeat(64)};
  };
  scope.runtime.submit=async args=>{writes.push(args);return {state:"bound",suite:"smoke",target:"board",
    binding_id:"pin",devices:{loader:"board",tester:"test"},binding_generations:{loader:"gen1",tester:"gen2"}}};
  scope.pages={show:(_id,_name,render)=>pages.push(render),refresh:()=>{}};
  scope.nav={refresh:()=>{}};
  await bindProject(scope,{});
  assert.equal(pages.length,1);
  const first=await pages[0]();
  assert.equal(first.title,"board");
  assert.equal(writes.length,0);
  await first.actions[1].run();
  const panel=require("./host.cjs").panels.at(-1), page=panel.webview;
  assert(panel.visible);
  assert.match(page.html,/value="board" selected>实验板/);
  assert.match(page.html,/value="test" selected>测试入口/);
  await page.receive({type:"review",id:page.html.match(/<script nonce="([^"]+)"/)[1],
    values:{role0:"board",role1:"test",target:""}});
  assert.equal(writes.length,0);
  assert.equal(pages.length,2);
  const review=await pages[1]();
  assert.equal(review.actions[0].label,"保存绑定");
  await review.actions[0].run();
  await review.actions[0].run();
  assert.equal(writes.length,1);
  assert.deepEqual(writes[0].slice(-2),["--review-token","a".repeat(64)]);
  assert.equal((await pages[1]()).status,"已保存");
});

test("device navigation keeps the selected identity, skips single-choice popups and hides unavailable files",async t=>{
  const {boardsFor,deviceBar}=require("../dist/navigation"), scope=fixture(), paths=[];
  const entry={name:"kit",target_generation:"2",target_config_fingerprint:"cfg"};
  const device={...entry,display_name:"所选设备",config:{protocol:"ssh"},file_endpoint:{available:false}};
  scope.root="/project";
  scope.project=()=>scope.root;
  scope.checked=async()=>device;
  scope.nav={open:async (...args)=>paths.push(args)};
  const suites=[];
  scope.runtime.get=async()=>({suites});
  t.mock.method(vscode.window,"showQuickPick",async()=>assert.fail("redundant picker"));
  await boardsFor(scope,entry);
  assert.deepEqual(paths.pop(),["createSuite",{fromDevice:entry}]);
  suites.push({suite:"main",targets:[]});
  await boardsFor(scope,entry);
  assert.deepEqual(paths.pop(),["bindings",{fromDevice:entry}]);
  assert(!deviceBar(scope,device,"概览",[]).tabs.some(a=>a.label==="文件"));
  suites[0].targets.push({target:"A",workflow_id:"wf",ready:true,devices:{kit:"kit"},binding_generations:{kit:"old"}});
  await assert.rejects(boardsFor(scope,entry),fails("target_binding_changed"));
  assert.equal(paths.length,0);
  suites[0].targets[0].binding_generations.kit="2";
  await boardsFor(scope,entry);
  assert.equal(paths[0][0],"boardHome");
  assert.deepEqual(paths[0][1].fromDevice,entry);
});

test("opening a binding from a device previews exactly that device or stops when incompatible",async t=>{
  const {bindProject}=require("../dist/verification"), scope=fixture(), previews=[], pages=[];
  const fromDevice={name:"kit",target_generation:"2",target_config_fingerprint:"cfg"};
  const kit={...fromDevice,display_name:"当前板",binding_state:"available",workflow_actions:["exec"]};
  const other={name:"other",target_generation:"1",target_config_fingerprint:"cf1",binding_state:"available",workflow_actions:["exec","test"]};
  const plan={suite:"run",roles:[{kind:"device",key:"board",label:"设备"}],targets:[],role_actions:{board:["exec"]}};
  const unrelated={...plan,suite:"tests",role_actions:{board:["test"]}};
  scope.project=()=>"/project";
  scope.targets=async()=>[other,kit];
  scope.checked=async({reviewed})=>reviewed;
  scope.pages={show:(_id,_name,render)=>pages.push(render)};
  scope.runtime.get=async args=>{
    if(args[1]==="context")return {suites:[unrelated,plan]};
    previews.push(args);
    return {suite:"run",target:"kit",devices:{board:"kit"},binding_id:"pin",binding_generations:{board:"2"},review_token:"a".repeat(64)};
  };
  t.mock.method(vscode.window,"showQuickPick",async()=>assert.fail("unrelated suite offered"));
  await bindProject(scope,{fromDevice});
  assert.equal(previews.length,1);
  assert(previews[0].includes("board=kit")&&previews[0].includes("board=2"));
  assert.equal((await pages.pop()()).actions[0].label,"保存绑定");
  kit.workflow_actions=[];
  await bindProject(scope,{fromDevice});
  assert.match((await pages.pop()()).title,/当前板/);
  kit.target_config_fingerprint="changed";
  await assert.rejects(bindProject(scope,{fromDevice}),fails("target_binding_changed"));
  assert.equal(previews.length,1);
});

test("a role requiring multiple named tests skips targets with only a generic test grant",async t=>{
  const {bindProject}=require("../dist/verification"), scope=fixture(), pages=[], previews=[];
  const one={name:"A",binding_state:"available",target_generation:"g1",target_config_fingerprint:"c1",
    workflow_actions:["test"],runnable_tests:["t1"]};
  const both={...one,name:"B",target_generation:"g2",runnable_tests:["t1","t2"]};
  const suite={suite:"smoke",roles:[{kind:"device",key:"board",label:"测试板"}],
    role_actions:{board:["test"]},role_tests:{board:["t1","t2"]},targets:[]};
  scope.project=()=>"/project";
  scope.targets=async()=>[one,both];
  scope.checked=async({reviewed})=>reviewed;
  scope.pages={show:(_id,_name,render)=>pages.push(render)};
  scope.runtime.get=async args=>{
    if(args[1]==="context")return {suites:[suite]};
    previews.push(args);
    return {suite:"smoke",target:"B",devices:{board:"B"},binding_id:"pin",binding_generations:{board:"g2"},review_token:"r"};
  };
  t.mock.method(vscode.window,"showQuickPick",async()=>assert.fail("the only choice needs no picker"));
  await bindProject(scope,{fromDevice:one});
  assert.match((await pages.pop()()).title,/不适用/);
  assert.equal(previews.length,0);
  await bindProject(scope,{});
  assert.equal(previews.length,1);
  assert(previews[0].includes("board=B")&&previews[0].includes("board=g2"));
});

test("a board or device rebound during preflight never reaches the launch page",async()=>{
  const {verify}=require("../dist/verification"), scope=fixture(), pages=[], calls=[];
  const fromDevice={name:"kit",target_generation:"2",target_config_fingerprint:"cfg"};
  const binding={target:"A",devices:{loader:"kit",tester:"aux"},binding_generations:{loader:"2",tester:"3"},
    workflow_id:"wf",binding_id:"original",ready:true};
  const suite={suite:"smoke",mode:"verify",sha256:"recipe",targets:[binding]};
  const args={suite:"smoke",target:"A",workflow_id:"wf",fromDevice,binding_id:"original"};
  scope.project=()=>"/project";
  scope.checked=async v=>v;
  scope.pages={show:(_id,_name,render)=>pages.push(render)};
  scope.runtime.submit=async()=>assert.fail("submitted");
  let override={};
  scope.runtime.get=async cmd=>{
    calls.push(cmd[1]);
    if(cmd[1]==="context")return {suites:[suite]};
    assert.equal(cmd[1],"preflight");
    return {...binding,state:"ready",suite:"smoke",recipe_sha256:"recipe",review_token:"r",...override};
  };
  for(override of [{devices:{loader:"other",tester:"aux"}},{binding_generations:{loader:"2",tester:"99"}},
    {devices:{loader:"kit"}},{devices:{...binding.devices,third:"extra"}},{workflow_id:"new"},
    {binding_id:"different"},{binding_id:undefined}]){
    await assert.rejects(verify(scope,"verify",args),fails("plan_changed"));
    assert.equal(pages.length,0);
  }
  binding.binding_id="changed-before-context";
  await assert.rejects(verify(scope,"verify",args),fails("target_binding_changed"));
  assert.equal(calls.at(-1),"context");
  binding.binding_id="original"; override={};
  await verify(scope,"verify",args);
  assert.equal(pages.length,1);
});

test("busy boards recover the original run instead of suggesting a new binding",async()=>{
  const {verify}=require("../dist/verification"), scope=fixture(), pages=[];
  scope.project=()=>"/project";
  scope.nav={open:async(...args)=>pages.push(args)};
  scope.runtime.get=async()=>({suites:[{suite:"smoke",mode:"verify",targets:[{
    target:"A",reason:"board_busy",run_id:"abc",workflow_id:"wf-a",ready:false
  }]}]});
  await verify(scope,"verify",{target:"A"});
  assert.deepEqual(pages,[["boardReport",{id:"abc"}]]);
});

test("saving a quick command leads directly to a read-only review of the same revision", async()=>{
  const {task}=require("../dist/workflows"), scope=fixture(), reads=[], pages=[];
  scope.runtime.get=async args=>{
    reads.push(args[1]);
    if(args[1]==="get")return {id:"wf-greeting",name:"uname",revision:1,definition:{steps:[{kind:"remote",id:"run"}]}};
    if(args[1]==="preflight")return {id:"wf-greeting",revision:1,review_token:"a".repeat(64),steps:[{kind:"remote",id:"run"}]};
    assert.fail("unexpected "+args[1]);
  };
  scope.pages={show:(id,name,render)=>pages.push(render())};
  scope.write=async()=>assert.fail("save may not start a task");
  await task(scope,{id:"wf-greeting",reviewRevision:1});
  assert.deepEqual(reads,["get","preflight"]);
  assert.equal((await pages[0]).status,"已预检 · 尚未运行");
});

for(const [code,details] of [["timeout",{}],["daemon_receipt_unreadable",{outcome:"unknown"}],
  ["output_limit",{}],["ambiguous",{business_input:"not_sent",outcome:"unknown"}],["context_changed",{}],
  ["prelaunch",{business_input:"not_sent"}]]){
test("a single Agent previews and recovers only the original launch after "+code,async t=>{
  const {consult}=require("../dist/agents");
  const scope=fixture(), sent=[], saved=new Map(), pages=[], settlements=[];
  let lookups=0;
  const previous={...vscode.window};
  t.after(()=>{Object.assign(vscode.window,previous);if(!previous.showInputBox)delete vscode.window.showInputBox;});
  vscode.window.showQuickPick=async()=>assert.fail("unnecessary program or mode picker");
  vscode.window.showWarningMessage=async()=>assert.fail("duplicate confirmation");
  vscode.window.showInputBox=async()=>"收集版本信息";
  const agent={id:"custom-local",name:"local",mode:"batch",modes:["interactive","batch"],available:true,signature:"binding"};
  scope.runtime.get=async (args,opts)=>{
    if(args[0]==="agent"&&args[1]==="profile")return {profiles:[agent],suggested_id:agent.id};
    if(args[2]==="lookup"){
      lookups++;
      assert.deepEqual(JSON.parse(opts.input),{request_id:"owner"});
      return {id:"original",profile_id:agent.id,mode:"batch",intent:"create",state:"running"};
    }
    assert.deepEqual(args,["agent","run","preview","create","--profile",agent.id,"--mode","batch","--context-stdin"]);
    assert.equal(JSON.parse(opts.input).goal,"收集版本信息");
    return {signature:"binding",request_id:"owner",preview_id:"preview",name:"local",mode:"batch",prompt:"受审内容",argv:["local"]};
  };
  scope.pages={show:(key,title,build)=>pages.push({key,build})};
  scope.runtime.submit=async(...args)=>{
    sent.push(args);
    if(code==="context_changed")scope.active=()=>{throw new Failure(code,"host changed");};
    throw new Failure(code,"response lost",details);
  };
  scope.nav={refresh(){}};
  scope.ownerKey=id=>id;
  scope.journal={begin:async()=>({id:"entry",kind:"agent"}),settle:async(_entry,r)=>settlements.push(r.state)};
  scope.secrets={store:async(k,v)=>saved.set(k,v),get:async k=>saved.get(k)};
  await consult(scope,{intent:"create"});
  const preview=await pages[0].build();
  assert.equal(sent.length,0);
  assert.ok(preview.sections.some(row=>row.code==="受审内容"));
  const dispatch=Promise.all([preview.actions[0].run(),preview.actions[0].run()]);
  if(code==="context_changed"||code==="prelaunch"){
    await assert.rejects(dispatch,fails(code==="prelaunch"?"prelaunch":"agent_unconfirmed"));
    assert.deepEqual(settlements,code==="prelaunch"?["rejected"]:[]);
    assert.equal(lookups,0);
  }else{
    await dispatch;
    assert.equal(lookups,1);
    assert.equal(pages.at(-1).key,"agent:original");
    assert.deepEqual(settlements,["running"]);
  }
  assert.equal(sent.length,1);
});
}

test("test catalog uses device titles while historical receipts keep their own generation",async()=>{
  const {testLibrary}=require("../dist/testing"), scope=fixture();
  let render;
  scope.pages={show(_key,_title,build){render=build;}};
  scope.runtime.get=async args=>args[1]==="catalog"?
    {devices:[{target:"lab",display_name:"新板"}],tests:[{name:"ti",allowed_targets:["lab"]}]}:
    {runs:[{test:"ti",target:"lab",target_display_name:"原板",id:"test-1"}]};
  testLibrary(scope);
  const page=await render();
  assert.equal(page.sections[0].rows[0].title,"新板");
  assert.equal(page.sections[1].rows[0].title,"ti · 原板");
  scope.runtime.get=async args=>args[1]==="catalog"?
    {devices:[{target:"lab"}],tests:[{name:"ti",allowed_targets:["lab"],runnable_targets:[]}]}:{runs:[]};
  const blocked=await render();
  assert(!blocked.actions.some(a=>a.label==="交互测试"));
  assert(!blocked.sections[0].rows[0].actions.some(a=>a.label==="选择测试"));
});

test("missing test receipts can only resolve the exact target, test and request",async t=>{
  const sent=[];
  const runtime={install,assertLive(){},async submit(args){sent.push(args);throw new Failure("timeout","lost")},
    async get(args){
      assert.deepEqual(args,["test","request-get","--target","lab","--request-id",sent.at(-1).at(-1)]);
      return {id:"found",request_id:args.at(-1),target:"lab",test:"ti",state:"queued"};
    }};
  const journal=new Journal(await directory(t),install,"A");
  const scope=new Scope(extension,{runtime,journal},{refresh(){}});
  const send=id=>scope.write("test","测试",["test","run",id,"--target","lab"],"lab");
  assert.equal((await send("ti")).id,"found");
  await assert.rejects(send("other"),fails("wrong_receipt"));
  assert.equal(sent.length,2);
});

test("read-only task repeat is guarded by the original receipt and recovers a lost reply",async t=>{
  const journal = new Journal(await directory(t),install,"A");
  const sent=[];
  const runtime={install,assertLive(){},async submit(args){
    sent.push(args);throw new Failure("daemon_unreachable","lost");
  },async get(args){
    assert.deepEqual(args,["workflow","request-get","wf-a","--request-id",sent[0].at(-1)]);
    return {id:"new-run",workflow_id:"wf-a",request_id:args.at(-1),state:"succeeded"};
  }};
  const scope=new Scope(extension,{runtime,journal},{refresh(){}});
  const response=await scope.write("workflow","再次运行",["workflow","run","wf-a","--repeat-from","last"],"wf-a");
  assert.equal(response.id,"new-run");
  assert.equal(sent.length,1);
  assert.equal((await journal.list()).filter(pending).length,0);
});

test("one-field enrollment and rename use the same guarded device ID as the console",async()=>{
  const {enrollTarget,renameTarget}=require("../dist/devices");
  const scope=fixture(), calls=[], opened=[];
  const target={name:"lab",target_generation:"gen-a",target_config_fingerprint:"fp-a"};
  scope.nav={open:async(...args)=>opened.push(args),refresh(){}};
  scope.runtime.submit=async(args,opts)=>{
    calls.push([args,opts]);
    if(args[1]==="enroll")return {...target,created:false};
    return {...target,display_name:args.at(-1),changed:true};
  };
  await enrollTarget(scope,"ssh dev@lab -p 22");
  assert.deepEqual(calls[0],[["target","enroll","--stdin"],{input:"ssh dev@lab -p 22\n"}]);
  assert.equal(opened[0][0],"device");
  assert.equal(opened[0][1].reviewed.target_generation,target.target_generation);
  await renameTarget(scope,target,"验证板 1");
  assert.deepEqual(calls[1][0],["target","rename","--expected-generation","gen-a","--expected-name=lab","--","lab","验证板 1"]);
  await renameTarget(scope,target,"--help");
  assert.deepEqual(calls[2][0].slice(-3),["--","lab","--help"]);
  assert.equal(calls.length,3);
});

test("a missing rename response is checked against the same generation without a second write",async()=>{
  const {renameTarget}=require("../dist/devices"), {Failure}=require("../dist/model");
  const target={name:"lab",display_name:"原名",target_generation:"gen",target_config_fingerprint:"fp"};
  const s=fixture();
  s.nav={refresh(){}};
  let writes=0, generation="gen";
  s.runtime.submit=async()=>{writes++;throw new Failure("timeout","no reply");};
  s.runtime.get=async args=>{
    assert.deepEqual(args,["target","get","lab"]);
    return {...target,display_name:"改名",target_generation:generation};
  };
  await renameTarget(s,target,"改名");
  assert.equal(writes,1);
  generation="replacement";
  await assert.rejects(renameTarget(s,target,"改名"),e=>e.code==="timeout");
  assert.equal(writes,2);
});

test("moving a device takes one choice and undo addresses the original device and resulting revision",async t=>{
  const {group}=require("../dist/devices");
  const s=fixture(),calls=[];
  const groups=[{id:"left",name:"原组"},{id:"right",name:"新组"}];
  t.mock.method(vscode.window,"showQuickPick",async options=>options.find(o=>o.value==="right"));
  t.mock.method(vscode.window,"showWarningMessage",async()=>assert.fail("unexpected confirmation"));
  const notice=vscode.window.showInformationMessage;
  t.after(()=>{vscode.window.showInformationMessage=notice;});
  vscode.window.showInformationMessage=async()=> "撤销移动";
  s.nav={refresh(){}};
  s.runtime.get=async()=>({revision:2,groups,members:{lab:"left"}});
  s.runtime.submit=async args=>{
    calls.push(args);
    return {revision:2+calls.length,groups,members:{lab:calls.length===1?"right":"left"}};
  };
  await group(s,{name:"lab",target_generation:"gen"});
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(calls,["right","left"].map((id,i)=>
    ["target","group","move","--to",id,"--target","lab","gen","--revision",String(2+i)]));
});

test("rename keeps the draft and acknowledges a concurrent edit before changing or undoing it",async t=>{
  const {renameTarget}=require("../dist/devices"), scope=fixture(), calls=[], prompts=[];
  const target={name:"lab",display_name:"A",target_generation:"g",target_config_fingerprint:"fp"};
  scope.pages={refresh(){}};
  scope.nav={refresh(){}};
  const input=vscode.window.showInputBox, notice=vscode.window.showInformationMessage;
  t.after(()=>Object.assign(vscode.window,{showInputBox:input,showInformationMessage:notice}));
  vscode.window.showInputBox=async p=>{prompts.push(p);return "我的名称"};
  vscode.window.showInformationMessage=async()=>"撤销改名";
  scope.runtime.submit=async args=>{
    calls.push(args);
    if(calls.length===1)throw new Failure("display_name_changed","changed",{
      current_display_name:"另一窗口",name:"lab",target_generation:"g"});
    return {name:"lab",target_generation:"g",display_name:args.at(-1),changed:true};
  };
  await renameTarget(scope,target);
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(prompts.map(p=>p.value),["A","我的名称"]);
  assert.match(prompts[1].prompt,/另一窗口/);
  assert.equal(calls[1].includes("--expected-name=另一窗口"),true);
  assert.equal(calls[2].at(-1),"另一窗口");
});

test("undo uses the updated display name and refreshes the original device pane",async t=>{
  const {renameTarget}=require("../dist/devices");
  const scope=fixture(), refresh=[], calls=[];
  const target={name:"lab",target_generation:"gen-a",target_config_fingerprint:"fp-a"};
  scope.pages={refresh:key=>refresh.push(key)};
  scope.nav={refresh(){}};
  scope.runtime.submit=async args=>{
    calls.push(args);
    return {name:target.name,target_generation:target.target_generation,display_name:args.at(-1),changed:true};
  };
  const input=vscode.window.showInputBox, notice=vscode.window.showInformationMessage;
  t.after(()=>Object.assign(vscode.window,{showInputBox:input,showInformationMessage:notice}));
  vscode.window.showInputBox=async()=>"测试板";
  vscode.window.showInformationMessage=async()=> "撤销改名";
  await renameTarget(scope,target);
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(refresh,["device:lab:gen-a:fp-a","device:lab:gen-a:fp-a"]);
  assert.ok(calls[1].includes("--expected-name=测试板"));
});

test("observing an empty session list never opens an SSH connection",async t=>{
  const {terminal}=require("../dist/terminal");
  const s=fixture(), calls=[];
  const before=vscode.window.showInformationMessage;
  t.after(()=>{vscode.window.showInformationMessage=before;});
  vscode.window.showInformationMessage=async()=>undefined;
  s.runtime.get=async args=>{calls.push(args);return {active:[],history:[]};};
  s.checked=async()=>{throw new Error("unexpected new connection");};
  await terminal(s,{});
  assert.deepEqual(calls,[["session","page","--limit","40","--offset","0"]]);
});

test("a single change-location action can either preview once or retain a binding",async()=>{
  const {task}=require("../dist/workflows");
  const {control,validateFields}=require("../dist/fields");
  const item={id:"flow",name:"传包",revision:"v1",definition:{roles:[{key:"kit",kind:"device",label:"样机"}],steps:[]}};
  const s=fixture();
  let build;
  s.runtime.get=async args=>args[1]==="get"?item:args[1]==="environment"?{id:"flow",revision:"v1",environments:[]}:{runs:[]};
  s.pages={show(_key,_title,fn){build=fn;}};
  await task(s,{id:"flow"});
  assert.deepEqual((await build()).actions.filter(a=>/设备|位置|绑定/.test(a.label)).map(a=>a.label),["选择设备与目录"]);
  item.bindings={kit:"test"};
  assert.deepEqual((await build()).actions.filter(a=>/设备|位置|绑定/.test(a.label)).map(a=>a.label),["换设备或路径"]);
  const field={name:"remember",type:"checkbox",label:"以后沿用这些位置"};
  assert.match(control(field),/type="checkbox"/);
  assert.equal(validateFields([field],{}).remember,"");
  assert.equal(validateFields([field],{remember:"yes"}).remember,"yes");
  assert.throws(()=>validateFields([field],{remember:"no"}),fails("invalid_field"));
});

test("direct Telnet offers an independent SFTP password in one choice",async t=>{
  const {deviceCommand}=require("../dist/devices"), scope=fixture();
  const target={name:"serial",revision:"r",target_generation:"g",target_config_fingerprint:"cfg",
    config:{protocol:"telnet",host:"serial",transfer:{host:"file",username:"files"}},password_endpoints:["transfer"]};
  scope.checked=async()=>target;
  scope.journal=new Journal(await directory(t),install,"project");
  scope.runtime.get=async()=>({state:"ready"});
  const picks=[], prompts=[], previous=vscode.window.showInputBox;
  t.after(()=>{if(previous)vscode.window.showInputBox=previous;else delete vscode.window.showInputBox});
  vscode.window.showInputBox=async opts=>{prompts.push(opts);return undefined};
  t.mock.method(vscode.window,"showQuickPick",async actions=>{
    picks.push(actions.map(a=>a.label));
    return actions.find(a=>a.label==="更新文件账号密码");
  });
  await deviceCommand(scope,{name:"serial"});
  assert.equal(picks.length,1);
  assert.deepEqual(picks[0].filter(text=>text.includes("密码")),["更新文件账号密码"]);
  assert.equal(prompts.length,1);
  assert.match(prompts[0].title,/files@file:22/);
});

test("file recovery never prompts for a password on an inherited key, environment or ineligible endpoint",async()=>{
  const {recoverLogin}=require("../dist/identity");
  const denied=new Failure("credential_missing","missing",{diagnostic:{route:"target"}});
  for (const [inherited,endpoints] of [[{client_keys:["missing"]},[]],[{password_env:"LOGIN"},[]],
                                       [{},[]],[{client_keys:["missing"]},["transfer"]]]) {
    const t={name:"lab",revision:"rev",target_generation:"g",target_config_fingerprint:"cfg",
      config:{host:"lab",...inherited,transfer:{username:"files"}},password_endpoints:endpoints};
    await assert.rejects(recoverLogin(fixture(),t,denied,new Set(),true),error=>error===denied);
  }
});

test("file authentication repairs only the rejected jump account and never the file recipient",async t=>{
  const {recoverLogin}=require("../dist/identity"), scope=fixture(), calls=[], fields=[];
  scope.journal=new Journal(await directory(t),install,"project");
  const previous=vscode.window.showInputBox;
  t.after(()=>{if(previous)vscode.window.showInputBox=previous;else delete vscode.window.showInputBox});
  vscode.window.showInputBox=async opts=>{fields.push(opts);return "SYNTHETIC"};
  const target={name:"lab",revision:"rev1",target_generation:"g",target_config_fingerprint:"cfg",
    config:{host:"lab",jump:{host:"hop",username:"shell"},transfer:{host:"files",username:"user",
      jump:{host:"file-gateway",username:"relay",port:2205}}}};
  const fresh={...target,revision:"rev2"};
  scope.nav={refresh(){}};
  scope.target=async()=>fresh;
  scope.runtime.get=async()=>({state:"ready"});
  scope.runtime.submit=async(args,opts)=>{
    assert.ok(!args.includes("SYNTHETIC"));assert.equal(opts.input,"SYNTHETIC\n");
    const endpoint=args[args.indexOf("--endpoint")+1];
    calls.push(endpoint);
    return {name:"lab",state:"succeeded",endpoint,reviewed_revision:"rev1",revision:"rev2",
      request_id:args[args.indexOf("--request-id")+1]};
  };
  const refused=new Failure("authentication_failed","denied",{diagnostic:{route:"jump"}});
  const repaired=new Set();
  assert.equal(await recoverLogin(scope,target,refused,repaired,true),fresh);
  await assert.rejects(recoverLogin(scope,target,refused,repaired,true),fails("authentication_failed"));
  assert.match(fields[0].title,/文件跳板机.*relay@file-gateway:2205/);
  delete target.config.transfer.jump;
  assert.equal(await recoverLogin(scope,target,refused,new Set(),true),fresh);
  assert.match(fields[1].title,/shell@hop/);
  target.config.transfer.jump=null;
  await assert.rejects(recoverLogin(scope,target,refused,new Set(),true),fails("authentication_failed"));
  assert.deepEqual(calls,["transfer.jump","jump"]);
});

test("website and editor agree on the exact password receipt before permitting another edit",async()=>{
  const {passwordFinal,passwordUncertain}=require("../dist/journal");
  const source=path.resolve(__dirname,"../../../src/remote_mng/assets/dashboard/password-receipts.js");
  const window={};
  require("node:vm").runInNewContext(await fs.readFile(source,"utf8"),{window});
  const web=window.rmgPasswordReceipts;
  const account={name:"board",endpoint:"transfer.jump"}, request={request_id:"id",reviewed_revision:"old"};
  const entry={id:"id",kind:"password",target:"board",account:{endpoint:"transfer.jump",reviewedRevision:"old"}};
  const saved={...account,...request,state:"succeeded",revision:"new"};
  const missing={name:"board",request_id:"id",state:"not_found"};
  for(const [result,expected] of [
    [saved,"final"],[{...saved,state:"not_applied",revision:null},"final"],
    [{...saved,state:"unknown",revision:null},"uncertain"],[missing,"uncertain"],
    [{...saved,endpoint:"transfer"}],[{...saved,name:"other"}],[{...saved,revision:1}],
    [{...saved,request_id:"another"}],[{...saved,reviewed_revision:"other"}],[{...saved,revision:""}],
    [{...missing,endpoint:"transfer"}],[{...missing,reviewed_revision:"old"}],[{...missing,request_id:"other"}],
    [{...saved,state:"pending"}],[{}]
  ]) {
    assert.equal(passwordFinal(entry,result),expected==="final");
    assert.equal(web.final(account,request,result),expected==="final");
    assert.equal(passwordUncertain(entry,result),expected==="uncertain");
    assert.equal(web.uncertain(account,request,result),expected==="uncertain");
  }
});

test("remembering an available login needs no secret and resolves a lost receipt by original ID",async t=>{
  const {deviceCommand}=require("../dist/devices"),scope=fixture();
  const ref="memory:temporary:main";
  const target={name:"lab",revision:"rev",target_generation:"g",target_config_fingerprint:"cfg",
    credential_revision:"temporary-version",config:{host:"host",password_ref:ref},password_endpoints:["login"],
    authentication:{references:[{reference:ref,storage:"memory",available:true,field:"password_ref"}]}};
  scope.checked=async()=>target;
  scope.target=async()=>({...target,revision:"new"});
  scope.nav={refresh(){}};
  scope.journal=new Journal(await directory(t),install,"project");
  let writes=0,reads=0,id,submission;
  const previous=vscode.window.showInputBox;
  t.after(()=>{if(previous)vscode.window.showInputBox=previous;else delete vscode.window.showInputBox});
  vscode.window.showInputBox=async opts=>{assert.match(opts.prompt,/留空.*记住/);return ""};
  t.mock.method(vscode.window,"showQuickPick",async actions=>actions.find(a=>a.label==="记住 / 更新密码"));
  scope.runtime.submit=async(args,options)=>{
    writes++;id=args[args.indexOf("--request-id")+1];submission={args,options};
    throw new Failure("timeout","lost");
  };
  scope.runtime.get=async args=>{
    if(args[0]==="vault")return {state:"ready"};
    reads++;assert.deepEqual(args,["target","password","status","lab","--request-id",id]);
    return {name:"lab",state:"succeeded",revision:"new",endpoint:"login",reviewed_revision:"rev",request_id:id};
  };
  await deviceCommand(scope,{name:"lab"});
  assert.equal(writes,1);assert.equal(reads,1);
  const {args,options}=submission;
  assert.deepEqual(args.slice(0,4),["target","password","remember","lab"]);
  assert.ok(args.includes("--apply")&&args.includes("--request-id")&&id&&!args.includes("--stdin"));
  assert.equal(args[args.indexOf("--expected-generation")+1],"g");
  assert.equal(args[args.indexOf("--expected-fingerprint")+1],"cfg");
  assert.equal(args[args.indexOf("--credential-revision")+1],"temporary-version");
  assert.equal(options?.input,undefined);
  assert.equal(await scope.journal.pendingPassword("lab","g","login"),undefined);
});

test("lost password updates use only the reviewed request even after restarting the editor",async t=>{
  const {updatePassword}=require("../dist/identity"), storage=await directory(t), scope=fixture();
  const previous=vscode.window.showInputBox, secret="SYNTHETIC-test-only";
  t.after(()=>{if(previous)vscode.window.showInputBox=previous;else delete vscode.window.showInputBox});
  let asks=0, writes=0, reads=0, id;
  const target={name:"lab",revision:"rev1",target_generation:"g",target_config_fingerprint:"cfg",
    config:{host:"lab",username:"test"}};
  const fresh={...target,revision:"rev2",target_config_fingerprint:"updated"};
  const open=()=>new Journal(storage,install,"project");
  scope.journal=open();
  let review;
  scope.nav={refresh(){},async entry(entry,result){review={entry,result}}};
  scope.target=async()=>fresh;
  vscode.window.showInputBox=async()=>{asks++;return secret};
  scope.runtime.submit=async(args,opts)=>{
    writes++;id=args[args.indexOf("--request-id")+1];
    assert.equal(opts.input,secret+"\n");
    throw new Failure("timeout","lost");
  };
  scope.runtime.get=async args=>{
    if(args[0]==="vault")return {state:"ready"};
    assert.deepEqual(args,["target","password","status","lab","--request-id",id]);
    if(++reads===1)throw new Failure("timeout","lost");
    if(reads===2)return {name:"lab",state:"not_found",request_id:id};
    return {name:"lab",state:"succeeded",endpoint:reads===3?"transfer":"login",
      request_id:id,reviewed_revision:"rev1",revision:"rev2"};
  };
  await assert.rejects(updatePassword(scope,target,"login"),fails("unknown"));
  const [entry]=await open().list(true);
  assert.equal(entry?.id,id);
  assert.equal(entry.kind,"password");
  assert.deepEqual(lookup(entry),["target","password","status","lab","--request-id",id]);
  assert.equal(entry.key,hash(JSON.stringify(["password","lab","g","login"])));
  for(const omit of [secret,hash(secret),"cfg"])assert(!JSON.stringify(entry).includes(omit));
  scope.journal=open();
  assert.equal(await updatePassword(scope,fresh,"login"),undefined);
  assert.equal(review.entry.id,id);
  assert.equal(review.result.state,"not_found");
  await assert.rejects(updatePassword(scope,fresh,"login"),fails("unknown"));
  assert.equal((await open().list(true)).length,1);
  assert.equal(await updatePassword(scope,fresh,"login"),fresh);
  assert.equal((await open().list(true)).length,0);
  assert.deepEqual([asks,writes,reads],[1,1,4]);
});

test("a deliberate credential update can follow a reviewed unknown without losing the old ID",async t=>{
  const {passwordReport}=require("../dist/reports"), scope=fixture();
  const journal=scope.journal=new Journal(await directory(t),install,"project");
  const begin=()=>journal.begin("password","更新密码",["lab","g","login"],"lab",{endpoint:"login",reviewedRevision:"r1"});
  const e=await begin(), original={request_id:e.id,state:"unknown",name:"lab",endpoint:"login",reviewed_revision:"r1"};
  let build, fetches=0;
  scope.pages={show(_id,_title,load){build=load}};
  scope.nav={refresh(){}};
  scope.runtime.get=async args=>{fetches++;assert.deepEqual(args,lookup(e));return original};
  scope.runtime.submit=async()=>assert.fail("review never resubmits");
  await assert.rejects(journal.preserveUnknownPassword(e,{...original,endpoint:"transfer"}),fails("wrong_receipt"));
  passwordReport(scope,e,original);
  const view=await build();
  assert.match(view.summary,/未.*提交/);
  assert.equal((await journal.list(true)).length,1);
  const allow=view.actions.find(row=>row.label==="已核对，允许另行更新");
  await allow.run();
  assert(fetches>0);
  assert.equal((await journal.list(true)).length,0);
  assert.equal((await journal.list())[0].state,"unknown");
  const next=await begin();
  await allow.run();
  assert.equal((await journal.list(true))[0].id,next.id);
});

test("the SSH password prompt resumes a rejected plain terminal once and binds the exact account",async t=>{
  const {connect}=require("../dist/terminal");
  const scope=fixture(), calls=[], opened=[], prompts=[];
  scope.journal=new Journal(await directory(t),install,"project");
  const target={name:"lab",config:{protocol:"ssh",host:"local",username:"alice"},revision:"rev1",
    target_generation:"gen1",target_config_fingerprint:"before"};
  const fresh={...target,revision:"rev2",target_config_fingerprint:"after"};
  const previous=vscode.window.showInputBox;
  t.after(()=>{if(previous)vscode.window.showInputBox=previous;else delete vscode.window.showInputBox});
  vscode.window.showInputBox=async opts=>{prompts.push(opts);return "SYNTHETIC"};
  scope.checked=async ref=>ref.reviewed?.target_config_fingerprint==="after"||ref.reviewed?.revision==="rev2"?fresh:target;
  scope.target=async()=>fresh;
  scope.nav={refresh(){}};
  scope.runtime.get=async args=>{
    if(args[0]==="vault")return {state:"ready"};
    if(args[0]==="target"&&args[1]==="get")return fresh;
    throw new Error("unexpected "+args[0]);
  };
  scope.runtime.submit=async(args,opts)=>{
    assert.ok(!args.includes("SYNTHETIC"));assert.equal(opts.input,"SYNTHETIC\n");
    calls.push(args);
    return {name:"lab",state:"succeeded",endpoint:"login",reviewed_revision:"rev1",revision:"rev2",
      request_id:args[args.indexOf("--request-id")+1]};
  };
  scope.write=async (kind,title,args)=>{
    opened.push(args);
    throw new Failure("authentication_failed","denied",{open_outcome:"not_started",diagnostic:{route:"target"}});
  };
  await assert.rejects(connect(scope,{name:"lab"}),fails("authentication_failed"));
  assert.equal(calls.length,1);assert.equal(prompts.length,1);assert.equal(prompts[0].password,true);
  assert.match(prompts[0].title,/alice@local/);
  assert.ok(calls[0].includes("gen1")&&calls[0].includes("before"));
  assert.equal(opened.length,2);assert.ok(opened[1].includes("after"));
});

test("a plain terminal has no profile picker or confirmation, and only a rejected handshake may resume",async t=>{
  const {connect}=require("../dist/terminal");
  const target={name:"lab",config:{protocol:"ssh"},target_generation:"generation",target_config_fingerprint:"before",revision:"r1"};
  const fresh={...target,target_config_fingerprint:"after",revision:"r2"};
  const scope=fixture();
  let count=0,reviewed=0,unsafe=false;
  const original={...vscode.window};
  t.after(()=>{Object.assign(vscode.window,original);if(!original.showInputBox)delete vscode.window.showInputBox;});
  vscode.window.showInputBox=async()=>{reviewed++;return "SHA256:verified";};
  vscode.window.showWarningMessage=vscode.window.showQuickPick=()=>assert.fail("unexpected extra decision");
  scope.checked=async data=>data.reviewed?fresh:target;
  scope.nav={refresh(){}};
  scope.write=async(kind,title,args)=>{
    count++;
    if(count===2){
      assert.ok(args.includes("after")&&args.includes("--unclaimed")&&!args.includes("--profile"));
      throw new Failure("end_of_fixture","no panel in this test");
    }
    throw new Failure("host_key_untrusted","handshake",{open_outcome:unsafe?"unknown":"not_started",diagnostic:{route:"target"}});
  };
  scope.runtime.get=async args=>{
    assert.deepEqual(args.slice(0,2),["target","hostkey"]);
    if(args[2]==="probe")return {...target,identity_state:"unknown",probe_id:"probe",route:"target",
      fingerprint:"SHA256:verified",host:"loopback",port:22};
    return {dry_run:true,revision:"r1",name:"lab",fingerprint:"SHA256:verified"};
  };
  scope.runtime.submit=async args=>{
    assert.ok(args.includes("--apply")&&args.includes("--confirm")&&!args.includes("--replace"));
    return {...fresh,trusted:true,fingerprint:"SHA256:verified",route:"target"};
  };
  await assert.rejects(()=>connect(scope,{name:"lab"}),fails("end_of_fixture"));
  assert.equal(count,2);assert.equal(reviewed,1);
  unsafe=true;
  await assert.rejects(()=>connect(scope,{name:"lab"}),fails("host_key_untrusted"));
  assert.equal(count,3);assert.equal(reviewed,1);
});

test("a missing target trust file can reveal an unverified jump first on either channel",async()=>{
  const {recoverLogin}=require("../dist/identity");
  for (const file of [false,true]){
    const calls=[],scope=fixture(),verified=new Set(),route=file?"transfer":"target",hop=file?"transfer.jump":"jump";
    const cfg={protocol:"ssh",host:"lab",jump:{host:"gateway"},transfer:{username:"files"}};
    const t={name:"lab",target_generation:"gen",target_config_fingerprint:"bound",config:cfg,revision:"rev"};
    const refused=new Failure("host_key_untrusted","read",{diagnostic:{route:"target"},open_outcome:"not_started"});
    const viaHop=new Failure("host_key_untrusted","hop",{diagnostic:{route:"jump"}});
    scope.runtime.get=async args=>{
      const endpoint=args[args.indexOf("--route")+1];
      calls.push(endpoint);
      if(calls.length===1)throw viaHop;
      return {...t,route:endpoint,host:"loopback",port:22,trusted:true,identity_state:"verified"};
    };
    assert.equal(await recoverLogin(scope,t,refused,verified,file),t);
    assert.deepEqual([...verified],[hop]);
    assert.equal(await recoverLogin(scope,t,refused,verified,file),t);
    assert.deepEqual(calls,[route,hop,route]);
    await assert.rejects(recoverLogin(scope,t,refused,verified,file),fails("host_key_untrusted"));
    assert.equal(calls.length,3);
    const isolated={...t,config:{...cfg,protocol:"telnet",transfer:{host:"files"}}};
    await assert.rejects(recoverLogin(scope,isolated,viaHop,new Set(),true),fails("host_key_untrusted"));
    assert.equal(calls.length,3);
  }
});

test("an external file credential issue keeps the file view active without asking for a password",async()=>{
  const {filesHome}=require("../dist/files"),scope=fixture();
  const t={name:"lab",config:{host:"host",client_keys:["missing"],transfer:{username:"files"}},
    target_generation:"gen",target_config_fingerprint:"fp",password_endpoints:[]};
  scope.checked=async()=>t;
  let render;
  scope.pages={show(_key,_name,build){render=build;},isActive:()=>true};
  scope.runtime.get=async args=>{
    if(args[1]==="endpoint")return {available:true,host:"host"};
    assert.equal(args[1],"list");
    throw new Failure("credential_missing","missing",{diagnostic:{route:"target",recovery_actions:["inspect_client_keys_path"]}});
  };
  await filesHome(scope,{name:"lab"});
  const page=await render();
  assert.match(page.summary,/找不到.*密钥文件/);
  assert.doesNotMatch(page.summary,/密码|环境变量/);
  assert.equal(page.actions[0].label,"配置文件通道");
  const {panels}=require("./host.cjs");
  scope.runtime.get=async args=>{assert.equal(args[0],"extension");return {actions:[]}};
  t.revision="r1";
  await page.actions[0].run();
  const panel=panels.at(-1);
  try { assert.match(panel.webview.html,/<input [^>]*value="missing"[^>]*name="keys"/); }
  finally { panel.dispose(); }
});

test("file key recovery changes only the missing path and refreshes the original file view",async t=>{
  const {filesHome}=require("../dist/files"),scope=fixture();
  const hit={name:"lab",revision:"r1",target_generation:"g",target_config_fingerprint:"fp",
    file_key_endpoints:{target:"transfer",jump:"transfer.jump"},
    config:{host:"board",protocol:"telnet",transfer:{host:"file",client_keys:["unchanged"],
      jump:{host:"gateway",client_keys:["keep","missing"]}}},password_endpoints:[]};
  scope.checked=async()=>hit;
  let render,closed=false,patch,opened;
  scope.pages={show(_key,_name,build){render=build;},isActive:()=>true,close(){closed=true}};
  scope.nav={refresh(){},async open(name,data){opened={name,data}}};
  const previous=vscode.window.showInputBox;
  t.after(()=>{if(previous)vscode.window.showInputBox=previous;else delete vscode.window.showInputBox});
  vscode.window.showInputBox=async opts=>{
    assert.equal(opts.value,"missing");assert.match(opts.title,/文件跳板/);
    assert.ok(opts.validateInput("-----BEGIN OPENSSH PRIVATE KEY-----"));
    return "/new/private-key";
  };
  scope.runtime.get=async (args,opts)=>{
    if(args[1]==="endpoint")return {available:true,host:"file"};
    if(args[1]==="patch"){
      assert.equal(args[args.indexOf("--expected-generation")+1],"g");
      assert.equal(args[args.indexOf("--revision")+1],"r1");
      assert.ok(!args.includes("--apply"));patch=opts.input;return {dry_run:true,revision:"r1"};
    }
    assert.equal(args[1],"list");
    return wire(JSON.stringify({error:{code:"credential_missing",message:"missing",details:{
      client_key_index:1,requested_directory:"/work/token tests",
      diagnostic:{route:"jump",recovery_actions:["inspect_client_keys_path"]}}}}),1);
  };
  scope.runtime.submit=async(args,opts)=>{
    assert.equal(opts.input,patch);assert.ok(args.includes("--apply"));
    return {...hit,revision:"r2",target_config_fingerprint:"fp2"};
  };
  await filesHome(scope,{name:"lab"});
  const page=await render();
  assert.match(page.actions[0].label,/密钥路径/);
  await page.actions[0].run();
  assert.deepEqual(JSON.parse(patch),{transfer:{jump:{client_keys:["keep","/new/private-key"]}}});
  assert.ok(closed);assert.equal(opened.name,"filesHome");assert.equal(opened.data.directory,"/work/token tests");
  assert.equal(opened.data.reviewed.target_config_fingerprint,"fp2");
});

test("a file password repair resumes the manager's actual read without replaying a transfer",async t=>{
  const {filesHome}=require("../dist/files"),scope=fixture();
  const hit={name:"lab",revision:"r1",target_generation:"g",target_config_fingerprint:"fp",
    config:{host:"board"},password_endpoints:["login"]}, fresh={...hit,target_config_fingerprint:"new"};
  const identity=require("../dist/identity");
  t.mock.method(identity,"recoverLogin",async (_s,_device,error,_verified,file)=>{
    assert.equal(file,true);assert.equal(error.code,"authentication_failed");
    assert.ok(!JSON.stringify(error).includes("token tests"));return fresh;
  });
  scope.checked=async ref=>ref.reviewed||hit;
  let render;
  const active=[];
  scope.pages={show(_key,_name,build){render=build;},isActive:()=>true,close(){}};
  for(const [path,requested,canResume] of [
    ["/work/token tests",undefined,true],[null,undefined,false],
    [null,"/logs/test",false],["/other","/logs/test",false],["/logs/test","/logs/test",true],
  ]){
    active.length=0;
    scope.runtime.get=async args=>{
      if(args[1]==="endpoint")return {available:true,host:"file"};
      assert.equal(args[1],"list");active.push(args);
      if(active.length===1)return wire(JSON.stringify({error:{code:"authentication_failed",message:"auth",
        details:{requested_directory:path}}}),1);
      return {...fresh,path,entries:[]};
    };
    await filesHome(scope,{name:"lab",directory:requested});
    const original=render;
    await original();assert.notEqual(render,original);
    const page=await render();
    if(canResume){
      assert.equal(active.length,2);assert.equal(active[1][3],path);
      assert.ok(active[1].includes("new"));
    }else{
      assert.equal(active.length,1);assert.match(page.summary,/目录/);
      assert.deepEqual(page.sections[0].rows[0].actions.map(a=>a.label),["转到目录"]);
    }
  }
});

test("directory reads accept normalized separators but reject a different destination",async()=>{
  const {filesHome}=require("../dist/files"),scope=fixture();
  const t={name:"lab",config:{host:"host"},target_generation:"gen",target_config_fingerprint:"fp"};
  scope.checked=async()=>t;
  let render,returned="/project/bin";
  scope.pages={show(_key,_name,build){render=build;}};
  scope.runtime.get=async args=>args[1]==="endpoint"?{available:true,host:"host"}:{...t,path:returned,entries:[]};
  await filesHome(scope,{name:"lab",directory:"/project//bin/"});
  assert.equal((await render()).title,"/project/bin");
  returned="/project/other";
  await filesHome(scope,{name:"lab",directory:"/project//bin/"});
  await assert.rejects(render(),fails("target_binding_changed"));
});

test("lost transfer acknowledgement performs one lookup and validates the original ID",async t=>{
  for (const wrong of [false,true]){
    const journal=new Journal(await directory(t),install,"files");
    let writes=0, reads=0, request;
    const runtime={install,assertLive(){},submit:async args=>{
      request=args.at(-1);writes++;throw new Failure("timeout","lost reply");
    },get:async args=>{
      reads++;assert.deepEqual(args,["operation","request-get",request]);
      return {request_id:wrong?"unrelated":request,id:"original",target:"lab",kind:"transfer",state:"succeeded"};
    }};
    const scope=new Scope(extension,{runtime,journal},{refresh(){}});
    const sent=scope.write("transfer","上传文件",["file","upload","lab","source","/dest"],"lab");
    if(wrong)await assert.rejects(sent,fails("wrong_receipt"));
    else assert.equal((await sent).id,"original");
    assert.deepEqual([writes,reads],[1,1]);
    assert.equal((await journal.list()).filter(pending).length,wrong?1:0);
  }
});

test("a slow manager is not a request to start another one",()=>{
  const error = new Failure("daemon_unreachable","raw detail",{stage:"health_check"});
  assert.match(errorMessage(error),/暂时未响应/);
  assert.doesNotMatch(errorMessage(error),/启动|未运行|raw detail/);
  assert.match(errorMessage(new Failure("daemon_not_running","unavailable")),/启动/);
  const starting=new Failure("daemon_unreachable","starting",{stage:"startup",business_input:"not_sent"});
  assert.match(errorMessage(starting),/未发送/);
  assert.doesNotMatch(errorMessage(starting),/原编号|重新启动/);
  assert.match(errorMessage(new Failure("daemon_unreachable","starting",{stage:"startup"})),/尚未就绪/);
  const pending=new Failure("daemon_unreachable","pending",{stage:"startup",outcome:"unknown"});
  assert.match(errorMessage(pending),/原编号/);
  assert.doesNotMatch(errorMessage(pending),/未发送/);
  assert.match(errorMessage(new Failure("daemon_unreachable","checking",{stage:"health_check",outcome:"unknown"})),/原编号/);
  const unsent={stage:"health_check",business_input:"not_sent"};
  assert.match(errorMessage(new Failure("daemon_not_running","stopped",unsent)),/未发送/);
  const unavailable=errorMessage(new Failure("daemon_unreachable","slow",unsent));
  assert.match(unavailable,/未发送/);
  assert.doesNotMatch(unavailable,/刷新当前记录|原编号/);
  assert.match(errorMessage(new Failure("daemon_unreachable","lost reply")),/原编号/);
});

test("Windows, WSL and Remote SSH use the workspace process and reject unresolved combinations",()=>{
  assert.equal(hostKind(undefined,"win32",false),"windows");
  assert.equal(hostKind("wsl","linux",true),"wsl");
  assert.equal(hostKind("ssh-remote","linux",false),"ssh");
  assert.equal(hostKind("ssh-remote","linux",true),"ssh");
  for (const args of [["wsl","win32",false],["wsl","linux",false],["ssh-remote","win32",true],
    ["dev-container","linux",false],[undefined,"darwin",false]]) {
    assert.throws(()=>hostKind(...args),fails("unsupported_host"));
  }
});
test("only the registered machine-side launcher can reach the process boundary",async t=>{
  const root = path.join(await directory(t),"安装 A ' 1");
  const dir = path.join(root,"versions","1.2.3");
  const home = path.join(root,"state");
  await fs.mkdir(dir,{recursive:true});
  await fs.mkdir(path.join(root,"bin"));
  await fs.mkdir(home);
  const write = (p,v)=>fs.writeFile(path.join(root,p),v);
  const win = process.platform==="win32";
  const name = win?"rmg.ps1":"rmg";
  const binary = path.join(dir,win?"rmg.exe":"rmg");
  await write(".remote-mng-install.json",JSON.stringify({managed_by:"remote-mng.distribution",format:1,home}));
  await write("current-version","1.2.3\r\n");
  await write(".remote-mng-launchers.json",JSON.stringify({[name]:hash("fixture")}));
  await write("bin/"+name,"fixture");
  await fs.writeFile(binary,"fixture");
  const resolved = await discover(host,root,"");
  assert.equal(resolved.home,home);
  await write(".remote-mng-install.json",JSON.stringify({
    managed_by:"remote-mng.distribution",format:1,home,distribution_stamp:"f".repeat(64)}));
  await assert.rejects(discover(host,root,""),fails("invalid_install"));
  await write(".remote-mng-install.json",JSON.stringify({managed_by:"remote-mng.distribution",format:1,home}));
  assert.equal(resolved.prefix.at(-1),path.join(root,"bin",name));
  assert.equal(resolved.prefix.includes("-ExecutionPolicy"),false);
  const runtime = new Runtime(resolved);
  await assert.rejects(runtime.submit(["verify","run"]),fails("incompatible"));
  await assert.rejects(runtime.read(["target","list"]),fails("incompatible"));
  await write("bin/"+name,"changed");
  await assert.rejects(runtime.inspect(),fails("unsafe_install"));
  await write("current-version","../../outside");
  await assert.rejects(discover(host,root,""),fails("invalid_install"));
  await assert.rejects(discover(host,"./relative",""),fails("invalid_path"));
  runtime.dispose();
  await assert.rejects(runtime.inspect(),fails("context_changed"));
});

test("workspace trust, remote authority and folder boundary precede file actions",async t=>{
  const folder = await directory(t);
  const s = new Scope(extension,{...fixture(),runtime:{install,assertLive(){}},root:{name:"A",uri:rootUri(folder)}},{});
  assert.equal(s.file(rootUri(path.join(folder,"包 1")),true),path.join(folder,"包 1"));
  assert.equal(inside(folder,folder+"-old"),false);
  assert.throws(()=>s.file(rootUri(folder+"-old"),true),fails("wrong_file"));
  assert.throws(()=>s.file(new vscode.Uri(folder,"vscode-remote","ssh-remote+wrong")),fails("wrong_file"));
  assert.throws(()=>s.file(vscode.Uri.file(folder)),fails("wrong_file"));
  vscode.workspace.isTrusted=false;
  try { assert.throws(()=>s.file(rootUri(folder)),fails("untrusted")); }
  finally { vscode.workspace.isTrusted=true; }
});
test("wire rejects incomplete or contradictory replies, preserving negative and timed-out results",()=>{
  assert.deepEqual(wire('\ufeff{"state":"failed","verdict":"fail"}',1),{state:"failed",verdict:"fail"});
  assert.equal(wire('{"wait_timed_out":true}',124).wait_timed_out,true);
  assert.throws(()=>wire('{"error":{"code":"changed","message":"token=ABC"}}',2),e=>fails("changed")(e)&&!e.message.includes("ABC"));
  for(const [out,code] of [["{}",2],["not JSON",0],['{"state":"succeeded"}',null],["[]",9],["true",0]]) {
    assert.throws(()=>wire(out,code),fails("invalid_response"));
  }
  for(const bad of ["../1","--flag","a b","\n","x".repeat(129)]) assert.throws(()=>identifier(bad),Failure);
});
test("receipts and command previews escape markup, secrets, console links and codicons",()=>{
  const data = publicData({review_token:"omit",password:"omit",private_key:"omit",env:{secret:"omit"},
    section:[{client_keys:["omit"],access_url:"omit",message:"authorization: Bearer omit",link:"http://localhost:9999/#omit"}]});
  assert.doesNotMatch(JSON.stringify(data),/omit|localhost/);
  assert.equal(escape('$(date) && <b>"hi"</b>'),'$(date) &amp;&amp; &lt;b&gt;&quot;hi&quot;&lt;/b&gt;');
  assert.ok(!display("$(check) passed").includes("$("));
  assert.ok(!display("right\u202eleft").includes("\u202e"));
});
test("a version mismatch, a missing TI record or a deployment can never be mistaken for a verified pass",()=>{
  const base = {state:"succeeded",verdict:"pass"};
  assert.equal(verdict(base),"验证通过");
  assert.equal(verdict({...base,timeline:[{version_matched:false}]}),"版本不一致");
  assert.equal(verdict({...base,verification:{mode:"deploy"}}),"部署完成 · 未运行 TI");
  assert.equal(verdict({...base,test_verdict:"inconclusive"}),"证据不足");
  assert.equal(verdict({...base,state:"unknown"}),"结果未知");
  assert.equal(testOutcome({state:"completed",verdict:"pass"}),"证据不足");
  assert.equal(testOutcome({state:"completed",verdict:"pass",written:true,log_incomplete:true}),"证据不足");
  assert.equal(testOutcome({state:"completed",verdict:"pass",written:true}),"本轮 TI 通过");
  for (const [state,expected] of [["running","执行中"],["unknown","结果未知"],["pending","待执行"]]) {
    const p = resultPage(fixture(),{id:"run1",state:"running",test_verdict:"unknown",timeline:[{kind:"test",state}]},true);
    assert.equal(p.facts.find(([k])=>k==="本轮 TI")[1],expected);
    assert.ok(p.autoRefresh);
  }
});
test("TI parameter form keeps typed, false, zero and default values distinct",()=>{
  const spec = {parameters:{fast:{type:"boolean",default:true},level:{type:"integer",minimum:0,maximum:9},
    length:{type:"number"},name:{type:"string",default:"local"}}};
  const fields = parameterFields(spec);
  assert.equal(fields[1].min,0);
  assert.equal(fields[2].decimal,true);
  assert.deepEqual({...parameterValues(spec,{v0:"false",v1:"0",v2:"1.5"})},{fast:false,level:0,length:1.5});
  for (const bad of ["","1.2","NaN","Infinity","9007199254740992"]) {
    assert.throws(()=>parameterValues(spec,{v1:bad,v2:"1"}),fails("invalid_field"));
  }
});

test("atomic intent locks across windows, private recovery state and 30 lost replies",async t=>{
  const storage = await directory(t);
  const first = new Journal(storage,install,"project A");
  const second = new Journal(storage,install,"project A");
  const intent = ["file","upload","private-path","never-persist-this"];
  const attempts = await Promise.allSettled(Array.from({length:10},(_,i)=>
    (i%2?first:second).begin("transfer","上传文件",intent,"dev")));
  assert.equal(attempts.filter(a=>a.status==="fulfilled").length,1);
  for (const a of attempts.filter(a=>a.status==="rejected")) assert.equal(a.reason.code,"unresolved");
  const [entry] = await first.list();
  const raw = await fs.readFile(path.join(first.directory,entry.key+".pending",entry.id+".json"),"utf8");
  assert.doesNotMatch(raw,/never-persist-this|private-path/);
  await first.settle(entry,{state:"unknown"});
  assert.equal((await second.list()).filter(pending).length,1);
  await Promise.all([first,second].map(j=>j.settle(entry,{id:"op1",state:"succeeded"})));
  assert.equal((await first.list()).filter(pending).length,0);
  assert.equal((await second.list())[0].resource,"op1");
  assert.notEqual(new Journal(storage,install,"project B").directory,first.directory);
  assert.notEqual(new Journal(storage,{...install,home:"B"},"project A").directory,first.directory);
  assert.notEqual(new Journal(storage,{...install,host:{...host,account:"other"}},"project A").directory,first.directory);
  let writes=0, reads=0, opened=0;
  const runs = new Map();
  const runtime = {
    install,assertLive(){},
    async submit(args) {
      const id = args.at(-1);
      assert.equal(args.at(-2),"--request-id");
      runs.set(id,"run-"+(++writes));
      throw new Failure("timeout","lost reply");
    },
    async get(args) {
      assert.deepEqual(args.slice(0,3),["verify","resume","--request-id"]);
      assert.deepEqual(args.slice(-2),["--wait","0"]);
      const request_id = args[3];
      reads++;
      return {request_id,id:runs.get(request_id),state:"succeeded",verdict:"pass"};
    }
  };
  const scope = ()=>new Scope(extension,{runtime,journal:new Journal(storage,install,"project A")},{
    refresh(){},entry:async(e,r)=>{assert.equal(r.id,runs.get(e.id));opened++;}
  });
  for(let i=0;i<30;i++){
    const submit = ()=>scope().write("board","验证 A",["verify","run","A"],"A");
    await assert.rejects(submit(),fails("timeout"));
    await assert.rejects(submit(),fails("unresolved"));
    const outstanding = (await second.list()).filter(pending);
    assert.equal(outstanding.length,1);
    await scope().recover(outstanding[0]);
  }
  assert.deepEqual([writes,reads,opened],[30,30,30]);
  assert.equal((await first.list()).filter(pending).length,0);
});
test("definitive extension refusals clear the pending lock but lost replies retain it",async t=>{
  const journal = new Journal(await directory(t),install,"A");
  let attempts = 0;
  const runtime = {install,assertLive(){},submit:async()=>{
    attempts++;
    if (attempts === 1) return wire(JSON.stringify({error:{code:"extension_runtime_missing",message:"unavailable",
      details:{business_input:"not_sent"}}}),1);
    throw new Failure("timeout","reply lost");
  }};
  const scope = new Scope(extension,{runtime,journal},{refresh(){}});
  const submit = ()=>scope.write("extension","读取",["extension","run","sample.read"]);
  await assert.rejects(submit(),fails("extension_runtime_missing"));
  assert.equal((await journal.list())[0].state,"rejected");
  await assert.rejects(submit(),fails("timeout"));
  await assert.rejects(submit(),fails("unresolved"));
  const outstanding=(await journal.list()).filter(pending);
  assert.equal(attempts,2);
  assert.equal(outstanding.length,1);
  assert.deepEqual(lookup(outstanding[0]),["extension","get",outstanding[0].id]);
});
test("an unavailable CLI or changed environment does not strand a new extension request",async t=>{
  const journal=new Journal(await directory(t),install,"A");
  const runtime=new Runtime({...install,test:true});
  runtime.online=runtime.editor=true;
  const scope=new Scope(extension,{runtime,journal},{refresh(){}});
  const submit=()=>scope.write("extension","读取",["extension","run","sample.read"]);
  let attempts=0;
  runtime.launch=async()=>{
    attempts++;
    throw new Failure("install_changed","new launcher");
  };
  await assert.rejects(submit(),fails("install_changed"));
  assert.equal((await journal.list()).filter(pending).length,0);
  const begin=journal.begin.bind(journal);
  journal.begin=async(...args)=>{
    const request=await begin(...args);
    runtime.dispose();
    return request;
  };
  await assert.rejects(submit(),fails("context_changed"));
  assert.equal((await journal.list()).filter(pending).length,0);
  assert.equal(attempts,1);
});
test("a missing extension launcher is distinct from a child that ran and lost its response",async t=>{
  const root=await directory(t);
  const journal=new Journal(root,install,"A");
  const runtime=new Runtime({...install,root,test:true,prefix:[],executable:path.join(root,"missing-launcher")});
  runtime.cliSupportsNoStart=runtime.online=runtime.editor=true;
  t.after(()=>runtime.dispose());
  const scope=new Scope(extension,{runtime,journal},{refresh(){}});
  const submit=()=>scope.write("extension","读取",["extension","run","sample.read"]);
  await assert.rejects(submit(),fails("start_failed"));
  assert.equal((await journal.list()).filter(pending).length,0);
  runtime.install.executable=process.execPath;
  runtime.install.prefix=["-e","process.exit(1)","--"];
  await assert.rejects(submit(),fails("invalid_response"));
  await assert.rejects(submit(),fails("unresolved"));
  assert.equal((await journal.list()).filter(pending).length,1);
});
test("the same request is allowed after an unsent extension attempt, never after lost delivery",async t=>{
  const journal=new Journal(await directory(t),install,"A");
  const responses=[
    ["daemon_not_running",{business_input:"not_sent"}],
    ["daemon_unreachable",{stage:"health_check",business_input:"not_sent"}],
    ["daemon_version_mismatch",{business_input:"not_sent"}],
    ["daemon_unreachable",{outcome:"unknown"}],
  ];
  let attempts=0;
  const runtime={install,assertLive(){},async submit(args){
    const [code,details]=responses[attempts++];
    return wire(JSON.stringify({error:{code,message:"unavailable",details:{...details,request_id:args.at(-1)}}}),1);
  }};
  const scope=new Scope(extension,{runtime,journal},{refresh(){}});
  const submit=()=>scope.write("extension","读取",["extension","run","sample.read"]);
  for(const [code,details] of responses){
    await assert.rejects(submit(),fails(code));
    assert.equal((await journal.list()).filter(pending).length,details.outcome==="unknown"?1:0);
  }
  await assert.rejects(submit(),fails("unresolved"));
  assert.equal(attempts,responses.length);
});
test("rejected writes and stale identity never trigger silent retries",async t=>{
  const journal = new Journal(await directory(t),install,"A");
  const runtime = {install,assertLive(){},get:async()=>({name:"board",target_generation:"2",target_config_fingerprint:"F"}),
    submit:async()=>{throw new Failure("target_binding_changed","stale");}};
  const scope = new Scope(extension,{runtime,journal},{refresh(){}});
  await assert.rejects(scope.checked({name:"board",reviewed:{target_generation:"1"}}),fails("target_binding_changed"));
  await assert.rejects(scope.checked({name:"board",target_config_fingerprint:"old"}),fails("target_binding_changed"));
  await assert.rejects(scope.write("job","任务",["job","start"]),fails("target_binding_changed"));
  assert.equal((await journal.list())[0].state,"rejected");
  const e = await journal.begin("board","板 A",["verify","run"],"A");
  runtime.get=async()=>({id:"r",state:"succeeded",request_id:"other"});
  await assert.rejects(scope.recover(e),fails("wrong_receipt"));
  assert.deepEqual((await journal.list()).filter(pending),[e]);
  assert.equal(outstanding({state:"succeeded",wait_timed_out:true}),true);
  assert.equal(outstanding({state:"running"}),true);
  assert.equal(outstanding({state:"failed"}),false);
  assert.deepEqual(lookup({kind:"relay",id:"vs-abc"}),["file","request-get","vs-abc"]);
  assert.deepEqual(lookup({kind:"draft",id:"vs-abc",target:"A"}),["workflow","change-get","--request-id","vs-abc","--scope","A"]);
});
test("editor responses are correlated out of order, duplicate frames fail closed and nothing is replayed",async()=>{
  const p = Object.assign(new EventEmitter(),{stdin:new PassThrough(),stdout:new PassThrough(),exitCode:null,kill(){}});
  const sent = [];
  p.stdin.on("data",chunk=>sent.push(JSON.parse(chunk)));
  let lost=0;
  const pipe = new EditorPipe(p,()=>lost++);
  const reply = data=>p.stdout.write(JSON.stringify(data)+"\n");
  reply({ready:1,pairing:{state:"unpaired"}});
  await pipe.ready;
  const a = pipe.call("observe"), b = pipe.call("pair");
  await new Promise(resolve=>setImmediate(resolve));
  reply({seq:2,result:{state:"pending"},pairing:{state:"pending"}});
  reply({seq:1,result:{id:"lab"},pairing:{state:"unpaired"}});
  assert.equal((await a).id,"lab");
  assert.equal((await b).state,"pending");
  assert.equal(pipe.pairing.state,"pending");
  const next = pipe.call("observe");
  await new Promise(resolve=>setImmediate(resolve));
  reply({seq:1,result:{id:"old"}});
  await assert.rejects(next,fails("editor_unavailable"));
  await assert.rejects(pipe.call("input"),fails("editor_unavailable"));
  assert.equal(lost,1);
  assert.deepEqual(sent.map(m=>m.action),["observe","pair","observe"]);
  p.emit("close",0);
});

test("PowerShell startup never receives an ambiguous bare stdin flag",()=>{
  const {launcherArgs}=require("../dist/runtime");
  for(const name of ["--owner","--file","--script","--request-id","--params-file","--settings"]) {
    assert.deepEqual(launcherArgs(["input",name,"-","--after","0"]),["input",name+"=-","--after","0"]);
  }
  assert.deepEqual(lookup({kind:"agent",id:"vs-a"}),["agent","run","lookup","--request-id-stdin"]);
  assert.deepEqual(launcherArgs(["--owner","-","--file","-"]),["--owner=-","--file=-"]);
});
test("monitor separates connection times, failed probes, user sessions and unavailable metrics",()=>{
  const {monitorSections}=require("../dist/devices");
  const status = {snapshot:{observed_at:20,error:{message:"本次采集失败"}},
    system_sample:{observed_at:10,metrics:{cpu_percent:0,memory_percent:10,root_free_bytes:2048,uptime_seconds:7200},
      sessions:{rows:[{username:"root",source:"source",terminal:"pts/2",monitor_connection:true}]}},
    summary:{channels:{terminal:{state:"online",last_confirmed_at:10},file:{error:{message:"目录不可用"}}}}};
  const panes=monitorSections(status,{events:[{kind:"environment",title:"文件变化",observed_at:12}]});
  assert.equal(panes[0].note,"本次采集失败");
  assert.equal(panes[0].facts[1][1],"目录不可用");
  assert.deepEqual(panes[1].facts.map(i=>i[1]),["0.0%","10.0%","2.0 KiB","2.0 小时"]);
  assert.equal(panes[2].rows[0].status,"本次监测连接");
  assert.equal(panes[2].rows[0].facts[0][1],"source");
  assert.equal(panes[4].rows[0].title,"文件变化");
  assert.equal(monitorSections({},{} )[1].facts.length,0);
});

async function waitFor(read) {
  const end=Date.now()+3500;
  for (;;) {
    const value=read();
    if(value)return value;
    if(Date.now()>end)throw new Error("expected editor event did not arrive");
    await new Promise(resolve=>setTimeout(resolve,5));
  }
}

for(const [scenario,action,session,expected] of [
  ["idle","claim",{control_state:"unclaimed"},["claim"]],
  ["other developer","claim",{controller:"developer:other"},["confirm"]],
  ["interruption","break",{controller:"agent"},["confirm"]],
  ["queue","queue",{controller:"agent",shell:{active_operation:"op"}},["claim"]],
  ["safe return","release",{owned_by_requester:true},["release"]],
  ["pending line","release",{owned_by_requester:true},["release","confirm"]]
]) test("terminal control reviews only changes needing a decision: "+scenario,async t=>{
  const {terminal}=require("../dist/terminal");
  const {panels}=require("./host.cjs");
  const scope=fixture(), calls=[];
  scope.journal.directory=await directory(t);
  scope.runtime.editor=true;
  t.mock.method(vscode.window,"showWarningMessage",async()=>{calls.push("confirm");return undefined;});
  const pipe=Object.assign(new EventEmitter(),{stdin:new PassThrough(),stdout:new PassThrough(),exitCode:null,kill(){}});
  const send=m=>pipe.stdout.write(JSON.stringify(m)+"\n");
  scope.runtime.pipe=async()=>{send({ready:1,pairing:{state:"paired"}});return pipe;};
  pipe.stdin.on("data",chunk=>{
    const {action,seq,params}=JSON.parse(chunk);
    if(action==="observe"&&!params.wait)send({seq,result:{session:{id:"lab",state:"open",target:"模拟终端",cursor:0,
      control_changed_at:13,input_generation:4,...session},output:{offset:0,next_offset:0,eof:true},next_event:1}});
    if(action!=="claim"&&action!=="release")return;
    assert.equal(params.expected_control_changed_at,13);
    if(action==="claim"){
      assert.equal(params.force,scenario==="queue");
      assert.equal(params.expected_input_generation,4);
      assert.equal(params.interrupt,false);
    }else assert.equal(params.smart,true);
    calls.push(action);
    send({seq,result:scenario==="pending line"?{released:false,review:{pending_input:true,confirmation:"review"}}:{released:true}});
  });
  await terminal(scope,{id:"lab"});
  const panel=panels.at(-1);
  t.after(()=>{panel.dispose();pipe.emit("close",0);});
  const emit=m=>panel.webview.receive(m);
  emit({type:"ready"});
  const {frame}=await waitFor(()=>panel.outbox.find(e=>e.type==="output"));
  await emit({type:"drawn",frame});
  await waitFor(()=>panel.outbox.find(e=>e.type==="state"));
  await emit({type:"action",action,frame});
  await waitFor(()=>calls.length>=expected.length);
  assert.deepEqual(calls,expected);
});

test("terminal requires the drawn cursor and active panel, keeps only a locator if a write loses its receipt",async t=>{
  const {terminal}=require("../dist/terminal");
  const {panels}=require("./host.cjs");
  const calls=[];
  const dir=await directory(t), files=path.join(dir,"input","lab");
  const scope=fixture();
  scope.journal.directory=dir;
  scope.runtime.editor=true;
  const pipes=[];
  const inputRequests=[];
  let cursor=0,lease=1,claimed=false,receipts=0;
  scope.runtime.pipe=async()=>{
    const p=Object.assign(new EventEmitter(),{stdin:new PassThrough(),stdout:new PassThrough(),exitCode:null,kill(){}});
    pipes.push(p);
    const send=m=>p.stdout.write(JSON.stringify(m)+"\n");
    p.stdin.on("data",chunk=>{
      const {action,seq,params}=JSON.parse(chunk);
      calls.push(action);
      if(action==="observe"&&params.wait===0) {
        send({seq,result:{session:{id:"lab",state:"open",target:"模拟终端",cursor,control_changed_at:lease,
          owned_by_requester:claimed,idle_claimable:!claimed,input_generation:0},output:{offset:0,next_offset:cursor,eof:true},next_event:1}});
      }
      if(action==="input"){
        inputRequests.push(params.request_id);
        if(!claimed) {
          assert.equal(params.expected_cursor,cursor);
          assert.equal(params.claim_if_idle,true);
          claimed=true;
          lease++;
          send({seq,result:{outcome:"input_sent",claimed:true,control_changed_at:lease,request_id:params.request_id}});
        } else {
          cursor++;
          p.exitCode=1; p.emit("close",1);
        }
      }
      if(action==="input-get"){
        assert.equal(params.request_id,inputRequests.at(-1));
        receipts++;
        fs.unlink(path.join(files,params.request_id+".pending")).then(()=>
          send({seq,result:{request_id:params.request_id,outcome:"input_sent"}}));
      }
    });
    // Model the post-pairing state. No real daemon, user decision or console credentials.
    send({ready:1,pairing:{state:"paired"}});
    return p;
  };
  await terminal(scope,{id:"lab"});
  const panel=panels.at(-1);
  const emit=m=>panel.webview.receive(m);
  const last=type=>panel.outbox.filter(e=>e.type===type).at(-1);
  const enter=(token,data)=>emit({type:"input",inputToken:token,data});
  t.after(()=>{panel.dispose();for(const p of pipes)p.emit("close",0);});
  emit({type:"ready"});
  const first=await waitFor(()=>last("output"));
  enter("unknown","not drawn");
  assert.equal(last("ack").ok,false);
  emit({type:"drawn",frame:first.frame});
  const idle=await waitFor(()=>last("state"));
  panel.active=false;
  enter(idle.inputToken,"background");
  panel.active=true;
  assert.equal(inputRequests.length,0);
  enter(idle.inputToken,"ok");
  await waitFor(()=>last("ack")?.ok);
  const owned=last("state");
  assert.notEqual(idle.inputToken,owned.inputToken);
  assert.deepEqual(await fs.readdir(files),[]);
  enter(idle.inputToken,"replayed");
  assert.equal(last("ack").ok,false);
  enter(owned.inputToken,"secret-test-only");
  await waitFor(()=>last("lost"));
  assert.equal(inputRequests.length,2);
  const [pendingFile]=await fs.readdir(files);
  const data=await fs.readFile(path.join(files,pendingFile),"utf8");
  assert.deepEqual(JSON.parse(data),{id:inputRequests[1],session:"lab"});
  emit({type:"action",action:"reconnect",frame:owned.frame});
  const second=await waitFor(()=>last("output")?.frame!==first.frame&&last("output"));
  emit({type:"drawn",frame:second.frame});
  await waitFor(()=>last("state").canInput);
  assert.equal(receipts,1);
  assert.equal(inputRequests.length,2);
  panel.dispose();
  assert.ok(!calls.includes("release"));
  assert.deepEqual(await fs.readdir(files),[]);
});

test("open another from session history is pinned to the original device",async t=>{
  const {terminal}=require("../dist/terminal");
  const {panels}=require("./host.cjs");
  const journal=new Journal(await directory(t),install,"A");
  const calls=[];
  const runtime={install,assertLive(){},editor:false,async get(args){
    calls.push(args.join(" "));
    if(args[0]==="target")return {name:"board",target_generation:"new",target_config_fingerprint:"F"};
    if(args[1]==="get")return {id:"lab",state:"closed",target:"board",target_generation:"old",target_config_fingerprint:"F"};
    if(args[0]==="session")return {session:{id:"lab",state:"closed",target:"board"},
      output:{offset:0,next_offset:0,eof:true},next_event:1};
    throw Error("unexpected call");
  }};
  const scope=new Scope(extension,{runtime,journal},{});
  t.mock.method(vscode.window,"showQuickPick",async choices=>choices.find(c=>c.value==="new"));
  await terminal(scope,{id:"lab"});
  const panel=panels.at(-1);
  t.after(()=>panel.dispose());
  panel.webview.receive({type:"ready"});
  const out=await waitFor(()=>panel.outbox.find(e=>e.type==="output"));
  panel.webview.receive({type:"drawn",frame:out.frame});
  panel.webview.receive({type:"action",action:"more",frame:out.frame});
  const note=await waitFor(()=>panel.outbox.find(e=>e.type==="note"));
  assert.match(note.message,/target_binding_changed/);
  assert.equal(calls.at(-1),"target get board");
  assert.equal((await journal.list()).length,0);
});

test("older CLI or manager cannot dispatch work, and a stopped manager is not started by a read",async()=>{
  const calls=[];
  let version="0.0.1",ready=false,enabled=true,advertise=true,reviewed=false;
  const rt=new Runtime(install);
  rt.get=async args=>{
    calls.push(args.join(" "));
    if(args[0]==="schema")return {schema_version:1,tool_version:version,
      cli:{arguments:advertise?[{name:"no_autostart"}]:[]}};
    assert.deepEqual(args,["server","status"]);
    return {home:"A",running:ready,protocol_version:2,version,
      editor:{protocol:1,pairing:true,pinned_transfer:true,batch_preview:true,file_inspect:true,
        pinned_jobs:true,workflow_changes:true,target_identity:enabled,reviewed_bindings:reviewed}};
  };
  await assert.rejects(rt.inspect(),fails("daemon_not_running"));
  assert.deepEqual(calls,["schema","server status"]);
  ready=true;
  enabled=false;
  await rt.inspect();
  assert.equal(rt.editor,false);
  await assert.rejects(rt.submit(["verify","run"]),fails("incompatible"));
  enabled=true;
  await rt.inspect();
  assert.equal(rt.editor,false,"alias-only plans cannot establish reviewed device scope");
  await assert.rejects(rt.submit(["verify","run"]),fails("incompatible"));
  reviewed=true;
  await rt.inspect();
  assert.equal(rt.editor,true);
  version="0.0.2";
  await assert.rejects(rt.inspect(),fails("wrong_manager"));
  assert.equal(rt.editor,false);
  version="0.0.1";
  advertise=false;
  const old=new Runtime(install);
  old.get=rt.get;
  await old.inspect();
  assert.equal(old.editor,false);
  await assert.rejects(old.submit(["session","open"]),fails("incompatible"));
});

test("switching project while automatic tree refresh runs keeps the user's explicit root",async t=>{
  const dir=await directory(t),changes=[];
  const roots=["工程 A","工程 B"].map((name,index)=>({index,name,uri:rootUri(path.join(dir,name))}));
  const subscriptions=[],saved=new Map();
  const noop={dispose(){}};
  const patch=(obj,props)=>{
    for(const [name,value] of Object.entries(props)){
      const old=Object.getOwnPropertyDescriptor(obj,name);
      obj[name]=value;
      t.after(()=>{if(old)Object.defineProperty(obj,name,old);else delete obj[name];});
    }
  };
  patch(vscode,{
    StatusBarAlignment:{Left:1},
    EventEmitter:class {fire(){}dispose(){}},commands:{registerCommand(){return noop;}},
  });
  patch(vscode.workspace,{workspaceFolders:roots,onDidChangeWorkspaceFolders(){return noop;},
    onDidChangeConfiguration(){return noop;}});
  let choose;
  patch(vscode.window,{createStatusBarItem:()=>({...noop,show(){}}),
    createTreeView:()=>({...noop,visible:false,onDidChangeVisibility(){}}),
    showWorkspaceFolderPick:()=>new Promise(resolve=>{choose=resolve;})});
  const {activate}=require("../dist/extension");
  activate({subscriptions,extensionUri:extension,extension:{packageJSON:require("../package.json")},
    globalStorageUri:vscode.Uri.file(dir),workspaceState:{get:k=>saved.get(k),update:(k,v)=>saved.set(k,v)}});
  const wb=subscriptions.at(-1);
  t.after(()=>subscriptions.reverse().forEach(item=>item.dispose()));
  t.mock.method(Runtime.prototype,"inspect",async function(){this.editor=true;return {};});
  t.mock.method(Runtime.prototype,"read",async args=>args[0]==="target"&&args[1]==="list"?[]:{});
  wb.resolve=async root=>{changes.push(root.name);return {...install,test:true};};
  await wb.init(false);
  assert.equal(wb.scope,undefined);
  assert.equal(changes.length,0);
  const first=wb.init(true);
  choose(roots[0]);
  await first;
  const a=wb.scope;
  assert.equal(a.root,roots[0]);
  const switchRoot=wb.init(true);
  const staleClick=wb.open("terminal",{id:"same-id-in-both-environments"});
  await wb.load();
  choose(roots[1]);
  await switchRoot;
  await staleClick;
  await a.nav.open("terminal",{id:"late-receipt"});
  assert.equal(wb.scope.root,roots[1]);
  assert.deepEqual(changes,["工程 A","工程 B"]);
  assert.notEqual(wb.scope.journal.directory,a.journal.directory);
  assert.throws(()=>a.active(),fails("context_changed"));
  const cancel=wb.init(true);
  choose(undefined);
  await cancel;
  assert.equal(wb.scope.root,roots[1]);
  assert.equal(saved.get("remoteMng.root"),roots[1].uri.toString());
});

test("a closed batch tab settles from the original request and busy boards open the blocking run",async t=>{
  const {build}=require("../dist/views");
  const root={name:"工程 A",uri:rootUri(await directory(t))};
  const journal=new Journal(await directory(t),install,"A");
  const entry=await journal.begin("batch","两块板",["request"],"A");
  const calls=[];
  let response={request_id:entry.id,state:"running",runs:[{state:"succeeded"}]};
  const runtime={install,assertLive(){},async get(args){
    calls.push(args);
    if(args[0]==="activity")return {items:[]};
    if(args[0]==="project")return {suites:[{suite:"one",targets:[{target:"A",ready:false,
      reason:"board_busy",run_id:"original"}]}]};
    assert.deepEqual(args,["verify","resume","--request-id",entry.id,"--wait","0"]);
    return response;
  }};
  const s=new Scope(extension,{runtime,journal,root},{});
  const boards=await build("boards",s);
  assert.equal(boards[0].action,"boardReport");
  assert.equal(boards[0].data.id,"original");
  assert.match(boards[0].description,/资源占用/);
  const rows=()=>build("records",s);
  const active=(await rows())[0];
  assert.equal(active.data.tracking,true);
  assert.equal(active.description,"执行中");
  response={request_id:"not-this-one",state:"succeeded",runs:[]};
  assert.equal((await rows())[0].description,"待核实");
  response={request_id:entry.id,state:"unknown",runs:[]};
  assert.equal((await rows())[0].description,"结果未知");
  await assert.rejects(journal.begin("batch","两块板",["request"],"A"),fails("unresolved"));
  response={request_id:entry.id,state:"succeeded",runs:[{target:"A"},{target:"B"}]};
  assert.equal((await rows()).some(v=>v.action==="receipt"),false);
  assert.equal((await journal.list(true)).length,0);
  assert.equal((await journal.list())[0].state,"succeeded");
  assert.equal(calls.filter(args=>args[0]==="verify").length,4);
  const next=await journal.begin("batch","两块板",["request"],"A");
  assert.notEqual(next.id,entry.id);
});

test("a background list refresh preserves clicks in transit only for identical actions in the same scope",async t=>{
  const {Sidebar}=require("../dist/sidebar"), {Item}=require("../dist/views");
  const view=vscode.window.createWebviewPanel(), opened=[];
  let scope=fixture(), generation=1;
  const sidebar=new Sidebar(extension,{
    scope:()=>scope, reveal(){}, open:async(key,data)=>opened.push([key,data]),
    read:area=>area==="records" ? [new Item("查找全部记录","history","history"),
      new Item("同名记录","history","activity",{id:"same-label",generation})] : []
  });
  t.after(()=>{sidebar.dispose();view.dispose();});
  sidebar.resolveWebviewView(view);
  const last=()=>view.outbox.at(-1);
  const click=label=>{
    const {frame,content}=last();
    const button=content.match(/<button\b.*?<\/button>/gs).find(part=>part.includes(">"+label+"<"));
    return {type:"action",frame,index:Number(button.match(/data-action="(\d+)"/)[1])};
  };
  const refresh=async()=>{
    const count=view.outbox.length;
    sidebar.update();
    await waitFor(()=>view.outbox.length>count);
  };
  await view.webview.receive({type:"ready"});
  await view.webview.receive(click("执行记录"));
  const pending=click("查找全部记录");
  await refresh();
  await view.webview.receive(pending);
  assert.deepEqual(opened,[["history",{}]]);
  await view.webview.receive(pending);
  assert.equal(opened.length,1,"an already consumed action must not run twice");
  const old=click("同名记录"), visible=last().content;
  generation++;
  await refresh();
  assert.equal(last().content,visible);
  await view.webview.receive(old);
  assert.equal(opened.length,1,"the hidden target changed");
  const original=click("同名记录");
  scope=fixture();
  await refresh();
  await view.webview.receive(original);
  assert.equal(opened.length,1,"a new manager must invalidate old clicks");
  await view.webview.receive(click("同名记录"));
  assert.deepEqual(opened.at(-1),["activity",{id:"same-label",generation:2}]);
});

test("a repeated page action is refused while the refreshed receipt is still loading",async t=>{
  const {Pages,act}=require("../dist/ui");
  const {panels}=require("./host.cjs");
  const pages=new Pages(extension);
  t.after(()=>pages.dispose());
  let builds=0,writes=0,resolve;
  pages.show("demo","test",async()=>{
    if(++builds===2)await new Promise(release=>{resolve=release;});
    return {title:"test",kicker:"test",sections:[],actions:[act("提交",()=>{writes++;})]};
  });
  const {webview,outbox}=panels.at(-1);
  await webview.receive({type:"ready"});
  const command={type:"action",frame:outbox.at(-1).frame,index:0};
  const first=webview.receive(command);
  await waitFor(()=>resolve);
  await webview.receive(command);
  assert.equal(writes,1);
  assert.equal(outbox.length,1);
  resolve();
  await first;
  assert.notEqual(outbox.at(-1).frame,command.frame);
  assert.equal(outbox.at(-1).complete,true);
  await webview.receive(command);
  assert.equal(writes,1);
});

test("board shortcuts require every recorded role to match the current generation and configuration",async()=>{
  const {boardHistory}=require("../dist/views");
  const {matchBoard}=require("../dist/verification");
  const suite={suite:"smoke",sha256:"recipe"}, board={workflow_id:"wf-shared",target:"A",devices:{loader:"lab",tester:"lab2"}};
  const targets=["lab","lab2"].map(name=>({name,target_generation:name+"-2",target_config_fingerprint:name+"-config"}));
  const run={workflow_id:board.workflow_id,verification:{source:"project",suite:"smoke",target:"A",recipe_sha256:suite.sha256},
    devices:board.devices,nodes:targets.map((d,i)=>({...d,key:i?"tester":"loader",target:d.name}))};
  const old={...run,nodes:[run.nodes[0],{...run.nodes[1],target_generation:"old"}]};
  const changed={...run,nodes:[{...run.nodes[0],target_config_fingerprint:"old"},run.nodes[1]]};
  for (const other of [old,changed,{...run,nodes:[]},{...run,workflow_id:"other"}])
    assert.equal(matchBoard(other,suite,board,targets),false);
  const reports={old,changed,ok:run};
  const s={targets:async()=>targets,runtime:{get:async args=>{
    if(args[0]==="workflow")return {runs:Object.keys(reports).map(id=>({id,bindings:board.devices}))};
    assert.equal(args[1],"report");
    return {...reports[args[2]],id:args[2]};
  }}};
  assert.deepEqual((await boardHistory(s,suite,board,1)).map(r=>r.id),["ok"]);
});


for (const protocol of ["telnet","ssh"]) test(protocol+" writer keeps the grid and typing independent",async t=>{
  const {terminal}=require("../dist/terminal");
  const {panels}=require("./host.cjs");
  const scope=fixture(), inputs=[], resized=[];
  scope.journal.directory=await directory(t);
  scope.runtime.editor=true;
  const p=Object.assign(new EventEmitter(),{stdin:new PassThrough(),stdout:new PassThrough(),exitCode:null,kill(){}});
  const send=m=>p.stdout.write(JSON.stringify(m)+"\n");
  scope.runtime.pipe=async()=>{send({ready:1,pairing:{state:"paired"}});return p;};
  p.stdin.on("data",chunk=>{
    const {action,seq,params}=JSON.parse(chunk);
    if(action==="observe"&&!params.wait)send({seq,result:{session:{id:"lab",state:"open",target:"模拟终端",
      protocol,cursor:0,cols:80,rows:24,control_changed_at:1,owned_by_requester:true,input_generation:0},
      output:{offset:0,next_offset:0,eof:true},next_event:1}});
    if(action==="input"){
      inputs.push(params);
      send({seq,result:{outcome:"input_sent",request_id:params.request_id}});
    }
    if(action==="resize"){resized.push(params);send({seq,result:{id:"lab",...params}});}
  });
  await terminal(scope,{id:"lab"});
  const panel=panels.at(-1);
  t.after(()=>{panel.dispose();p.emit("close",0);});
  const emit=m=>panel.webview.receive(m);
  const last=type=>panel.outbox.filter(e=>e.type===type).at(-1);
  emit({type:"ready"});
  const {frame}=await waitFor(()=>last("output"));
  emit({type:"drawn",frame});
  const {inputToken}=await waitFor(()=>last("state"));
  const resize=(cols,token=inputToken)=>emit({type:"resize",frame,inputToken:token,cols,rows:26});
  resize(85,"stale");
  resize(92); resize(103); resize(113);
  if(protocol==="ssh")await waitFor(()=>resized.length);
  else await new Promise(r=>setTimeout(r,155));
  assert.deepEqual(resized,protocol==="ssh"?[{cols:113,rows:26,expected_control_changed_at:1}]:[]);
  t.mock.method(vscode.window,"showWarningMessage",async(_t,_o,yes)=>yes);
  for(const data of ["a","b","粘贴"]){
    const ack=last("ack");
    emit({type:"input",frame,inputToken,data,paste:data==="粘贴",cols:data==="a"?113:124,rows:26});
    await waitFor(()=>last("ack")!==ack);
    assert.ok(last("ack").ok);
  }
  assert.deepEqual(inputs.map(v=>v.data),["a","b","粘贴"]);
  assert.deepEqual(inputs.map(v=>v.grid),[undefined,protocol==="ssh"?[124,26]:undefined,undefined]);
  assert.match(inputs[0].request_id,/^key-[0-9a-f]{32}-00$/);
  assert.notEqual(inputs[0].request_id,inputs[1].request_id);
  assert.deepEqual(await fs.readdir(path.join(scope.journal.directory,"input","lab")),[]);
});


test("terminal search, block output and older pages use the recorded session and structured line contract",async t=>{
  const {terminal}=require("../dist/terminal");
  const {panels}=require("./host.cjs");
  const scope=fixture();
  scope.journal.directory=await directory(t);
  const get=scope.runtime.get;
  let page,wrong=false;
  scope.pages={show(_key,_title,build){page=build;}};
  scope.runtime.get=async args=>{
    if(args[0]==="session" && args[1]==="observe")
      return {session:{id:"lab",target:"模拟终端",state:"closed"},output:{offset:0,next_offset:0,eof:true},next_event:1};
    if(args[0]!=="terminal")return get(args);
    assert.equal(args[2],"lab");
    if(args[1]==="blocks"){
      const earlier=args.includes("--before");
      if(earlier)assert.equal(args.at(-1),"first");
      return {target:"模拟终端",session_id:"lab",blocks:[{command:"echo ok",id:earlier?"older":"first"}],
        before:earlier?null:"first"};
    }
    const block=args.includes("--block")?args[4]:null;
    if(!block)assert.ok(args.includes("--query=-hit"));
    const second=args.includes("--offset");
    if(second)assert.equal(args.at(-1),"123");
    return {session_id:wrong?"other":"lab",block,lines:[{text:block?"ok":second?"-hit 二":"-hit 一"}],
      matches:1,has_more:!second,next_offset:123,gap:true,clipped:true};
  };
  vscode.window.showInputBox=async()=>"-hit";
  t.after(()=>{delete vscode.window.showInputBox;});
  await terminal(scope,{id:"lab"});
  const panel=panels.at(-1),send=m=>panel.webview.receive(m);
  t.after(()=>panel.dispose());
  send({type:"ready"});
  const {frame}=await waitFor(()=>panel.outbox.find(m=>m.type==="output"));
  send({type:"drawn",frame});
  send({type:"action",frame,action:"search"});
  await waitFor(()=>page);
  const first=await page();
  assert.equal(first.sections[0].code,"-hit 一");
  assert.match(first.sections[0].note,/缺口.*截短/);
  first.actions.find(a=>a.label==="下一页").run();
  const next=await page();
  assert.equal(next.sections[0].code,"-hit 二");
  assert.ok(!next.actions.some(a=>a.label==="下一页"));
  next.actions.find(a=>a.label==="上一页").run();
  assert.equal((await page()).sections[0].code,"-hit 一");
  page=undefined;
  send({type:"action",frame,action:"blocks"});
  await waitFor(()=>page);
  (await page()).actions.find(a=>a.label==="更早命令").run();
  await (await page()).sections[0].rows[0].actions[0].run();
  const actual=await page();
  assert.equal(actual.sections[0].code,"ok");
  assert.equal(actual.facts[0][1],"older");
  wrong=true;
  await assert.rejects(page(),fails("wrong_session"));
});


test("a blocked removal has no submit path and an unknown operation needs explicit review of this plan",async t=>{
  const {previewRemoval}=require("../dist/devices");
  const scope=fixture(), target={name:"board",revision:"rev",config:{host:"fixture"}};
  let page,allowed=false,detail="";
  const calls=[];
  scope.pages={show(_key,_title,build){page=build;}};
  scope.nav={refresh(){}};
  scope.runtime.get=async()=>({name:"board",revision:"rev",plan_id:"plan",can_delete:allowed,
    blockers:allowed?[]:[{title:"仍在运行"}],closeable_sessions:[{id:"sessionA"}],
    unknown_records:[{id:"operationB"}],testing_effects:{device_binding:true,
      definitions:[{name:"tiA",action:"remove_definition"},{name:"tiB",action:"retain_other_targets"}]}});
  scope.runtime.submit=async args=>calls.push(args);
  t.mock.method(vscode.window,"showWarningMessage",async(_title,options,yes)=>{detail=options.detail;return yes;});
  await previewRemoval(scope,target);
  assert.deepEqual((await page()).actions,[]);
  allowed=true;
  await previewRemoval(scope,target);
  assert.equal((await page()).actions.length,1);
  (await page()).actions[0].run();
  const reviewed=await page();
  assert.equal(calls.length,0);
  reviewed.actions[0].run();
  await reviewed.actions[1].run();
  assert.equal(calls.length,0);
  (await page()).actions[0].run();
  await (await page()).actions[1].run();
  assert.match(detail,/sessionA.*永久删除专属测试定义 tiA.*关联 tiB.*operationB/s);
  assert.deepEqual(calls,[["target","remove","board","--revision","rev","--plan-id","plan","--close-sessions","--acknowledge-unknown"]]);
  assert.equal((await page()).actions.length,0);
});


test("board history finds the exact older identity without opening reports for the other 100 boards",async()=>{
  const {boardPage}=require("../dist/views");
  const suite={suite:"smoke",sha256:"recipe"}, board={workflow_id:"wf",target:"A",devices:{tester:"lab"}};
  const match={target_generation:"current",target_config_fingerprint:"fp"};
  const archived={suite:"smoke",target:"A",recipe_sha256:"recipe",devices:{tester:match}};
  const row={id:"first",workflow_id:"wf",bindings:board.devices,project_board:archived};
  const reports=[], pages=[];
  const s={targets:async()=>[{name:"lab",...match}],runtime:{get:async args=>{
    if(args[0]==="workflow"){
      const offset=Number(args.at(-1));
      pages.push(offset);
      const runs=offset===0?Array.from({length:100},(_,i)=>({...row,id:"old"+i,
        project_board:{...archived,devices:{tester:{...match,target_generation:"replaced"}}}})):
        offset===100?[row,{...row,id:"second"}]:[{...row,id:"second"}];
      return {total:102,runs};
    }
    reports.push(args[2]);
    return {id:args[2],workflow_id:"wf",verification:{...archived,source:"project"},
      devices:board.devices,nodes:[{...match,key:"tester",target:"lab"}]};
  }}};
  const first=await boardPage(s,suite,board,1);
  assert.equal(first.items[0].id,"first");
  assert.equal(first.next,101);
  const last=await boardPage(s,suite,board,1,first.next);
  assert.equal(last.items[0].id,"second");
  assert.equal(last.next,undefined);
  assert.deepEqual(pages,[0,100,101]);
  assert.deepEqual(reports,["first","second"]);
});


test("an interrupted journal commit recovers by exact ID without unlocking a new submission",async t=>{
  const journal=new Journal(await directory(t),install,"A");
  const begin=()=>journal.begin("board","board",["verify","run","board"],"board");
  const first=await begin();
  await fs.writeFile(path.join(journal.directory,first.id+".json"),JSON.stringify({...first,state:"succeeded"}));
  assert.deepEqual(await journal.list(),[first]);
  await assert.rejects(begin(),fails("unresolved"));
  await Promise.all([journal.settle(first,{state:"succeeded"}),journal.settle(first,{state:"succeeded"})]);
  assert.deepEqual(await journal.list(true),[]);
  const current=await begin();
  await journal.settle(first,{state:"succeeded"});
  assert.deepEqual(await journal.list(true),[current]);
  await journal.settle(current,{state:"succeeded"});
  // A pending flat locator left by a preview build remains recoverable.
  const old={...first,id:"vs-01234567-0123-0123-0123-0123456789ab"};
  await fs.writeFile(path.join(journal.directory,old.key+".pending"),JSON.stringify(old));
  assert.deepEqual(await journal.list(true),[old]);
  await journal.settle(old,{state:"completed"});
  assert.deepEqual(await journal.list(true),[]);
});

test("another terminal on a live, identified device needs no picker and never borrows its profile or control",async t=>{
  const {openAnother}=require("../dist/terminal");
  const s=fixture(), calls=[];
  const session={target:"模拟终端",id:"original",state:"open",profile:"interactive",target_generation:"g",
    target_config_fingerprint:"f"};
  const device={name:session.target,target_generation:"g",target_config_fingerprint:"f",revision:"r"};
  s.checked=Scope.prototype.checked;
  s.target=async name=>{assert.equal(name,device.name);return device;};
  s.write=async(kind,label,args,name)=>{
    assert.equal(kind,"session");
    assert.equal(name,session.target);
    calls.push(args);
    return {id:"lab"};
  };
  s.runtime.get=async args=>{
    assert.deepEqual(args,["session","get","lab"]);
    return {...session,id:"lab"};
  };
  t.after(()=>s.disposables.forEach(d=>d.dispose()));
  await openAnother(s,session);
  assert.deepEqual(calls,[["session","open",session.target,"--unclaimed","--expected-generation","g",
    "--expected-fingerprint","f","--revision","r"]]);
  for (const change of [{target_generation:"next"},{target_config_fingerprint:"other"},{state:"closed"},
      {target_generation:""},{disconnect:{reason:"reset"}},{binding_state:"unavailable"}]) {
    await assert.rejects(openAnother(s,{...session,...change}),fails("target_binding_changed"));
  }
  assert.equal(calls.length,1);
});


test("extension actions use typed forms, fixed arguments and original request recovery",async()=>{
  const {actionFields,actionInput,actionArgs,resultSections}=require("../dist/contributions");
  const spec={action:"measure.sample",sha256:"7".repeat(64),input:{type:"object",properties:{
    count:{type:"integer",title:"条数",default:3},enabled:{type:"boolean"},format:{type:"string",enum:["plain","json"]}
  },required:["count"]},view:[{kind:"table",field:"summary",columns:["line"],title:"结果"}]};
  assert.deepEqual(actionFields(spec).map(f=>f.name),["count","enabled","format"]);
  assert.deepEqual(actionInput(spec,{count:"1",enabled:"false",format:"plain"}),{count:1,enabled:false,format:"plain"});
  assert.deepEqual(actionArgs(spec,{session_id:"shell"}),["extension","run","measure.sample","--sha256",spec.sha256,
    "--no-wait","--input","-","--session","shell"]);
  assert.deepEqual(lookup({kind:"extension",id:"vs-12345"}),["extension","get","vs-12345"]);
  assert.equal(resultSections(spec,{summary:[{line:"hello"}]})[0].rows[0].title,"hello");
});

test("extension workflow steps only offer eligible receipts and retain the selected dependency",()=>{
  const {workflowSources,withSource}=require("../dist/author");
  const steps=[{id:"a",kind:"report"},{id:"b",kind:"transfer",role:"workspace",from_role:"build"},
    {id:"c",kind:"local"},{id:"d",kind:"transfer",role:"workspace",from_role:"workspace"}];
  const files={workflow:{available:true,sources:["transfer"]}};
  const roles=[{key:"build",kind:"device"},{key:"workspace",kind:"workspace"}];
  assert.deepEqual(workflowSources(files,steps,roles),[steps[1]]);
  assert.deepEqual(workflowSources({...files,workflow:{available:false}},steps,roles),[]);
  assert.deepEqual(withSource(["a"],"b"),["a","b"]);
  assert.deepEqual(withSource(["b"],"b"),["b"]);
  const previous=[{id:"a"},{id:"b",when:"settled",needs:["a"]},{id:"c",needs:["b"]}];
  assert.deepEqual(withSource(["b"],"a",previous),["b"]);
  assert.deepEqual(withSource(["c"],"a",previous),["c"]);
  assert.deepEqual(withSource(["b"],"c",previous),["b","c"]);
  assert.deepEqual(withSource(["b"],"d",[{id:"b",needs:["b"]}]),["b","d"]);
});


test("an unknown extension receipt can be preserved explicitly without resubmitting or unlocking a newer intent",async t=>{
  const {extensionReport}=require("../dist/contributions");
  const scope=fixture(), journal=new Journal(await directory(t),install,"example");
  const begin=()=>journal.begin("extension","检查",["same-input"]);
  const entry=await begin(), receipt={request_id:entry.id,action:"tools.review",state:"unknown"};
  let page;
  scope.pages={show(_key,_title,build){page=build;}};
  scope.nav={refresh(){}};
  scope.journal=journal;
  scope.runtime.get=async args=>{
    assert.deepEqual(args,["extension","get",entry.id]);
    return receipt;
  };
  scope.runtime.submit=async()=>assert.fail("must not resubmit");
  extensionReport(scope,receipt);
  const button=async label=>(await page()).actions.find(a=>a.label===label).run();
  await button("另开请求");
  await button("返回原记录");
  await assert.rejects(begin(),fails("unresolved"));
  await button("另开请求");
  const confirm=(await page()).actions.find(a=>a.label==="保留原记录，允许新请求");
  await confirm.run();
  assert.equal((await journal.list()).find(r=>r.id===entry.id).state,"unknown");
  const fresh=await begin();
  assert.notEqual(entry.id,fresh.id);
  await confirm.run();
  assert.deepEqual((await journal.list(true)).map(r=>r.id),[fresh.id]);
  assert.deepEqual((await page()).actions,[]);
});


test("many actions keep direct access bounded and distinguish duplicate titles without dispatching on cancel",async t=>{
  const {contributedActions}=require("../dist/contributions");
  const scope=fixture(), actions=Array.from({length:32},(_,i)=>({
    title:i<30?"入口 "+i:"备用入口",action:"many-adapters.profile-"+i,extension:"示例",sha256:"a".repeat(64),
    contributions:["device.adapters"],input:{type:"object",properties:{}}
  }));
  Object.assign(scope.runtime,{extensionRevision:"many",online:true,editor:true,get:async()=>({actions})});
  const submitted=[];
  scope.write=async(kind,label,args)=>{
    submitted.push(args[2]);
    return {state:"succeeded",request_id:"vs-demo",action:args[2],sha256:"a".repeat(64)};
  };
  scope.nav={open(){}};
  scope.journal={list:async()=>[]};
  let choice;
  t.mock.method(vscode.window,"showQuickPick",async items=>{
    assert.equal(items.length,32);
    assert.notDeepEqual(items[30].description,items[31].description);
    return items[choice];
  });
  const shortcuts=await contributedActions(scope,"device.adapters",{});
  assert.deepEqual(shortcuts.map(a=>a.label),["选择模板"]);
  await shortcuts[0].run();
  assert.deepEqual(submitted,[]);
  choice=31;
  await shortcuts[0].run();
  assert.deepEqual(submitted,["many-adapters.profile-31"]);
});

async function captureDeviceEdit(config,changes={}) {
  const {editTarget}=require("../dist/devices"),{panels}=require("./host.cjs");
  const scope=fixture(), patches=[];
  let saved;
  scope.runtime.get=async(args,opts)=>{
    if(args[0]==="extension")return {actions:[]};
    assert.deepEqual(args.slice(0,2),["target","patch"]);
    patches.push(JSON.parse(opts.input));
    return {revision:"rev",dry_run:true,changed_channels:[],config};
  };
  scope.runtime.submit=async(_args,opts)=>{saved=JSON.parse(opts.input);return {name:"lab"};};
  scope.nav={refresh(){},async open(){}};
  await editTarget(scope,{name:"lab",target_generation:"gen",revision:"rev",config});
  const panel=panels.at(-1),{webview}=panel,html=webview.html;
  try{
    const values={host:"host",protocol:"ssh",port:"2222",username:"terminal",encoding:"gb18030",shell:"posix",
      transfer:"dedicated",fileHost:"host",filePort:"2222",fileUser:"terminal",...changes};
    await webview.receive({type:"review",id:html.match(/<script nonce="([^"]+)"/)[1],values});
    assert.equal(patches.length,1,JSON.stringify(panel.outbox));
    return {html,patch:patches[0],saved};
  }finally{panel.dispose();}
}

test("editing a terminal preserves partial file and jump overrides, including an inherited nonstandard port",async()=>{
  for(const transfer of [{username:"files"},{client_keys:["/local/key"]},{password_env:"FILES_PASS"}]){
    const cfg={protocol:"ssh",host:"host",port:2222,username:"terminal",transfer,jump:{host:"proxy",port:2022}};
    const {html,patch,saved}=await captureDeviceEdit(cfg,{jump:"proxy",jumpPort:"2022",fileUser:transfer.username||"terminal"});
    assert.match(html,/<option value="dedicated" selected/);
    assert.match(html,/<input [^>]*value="2222"[^>]*name="filePort"/);
    assert.deepEqual(patch,saved);
    assert(!Object.hasOwn(patch,"transfer"));
    assert(!Object.hasOwn(patch,"jump"));
    assert.equal(patch.encoding,"gb18030");
  }
});

test("only edited nested fields are patched and discarding independent credentials needs review",async()=>{
  const cfg={protocol:"ssh",host:"host",port:2222,username:"terminal",transfer:{password_env:"FILE_LOGIN"}};
  const {patch}=await captureDeviceEdit(cfg,{fileUser:"new-account"});
  assert.deepEqual(patch.transfer,{username:"new-account"});
  const abandoned=await captureDeviceEdit(cfg,{transfer:"inherit"});
  assert.equal(abandoned.patch.transfer,null);
  assert.equal(abandoned.saved,undefined);
});

test("connection routes with the same title and version identify their action",async()=>{
  const {editTarget}=require("../dist/devices");
  const {panels}=require("./host.cjs");
  const scope=fixture(), actions=["first-route","second-route"].map(name=>({
    title:"SSH route",version:"1.0.0",action:name+".connect",extension:name,sha256:"a".repeat(64),
    contributions:["transport.routes"]
  }));
  Object.assign(scope.runtime,{extensionRevision:"routes",online:true,editor:true,get:async()=>({actions,revision:"one"})});
  await editTarget(scope);
  const panel=panels.at(-1);
  try {
    for (const item of actions) assert(panel.webview.html.includes(">SSH route · "+item.action+" · 1.0.0</option>"));
  } finally { panel.dispose(); }
});

test("the combined settings actions identify workspace commands and adapters before dispatch",async()=>{
  const {manage}=require("../dist/settings");
  const scope=fixture(), actions=["workspace.actions","device.adapters"].map((place,index)=>({
    title:"同名操作",action:"tools."+(index?"add":"check"),extension:"工具",sha256:"a".repeat(64),
    contributions:[place],input:{type:"object",properties:{}}
  }));
  let page;
  const submitted=[];
  scope.pages={show(_key,_title,build){page=build;}};
  Object.assign(scope.runtime,{extensionRevision:"one",editor:true,online:true,
    get:async args=>args[0]==="extension"?{actions}:{}});
  scope.write=async(kind,title,args)=>{
    submitted.push([title,args[2]]);
    return {state:"succeeded",request_id:"vs-demo",action:args[2],sha256:"a".repeat(64),output:{host:"127.0.0.1"}};
  };
  scope.journal={list:async()=>[]};
  const opened=[];
  scope.nav={open(name){opened.push(name);}};
  const items=async()=>{
    manage(scope);
    const available=(await page()).sections.find(section=>section.title==="可用操作");
    return available.rows.map(row=>row.actions[0]);
  };
  const both=await items();
  assert.deepEqual(both.map(a=>a.label),["同名操作 · tools.check","同名操作 · tools.add"]);
  assert.deepEqual(submitted,[]);
  await both[1].run();
  assert.deepEqual(submitted,[["同名操作 · tools.add","tools.add"]]);
  assert.deepEqual(opened,["addTarget"]);
  actions[1].contributions.push("workspace.actions");
  scope.runtime.extensionRevision="two";
  assert.deepEqual((await items()).map(a=>a.label),both.map(a=>a.label));
  actions[0].title="选择模板";
  actions.push({...actions[1],action:"tools.more"});
  scope.runtime.extensionRevision="three";
  assert.deepEqual((await items()).map(a=>a.label),["选择模板 · tools.check","选择模板"]);
});
