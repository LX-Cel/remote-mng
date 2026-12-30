"""Exercise the shipped console script's device journeys without remote hosts."""
import json
from pathlib import Path
import shutil

import pytest

from frontend_scenario import run_scenario


NODE = shutil.which("node")
SCRIPT = Path(__file__).parents[1] / "src/remote_mng/assets/dashboard/console.js"
pytestmark = pytest.mark.skipif(not NODE, reason="Node is required for console interaction checks")

HARNESS = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const {webcrypto} = require('node:crypto');
class Element {
  constructor(tag, id='') {
    this.style={};
    this.tagName=tag; this.id=id; this.dataset={}; this.children=[]; this.handlers={}; this.hidden=false; this.disabled=false; this.textContent=''; this._value=''; this.type=''; this.className='';
    const classes=()=>this.className.split(/\s+/).filter(Boolean);
    this.classList={
      contains:name=>classes().includes(name),
      add:name=>{this.className=[...new Set([...classes(),name])].join(' ');},
      remove:name=>{this.className=classes().filter(item=>item!==name).join(' ');},
      toggle:(name,force)=>{const add=force??!classes().includes(name);this.classList[add?'add':'remove'](name);return Boolean(add);},
    };
  }
  get firstChild() { return this.children[0]??null; }
  get value() { return this._value; }
  set value(value) { const str=String(value); this._value=this.tagName==='select' && !this.options.some(o=>o.value===str) ? '' : str; }
  get options() { return this.children.filter(c=>c.tagName==='option'); }
  append(...items) { for(const item of items) this.insertBefore(item,null); if(this.tagName==='select' && !this.options.some(o=>o.value===this._value))this._value=this.options[0]?.value||''; }
  insertBefore(item,before) {
    if(item===before)return;
    item.remove();item.parentNode=this;
    this.children.splice(before ? this.children.indexOf(before) : this.children.length,0,item);
  }
  remove() { if(this.parentNode) { this.parentNode.children=this.parentNode.children.filter(child=>child!==this);this.parentNode=null; } }
  replaceWith(item) { if(this.parentNode&&this!==item){this.parentNode.insertBefore(item,this);this.remove();} }
  replaceChildren(...items) { this.children.forEach(child=>{child.parentNode=null;});this.children=[];this._value=this.tagName==='select'?'':this._value;this.append(...items); }
  addEventListener(event, handler) { (this.handlers[event] ||= []).push(handler); }
  setAttribute(name,value) { this[name]=value; }
  getAttribute(name) { return this[name]; }
  removeAttribute(name) { delete this[name]; }
  showModal() { this.open=true; }
  close() { this.open=false; }
  focus(options) { document.activeElement=this; this.focusOptions=options; }
  contains(item) { return this===item||this.children.some(child=>child.contains(item)); }
  scrollIntoView(options) { elementScrollCalls.push({id:this.id,options}); }
  async fire(event, extra={}) { for(const handler of this.handlers[event]||[])await handler({currentTarget:this,target:this,preventDefault(){},...extra}); }
  click() { return this.fire('click'); }
}
const inputIds=new Set(['session-target','session-profile']);
const elements=new Map();
const document={handlers:{}, activeElement:null,
 getElementById(id){if(!elements.has(id))elements.set(id,new Element(inputIds.has(id)?'input':'div',id));return elements.get(id);},
 createElement(tag){return new Element(tag);}, createTextNode(text){const n=new Element('text');n.textContent=text;return n;},
 querySelectorAll(){return [];}, addEventListener(event,handler){(this.handlers[event] ||= []).push(handler);},
 dispatchEvent(event){for(const handler of this.handlers[event.type]||[])handler(event);return !event.defaultPrevented;},
 async emit(event,detail){for(const handler of this.handlers[event]||[])await handler({detail});}};
const $=id=>document.getElementById(id);
const calls=[]; const notices=[];
let configState={revision:'rev-1',targets:[],profiles:[],operation_templates:[],credentials:[],settings:{},paths:{},diagnostics:{checks:[]}};
let customApi=null, confirmValue=false;
function adminSnapshot(){
 const snapshot=structuredClone(configState);
 // A live admin snapshot carries both identifiers. Explicitly unavailable rows have neither.
 for(const t of snapshot.targets||[])if(!('target_generation' in t || 'target_config_fingerprint' in t || t.binding_state==='unavailable'))
   Object.assign(t,{target_generation:t.name+'-generation',target_config_fingerprint:t.name+'-config'});
 return snapshot;
}
function observes(path,id){return path.startsWith('sessions/'+id+'/observe?');}
function observation(session,output={}){return {session,output:{data:'',next_offset:0,eof:true,...output},events:[],next_event:0};}
async function api(path,method='GET',params={},headers={},keepalive=false,signal) {
 calls.push({path,method,params:structuredClone(params),...(signal?{signal}:{})});
 if(path.includes('/observe?')&&new URLSearchParams(path.split('?')[1]).get('wait')==='10')return new Promise(()=>{});
 if(customApi){const custom=customApi(path,method,params,headers);if(custom!==undefined)return custom;}
 if(path==='admin')return adminSnapshot();
 if(path==='admin/target.save'){
   const config=structuredClone(params.config); if(params.password)config.password_ref='memory:1234567890abcdef1234:device-auto';
   for(const endpoint of Object.keys(params.connection_passwords||{})) { config[endpoint].password_ref='memory:1234567890abcdef1234:'+endpoint; config[endpoint].password_env=null; }
   for(const steps of [config.login_steps,config.login_flow?.steps])for(const step of steps||[])if(step.send_ref==='__device_password__')step.send_ref=config.password_ref;
   const old=configState.targets.find(t=>t.name===params.name)?.config;
   const changed_channels=old&&['host','port','username','protocol'].some(k=>config[k]!==old[k])?['terminal']:[];
   const result={name:params.name,revision:configState.revision,dry_run:params.dry_run,config,changed_channels,diff:[{field:'targets.'+params.name}]};
   if(!params.dry_run){configState={...configState,revision:'rev-2',targets:[{name:params.name,config,authentication:{state:'ready',references:config.password_ref?[{reference:config.password_ref,available:true}]:[]}}]};result.revision='rev-2';}
   return result;
 }
 if(path.endsWith('/connection-test'))return {connected:true};
 throw Error('Unexpected route '+path);
}
const dashboard={api,confirm:async()=>confirmValue,notice:(value,kind,action)=>{notices.push(value);if(action) $("device-update").replaceChildren(action);},hasToken:()=>true,refreshOverview:async()=>{}};
const windowEvents={};
const scrollCalls=[],elementScrollCalls=[];
const context={document,window:{rmgDashboard:dashboard,scrollTo(options){scrollCalls.push(structuredClone(options));},addEventListener(name,fn){(windowEvents[name]||=[]).push(fn);}},crypto:webcrypto,structuredClone,Date,Map,Set,URL,URLSearchParams,TextEncoder,
 CustomEvent:class{constructor(type,{detail,cancelable=false}){this.type=type;this.detail=detail;this.cancelable=cancelable;}preventDefault(){if(this.cancelable)this.defaultPrevented=true;}},
 RmgTerminalText:{createView:element=>({reset:(value='')=>{element.textContent=value;},write:value=>{element.textContent+=value;},breakStream:value=>{element.textContent+=value;}})},
 queueMicrotask,setInterval(){},setTimeout,clearTimeout,AbortController,confirm:()=>confirmValue,Blob,console};
context.window.requestAnimationFrame=fn=>setTimeout(fn,0);
context.window.cancelAnimationFrame=clearTimeout;
function textTree(node){return node.textContent+node.children.map(textTree).join('');}
function findElement(node,predicate){if(predicate(node))return node;for(const child of node.children){const found=findElement(child,predicate);if(found)return found;}}
function findText(node,tag,text){return findElement(node,item=>item.tagName===tag&&item.textContent===text);}
async function flush(){for(let i=0;i<6;i++)await new Promise(setImmediate);}
const devicePane=()=>$('device-workspace-detail');
const deviceButton=card=>findElement(card,item=>item.tagName==='button'&&item.classList.contains('device-summary')&&textTree(item).startsWith(card.dataset.deviceName));
const groupChoice=(field,value)=>findElement($(field),item=>item.type==='radio'&&item.value===value);
async function openDevice(card=$('device-list').children[0]){
 await deviceButton(card).click();
 return devicePane().children[0];
}
function deviceCommand(name){
 const action=dashboard.deviceCommands().find(item=>item.name===name);
 assert(action,'Expected an available device command: '+name);
 return action.fn();
}
async function maintenanceAction(action){
 await document.emit('rmg:navigate','devices');
 await findText(devicePane(),'button','更多操作').click();
 return findText($('device-tools-layer'),'button',action).click();
}
function loadDirectAdapter(){
  vm.runInNewContext(fs.readFileSync(require('node:path').join(require('node:path').dirname(SCRIPT_PATH),'direct-terminal.js'),'utf8'),context);
}
function load(){
 $('device-editor-panel').hidden=true;
  vm.runInNewContext(fs.readFileSync(require('node:path').join(require('node:path').dirname(SCRIPT_PATH),'help.js'),'utf8'),context);
  vm.runInNewContext(fs.readFileSync(require('node:path').join(require('node:path').dirname(SCRIPT_PATH),'log-page.js'),'utf8'),context);
  vm.runInNewContext(fs.readFileSync(require('node:path').join(require('node:path').dirname(SCRIPT_PATH),'device-groups.js'),'utf8'),context);
  vm.runInNewContext(fs.readFileSync(require('node:path').join(require('node:path').dirname(SCRIPT_PATH),'device-list.js'),'utf8'),context);
  vm.runInNewContext(fs.readFileSync(require('node:path').join(require('node:path').dirname(SCRIPT_PATH),'password-receipts.js'),'utf8'),context);
  vm.runInNewContext(fs.readFileSync(require('node:path').join(require('node:path').dirname(SCRIPT_PATH),'settings-draft.js'),'utf8'),context);
  vm.runInNewContext(fs.readFileSync(ENVIRONMENT_PATH,'utf8'),context);
  vm.runInNewContext(fs.readFileSync(require('node:path').join(require('node:path').dirname(SCRIPT_PATH),'inspections.js'),'utf8'),context);
  vm.runInNewContext(fs.readFileSync(SCRIPT_PATH,'utf8'),context);
  $('refresh-workspace').addEventListener('click',()=>dashboard.refreshAdmin());
}
async function submit(){const button=$('device-save');await $('device-form').fire('submit',{submitter:button});}
async function newDevice(){await $('add-device').click();await $('device-options-toggle').click();$('device-name').value='lab';$('device-host').value='127.0.0.1';$('device-username').value='tester';}
"""


def run_node(script):
    source = HARNESS.replace("ENVIRONMENT_PATH", json.dumps(str(SCRIPT.with_name("environment.js"))))
    source = source.replace("SCRIPT_PATH", json.dumps(str(SCRIPT))) + script
    run_scenario(NODE, source)


def test_device_maintenance_rejects_stale_cleanup_preview_and_restores_checked_device_evidence():
    run_node(r"""
