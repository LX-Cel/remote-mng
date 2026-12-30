"use strict";
// Only called by lab.py in a newly-created private, loopback-only lab.
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs/promises");
const {randomBytes} = require("node:crypto");
const {setTimeout:delay} = require("node:timers/promises");
const {extension,panels,vscode} = require("./host.cjs");
const {Runtime,identify,discover,inside,hash} = require("../dist/runtime");
const {Journal} = require("../dist/journal");
const {Scope} = require("../dist/scope");
const {EditorPipe} = require("../dist/pipe");
const {sendFile,relay} = require("../dist/files");
const {verify} = require("../dist/verification");
const {report} = require("../dist/reports");
const {test:runTest} = require("../dist/testing");

function check(ok,item) {
  assert.ok(ok,item);
  console.log("PASS "+item);
}
async function poll(read,test) {
  const end=Date.now()+45000;
  do {
    const item=await read();
    if(test(item))return item;
    await delay(250);
  } while(Date.now()<end);
  throw new Error("Timed out waiting for receipt");
}
async function exercise(root) {
  assert.ok(path.isAbsolute(root) && root.split(path.sep).includes(".test-state"));
  const info=JSON.parse(await fs.readFile(path.join(root,"ready.json"),"utf8"));
  const bridge=info.bridge;
  const project=bridge ? path.join(root,"工程 A") : info.project;
  assert.ok(inside(root,project));
  const {discoverWsl}=require("../dist/wsl");
  if(bridge) {
    assert.ok(process.platform==="win32" && /^bridge-[a-f0-9]{12}$/.test(path.basename(root)));
    assert.equal(bridge.root,"/home/"+bridge.user+"/.test-state/remote-mng-vscode/"+path.basename(root));
    assert.equal(bridge.distribution,process.argv[3]);
  }
  const install=bridge ? await discoverWsl(identify(undefined,""),{distribution:bridge.distribution,
    user:bridge.user,installRoot:bridge.root+"/install"}) : await discover(identify(undefined,""),path.join(root,"install"),"");
  assert.equal(install.home,bridge ? bridge.root+"/state" : path.join(root,"state"));
  const rt=new Runtime(install);
  const entries=[];
  const journal=new Journal(path.join(root,"index"),install,project);
  const managerRoot=await rt.managerPath(project,"directory");
  assert.equal(managerRoot,info.project);
  const s=new Scope(extension,{runtime:rt,journal,managerRoot,root:{uri:vscode.Uri.file(project),name:"工程 A"}},{
    refresh(){},async open(kind,result) { entries.push({kind,result}); },
    async entry(e,result) { entries.push({kind:e.kind,result}); }
  });
  const history=[];
  s.pages.show=(key,title,build)=>history.push({key,title,build});
  const page=()=>history.at(-1).build();
  const action=async(label)=>{
    const view=await page();
    const button=view.actions?.find(a=>a.label===label);
    assert.ok(button,label+" missing in "+view.title);
    return button.run();
  };
  const notices=[];
  const modal=[];
  vscode.window.showInformationMessage=async msg=>{ notices.push(msg); };
  vscode.window.showWarningMessage=async(title,options,label)=>{
    // Explicitly whitelist simulated business actions. Never approve device identity or terminal pairing.
    assert.ok(["上传文件","下载文件","覆盖远端文件","覆盖本地文件","开始设备中转","发送副本到 lab-sink","在 A 上加载并验证",
      "按顺序验证 2 块板","提交本轮测试","在 C 上部署并回读版本","保存任务","新建终端",
      ...(bridge?["导出到文件","保存设备包","保存本机配置","在 D 上部署并回读版本"]:[])].includes(label));
    assert.ok(options.modal && options.detail);
    modal.push({title,label,detail:options.detail});
    return label;
  };
  try {
    await rt.inspect();
    check(rt.editor && rt.online && rt.pid>0,"managed launcher and editor handshake");
    if(bridge) {
      const fromWeb=await rt.get(["workflow","get",bridge.webTask]);
      check(fromWeb.name==="来自网页的任务" && fromWeb.id===bridge.webTask,"web dashboard to Windows extension");
      assert.equal(await s.workspaceBinding(project),info.project);
      assert.equal(await s.workspaceBinding(info.project),info.project);
      await assert.rejects(discoverWsl(identify(undefined,""),{...install.bridge.choice,
        installRoot:bridge.root+"/redirect"}),e=>e.code==="unsafe_install");
      const selected=path.join(project,"本轮 包","board.pkg");
      await verify(s,"deploy",{suite:"local",target:"D"},vscode.Uri.file(selected));
      const localPlan=await page();
      const facts=Object.fromEntries(localPlan.facts);
      assert.equal(facts["本次输入包"],selected);
      assert.equal(facts["WSL 输入包"],info.project+"/本轮 包/board.pkg");
      assert.equal(facts["SHA-256"],hash(await fs.readFile(selected)));
      const before=(await rt.get(["workflow","runs","--limit","30"])).total;
      await fs.writeFile(selected,"changed by the lab");
      await assert.rejects(action("在 D 上部署并回读版本"),e=>e.code==="workflow_review_changed");
      check((await rt.get(["workflow","runs","--limit","30"])).total===before,
        "Windows artifact preview pins the local SHA and rejects a changed input without deployment");
      const filename="工程 ' A & $(echo wrong) #.pkg";
      const special=path.join(project,filename);
      await fs.writeFile(special,"round trip",{flag:"wx"});
      check(await rt.managerPath(special,"input")===info.project+"/"+filename,"WSL treats file names as literal arguments");
      await assert.rejects(rt.managerPath(path.join(project,"missing","output.json"),"output"),e=>e.code==="wsl_path");
    }
    const devices=await s.targets();
    assert.ok(devices.length>=6 && devices.every(d=>d.config?.host==="127.0.0.1"));
    assert.ok(devices.every(d=>d.target_generation && d.target_config_fingerprint));
    const line={input:"telnet 127.0.0.1 12745\n"};
    const parsed=await rt.get(["target","ssh-preview","--stdin"],line);
    assert.equal(parsed.config.port,12745);
    const enrolled=await rt.submit(["target","enroll","--stdin"],line);
    const duplicate=await rt.submit(["target","enroll","--stdin"],line);
    assert.ok(enrolled.created && !duplicate.created && duplicate.target_generation===enrolled.target_generation);
    const renamed=await rt.submit(["target","rename",enrolled.name,"验证板 87","--expected-generation",enrolled.target_generation]);
    check(renamed.display_name==="验证板 87" && renamed.name===enrolled.name,
      "one-line enrollment, deduplication and rename through the platform launcher");
    const {build,boardHistory}=require("../dist/views");
    const deviceItems=await build("devices",s);
    const current=deviceItems.find(d=>d.data.name==="lab-console")?.children;
    check(current?.some(row=>row.data.id===info.session),"current sessions visible on their original devices");
    const suite=(await rt.get(["project","context","--project",s.project(),"--suite","smoke"])).suites[0];
    const recent=await boardHistory(s,suite,suite.targets.find(t=>t.target==="A"),1);
    check(recent[0]?.id===info.run,"latest board report matches role, generation and fingerprint");
    const stream=new EditorPipe(await rt.pipe(info.session,randomBytes(8).toString("hex")),()=>{});
    try {
      await stream.ready;
      const first=await stream.call("observe",{offset:0,after_event:0,wait:0});
      assert.equal(first.session.id,info.session);
      assert.equal(first.session.owned_by_requester,false);
      await assert.rejects(stream.call("input",{data:"rejected",request_id:"lab-denied"}),e=>e.code==="editor_unpaired");
      const second=await stream.call("observe",{offset:0,after_event:0,wait:0});
      check(second.session.cursor===first.session.cursor && !second.session.owned_by_requester,"unpaired editor cannot write");
    } finally { stream.close(false); }

    if(bridge) {
      const resumed=new EditorPipe(await rt.pipe(info.session,randomBytes(8).toString("hex")),()=>{});
      try {
        const recent=await resumed.call("observe",{offset:0,after_event:0,wait:0});
        check(recent.session.id===info.session && !recent.session.owned_by_requester &&
          recent.session.cursor===Buffer.byteLength("终端已连接 · 仅回显\r\nlab@board:~$ "),"reconnect observes the original session without sending input");
      } finally { resumed.close(false); }
    }
    const {terminal,connect}=require("../dist/terminal");
    await terminal(s,{id:info.session});
    const originalPanel=panels.at(-1);
    vscode.window.showQuickPick=async items=>items.find(v=>v.value==="plain");
    await connect(s,{name:"lab-console"});
    const newPanel=panels.at(-1);
    assert.notEqual(newPanel,originalPanel);
    const locator=(await journal.list()).find(e=>e.kind==="session");
    assert.ok(locator?.resource && locator.resource!==info.session);
    const second=await rt.get(["session","get",locator.resource]);
    assert.equal(second.shared,true);
    assert.ok(!second.controlled);
    const panelCount=panels.length;
    await terminal(s,{id:info.session});
    assert.equal(panels.length,panelCount);
    newPanel.dispose();
    const reopened=new Scope(extension,{runtime:rt,journal:new Journal(path.join(root,"index"),install,project)},
      {refresh(){},async entry(e,r){assert.equal(e.id,locator.id);assert.equal(r.id,second.id);}});
    await reopened.recover(locator);
    const retained=await rt.get(["session","get",info.session]);
    check(retained.state==="open"&&!retained.controlled&&originalPanel.visible,"second terminal independent, original session survives panel disposal");

    report(s,{id:info.run},true);
    const proof=await page();
    check(proof.status==="验证通过" && proof.facts.some(([k,v])=>k==="实际回读"&&v==="demo-v2"),"existing Agent board proof");
    report(s,{id:info.stale},false);
    check((await page()).status==="版本不一致","mismatched running version is not a pass");

    const remote="/文件/样例 01.pkg";
    const dest=path.join(project,"下载 01.pkg");
    const input=path.join(project,"fixture package.pkg");
    const source={name:"lab-source",remote};
    const transferDone=async()=>{
      require("../dist/operations").operation(s,entries.at(-1).result);
      const proof=await poll(page,p=>!p.autoRefresh);
      assert.equal(proof.status,"执行完成");
    };
    const original=await fs.readFile(input);
    const before=await rt.get(["file","list",source.name,"/文件"]);
    assert.equal(before.entries[0].path,remote);
    await sendFile(s,"upload",source,vscode.Uri.file(input));
    const conflict=(await page()).review;
    assert.ok(conflict && conflict.from.digest===hash(original) && conflict.to.digest!==conflict.from.digest);
    assert.ok(conflict.options[0].title==="保留两份" && conflict.options[1].note.includes("无法撤销"));
    await conflict.options[1].action.run();
    await transferDone();
    const after=await rt.get(["file","list",source.name,remote,"--inspect-file"]);
    check(after.sha256===hash(original) && modal.at(-1).label==="覆盖远端文件" &&
      modal.at(-1).detail.includes(after.sha256),"pinned overwrite with old and new digests");
    const count=entries.length;
    await sendFile(s,"upload",source,vscode.Uri.file(input));
    check(entries.length===count && notices.at(-1)?.includes("相同内容"),"identical upload skipped");
    vscode.window.showSaveDialog=async()=>vscode.Uri.file(dest);
    const priorPrompts=modal.length;
    await sendFile(s,"download",source);
    assert.equal(modal.length,priorPrompts,"no second approval for a selected new download");
    await transferDone();
    check((await fs.readFile(dest)).equals(original),"download to a path with spaces and Unicode");
    vscode.window.showQuickPick=async items=>items.find(item=>item.value==="lab-sink");
    const destination="/样例 01.pkg";
    vscode.window.showInputBox=async()=>"/";
    await relay(s,source);
    const transfer=await poll(page,p=>!p.autoRefresh);
    const data=await rt.get(["file","list","lab-sink",destination,"--inspect-file"]);
    check(data.sha256===hash(original) && transfer.status==="执行完成","relay between independent SSH accounts");

    vscode.window.showInputBox=async()=>"/文件";
    await relay(s,source);
    const waiting=await poll(page,p=>!p.autoRefresh);
    assert.ok(waiting.review && waiting.review.to.path===remote && waiting.review.from.digest===hash(original));
    assert.equal(waiting.review.options[0].title,"保留两份");
    assert.ok(waiting.review.options[0].note.includes("样例 01 (2).pkg"));
    assert.equal(waiting.review.to.size,Buffer.byteLength("safe fixture"));
    await waiting.review.options[0].action.run();
    const resolved=await poll(page,p=>!p.autoRefresh);
    const existing=await rt.get(["file","list","lab-sink",remote,"--inspect-file"]);
    const copy=await rt.get(["file","list","lab-sink","/文件/样例 01 (2).pkg","--inspect-file"]);
    check(existing.sha256===hash(Buffer.from("safe fixture")) && copy.sha256===hash(original) &&
      resolved.facts.some(([k,v])=>k==="远端文件"&&v==="/文件/样例 01 (2).pkg"),"relay preserves the original and reports the actual copy path");

    vscode.window.showQuickPick=async items=>items.find(item=>item.value?.name==="sim-prbs");
    await runTest(s,{name:"sim-ssh"});
    const form=panels.at(-1);
    assert.equal(form.viewType,"remoteMng.form");
    const id=form.webview.html.match(/<script nonce="(\w+)"/)[1];
    const catalog=await rt.get(["test","catalog"]);
    const rules=catalog.tests.find(v=>v.name==="sim-prbs").parameters;
    const values=Object.fromEntries(Object.entries(rules).map(([k,spec],i)=>
      ["v"+i,String(({mode:"async",outcome:"pass",duration:0.15})[k]??spec.default??"")]));
    await form.webview.receive({id,type:"review",values});
    assert.ok(!form.outbox.at(-1)?.notice,form.outbox.at(-1)?.notice || "test form rejected");
    await action("开始测试");
    const test=await poll(page,view=>!view.autoRefresh);
    check(test.status==="本轮 TI 通过","TI procedure, current round only");

    const {route}=require("../dist/routes");
    const rendered=[];
    for (const [command,data] of [["taskLibrary",{}],["task",{id:info.task}],["history",{}],["taskBook",{}],
      ["testLibrary",{}],["device",{name:"lab-source"}],["monitor",{name:"lab-console"}],
      ["helper",{name:"lab-console"}],["manage",{}],["agents",{}],["integrations",{}],["maintenance",{}]]) {
      const start=history.length;
      // Force the Skill probes to use the private lab's Claude and Codex roots.
      install.test=["integrations","maintenance"].includes(command);
      await route(s,command,data);
      assert.ok(history.length>start,command+" did not open a page");
      const view=await page();
      assert.ok(view.title && view.kicker && Array.isArray(view.sections),command);
      if(command==="maintenance") {
        assert.equal(view.status,"无法核验发行清单");
        assert.ok(view.actions.every(a=>!a.label.includes("更新") && !a.label.includes("回退")));
      }
      rendered.push(command);
      install.test=false;
    }
    check(rendered.length===12,"device, monitor, Helper, activity, task, test, settings and integrations views");
    await route(s,"task",{id:info.task});
    await action("核对运行");
    const preview=await page();
    check(preview.status==="已预检 · 尚未运行" && preview.actions.some(a=>a.label==="确认运行"),"ordinary task preflight");
    const {editTask}=require("../dist/author");
    const originalFlow=await rt.get(["workflow","get",info.task]);
    const draft={...originalFlow.definition,name:"本机副本 · "+randomBytes(4).toString("hex")};
    editTask(s,{definition:draft});
    await action("检查依赖");
    assert.equal((await page()).status,"结构校验通过");
    await action("保存任务");
    const saved=entries.at(-1);
    assert.equal(saved.kind,"task");
    const stored=await rt.get(["workflow","get",saved.result.id]);
    check(stored.id!==info.task && stored.definition.name===draft.name,"workflow edit and save without execution");
    if(bridge) {
      await fs.writeFile(path.join(root,"extension-task.json"),JSON.stringify({id:stored.id,name:draft.name}),{flag:"wx"});
      const {createTask,exportTask}=require("../dist/author");
      const select=name=>{
        const file=vscode.Uri.file(path.join(project,name));
        vscode.window.showOpenDialog=async()=>[file];
        vscode.window.showSaveDialog=async()=>file;
        return file.fsPath;
      };
      const exported=select("任务 副本.rmg-flow.json");
      await exportTask(s,stored);
      vscode.window.showQuickPick=async items=>items.find(i=>i.value==="import");
      await createTask(s);
      const commandForm=panels.at(-1);
      assert.equal(commandForm.viewType,"remoteMng.form");
      assert.match(commandForm.webview.html,/其他任务类型/);
      const nonce=commandForm.webview.html.match(/<script nonce="(\w+)"/)[1];
      await commandForm.webview.receive({id:nonce,type:"alternate",values:{}});
      assert.ok(!commandForm.outbox.at(-1)?.notice,commandForm.outbox.at(-1)?.notice||"import preview rejected");
      const transfer=await page();
      check(transfer.title===draft.name && Object.fromEntries(transfer.facts)["SHA-256"]===hash(await fs.readFile(exported)),
        "workflow export to Windows and import preview in WSL match by digest");
      await route(s,"manage",{});
      const backup=(await page()).sections.flatMap(x=>x.rows||[]).find(x=>x.title==="配置与设备包");
      assert.ok(backup);
      await backup.actions[0].run();
      const config=await page();
      const run=label=>config.actions.find(a=>a.label===label).run();
      vscode.window.showQuickPick=async items=>items.filter(i=>i.value==="lab-console");
      const targets=select("设备 清单.rmg.json");
      await run("导出设备包");
      await run("预览设备包");
      assert.equal(Object.fromEntries((await page()).facts)["来源"],targets);
      const configFile=select("个人设置 01.json");
      await run("导出本机配置");
      await run("预览导入配置");
      check(Object.fromEntries((await page()).facts)["来源"]===configFile,
        "device and configuration exports round trip without applying changes");
    }
    const board={suite:"smoke",target:"A"};
    await verify(s,"verify",board);
    const review=await page();
    assert.equal(review.status,"预检就绪");
    await action("在 A 上加载并验证");
    const received=entries.at(-1);
    assert.equal(received.kind,"boardReport");
    assert.equal((await page()).status,"预览已使用");
    report(s,received.result,true);
    const verified=await poll(page,view=>!view.autoRefresh);
    assert.equal(verified.status,"验证通过");
    const e=(await journal.list()).find(e=>e.id===received.result.request_id);
    assert.ok(e && e.resource===received.result.id);
    await s.recover(e);
    check(entries.at(-1).result.id===e.resource,"recovered original run without replay");

    await assert.rejects(verify(s,"deploy",board),e=>e.code==="suite_required");
    await verify(s,"deploy",{suite:"load",target:"C"});
    await action("在 C 上部署并回读版本");
    report(s,entries.at(-1).result,true);
    const deployment=await poll(page,view=>!view.autoRefresh);
    check(deployment.status.includes("部署完成")&&!deployment.status.includes("验证通过"),"deploy and verify have distinct outcomes");
    vscode.window.showQuickPick=async items=>items;
    await verify(s,"batch",{suite:"smoke"});
    await action("按顺序验证 2 块板");
    const batch=entries.at(-1);
    assert.equal(batch.kind,"batchReport");
    require("../dist/reports").batchReport(s,batch.result);
    const comparison=await poll(page,view=>!view.autoRefresh);
    const results=comparison.sections.find(v=>v.title==="逐板结果").rows;
    check(results.length===2 && results.every(r=>r.status==="验证通过"),"two independently verified boards");
  } finally { s.dispose(); }
}
exercise(process.argv[2]).catch(e=>{
  console.error(e.name,e.code||"failed",e.message.slice(0,160),e.stack.split("\n").filter(v=>v.includes("loopback.cjs")).slice(0,2));
  process.exitCode=1;
});
