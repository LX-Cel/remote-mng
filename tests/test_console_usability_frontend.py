"""Exercise the shipped console script's device journeys without remote hosts."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


NODE = shutil.which("node")
SCRIPT = Path(__file__).parents[1] / "src/remote_mng/assets/dashboard/console.js"
pytestmark = pytest.mark.skipif(not NODE, reason="Node is required for console interaction checks")

HARNESS = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const {webcrypto} = require('node:crypto');
class Element {
  constructor(tag, id='') { this.tagName=tag; this.id=id; this.children=[]; this.handlers={}; this.hidden=false; this.disabled=false; this.textContent=''; this._value=''; this.type=''; this.classList={toggle(){}}; }
  get value() { return this._value; }
  set value(value) { const str=String(value); this._value=this.tagName==='select' && !this.options.some(o=>o.value===str) ? '' : str; }
  get options() { return this.children.filter(c=>c.tagName==='option'); }
  append(...items) { this.children.push(...items); if(this.tagName==='select' && !this.options.some(o=>o.value===this._value))this._value=this.options[0]?.value||''; }
  replaceChildren(...items) { this.children=[]; this._value=this.tagName==='select'?'':this._value; this.append(...items); }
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
const selectIds=new Set(['manage-target','session-target','session-profile']);
const elements=new Map();
const document={handlers:{}, activeElement:null,
 getElementById(id){if(!elements.has(id))elements.set(id,new Element(selectIds.has(id)?'select':'div',id));return elements.get(id);},
 createElement(tag){return new Element(tag);}, createTextNode(text){const n=new Element('text');n.textContent=text;return n;},
 querySelectorAll(){return [];}, addEventListener(event,handler){(this.handlers[event] ||= []).push(handler);},
 dispatchEvent(event){for(const handler of this.handlers[event.type]||[])handler(event);return !event.defaultPrevented;},
 async emit(event,detail){for(const handler of this.handlers[event]||[])await handler({detail});}};
const $=id=>document.getElementById(id);
const calls=[]; const notices=[];
let configState={revision:'rev-1',targets:[],profiles:[],operation_templates:[],credentials:[],settings:{},paths:{},diagnostics:{checks:[]}};
let customApi=null, confirmValue=false;
async function api(path,method='GET',params={}) {
 calls.push({path,method,params:structuredClone(params)});
 if(customApi){const custom=customApi(path,method,params);if(custom!==undefined)return custom;}
 if(path==='admin')return structuredClone(configState);
 if(path==='admin/target.save'){
   const config=structuredClone(params.config); if(params.password)config.password_ref='memory:1234567890abcdef1234:device-auto';
   for(const endpoint of Object.keys(params.connection_passwords||{})) { config[endpoint].password_ref='memory:1234567890abcdef1234:'+endpoint; config[endpoint].password_env=null; }
   for(const steps of [config.login_steps,config.login_flow?.steps])for(const step of steps||[])if(step.send_ref==='__device_password__')step.send_ref=config.password_ref;
   const result={name:params.name,revision:configState.revision,dry_run:params.dry_run,config,diff:[{field:'targets.'+params.name}]};
   if(!params.dry_run){configState={...configState,revision:'rev-2',targets:[{name:params.name,config,authentication:{state:'ready',references:config.password_ref?[{reference:config.password_ref,available:true}]:[]}}]};result.revision='rev-2';}
   return result;
 }
 if(path.endsWith('/check'))return {connection:{connected:true},checks:[],checked_at:1};
 throw Error('Unexpected route '+path);
}
const dashboard={api,confirm:async()=>confirmValue,notice:value=>notices.push(value),hasToken:()=>true,refreshOverview:async()=>{}};
const windowEvents={};
const scrollCalls=[],elementScrollCalls=[];
const context={document,window:{rmgDashboard:dashboard,scrollTo(options){scrollCalls.push(structuredClone(options));},addEventListener(name,fn){(windowEvents[name]||=[]).push(fn);}},crypto:webcrypto,structuredClone,Date,Map,Set,URL,URLSearchParams,
 CustomEvent:class{constructor(type,{detail,cancelable=false}){this.type=type;this.detail=detail;this.cancelable=cancelable;}preventDefault(){if(this.cancelable)this.defaultPrevented=true;}},
 RmgTerminalText:{createView:element=>({reset:(value='')=>{element.textContent=value;},write:value=>{element.textContent+=value;},breakStream:value=>{element.textContent+=value;}})},
 queueMicrotask,setInterval(){},setTimeout,confirm:()=>confirmValue,Blob,console};
function textTree(node){return node.textContent+node.children.map(textTree).join('');}
function findText(node,tag,text){if(node.tagName===tag&&node.textContent===text)return node;for(const c of node.children){const found=findText(c,tag,text);if(found)return found;}}
async function flush(){for(let i=0;i<6;i++)await new Promise(setImmediate);}
function load(){vm.runInNewContext(fs.readFileSync(SCRIPT_PATH,'utf8'),context);}
async function submit(test=false){const button=$(test?'device-test-saved':'device-save');await $('device-form').fire('submit',{submitter:button});}
async function newDevice(){await $('add-device').click();$('device-name').value='lab';$('device-host').value='127.0.0.1';$('device-username').value='tester';}
"""