(async()=>{
 const devices=['alpha','beta'].map(name=>({name,config:{protocol:'ssh',host:name+'.test'},
   target_generation:name+'-generation',target_config_fingerprint:'config'}));
 configState.targets=devices;
 let finishPreview;
 customApi=(path,method,params)=>{
   if(path.endsWith('/connection-test'))throw Object.assign(Error(path.includes('/alpha/')?'Alpha login evidence':'Beta login evidence'),{code:'fixture_error'});
   if(path==='targets/alpha/helper/cleanup'&&!params.apply)return new Promise(resolve=>{finishPreview=resolve;});
   if(path==='targets/beta/helper/cleanup')return {plan_id:'beta-plan',jobs:[{job_id:'beta-job',eligible:true}]};
 };
 load();await flush();await document.emit('rmg:navigate','devices');
 const row=name=>$('device-list').children.find(card=>card.dataset.deviceName===name);
 const result=$('device-action-result');
 const clickPane=text=>findText(devicePane(),'button',text).click();
 async function helper(){
   await deviceCommand('清理任务日志');
 }
 await openDevice(row('alpha'));await deviceCommand('测试连接');await helper();
 $('helper-job-ids').value='alpha-job';
 const pending=$('helper-cleanup').click();await flush();
 await $('close-device-maintenance').click();
 await openDevice(row('beta'));await deviceCommand('测试连接');await helper();
 assert.equal($('helper-job-ids').value,'');
 finishPreview({plan_id:'alpha-plan',jobs:[{job_id:'alpha-job',eligible:true}]});await pending;
 assert(!findText(result,'button','按此预览清理日志'));
 assert(!textTree(result).includes('alpha-plan'));
 $('helper-job-ids').value='beta-job';await $('helper-cleanup').click();
 assert(textTree(result).includes('beta-plan'));
 const betaApply=findText(result,'button','按此预览清理日志'); assert(betaApply);
 let confirmCleanup;
 confirmValue=new Promise(resolve=>{confirmCleanup=resolve;});
 const applying=betaApply.click();await flush();
 await $('close-device-maintenance').click();confirmCleanup(true);await applying;
 assert(!calls.some(call=>call.params.apply===true));
 await openDevice(row('alpha'));await clickPane('查看检查详情');
 assert(textTree(result).includes('Alpha login evidence'));
 assert(!textTree(result).includes('Beta login evidence'));
 assert(!textTree(result).includes('beta-plan'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_switch_to_unavailable_card_shows_only_that_device_and_never_retargets_a_stale_click():
    run_node(r"""
(async()=>{
 const ready={name:'alpha',config:{host:'a.test'}};
 const changing={name:'beta',config:{host:'b.test'},binding_state:'unavailable'};
 configState.targets=[ready,changing];load();await flush();await document.emit('rmg:navigate','devices');
 const row=name=>$('device-list').children.find(card=>card.dataset.deviceName===name);
 const stale=row('beta');
 await openDevice(row('alpha'));assert(findText(devicePane(),'button','打开终端'));
 await dashboard.refreshAdmin();
 await openDevice(row('beta'));assert(textTree(devicePane()).includes('beta'));
 assert(textTree(devicePane()).includes('b.test'));
 assert(textTree(devicePane()).includes('设备配置正在更新'));
 assert(!findText(devicePane(),'button','打开终端'));assert(!findText(devicePane(),'button','传文件'));
 await openDevice(row('alpha'));assert(findText(devicePane(),'button','打开终端'));
 configState.targets=[ready,{name:'beta',config:{host:'other.test'},target_generation:'new',target_config_fingerprint:'fp'}];
 await dashboard.refreshAdmin();await openDevice(stale);
 assert(!textTree(devicePane()).includes('beta'));assert(textTree(devicePane()).includes('alpha'));
 assert(!calls.some(c=>c.path==='sessions/open'||c.path==='files/list'||c.path==='admin/target.save'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_unavailable_device_is_read_only_and_must_not_rebind_after_refresh():
    run_node(r"""
(async()=>{
 const old={name:'lab',config:{host:'lab.test'},binding_state:'unavailable',file_endpoint:{available:true}};
 configState.targets=[old];load();await flush();await document.emit('rmg:navigate','devices');await openDevice();
 assert.equal(dashboard.deviceCommands().length,0);
 assert(!findText(devicePane(),'button','传文件'));
 assert(!findText(devicePane(),'button','打开终端'));
 assert(!findText(devicePane(),'button','更多操作'));
 assert(textTree(devicePane()).includes('设备配置正在更新'));
 configState.targets=[{name:'lab',config:old.config,target_generation:'fresh',target_config_fingerprint:'fp'}];
 await document.emit('rmg:edit-target','lab');await flush();
 await document.emit('rmg:terminal-target',old);await flush();
 assert($('device-editor-panel').hidden);
 await dashboard.refreshAdmin();
 assert(!calls.some(c=>c.path==='sessions/open'||c.path==='files/list'||c.path==='admin/target.save'));
 await openDevice();assert(findText(devicePane(),'button','打开终端'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_delete_preview_will_not_rebind_to_a_same_name_replacement_after_refresh():
    run_node(r"""
(async()=>{
 const old={name:'lab',config:{host:'original.test'},target_generation:'old',target_config_fingerprint:'config'};
 configState.targets=[old];load();await flush();await document.emit('rmg:navigate','devices');
 await findText(devicePane(),'button','更多操作').click();
 const tools=$('device-tools-layer').children[0];
 configState={...configState,revision:'rev-2',targets:[{...old,config:{host:'replacement.test'},target_generation:'new'}]};
 await findText(tools,'button','删除设备').click();
 assert.equal(tools.open,false);
 assert(!calls.some(call=>call.path==='admin/target.delete'));
 assert(!$('change-dialog').open);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_device_refresh_preserves_the_pressed_action_when_the_recommended_channel_changes():
    run_node(r"""
(async()=>{
 const board={name:'board',config:{host:'board.test'},target_generation:'g',target_config_fingerprint:'cfg'};
 configState.targets=[board];load();await flush();await document.emit('rmg:navigate','devices');
 const publish=(state,primary_action)=>document.emit('rmg:overview',{targets:[
   {...board,monitor:{summary:{state,primary_action,alerts:[]}}}],sessions:[]});
 await publish('never_connected','test');
 const group=findElement(devicePane(),item=>item.classList.contains('device-row-actions'));
 const transfer=findText(group,'button','传文件'), index=group.children.indexOf(transfer);
 const invoked=[];
 document.addEventListener('rmg:files-target',e=>invoked.push(e.detail.target));
 transfer.focus();
 await transfer.fire('pointerdown');
 await publish('file_only','file');
 await transfer.fire('pointerup');
 await transfer.click();await flush();
 assert.deepEqual(invoked,['board']);
 assert(!calls.some(call=>call.path.endsWith('/connection-test')));
 assert.equal(document.activeElement,transfer);
 assert(transfer.classList.contains('device-primary'));
 const terminal=findText(group,'button','打开终端');
 const connection=findText(group,'button','测试连接');
 await publish('online','terminal');
 assert.equal(group.children[index],transfer);
 assert.equal(transfer.textContent,'传文件');
 assert.equal(transfer.getAttribute('aria-haspopup'),'dialog');
 assert(!transfer.classList.contains('device-primary'));
 assert(terminal.classList.contains('device-primary'));
 assert.equal(connection.textContent,'测试连接');
 await publish('never_connected','test');
 assert(connection.hidden);assert(terminal.classList.contains('device-primary'));
 assert.equal(terminal.textContent,'打开终端');
 assert.equal(document.activeElement,transfer);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_compact_rows_keep_stable_order_preserve_focus_and_separate_debug_activity():
    run_node(r"""
(async()=>{
 const items=['new-board','working','file-box','board'].map(name=>({name,config:{protocol:'ssh',host:name+'.test'},
   target_generation:name+'-g',target_config_fingerprint:'cfg'}));
 configState.targets=items;
 const now=Date.now()/1000;
 const reports=items.map((item,i)=>({...item,activity:{commands:i===3?2:0,jobs:i===3?3:0,sessions:i===3?1:0,jobs_observed_at:i===3?now-5:null},monitor:{summary:{
   state:['never_connected','online','file_only','online'][i],enrolled:i>0,last_confirmed_at:i?now-12:null,
   state_label:['待首次连接','可连接','仅文件可用','可连接'][i],primary_action:['test','terminal','file','terminal'][i],
   local_sessions:i===3?1:0,system_logins:i===3?0:null,needs_attention:false,alerts:i===3?[{metric:'cpu',percent:94}]:[]}}}));
 const publish=()=>document.emit('rmg:overview',{targets:reports,sessions:[]});
 load();await flush();await publish();
 const list=$('device-list');
 const row=name=>list.children.find(child=>child.dataset.deviceName===name);
 const line=name=>row(name).children[0];
 assert.equal(list.children[0],row('new-board'));
 await openDevice(row('board'));const details=devicePane().children[0];
 assert(textTree(details).includes('执行中命令 2已知后台作业 3可接管终端 1系统登录记录0 条'));
 assert(textTree(details).includes('CPU 94%'));
 assert(!textTree(line('working')).includes('CPU'));assert(!textTree(details).includes('内存'));
 assert(textTree(line('file-box')).includes('仅文件可用'));
 assert(textTree(await openDevice(row('file-box'))).includes('仅文件可用'));
 assert(findText(await openDevice(row('working')),'button','打开终端'));
 assert(findText(await openDevice(row('new-board')),'button','打开终端').classList.contains('device-primary'));
 assert.equal(row('board').children.length,1);assert(!textTree(row('board')).includes('Helper'));
 await openDevice(row('board'));
 assert.equal(devicePane().children[0],details);
 assert(textTree(details).includes('Helper'));assert(dashboard.deviceCommands().some(entry=>entry.name==='完整诊断'));
 const name=deviceButton(row('board'));name.focus();
 assert.equal(name.getAttribute('aria-current'),'true');
 reports[3].monitor.summary.alerts=[];reports[2].monitor.summary.needs_attention=true;
 Object.assign(reports[2].monitor.summary,{state:'trust_required',state_label:'需要核对身份',primary_action:'repair'});await publish();
 assert.equal(list.children[0],row('new-board'));assert.equal(details,devicePane().children[0]);
 assert.equal(document.activeElement,name);
 const fileBox=await openDevice(row('file-box'));
 assert(!findText(fileBox,'button','传文件').hidden);
 assert(!findText(fileBox,'button','打开终端').hidden);
 assert(!findText(fileBox,'button','核对 SSH 指纹'));
 await openDevice(row('board'));
 await document.emit('rmg:overview-unavailable',{});
 assert(textTree(line('board')).includes('确认已过期'));assert(!textTree(devicePane()).includes('系统登录记录0 条'));
 assert(textTree(devicePane()).includes('执行中命令 —已知后台作业 —可接管终端 —'));
 await publish();assert(textTree(line('board')).includes('可连接'));
 reports[3].target_config_fingerprint='a-different-device';await publish();
 assert(textTree(line('board')).includes('状态待确认'));assert(!textTree(line('board')).includes('可连接'));
 assert(textTree(devicePane()).includes('执行中命令 —'));
 assert(!calls.some(call=>call.path.startsWith('targets/')));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_device_groups_keep_independent_rows_filters_and_reviewed_move_destinations():
    run_node(r"""
(async()=>{
 const devices=['main','bmc','spare'].map((name,i)=>({name,config:{host:'192.0.2.'+(i+1),protocol:i===1?'telnet':'ssh'},
   target_generation:name+'-generation',target_config_fingerprint:'cfg'}));
 configState.targets=devices;
 configState.device_groups={revision:0,groups:[],members:{}};
 const result=(revision,groups,members,group_id)=>{
   configState.device_groups={revision,groups,members};return {...structuredClone(configState.device_groups),group_id};
 };
 const groups=[{id:'g1',name:'样机 A'}];
 customApi=(path,method,params)=>{
   if(path==='admin/device_group.create'){
     assert.deepEqual(params.targets.map(({name,generation})=>name+':'+generation).join(','),'main:main-generation,bmc:bmc-generation');
     assert.equal(params.expected_revision,0);
     return result(1,groups,{main:'g1',bmc:'g1'},'g1');
   }
   if(path==='admin/device_group.move'){
     assert.equal(params.targets[0].generation,'main-generation');
     if(params.expected_revision===2){
       assert.equal(params.group_id,'g1');
       return result(3,groups,{bmc:'g1',main:'g1'},'g1');
     }
     assert.equal(params.group_id,null);assert.equal(params.expected_revision,1);
     return result(2,groups,{bmc:'g1'},null);
   }
 };
 load();await flush();await document.emit('rmg:navigate','devices');await flush();
 const list=$('device-list'), group=id=>list.children.find(c=>c.dataset.groupId===id);
 assert.equal(list.children[0].dataset.deviceName,'main');
 await $('manage-device-groups').click();await $('group-create').click();$('group-name').value='样机 A';
 for(const check of $('group-targets').children.slice(0,2))check.children[0].checked=true;
 await $('device-group-form').fire('submit');
 assert.equal($('device-group-title').textContent,'管理分组');
 assert.equal(document.activeElement,groupChoice('group-list','g1'));
 await $('device-group-close').click();assert.equal($('device-group-dialog').open,false);
 assert.equal(group('g1').children[1].children.length,2);
 const toggle=group('g1').children[0].children[0];
 assert.equal(toggle.tagName,'button');assert(findText(toggle,'span','样机 A'));
 assert.equal(toggle.getAttribute('aria-expanded'),'true');
 await toggle.click();assert.equal(group('g1').children[1].hidden,true);
 assert.equal(toggle.getAttribute('aria-expanded'),'false');
 $('device-search').value='192.0.2.2';await $('device-search').fire('input');
 assert.equal(group('g1').children[1].hidden,false);assert.equal(group('g1').children[1].children.length,1);
 assert.equal(group('g1').children[1].children[0].dataset.deviceName,'bmc');
 $('device-search').value='样机';await $('device-filter-ssh').click();await $('device-search').fire('input');
 assert.equal(group('g1').children[1].children[0].dataset.deviceName,'main');
 $('device-search').value='';await $('device-filter-all').click();await $('device-search').fire('input');
 assert.equal(group('g1').children[1].children.length,2);
 assert.equal(group('g1').children[1].hidden,true);
 await group('g1').children[0].children[0].click();
 assert.equal(group('g1').children[1].hidden,false);
 const item=group('g1').children[1].children[0];await openDevice(item);
 const picker=()=>findElement(devicePane(),el=>el.classList.contains('device-group-move'));
 assert.equal(picker().value,'g1');
 picker().focus();picker().value='';await picker().fire('change');await flush();
 assert.equal($('device-group-dialog').open,false);
 assert.equal(group('').children[1].children[0].dataset.deviceName,'main');
 assert.equal(picker().value,'');
 await findText($('device-update'),'button','撤销移动').click();await flush();
 assert.equal(picker().value,'g1');
 assert.equal(calls.filter(c=>c.path.endsWith('device_group.move')).length,2);
 assert(!calls.some(c=>c.path.endsWith('/connection-test')));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_stale_group_dialog_reads_back_without_replaying_existing_targets():
    run_node(r"""
(async()=>{
 const target={name:'lab',config:{protocol:'ssh',host:'example.test'},target_generation:'first',target_config_fingerprint:'fp'};
 configState.targets=[target];configState.device_groups={revision:1,groups:[{id:'group',name:'机架'}],members:{}};
 load();await flush();await document.emit('rmg:navigate','devices');await flush();
 await $('manage-device-groups').click();await $('group-collect').click();
 const choice=$('group-targets').children[0].children[0];
 choice.checked=true;await choice.fire('change');
 configState.targets[0]={...target,target_generation:'second'};
 customApi=(path,method,params)=>{
   if(path==='admin/device_group.move'){
     assert.equal(params.targets[0].generation,'first');
     throw Object.assign(new Error('目标已更换'),{code:'target_binding_changed'});
   }
 };
 await $('device-group-form').fire('submit');assert.equal($('group-submit').disabled,true);assert($('group-error').textContent.includes('核对'));
 await $('device-group-form').fire('submit');assert.equal(calls.filter(c=>c.path==='admin/device_group.move').length,1);
 await $('group-cancel').click();assert.equal($('device-group-title').textContent,'管理分组');
 await $('device-group-close').click();assert.equal($('device-group-dialog').open,false);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_saved_group_connection_reports_membership_failure_without_replaying_save_or_test():
    run_node(r"""
(async()=>{
 configState.device_groups={revision:7,groups:[{id:'g1',name:'样机 A'}],members:{}};
 customApi=(path,method,params)=>{
   if(path==='admin/target.save'&&!params.dry_run){
     const saved={name:params.name,config:params.config,target_generation:'created',target_config_fingerprint:'fp'};
     configState.targets=[saved];return saved;
   }
   if(path==='admin/device_group.move'){
     assert.equal(params.expected_revision,7);assert.equal(params.group_id,'g1');assert.equal(params.targets[0].generation,'created');
     configState.device_groups={revision:8,groups:[],members:{}};
     throw Object.assign(new Error('分组已解散'),{code:'group_not_found'});
   }
 };
 load();await flush();await document.emit('rmg:navigate','devices');await flush();
 await $('manage-device-groups').click();await $('group-add').click();
 assert.equal($('device-group').value,'g1');
 assert(groupChoice('device-group-options','g1').checked);
 $('device-name').value='lab';$('device-host').value='192.0.2.5';$('device-username').value='tester';$('device-password').value='PRIVATE';
 await submit();assert(!$('change-dialog').open);
 assert.equal($('device-editor-panel').hidden,true);assert.equal($('device-list').children[0].dataset.deviceName,'lab');
 assert.equal(calls.filter(c=>c.path==='admin/target.save'&&!c.params.dry_run).length,1);
 assert.equal(calls.filter(c=>c.path==='admin/device_group.move').length,1);
 assert.equal(calls.filter(c=>c.path.endsWith('/connection-test')).length,0);
 assert($('device-feedback').textContent.includes('已保存，分组未确认'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


@pytest.mark.parametrize("catalog_recovers", [True, False])
def test_acknowledged_save_finishes_grouping_when_admin_read_fails(catalog_recovers):
    run_node("const RECOVERS=" + json.dumps(catalog_recovers) + ";" + r"""
(async()=>{
 configState.device_groups={revision:0,groups:[{id:'g1',name:'机架'}],members:{}};
 let saved=false,reads=0;
 customApi=(path,method,params)=>{
   if(path==='admin/target.save'&&!params.dry_run){
     saved=true;
     const item={name:params.name,config:params.config,target_generation:'confirmed-generation',target_config_fingerprint:'cfg'};
     configState.targets=[item];return item;
   }
   if(path==='admin'&&saved){reads++;if(!RECOVERS||reads===1)throw Error('目录读取失败');}
   if(path==='admin/device_group.move'){
     assert.equal(params.expected_revision,0);assert.equal(params.targets[0].generation,'confirmed-generation');
     configState.device_groups={revision:1,groups:configState.device_groups.groups,members:{lab:'g1'}};
     return configState.device_groups;
   }
 };
 load();await flush();await document.emit('rmg:navigate','devices');await flush();
 await $('manage-device-groups').click();await $('group-add').click();
 $('device-name').value='lab';$('device-host').value='192.0.2.4';$('device-username').value='tester';$('device-password').value='PRIVATE';
 await submit();assert(!$('change-dialog').open);
 assert($('device-editor-panel').hidden);assert(!$('change-dialog').open);
 assert.equal(calls.filter(c=>c.path==='admin/target.save'&&!c.params.dry_run).length,1);
 assert.equal(calls.filter(c=>c.path==='admin/device_group.move').length,1);
 assert.equal(calls.filter(c=>c.path.endsWith('/connection-test')).length,0);
 if(RECOVERS)assert(textTree($('device-list')).includes('lab'));
 else assert($('device-feedback').textContent.includes('已保存并已加入“机架”。 请刷新设备列表。'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_expanding_a_device_reads_only_the_bound_helper_report():
    run_node(r"""
(async()=>{
 const item={name:'lab',target_generation:'gen',target_config_fingerprint:'cfg',config:{protocol:'ssh',host:'fixture.invalid'}};
 configState.targets=[item];load();await flush();
 const summary={...item,storage:{checked_at:500},details_available:true};
 let reads=0;dashboard.api=async(path,...args)=>{
   if(!path.includes('/observations?'))return api(path,...args);
   reads++;assert.equal(path,'targets/lab/observations?generation=gen&fingerprint=cfg');assert.equal(args.length,0);
   return {...item,storage:{checked_at:500,protocol:1,supported:true,storage_protocol:1,free_bytes:10485760,used_bytes:1024,space_ready:true}};
 };
 const publish=()=>document.emit('rmg:overview',{targets:[summary],sessions:[]});
 await publish();assert.equal(reads,0);
 await openDevice();await flush();assert.equal(reads,1);assert(textTree(devicePane()).includes('10 MiB'));
 const helper=findText(devicePane(),'button','后台任务与存储');
 assert(helper&&!helper.hidden);
 await helper.click();await flush();assert.equal(helper.getAttribute('aria-expanded'),'true');
 await helper.click();await flush();assert.equal(helper.getAttribute('aria-expanded'),'false');
 await publish();await flush();assert.equal(reads,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_device_business_actions_stay_available_after_an_observed_login_or_identity_failure():
    run_node(r"""
(async()=>{
 const item={name:'only-file',target_generation:'g',target_config_fingerprint:'fp',
   config:{protocol:'ssh',host:'device.test',allowed_actions:['transfer']},file_endpoint:{available:true}};
 configState.targets=[item];load();await flush();await document.emit('rmg:navigate','devices');
 const requested=[];
 document.addEventListener('rmg:files-target',evt=>requested.push(evt.detail));
 const files=findText(devicePane(),'button','传文件');
 for(const state of ['trust_required','auth_required']){
   const summary={state,primary_action:'repair',channel:'file',enrolled:true,needs_attention:true};
   await document.emit('rmg:overview',{targets:[{...item,monitor:{summary}}],sessions:[]});
   assert.equal(findText(devicePane(),'button','传文件'),files);
   assert(!files.hidden&&files.classList.contains('device-primary'));
   assert(findText(devicePane(),'button','打开终端').hidden);
   assert(!findText(devicePane(),'button','更新文件登录'));
   assert(!findText(devicePane(),'button','核对 SSH 指纹'));
   await files.click();await flush();
   assert.equal(requested.at(-1).target,'only-file');assert.equal(requested.at(-1).target_generation,'g');
   assert.equal(requested.at(-1).target_config_fingerprint,'fp');
 }
 assert.equal(requested.length,2);
 assert(!calls.some(c=>c.method==='POST'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_monitor_repair_keeps_file_endpoint_and_infers_single_terminal_route():
    run_node(r"""
(async()=>{
 const item={name:'board',target_generation:'g',target_config_fingerprint:'f',config:{protocol:'ssh',
   host:'terminal.test',password_ref:'memory:terminal',transfer:{host:'files.test',username:'files',password_ref:'memory:files'}}};
 configState.targets=[item];load();await flush();
 customApi=(path,method,params)=>{
  if(path!=='admin/hostkey.probe')return;
  return {name:'board',route:params.route,revision:'rev-1',target_generation:'g',target_config_fingerprint:'f',
   host:'files.test',port:22,fingerprint:'SHA256:file',algorithm:'ssh-ed25519',probe_id:'probe-file',expires_at:Date.now()/1000+60};
 };
 const report={...item,monitor:{summary:{state:'auth_required',state_label:'需要登录凭据',primary_action:'repair',enrolled:true,channel:'file',needs_attention:true}}};
 const publish=()=>document.emit('rmg:overview',{targets:[report],sessions:[]});
 const resolve=async action=>{
   const summary=report.monitor.summary;
   summary.recovery={channel:summary.channel,action};
   summary.channels={[summary.channel]:{state:summary.state}};
   await publish();
   await document.emit('rmg:show-target',{...item,resolve:action});await flush();
 };
 await resolve('provide_credentials');
 assert(context.window.rmgDetailViews.isOpen($('device-auth-advanced')));assert(!$('device-transfer-options').hidden);
 assert.equal(document.activeElement,$('device-transfer-auth'));assert.equal($('device-transfer-ref').value,'memory:files');
 assert.equal($('device-credential').value,'memory:terminal');assert(!$('device-password-dialog').open);
 report.monitor.summary.state='trust_required';await resolve('verify_identity');
 assert(!$('hostkey-maintenance').hidden);assert.equal($('hostkey-endpoint').value,'transfer');
 assert($('hostkey-options').hidden);assert($('hostkey-jump').hidden);assert(!$('hostkey-transfer').hidden);
 assert.equal(document.activeElement.id,'verified-hostkey-fingerprint');
 assert.deepEqual(calls.filter(c=>c.method==='POST'),[{path:'admin/hostkey.probe',method:'POST',
   params:{name:'board',route:'transfer',expected_target_generation:'g',expected_target_config_fingerprint:'f'}}]);
 await $('close-device-maintenance').click();
 report.monitor.summary.channel='terminal';await resolve('verify_identity');
 assert(!findText(devicePane(),'button','处理异常'));
 assert.equal(calls.filter(c=>c.path.endsWith('/connection-test')).length,0);
 assert.equal(calls.filter(c=>c.path==='admin/hostkey.probe').at(-1).params.route,'target');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_agent_device_changes_refresh_the_roster_without_replacing_an_open_draft():
    run_node(r"""
(async()=>{
 const make=name=>({name,config:{protocol:'ssh',host:name+'.test'},target_generation:name,target_config_fingerprint:'v1'});
 const board=make('board'), added=make('new-board');
 configState.targets=[board];load();await flush();await document.emit('rmg:navigate','devices');await flush();
 await newDevice();$('device-host').value='draft.test';await $('device-host').fire('input');
 const localReads=()=>calls.filter(c=>c.path==='admin').length;
 const previous=localReads();
 configState.targets=[board,added];
 await document.emit('rmg:overview',{targets:[board,added],sessions:[]});await flush();
 assert.equal(localReads(),previous+1);assert.equal($('device-list').children.length,2);
 await document.emit('rmg:overview',{targets:[board,added],sessions:[]});await flush();
 assert.equal(localReads(),previous+1);
 configState.targets=[added];await document.emit('rmg:overview',{targets:[added],sessions:[]});await flush();
 assert.equal($('device-list').children.length,1);assert.equal($('device-list').children[0].dataset.deviceName,'new-board');
 assert.equal($('device-editor-panel').hidden,false);assert.equal($('device-host').value,'draft.test');
 assert(!calls.some(c=>c.path.startsWith('targets/')));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_environment_reads_locally_and_submits_selection_with_the_reviewed_binding():
    run_node(r"""
(async()=>{
 const observed={profile:'auto',declared_profile:'auto',entry:{value:'posix',source:'shell_probe'},
   os:{value:'Ubuntu',source:'/etc/os-release',observed_at:12345},os_family:{value:['debian'],source:'/etc/os-release'},
   architecture:{value:'aarch64',source:'uname_m'}};
 const bound={target:'lab',target_generation:'old-generation',target_config_fingerprint:'old-account'};
 customApi=(path,method)=>path==='targets/lab/environment' ?
   {...bound,environment:method==='GET'?observed:{...observed,declared_profile:'hi1712-openubmc',conflict:true,
     conflicting_fields:['chip']}}:undefined;
 load();await flush();
 const {element:card}=context.window.rmgEnvironment.devicePanel('lab',{environment:observed});
 assert.equal(calls.filter(c=>c.path==='targets/lab/environment').length,0);
 await findText(card,'button','查看探测来源').click();
 assert(textTree(card).includes('Ubuntu · /etc/os-release · 上次观测于')); assert(textTree(card).includes('debian'));
 assert(textTree(card).includes('系统架构：aarch64 · uname -m'));
 const choice=findElement(card,item=>item.type==='radio'&&item.value==='hi1712-openubmc'),save=findText(card,'button','保存适配方案');
 assert(save.disabled);choice.checked=true;await choice.fire('change');assert(!save.disabled);
 await save.click();
 const changes=calls.filter(c=>c.path==='targets/lab/environment');
 assert.deepEqual(changes.map(c=>c.method),['GET','POST']);
 assert.deepEqual(changes[1].params,{profile:'hi1712-openubmc',expected_target_generation:'old-generation',
   expected_target_config_fingerprint:'old-account'});
 assert(textTree(card).includes('有冲突（芯片）'));assert(!calls.some(c=>c.path.endsWith('/connection-test')));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_lost_prepare_reply_queries_only_original_session_and_shows_agent_receipts_as_observer():
    run_node(r"""
(async()=>{
 let rid,owned=true;
 const action={method:'session.exec',params:{id:'s1'}};
 const storage=new Map();context.sessionStorage={getItem:k=>storage.get(k)||null,
   setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
 customApi=(path,method,params)=>{
   if(observes(path,'s1')||observes(path,'s2'))return observation({id:path.split('/')[1],state:'open',control_state:owned?'owned':'agent',
     owned_by_requester:owned,controller:owned?'developer':'agent',shell:{state:'ready'},
     last_prepare_request_id:observes(path,'s1')?rid:'agent-rid'});
   if(path==='sessions/s1/prepare'){rid=params.request_id;throw Error('lost reply');}
   if(path==='sessions/s1/preparations/'+rid||path==='sessions/s2/preparations/agent-rid'){
     const first=path.startsWith('sessions/s1/');
     return {session_id:first?'s1':'s2',request_id:first?rid:'agent-rid',state:first?'partial':'succeeded',
       current:!first,profile_load:'loaded_this_session',
       tools:{mdbctl:{before:'unresolved',after:'command',startup:'verified',reason:'verified',next_action:action}}};
   }
 };
 load();await flush();await document.emit('rmg:select-session',{id:'s1'});
 $('prepare-mdbctl').checked=true;await $('prepare-mdbctl').fire('change');assert(!$('prepare-submit').disabled);
 await $('prepare-submit').click();assert(rid);assert.equal(storage.get('rmg.prepare.s1'),rid);
 assert($('prepare-submit').disabled);assert(!$('prepare-query').hidden);
 await $('prepare-submit').click(); // Even a programmatic double click cannot repeat the submission.
 owned=false;await document.emit('rmg:select-session',{id:'s2'});
 assert(textTree($('prepare-result')).includes('agent-rid'));assert(textTree($('prepare-result')).includes('可在本会话继续执行'));
 assert($('prepare-submit').disabled);assert($('prepare-query').hidden);
 await document.emit('rmg:select-session',{id:'s1'});
 assert(!$('prepare-query').hidden);await $('prepare-query').click();
 assert(!storage.has('rmg.prepare.s1'));assert($('prepare-query').hidden);
 const output=textTree($('prepare-result'));
 assert(output.includes('部分可用 · 历史回执'));assert(output.includes('mdbctl · 未解析 → 命令 · 启动已验证'));
 assert(!output.includes('可在本会话继续执行'));assert(output.includes(rid));assert(!output.includes('agent-rid'));
 assert.deepEqual(calls.filter(c=>c.method==='POST').map(c=>[c.path,c.params]),[
   ['sessions/s1/prepare',{request_id:rid,tools:['mdbctl']}],['sessions/s1/release',{abandon:true}]
 ]);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_timed_out_frame_only_resumes_explicitly_with_original_request_for_its_owner():
    run_node(r"""
(async()=>{
 let rid,canResume=false,owned=true,epoch=1;
 const session='sessions/timed';
 function receipt(){
   return {session_id:'timed',request_id:rid,state:'unknown',current:false,reason:'observation_timeout',control_changed_at:1,tools:{mdbctl:{}},
     ...(canResume?{resume_action:{method:'session.prepare',params:{id:'timed',request_id:rid,tools:['mdbctl']}}}:{})};
 }
 customApi=(path,method,params)=>{
   if(observes(path,'timed'))return observation({id:'timed',state:'open',control_state:'owned',control_changed_at:epoch,owned_by_requester:owned,
     controller:owned?'developer':'agent',shell:{state:rid?'busy':'ready'},last_prepare_request_id:rid});
   if(path===session+'/prepare'){rid=params.request_id;throw Error('lost reply');}
   if(path===session+'/preparations/'+rid)return receipt();
   if(path===session+'/prepare-resume')return {...receipt(),state:'succeeded',current:true};
 };
 load();await flush();await document.emit('rmg:select-session',{id:'timed'});
 $('prepare-mdbctl').checked=true;await $('prepare-mdbctl').fire('change');await $('prepare-submit').click();
 assert(rid);assert($('prepare-resume').hidden);await $('prepare-resume').click();
 await $('prepare-query').click();assert($('prepare-resume').hidden); // Unknown without an actionable manager receipt.
 canResume=true;await $('prepare-query').click();assert(!$('prepare-resume').hidden);
 assert(!textTree($('prepare-result')).includes('历史回执'));
 owned=false;await document.emit('rmg:select-session',{id:'timed'});
 assert($('prepare-resume').hidden);await $('prepare-resume').click();
 owned=true;epoch=2;await document.emit('rmg:select-session',{id:'timed'});assert($('prepare-resume').hidden);
 epoch=1;await document.emit('rmg:select-session',{id:'timed'});await $('prepare-query').click();
 $('prepare-mdbctl').checked=false;$('prepare-ipmitool').checked=true;await $('prepare-ipmitool').fire('change');
 assert(!$('prepare-resume').hidden);await $('prepare-resume').click();
 assert($('prepare-resume').hidden);assert($('prepare-query').hidden);
 assert.deepEqual(calls.filter(c=>c.method==='POST').map(c=>[c.path,c.params]),[
   [session+'/prepare',{request_id:rid,tools:['mdbctl']}],[session+'/prepare-resume',{request_id:rid}]]);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_prepare_displays_actual_before_and_after_evidence_including_missing_second_probe():
    run_node(r"""
(async()=>{
 load();await flush();
 const view=context.window.rmgEnvironment.preparationResult;
 view({session_id:'s',request_id:'r',state:'partial',current:true,profile_load:'loaded_this_session',tools:{
   mdbctl:{startup:'verified',next_action:{method:'session.exec'},before_probe:{resolution:'unresolved',startup:'not_checked',
     reason:'not_resolved'},after_probe:{resolution:'alias',startup:'verified'}},
   ipmitool:{startup:'failed',before_probe:{resolution:'command',startup:'failed',reason:'startup_failed'}}}});
 const output=textTree($('prepare-result'));
 assert(output.includes('首次检查：未解析 · 未检查启动 · 找不到工具'));
 assert(output.includes('加载后检查：别名 · 启动已验证'));
 assert(output.includes('首次检查：命令 · 启动失败 · 启动命令报告错误'));
 assert.equal(output.split('加载后检查').length,2);assert(output.includes('mdbctl · 可在本会话继续执行'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_navigation_starts_at_document_top_without_scrolling_the_focused_heading():
    run_node(r"""
(async()=>{
 context.window.location={href:'http://localhost/ui/'};
 load();await flush();scrollCalls.length=0;elementScrollCalls.length=0;
 assert.equal($('page-heading').textContent,'共享终端');
 assert.equal(document.activeElement,null,'Opening the console must leave initial keyboard focus alone');
 const navigation=context.window.rmgNavigation;
 assert.equal(navigation.view,'sessions');
 assert.equal(navigation.revision,1);
 for(const view of ['devices','sessions','operations','sessions','devices']){
   const count=scrollCalls.length;
   const before=navigation.revision;
   await document.emit('rmg:navigate',view);await flush();
   assert.equal(navigation.view,view);
   assert.equal(navigation.revision,before+1);
   assert.equal(scrollCalls.length,count+1,'A changed view must reset the document scroll');
   assert.deepEqual(scrollCalls.at(-1),{top:0,left:0,behavior:'instant'});
   assert.equal(document.activeElement,$('page-heading'));
   assert.equal($('page-heading').focusOptions.preventScroll,true);
 }
 assert.equal(elementScrollCalls.length,0,'Focusing the page heading must not hide part of the topbar');
 const count=scrollCalls.length, revision=navigation.revision;
 await document.emit('rmg:navigate','devices');await flush();
 assert.equal(scrollCalls.length,count,'Refreshing the current view must preserve its scroll');
 assert.equal(navigation.revision,revision,'Reselecting a page must preserve its pending page-level work');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_shell_mode_is_available_in_advanced_options_and_defaults_without_migrating_saved_choices():
    html = SCRIPT.with_name("index.html").read_text(encoding="utf-8")
    assert html.index('id="device-auth-advanced"') < html.index('id="device-shell"')
    assert '<option value="auto">自动识别 Linux Shell' in html
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();
 assert.equal($('device-shell').value,'posix');
 $('device-protocol').value='telnet';await $('device-protocol').fire('change');
 assert.equal($('device-shell').value,'auto');
 $('device-protocol').value='ssh';await $('device-protocol').fire('change');
 assert.equal($('device-shell').value,'posix');
 confirmValue=true;await $('close-device-editor').click();
 for(const shell of ['unknown','posix','auto']){
   configState.targets=[{name:'lab',config:{protocol:'telnet',host:'lab.test',shell},authentication:{state:'ready'}}];
   await document.emit('rmg:edit-target','lab');
   assert.equal($('device-shell').value,shell,'Editing must retain the saved environment');
   $('device-protocol').value='ssh';await $('device-protocol').fire('change');
   assert.equal($('device-shell').value,shell,'Protocol changes must not overwrite an explicit environment');
   await $('close-device-editor').click();
 }
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_pending_queue_reuses_device_diagnostics_and_keeps_original_evidence_collapsed():
    run_node(r"""
const known={name:'connection',state:'fail',message:'Connection could not be verified',advice:'Check the recorded failure stage and recovery actions before retrying.',diagnostic:{stage:'authentication',business_input:'not_sent'}};
const unknown={name:'new_device_probe',state:'fail',message:'Firmware X-17 refused probe',advice:'Review vendor trace',diagnostic:{stage:'vendor_probe',vendor_code:'X-17'}};
const targets=[{name:'known',host:'known.test',inspection:{state:'needs_attention',checks:[known]}},{name:'unknown',host:'unknown.test',inspection:{state:'needs_attention',checks:[unknown]}}];
const attention=targets.map(target=>{const check=target.inspection.checks[0];return {target:target.name,state:'needs_attention',message:check.message,advice:check.advice,evidence:check.diagnostic};});
attention.push({target:'known',task_id:'task-one',state:'needs_attention',message:known.message});
context.location={hash:'#token=fixture',pathname:'/ui/',search:''};
context.history={replaceState(){}};context.sessionStorage={setItem(){},getItem(){return 'fixture';}};
context.fetch=async path=>({ok:true,json:async()=>({ok:true,result:path.endsWith('/overview?scope=workspace')?{server:{version:'test'},targets,attention,tasks:[],sessions:[],operations:[]}:path.endsWith('/admin')?configState:{installation:{},history:[]}})});
function visibleText(node){return node.tagName==='dialog'&&!node.open?'':node.textContent+node.children.map(visibleText).join('');}
(async()=>{
 vm.runInNewContext(fs.readFileSync(require('node:path').join(require('node:path').dirname(APP_PATH),'help.js'),'utf8'),context);
 vm.runInNewContext(fs.readFileSync(APP_PATH,'utf8'),context);await flush();
 assert(visibleText($('attention')).includes(known.message));
 load();await flush();
 assert(visibleText($('attention').children[0]).includes('设备未接受登录认证'));
 assert(!visibleText($('attention').children[0]).includes(known.message));
 assert(!visibleText($('attention').children[0]).includes(known.advice));
 assert(textTree($('attention').children[0]).includes(known.message));
 assert(visibleText($('attention').children[1]).includes(unknown.message));
 assert(textTree($('attention').children[1]).includes('X-17'));
 assert(visibleText($('attention').children[2]).includes(known.message));
 assert(findText($('attention').children[0],'button','查看设备'));
 assert(!findText($('attention').children[0],'button','复制排查请求'));
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("APP_PATH", json.dumps(str(SCRIPT.with_name("app.js")))))


def test_password_is_written_once_only_on_submit_without_popup_or_connection():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();$('device-password').value='PRIVATE_PASSWORD';
 assert.equal(calls.filter(c=>c.path==='admin/target.save').length,0);
 await submit();
 assert(!$('change-dialog').open);
 assert.equal($('device-password').value,'');
 assert(!textTree($('change-summary')).includes('PRIVATE_PASSWORD'));
 assert(!textTree($('change-preview')).includes('PRIVATE_PASSWORD'));
 assert.equal(calls.filter(c=>c.path.endsWith('/connection-test')).length,0);
 const actions=calls.filter(c=>c.method==='POST');
 assert.deepEqual(actions.map(c=>c.path),['admin/target.save','admin/target.save']);
 assert.equal(actions[0].params.dry_run,true);assert.equal(actions[1].params.dry_run,false);
 assert.equal(configState.targets[0].name,'lab');assert.equal($('device-editor-panel').hidden,true);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_new_device_rechecks_only_an_unrelated_preview_conflict_and_never_retries_a_write():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();$('device-password').value='local';
 let problem='different';
 customApi=(path,method,params)=>{
   if(path!=='admin/target.save')return;
   if(problem==='write' ? params.dry_run : problem==='different' && params.expected_revision==='rev-b')return;
   configState.revision='rev-b';
   if(problem==='name') configState.targets=[{name:'another',config:{protocol:'ssh',host:'another.test'}}];
   throw Object.assign(Error('stale'),{code:'config_conflict'});
 };
 const saves=()=>calls.filter(c=>c.path==='admin/target.save').map(c=>[c.params.dry_run,c.params.expected_revision]);
 await submit();
 assert.deepEqual(saves(),[[true,'rev-1'],[true,'rev-b'],[false,'rev-b']]);
 assert(!$('change-dialog').open);
 calls.length=0;await newDevice();$('device-name').value='another';$('device-password').value='local';
 problem='write';await submit();
 assert.equal(saves().filter(([dry])=>!dry).length,1);assert(!$('device-editor-panel').hidden);
 calls.length=0;problem='name';await submit();
 assert.equal(saves().length,1);assert(saves()[0][0]);assert(!$('device-editor-panel').hidden);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_pasted_endpoint_uses_embedded_port_without_erasing_password_on_conflict():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();
 $('device-host').value='[2001:db8::10]:2200';$('device-port').value='2222';
 $('device-password').value='NEW_SECRET';await submit();
 assert($('device-error').textContent.includes('不同端口'));
 assert.equal(document.activeElement,$('device-port'));
 assert.equal($('device-password').value,'NEW_SECRET');
 assert(!calls.some(x=>x.path==='admin/target.save'));
 $('device-port').value='';await submit();
 const preview=calls.find(x=>x.path==='admin/target.save');
 assert.equal(preview.params.config.host,'2001:db8::10');
 assert.equal(preview.params.config.port,2200);
 assert.equal(preview.params.dry_run,true);assert.equal($('device-password').value,'');
 assert(!textTree($('change-summary')).includes('NEW_SECRET'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_a_late_device_preview_cannot_erase_a_revised_draft():
    run_node(r"""
(async()=>{
 let resolvePreview;
 customApi=(path,method,params)=>path==='admin/target.save'?
   new Promise(resolve=>{resolvePreview=()=>resolve({revision:'rev-1',config:params.config});}):undefined;
 load();await flush();await newDevice();$('device-password').value='ORIGINAL_SECRET';
 const pending=submit();await flush();assert.equal($('device-save').textContent,'正在检查配置…');
 assert($('device-save').disabled);
 $('device-host').value='updated.test';await $('device-host').fire('input');
 $('device-password').value='REVISED_SECRET';await $('device-password').fire('input');
 resolvePreview();await pending;
 assert.notEqual($('change-dialog').open,true);
 assert.equal($('device-password').value,'REVISED_SECRET');
 assert.equal($('device-host').value,'updated.test');
 assert.equal($('device-save').disabled,false);
 assert.equal(calls.filter(x=>x.path==='admin/target.save'&&!x.params.dry_run).length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_expired_password_is_required_and_reentry_preserves_advanced_telnet_route():
    run_node(r"""
(async()=>{
 const old='memory:1234567890abcdef1234:legacy';const independent='memory:1234567890abcdef1234:jump';
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'127.0.0.1',username:'tester',password_ref:old,
   login_steps:[{expect:'custom password:',send_ref:old},{expect:'next hop:',send_ref:independent}]},
   authentication:{state:'missing',references:[{reference:old,available:false}]}}];
 load();await flush();await document.emit('rmg:edit-target','lab');
 assert.equal($('device-auth').value,'password');assert.equal($('telnet-login-mode').value,'advanced');
 assert.equal($('device-password-status').hidden,false);assert($('device-password-status').textContent.includes('已失效'));
 await submit();assert($('device-error').textContent.includes('已失效'));
 assert.equal(calls.filter(c=>c.path==='admin/target.save').length,0);
 $('device-password').value='REPLACED_SECRET';await submit();
 const request=calls.find(c=>c.path==='admin/target.save').params;
 assert.equal(request.config.login_steps[0].expect,'custom password:');
 assert.equal(request.config.login_steps[0].send_ref,'__device_password__');
 assert.equal(request.config.login_steps[1].send_ref,independent);
 assert.equal(request.password,'REPLACED_SECRET');assert.equal($('device-password').value,'');
 await $('change-apply').click();
 assert.equal(configState.targets[0].config.login_steps[0].send_ref,configState.targets[0].config.password_ref);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_advanced_telnet_environment_password_and_flow_are_rebound_only_when_matching():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'127.0.0.1',password_env:'OLD_PASSWORD',
  login_flow:{start:'password',steps:[{id:'password',expect:'Password:',send_env:'OLD_PASSWORD',next:'ready'},{id:'ready',expect:'ready>',finish:true}]}},
  authentication:{state:'ready',references:[{reference:'OLD_PASSWORD',available:true}]}}];
 load();await flush();await document.emit('rmg:edit-target','lab');
 $('device-auth').value='password';await $('device-auth').fire('change');$('device-password').value='NEW';await submit();
 const request=calls.find(c=>c.path==='admin/target.save').params;
 assert.equal(request.config.password_env,undefined);
 assert.equal(request.config.login_flow.steps[0].send_env,undefined);
 assert.equal(request.config.login_flow.steps[0].send_ref,'__device_password__');
 assert.equal(request.config.login_flow.steps[1].finish,true);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_terminal_navigation_waits_for_inflight_admin_refresh_before_selecting_device():
    run_node(r"""
(async()=>{
 const device=name=>({name,config:{protocol:'ssh',host:name+'.test'},authentication:{state:'ready'},
   target_generation:name+'-generation',target_config_fingerprint:name+'-config'});
 configState.targets=[device('first')];load();await flush();
 let resolve;customApi=path=>path==='admin'?new Promise(r=>{resolve=r;}):undefined;
 const refresh=$('refresh-workspace').click();await flush();
 const prepare=document.emit('rmg:terminal-target','second');await flush();
 resolve({...configState,targets:[device('first'),device('second')]});await refresh;await prepare;await flush();
 assert.equal($('session-target').value,'second');
 assert(!calls.some(c=>c.path==='sessions/open'));
 assert.equal(calls.filter(c=>c.path==='admin').length,2);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_device_shortcut_exposes_refusal_and_recovers_lost_response_without_resubmitting():
    run_node(r"""
(async()=>{
 const target={name:'lab',config:{protocol:'ssh',host:'lab.test'},target_generation:'gen',target_config_fingerprint:'fp'};
 configState.targets=[target];
 configState.vault={state:'ready',configured:true,automatic_unlock:true};
 let opens=0,lookup,passwordRequest;
 customApi=(path,method,params)=>{
   if(path==='admin/target.password.set'){
     assert.equal(params.endpoint,'login');assert.equal(params.expected_generation,'gen');
     assert.equal(params.expected_fingerprint,'fp');passwordRequest=params.request_id;
     throw Object.assign(Error("response lost"),{code:"manager_unreachable"});
   }
   if(path==='admin/target.password.status'){
     assert.equal(params.request_id,passwordRequest);assert(!params.password);
     return {name:'lab',state:'succeeded',request_id:passwordRequest,revision:'rev-1',reviewed_revision:'rev-1',endpoint:'login'};
   }
   if(path==='sessions/open'){
     assert.notEqual($('session-opening').open,true);
     if(++opens===1)throw Object.assign(Error('refused'),{code:'authentication_failed',details:{open_outcome:'not_started'}});
     lookup='sessions/open/requests/'+params.request_id;
     throw Error('response lost');
   }
   if(path===lookup){assert.equal(method,'GET');return {id:'recovered'};}
   if(observes(path,'recovered'))return observation({id:'recovered',target:'lab',state:'open'});
 };
 load();await flush();
 await document.emit('rmg:terminal-target',target);await flush();
 assert.notEqual($('session-opening').open,true);
 assert.equal($('device-password-dialog').open,true);
 assert.equal($('session-open-retry').hidden,true);assert.equal(opens,1);
 $('device-password-new').value='SYNTHETIC';
 await $('device-password-form').fire('submit');await flush();
 assert.equal($('device-password-new').value,'');
 assert.equal(calls.filter(c=>c.path==='admin/target.password.set').length,1);
 assert.equal(calls.filter(c=>c.path==='admin/target.password.status').length,1);
 assert.notEqual($('session-opening').open,true);
 assert.equal($('session-open-retry').hidden,true);
 assert.equal($('session-connect-progress').hidden,true);
 assert.equal($('session-title').textContent,'lab');
 assert.equal(opens,2);
 assert.equal(calls.filter(call=>call.path===lookup).length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_device_shortcut_opens_once_reuses_the_bound_session_and_preserves_drafts():
    run_node(r"""
(async()=>{
 const device=name=>({name,config:{protocol:'ssh',host:name+'.test'},target_generation:name+'-g',target_config_fingerprint:name+'-f'});
 const alpha=device('alpha'), beta=device('beta');
 configState.targets=[alpha,beta];
 let record, delayReuse=false, completeReuse;
 let focusCount=0;
 context.window.rmgDirectTerminal=()=>({focus(){focusCount++;},pending(){return false;},reset(){},render(){},scheduleFit(){},write(){},discardUnsent(){}});
 customApi=(path,method,params)=>{
  if(path.startsWith('sessions?'))return {active:record?[record]:[],history:[],matched_active:record?1:0,matched_history:0,offset:0};
  if(path==='sessions/open'){
   const {target}=params;
   record={id:'opened-by-shortcut',state:'open',target,target_generation:target+'-g',target_config_fingerprint:target+'-f'};
   assert.notEqual($('session-opening').open,true);
   assert.equal($('session-connect-progress').hidden,false);
   assert.equal($('session-open-picker').disabled,true);
   assert.equal(params.expected_target_generation,record.target_generation);
   assert.equal(params.expected_target_config_fingerprint,record.target_config_fingerprint);
   assert.equal(params.command,undefined);assert.equal(params.profile,undefined);
   assert(params.request_id);
   return record;
  }
  if(observes(path,'opened-by-shortcut')){
   if(delayReuse)return new Promise(resolve=>{completeReuse=()=>resolve(observation(record));});
   return observation(record);
  }
 };
 const opens=()=>calls.filter(call=>call.path==='sessions/open');
 load();await flush();await document.emit('rmg:navigate','sessions');await flush();
 assert.equal(opens().length,0,'Entering the terminal page must not connect');
 await document.emit('rmg:terminal-target',alpha);await flush();
 assert.equal(opens().length,1);assert.equal(opens()[0].params.target,'alpha');
 assert.equal($('session-connect-progress').hidden,true);
 assert.equal($('session-open-picker').disabled,false);
 await document.emit('rmg:terminal-target',alpha);await flush();
 assert.equal(opens().length,1,'A verified existing session must be reused');
 const previousFocus=focusCount;
 delayReuse=true;
 const reusing=document.emit('rmg:terminal-target',alpha);await flush();
 assert.equal(typeof completeReuse,'function');
 $('session-search').focus();completeReuse();await reusing;delayReuse=false;
 assert.equal(document.activeElement,$('session-search'),'A late session receipt must preserve newer focus');
 assert.equal(focusCount,previousFocus);
 $('session-command').value='unfinished command';
 await document.emit('rmg:terminal-target',beta);await flush();
 assert.equal(opens().length,1);assert.equal($('session-target').value,'alpha');
 assert.equal($('session-opening').open,true);
 assert.equal($('session-command').value,'unfinished command');
 await findText($('session-open-error'),'button','放弃草稿并打开 beta').click();
 assert.equal(opens().length,1);assert.equal($('session-command').value,'unfinished command');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_late_connection_result_never_relabels_a_different_device_and_telnet_has_no_ssh_fingerprint_action():
    run_node(r"""
(async()=>{
 configState.targets=['first','second'].map(name=>({name,config:{protocol:'telnet',host:name+'.test'},authentication:{state:'ready'}}));
 load();await flush();let firstResolve,secondResolve;
 customApi=path=>path==='targets/first/connection-test'?new Promise(r=>{firstResolve=r;}):path==='targets/second/connection-test'?new Promise((_,reject)=>{secondResolve=reject;}):undefined;
 const cards=$('device-list').children;
 await openDevice(cards[0]);const first=findText(devicePane(),'button','测试连接').click();await flush();
 await openDevice(cards[1]);const second=findText(devicePane(),'button','测试连接').click();await flush();
 firstResolve({connected:true});await first;
 assert(!textTree($('device-action-result')).includes('测试连接 · first'));
 secondResolve(Object.assign(new Error('Connection could not be verified'),{code:'connection_failed',details:{diagnostic:{stage:'tcp'}}}));await second;
 const text=textTree($('device-action-result'));
 assert(text.includes('测试连接 · second'));assert(text.includes('网络连接未建立'));
 assert(!findText($('device-action-result'),'button','核对 SSH 指纹'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_hidden_or_locked_password_fields_are_cleared_and_accessible_toggle_tracks_state():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();$('device-password').value='PRIVATE';
 await $('device-password-toggle').click();assert.equal($('device-password').type,'text');
 assert.equal($('device-password-toggle').getAttribute('aria-label'),'隐藏密码');
 $('device-auth').value='key';await $('device-auth').fire('change');assert.equal($('device-password').value,'');
 $('device-password').value='PRIVATE';await document.emit('rmg:console-lock');assert.equal($('device-password').value,'');
 assert.equal($('device-editor-panel').hidden,true);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_login_returns_while_full_inspection_is_running_and_polling_resumes_without_restart():
    run_node(r"""
(async()=>{
 const item={name:'lab',config:{protocol:'ssh',host:'lab.test'},target_generation:'g',target_config_fingerprint:'f'};
 configState.targets=[item];
 const stored=new Map();
 context.sessionStorage={getItem:k=>stored.get(k),setItem:(k,v)=>stored.set(k,v)};
 let tick, rid, finish;
 context.setInterval=(fn,ms)=>{if(ms===700)tick=fn;};
 const snap=state=>({target:'lab',request_id:rid,id:'inspect-1',binding_current:true,target_generation:'g',
  target_config_fingerprint:'f',state,elapsed_ms:1300,stages:[{name:'connection',state:'pass',elapsed_ms:44},
  {name:'environment',state:state==='running'?'running':'warning',elapsed_ms:1100},{name:'sftp',state:'not_checked',elapsed_ms:null}],
  result:state==='succeeded'?{state:'needs_attention',checks:[]}:null});
 customApi=(path,method,params)=>{
  if(path==='targets/lab/inspections'){rid=params.request_id;return snap('running');}
  if(path==='inspections/inspect-1')return new Promise(resolve=>{finish=resolve;});
 };
 load();await flush();await document.emit('rmg:navigate','devices');await flush();
 await openDevice();await deviceCommand('完整诊断');
 assert(rid);assert(stored.get('rmg.inspection.lab').includes(rid));
 const card=()=>devicePane();
 assert(textTree(card()).includes('终端登录 · 通过 · 44 ms'));
 assert(textTree(card()).includes('Shell 与目标环境 · 检查中 · 1.1 s'));
 await findText(card(),'button','测试连接').click();
 assert(textTree(card()).includes('连接成功'));assert.equal($('device-feedback').textContent,'');
 for(const post of calls.filter(c=>c.method==='POST'&&c.path.startsWith('targets/lab/'))){
  assert.equal(post.params.expected_target_generation,'g');assert.equal(post.params.expected_target_config_fingerprint,'f');
 }
 assert(textTree(card()).includes('上次登录测试'));assert(textTree(card()).includes('Shell 与目标环境 · 检查中'));
 tick();tick();await flush();assert.equal(calls.filter(c=>c.path==='inspections/inspect-1').length,1);
 await document.emit('rmg:navigate','tasks');await flush();
 finish(snap('running'));await flush();tick();await flush();
 assert.equal(calls.filter(c=>c.path==='inspections/inspect-1').length,1);
 await document.emit('rmg:navigate','devices');await flush();finish(snap('succeeded'));await flush();
 assert(textTree(card()).includes('已完成，有项目需要处理 · 1.3 s'));
 assert(textTree(card()).includes('SFTP 文件通道 · 未检查'));
 tick();await flush();assert.equal(calls.filter(c=>c.path==='inspections/inspect-1').length,2);
 assert.equal(calls.filter(c=>c.path.endsWith('/inspections')&&c.method==='POST').length,1);
 assert.equal(calls.filter(c=>c.path.endsWith('/connection-test')).length,1);
 assert(!calls.some(c=>c.path.endsWith('/check')));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_unconfirmed_inspection_recovers_by_read_before_same_request_retry_and_rejects_stale_receipts():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'lab.test'},target_generation:'g',target_config_fingerprint:'f'}];
 const attempts=[];let reads=0,tick;
 context.setInterval=(fn,ms)=>{if(ms===700)tick=fn;};
 customApi=(path,method,params)=>{
  if(path==='targets/lab/inspections'){
   attempts.push(params.request_id);
   if(attempts.length===1)throw Error('disconnected');
   return {id:'inspect-old',state:'succeeded',target:'lab',request_id:params.request_id,target_generation:'old',
    target_config_fingerprint:'f',binding_current:false,result:{state:'ready',checks:[{message:'OLD REPORT'}]}};
  }
  if(path.startsWith('targets/lab/inspections/requests/')){
   reads++;assert(path.endsWith('/'+attempts[0]));throw Object.assign(Error('unknown'),{code:'not_found'});
  }
 };
 load();await flush();await document.emit('rmg:navigate','devices');await flush();
 const list=devicePane();await openDevice();await deviceCommand('完整诊断');tick();await flush();
 assert.equal(reads,0);await findText(list,'button','查询原诊断').click();
 assert.equal(reads,1);assert.equal(attempts.length,1);
 await findText(list,'button','以原请求重试').click();assert.equal(attempts.length,2);assert.equal(attempts[0],attempts[1]);
 assert(textTree(list).includes('设备配置已变更'));assert(!textTree(list).includes('OLD REPORT'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_browser_reload_only_reads_saved_inspection_and_login_host_key_failure_keeps_its_action():
    run_node(r"""
(async()=>{
 const target={name:'lab',config:{protocol:'ssh',host:'lab.test'},target_generation:'g',target_config_fingerprint:'f'};
 configState.targets=[target];
 context.sessionStorage={getItem:()=>JSON.stringify({binding:JSON.stringify(['g','f']),rid:'previous'}),setItem(){}};
 customApi=path=>{
  if(path==='targets/lab/inspections/requests/previous')return {id:'inspect-prev',target:'lab',request_id:'previous',
   state:'unknown',elapsed_ms:152,stages:[{name:'connection',state:'unknown',elapsed_ms:null}]};
  if(path==='targets/lab/connection-test')throw Object.assign(Error('Key unknown'),{code:'host_key_untrusted',
   details:{diagnostic:{stage:'host_key',route:'jump'}}});
 };
 load();await flush();await document.emit('rmg:navigate','devices');await flush();
 await openDevice();assert(textTree(devicePane()).includes('终端登录 · 结果待确认'));
 await findText(devicePane(),'button','测试连接').click();
 assert(findText($('device-action-result'),'button','核对 SSH 指纹'));
 assert(textTree($('device-action-result')).includes('服务器身份尚未验证'));
 assert(!calls.some(c=>c.path.endsWith('/inspections')&&c.method==='POST'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_fresh_host_key_failure_offers_fingerprint_recovery_on_unreachable_device_row():
    run_node(r"""
(async()=>{
 const target={name:'lab',config:{protocol:'ssh',host:'lab.test'},target_generation:'g',target_config_fingerprint:'f'};
 configState.targets=[target];
 const cached={...target,monitor:{summary:{state:'unreachable',state_label:'连接不可达',primary_action:'test',
   last_confirmed_at:Date.now()/1000-90,needs_attention:true}}};
 const publish=()=>document.emit('rmg:overview',{targets:[cached],sessions:[]});
 customApi=path=>{
   if(path==='targets/lab/connection-test')throw Object.assign(Error('Key changed'),{code:'host_key_untrusted',
     details:{diagnostic:{stage:'host_key',route:'target'}}});
 };
 load();await flush();await document.emit('rmg:navigate','devices');await publish();
 const row=()=>devicePane();
 await findText(row(),'button','测试连接').click();
 assert(findText(row(),'button','核对 SSH 指纹'),'The current SSH host key error needs an action directly on its device row');
 await publish();
 const recovery=findText(row(),'button','核对 SSH 指纹');
 assert(recovery&&!recovery.hidden,'The older monitor error must not displace the current login result');
 const now=Date.now()/1000;
 cached.monitor.summary.channels={terminal:{observed_at:now-100},file:{last_confirmed_at:now+1}};
 await publish();assert(!recovery.hidden,'File access is not evidence of a working terminal');
 cached.monitor.summary.channels.terminal.last_confirmed_at=now+2;
 Object.assign(cached.monitor.summary,{state:'online',state_label:'可连接',primary_action:'terminal'});
 await publish();
 assert(recovery.hidden,'An older failed manual test hid the new terminal connection');
 assert(findText(row(),'button','打开终端').classList.contains('device-primary'));
 assert(findElement(row(),item=>item.classList.contains('device-login-result')).hidden);
 assert.equal(calls.filter(call=>call.path==='targets/lab/connection-test').length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_timeout_during_ssh_host_key_exchange_offers_retry_without_fingerprint_repair():
    run_node(r"""
(async()=>{
 const target={name:'lab',config:{protocol:'ssh',host:'lab.test'},target_generation:'g',target_config_fingerprint:'f'};
 configState.targets=[target];
 customApi=path=>{
   if(path==='targets/lab/connection-test')throw Object.assign(Error('SSH connection timed out'),{code:'timeout',
     details:{diagnostic:{stage:'host_key',route:'target'}}});
 };
 load();await flush();await document.emit('rmg:navigate','devices');
 const row=()=>devicePane();
 await findText(row(),'button','测试连接').click();
 assert(!findText($('device-action-result'),'button','核对 SSH 指纹'),'A timeout does not indicate a changed key');
 assert(!findText(row(),'button','核对 SSH 指纹'));
 const retry=findText(row(),'button','重新测试连接');assert(retry,'The timed-out connection remains retryable');
 await retry.click();
 assert.equal(calls.filter(call=>call.path==='targets/lab/connection-test').length,2);
 assert(!calls.some(call=>call.path.startsWith('admin/hostkey.')));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


@pytest.mark.parametrize("connection_replaced", [False, True])
def test_ssh_fingerprint_replacement_compares_keys_and_retests_only_the_saved_terminal(connection_replaced):
    run_node("const connectionReplaced=" + json.dumps(connection_replaced) + ";\n" + r"""
(async()=>{
 const target={name:'lab',config:{protocol:'ssh',host:'lab.test',jump:{host:'jump.test'}},
   target_generation:'generation-1',target_config_fingerprint:'config-before-trust'};
 configState.targets=[target];
 const oldKey='SHA256:OldTrustedHost',newKey='SHA256:NewVerifiedHost';
 let checks=0,finishTrust;
 customApi=(path,method,params)=>{
   if(path==='targets/lab/connection-test'){
     assert.equal(params.expected_target_generation,target.target_generation);
     if(++checks===1){
       assert.equal(params.expected_target_config_fingerprint,'config-before-trust');
       throw Object.assign(Error('SSH host key changed'),{code:'host_key_untrusted',details:{diagnostic:{stage:'host_key',route:'jump'}}});
     }
     assert.equal(params.expected_target_config_fingerprint,'config-after-trust');
     return {connected:true};
   }
   if(path==='admin/hostkey.probe'){
     assert.deepEqual(structuredClone(params),{name:'lab',route:'jump',
       expected_target_generation:target.target_generation,expected_target_config_fingerprint:target.target_config_fingerprint});
     return {probe_id:'jump-probe',name:'lab',route:'jump',host:'jump.test',port:22,algorithm:'ssh-ed25519',
       fingerprint:newKey,previous_fingerprints:[oldKey],revision:'rev-1',expires_at:Date.now()/1000+300,
       target_generation:target.target_generation,target_config_fingerprint:target.target_config_fingerprint};
   }
   if(path==='admin/hostkey.trust'){
     assert.equal(params.probe_id,'jump-probe');assert.equal(params.fingerprint,newKey);
     assert.equal(params.expected_revision,'rev-1');assert.equal(params.confirmed,true);assert.equal(params.replace,true);
     const result={revision:'rev-1',dry_run:true,replaces_existing_key:true,name:'lab',fingerprint:newKey,diff:[]};
     if(params.dry_run)return result;
     return new Promise(resolve=>{finishTrust=()=>{
       const saved={...target,target_config_fingerprint:'config-after-trust'};
       configState=connectionReplaced ? {...configState,revision:'rev-3',targets:[{...saved,
         target_generation:'generation-2',target_config_fingerprint:'same-name-replacement'}]} :
         {...configState,revision:'rev-2',targets:[saved]};
       resolve({...result,revision:'rev-2',dry_run:false,trusted:true,target_generation:target.target_generation,
         target_config_fingerprint:'config-after-trust'});
     };});
   }
 };
 load();await flush();await document.emit('rmg:navigate','devices');
 const row=()=>devicePane();
 await findText(row(),'button','测试连接').click();
 await findText($('device-action-result'),'button','核对 SSH 指纹').click();await flush();
 const evidence=$('device-action-result'),text=textTree(evidence);
 for(const expected of ['原已信任指纹',oldKey,'本次读取指纹',newKey,'jump.test'])assert(text.includes(expected),expected);
 const input=findElement(evidence,node=>node.tagName==='input'&&node.type!=='checkbox');
 const replace=findElement(evidence,node=>node.tagName==='input'&&node.type==='checkbox');
 const preview=findText(evidence,'button','替换指纹并继续');
 assert(input&&replace&&preview);assert.equal(input.value,'');assert(!replace.checked);
 input.value=oldKey;await input.fire('input');
 if(!preview.disabled)await preview.click();
 assert(!calls.some(call=>call.path==='admin/hostkey.trust'),'The old fingerprint must not be accepted');
 input.value=newKey;await input.fire('input');
 if(!preview.disabled)await preview.click();
 assert(!calls.some(call=>call.path==='admin/hostkey.trust'),'Changing a trusted fingerprint requires explicit replacement consent');
 replace.checked=true;await replace.fire('change');
 const applying=preview.click();await flush();assert(finishTrust);
 assert(!$('change-dialog').open);
 await preview.click();assert.equal(checks,1);
 assert.equal(calls.filter(call=>call.path==='admin/hostkey.trust'&&!call.params.dry_run).length,1);
 finishTrust();await applying;await flush();
 if(connectionReplaced){
   assert.equal(checks,1,'A new device under the same alias must never receive the automatic retest');
   assert(!textTree(row()).includes('连接成功'));
   return;
 }
 assert.equal(checks,2,'Only one fresh terminal check follows the committed trust update');
 assert(textTree(row()).includes('连接成功'),'The row should report success before a monitor refresh');
 assert(!findText(row(),'button','核对 SSH 指纹'));
 assert(findText(row(),'button','打开终端'),'Open the terminal from the same device before a monitor refresh');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_probe_for_a_same_name_replacement_never_offers_host_key_trust():
    run_node(r"""
(async()=>{
 const target={name:'lab',config:{protocol:'ssh',host:'old.test'},target_generation:'original',target_config_fingerprint:'old-config'};
 configState.targets=[target];
 customApi=(path,method,params)=>{
   if(path==='targets/lab/connection-test')throw Object.assign(Error('Key changed'),{code:'host_key_untrusted',
     details:{diagnostic:{stage:'host_key',route:'target'}}});
   if(path==='admin/hostkey.probe'){
     assert.deepEqual(structuredClone(params),{name:'lab',route:'target',expected_target_generation:'original',
       expected_target_config_fingerprint:'old-config'});
     return {probe_id:'replacement-probe',name:'lab',route:'target',host:'replacement.test',port:22,algorithm:'ssh-ed25519',
       fingerprint:'SHA256:Replacement',previous_fingerprints:[],revision:'rev-2',expires_at:Date.now()/1000+300,
       target_generation:'replacement',target_config_fingerprint:'replacement-config'};
   }
 };
 load();await flush();await document.emit('rmg:navigate','devices');
 const row=()=>devicePane();
 await findText(row(),'button','测试连接').click();
 await findText(row(),'button','核对 SSH 指纹').click();await flush();
 assert.equal(calls.filter(call=>call.path==='admin/hostkey.probe').length,1);
 assert(!findText($('device-action-result'),'button','预览保存主机身份'));
 assert(!textTree($('device-action-result')).includes('SHA256:Replacement'));
 assert(!calls.some(call=>call.path==='admin/hostkey.trust'));
 assert((textTree($('device-action-result'))+notices.join('')).includes('连接配置已变化'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_direct_telnet_connection_and_inspection_from_replaced_overview_card():
    run_node(r"""
(async()=>{
 const old={name:'lab',target_generation:'old',target_config_fingerprint:'f1'};
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'new.test'},target_generation:'new',target_config_fingerprint:'f2'}];
 load();await flush();await document.emit('rmg:test-target',old);await flush();
 await document.emit('rmg:inspect-target',old);await flush();
 assert($('device-feedback').textContent.includes('配置已变更'));
 assert(!calls.some(c=>c.path.endsWith('/connection-test')||c.path.endsWith('/inspections')));
 await findText(devicePane(),'button','测试连接').click();
 assert(textTree($('device-action-result')).includes('Telnet 连接已建立。'));
 assert(!textTree($('device-action-result')).includes('终端登录成功。'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_save_checks_the_committed_binding_across_list_refresh():
    run_node(r"""
(async()=>{
 customApi=(path,method,params)=>{
  if(path!=='admin/target.save'||params.dry_run)return;
  configState.targets=[{name:'lab',config:{protocol:'ssh',host:'replacement.test'},target_generation:'new',target_config_fingerprint:'f2'}];
  return {name:'lab',dry_run:false,revision:'rev-2',target_generation:'old',target_config_fingerprint:'f1'};
 };
 load();await flush();await newDevice();$('device-password').value='fixture';await submit();assert(!$('change-dialog').open);
 assert($('device-feedback').textContent.includes('配置已变更'));
 assert(!calls.some(c=>c.path.endsWith('/connection-test')));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_late_preview_response_after_lock_cannot_reopen_password_confirmation():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();$('device-password').value='PRIVATE';
 let resolve;customApi=path=>path==='admin/target.save'?new Promise(r=>{resolve=r;}):undefined;
 const submission=submit();await flush();await document.emit('rmg:console-lock');
 resolve({revision:'rev-1',config:{protocol:'ssh',host:'127.0.0.1'},diff:[]});await submission;
 assert.notEqual($('change-dialog').open,true);assert.equal($('device-password').value,'');
 await $('change-apply').click();assert.equal(calls.filter(c=>c.path==='admin/target.save'&&!c.params.dry_run).length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_unsaved_device_cannot_be_discarded_by_close_or_replaced_without_confirmation():
    run_node(r"""
(async()=>{load();await flush();await newDevice();await $('close-device-editor').click();assert.equal($('device-editor-panel').hidden,false);assert.equal($('device-name').value,'lab');await $('add-device').click();assert.equal($('device-name').value,'lab');confirmValue=true;await $('close-device-editor').click();assert.equal($('device-editor-panel').hidden,true);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_refresh_preserves_unsaved_settings_and_empty_key_is_rejected_before_preview():
    run_node(r"""
(async()=>{load();await flush();$('settings-log-limit').value='12';await $('refresh-workspace').click();assert.equal($('settings-log-limit').value,'12');await newDevice();$('device-auth').value='key';await submit();assert.equal(calls.filter(c=>c.path==='admin/target.save').length,0);assert($('device-error').textContent.includes('私钥文件路径'));assert.equal(document.activeElement,$('device-keys'));})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_navigation_restores_url_and_keeps_an_unsaved_device_draft():
    run_node(r"""
(async()=>{const location={href:'http://localhost/ui/?view=devices'};context.window.location=location;context.window.history={pushState:(s,t,url)=>{location.href=String(url);},replaceState:(s,t,url)=>{location.href=String(url);}};let prompts=0;dashboard.confirm=async()=>{prompts++;return false;};load();await flush();assert.equal($('page-heading').textContent,'设备');await newDevice();await document.emit('rmg:navigate','tasks');assert.equal(new URL(location.href).searchParams.get('view'),'tasks');assert.equal(prompts,0);location.href='http://localhost/ui/?view=devices';for(const callback of windowEvents.popstate)callback();await flush();assert.equal($('page-heading').textContent,'设备');assert.equal($('device-name').value,'lab');})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_selecting_linked_terminal_drops_late_previous_session_and_polls_new_one():
    run_node(r"""
(async()=>{
 load();await flush();let resolve;
 customApi=path=>{
   if(observes(path,'old'))return new Promise(r=>resolve=r);
   if(observes(path,'new'))return observation({id:'new',target:'linked-device',state:'open'},{data:'NEW_SESSION_OUTPUT',next_offset:18});
 };
 const first=document.emit('rmg:select-session',{id:'old'});await flush();
 await document.emit('rmg:select-session',{id:'new'});
 assert.equal(calls.find(c=>observes(c.path,'old')).signal.aborted,true);
 assert.equal($('session-title').textContent,'linked-device');
 resolve(observation({id:'old',target:'old-device',state:'disconnected'},{data:'STALE'}));await first;await flush();
 assert.equal($('session-output').textContent,'NEW_SESSION_OUTPUT');
 assert.equal($('session-state').value,'open');
 assert.equal($('session-list').children[0].dataset.sessionId,'new');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_linked_terminal_aligns_history_and_keeps_an_older_session_visible():
    run_node(r"""
const done={id:'older-workflow',target:'lab-qa',state:'disconnected',protocol:'telnet'};
const newer={id:'newer-history',target:'other-device',state:'disconnected'};
const storage=new Map([['rmg.terminal.receipts',JSON.stringify({offset:50})]]);
context.sessionStorage={getItem:key=>storage.get(key),setItem:(key,value)=>storage.set(key,value),removeItem:key=>storage.delete(key)};
customApi=path=>{
 if(observes(path,done.id))return observation(done,{data:'workflow verified',next_offset:17});
 if(path.startsWith('sessions?')){
   const query=new URLSearchParams(path.split('?')[1]);
   const match=!query.get('query');
   return {active:[],history:match?[newer]:[],matched_active:0,matched_history:match?101:0,
     offset:Number(query.get('offset')),limit:25,next_offset:match?25:null};
 }
};
(async()=>{
 $('session-state').value='open';$('session-search').value='old-filter';
 load();await flush();await document.emit('rmg:select-session',{id:done.id});await flush();
 assert.equal($('session-state').value,'disconnected');
 assert.equal($('session-search').value,'');
 assert(calls.some(call=>call.path==='sessions?query=&offset=0&limit=25'));
 assert.deepEqual($('session-list').children.map(row=>row.dataset.sessionId),[done.id,newer.id]);
 assert.equal($('session-list').children[0].getAttribute('aria-pressed'),'true');
 assert.equal($('session-count').textContent,'101 条历史');
 assert.equal($('session-output').textContent,'workflow verified');
 $('session-search').value='other';await $('session-search').fire('input');await flush();
 assert(!$('session-list').children.some(row=>row.dataset.sessionId===done.id));
 assert.equal($('session-title').textContent,'lab-qa');
 assert(!calls.some(call=>call.method==='POST'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_linked_live_terminal_aligns_current_without_overwriting_new_filters():
    run_node(r"""
const active={id:'live-workflow',target:'lab-build',state:'close_failed',protocol:'ssh'};
let resolve;
customApi=path=>{
 if(observes(path,active.id))return new Promise(r=>resolve=r);
 if(path.startsWith('sessions?')){
   const query=new URLSearchParams(path.split('?')[1]);
   const found=!query.get('query');
   return {active:found?[active]:[],history:[],matched_active:found?1:0,matched_history:0,offset:0,limit:25,next_offset:null};
 }
};
(async()=>{
 $('session-state').value='disconnected';$('session-search').value='old-filter';
 load();await flush();
 const first=document.emit('rmg:select-session',{id:active.id});await flush();
 resolve(observation(active));await first;await flush();
 assert.equal($('session-state').value,'open');
 assert.equal($('session-list').children[0].dataset.sessionId,active.id);
 assert.equal($('session-search').value,'');
 const reopen=document.emit('rmg:select-session',{id:active.id});await flush();
 $('session-search').value='typed while loading';await $('session-search').fire('input');await flush();
 resolve(observation(active));await reopen;await flush();
 assert.equal($('session-search').value,'typed while loading');
 assert.equal($('session-title').textContent,'lab-build');
 assert(!calls.some(call=>call.method==='POST'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_command_finder_indexes_attributed_text_and_keeps_sensitive_input_hidden():
    run_node(r"""
(async()=>{
 let events=[],sequence=0;
 const input=(kind,mode,extra)=>({sequence:++sequence,kind:'input',actor:{kind,name:'runner'},mode,at:1700000000,outcome:'input_sent',...extra});
 customApi=path=>{if(observes(path,'a'))return {...observation({id:'a',state:'open'},
   {data:'REMOTE OUTPUT'}),events:events.splice(0),next_event:sequence};};
 events.push(input('agent','step',{command:'printf "<b>字面量</b>"'}),input('cli','write',{command:'df -h',outcome:'unknown'}));
 load();await flush();await document.emit('rmg:select-session',{id:'a'});
 assert($('session-command-records').hidden);
 const list=$('session-command-history'),history=$('session-live-activity');
 assert(textTree(list).includes('df -h'));assert(textTree(list).includes('送达待核实'));
 assert(findText(history.children[0],'pre','printf "<b>字面量</b>"'));assert(!findElement(history.children[0],el=>el.tagName==='b'));
 await $('session-find-button').click();assert(!$('session-command-records').hidden);
 const search=$('session-find-query');assert.equal(document.activeElement,search);
 search.value='DF -H';await search.handlers.input[0]();assert(!list.children[0].hidden);assert(list.children[1].hidden);
 search.value='no such command';await search.handlers.input[0]();assert.equal($('session-command-history-empty').textContent,'未找到匹配的命令');
 for(const [kind,mode,extra] of [['console','step',{command:'PRIVATE_CONSOLE'}],['agent','direct',{command:'PRIVATE_RAW'}],
   ['agent','write',{data:'PRIVATE_DATA'}],['agent','shell',{command:{text:'PRIVATE_OBJECT'}}],
   ['agent','shell',{command:'PRIVATE_SECRET',command_hidden:true}]])events.push(input(kind,mode,extra));
 await dashboard.refreshSessions();await flush();
 assert(textTree(list).includes('敏感命令已隐藏'));assert(!textTree(list).includes('PRIVATE'));assert(!textTree(history).includes('PRIVATE'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_switch_clears_command_finder_before_next_read_and_rejects_old_events():
    run_node(r"""
(async()=>{
 let pendingA,pendingB,getA=0;
 const page=(id,command)=>({...observation({id,state:'open'}),events:[{sequence:1,kind:'input',mode:'step',
   actor:{kind:'agent'},command,at:1700000000,outcome:'input_sent'}],next_event:1});
 customApi=path=>{
   if(observes(path,'a'))return ++getA===1?page('a','only-a'):new Promise(r=>{pendingA=r;});
   if(observes(path,'b'))return new Promise(r=>{pendingB=r;});
 };
 load();await flush();await document.emit('rmg:select-session',{id:'a'});
 assert(textTree($('session-command-history')).includes('only-a'));
 await $('session-find-button').click();
 const old=dashboard.refreshSessions();await flush();
 const change=document.emit('rmg:select-session',{id:'b'});await flush();
 assert($('session-command-records').hidden);assert.equal($('session-command-history').children.length,0);
 assert.equal($('session-live-activity').children.length,0);
 pendingB(page('b','only-b'));await change;pendingA(page('a','late-a'));await old;
 assert(textTree($('session-command-history')).includes('only-b'));assert(!textTree($('session-live-activity')).includes('late-a'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_session_command_receipts_update_in_place_and_locate_the_original_terminal_row():
    run_node(r"""
(async()=>{
 const events=[],rendered=[];
 let located;
 context.window.rmgDirectTerminal=()=>({
   reset(){},render(){},pending(){return false;},scheduleFit(){},discardUnsent(){},focus(){},
   write(data,gap,anchors){if(data)rendered.push({data,anchors});},
   locateCommand(id){located=id;return true;}
 });
 const command="printf '中'\nfalse";
 events.push({sequence:1,kind:'input',mode:'shell',actor:{kind:'agent',name:'Claude'},at:1700000000,cursor:20,
   command:'escaped preview',command_text:command,outcome:'input_sent',command_receipt:{id:'op',state:'running',exit_code:null}});
 let output=true;
 customApi=path=>{
   if(observes(path,'a')){
     const log=output?{data:'REMOTE OUTPUT',command_frames:[{id:'op'}]}:{data:''};output=false;
     return {...observation({id:'a',state:'open'},log),events:events.splice(0),next_event:3};
   }
 };
 const terminalText=context.RmgTerminalText;
 context.RmgTerminalText={...terminalText,createShellDisplay:()=>({
   reset(){},projectPage(log){return log.command_frames?{data:command+'\n'+log.data,anchors:[{id:'op',index:0}]}:{data:log.data,anchors:[]};}
 })};
 load();await flush();await document.emit('rmg:select-session',{id:'a'});
 assert.deepEqual(rendered,[{data:command+'\nREMOTE OUTPUT',anchors:[{id:'op',index:0}]}]);
 const choice=$('session-command-history').children[0].children[0];
 assert.equal(choice.children[0].textContent,command);assert.equal(choice.children[1].textContent,'执行中');
 events.push({sequence:2,kind:'command_update',command_receipt:{id:'op',state:'failed',exit_code:7}});
 await dashboard.refreshSessions();await flush();
 assert.equal($('session-command-history').children[0].children[0],choice);
 assert.equal(choice.children[1].textContent,'失败 · 退出码 7');
 await $('session-find-button').click();await choice.click();
 assert.equal(located,'op');assert($('session-command-records').hidden);
 assert(!calls.some(call=>call.path.startsWith('logs?')));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_direct_paste_finishes_before_release_or_mode_change_even_when_page_is_hidden():
    run_node(r"""
(async()=>{
 let term,ack,owned=true;
 context.window.Terminal=class {
   constructor(options){term=this;this.options=options;this.textarea=new Element('textarea');this.buffer={active:{type:'normal',baseY:0,viewportY:0,cursorY:0}};}
   open(){} loadAddon(){} focus(){} attachCustomKeyEventHandler(){} onData(handler){this.type=handler;} onScroll(){} onRender(){}
   resize(cols,rows){this.cols=cols;this.rows=rows;}
 };
 context.window.FitAddon={FitAddon:class{}};
 context.ResizeObserver=class{observe(){}};
 loadDirectAdapter();
 customApi=(path,method,p)=>{
   if(observes(path,'p'))return observation({id:'p',state:'open',control_changed_at:42,owned_by_requester:owned,protocol:'telnet'});
   if(path==='sessions/p/input')return new Promise(resolve=>{ack=()=>resolve({id:'p',request_id:p.request_id,written:true});});
   if(path==='sessions/p/release'){assert.equal(p.expected_control_changed_at,42);owned=false;return {id:'p',released:true,control_state:'unclaimed'};}
 };
 load();await flush();await document.emit('rmg:select-session',{id:'p'});
 term.type('a'.repeat(2048)+'后段');
 for(const id of ['session-release','session-interrupt','session-close','session-resize','session-draft-mode','session-open-submit'])assert($(id).disabled,id);
 await $('session-release').click();await $('session-draft-mode').click();
 assert.equal($('session-direct-mode')['aria-pressed'],'true');
 const releaseCalls=()=>calls.filter(c=>c.path==='sessions/p/release');
 const inputs=()=>calls.filter(c=>c.path==='sessions/p/input');
 assert.equal(releaseCalls().length,0);
 await new Promise(r=>setTimeout(r,25));assert.equal(inputs().length,1);
 document.hidden=true;await document.emit('visibilitychange');await $('session-release').click();
 assert.equal(releaseCalls().length,0);
 ack();await flush();assert.equal(inputs()[1].params.data,'后段');
 assert($('session-release').disabled);ack();await flush();
 document.hidden=false;await document.emit('visibilitychange');await flush();
 assert(!$('session-release').disabled);await $('session-release').click();await flush();
 assert.equal(releaseCalls().length,1);assert.equal(inputs().length,2);assert(!owned);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_session_open_and_input_receipts_never_resend_new_requests():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',target_generation:'lab-gen',target_config_fingerprint:'lab-fp',config:{protocol:'ssh',host:'lab.invalid'}}];
 let openLookup,inputLookup,seenOpen=0,seenInput=0,owned=true;
 customApi=(path,method,body)=>{
   if(path==='sessions/open'){openLookup='sessions/open/requests/'+body.request_id;throw Error('lost response');}
   if(path===openLookup){assert.equal(method,'GET');if(++seenOpen===1)throw Error('not yet recorded');return {id:'s1'};}
   if(observes(path,'s1'))return observation({id:'s1',target:'lab',state:'open',control_state:'owned',owned_by_requester:owned});
   if(path==='sessions/s1/write'){inputLookup='sessions/s1/steps/'+body.request_id;throw Error('lost response');}
   if(path===inputLookup){assert.equal(method,'GET');assert.equal(Object.keys(body).length,0);return {written:++seenInput>1};}
 };
 load();await flush();await document.emit('rmg:navigate','sessions');$('session-target').value='lab';
 await $('session-open-form').fire('submit');await flush();
 assert.equal($('session-open-retry').hidden,false);
 assert.equal(seenOpen,1);
 await $('session-open-retry').click();await flush();assert.equal($('session-open-retry').hidden,true);
 $('session-input').value='sensitive test input';$('session-sensitive').checked=true;
 await $('session-input-form').fire('submit');await flush();
 owned=false;await dashboard.refreshSessions();await flush();assert.equal($('session-send').disabled,true);
 await $('session-retry').click();await flush();assert.equal($('session-retry').hidden,false);
 await $('session-retry').click();await flush();assert.equal($('session-retry').hidden,true);
 assert.equal(seenInput,2);assert.equal(seenOpen,2);
 assert.deepEqual(calls.filter(call=>call.method==='POST').map(call=>call.path),['sessions/open','sessions/s1/write']);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_ssh_channel_refusal_is_inline_without_raw_exception_or_an_extra_test():
    run_node(r"""
(async()=>{
 const target={name:'lab',config:{protocol:'ssh',host:'lab.test'},target_generation:'gen',target_config_fingerprint:'fp'};
 configState.targets=[target];
 customApi=path=>{
   if(path==='sessions/open')throw Object.assign(Error('Terminal connection failed (ChannelOpenError)'),{
     code:'transport_error',details:{open_outcome:'not_started',error_type:'ChannelOpenError',diagnostic:{stage:'terminal'}}});
 };
 load();await flush();await document.emit('rmg:terminal-target',target);await flush();
 assert.notEqual($('session-opening').open,true);
 assert.match($('session-connect-progress').textContent,/lab.*SSH.*登录权限/);
 assert.doesNotMatch($('session-connect-progress').textContent,/ChannelOpenError/);
 assert.deepEqual(calls.filter(c=>c.method==='POST').map(c=>c.path),['sessions/open']);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_missing_early_lookup_does_not_abort_a_live_opening():
    run_node(r"""
(async()=>{
 let probe,reply,openingSignal;
 context.setTimeout=(fn,ms)=>ms===3500?(probe??=fn,0):setTimeout(fn,ms);
 configState.targets=[{name:'lab',target_generation:'lab-gen',target_config_fingerprint:'lab-fp',config:{host:'lab.test'}}];
 customApi=(path,method,params,headers)=>{
   if(path==='sessions/open')return new Promise(resolve=>{reply=resolve;openingSignal=calls.at(-1).signal;});
   if(path.startsWith('sessions/open/requests/'))throw Error('lookup unavailable');
   if(observes(path,'s1'))return observation({id:'s1',target:'lab',state:'open',owned_by_requester:true});
 };
 load();await flush();await document.emit('rmg:navigate','sessions');
 $('session-target').value='lab';await $('session-target').fire('change');
 const submitted=$('session-open-form').fire('submit');
 for(let n=0;!reply && n<100;n++)await flush();
 assert(reply && probe);await probe();await flush();assert(!openingSignal.aborted);
 reply({id:'s1'});await submitted;await flush();
 assert(calls.some(c=>observes(c.path,'s1')));
 assert.equal(calls.filter(c=>c.path==='sessions/open').length,1);
 assert.equal($('session-open-retry').hidden,true);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


@pytest.mark.parametrize("edited", [False, True])
def test_original_opening_command_is_retired_after_recovery_without_losing_later_edits(edited):
    run_node(f"const edited={json.dumps(edited)};" + r"""
(async()=>{
 configState.targets=[{name:'lab',target_generation:'lab-gen',target_config_fingerprint:'lab-fp',config:{host:'lab.test'}}];
 let reads=0;
 customApi=(path,method,params,headers)=>{
   if(path==='sessions/open')throw Error('response lost');
   if(path.startsWith('sessions/open/requests/')){
     if(!reads++)throw Error('offline');return {id:'s1'};
   }
   if(observes(path,'s1'))return observation({id:'s1',target:'lab',state:'open',owned_by_requester:true});
 };
 load();await flush();await document.emit('rmg:navigate','sessions');
 $('session-target').value='lab';await $('session-target').fire('change');
 $('session-command').value='first';await $('session-command').fire('input');
 await $('session-open-form').fire('submit');await flush();
 if(edited){$('session-command').value='next';await $('session-command').fire('input');}
 await $('session-open-retry').click();await flush();
 assert.equal($('session-command').value,edited?'next':'');
 assert.equal(calls.filter(c=>c.path==='sessions/open').length,1);assert.equal(reads,2);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_opening_recovers_and_selects_without_waiting_for_auxiliary_reads():
    run_node(r"""
(async()=>{
 configState.targets=['a','b'].map(name=>({name,target_generation:name,target_config_fingerprint:'fp',
   config:{protocol:'ssh',host:name+'.test'}}));
 load();await flush();
 await document.emit('rmg:navigate','sessions');
 assert.equal($('session-target').value,'');assert($('session-open-submit').disabled);
 $('session-target').value='a';await $('session-target').fire('change');
 let resolveOpen,rejectOpen,started,finishAdmin;
 dashboard.refreshOverview=()=>new Promise(()=>{});
 customApi=(path,method)=>{
   if(path==='sessions/open')return new Promise((r,j)=>{resolveOpen=r;rejectOpen=j;started();});
   if(path==='admin')return new Promise(r=>{finishAdmin=r;});
   if(observes(path,'session-b'))return observation({id:'session-b',target:'b',state:'open'});
 };
 const refuse=code=>Object.assign(Error('opening refused'),{code,details:{open_outcome:'not_started'}});
 const opening=async()=>{
   const dispatched=new Promise(resolve=>{started=resolve;});
   const completed=$('session-open-form').fire('submit');await dispatched;
   return {completed};
 };
 const first=await opening();
 rejectOpen(refuse('authentication_failed'));await first.completed;
 assert.equal($('session-open-submit').disabled,false);assert.equal($('session-open-retry').hidden,true);
 const old=await opening();
 $('session-target').value='b';await $('session-target').fire('change');$('session-command').value='only-b';
 rejectOpen(refuse('target_binding_changed'));await old.completed;
 assert.equal(typeof finishAdmin,'function');assert.equal($('session-open-submit').disabled,false);
 assert.equal($('session-target').value,'b');assert.equal($('session-command').value,'only-b');
 const next=await opening();
 resolveOpen({id:'session-b'});await next.completed;
 assert.equal($('session-title').textContent,'b');
 finishAdmin(structuredClone(configState));await flush();assert.equal($('session-command').value,'');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_pending_input_receipt_survives_session_switch_refresh_and_late_response():
    run_node(r"""
(async()=>{
 const stored=new Map(); context.sessionStorage={getItem:k=>stored.get(k)||null,setItem:(k,v)=>stored.set(k,v),removeItem:k=>stored.delete(k)};
 let rid,lateWrite,owned=true,seen=0;
 customApi=(path,method,params)=>{
   if(observes(path,'s1')||observes(path,'s2'))return observation({id:path.split('/')[1],target:'lab',state:'open',control_state:'owned',owned_by_requester:owned});
   if(path==='sessions/s1/write'){rid=params.request_id;return new Promise(resolve=>{lateWrite=resolve;});}
   if(path==='sessions/s1/steps/'+rid){assert.equal(method,'GET');return {session_id:'s1',request_id:rid,written:++seen>1};}
   if(path.endsWith('/release'))return {};
 };
 load();await flush();await document.emit('rmg:select-session',{id:'s1'});
 $('session-input').value='PRIVATE_SENT_ONCE';$('session-sensitive').checked=true;
 await $('session-input-form').fire('submit');await flush();assert(rid);
 assert(![...stored.values()].some(v=>v.includes('PRIVATE_SENT_ONCE')));
 await document.emit('rmg:select-session',{id:'s2'});await flush();
 $('session-input').value='draft-on-s2';lateWrite({written:true});await flush();
 assert.equal($('session-input').value,'draft-on-s2');
 assert.equal($('session-retry').hidden,true);
 await document.emit('rmg:select-session',{id:'s1'});await flush();
 assert.equal($('session-send').disabled,true);assert.equal($('session-retry').hidden,false);
 let mutations=calls.filter(c=>c.method==='POST').length;
 $('session-input').value='unsent-draft';
 await $('session-retry').click();await flush();assert.equal($('session-retry').hidden,false);
 assert.equal($('session-input').value,'unsent-draft');
 await document.emit('rmg:select-session',{id:'s2'});await flush();
 assert.equal($('session-input').value,'draft-on-s2');
 await document.emit('rmg:select-session',{id:'s1'});await flush();
 assert.equal($('session-input').value,'unsent-draft');
 assert(![...stored.values()].some(v=>v.includes('draft-on-s2')));
 mutations=calls.filter(c=>c.method==='POST').length;
 // Rebuild the document with the same tab storage and a new page controller.
 elements.clear();document.handlers={};owned=false;load();await flush();
 await document.emit('rmg:select-session',{id:'s1'});await flush();
 assert.equal($('session-retry').hidden,false);assert.equal($('session-send').disabled,true);
 await $('session-retry').click();await flush();
 assert.equal($('session-retry').hidden,true);assert.equal($('session-send').disabled,true);
 assert.equal(calls.filter(c=>c.method==='POST').length,mutations);
 assert.equal(calls.filter(c=>c.path==='sessions/s1/write').length,1);
 assert(![...stored.values()].some(v=>v.includes(rid)));
 await document.emit('rmg:select-session',{id:'s2'});await flush();
 assert.equal($('session-input').value,'');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


@pytest.mark.parametrize("searching", [False, True])
def test_open_receipt_after_page_reload_uses_only_a_read_only_locator(searching):
    run_node(f"const searching={json.dumps(searching)};" + r"""
(async()=>{
 const stored=new Map();context.sessionStorage={getItem:k=>stored.get(k)||null,setItem:(k,v)=>stored.set(k,v),removeItem:k=>stored.delete(k)};
 configState.targets=[{name:'lab',target_generation:'lab-gen',target_config_fingerprint:'lab-fp',config:{protocol:'ssh',host:'lab.invalid'}}];
 let rid,controller,receipt,read=0;
 customApi=(path,method,params,headers)=>{
   if(path.startsWith("sessions?"))return {active:[],history:[],matched_active:0,matched_history:0};
   if(path.startsWith("sessions/open/requests/"))throw Error("still offline");
   if(path==='sessions/open'){
     rid=params.request_id;controller=headers['X-RMG-Controller'];
     receipt='console-open-'+require('node:crypto').createHash('sha256').update(controller+'\0'+rid).digest('hex').slice(0,40);
     throw Error('lost reply');
   }
   if(/^sessions\/open\/receipts\/console-open-[a-f0-9]{40}$/.test(path)){
     assert.equal(path,'sessions/open/receipts/'+receipt);
     assert.notEqual(headers['X-RMG-Controller'],controller);
     assert.equal(method,'GET');++read;return read===1?{request_state:'pending',outcome:'unknown'}:{id:'s1',request_id:rid};
   }
   if(observes(path,'s1'))return observation({id:'s1',target:'lab',state:'open',control_state:'developer_hold'});
 };
 load();await flush();$('session-target').value='lab';$('session-command').value='PRIVATE_INITIAL_COMMAND';
 await $('session-open-form').fire('submit');await flush();assert(rid);
 assert(![...stored.values()].some(v=>v.includes('PRIVATE_INITIAL_COMMAND')||v.includes(controller)));
 elements.clear();document.handlers={};document.activeElement=document.body=new Element('body');
 load();await flush();
 await document.emit('rmg:navigate','sessions');await flush();
 assert.equal($('session-open-submit').disabled,true);assert.equal($('session-open-retry').hidden,false);
 assert.equal(read,1);
 if(searching){$('session-search').value='other';$('session-search').focus();}
 const focus=document.activeElement;
 await dashboard.refreshSessions();await flush();assert.equal($('session-open-submit').disabled,false);
 assert.equal(calls.some(c=>observes(c.path,'s1')),!searching);
 if(searching)assert.equal($('session-search').value,'other');
 else assert.equal($('session-send').disabled,true);
 assert(document.activeElement===focus);
 assert.deepEqual(calls.filter(c=>c.method==='POST').map(c=>c.path),['sessions/open']);
 assert.equal(read,2);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_device_name_is_automatic_when_possible_and_asks_inline_only_for_a_collision():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'192.0.2.5',config:{protocol:'ssh',host:'192.0.2.5'}}];
 load();await flush();await $('add-device').click();
 await $('device-options-toggle').click();
 const name=$('device-name'),host=$('device-host');
 host.value='192.0.2.5';await host.fire('input');
 assert.equal(name.value,'');await submit();await flush();
 assert(document.activeElement===name);assert.equal(name.getAttribute('aria-invalid'),'true');
 assert(!$('device-name-error').hidden && !$('change-dialog').open);
 assert(!calls.some(c=>c.path.endsWith('target.save')));
 host.value='192.0.2.6';await host.fire('input');
 assert.equal(name.value,'192.0.2.6');assert($('device-name-error').hidden);
 name.value='';await name.fire('input');$('device-username').value='user';$('device-password').value='PRIVATE';
 await submit();await flush();
 assert.equal(calls.filter(c=>c.path.endsWith('target.save')&&!c.params.dry_run).length,1);
 assert.equal(calls.find(c=>c.path.endsWith('target.save')).params.name,'192.0.2.6');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_saved_device_is_visible_after_conflicting_filters_and_has_one_success_notice():
    run_node(r"""
(async()=>{load();await flush();$('device-search').value='old-telnet';await $('device-filter-telnet').click();await newDevice();$('device-password').value='PRIVATE';await submit();assert(!$('change-dialog').open);assert.equal($('device-search').value,'');assert.equal($('device-filter-all').getAttribute('aria-pressed'),'true');assert(textTree($('device-list')).includes('lab'));assert(document.activeElement===deviceButton($('device-list').children.find(card=>card.dataset.deviceName==='lab')));assert.equal(notices.filter(value=>value==='已保存设备 lab。').length,1);assert.equal($('device-feedback').textContent,'');assert.equal(calls.filter(c=>c.path.endsWith('/connection-test')).length,0);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_save_only_offers_test_as_an_explicit_secondary_action():
    run_node(r"""
(async()=>{
 customApi=(path,method,params)=>{
   if(path==='admin/target.save'&&!params.dry_run){
     const saved={name:params.name,config:params.config,target_generation:'saved',target_config_fingerprint:'config'};
     configState.targets=[saved];return saved;
   }
 };
 load();await flush();await document.emit('rmg:navigate','devices');await flush();
 await newDevice();$('device-auth').value='agent';await submit();
 assert(!$('change-dialog').open);
 assert.equal(calls.filter(c=>c.path==='admin/target.save'&&!c.params.dry_run).length,1);
 assert(!calls.some(c=>c.path.endsWith('/connection-test')||c.path==='sessions/open'));
 const actions=findElement(devicePane(),e=>e.classList.contains('device-row-actions'));
 assert.deepEqual(actions.children.filter(e=>!e.hidden).map(e=>e.textContent),['打开终端','传文件','更多操作']);
 await findText(actions,'button','更多操作').click();
 const menu=$('device-tools-layer');
 for (const label of ['测试连接','检查状态与存储','清理任务日志','查看监测记录','完整诊断','手动核对 SSH 指纹'])
   assert(!findText(menu,'button',label),label);
 for (const label of ['编辑连接','复制配置','删除设备']) assert(findText(menu,'button',label));
 await findText(menu,'button','关闭').click();
 await deviceCommand('测试连接');
 assert.equal(calls.filter(c=>c.path.endsWith('/connection-test')).length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_rapid_navigation_preserves_device_draft_and_latest_view():
    run_node(r"""
(async()=>{
 load();await flush();await document.emit('rmg:navigate','devices');await newDevice();
 const old=document.emit('rmg:navigate','tasks');
 const current=document.emit('rmg:navigate','devices');
 await Promise.all([old,current]);
 assert.equal($('page-heading').textContent,'设备');assert.equal($('device-name').value,'lab');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_discard_confirmation_does_not_erase_a_newer_device_draft():
    run_node(r"""
(async()=>{
 let accept;dashboard.confirm=()=>new Promise(resolve=>{accept=resolve;});
 load();await flush();await newDevice();const closing=$('close-device-editor').click();await flush();
 $('device-host').value='newer-device.test';accept(true);await closing;
 assert.equal($('device-editor-panel').hidden,false);assert.equal($('device-host').value,'newer-device.test');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_old_apply_response_cannot_close_a_new_device_draft():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();$('device-password').value='PRIVATE';
 let applied;customApi=(path,method,params)=>path==='admin/target.save'&&!params.dry_run?new Promise(resolve=>{applied=resolve;}):undefined;
 const first=submit();await flush();await submit();
 assert.equal(calls.filter(c=>c.path==='admin/target.save'&&!c.params.dry_run).length,1);
 $('device-host').value='newer-device.test';await $('device-host').fire('input');
 $('device-password').value='NEW_PRIVATE';await $('device-password').fire('input');
 applied({name:'lab',revision:'rev-2'});await first;await flush();
 assert(!$('change-dialog').open);assert.equal($('device-host').value,'newer-device.test');
 assert(!$('device-editor-panel').hidden);assert.equal($('device-password').value,'NEW_PRIVATE');
 assert.equal(notices.filter(value=>value==='已保存设备 lab。').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_terminal_confirmation_cannot_follow_a_changed_session_or_controller():
    run_node(r"""
(async()=>{
 let accept,controller='agent';dashboard.confirm=()=>new Promise(resolve=>{accept=resolve;});
 customApi=(path)=>{
  if(observes(path,'first')||observes(path,'second'))return observation({id:path.split('/')[1],target:'lab',state:'open',controller,control_state:'owned',owned_by_requester:controller==='self'});
  if(path.endsWith('/release')||path.endsWith('/claim')||path.endsWith('/close'))return {};
 };
 load();await flush();await document.emit('rmg:select-session',{id:'first'});
 const claim=$('session-claim').click();await flush();controller='other-page';await dashboard.refreshSessions();accept(true);await claim;
 assert.equal(calls.filter(call=>call.path.endsWith('/claim')).length,0);
 controller='self';await dashboard.refreshSessions();
 const close=$('session-close').click();await flush();await document.emit('rmg:select-session',{id:'second'});accept(true);await close;
 assert.equal(calls.filter(call=>call.path.endsWith('/close')).length,0);
 const confirmed=$('session-close').click();await flush();accept(true);await confirmed;
 assert.deepEqual(calls.filter(call=>call.path.endsWith('/close')).map(call=>call.path),['sessions/second/close']);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_workbench_takeover_stops_only_the_reviewed_agent_foreground():
    run_node(r"""
(async()=>{
 let claimParams, record={id:'shared',target:'lab',state:'open',shared:true,controller:'claude',
   controller_source:{kind:'agent'},created_by:{kind:'agent'},control_state:'owned',control_changed_at:107,
   input_generation:11,shell:{state:'busy',active_operation:'build'}};
 dashboard.confirm=()=>{throw Error('The labelled workbench action requires a single click');};
 customApi=(path,method,params)=>{
   if(observes(path,'shared'))return observation(record);
   if(path==='sessions/shared/claim'){
     claimParams=params;
     record={...record,controller:'current-tab',owned_by_requester:true,control_changed_at:108};
     return {...record,interrupt:{outcome:'sent',process_state:'unknown'}};
   }
 };
 load();await flush();await document.emit('rmg:select-session',{id:'shared'});
 assert.equal($('session-claim').textContent,'打断并接管'); assert($('session-release').hidden);
 await $('session-claim').click();
 assert(claimParams.request_id);
 assert.equal(claimParams.force,true); assert.equal(claimParams.interrupt,true);
 assert.equal(claimParams.expected_control_changed_at,107);
 assert.equal(claimParams.expected_operation_id,'build');
 assert.equal(claimParams.expected_input_generation,11);
 assert($('session-claim').hidden); assert(!$('session-release').hidden);
 assert.equal($('session-release').textContent,'归还给 Agent');
 assert.match($('session-feedback').textContent,/Ctrl\+C.*确认程序状态/);
})().catch(e=>{console.error(e);process.exitCode=1});
""")



def test_workbench_return_uses_observed_wait_and_claim_instead_of_a_sticky_banner():
    run_node(r"""
(async()=>{
 const currentTime=Date.now()/1000;
 let record={id:'s1',target:'lab-build',state:'open',shared:true,controller:'current-tab',
   controller_source:{kind:'console'},created_by:{kind:'agent'},owned_by_requester:true,
   control_state:'owned',control_changed_at:108,handoff:{state:'held',waiting:true}};
 customApi=(path)=>{
   if(observes(path,'s1'))return observation(structuredClone(record));
   if(path==='sessions/s1/release'){
     const result={released:true,control_state:'unclaimed',control_changed_at:109,
       handoff:{state:'returned',waiting:false,returned_at:currentTime}};
     record={...record,...result,controller:null,owned_by_requester:false};
     return result;
   }
   if(path.startsWith('sessions?'))return {active:[record],history:[],matched_active:1,matched_history:0,offset:0,limit:25};
 };
 const select=()=>document.emit('rmg:select-session',{id:'s1'});
 const label=()=>$('session-owner').textContent;
 load();await flush();await select();
 assert.equal(label(),'你正在操作 · Agent 等待归还');
 assert.equal($('session-release').textContent,'归还给 Agent');assert($('session-claim').hidden);
 await $('session-release').click();await flush();
 assert.equal(label(),'已归还 · 等待 Agent 接回');
 assert($('session-release').hidden);assert(!$('session-claim').hidden);
 assert.equal($('session-feedback').hidden,true);

 record.handoff.returned_at=currentTime-60;
 record.handoff.waiting=true;
 await select();assert.equal(label(),'已归还 · 等待 Agent 接回');
 record.handoff.waiting=false;
 record.handoff.acknowledged_at=currentTime;
 await select();assert.equal(label(),'已归还 · 等待 Agent 接回');
 record.handoff.acknowledged_at=currentTime-60;
 await select();assert.equal(label(),'已归还 · 回原 Agent 对话继续');

 record={...record,controller:'agent',controller_source:{kind:'agent'},control_state:'owned',
   handoff:{state:'resumed',waiting:false}};
 await select();assert.equal(label(),'Agent 已接回');
 record.controller_source.name='Codex';
 record.shell={state:'busy',active_operation:'pack'};
 await select();assert.equal(label(),'Codex 正在执行命令');assert.equal($('session-claim').textContent,'打断并接管');
 record.state='disconnected';await select();
 assert.equal(label(),'');assert($('session-claim').hidden);
 const mutations=calls.filter(call=>call.method==='POST'&&call.path.startsWith('sessions/s1/'));
 assert.deepEqual(mutations.map(call=>call.path),['sessions/s1/release']);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_deleted_device_has_local_success_and_returns_focus_to_add_device():
    run_node(r"""
configState.targets=[{name:'remove-me',config:{protocol:'ssh',host:'example.test'}}];
customApi=(path,method,params)=>{if(path==='admin/target.delete'){
 const result={can_delete:true,plan_id:'delete-test',revision:'rev-2',diff:[{field:'targets.remove-me',before:{host:'example.test'},after:null}]};
 if(!params.dry_run)configState={...configState,revision:'rev-2',targets:[]};return result;
}};
(async()=>{load();await flush();await document.emit('rmg:navigate','devices');await flush();
 await openDevice();await maintenanceAction('删除设备');
 assert(textTree($('change-summary')).includes('设备：remove-me'));
 assert(textTree($('change-summary')).includes('历史结果会保留'));
 await $('change-apply').click();
 assert($('device-feedback').textContent.includes('设备已移除'));assert($('device-feedback').textContent.includes('历史记录已保留'));
 assert.equal(document.activeElement,$('add-device'));assert.equal(notices.length,0);
 assert(!textTree($('device-list')).includes('remove-me'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


@pytest.mark.parametrize("new_context", ["navigate", "draft", "check"])
def test_apply_followup_cannot_override_new_page_draft_or_feedback(new_context):
    run_node(r"""
configState.targets=[{name:'remove-me',config:{protocol:'ssh',host:'first.test'}},{name:'keep-me',config:{protocol:'ssh',host:'second.test'}}];
let committed=false,finishRefresh;
customApi=(path,method,params)=>{
 if(path==='admin'&&committed)return new Promise(resolve=>{finishRefresh=resolve;});
 if(path==='admin/target.delete'){
  if(!params.dry_run){committed=true;configState={...configState,revision:'rev-2',targets:configState.targets.slice(1)};}
  return {revision:'rev-2',diff:[],plan_id:'delete-test',can_delete:true};
 }
};
(async()=>{load();await flush();await document.emit('rmg:navigate','devices');await flush();
 await openDevice();await maintenanceAction('删除设备');const applying=$('change-apply').click();await flush();
 assert.equal($('change-dialog').open,false);
 if(NEW_CONTEXT==='navigate'){await document.emit('rmg:navigate','testing');assert.equal(document.activeElement,$('page-heading'));}
 if(NEW_CONTEXT==='draft'){await newDevice();$('device-host').value='newer-draft.test';}
 if(NEW_CONTEXT==='check'){await openDevice($('device-list').children.find(card=>card.dataset.deviceName==='keep-me'));await findText(devicePane(),'button','测试连接').click();}
 const focus=document.activeElement;finishRefresh(adminSnapshot());await applying;await flush();
 assert.equal(document.activeElement,focus);assert(!$('device-feedback').textContent.includes('已删除'));
 if(NEW_CONTEXT==='draft'){assert.equal($('device-editor-panel').hidden,false);assert.equal($('device-host').value,'newer-draft.test');}
 if(NEW_CONTEXT==='check')assert(textTree(devicePane()).includes('连接成功'));
 assert.equal(notices.length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("NEW_CONTEXT", json.dumps(new_context)))


def test_import_and_restore_replace_old_export_result_and_localize_config_summary():
    run_node(r"""
URL.createObjectURL=()=> 'blob:fixture';URL.revokeObjectURL=()=>{};
const backup='1234567890abcdef-12345678.json';
customApi=(path,method,params)=>{
 if(path==='admin/config.export')return {format:1,config:{settings:{default_timeout:30}}};
 if(path==='admin/config.backups')return {backups:[{name:backup,created_at:1,bytes:100}]};
 if(path==='admin/config.import'||path==='admin/config.restore'){
  const result={revision:'rev-2',diff:[{field:'settings.default_timeout',before:30,after:60},{field:'profiles.ti.enter',before:'old',after:'new'},{field:'operation_templates.check.command',before:'old',after:'new'},{field:'vendor.value',before:null,after:'preserve unknown'}]};
  if(!params.dry_run)configState.revision='rev-2';return result;
 }
};
(async()=>{load();await flush();await document.emit('rmg:navigate','settings');await flush();
 await $('export-config').click();assert(textTree($('config-result')).includes('配置已导出'));
 $('import-file').files=[{name:'selected.json',size:20,text:async()=>JSON.stringify({settings:{default_timeout:60}})}];
 await $('import-file').fire('change');const summary=textTree($('change-summary'));
 assert(summary.includes('本地设置 / 默认超时 · 更新'));assert(summary.includes('前台模板 / ti / 进入命令'));
 assert(summary.includes('快捷命令 / check / 执行命令'));assert(summary.includes('vendor.value'));
 assert($('change-preview').textContent.includes('settings.default_timeout'));
 await $('change-apply').click();assert(textTree($('config-result')).includes('配置已导入'));assert(!textTree($('config-result')).includes('配置已导出'));
 await $('list-backups').click();await findText($('backup-list'),'button','预览恢复').click();await $('change-apply').click();
 assert(textTree($('config-result')).includes('配置已恢复'));assert(textTree($('config-result')).includes(backup));
 assert(!textTree($('config-result')).includes('配置已导入'));assert.equal(notices.length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_late_import_completion_cannot_replace_a_new_export_feedback():
    run_node(r"""
URL.createObjectURL=()=> 'blob:fixture';URL.revokeObjectURL=()=>{};
let applied=false,finishRefresh;
customApi=(path,method,params)=>{
 if(path==='admin'&&applied)return new Promise(resolve=>{finishRefresh=resolve;});
 if(path==='admin/config.export')return {format:1,config:{settings:{default_timeout:30}}};
 if(path==='admin/config.import'){if(!params.dry_run)applied=true;return {revision:'rev-2',diff:[]};}
};
(async()=>{load();await flush();await document.emit('rmg:navigate','settings');await flush();
 $('import-file').files=[{name:'old.json',size:2,text:async()=> '{}'}];await $('import-file').fire('change');
 const applying=$('change-apply').click();await flush();await $('export-config').click();
 finishRefresh(adminSnapshot());await applying;
 assert(textTree($('config-result')).includes('配置已导出'));assert(!textTree($('config-result')).includes('配置已导入'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_session_list_uses_full_active_query_and_exposes_source_and_disconnect_reason():
    run_node(r"""
const records=[{id:'s1',target:'lab',state:'open',state_label:'unclassified',controller:'agent',control_state:'owned',controller_source:{kind:'agent',id:'agent-b',name:'调试'},created_by:{kind:'agent',id:'agent-a',name:'构建验证'}},
 {id:'s2',target:'lab',state:'disconnected',state_label:'unknown',disconnect:{code:'update_shutdown',at:1700000000,update_id:'update-1'}}];
customApi=path=>{if(path.startsWith('sessions?'))return {active:[records[0]],history:[records[1]],active_total:1,history_total:101,matched_active:1,matched_history:101,offset:0,limit:25,next_offset:25};
 if(path.includes('/observe?'))return observation(records.find(record=>observes(path,record.id)));};
(async()=>{load();await flush();await document.emit('rmg:navigate','sessions');await flush();
 await document.emit('rmg:overview',{sessions:[records[1]],targets:[]});await flush();
 const list=textTree($('session-list'));assert(list.includes('已连接'));assert(list.includes('控制 · 调试'));assert(!list.includes('创建 · 构建验证'));assert(!list.includes('终端环境未识别'));
 assert.equal($('session-count').textContent,'1 个当前连接');
 records[0].controller=null;records[0].control_state='developer_hold';
 await dashboard.refreshSessions();await flush();assert(textTree($('session-list')).includes('创建 · 构建验证'));
 await document.emit('rmg:select-session',{id:'s1'});assert.equal($('session-owner').textContent,'仅观察');
 $('session-state').value='disconnected';await $('session-state').fire('change');await flush();
 assert(textTree($('session-list')).includes('因版本更新关闭'));assert.equal($('session-count').textContent,'101 条历史');
 await document.emit('rmg:select-session',{id:'s2'});assert($('session-disconnect').textContent.includes('update-1'));
 delete records[1].disconnect;await dashboard.refreshSessions();await flush();
 assert(textTree($('session-list')).includes('创建 · 来源未知'));assert($('session-disconnect').textContent.includes('断开原因未记录'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_session_list_coalesces_slow_refresh_and_ignores_older_search_results():
    run_node(r"""
const pending=[], ticks=[];
context.setInterval=(callback,ms)=>{if(ms===3000)ticks.push(callback);};
customApi=path=>{if(path.startsWith('sessions?'))return new Promise(resolve=>pending.push({path,resolve}));};
const page=(id)=>({active:[{id,target:id,state:'open'}],history:[],matched_active:1,matched_history:0,offset:0,limit:25,next_offset:null});
(async()=>{load();await flush();await document.emit('rmg:navigate','sessions');await flush();
 assert.equal(ticks.length,1);
 for(let i=0;i<3;i++)ticks[0]();
 await flush();assert.equal(pending.length,1);
 pending[0].resolve(page('original'));await flush();assert(textTree($('session-list')).includes('original'));
 $('session-search').value='older';await $('session-search').fire('input');await flush();
 $('session-search').value='newer';await $('session-search').fire('input');await flush();
 pending[2].resolve(page('latest'));await flush();pending[1].resolve(page('stale'));await flush();
 assert(textTree($('session-list')).includes('latest'));assert(!textTree($('session-list')).includes('stale'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_session_list_timeout_releases_read_and_late_reply_cannot_restore_old_count():
    run_node(r"""
const deadlines=new Map(),pending=[];
context.setTimeout=(fn,ms)=>{deadlines.set(fn,ms); return fn;};
context.clearTimeout=key=>deadlines.delete(key);
customApi=path=>{if(path.startsWith('sessions?'))return new Promise(resolve=>pending.push(resolve));};
const page=id=>({active:id?[{id,target:id,state:'open'}]:[],history:[],matched_active:id?1:0,matched_history:0,offset:0,limit:25,next_offset:null});
(async()=>{
 load();await flush();await document.emit('rmg:navigate','sessions');await flush();
 assert.equal($('session-count').textContent,'正在读取…');
 const expire=[...deadlines].find(([,ms])=>ms===5000)[0];
 expire();assert.equal($('session-count').textContent,'状态待确认');assert.equal($('session-list-checked').textContent,'');
 const next=dashboard.refreshSessions();await flush();pending[1](page('real-agent'));await next;
 pending[0](page(null));await flush();
 assert.match(textTree($('session-list')),/real-agent/);assert.equal($('session-count').textContent,'1 个当前连接');
 assert.match($('session-list-checked').textContent,/上次确认/);assert.equal($('session-list-error').hidden,true);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_late_admin_refresh_preserves_operation_target_focus_and_preview_binding():
    run_node(r"""
configState.targets=[{name:'sim-ssh',config:{protocol:'ssh',host:'first.test'}},{name:'u04-terminal',config:{protocol:'ssh',host:'chosen.test'}}];
configState.operation_templates=[{name:'inspect',config:{kind:'exec',command:'echo SELECTED'}}];
let finishRefresh,hold=false;
customApi=(path,method,params)=>{if(path==='admin'&&hold)return new Promise(resolve=>{finishRefresh=resolve;});if(path==='admin/template.run')return {revision:'rev-2',diff:[],target:params.target};};
(async()=>{load();await flush();hold=true;await document.emit('rmg:navigate','operations');await flush();
 const original=findText($('template-list'),'select','');original.value='u04-terminal';await original.fire('change');original.focus();
 configState.revision='rev-2';configState.operation_templates[0].config.description='Refreshed description';
 hold=false;finishRefresh(adminSnapshot());await flush();
 const target=findText($('template-list'),'select','');assert.notEqual(target,original);assert.equal(target.value,'u04-terminal');assert.equal(document.activeElement,target);
 await document.emit('rmg:navigate','operations');await flush();assert.equal(findText($('template-list'),'select',''),target);
 await findText($('template-list'),'button','预览并运行').click();
 const preview=calls.find(call=>call.path==='admin/template.run');assert.equal(preview.params.target,'u04-terminal');assert.equal(preview.params.expected_revision,'rev-2');
 assert($('change-preview').textContent.includes('u04-terminal'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_removed_operation_target_stays_explicit_and_disabled_until_reselected():
    run_node(r"""
configState.targets=[{name:'sim-ssh',config:{protocol:'ssh',host:'first.test'}},{name:'u04-terminal',config:{protocol:'ssh',host:'chosen.test'}}];
configState.operation_templates=[{name:'inspect',config:{kind:'exec',command:'echo SELECTED'}}];
customApi=(path,method,params)=>path==='admin/template.run'?{revision:configState.revision,diff:[],target:params.target}:undefined;
(async()=>{load();await flush();await document.emit('rmg:navigate','operations');await flush();
 let target=findText($('template-list'),'select','');target.value='u04-terminal';await target.fire('change');
 configState.targets=configState.targets.slice(0,1);configState.revision='rev-2';await document.emit('rmg:navigate','operations');await flush();
 target=findText($('template-list'),'select','');const run=findText($('template-list'),'button','预览并运行');
 assert.equal(target.value,'u04-terminal');assert(textTree(target).includes('设备已移除'));assert.equal(run.disabled,true);
 await run.click();assert.equal(calls.filter(call=>call.path==='admin/template.run').length,0);
 target.value='sim-ssh';await target.fire('change');assert.equal(run.disabled,false);await run.click();
 assert.deepEqual(calls.filter(call=>call.path==='admin/template.run').map(call=>call.params.target),['sim-ssh']);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_shortcut_run_shows_inline_receipt_and_opens_task_on_request():
    run_node(r"""
configState.targets=[{name:'sim-ssh',config:{protocol:'ssh',host:'fixture.test'}}];
configState.operation_templates=[{name:'inspect',config:{kind:'exec',command:'echo RECEIPT'}}];
const selectedTasks=[];
dashboard.selectTask=async id=>{selectedTasks.push(id);return true;};
customApi=(path,method,params)=>path==='admin/template.run'?
 (params.dry_run?{revision:configState.revision,diff:[]}:{task_id:'original-task',state:'submitted'}):undefined;
(async()=>{load();await flush();await document.emit('rmg:navigate','operations');await flush();
 const panel=$('single-command-panel'),toggle=$('toggle-shortcut-commands');panel.open=false;
 assert.equal($('page-heading').textContent,'常用任务');await toggle.click();assert.equal(panel.open,true);
 assert.equal(document.activeElement,$('shortcut-commands-heading'));
 await findText($('template-list'),'button','预览并运行').click();
 await $('change-apply').click();
 const writes=calls.filter(call=>call.path==='admin/template.run'&&!call.params.dry_run);
 assert.equal(writes.length,1);assert.equal(writes[0].params.target,'sim-ssh');
 assert.equal($('page-heading').textContent,'常用任务');assert.deepEqual(selectedTasks,[]);
 assert(textTree($('template-feedback')).includes('已向 sim-ssh 提交“inspect”'));
 await findText($('template-feedback'),'button','查看任务').click();
 assert.equal($('page-heading').textContent,'执行记录');assert.deepEqual(selectedTasks,['original-task']);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_legacy_shortcuts_appear_when_restored_and_edit_preserves_run_settings():
    run_node(r"""
(async()=>{
 const panel=$('single-command-panel'),toggle=$('toggle-shortcut-commands');
 panel.open=false;
 configState.targets=[{name:'sim-ssh',config:{protocol:'ssh',host:'fixture.test'}}];
 load();await flush();await document.emit('rmg:navigate','operations');await flush();
 assert.equal(toggle.hidden,true);
 configState.operation_templates=[{name:'inspect',config:{kind:'exec',command:'pwd',cwd:'/lab',timeout:19}}];
 customApi=(path)=>path==='admin/template.patch'?{revision:'rev-2'}:undefined;
 await dashboard.refreshAdmin();
 assert.equal(toggle.hidden,false);await toggle.click();
 await findText($('template-list'),'button','编辑命令').click();
 assert.equal($('template-name').disabled,true);
 assert.equal($('template-cwd').value,'/lab');assert.equal($('template-timeout').value,'19');
 $('template-command').value='pwd; hostname';await $('template-command').fire('input');
 await $('template-form').fire('submit',{submitter:document.createElement('button')});
 assert.deepEqual(calls.filter(call=>call.path.startsWith('admin/template.')).map(call=>[call.path,call.params]),[
   ['admin/template.patch',{name:'inspect',expected_revision:'rev-1',dry_run:false,
     patch:{kind:'exec',command:'pwd; hostname',description:'',cwd:'/lab',timeout:19}}]
 ]);
 assert.equal($('template-form').hidden,true);assert.equal(document.activeElement,$('shortcut-commands-heading'));
 configState.operation_templates=[];await dashboard.refreshAdmin();await $('close-shortcut-commands').click();
 assert.equal(panel.open,false);assert.equal(toggle.hidden,true);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_escape_from_change_preview_restores_opener_without_submitting():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{host:'first.test',protocol:'ssh'}}];
 load();await flush();await document.emit('rmg:navigate','devices');await document.emit('rmg:edit-target','lab');
 $('device-host').value='new.test';await $('device-host').fire('input');
 $('device-password').value='PRIVATE';$('device-save').focus();await submit();
 assert.equal($('device-save').disabled,false);let prevented=false;
 await $('change-dialog').fire('cancel',{preventDefault(){prevented=true;}});
 assert(prevented);assert.equal($('change-dialog').open,false);assert.equal(document.activeElement,$('device-save'));
 assert.equal(calls.filter(call=>call.path==='admin/target.save'&&!call.params.dry_run).length,0);
 $('device-password').value='PRIVATE';await submit();assert.equal($('change-dialog').open,true);confirmValue=true;await document.emit('rmg:navigate','testing');const focus=document.activeElement;
 await $('change-dialog').fire('cancel');assert.equal(document.activeElement,focus);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_blur_change_for_same_draft_does_not_invalidate_enter_submission():
    run_node(r"""
(async()=>{load();await flush();await document.emit('rmg:navigate','devices');await newDevice();
 $('device-password').value='PRIVATE';await $('device-host').fire('input');$('device-host').focus();
 const saving=submit();await $('device-host').fire('change');await saving;
 assert(!$('change-dialog').open);
 assert.equal(calls.filter(call=>call.path==='admin/target.save'&&!call.params.dry_run).length,1);
 assert.equal(notices.filter(value=>value==='已保存设备 lab。').length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_connection_options_use_typed_fields_and_never_require_json():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();$('device-auth').value='agent';await $('device-auth').fire('change');
 $('device-term-type').value='vt100';$('device-cols').value='132';$('device-rows').value='40';
 $('device-transfer-timeout').value='180';$('device-helper-log').value='8192';
 $('device-known-hosts').value='/safe/known_hosts';$('device-ssh-config-mode').value='files';
 $('device-ssh-config-files').value='/safe/ssh config\n/safe/second';await submit();
 const cfg=calls.find(c=>c.path==='admin/target.save').params.config;
 assert.equal(cfg.term_type,'vt100');assert.equal(cfg.cols,132);assert.equal(cfg.rows,40);
 assert.equal(cfg.transfer_timeout,180);assert.equal(cfg.helper_max_log_bytes,8192);
 assert.deepEqual(cfg.ssh_config,['/safe/ssh config','/safe/second']);assert.equal(cfg.known_hosts,'/safe/known_hosts');
 assert(!elements.has('device-advanced'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_jump_and_transfer_passwords_stay_outside_config_and_preview_and_are_cleared():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();$('device-password').value='PRIMARY_SECRET';
 $('device-route').value='jump';await $('device-route').fire('change');
 $('device-jump-host').value='jump.test';$('device-jump-user').value='gateway';
 $('device-jump-auth').value='password';await $('device-jump-auth').fire('change');$('device-jump-password').value='JUMP_SECRET';
 $('device-transfer-mode').value='custom';await $('device-transfer-mode').fire('change');
 $('device-transfer-host').value='files.test';$('device-transfer-auth').value='password';await $('device-transfer-auth').fire('change');
 $('device-transfer-password').value='TRANSFER_SECRET';await submit();
 const request=calls.find(c=>c.path==='admin/target.save').params;
 assert.deepEqual(request.connection_passwords,{jump:'JUMP_SECRET',transfer:'TRANSFER_SECRET'});
 for(const secret of ['PRIMARY_SECRET','JUMP_SECRET','TRANSFER_SECRET']) {
   assert(!JSON.stringify(request.config).includes(secret));assert(!textTree($('change-preview')).includes(secret));assert(!textTree($('change-summary')).includes(secret));
 }
 assert.equal($('device-jump-password').value,'');assert.equal($('device-transfer-password').value,'');
 assert.equal(request.config.transfer.password_env,null);assert.equal(request.config.transfer.client_keys,null);
 assert(!$('change-dialog').open);assert.equal(configState.targets.length,1);
 assert.equal(calls.filter(c=>c.path==='admin/target.save'&&!c.params.dry_run).length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_existing_ssh_route_transfer_and_restricted_settings_survive_normal_edits():
    run_node(r"""
(async()=>{
 const nestedRef='memory:1234567890abcdef1234:nested';
 const jump={host:'jump.test',username:'gateway',password_ref:nestedRef,connect_timeout:7,ssh_config:[],proxy:{type:'http',host:'proxy.test',port:8080}};
 const transfer={host:'files.test',username:'files',password_ref:nestedRef,known_hosts:'/old/known_hosts',jump:{host:'transfer-jump.test'}};
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'lab.test',ssh_config:[],passphrase_env:'KEY_PASSWORD',allowed_actions:['file.put'],jump,transfer},authentication:{references:[{reference:nestedRef,available:true}]}}];
 load();await flush();await document.emit('rmg:edit-target','lab');$('device-cols').value='100';await submit();
 assert(!calls.find(c=>c.path==='admin/target.save').params.remember_password);
 const cfg=calls.find(c=>c.path==='admin/target.save').params.config;
 assert.deepEqual(cfg.jump,jump);assert.equal(cfg.transfer.jump.host,'transfer-jump.test');
 assert.equal(cfg.transfer.password_ref,nestedRef);assert.equal(cfg.transfer.known_hosts,'/old/known_hosts');
 assert.deepEqual(cfg.allowed_actions,['file.put']);assert.deepEqual(cfg.ssh_config,[]);assert.equal(cfg.passphrase_env,'KEY_PASSWORD');
 assert($('device-preserved-settings').textContent.includes('操作权限限制'));
 assert.equal(calls.find(c=>c.path==='admin/target.save').params.connection_passwords,undefined);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_proxy_fields_validate_pair_and_keep_mixed_existing_auth_without_loss():
    run_node(r"""
(async()=>{
 const proxy={type:'socks5',host:'proxy.test',port:1080,username_env:'PROXY_USER',password_ref:'memory:1234567890abcdef1234:proxy'};
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'lab.test',proxy},authentication:{references:[]}}];
 load();await flush();await document.emit('rmg:edit-target','lab');assert.equal($('device-proxy-auth').value,'keep');await submit();
 assert.deepEqual(calls.find(c=>c.path==='admin/target.save').params.config.proxy,proxy);
 assert(!$('change-dialog').open);await document.emit('rmg:edit-target','lab');
 $('device-proxy-auth').value='environment';await $('device-proxy-auth').fire('change');$('device-proxy-user').value='PROXY_USER';$('device-proxy-password').value='';
 await submit();assert($('device-error').textContent.includes('同时填写'));
 assert.equal(calls.filter(c=>c.path==='admin/target.save').length,2);
 $('device-proxy-password').value='PROXY_PASSWORD';await submit();
 const cfg=calls.filter(c=>c.path==='admin/target.save').at(-1).params.config;
 assert.deepEqual(cfg.proxy,{type:'socks5',host:'proxy.test',port:1080,username_env:'PROXY_USER',password_env:'PROXY_PASSWORD'});
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_switching_protocol_or_route_discards_hidden_new_passwords_and_no_ssh_route_is_sent_to_telnet():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();$('device-auth').value='agent';await $('device-auth').fire('change');
 $('device-route').value='jump';await $('device-route').fire('change');$('device-jump-host').value='jump.test';$('device-jump-password').value='MUST_CLEAR';
 $('device-protocol').value='telnet';await $('device-protocol').fire('change');
 assert.equal($('device-jump-password').value,'');assert.equal($('device-route-options').hidden,true);assert.equal($('device-jump-port').disabled,true);
 await submit();const cfg=calls.find(c=>c.path==='admin/target.save').params.config;assert.equal(cfg.jump,undefined);assert.equal(cfg.proxy,undefined);
 await document.emit('rmg:edit-target','lab');$('device-transfer-mode').value='custom';await $('device-transfer-mode').fire('change');$('device-transfer-password').value='CLEAR_TOO';
 $('device-transfer-mode').value='default';await $('device-transfer-mode').fire('change');assert.equal($('device-transfer-password').value,'');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_options_reject_bad_numbers_without_sending_and_mark_drafts_dirty():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();$('device-auth').value='agent';await $('device-auth').fire('change');
 $('device-cols').value='2.5';await $('device-cols').fire('input');await submit();
 assert.equal(calls.filter(c=>c.path==='admin/target.save').length,0);assert($('device-error').textContent.includes('终端列数'));
 $('device-cols').value='80';$('device-route').value='http';await $('device-route').fire('change');$('device-proxy-host').value='proxy.test';$('device-proxy-port').value='';
 await submit();assert.equal(calls.filter(c=>c.path==='admin/target.save').length,0);assert($('device-error').textContent.includes('代理端口'));
 assert.equal($('device-draft-status').hidden,false);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_unedited_empty_keys_and_null_transfer_overrides_are_preserved_but_auth_change_is_explicit():
    run_node(r"""
(async()=>{
 const cfg={protocol:'ssh',host:'lab.test',client_keys:[],ssh_config:[],passphrase_env:'MAIN_KEY',
   jump:{host:'jump.test',client_keys:[],passphrase_env:'JUMP_KEY',known_hosts:null,ssh_config:[]},
   transfer:{host:'files.test',username:null,port:null,password_ref:null,password_env:null,client_keys:[],passphrase_ref:null,passphrase_env:null,known_hosts:null,ssh_config:[]}};
 configState.targets=[{name:'lab',config:cfg,authentication:{references:[]}}];
 load();await flush();await document.emit('rmg:edit-target','lab');await submit();
 const after=calls.find(c=>c.path==='admin/target.save').params.config;
 assert.deepEqual(after.client_keys,[]);assert.equal(after.passphrase_env,'MAIN_KEY');
 assert.deepEqual(after.jump,cfg.jump);assert.deepEqual(after.transfer,cfg.transfer);
 await document.emit('rmg:edit-target','lab');$('device-transfer-auth').value='inherit';await $('device-transfer-auth').fire('change');await submit();
 const changed=calls.filter(c=>c.path==='admin/target.save').at(-1).params.config.transfer;
 for(const key of ['client_keys','password_ref','password_env','passphrase_ref','passphrase_env'])assert.equal(changed[key],undefined);
 assert.equal(changed.known_hosts,null);assert.deepEqual(changed.ssh_config,[]);
})().catch(e=>{console.error(e);process.exitCode=1});
""")



def test_new_password_defaults_to_encrypted_storage_without_preinitializing_vault():
    run_node(r"""
(async()=>{
 configState.vault={state:'unconfigured',configured:false,automatic_unlock:true,requires_passphrase:false};
 load();await flush();await newDevice();$('device-password').value='SYNTHETIC_DEVICE_PASSWORD';
 assert.equal($('device-remember-password').checked,true);
 await submit();
 const preview=calls.find(c=>c.path==='admin/target.save');
 assert.equal(preview.params.remember_password,true);assert.equal(preview.params.dry_run,true);
 assert(!calls.some(c=>c.path.startsWith('admin/vault.')),'Preview must not initialize a system vault');
 assert(!$('change-dialog').open);
 assert($('device-vault-hint').textContent.includes('系统密钥保护'));
 assert(calls.some(c=>c.path==='admin/target.save'&&!c.params.dry_run&&c.params.remember_password));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_locked_saved_password_can_be_preserved_while_editing_other_fields():
    run_node(r"""
(async()=>{
 const ref='vault:1234567890abcdef1234:opaque';
 configState.vault={state:'locked',configured:true,requires_passphrase:true};
 configState.targets=[{name:'lab',config:{host:'localhost',protocol:'ssh',password_ref:ref},authentication:{state:'locked',references:[{reference:ref,storage:'persistent',available:false,locked:true}]}}];
 load();await flush();await document.emit('rmg:edit-target','lab');await flush();
 assert($('device-password-status').textContent.includes('解锁一次'));$('device-timeout').value='25';
 await submit();
 const preview=calls.find(c=>c.path==='admin/target.save');
 assert.equal(preview.params.config.password_ref,ref);assert(!Object.hasOwn(preview.params,'password'));
 assert(!calls.some(c=>c.path.startsWith('admin/vault.')));
 assert(!$('change-dialog').open);assert.notEqual($('vault-dialog').open,true);
 assert(calls.some(c=>c.path==='admin/target.save'&&!c.params.dry_run&&c.params.config.password_ref===ref));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_canceling_vault_setup_keeps_form_secret_and_never_saves_target():
    run_node(r"""
(async()=>{
 configState.vault={state:'unconfigured',configured:false,automatic_unlock:false,requires_passphrase:true};
 load();await flush();await newDevice();$('device-password').value='KEEP_IN_DRAFT_ONLY';
 const saving=submit();await flush();assert.equal($('vault-dialog').open,true);
 await $('vault-dismiss').click();await saving;
 assert.equal($('device-password').value,'KEEP_IN_DRAFT_ONLY');
 assert(!calls.some(c=>c.path==='admin/target.save'||c.path.startsWith('admin/vault.')));
 assert.equal($('device-save').disabled,false);
 await document.emit('rmg:console-lock');assert.equal($('device-password').value,'');assert.equal($('vault-passphrase').value,'');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_one_vault_unlock_resumes_original_save_without_reentering_device_password():
    run_node(r"""
(async()=>{
 configState.vault={state:'locked',configured:true,backend:'passphrase',automatic_unlock:false,requires_passphrase:true};
 customApi=(path,method,params)=>{if(path==='admin/vault.unlock'){assert.deepEqual(structuredClone(params),{passphrase:'SYNTHETIC_VAULT_PASSWORD'});configState.vault.state='ready';return {state:'ready'};}};
 load();await flush();await newDevice();$('device-password').value='SYNTHETIC_DEVICE_PASSWORD';
 const saving=submit();await flush();assert.equal($('vault-dialog').open,true);
 $('vault-passphrase').value='SYNTHETIC_VAULT_PASSWORD';await $('vault-form').fire('submit');await saving;
 const preview=calls.find(c=>c.path==='admin/target.save');
 assert.equal(preview.params.password,'SYNTHETIC_DEVICE_PASSWORD');assert(!JSON.stringify(preview).includes('SYNTHETIC_VAULT_PASSWORD'));
 assert(!$('change-dialog').open);assert.equal($('vault-dialog').open,false);
 assert.equal(calls.filter(c=>c.path==='admin/target.save'&&!c.params.dry_run).length,1);
 assert.equal($('device-password').value,'');assert.equal($('vault-passphrase').value,'');
 assert.equal(calls.filter(c=>c.path==='admin/vault.unlock').length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_wrong_vault_password_leaves_original_save_pending_without_target_mutation():
    run_node(r"""
(async()=>{
 configState.vault={state:'locked',configured:true,requires_passphrase:true};
 customApi=(path)=>{if(path==='admin/vault.unlock')throw Object.assign(new Error('bad password'),{code:'invalid_passphrase'});};
 load();await flush();await newDevice();$('device-password').value='ORIGINAL_SECRET';
 const saving=submit();await flush();$('vault-passphrase').value='WRONG_VAULT_SECRET';await $('vault-form').fire('submit');
 assert.equal($('vault-dialog').open,true);assert($('vault-error').textContent.includes('不正确'));
 assert.equal($('vault-passphrase').value,'');assert(!calls.some(c=>c.path==='admin/target.save'));
 await $('vault-dismiss').click();await saving;assert.equal($('device-password').value,'ORIGINAL_SECRET');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_missing_gateway_password_does_not_offer_to_repair_a_working_login():
    run_node(r"""
(async()=>{
 const ref="memory:1234567890abcdef1234:old";
 configState.targets=[{name:"lab",config:{host:"terminal",transfer:{host:"files",
   jump:{host:"gateway",username:"relay",password_ref:ref}}},target_generation:"g",target_config_fingerprint:"cfg",
   file_endpoint:{available:true,host:"files"},password_endpoints:["login","transfer","transfer.jump"],
   authentication:{state:"missing",references:[{reference:ref,field:"transfer.jump.password_ref",available:false}]}}];
 load();await flush();await openDevice();
 const repair=findText(devicePane(),"button","更新文件跳板机密码");
 assert(repair);
 assert(!findText(devicePane(),"button","更新密码"));
 await repair.click();
 assert.equal($("device-password-address").textContent,"relay@gateway:22");
 assert.equal($("device-password-label").textContent,"文件跳板机密码");
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_file_login_repair_does_not_replace_an_inherited_authentication_source():
    run_node(r"""
(async()=>{
 const binding={target_generation:"g",target_config_fingerprint:"cfg"};
 const item={name:"lab",config:{host:"lab",password_env:"FROM_ENV",transfer:{username:"files"}},
   file_endpoint:{available:true,host:"lab",username:"files",port:22},password_endpoints:[],...binding};
 configState.targets=[item];
 load();await flush();await openDevice();
 const denied={target:"lab",code:"credential_missing",route:"target",...binding,resume:()=>assert.fail("no replay")};
 await document.emit("rmg:file-channel",denied);
 assert(!$("device-password-dialog").open);
 assert(!calls.some(c=>c.path.includes("target.password.")));
 assert.equal(dashboard.canPromptFilePassword(item,"target"),false);
 item.config={host:"lab",client_keys:["missing"],transfer:{host:"files"}};
 assert.equal(dashboard.canPromptFilePassword(item,"target"),false);
 item.password_endpoints=["transfer"];
 assert.equal(dashboard.canPromptFilePassword(item,"target"),false);
 item.config.transfer.client_keys=[];
 assert.equal(dashboard.canPromptFilePassword(item,"target"),true);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_file_repair_selects_the_actual_inherited_key_path_instead_of_a_new_password():
    run_node(r"""
(async()=>{
 const binding={target_generation:"g",target_config_fingerprint:"cfg"};
 const item={name:"lab",config:{protocol:"ssh",host:"lab",client_keys:["/missing/key"],transfer:{username:"files"}},
   file_endpoint:{available:true,host:"lab",username:"files",port:22},password_endpoints:[],...binding};
 configState.targets=[item];load();await flush();await openDevice();
 await document.emit("rmg:file-channel",{target:"lab",code:"credential_missing",route:"target",missingKey:true,...binding});
 assert(!$("device-password-dialog").open);
 assert.equal(document.activeElement.id,"device-keys");
 assert.equal($("device-keys").value,"/missing/key");
 assert(!calls.some(c=>c.path.includes("target.password.") || c.path==="admin/target.save"));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_unbound_or_retired_target_cannot_open_or_submit_a_password_edit():
    run_node(r"""
(async()=>{
 const item={name:"lab",config:{host:"lab"},password_endpoints:["login"],binding_state:"unavailable"};
 configState.targets=[item];load();await flush();await openDevice();
 assert(!dashboard.deviceCommands().some(c=>c.name.includes("密码")));
 Object.assign(item,{binding_state:"available",target_generation:"current",target_config_fingerprint:"cfg"});
 await dashboard.refreshAdmin();await openDevice();await deviceCommand("更新密码");
 assert($("device-password-dialog").open);
 $("device-password-remember").checked=false;
 $("device-password-new").value="SYNTHETIC";
 item.target_generation="replacement";
 await dashboard.refreshAdmin();
 await $("device-password-form").fire("submit");
 assert(!calls.some(c=>c.path.includes("target.password.")));
 assert.equal($("device-password-new").value,"");
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_password_commands_select_the_exact_endpoint_without_a_second_picker():
    run_node(r"""
(async()=>{
 configState.targets=[{name:"lab",config:{protocol:"telnet",host:"terminal",transfer:{
   host:"files",username:"u",jump:{host:"gateway",username:"hop"}}},target_generation:"g",
   target_config_fingerprint:"cfg",file_endpoint:{available:true,host:"files",username:"u",port:22},
   password_endpoints:["transfer","transfer.jump"]}];
 load();await flush();await openDevice();
 const commands=dashboard.deviceCommands().map(c=>c.name).filter(n=>n.includes("密码"));
 assert.deepEqual(Array.from(commands),["更新文件账号密码","更新文件跳板机密码"]);
 await deviceCommand("更新文件账号密码");
 assert.equal($("device-password-dialog").open,true);
 assert.equal($("device-password-address").textContent,"u@files:22");
 await $("device-password-close").click();
 await deviceCommand("更新文件跳板机密码");
 assert.equal($("device-password-address").textContent,"hop@gateway:22");
 assert(!calls.some(c=>c.path.includes('target.password.')));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_quick_password_update_can_remember_existing_memory_value_without_full_edit():
    run_node(r"""
(async()=>{
 const ref='memory:1234567890abcdef1234:device';
 configState.vault={state:'ready',configured:true,automatic_unlock:true};
 configState.targets=[{name:'lab',config:{host:'localhost',protocol:'ssh',password_ref:ref},authentication:{state:'ready',references:[{reference:ref,storage:'memory',available:true}]}}];
 Object.assign(configState.targets[0],{target_generation:'reviewed',target_config_fingerprint:'config-1'});
 configState.credential_revision='credential-version';
 let id,checks=0;
 customApi=(path,method,params)=>{
   if(path==='admin/target.password.save'){
     id=params.request_id;assert(id);
     assert.deepEqual(structuredClone(params), {name:'lab',expected_revision:'rev-1',expected_target_generation:'reviewed',
       expected_target_config_fingerprint:'config-1',expected_credential_revision:'credential-version',remember_password:true,dry_run:false,request_id:id});
     throw Object.assign(Error('lost'),{code:'manager_unreachable'});
   }
   if(path==='admin/target.password.status'){
     checks++;assert.deepEqual(structuredClone(params),{name:'lab',request_id:id});
     return {name:'lab',state:'succeeded',endpoint:'login',request_id:id,reviewed_revision:'rev-1',revision:'rev-2'};
   }
 };
 load();await flush();await openDevice();await deviceCommand('记住 / 更新密码');
 assert.equal($('device-password-dialog').open,true);assert.equal($('device-password-new').value,'');
 const label=()=>$('device-password-save').textContent;
 assert.equal(label(),'记住当前密码');
 $('device-password-remember').checked=false;await $('device-password-remember').fire('change');
 assert.equal(label(),'完成');
 $('device-password-new').value='SYNTHETIC';await $('device-password-new').fire('input');assert.equal(label(),'保存密码');
 $('device-password-new').value='';await $('device-password-new').fire('input');
 $('device-password-remember').checked=true;await $('device-password-remember').fire('change');
 assert.equal(label(),'记住当前密码');
 await $('device-password-form').fire('submit');
 assert.equal(calls.filter(c=>c.path==='admin/target.password.save').length,1);
 assert.equal(checks,1);
 assert(!calls.some(c=>c.path==='admin/target.save'));
 assert.equal($('device-password-dialog').open,false);assert(notices.some(n=>n.includes('已在本机记住 lab 的登录密码')));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_password_update_response_after_dismiss_does_not_close_new_editor():
    run_node(r"""
(async()=>{
 let resolveSave;
 const ref='memory:1234567890abcdef1234:device';
 configState.vault={state:'ready',configured:true};
 configState.targets=[{name:'lab',config:{host:'localhost',protocol:'ssh',password_ref:ref},authentication:{state:'ready',references:[{reference:ref,storage:'memory',available:true}]}}];
 Object.assign(configState.targets[0],{target_generation:"g",target_config_fingerprint:"cfg"});
 customApi=(path,method,params)=>{if(path==='admin/target.password.set')return new Promise(resolve=>{
   resolveSave=()=>resolve({state:'succeeded',name:'lab',request_id:params.request_id,endpoint:'login',reviewed_revision:'rev-1',revision:'rev-2'});
 });};
 load();await flush();await openDevice();await deviceCommand('记住 / 更新密码');
 $('device-password-new').value='FIRST_SECRET';const saving=$('device-password-form').fire('submit');await flush();
 await $('device-password-close').click();await openDevice();await deviceCommand('记住 / 更新密码');$('device-password-new').value='SECOND_SECRET';
 resolveSave({saved:true});await saving;
 assert.equal($('device-password-dialog').open,true);assert.equal($('device-password-new').value,'SECOND_SECRET');assert.equal(notices.length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_device_delete_carries_preview_plan_and_explicit_session_close_in_one_confirmation():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'localhost'}}];
 customApi=(path,method,params)=>{if(path==='admin/target.delete'){
  if(!params.dry_run){assert.equal(params.plan_id,'plan-123');assert.equal(params.close_sessions,true);configState.targets=[];}
  return {revision:'rev-1',can_delete:true,plan_id:'plan-123',history_counts:{jobs:2,tasks:1},closeable_sessions:[{id:'session-1'},{id:'session-2'}],blockers:[],diff:[]};
 }};
 load();await flush();await openDevice();await maintenanceAction('删除设备');
 assert.equal($('change-apply').textContent,'关闭 2 个终端并删除');assert.equal($('change-apply').disabled,false);
 assert(textTree($('change-summary')).includes('保留 3 条本地历史记录'));
 assert(!textTree($('change-summary')).includes('更换地址'));assert.equal(calls.filter(c=>c.path==='admin/target.delete'&&!c.params.dry_run).length,0);
 await $('change-apply').click();assert.equal(calls.filter(c=>c.path==='admin/target.delete'&&!c.params.dry_run).length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_device_delete_blocker_links_to_exact_test_without_deleting_or_canceling_it():
    run_node(r"""
(async()=>{
 const selected=[];document.addEventListener('rmg:select-test',e=>selected.push(e.detail.id));
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'localhost'}}];
 customApi=(path)=>{if(path==='admin/target.delete')return {revision:'rev-1',plan_id:'p',history_counts:{},closeable_sessions:[],blockers:[{kind:'test',id:'test-123',view:'testing',state:'unknown',title:'板卡测试结果待核实'}]};};
 load();await flush();await openDevice();await maintenanceAction('删除设备');
 assert.equal($('change-apply').disabled,true);assert(textTree($('change-summary')).includes('板卡测试结果待核实'));
 await findText($('change-summary'),'button','查看这项测试').click();await flush();
 assert.deepEqual(selected,['test-123']);assert.equal($('change-dialog').open,false);assert.equal($('page-heading').textContent,'执行记录');
 assert(!calls.some(c=>c.path.endsWith('/cancel')||c.path==='admin/target.delete'&&!c.params.dry_run));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_unknown_operation_delete_is_explicitly_acknowledged_without_extra_cleanup():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'localhost'}}];
 customApi=(path,method,params)=>{if(path==='admin/target.delete'){
  if(!params.dry_run){assert.equal(params.acknowledge_unknown,true);assert.equal(params.plan_id,'unknown-plan');configState.targets=[];}
  return {revision:'rev-1',can_delete:true,plan_id:'unknown-plan',history_counts:{operations:1},unknown_records:[{kind:'exec',id:'old-exec',view:'tasks'}],blockers:[]};
 }};
 load();await flush();await openDevice();await maintenanceAction('删除设备');
 assert(textTree($('change-summary')).includes('不会停止远端程序'));assert.equal($('change-apply').disabled,true);
 await $('change-apply').click();assert.equal(calls.filter(c=>c.path==='admin/target.delete'&&!c.params.dry_run).length,0);
 const ack=findElement($('change-summary'),v=>v.type==='checkbox');
 ack.checked=true;await ack.fire('change');assert.equal($('change-apply').disabled,false);
 ack.checked=false;await ack.fire('change');assert.equal($('change-apply').disabled,true);
 ack.checked=true;await ack.fire('change');
 await $('change-apply').click();assert.equal(calls.filter(c=>c.path==='admin/target.delete'&&!c.params.dry_run).length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_changed_delete_plan_refreshes_same_dialog_without_reapplying():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'localhost'}}];let checked=0;
 customApi=(path,method,params)=>{if(path==='admin/target.delete'){
  if(!params.dry_run)throw Object.assign(new Error('changed'),{code:'target_delete_plan_changed'});
  return {revision:'rev-1',plan_id:'plan-'+(++checked),can_delete:checked===1,blockers:checked>1?[{kind:'task',id:'new-task',view:'tasks'}]:[]};
 }};
 load();await flush();await openDevice();await maintenanceAction('删除设备');await $('change-apply').click();
 assert.equal(checked,2);assert.equal($('change-dialog').open,true);assert.equal($('change-apply').disabled,true);
 assert($('change-error').textContent.includes('已重新检查'));assert.equal(calls.filter(c=>c.path==='admin/target.delete'&&!c.params.dry_run).length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_retained_password_versions_are_folded_and_delete_exact_reference():
    run_node(r"""
(async()=>{
 configState.credential_revision='review-1';
 configState.credentials=[{name:'hash-name',display_name:'实验板',reference:'vault:old:exact',storage:'persistent',available:true,retained:true}];
 customApi=(path)=>{if(path==='admin/credential.delete'){configState.credentials=[];return {deleted:true};}};
 load();await flush();const folded=$('credential-list').children.find(n=>n.dataset.detailView?.startsWith('保留的旧密码'));
 assert(folded);assert(!context.window.rmgDetailViews.isOpen(folded));
 await context.window.rmgDetailViews.trigger(folded).click();assert(context.window.rmgDetailViews.isOpen(folded));
 assert(textTree(folded).includes('实验板'));assert(!textTree(folded).includes('hash-name'));
 await findText(folded,'button','删除').click();assert(!calls.some(c=>c.path==='admin/credential.delete'));
 confirmValue=true;await findText(folded,'button','删除').click();
 assert.deepEqual(calls.find(c=>c.path==='admin/credential.delete').params,{name:'vault:old:exact',confirmed:true,expected_revision:'review-1'});
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_system_protection_failure_offers_manual_setup_only_before_vault_exists():
    run_node(r"""
(async()=>{
 configState.vault={state:'unconfigured',configured:false,backend:'wsl_dpapi',automatic_unlock:true};
 customApi=(path,method,params)=>{
  if(path==='admin/target.save'&&!params.dry_run&&!configState.vault.configured)throw Object.assign(new Error('OS unavailable'),{code:'credential_store_unavailable'});
  if(path==='admin/vault.setup'){assert.equal(params.passphrase,'MANUAL_VAULT_SECRET');configState.vault={state:'ready',configured:true,backend:'passphrase',requires_passphrase:true};return configState.vault;}
 };
 load();await flush();await newDevice();$('device-password').value='DEVICE_SECRET';await submit();
 const fallback=findText($('device-error'),'button','改用凭据库密码并继续');assert(fallback);
 const switching=fallback.click();await flush();assert.equal($('vault-passphrase-field').hidden,false);
 $('vault-passphrase').value='MANUAL_VAULT_SECRET';$('vault-confirm').value='MANUAL_VAULT_SECRET';await $('vault-form').fire('submit');await switching;
 assert(!$('change-dialog').open);assert.equal(calls.filter(c=>c.path==='admin/target.save'&&!c.params.dry_run).length,2);
 assert.equal(configState.targets.length,1);
 assert.equal(calls.filter(c=>c.path==='admin/target.save'&&c.params.dry_run).length,2);assert.equal($('vault-use-passphrase').hidden,true);
 assert(!calls.filter(c=>c.path==='admin/target.save').some(c=>JSON.stringify(c).includes('MANUAL_VAULT_SECRET')));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_configured_system_vault_failure_never_offers_replacement_vault():
    run_node(r"""
(async()=>{
 configState.vault={state:'ready',configured:true,backend:'dpapi',automatic_unlock:true};
 customApi=(path,method,params)=>{if(path==='admin/target.save'&&!params.dry_run)throw Object.assign(new Error('OS unavailable'),{code:'credential_store_unavailable'});};
 load();await flush();await newDevice();$('device-password').value='DEVICE_SECRET';await submit();
 assert(!findText($('device-error'),'button','改用凭据库密码并继续'));assert.equal($('vault-use-passphrase').hidden,true);
 assert(!calls.some(c=>c.path==='admin/vault.setup'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_delete_operation_blocker_opens_exact_local_log_without_running_commands():
    run_node(r"""
(async()=>{
 const selected=[];dashboard.selectOperation=async(id,label)=>selected.push({id,label});
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'localhost'}}];
 customApi=(path)=>{if(path==='admin/target.delete')return {revision:'rev-1',plan_id:'p',blockers:[{kind:'exec',id:'operation-id',operation_id:'operation-id',view:'tasks',state:'running'}]};};
 load();await flush();await openDevice();await maintenanceAction('删除设备');await findText($('change-summary'),'button','查看相关任务').click();
 assert.equal(selected.length,1);assert.equal(selected[0].id,'operation-id');assert.equal($('change-dialog').open,false);
 assert(!calls.some(c=>c.path==='admin/target.delete'&&!c.params.dry_run));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_unavailable_existing_system_vault_retries_unlock_without_reinitializing():
    run_node(r"""
(async()=>{
 configState.vault={state:'unavailable',configured:true,backend:'dpapi',automatic_unlock:true};
 customApi=(path)=>{if(path==='admin/vault.unlock'){configState.vault.state='ready';return configState.vault;}};
 load();await flush();assert.equal($('vault-manage').textContent,'重试解锁');assert.equal($('vault-use-passphrase').hidden,true);
 const managing=$('vault-manage').click();await flush();assert.equal($('vault-passphrase-field').hidden,true);
 await $('vault-form').fire('submit');await managing;
 assert.equal(calls.filter(c=>c.path==='admin/vault.unlock').length,1);assert(!calls.some(c=>c.path==='admin/vault.setup'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_new_telnet_defaults_to_direct_terminal_with_no_hidden_credentials_sent():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();$('device-password').value='OLD_SSH_SECRET';
 $('device-protocol').value='telnet';await $('device-protocol').fire('change');
 assert.equal($('telnet-login-mode').value,'none');assert.equal($('device-password').value,'');assert.equal($('device-username').value,'');
 for(const id of ['device-username','device-password','device-auth','device-remember-password'])assert.equal($(id).disabled,true);
 for(const id of ['device-username-field','device-password-field','device-auth-label','device-remember-password-field'])assert.equal($(id).hidden,true);
 assert($('telnet-login-advice').textContent.includes('不自动发送'));
 // Even unexpected hidden values must never become an automatic login.
 $('device-username').value='root';$('device-password').value='HIDDEN_SECRET';await submit();
 const request=calls.find(c=>c.path==='admin/target.save').params;
 assert.equal(request.password,undefined);assert.equal(request.remember_password,false);assert.equal(request.config.username,undefined);
 assert.equal(request.config.password_ref,undefined);assert.equal(request.config.password_env,undefined);assert.equal(request.config.login_flow,undefined);
 assert.deepEqual(request.config.login_steps,[]);assert(!JSON.stringify(request).includes('root'));assert(!JSON.stringify(request).includes('HIDDEN_SECRET'));
 assert(!calls.some(c=>c.path.startsWith('admin/vault.')||c.path.endsWith('/connection-test')));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_edit_direct_telnet_drops_expired_unused_password_instead_of_blocking_save():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'localhost',username:'root',password_ref:'memory:old:expired',login_steps:[]},authentication:{state:'missing',references:[{reference:'memory:old:expired',storage:'memory',available:false}]}}];
 load();await flush();assert(!findText(devicePane(),'button','更新密码'));await document.emit('rmg:edit-target','lab');assert.equal($('telnet-login-mode').value,'none');await submit();
 const request=calls.find(c=>c.path==='admin/target.save').params;
 assert.equal(request.password,undefined);assert.equal(request.config.password_ref,undefined);assert.equal(request.config.username,undefined);
 assert.deepEqual(request.config.login_steps,[]);assert.equal($('change-dialog').open,true);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_switching_custom_telnet_to_direct_preserves_only_independent_transfer_authentication():
    run_node(r"""
(async()=>{
 const transfer='vault:1234567890abcdef1234:transfer';
 configState.vault={state:'ready',configured:true};
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'localhost',username:'root',password_env:'OLD_MAIN_PASSWORD',passphrase_env:'OLD_KEY_SECRET',
  login_flow:{start:'login',steps:[{id:'login',expect:'login:',send:'root',next:'password'},{id:'password',expect:'password:',send_env:'OLD_MAIN_PASSWORD',finish:true}]},
  transfer:{host:'files.test',port:2222,username:'file-user',password_ref:transfer}},authentication:{state:'ready',references:[{reference:transfer,storage:'persistent',available:true}]}}];
 load();await flush();await document.emit('rmg:edit-target','lab');assert.equal($('telnet-login-mode').value,'advanced');
 $('telnet-login-mode').value='none';await $('telnet-login-mode').fire('change');
 assert.equal($('device-transfer-remember-field').hidden,false);await submit();
 const request=calls.find(c=>c.path==='admin/target.save').params;
 assert.equal(request.config.username,undefined);assert.equal(request.config.password_env,undefined);assert.equal(request.config.passphrase_env,undefined);assert.equal(request.config.login_flow,undefined);
 assert.deepEqual(request.config.login_steps,[]);assert.equal(request.config.transfer.password_ref,transfer);assert.equal(request.config.transfer.username,'file-user');assert.equal(request.config.transfer.port,2222);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_telnet_password_only_sends_one_password_step_and_no_username():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();$('device-protocol').value='telnet';await $('device-protocol').fire('change');
 $('telnet-login-mode').value='password';await $('telnet-login-mode').fire('change');$('device-username').value='SHOULD_NOT_SEND';$('device-password').value='ONLY_PASSWORD';
 assert.equal($('device-username').disabled,true);assert.equal($('device-password').disabled,false);assert.equal($('telnet-user-prompt').disabled,true);await submit();
 const request=calls.find(c=>c.path==='admin/target.save').params;
 assert.equal(request.password,'ONLY_PASSWORD');assert.equal(request.config.username,undefined);assert.equal(request.config.login_steps.length,1);
 assert.equal(request.config.login_steps[0].send_ref,'__device_password__');assert(!JSON.stringify(request).includes('SHOULD_NOT_SEND'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_direct_telnet_can_save_separate_transfer_password_without_enabling_terminal_login():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();$('device-protocol').value='telnet';await $('device-protocol').fire('change');
 $('device-transfer-mode').value='custom';await $('device-transfer-mode').fire('change');
 $('device-transfer-host').value='files.test';$('device-transfer-user').value='file-user';$('device-transfer-auth').value='password';await $('device-transfer-auth').fire('change');$('device-transfer-password').value='TRANSFER_ONLY';
 assert.equal($('device-remember-password').disabled,true);assert.equal($('device-transfer-remember-password').disabled,false);await submit();
 const request=calls.find(c=>c.path==='admin/target.save').params;
 assert.equal(request.password,undefined);assert.equal(request.config.username,undefined);assert.equal(request.config.password_ref,undefined);assert.deepEqual(request.config.login_steps,[]);
 assert.deepEqual(request.connection_passwords,{transfer:'TRANSFER_ONLY'});assert.equal(request.remember_password,true);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_delete_preview_explains_local_cleanup_and_retained_shared_resources():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'localhost'}}];
 customApi=path=>path==='admin/target.delete'?{revision:'rev-1',can_delete:true,plan_id:'p',blockers:[],closeable_sessions:[{id:'s'}],cleanup_preview:{connections:[{id:'s'}],files:{eligible_count:3,eligible_bytes:2048},retained:[{kind:'history',message:'历史结果和去重记录保留，防止重复执行。'},{kind:'config_backups',message:'配置备份及其凭据、主机指纹保留，供恢复配置和共享设备使用。'},{kind:'remote_services',message:'远端业务与 Helper 文件保留，不停止共享服务。'}]}}:undefined;
 load();await flush();await openDevice();await maintenanceAction('删除设备');
 const text=textTree($('change-summary'));assert(text.includes('关闭 1 个本地连接'));assert(text.includes('清理 3 个'));assert(text.includes('2.0 KiB'));
 assert(text.includes('去重'));assert(text.includes('配置备份及其凭据'));assert(text.includes('远端业务与 Helper'));
 assert.equal($('change-apply').textContent,'关闭 1 个终端并删除');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_partial_cleanup_keeps_device_and_offers_same_dialog_retry_without_false_success():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'localhost'}}];let applied=0;
 customApi=(path,method,params)=>{if(path==='admin/target.delete'){
  if(!params.dry_run && ++applied===1)throw Object.assign(new Error('cleanup incomplete'),{code:'target_cleanup_incomplete',details:{removed:false,cleanup:{local_complete:false,closed_connections:[{id:'s'}],files:{deleted_count:2}},errors:[{kind:'file',message:'临时文件仍被占用，请关闭后重试。'}]}});
  if(!params.dry_run){configState.targets=[];return {removed:true,cleanup:{local_complete:true},unknown_records:[{id:'old'}]};}
  return {revision:'rev-1',can_delete:true,plan_id:'p',blockers:[],closeable_sessions:[]};
 }};
 load();await flush();await openDevice();await maintenanceAction('删除设备');await $('change-apply').click();
 assert.equal(configState.targets.length,1);assert.equal($('change-dialog').open,true);assert.equal($('change-apply').disabled,true);
 assert(textTree($('change-error')).includes('设备尚未删除'));assert(textTree($('change-error')).includes('已清理 2 个'));assert.equal($('device-feedback').textContent,'');
 await findText($('change-error'),'button','重新检查并继续删除').click();assert.equal(applied,1);assert.equal($('change-apply').disabled,false);
 await $('change-apply').click();assert.equal(applied,2);assert.equal(configState.targets.length,0);
 assert($('device-feedback').textContent.includes('本地连接和临时资源已清理'));assert($('device-feedback').textContent.includes('远端状态未核实'));assert($('device-feedback').textContent.includes('未停止远端程序'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_inflight_device_operation_is_not_presented_as_a_historical_task():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'localhost'}}];
 customApi=path=>path==='admin/target.delete'?{revision:'rev-1',plan_id:'p',blockers:[{kind:'remote_operation',method:'file.list',state:'running',activity:'read',view:'files',message:'正在读取目录，请等待完成。'}]}:undefined;
 load();await flush();await openDevice();await maintenanceAction('删除设备');
 assert.equal($('change-apply').disabled,true);assert(textTree($('change-summary')).includes('设备操作正在进行'));
 assert(textTree($('change-summary')).includes('无需清理历史任务'));assert(!findText($('change-summary'),'button','查看相关任务'));
 assert(findText($('change-summary'),'button','重新检查删除条件'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_workflow_records_open_in_unified_history_and_restore_page_on_return():
    activity_path = json.dumps(str(SCRIPT.with_name("device-activities.js")))
    run_node(r"""
(async()=>{
  Element.prototype.after=function(){};
  Element.prototype.add=function(option){this.append(option);};
  context.Option=function(label,value){const option=new Element('option');option.textContent=label;option.value=value;return option;};
  context.getComputedStyle=()=>({overflowY:'auto'});
  context.window.scrollY=0;
  $('device-activities').hidden=true;
  let current={view:'sessions',pane:''};
  async function navigate(view,{pane=''}={}){
    await document.emit('rmg:before-view-change',current);
    current={view,pane};
    await document.emit('rmg:view-changed',current);
    return true;
  }
  const searchRequests=[];
  dashboard.api=async path=>{
    const query=new URLSearchParams(path.split('?')[1]);searchRequests.push(query);
    const items=query.get('kind')!=='workflow'?[]:query.get('offset')==='25'
      ?[{id:'old-local-run',kind:'workflow',label:'本地编译',state:'failed',workflow_deleted:true,
          workflow_issue:{step_number:2,state:'failed'},targets:[]}]
      :[{id:'remote-run',kind:'workflow',label:'部署',state:'waiting',
          workflow_conflict:{step_number:1,step_id:'upload'}}];
    return {items,total:50,next_offset:query.get('offset')==='25'?null:25};
  };
  vm.runInNewContext(fs.readFileSync(require('node:path').join(require('node:path').dirname(ACTIVITY_SCRIPT_PATH),'help.js'),'utf8'),context);
  vm.runInNewContext(fs.readFileSync(ACTIVITY_SCRIPT_PATH,'utf8'),context);
  context.window.rmgDeviceActivities({dashboard,node:(tag,text,cls)=>Object.assign(new Element(tag),{textContent:text||'',className:cls||''}),
    button:(label,handler)=>{const control=new Element('button');control.textContent=label;control.addEventListener('click',handler);return control;},
    targets:()=>[{name:'lab',target_generation:'lab-identity'}],selectedTarget:()=>null,navigate,timestamp:()=>'时间'});
  await navigate('tasks',{pane:'activity'});await flush();
  $('activity-kind').value='workflow';
  $('activity-target').value=JSON.stringify(['lab','lab-identity']);
  $('activity-query').value='旧筛选';
  await navigate('operations');
  await document.emit('rmg:open-activity-records',{kind:'workflow'});await flush();
  assert.deepEqual(current,{view:'tasks',pane:'activity'});
  assert.equal(searchRequests.at(-1).get('kind'),'workflow');
  assert.equal(searchRequests.at(-1).get('offset'),'0');
  assert.equal(searchRequests.at(-1).has('target'),false);
  assert.equal(searchRequests.at(-1).has('query'),false);
  const selected=[];
  document.addEventListener('rmg:select-workflow-run',e=>selected.push(JSON.parse(JSON.stringify(e.detail))));
  await findText($('activity-list'),'button','处理同名文件').click();
  assert.deepEqual(selected[0],{id:'remote-run',fromRecords:true,stepId:'upload'});
  await navigate('tasks',{pane:'activity'});await flush();
  $('activity-query').value='本地编译';
  await $('activity-next').click();await flush();
  assert(textTree($('activity-list')).includes('工作流已删除'));
  assert(textTree($('activity-list')).includes('第 2 步'));
  await findText($('activity-list'),'button','查看运行').click();
  assert.equal(selected[1].id,'old-local-run');
  await navigate('tasks',{pane:'activity'});await flush();
  assert.equal(searchRequests.at(-1).get('offset'),'25');
  assert.equal(searchRequests.at(-1).get('query'),'本地编译');
  assert.equal(searchRequests.at(-1).get('kind'),'workflow');
})().catch(error=>{console.error(error);process.exitCode=1});
""".replace("ACTIVITY_SCRIPT_PATH", activity_path))
