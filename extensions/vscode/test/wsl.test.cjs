"use strict";
const {test}=require("node:test");
const assert=require("node:assert/strict");
const path=require("node:path");
const {vscode,extension}=require("./host.cjs");
const {Scope}=require("../dist/scope");
const {Runtime,inside}=require("../dist/runtime");
const {Journal}=require("../dist/journal");
const {Failure}=require("../dist/model");
const {remembered,remember,connectionKey,chooseManager,confirmDistribution}=require("../dist/connections");
const wsl=require("../dist/wsl");
const {distributions,wslChoice,wslEnv,windowsPath,linuxPath,discoverWsl}=wsl;
const local={kind:"windows",title:"Windows",account:"worker",authority:""};
const choice={distribution:"Ubuntu-24.04",user:"dev"};
const host={kind:"wsl",title:"Windows → WSL · Ubuntu-24.04",account:"dev",authority:"test"};
const bridge={choice,accountId:"1000:local"};
const install={host,root:"/home/dev/install",home:"/home/dev/.remote-mng",version:"0.0.1",bridge};
const fails=code=>e=>e instanceof Failure && e.code===code;

test("WSL list preserves exact registered names in UTF-16LE/UTF-8, rejects options and display controls",()=>{
  for(const format of ["utf16le","utf8"]){
    const result=distributions(Buffer.from("\uFEFFUbuntu-24.04\r\n工程 Linux\r\n--all\r\nUbuntu-24.04\r\nBad\u202eName\n",format));
    assert.deepEqual(result,["Ubuntu-24.04","工程 Linux"]);
  }
  assert.deepEqual(distributions(Buffer.alloc(0)),[]);
  assert.equal(wslChoice({distribution:"Ubuntu",installRoot:"/home/dev/程序 A/"}).installRoot,"/home/dev/程序 A");
  for(const changed of [{distribution:"--user"},{distribution:"Ubuntu\n--exec"},{distribution:"Ubuntu/"},{distribution:"bad\0name"},
    {user:"-root"},{user:"dev && bad"},{installRoot:false},{stateHome:null}])
    assert.throws(()=>wslChoice({...choice,...changed}),fails("wsl_choice"));
  for(const value of ["relative","C:\\data","/home/dev/../other","/home/\nfoo","/mnt/c\\file"])
    assert.throws(()=>linuxPath(value),fails("invalid_path"));
});

test("the WSL launch environment cannot forward an agent identity, extension environment or user-selected WSLENV",()=>{
  const prior=process.env;
  try{
    process.env={...prior,WSLENV:"RMG_HOME/p:EXTRA",rmg_client_id:"a",CODEX_THREAD_ID:"b",Claude_Code_session_id:"c",
      PythonPath:"ignored",NODE_OPTIONS:"no",ELECTRON_RUN_AS_NODE:"1",RMG_HOME:"wrong"};
    assert.equal(Object.keys(wslEnv()).some(k=>/^(WSLENV$|RMG_|CLAUDE_|CODEX_|PYTHON|NODE_OPTIONS$|ELECTRON_)/i.test(k)),false);
  }finally{process.env=prior;}
});

test("Windows drives, WSL paths, host authorities and project boundaries remain distinct",async()=>{
  assert.equal(windowsPath("E:/项目/包 A ' & 1.pkg"),"E:\\项目\\包 A ' & 1.pkg");
  for(const value of ["C:relative","//host/share","\\\\wsl.localhost\\Ubuntu\\home","/mnt/c","C:\\file:stream",
    "C:\\temp\\..\\escape","C:\\name.\\x","D:\\test\nname","\\\\?\\D:\\test"])
    assert.throws(()=>windowsPath(value),fails("wsl_path"));
  assert.equal(inside("/mnt/e/Project","/mnt/e/project/pkg",path.posix),false);
  assert.equal(inside("/mnt/e/a","/mnt/e/ab/pkg",path.posix),false);
  await assert.rejects(discoverWsl(host,choice),fails("unsupported_host"));
  const root={uri:vscode.Uri.file(path.resolve("project")),name:"project"};
  const s=new Scope(extension,{runtime:new Runtime(install),root,managerRoot:"/mnt/e/project"},{});
  assert.equal(s.project(),"/mnt/e/project");
  assert.equal(s.file(vscode.Uri.file(path.join(root.uri.fsPath,"包.pkg")),true),path.join(root.uri.fsPath,"包.pkg"));
  assert.throws(()=>s.file(vscode.Uri.file(root.uri.fsPath+"-outside"),true),fails("wrong_file"));
  assert.throws(()=>s.file(new vscode.Uri(root.uri.fsPath,"vscode-remote","wsl+Ubuntu")),fails("wrong_file"));
  const unmapped=new Scope(extension,{runtime:new Runtime(install),root},{});
  assert.throws(()=>unmapped.project(),fails("wsl_path"));
  s.dispose();unmapped.dispose();
});