def run_node(script):
    source = HARNESS.replace("SCRIPT_PATH", json.dumps(str(SCRIPT))) + script
    completed = subprocess.run([NODE, "-e", source], capture_output=True, text=True, timeout=20)
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_navigation_starts_at_document_top_without_scrolling_the_focused_heading():
    run_node(r"""
(async()=>{
 load();await flush();scrollCalls.length=0;elementScrollCalls.length=0;
 for(const view of ['devices','sessions','overview','sessions','devices']){
   const count=scrollCalls.length;
   await document.emit('rmg:navigate',view);await flush();
   assert.equal(scrollCalls.length,count+1,'A changed view must reset the document scroll');
   assert.deepEqual(scrollCalls.at(-1),{top:0,left:0,behavior:'instant'});
   assert.equal(document.activeElement,$('page-heading'));
   assert.equal($('page-heading').focusOptions.preventScroll,true);
 }
 assert.equal(elementScrollCalls.length,0,'Focusing the page heading must not hide part of the topbar');
 const count=scrollCalls.length;await document.emit('rmg:navigate','devices');await flush();
 assert.equal(scrollCalls.length,count,'Refreshing the current view must preserve its scroll');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_overview_reuses_device_diagnostics_and_keeps_original_evidence_collapsed():
    run_node(r"""
const known={name:'connection',state:'fail',message:'Connection could not be verified',advice:'Check the recorded failure stage and recovery actions before retrying.',diagnostic:{stage:'authentication',business_input:'not_sent'}};
const unknown={name:'new_device_probe',state:'fail',message:'Firmware X-17 refused probe',advice:'Review vendor trace',diagnostic:{stage:'vendor_probe',vendor_code:'X-17'}};
const targets=[{name:'known',host:'known.test',inspection:{state:'needs_attention',checks:[known]}},{name:'unknown',host:'unknown.test',inspection:{state:'needs_attention',checks:[unknown]}}];
const attention=targets.map(target=>{const check=target.inspection.checks[0];return {target:target.name,state:'needs_attention',message:check.message,advice:check.advice,evidence:check.diagnostic};});
attention.push({target:'known',task_id:'task-one',state:'failed',message:known.message});
context.location={hash:'#token=fixture',pathname:'/ui/',search:''};
context.history={replaceState(){}};context.sessionStorage={setItem(){},getItem(){return 'fixture';}};
context.fetch=async path=>({ok:true,json:async()=>({ok:true,result:path.endsWith('/overview')?{server:{version:'test'},targets,attention,tasks:[],sessions:[],operations:[]}:path.endsWith('/admin')?configState:{installation:{},history:[]}})});
function visibleText(node){return node.tagName==='details'&&!node.open?'':node.textContent+node.children.map(visibleText).join('');}
(async()=>{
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
 const checkDetails=$('targets').children[0].children.find(node=>node.tagName==='details');checkDetails.open=true;
 assert(visibleText(checkDetails).includes('设备未接受登录认证'));
 assert(!visibleText(checkDetails).includes(known.message));
 assert(textTree(checkDetails).includes(known.message));
 assert(!visibleText(checkDetails).includes('已成功连接'));
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("APP_PATH", json.dumps(str(SCRIPT.with_name("app.js")))))


def test_password_preview_cancel_and_save_test_only_connect_after_confirm():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();$('device-password').value='PRIVATE_PASSWORD';
 await submit(true);
 assert.equal($('change-dialog').open,true);
 assert.equal($('device-password').value,'');
 assert(!textTree($('change-summary')).includes('PRIVATE_PASSWORD'));
 assert(!textTree($('change-preview')).includes('PRIVATE_PASSWORD'));
 assert.equal(calls.filter(c=>c.path.endsWith('/check')).length,0);
 assert.equal(calls.filter(c=>c.path==='admin/target.save'&&!c.params.dry_run).length,0);
 await $('change-cancel').click();
 assert.equal(configState.targets.length,0);
 $('device-password').value='PRIVATE_PASSWORD';await submit(true);await $('change-apply').click();
 const actions=calls.filter(c=>c.method==='POST');
 assert.deepEqual(actions.map(c=>c.path),['admin/target.save','admin/target.save','admin/target.save','targets/lab/check']);
 assert.equal(actions[1].params.dry_run,true);assert.equal(actions[2].params.dry_run,false);
 assert.equal(configState.targets[0].name,'lab');assert.equal($('device-editor-panel').hidden,true);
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
 assert($('device-password').placeholder.includes('已失效'));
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
 const device=name=>({name,config:{protocol:'ssh',host:name+'.test'},authentication:{state:'ready'}});
 configState.targets=[device('first')];load();await flush();
 let resolve;customApi=path=>path==='admin'?new Promise(r=>{resolve=r;}):undefined;
 const refresh=$('refresh-admin').click();await flush();
 const prepare=document.emit('rmg:terminal-target','second');await flush();
 resolve({...configState,targets:[device('first'),device('second')]});await refresh;await prepare;await flush();
 assert.equal($('session-target').value,'second');
 assert.equal(calls.filter(c=>c.path==='admin').length,2);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_late_connection_result_never_relabels_a_different_device_and_telnet_has_no_ssh_fingerprint_action():
    run_node(r"""
(async()=>{
 configState.targets=['first','second'].map(name=>({name,config:{protocol:'telnet',host:name+'.test'},authentication:{state:'ready'}}));
 load();await flush();let firstResolve,secondResolve;
 customApi=path=>path==='targets/first/check'?new Promise(r=>{firstResolve=r;}):path==='targets/second/check'?new Promise(r=>{secondResolve=r;}):undefined;
 const cards=$('device-list').children;
 const first=findText(cards[0],'button','测试连接').click();await flush();
 const second=findText(cards[1],'button','测试连接').click();await flush();
 firstResolve({connection:{connected:true},checks:[]});await first;
 assert(!textTree($('device-action-result')).includes('设备检查 · first'));
 secondResolve({connection:{connected:false},checks:[{name:'connection',state:'fail',message:'Connection could not be verified',diagnostic:{stage:'tcp'}}]});await second;
 const text=textTree($('device-action-result'));
 assert(text.includes('设备检查 · second'));assert(text.includes('网络连接未建立'));
 assert(!findText($('device-action-result'),'button','核对服务器指纹'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_hidden_or_locked_password_fields_are_cleared_and_accessible_toggle_tracks_state():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();$('device-password').value='PRIVATE';
 await $('device-password-toggle').click();assert.equal($('device-password').type,'text');
 assert.equal($('device-password-toggle').getAttribute('aria-label'),'隐藏密码');
 $('device-auth').value='key';await $('device-auth').fire('change');assert.equal($('device-password').value,'');
 $('device-password').value='PRIVATE';await $('logout').click();assert.equal($('device-password').value,'');
 assert.equal($('device-editor-panel').hidden,true);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_late_preview_response_after_lock_cannot_reopen_password_confirmation():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();$('device-password').value='PRIVATE';
 let resolve;customApi=path=>path==='admin/target.save'?new Promise(r=>{resolve=r;}):undefined;
 const submission=submit();await flush();await $('logout').click();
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
(async()=>{load();await flush();$('settings-log-limit').value='12';await $('refresh-admin').click();assert.equal($('settings-log-limit').value,'12');await newDevice();$('device-auth').value='key';await submit();assert.equal(calls.filter(c=>c.path==='admin/target.save').length,0);assert($('device-error').textContent.includes('私钥文件路径'));assert.equal(document.activeElement,$('device-keys'));})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_navigation_restores_url_and_rejects_leaving_an_unsaved_device():
    run_node(r"""
(async()=>{const location={href:'http://localhost/ui/?view=devices'};context.window.location=location;context.window.history={pushState:(s,t,url)=>{location.href=String(url);},replaceState:(s,t,url)=>{location.href=String(url);}};load();await flush();assert.equal($('page-heading').textContent,'设备');await newDevice();await document.emit('rmg:navigate','tasks');assert.equal(new URL(location.href).searchParams.get('view'),'devices');confirmValue=true;await document.emit('rmg:navigate','tasks');assert.equal(new URL(location.href).searchParams.get('view'),'tasks');location.href='http://localhost/ui/?view=devices';for(const callback of windowEvents.popstate)callback();await flush();assert.equal($('page-heading').textContent,'设备');assert.equal($('device-name').value,'lab');})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_selecting_linked_terminal_drops_late_previous_session_and_polls_new_one():
    run_node(r"""
(async()=>{load();await flush();let resolve;customApi=path=>{if(path==='sessions/old')return new Promise(r=>resolve=r);if(path==='sessions/new')return {id:'new',target:'linked-device',state:'open'};if(path.startsWith('logs?'))return {data:'NEW_SESSION_OUTPUT',next_offset:18};};const first=document.emit('rmg:select-session',{id:'old'});await flush();await document.emit('rmg:select-session',{id:'new'});resolve({id:'old',target:'old-device',state:'open'});await first;await flush();assert.equal($('session-title').textContent,'linked-device · 终端');assert.equal($('session-output').textContent,'NEW_SESSION_OUTPUT');assert.equal(calls.filter(c=>c.path==='sessions/new').length,1);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_saved_device_is_visible_after_conflicting_filters_and_has_one_success_notice():
    run_node(r"""
(async()=>{load();await flush();$('device-search').value='old-telnet';$('device-protocol-filter').value='telnet';await newDevice();$('device-password').value='PRIVATE';await submit();assert.equal($('change-apply').textContent,'保存设备');assert($('change-description').textContent.includes('暂不连接'));await $('change-apply').click();assert.equal($('device-search').value,'');assert.equal($('device-protocol-filter').value,'all');assert(textTree($('device-list')).includes('lab'));assert.equal(document.activeElement.dataset.deviceName,'lab');assert.equal(notices.filter(value=>value==='已保存设备 lab。').length,1);assert.equal($('device-feedback').textContent,'');assert.equal(calls.filter(c=>c.path.endsWith('/check')).length,0);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_save_and_check_preview_names_connection_action_before_confirmation():
    run_node(r"""
(async()=>{load();await flush();await newDevice();$('device-password').value='PRIVATE';await submit(true);assert.equal($('change-apply').textContent,'保存并测试连接');assert($('change-description').textContent.includes('测试此设备'));assert.equal(calls.filter(c=>c.path.endsWith('/check')).length,0);await $('change-apply').click();assert.equal(calls.filter(c=>c.path.endsWith('/check')).length,1);assert.equal(notices.filter(value=>value==='已保存设备 lab。').length,0);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_late_navigation_confirmation_cannot_override_a_newer_navigation():
    run_node(r"""
(async()=>{
 let accept;dashboard.confirm=()=>new Promise(resolve=>{accept=resolve;});
 load();await flush();await document.emit('rmg:navigate','devices');await newDevice();
 const old=document.emit('rmg:navigate','tasks');await flush();
 await document.emit('rmg:navigate','devices');accept(true);await old;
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


def test_old_apply_response_cannot_close_a_new_device_preview():
    run_node(r"""
(async()=>{
 load();await flush();await newDevice();$('device-password').value='PRIVATE';await submit();
 let applied;customApi=(path,method,params)=>path==='admin/target.save'&&!params.dry_run?new Promise(resolve=>{applied=resolve;}):undefined;
 const first=$('change-apply').click();await flush();await $('change-dismiss').click();
 $('device-host').value='newer-device.test';$('device-password').value='NEW_PRIVATE';await submit();assert.equal($('change-dialog').open,true);
 applied({name:'lab',revision:'rev-2'});await first;await flush();
 assert.equal($('change-dialog').open,true);assert.equal($('device-host').value,'newer-device.test');
 assert.equal(notices.filter(value=>value==='已保存设备 lab。').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_terminal_confirmation_cannot_follow_a_changed_session_or_controller():
    run_node(r"""
(async()=>{
 let accept,controller='agent';dashboard.confirm=()=>new Promise(resolve=>{accept=resolve;});
 customApi=(path)=>{
  if(path==='sessions/first'||path==='sessions/second')return {id:path.split('/')[1],target:'lab',state:'open',controller,control_state:'owned',owned_by_requester:controller==='self'};
  if(path.startsWith('logs?'))return {data:'',next_offset:0};
  if(path.endsWith('/release')||path.endsWith('/claim')||path.endsWith('/close'))return {};
 };
 load();await flush();await document.emit('rmg:select-session',{id:'first'});
 const claim=$('session-claim').click();await flush();controller='other-page';await $('refresh-sessions').click();accept(true);await claim;
 assert.equal(calls.filter(call=>call.path.endsWith('/claim')).length,0);
 controller='self';await $('refresh-sessions').click();
 const close=$('session-close').click();await flush();await document.emit('rmg:select-session',{id:'second'});accept(true);await close;
 assert.equal(calls.filter(call=>call.path.endsWith('/close')).length,0);
 const confirmed=$('session-close').click();await flush();accept(true);await confirmed;
 assert.deepEqual(calls.filter(call=>call.path.endsWith('/close')).map(call=>call.path),['sessions/second/close']);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_deleted_device_has_local_success_and_returns_focus_to_add_device():
    run_node(r"""
configState.targets=[{name:'remove-me',config:{protocol:'ssh',host:'example.test'}}];
customApi=(path,method,params)=>{if(path==='admin/target.delete'){
 const result={revision:'rev-2',diff:[{field:'targets.remove-me',before:{host:'example.test'},after:null}]};
 if(!params.dry_run)configState={...configState,revision:'rev-2',targets:[]};return result;
}};
(async()=>{load();await flush();await document.emit('rmg:navigate','devices');await flush();
 await findText($('device-list'),'button','删除设备').click();
 assert(textTree($('change-summary')).includes('设备 / remove-me · 移除'));
 await $('change-apply').click();
 assert.equal($('device-feedback').textContent,'已删除设备 remove-me。');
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
  return {revision:'rev-2',diff:[]};
 }
};
(async()=>{load();await flush();await document.emit('rmg:navigate','devices');await flush();
 await findText($('device-list'),'button','删除设备').click();const applying=$('change-apply').click();await flush();
 assert.equal($('change-dialog').open,false);
 if(NEW_CONTEXT==='navigate'){await document.emit('rmg:navigate','testing');assert.equal(document.activeElement,$('page-heading'));}
 if(NEW_CONTEXT==='draft'){await newDevice();$('device-host').value='newer-draft.test';}
 if(NEW_CONTEXT==='check'){const keep=$('device-list').children.find(card=>card.dataset.deviceName==='keep-me');await findText(keep,'button','测试连接').click();}
 const focus=document.activeElement;finishRefresh(structuredClone(configState));await applying;await flush();
 assert.equal(document.activeElement,focus);assert(!$('device-feedback').textContent.includes('已删除'));
 if(NEW_CONTEXT==='draft'){assert.equal($('device-editor-panel').hidden,false);assert.equal($('device-host').value,'newer-draft.test');}
 if(NEW_CONTEXT==='check')assert.equal($('device-feedback').textContent,'keep-me 连接成功。');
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
 assert(summary.includes('常用操作 / check / 执行命令'));assert(summary.includes('vendor.value'));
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
 finishRefresh(structuredClone(configState));await applying;
 assert(textTree($('config-result')).includes('配置已导出'));assert(!textTree($('config-result')).includes('配置已导入'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_session_list_and_detail_share_environment_and_disconnection_labels():
    run_node(r"""
const records=[{id:'s1',target:'lab',state:'open',state_label:'unclassified'},{id:'s2',target:'lab',state:'disconnected',state_label:'unknown'}];
customApi=path=>{if(path.startsWith('sessions/'))return records.find(record=>path.endsWith(record.id));if(path.startsWith('logs?'))return {data:'',next_offset:0};};
(async()=>{load();await flush();await document.emit('rmg:overview',{sessions:records,targets:[]});
 const list=textTree($('session-list'));assert(list.includes('已连接 · 终端环境未识别'));assert(list.includes('连接断开 · 终端环境未识别'));
 assert(!list.includes('unclassified'));assert(!list.includes('unknown'));
 for(const record of records){await document.emit('rmg:select-session',{id:record.id});assert(list.includes($('session-status').textContent));}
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
 hold=false;finishRefresh(structuredClone(configState));await flush();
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


def test_escape_from_change_preview_restores_opener_without_submitting():
    run_node(r"""
(async()=>{load();await flush();await document.emit('rmg:navigate','devices');await newDevice();
 $('device-password').value='PRIVATE';$('device-save').focus();await submit();
 assert.equal($('device-save').disabled,false);let prevented=false;
 await $('change-dialog').fire('cancel',{preventDefault(){prevented=true;}});
 assert(prevented);assert.equal($('change-dialog').open,false);assert.equal(document.activeElement,$('device-save'));
 assert.equal(calls.filter(call=>call.path==='admin/target.save'&&!call.params.dry_run).length,0);
 $('device-password').value='PRIVATE';await submit();assert.equal($('change-dialog').open,true);confirmValue=true;await document.emit('rmg:navigate','testing');const focus=document.activeElement;
 await $('change-dialog').fire('cancel');assert.equal(document.activeElement,focus);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_modal_blur_change_for_same_draft_does_not_invalidate_enter_submission():
    run_node(r"""
(async()=>{load();await flush();await document.emit('rmg:navigate','devices');await newDevice();
 $('device-password').value='PRIVATE';await $('device-host').fire('input');$('device-host').focus();
 $('change-dialog').showModal=function(){this.open=true;$('device-host').fire('change');};
 await submit();assert.equal($('change-dialog').open,true);await $('change-apply').click();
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
 await $('change-cancel').click();assert.equal(configState.targets.length,0);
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
 assert.deepEqual(calls.find(c=>c.path==='admin/target.save').params.config.proxy,proxy);await $('change-cancel').click();
 $('device-proxy-auth').value='environment';await $('device-proxy-auth').fire('change');$('device-proxy-user').value='PROXY_USER';$('device-proxy-password').value='';
 await submit();assert($('device-error').textContent.includes('同时填写'));
 assert.equal(calls.filter(c=>c.path==='admin/target.save').length,1);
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
 await $('change-cancel').click();$('device-transfer-mode').value='custom';await $('device-transfer-mode').fire('change');$('device-transfer-password').value='CLEAR_TOO';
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
 await $('change-cancel').click();$('device-transfer-auth').value='inherit';await $('device-transfer-auth').fire('change');await submit();
 const changed=calls.filter(c=>c.path==='admin/target.save').at(-1).params.config.transfer;
 for(const key of ['client_keys','password_ref','password_env','passphrase_ref','passphrase_env'])assert.equal(changed[key],undefined);
 assert.equal(changed.known_hosts,null);assert.deepEqual(changed.ssh_config,[]);
})().catch(e=>{console.error(e);process.exitCode=1});
""")