test("only workspace paths are translated, including typed Windows paths, while POSIX and device fields survive",async t=>{
  const runtime=new Runtime(install),seen=[];
  t.mock.method(runtime,"managerPath",async (value,mode)=>{
    seen.push([value,mode]);
    return "/media/drive-e/"+value.slice(3).replaceAll("\\","/");
  });
  const s=new Scope(extension,{runtime},{});
  const roles=[{key:"code",kind:"workspace"},{key:"loader",kind:"device"}];
  assert.equal(await s.workspaceBinding("E:\\工程 A"),"/media/drive-e/工程 A");
  assert.equal(await s.workspaceBinding("/home/dev/work"),"/home/dev/work");
  assert.equal(await s.workflowPath(roles,"code","source","E:\\工程 A\\demo.pkg"),"/media/drive-e/工程 A/demo.pkg");
  assert.equal(await s.workflowPath(roles,"code","produces","E:\\工程 A\\out\\*.pkg"),"/media/drive-e/工程 A/out/*.pkg");
  for(const text of ["/opt/build","pkg.bin","{{steps.compile.output}}"])
    assert.equal(await s.workflowPath(roles,"code","source",text),text);
  for(const text of ["E:\\tmp","/opt/boot"])assert.equal(await s.workflowPath(roles,"loader","cwd",text),text);
  assert.deepEqual(seen,[["E:\\工程 A","directory"],["E:\\工程 A\\demo.pkg","input"],["E:\\工程 A\\out","directory"]]);
  s.dispose();
});

test("connection preferences stay local to one workspace and never override Remote SSH or a native WSL host",async()=>{
  const map=new Map(), state={get:k=>map.get(k),update:(k,v)=>map.set(k,v)};
  await remember(state,local,choice);
  assert.equal(remembered(state,local).distribution,choice.distribution);
  assert.equal(remembered(state,{...local,kind:"ssh"}),undefined);
  assert.equal(remembered(state,host),undefined);
  assert.equal(remembered({get:()=>undefined},local),undefined);
  await remember(state,host,undefined);
  assert.equal(remembered(state,local).user,"dev");
  map.set(connectionKey,{distribution:"bad/name"});
  assert.throws(()=>remembered(state,local),fails("wsl_choice"));
  await remember(state,local,undefined);
  assert.equal(remembered(state,local),undefined);
  const dir=item=>new Journal("receipts",item,"/mnt/e/project").directory;
  for(const changed of [{host:{...host,authority:"other"}},{host:{...host,account:"test"}},
    {host:local},{root:"/tmp/install"},{home:"/home/dev/Other"}])
    assert.notEqual(dir({...install,...changed}),dir(install));
});

test("user cancellation, a missing distro and a stopped distro never fall back to the default",async t=>{
  const runtime=require("../dist/runtime");
  t.mock.method(runtime,"identify",()=>local);
  const state={get:()=>choice,update:()=>assert.fail("unexpected persistent change")};
  let running=false, present=true, selection="cancel";
  t.mock.method(wsl,"listWsl",async only=>present && (!only || running) ? [choice.distribution] : ["Other"]);
  t.mock.method(vscode.window,"showQuickPick",async items=>items.find(i=>i.value===selection));
  assert.equal(await chooseManager(state),undefined);
  selection="wsl-0";
  assert.equal((await chooseManager(state)).wsl.user,choice.user);
  selection="local";
  assert.deepEqual(await chooseManager(state),{});
  await assert.rejects(confirmDistribution(choice.distribution,false),fails("wsl_stopped"));
  assert.equal(await confirmDistribution(choice.distribution,true),false);
  running=true;
  assert.equal(await confirmDistribution(choice.distribution,false),true);
  present=false;
  await assert.rejects(confirmDistribution(choice.distribution,true),fails("wsl_missing"));
});

test("a bridged runtime matches the exact Linux state directory before enabling writes",async t=>{
  const rt=new Runtime(install);
  t.mock.method(rt,"get",async args=>args[0]==="schema"?{schema_version:1,tool_version:install.version,
    cli:{arguments:[{name:"no_autostart"}]}}:{version:install.version,home:install.home.toUpperCase(),
    protocol_version:2,running:true,editor:{protocol:1,pairing:true}});
  await assert.rejects(rt.inspect(),fails("wrong_manager"));
  assert.equal(rt.online,false);
  await assert.rejects(rt.submit(["session","open"]),fails("incompatible"));
  rt.dispose();
});

test("a disconnected bridge cannot submit a command or retry it on the native machine",async t=>{
  const rt=new Runtime(install),checked=[];
  rt.editor=rt.online=true;
  t.mock.method(wsl,"requireRunning",async b=>{checked.push(b);throw new Failure("wsl_stopped","offline");});
  await assert.rejects(rt.submit(["session","open"]),fails("wsl_stopped"));
  assert.deepEqual(checked,[bridge]);
  rt.dispose();
});
