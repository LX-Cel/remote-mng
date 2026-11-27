"""Exercise dashboard interactions with the shipped scripts and an isolated DOM adapter."""
import json
from pathlib import Path
import shutil

import pytest

from frontend_scenario import run_scenario


NODE = shutil.which("node")
ASSETS = Path(__file__).parents[1] / "src" / "remote_mng" / "assets" / "dashboard"
pytestmark = pytest.mark.skipif(not NODE, reason="Node is required for the isolated browser-script checks")

HARNESS = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
class Element {
  constructor(tag) { this.tagName = tag; this.children = []; this.textContent = ''; this.handlers = {}; this.hidden = false; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  addEventListener(name, action) { this.handlers[name] = action; }
  setAttribute(name, value) { this[name] = value; }
  removeAttribute(name) { delete this[name]; }
  scrollIntoView() {}
  focus() { document.activeElement = this; }
  showModal() { this.open = true; if (this === document.getElementById('action-dialog') && context.confirm !== null) queueMicrotask(() => document.getElementById(context.confirm() ? 'action-confirm' : 'action-cancel').handlers.click()); }
  close() { this.open = false; this.handlers.close?.(); }
}
const nodes = new Map();
const document = {getElementById(id) { if (!nodes.has(id)) nodes.set(id, new Element('div')); return nodes.get(id); }, createElement(tag) { return new Element(tag); }};
const docEvents = {};
document.addEventListener = (name, fn) => { docEvents[name] = fn; };
function enterPage(view) { docEvents['rmg:view-changed']({detail:{view}}); }
const stored = new Map();
const intervals = [];
const requests = [];
const navigations = [];
const replacements = [];
const location = {hash: '#token=local-access', pathname: '/ui/', search: '', href: 'http://127.0.0.1:1234/ui/#token=local-access', assign(value) { navigations.push(value); }};
const context = {document, location, URL, URLSearchParams, Date, Map, Set, queueMicrotask,
  sessionStorage: {setItem(k, v) { stored.set(k, v); }, getItem(k) { return stored.get(k); }, removeItem(k) { stored.delete(k); }},
  history: {replaceState(_state, _title, path) { replacements.push(path); }},
  setInterval(fn) { intervals.push(fn); }, confirm: () => false,
  fetch: async (path, options) => { requests.push({path, options}); return {ok: true, status: 200, json: async () => ({ok: true, result: response(path, options)})}; }};
function textTree(node) { return node.textContent + node.children.map(textTree).join(''); }
async function flush() { for (let i = 0; i < 6; i++) await new Promise(setImmediate); }
function run(path) { vm.runInNewContext(fs.readFileSync(path, 'utf8'), context); }
"""


def run_node(script):
    source = HARNESS + script
    run_scenario(NODE, source)


def test_page_confirmation_waits_for_choice_esc_cancels_and_blocks_duplicate_actions():
    run_node(r"""
context.window={};context.confirm=null;
function response(path) {return path.endsWith('/overview')?{server:{},targets:[],tasks:[],sessions:[],operations:[]}:{installation:{},history:[]};}
(async()=>{
  run(SCRIPT_PATH);await flush();const $=id=>document.getElementById(id);
  let changes=0,returned=false;const origin={isConnected:true,focus(){returned=true;}};document.activeElement=origin;
  const first=context.window.rmgDashboard.confirm('<img src=x> 关闭此连接？').then(ok=>{if(ok)changes++;return ok;});
  await flush();assert.equal(changes,0);assert.equal($('action-dialog').open,true);
  assert.equal($('action-description').textContent,'<img src=x> 关闭此连接？');
  assert.equal(document.activeElement,$('action-cancel'));
  assert.equal(await context.window.rmgDashboard.confirm('另一个操作'),false);
  assert.equal($('action-description').textContent,'<img src=x> 关闭此连接？');
  let prevented=false;$('action-dialog').handlers.cancel({preventDefault(){prevented=true;}});
  assert.equal(await first,false);assert(prevented);assert(returned);assert.equal(changes,0);
  const second=context.window.rmgDashboard.confirm('关闭测试连接', {title:'关闭终端？',acceptLabel:'关闭连接'}).then(ok=>{if(ok)changes++;return ok;});
  assert.equal($('action-confirm').textContent,'关闭连接');
  $('action-confirm').handlers.click();$('action-confirm').handlers.click();
  assert.equal(await second,true);assert.equal(changes,1);assert.equal($('action-dialog').open,false);
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_lock_cancels_pending_page_confirmation():
    run_node(r"""
context.window={};context.confirm=null;location.reload=()=>{};
function response(path) {return path.endsWith('/overview')?{server:{},targets:[],tasks:[],sessions:[],operations:[]}:{installation:{},history:[]};}
(async()=>{
 run(SCRIPT_PATH);await flush();const $=id=>document.getElementById(id);
 const pending=context.window.rmgDashboard.confirm('修改当前状态');
 $('logout').handlers.click();$('action-confirm').handlers.click();
 assert.equal(await pending,false);assert.equal($('action-dialog').open,false);
 assert.equal(context.window.rmgDashboard.hasToken(),false);
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_task_confirmation_cannot_cancel_a_different_selected_task():
    run_node(r"""
context.confirm=null;
const tasks=[{id:'first',title:'First',state:'running'},{id:'second',title:'Second',state:'running'}];
function response(path) {
 if(path.endsWith('/overview'))return {server:{},targets:[],tasks,sessions:[],operations:[]};
 if(path.endsWith('/update'))return {installation:{},history:[]};
 if(path.includes('/tasks/'))return {...tasks.find(task=>path.endsWith(task.id)),steps:[]};
 throw Error('Unexpected '+path);
}
(async()=>{
 run(SCRIPT_PATH);await flush();const $=id=>document.getElementById(id);
 await $('tasks').children[0].handlers.click();await flush();
 const pending=$('cancel-task').handlers.click();await flush();
 await $('tasks').children[1].handlers.click();await flush();$('action-confirm').handlers.click();await pending;
 assert.equal(requests.filter(call=>call.path.endsWith('/cancel')).length,0);
 const current=$('cancel-task').handlers.click();await flush();$('action-confirm').handlers.click();await current;
 assert.deepEqual(requests.filter(call=>call.path.endsWith('/cancel')).map(call=>call.path),['/ui/api/tasks/second/cancel']);
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_task_filters_keep_selected_detail_and_never_submit_remote_operations():
    run_node(r"""
const tasks = [
  {id:'live-01',title:'部署服务',target:'lab-ssh',state:'running'},
  {id:'unknown-02',title:'检查日志',target:'lab-telnet',state:'unknown'},
  {id:'done-03',title:'版本检查',target:'lab-ssh',state:'succeeded'}
];
function response(path) {
  if(path.endsWith('/overview'))return {server:{},targets:[],tasks,sessions:[],operations:[]};
  if(path.endsWith('/update'))return {installation:{},history:[]};
  if(path.includes('/tasks/'))return {...tasks.find(t=>path.endsWith(t.id)),steps:[]};
  if(path.includes('/tasks?')){
    const q=new URL(path,'http://localhost').searchParams;
    const items=tasks.filter(t=>(q.get('state')!=='attention'||t.state==='unknown') && t.target.includes(q.get('query').toLowerCase()));
    return {items,total:items.length,offset:0,limit:50,next_offset:null};
  }
  throw Error('Unexpected route '+path);
}
(async()=>{
  run(SCRIPT_PATH);await flush();
  const $=id=>document.getElementById(id);
  assert.equal($('tasks').children.length,3);
  assert.equal($('recent-tasks').children.length,3);
  assert.equal($('count-running').textContent,1);
  await $('tasks').children[0].handlers.click();await flush();
  assert.equal($('task-title').textContent,'部署服务');
  const before=requests.length;
  $('task-state').value='attention';await $('task-state').handlers.change();
  assert.equal($('tasks').children.length,1);
  assert(textTree($('tasks')).includes('检查日志'));
  assert.equal($('task-filter-count').textContent,'1–1 / 1 条');
  assert.equal($('task-selection-note').hidden,false);
  assert.equal($('task-title').textContent,'部署服务');
  $('task-search').value='LAB-SSH';await $('task-search').handlers.input();
  assert(textTree($('tasks')).includes('没有匹配的任务'));
  assert.equal($('task-clear-filters').hidden,false);
  await $('task-clear-filters').handlers.click();
  assert.equal($('tasks').children.length,3);
  assert.equal($('task-selection-note').hidden,true);
  assert.equal($('task-clear-filters').hidden,true);
  assert.equal(requests.slice(before).filter(r=>r.path.includes('/tasks?')).length,3);
  assert(requests.every(r=>r.options.method==='GET'));
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_global_running_count_opens_old_task_outside_recent_activity():
    run_node(r"""
const metric=new Element('button');metric.dataset={taskFilter:'active'};
document.querySelectorAll=selector=>selector==='[data-task-filter]'?[metric]:[];
const older={id:'old-active',title:'较早进行中的任务',target:'lab',state:'running'};
function response(path) {
  if(path.endsWith('/overview'))return {server:{},targets:[],tasks:[{id:'recent',title:'最新归档',state:'succeeded'}],
    active_tasks:[older],counts:{active_tasks:1,attention:0},sessions:[],operations:[]};
  if(path.includes('/tasks?'))return {items:[older],total:1,offset:0,limit:50,next_offset:null};
  if(path.endsWith('/tasks/old-active'))return {...older,steps:[]};
  return {};
}
(async()=>{
  run(SCRIPT_PATH);await flush();
  const $=id=>document.getElementById(id);
  assert.equal($('count-running').textContent,1);assert(!textTree($('recent-tasks')).includes('较早进行中的任务'));
  await metric.handlers.click();assert(textTree($('tasks')).includes('较早进行中的任务'));
  await $('tasks').children[0].handlers.click();await flush();
  assert.equal($('task-title').textContent,'较早进行中的任务');assert(requests.every(r=>r.options.method==='GET'));
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_overview_refresh_keeps_previous_data_during_failure_and_clears_only_connection_error():
    run_node(r"""
let unavailable=false;
function response(path) {
  if(path.endsWith('/overview')){
    if(unavailable)throw Error('连接暂时不可用');
    return {server:{},targets:[{name:'lab',host:'127.0.0.1'}],tasks:[],sessions:[],operations:[]};
  }
  if(path.endsWith('/update'))return {installation:{},history:[]};
  throw Error('Unexpected route '+path);
}
(async()=>{
  run(SCRIPT_PATH);await flush();const $=id=>document.getElementById(id);
  unavailable=true;await $('refresh-workspace').handlers.click();await flush();
  assert.equal($('count-targets').textContent,1);
  assert(textTree($('targets')).includes('lab'));
  assert($('connection-state').textContent.includes('旧记录'));
  assert.equal($('notice').className,'notice bad');
  assert.equal($('refresh-workspace').disabled,false);
  unavailable=false;await $('refresh-workspace').handlers.click();await flush();
  assert.equal($('connection-state').textContent,'管理器已连接');
  assert.equal($('notice').hidden,true);
  $('notice').textContent='保留其他操作提示';$('notice').hidden=false;
  await $('refresh-workspace').handlers.click();await flush();
  assert.equal($('notice').textContent,'保留其他操作提示');
  assert(requests.every(r=>r.options.method==='GET'));
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_overview_uses_saved_workflow_and_session_without_reading_command_output():
    run_node(r"""
const events=[];
context.CustomEvent=class {constructor(type,{detail}){this.type=type;this.detail=detail;}};
document.dispatchEvent=event=>events.push(event);
const workflow={id:'workflow-current',name:'联调部署与验证',state:'waiting',targets:['lab'],updated_at:2,step_count:3,succeeded_steps:2,
  steps:[{number:1,label:'上传',state:'succeeded'},{number:2,label:'启动',state:'succeeded'},{number:3,label:'验证',state:'waiting'}]};
const admin={id:'console',target:'lab',state:'open',created_by:{kind:'console'}};
const shared={id:'agent',target:'lab',state:'open',controller:'agent',controller_source:{kind:'agent'}};
function response(path) {
  if(!path.endsWith('/overview'))throw Error('Unexpected route '+path);
  return {server:{},targets:[{name:'lab',host:'127.0.0.1'},{name:'edge',host:'127.0.0.1'}],
    tasks:[{id:'archive',title:'已结束任务',state:'succeeded',updated_at:3}],sessions:[admin,shared],operations:[],
    device_groups:{groups:[{id:'lab-group',name:'联调'}],members:{lab:'lab-group'}},workflow};
}
(async()=>{
  run(SCRIPT_PATH);await flush();const $=id=>document.getElementById(id);
  assert.equal($('overview-focus-title').textContent,'联调部署与验证');
  assert.equal(textTree($('overview-progress-value')),'2 / 3');
  assert.equal($('overview-progress-state').textContent,'需要确认');
  assert.equal($('overview-focus-steps').children[2]['aria-current'],'step');
  assert.equal($('overview-device-group').hidden,false);
  $('overview-device-group').value='lab-group';$('overview-device-group').handlers.change();
  assert(!textTree($('targets')).includes('edge'));
  await $('overview-focus-action').children[0].handlers.click();
  assert.equal(events.find(event=>event.type==='rmg:open-workflow-run').detail.id,'workflow-current');
  assert(textTree($('overview-session')).includes('Agent 控制'));
  await $('overview-session').children.at(-1).handlers.click();
  assert.equal(events.find(event=>event.type==='rmg:select-session').detail.id,'agent');
  assert.deepEqual(requests.map(request=>request.path),['/ui/api/overview']);
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_network_failure_explains_manager_recovery_and_preserves_old_records():
    run_node(r"""
function response(path) {
  return path.endsWith('/overview') ? {server:{},targets:[{name:'lab',host:'127.0.0.1'}],tasks:[],sessions:[],operations:[]} : {installation:{},history:[]};
}
(async()=>{
  run(SCRIPT_PATH);await flush();const $=id=>document.getElementById(id);
  context.fetch=async()=>{throw new TypeError('Failed to fetch');};
  await $('refresh-workspace').handlers.click();await flush();
  assert.equal($('count-targets').textContent,1);
  assert($('connection-state').textContent.includes('旧记录'));
  assert($('notice').textContent.includes('连接不到本机管理器'));
  assert($('notice').textContent.includes('先查看原记录'));
  assert(!$('notice').textContent.includes('Failed to fetch'));
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_first_connection_failure_does_not_claim_existing_records():
    run_node(r"""
let unavailable=true;
function response(path) {
  if(path.endsWith('/overview')) {if(unavailable)throw Error('管理器未响应');return {server:{},targets:[],tasks:[],sessions:[],operations:[]};}
  return {installation:{},history:[]};
}
(async()=>{
  run(SCRIPT_PATH);await flush();const $=id=>document.getElementById(id);
  assert.equal($('connection-state').textContent,'无法连接管理器');
  assert(textTree($('recent-tasks')).includes('暂时无法读取'));
  unavailable=false;await $('refresh-workspace').handlers.click();await flush();
  assert.equal($('connection-state').textContent,'管理器已连接');
  assert(textTree($('recent-tasks')).includes('暂无执行记录'));
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_task_refresh_preserves_open_sections_scroll_and_focus_but_not_across_tasks():
    run_node(r"""
let revision=1, focused=null, failSecond=false;
Element.prototype.getAttribute=function(name){return this[name]??null;};
Element.prototype.querySelectorAll=function(selector){
  const nodes=[];const visit=node=>{for(const child of node.children){nodes.push(child);visit(child);}};visit(this);
  return nodes.filter(node=>selector==='details[data-disclosure]'?node.tagName==='details'&&node['data-disclosure']:node.tagName===selector);
};
Element.prototype.querySelector=function(selector){return this.querySelectorAll(selector)[0]||null;};
Element.prototype.focus=function(){focused=this;};
const tasks=[{id:'one',title:'第一条任务',state:'running'},{id:'two',title:'第二条任务',state:'running'}];
function response(path){
  if(path.includes('/tasks?'))return {items:tasks,total:tasks.length,offset:0,limit:50,next_offset:null};
  if(path.endsWith('/overview'))return {server:{},targets:[],tasks,sessions:[],operations:[]};
  if(path.endsWith('/update'))return {installation:{},history:[]};
  if(path.endsWith('/two')&&failSecond)throw Error('任务记录暂时不可用');
  return {...tasks.find(task=>path.endsWith(task.id)),updated_at:revision,steps:[{id:'step-a',state:'running',parameters:{command:'echo ready'},result:{revision}}]};
}
(async()=>{
  run(SCRIPT_PATH);enterPage('tasks');await flush();const $=id=>document.getElementById(id);const detail=$('task-detail');
  await $('tasks').children[0].handlers.click();await flush();
  const find=key=>detail.querySelectorAll('details[data-disclosure]').find(node=>node['data-disclosure']===key);
  find('metadata').open=true;find('step:step-a:result').open=true;detail.scrollTop=120;
  document.activeElement={tagName:'SUMMARY',parentElement:find('metadata')};
  revision=2;await $('refresh-overview').handlers.click();await flush();
  assert.equal(find('metadata').open,true);assert.equal(find('step:step-a:result').open,true);
  assert.equal(find('step:step-a:parameters').open,false);assert.equal(detail.scrollTop,120);
  assert.equal(focused,find('metadata').querySelector('summary'));
  failSecond=true;await $('tasks').children[1].handlers.click();await flush();
  assert.equal($('task-title').textContent,'无法读取任务');
  assert.equal($('task-subtitle').textContent,'two');
  assert(!textTree(detail).includes('第一条任务'));
  assert.equal(detail.querySelectorAll('details[data-disclosure]').length,0);
  failSecond=false;await $('refresh-workspace').handlers.click();await flush();
  assert(detail.querySelectorAll('details[data-disclosure]').every(node=>!node.open));
  assert.equal(detail.scrollTop,0);assert.equal($('task-title').textContent,'第二条任务');
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_mobile_navigation_and_search_shortcut_preserve_form_typing():
    run_node(r"""
const listeners={};const shellClasses=new Set();let focused='';
document.addEventListener=(type,handler)=>{listeners[type]=handler;};
document.querySelector=selector=>selector==='.shell'?{classList:{toggle(name,value){value?shellClasses.add(name):shellClasses.delete(name);}}}:selector.startsWith('.workspace-nav')?{focus(){focused='active-navigation';}}:null;
document.querySelectorAll=()=>[];
for(const id of ['navigation-toggle','device-search','task-search','page-heading'])document.getElementById(id).focus=()=>{focused=id;};
function response(path) {return path.endsWith('/overview')?{server:{},targets:[],tasks:[],sessions:[],operations:[]}:{installation:{},history:[]};}
(async()=>{
  run(SCRIPT_PATH);await flush();const $=id=>document.getElementById(id);
  $('navigation-toggle').handlers.click();
  assert.equal($('navigation-toggle')['aria-expanded'],'true');assert(shellClasses.has('navigation-open'));
  assert.equal(focused,'active-navigation');
  listeners['rmg:view-changed']({detail:{view:'devices'}});
  assert.equal($('navigation-toggle')['aria-expanded'],'false');
  assert.equal(focused,'page-heading');
  let prevented=false;listeners.keydown({key:'/',target:{tagName:'BODY'},preventDefault(){prevented=true;}});
  assert.equal(focused,'device-search');assert(prevented);
  focused='';prevented=false;listeners.keydown({key:'/',target:{tagName:'TEXTAREA'},preventDefault(){prevented=true;}});
  assert.equal(focused,'');assert.equal(prevented,false);
  $('navigation-toggle').handlers.click();listeners.keydown({key:'Escape'});
  assert.equal(focused,'navigation-toggle');assert.equal($('navigation-toggle')['aria-expanded'],'false');
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_update_card_checks_only_on_click_and_starts_pinned_plan():
    run_node(r"""
const state = {installation: {kind: 'uv_tool', current_version: '0.3.0', previous_version: '0.2.0', origin: {url: 'credential-bearing-value'}}, components: {cli: {version: '0.3.0'}, daemon: {version: '0.3.0'}, skill: {version: '0.3.0'}}, history: []};
const plan = {id: 'plan-checked', state: 'ready', current_version: '0.3.0', target_version: '0.4.0', release: {notes: '<script>malicious()</script>'}};
function response(path, options) {
  if (path.endsWith('/overview')) return {server: {version: '0.3.0'}, targets: [], tasks: [], sessions: [], operations: []};
  if (path === '/ui/api/update') return state;
  if (path === '/ui/api/update/check') return plan;
  if (path === '/ui/api/update/start' || path === '/ui/api/update/rollback') return {id: 'update-1', state: 'queued', monitor_url: 'http://127.0.0.1:4567/update/#token=monitor-access'};
  throw Error('Unexpected route ' + path);
}
(async () => {
  run(SCRIPT_PATH);enterPage('settings'); await flush();
  assert(requests.every(item => item.options.method === 'GET'));
  assert(requests.some(item => item.path === '/ui/api/update'));
  assert.equal(document.getElementById('install-update').hidden, true);
  assert(!textTree(document.getElementById('update-components')).includes('credential-bearing-value'));
  await document.getElementById('check-update').handlers.click(); await flush();
  assert.equal(requests.filter(item => item.path.endsWith('/check')).length, 1);
  assert.equal(document.getElementById('install-update').hidden, false);
  assert(textTree(document.getElementById('update-plan')).includes('<script>malicious()</script>'));
  assert.equal(navigations.length, 0);
  await document.getElementById('install-update').handlers.click(); await flush();
  const start = requests.find(item => item.path.endsWith('/start'));
  assert.deepEqual(JSON.parse(start.options.body), {plan_id: 'plan-checked'});
  assert.equal(navigations[0], 'http://127.0.0.1:4567/update/#token=monitor-access');
  const before = requests.length;
  await document.getElementById('rollback-update').handlers.click(); await flush();
  assert.equal(requests.length, before);
  context.confirm = () => true;
  await document.getElementById('rollback-update').handlers.click(); await flush();
  assert.deepEqual(JSON.parse(requests.at(-1).options.body), {version: '0.2.0'});
  assert(replacements.includes('/ui/'));
})().catch(error => { console.error(error); process.exitCode = 1; });
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_independent_monitor_uses_local_read_only_poll_and_hides_fragment():
    run_node(r"""
location.pathname = '/update/'; location.href = 'http://127.0.0.1:4567/update/#token=local-access';
let record = {id: 'update-1', state: 'verifying', plan: {current_version: '0.3.0', target_version: '0.4.0'}, events: [{state: 'verifying', message: '<script>inert()</script>'}]};
function response(path, options) { assert.equal(path, '/update/api/status'); assert.equal(options.headers.Authorization, 'Bearer local-access'); return record; }
(async () => {
  run(SCRIPT_PATH); await flush();
  assert.equal(requests.length, 1);
  assert(replacements.includes('/update/'));
  assert(textTree(document.getElementById('monitor-events')).includes('<script>inert()</script>'));
  assert(textTree(document.getElementById('monitor-facts')).includes('0.3.0'));
  assert(textTree(document.getElementById('monitor-facts')).includes('0.4.0'));
  assert.equal(document.getElementById('monitor-result-panel').hidden, true);
  record = {...record, state: 'succeeded', console_url: 'http://127.0.0.1:8901/ui/#token=new-console-access'};
  intervals[0](); await flush();
  assert.equal(document.getElementById('monitor-result-panel').hidden, false);
  assert.equal(document.getElementById('monitor-console').href, record.console_url);
  assert(!textTree(document.getElementById('monitor-result-panel')).includes('new-console-access'));
  const count = requests.length; intervals[0](); await flush(); assert.equal(requests.length, count);
  record = {...record, console_url: 'https://evil.invalid/ui/#token=should-never-follow'};
  await document.getElementById('monitor-refresh').handlers.click(); await flush();
  assert.equal(document.getElementById('monitor-console').hidden, true);
  assert.equal(document.getElementById('monitor-console').href, undefined);
  assert(requests.every(item => !item.options.method || item.options.method === 'GET'));
})().catch(error => { console.error(error); process.exitCode = 1; });
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "update.js"))))


def test_offline_install_shows_local_package_guidance_and_never_submits_network_update():
    run_node(r"""
const state = {delivery: 'offline', channel: 'preview', installation: {kind: 'standalone', current_version: '0.6.0', previous_version: '0.5.0'},
  latest_plan: {id: 'old-online-plan', state: 'ready', current_version: '0.5.0', target_version: '0.6.0'}, history: []};
function response(path) {
  if (path.endsWith('/overview')) return {server: {}, targets: [], tasks: [], sessions: [], operations: []};
  if (path === '/ui/api/update') return state;
  if (path === '/ui/api/update/rollback') return {id: 'offline-rollback', state: 'rolled_back'};
  throw Error('Unexpected request ' + path);
}
(async () => {
  run(SCRIPT_PATH);enterPage('settings'); await flush();
  const facts = textTree(document.getElementById('update-components'));
  assert(facts.includes('离线安装包'));
  assert(!facts.includes('GitHub'));
  assert(document.getElementById('update-summary').textContent.includes('通过新版离线安装包更新'));
  assert(!textTree(document.getElementById('update-plan')).includes('old-online-plan'));
  assert.equal(document.getElementById('check-update').hidden, true);
  assert.equal(document.getElementById('install-update').hidden, true);
  assert.equal(document.getElementById('rollback-update').hidden, false);
  const count = requests.length;
  await document.getElementById('check-update').handlers.click(); await flush();
  await document.getElementById('install-update').handlers.click(); await flush();
  assert.equal(requests.length, count);
  context.confirm = () => true;
  await document.getElementById('rollback-update').handlers.click(); await flush();
  assert.deepEqual(JSON.parse(requests.at(-1).options.body), {version: '0.5.0'});
  assert.equal(navigations.length, 0);
})().catch(error => { console.error(error); process.exitCode = 1; });
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_offline_check_result_changes_the_guidance_without_showing_a_version_transition():
    run_node(r"""
const state = {installation: {kind: 'standalone', current_version: '0.6.0'}, history: []};
function response(path) {
  if (path.endsWith('/overview')) return {server: {}, targets: [], tasks: [], sessions: [], operations: []};
  if (path === '/ui/api/update') return state;
  if (path === '/ui/api/update/check') return {state: 'blocked', delivery: 'offline', blockers: [{code: 'offline_update_required'}]};
  throw Error('Unexpected request ' + path);
}
(async () => {
  run(SCRIPT_PATH);enterPage('settings'); await flush();
  await document.getElementById('check-update').handlers.click(); await flush();
  assert.equal(document.getElementById('check-update').hidden, true);
  assert.equal(document.getElementById('install-update').hidden, true);
  assert(document.getElementById('update-summary').textContent.includes('通过新版离线安装包更新'));
  assert(!textTree(document.getElementById('update-plan')).includes('待确认'));
  const count = requests.length;
  await document.getElementById('check-update').handlers.click(); await flush();
  assert.equal(requests.length, count);
})().catch(error => { console.error(error); process.exitCode = 1; });
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_delayed_monitor_is_accepted_and_followed_using_the_existing_update_id():
    run_node(r"""
const plan = {id: 'checked-plan', state: 'ready', current_version: '0.3.0', target_version: '0.4.0'};
const state = {installation: {kind: 'standalone', current_version: '0.3.0'}, latest_plan: plan, history: []};
function response(path) {
  if (path.endsWith('/overview')) return {server: {}, targets: [], tasks: [], sessions: [], operations: []};
  if (path === '/ui/api/update') return state;
  if (path.endsWith('/start')) return {id: 'accepted-update', state: 'queued', plan};
  throw Error('Unexpected request ' + path);
}
(async () => {
  run(SCRIPT_PATH);enterPage('settings'); await flush();
  await document.getElementById('install-update').handlers.click(); await flush();
  assert.equal(navigations.length, 0);
  assert(document.getElementById('notice').textContent.includes('accepted-update'));
  assert(document.getElementById('notice').textContent.includes('请求已受理'));
  assert(!document.getElementById('notice').textContent.includes('失败'));
  state.history.push({id: 'accepted-update', state: 'preparing', plan, monitor_url: 'http://127.0.0.1:4567/update/#token=ready-now'});
  intervals[0](); await flush();
  assert.equal(navigations[0], state.history[0].monitor_url);
  assert.equal(requests.filter(item => item.path.endsWith('/start')).length, 1);
  assert(textTree(document.getElementById('update-history-list')).includes('0.4.0'));
})().catch(error => { console.error(error); process.exitCode = 1; });
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_monitor_handoff_only_follows_distinct_authenticated_loopback_endpoint():
    run_node(r"""
location.pathname = '/update/'; location.href = 'http://127.0.0.1:4567/update/#token=local-access';
let record = {id: 'update-1', state: 'handoff', monitor_url: location.href};
function response() { return record; }
(async () => {
  run(SCRIPT_PATH); await flush(); assert.equal(navigations.length, 0);
  for (const value of ['https://evil.invalid/update/#token=bad', 'javascript:alert(1)', 'http://user:pass@127.0.0.1:9876/update/#token=bad', 'http://127.0.0.1:9876/rpc#token=bad', 'http://127.0.0.1:9876/update/?next=external#token=bad', 'http://127.0.0.1:9876/update/#other=bad']) {
    record.monitor_url = value;
    await document.getElementById('monitor-refresh').handlers.click(); await flush();
    assert.equal(navigations.length, 0);
  }
  record.monitor_url = 'http://127.0.0.1:9876/update/#token=new-monitor-access';
  await document.getElementById('monitor-refresh').handlers.click(); await flush();
  assert.equal(navigations.length, 1);
  assert.equal(navigations[0], record.monitor_url);
  assert(!textTree(document.getElementById('monitor-facts')).includes('new-monitor-access'));
})().catch(error => { console.error(error); process.exitCode = 1; });
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "update.js"))))


def test_dashboard_recovery_requires_confirmation_and_only_submits_recorded_id():
    run_node(r"""
const id = 'a'.repeat(32);
const state = {installation: {kind: 'standalone'}, pending_recovery: {id, state: 'interrupted'}, history: [{id, state: 'interrupted', can_recover: true, plan: {current_version: '0.3.0', target_version: '0.4.0'}, last_state: 'activating'}]};
function response(path) {
  if (path.endsWith('/overview')) return {server: {}, targets: [], tasks: [], sessions: [], operations: []};
  if (path === '/ui/api/update') return state;
  if (path === '/ui/api/update/recover') return {id, state: 'recovering'};
  throw Error('Unexpected request ' + path);
}
function findButton(node, text) { return node.tagName === 'button' && node.textContent === text ? node : node.children.map(child => findButton(child, text)).find(Boolean); }
(async () => {
  run(SCRIPT_PATH);enterPage('settings'); await flush();
  assert.equal(document.getElementById('update-history').open, true);
  const button = findButton(document.getElementById('update-history-list'), '恢复此更新');
  assert(button);
  const count = requests.length;
  await button.handlers.click(); await flush(); assert.equal(requests.length, count);
  context.confirm = () => true;
  await button.handlers.click(); await flush();
  const call = requests.find(item => item.path === '/ui/api/update/recover');
  assert.deepEqual(JSON.parse(call.options.body), {update_id: id});
  assert.equal(requests.filter(item => item.path === '/ui/api/update/recover').length, 1);
  assert.equal(navigations.length, 0);
})().catch(error => { console.error(error); process.exitCode = 1; });
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_read_only_monitor_copies_recovery_request_without_submitting_it():
    run_node(r"""
location.pathname = '/update/'; location.href = 'http://127.0.0.1:4567/update/#token=local-access';
const id = 'a'.repeat(32);
const record = {id, state: 'failed', can_recover: true, recovery: {state: 'needs_attention'}, plan: {current_version: '0.3.0', home: '/state/selected'}};
const copied = [];
context.navigator = {clipboard: {async writeText(value) { copied.push(value); }}};
function response() { return record; }
(async () => {
  run(SCRIPT_PATH); await flush();
  assert.equal(document.getElementById('monitor-recovery').hidden, false);
  assert.equal(document.getElementById('monitor-recovery-command').textContent, 'rmg update recover --id ' + id);
  const count = requests.length;
  await document.getElementById('monitor-copy-recovery').handlers.click(); await flush();
  assert.equal(requests.length, count);
  assert.equal(copied.length, 1);
  assert(copied[0].includes(id) && copied[0].includes('/state/selected'));
  assert(!copied[0].includes('local-access'));
  record.recovery.state = 'restored'; record.can_recover = false;
  await document.getElementById('monitor-refresh').handlers.click(); await flush();
  assert.equal(document.getElementById('monitor-recovery').hidden, true);
  assert.equal(document.getElementById('monitor-recovery-command').textContent, '');
})().catch(error => { console.error(error); process.exitCode = 1; });
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "update.js"))))


def test_navigation_clears_only_page_success_notices_and_preserves_errors():
    run_node(r"""
context.window={};const listeners={};document.addEventListener=(name,callback)=>{listeners[name]=callback;};
function response(path){return path.endsWith('/overview')?{server:{},targets:[],tasks:[],sessions:[],operations:[]}:{installation:{},history:[]};}
(async()=>{run(SCRIPT_PATH);await flush();const $=id=>document.getElementById(id),notice=context.window.rmgDashboard.notice;
 listeners['rmg:view-changed']({detail:{view:'devices'}});notice('已保存设备 lab。','success');
 listeners['rmg:view-changed']({detail:{view:'devices'}});assert.equal($('notice').hidden,false);
 listeners['rmg:view-changed']({detail:{view:'testing'}});assert.equal($('notice').hidden,true);
 notice('管理器连接失败','bad');listeners['rmg:view-changed']({detail:{view:'sessions'}});
 assert.equal($('notice').textContent,'管理器连接失败');assert.equal($('notice').className,'notice bad');
 notice('未分类但需要保留的错误');listeners['rmg:view-changed']({detail:{view:'settings'}});
 assert.equal($('notice').textContent,'未分类但需要保留的错误');
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_hidden_page_skips_global_polls_and_unrelated_views_skip_history():
    run_node(r"""
function response(path){return path.endsWith('/overview')?{server:{},targets:[],tasks:[],sessions:[],operations:[]}:{installation:{},history:[]};}
(async()=>{
 run(SCRIPT_PATH);await flush();const count=requests.length;document.hidden=true;
 await intervals[0]();await flush();assert.equal(requests.length,count);
 document.hidden=false;enterPage('files');await intervals[0]();await flush();assert.equal(requests.length,count);
 enterPage('settings');await flush();requests.length=0;await intervals[0]();await flush();
 assert.deepEqual(requests.map(r=>r.path),['/ui/api/update']);
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_update_blockers_explain_known_activity_without_hiding_unknown_causes():
    run_node(r"""
const state={installation:{},history:[],blockers:[{code:'active_sessions',count:2,ids:['s1','s2']},{code:'active_operations',count:1},{code:'interactive_tests',count:3},{code:'future_blocker',message:'Unmapped vendor evidence X-17'}]};
function response(path){return path.endsWith('/overview')?{server:{},targets:[],tasks:[],sessions:[],operations:[]}:state;}
(async()=>{run(SCRIPT_PATH);enterPage('settings');await flush();const text=textTree(document.getElementById('update-plan'));
 assert(text.includes('2 个终端会话'));assert(text.includes('等待完成后再更新'));assert(text.includes('3 个测试'));
 assert(!text.includes('active_sessions'));assert(!text.includes('active_operations'));assert(text.includes('Unmapped vendor evidence X-17'));
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_known_activity_labels_are_readable_and_raw_identifiers_remain_folded():
    run_node(r"""
function visibleText(node){return node.tagName==='details'&&!node.open?'':node.textContent+node.children.map(visibleText).join('');}
const task={id:'t1',title:'Test',state:'completed',source:'developer_console',steps:[{id:'step1',label:'Input',state:'completed',source:'developer_console'}]};
function response(path){
 if(path.endsWith('/overview'))return {server:{},targets:[],tasks:[task],sessions:[],operations:[{id:'op1',target:'lab',kind:'session_step',state:'completed',shell:{state:'unconfirmed'}}]};
 if(path.endsWith('/update'))return {installation:{},history:[]};return task;
}
(async()=>{run(SCRIPT_PATH);await flush();const $=id=>document.getElementById(id);
 assert(visibleText($('operations')).includes('交互输入'));assert(visibleText($('operations')).includes('尚未确认的 Shell'));
 assert(!visibleText($('operations')).includes('session_step'));assert(!visibleText($('operations')).includes('unconfirmed'));
 assert(textTree($('operations')).includes('session_step'));assert(textTree($('operations')).includes('unconfirmed'));
 await $('tasks').children[0].handlers.click();assert(visibleText($('task-detail')).includes('提交来源 · 控制台'));
 assert(!visibleText($('task-detail')).includes('developer_console'));assert(textTree($('task-detail')).includes('developer_console'));
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_switching_tasks_clears_old_log_and_rejects_late_output_but_refresh_preserves_it():
    run_node(r"""
context.window={};const listeners={};document.addEventListener=(name,callback)=>{listeners[name]=callback;};
context.RmgTerminalText={createView:element=>({reset:(value='')=>{element.textContent=value;},write:value=>{element.textContent+=value;},breakStream:value=>{element.textContent+=value;}})};
function findButton(node,label){if(node.tagName==='button'&&node.textContent===label)return node;for(const child of node.children){const found=findButton(child,label);if(found)return found;}}
const tasks=[{id:'task-A',title:'A',state:'completed'},{id:'task-B',title:'B',state:'completed'}];
let holdA=false,finishA;
context.fetch=async(path,options)=>{
 requests.push({path,options});let result;
 if(path.endsWith('/overview'))result={server:{},targets:[],tasks,sessions:[],operations:[]};
 else if(path.endsWith('/update'))result={installation:{},history:[]};
 else if(path.startsWith('/ui/api/logs?')){
  const query=new URL('http://localhost'+path).searchParams;
  if(query.get('id')==='op-A'&&holdA)result=await new Promise(resolve=>{finishA=resolve;});
  else result={data:query.get('id')==='op-A'?'OUTPUT_FROM_A':'DIFFERENT_OUTPUT_FROM_B',next_offset:123,eof:true};
 }else {const task=tasks.find(item=>path.endsWith(item.id));result={...task,steps:[{id:'step',label:'Same visible step name',state:'completed',resource:{kind:'operation',id:task.id==='task-A'?'op-A':'op-B'}}]};}
 return {ok:true,status:200,json:async()=>({ok:true,result})};
};
(async()=>{run(SCRIPT_PATH);await flush();const $=id=>document.getElementById(id),api=context.window.rmgDashboard;
 listeners['rmg:view-changed']({detail:{view:'tasks'}});await api.selectTask('task-A');
 await findButton($('task-detail'),'查看日志').handlers.click();assert.equal($('log-output').textContent,'OUTPUT_FROM_A');
 assert($('log-description').textContent.includes('task-A'));assert($('log-description').textContent.includes('op-A'));
 $('follow-log').checked=true;await $('refresh-overview').handlers.click();
 assert.equal($('log-output').textContent,'OUTPUT_FROM_A');assert.equal($('follow-log').checked,true);
 holdA=true;const loading=$('load-log').handlers.click();await flush();await api.selectTask('task-B');
 assert(!$('log-output').textContent.includes('OUTPUT_FROM_A'));assert.equal($('follow-log').checked,false);assert.equal($('load-log').disabled,true);
 await findButton($('task-detail'),'查看日志').handlers.click();finishA({data:'LATE_A_MUST_NOT_APPEAR',next_offset:999,eof:true});await loading;await flush();
 assert.equal($('log-output').textContent,'DIFFERENT_OUTPUT_FROM_B');assert(!textTree($('log-output')).includes('LATE_A'));
 assert($('log-description').textContent.includes('task-B'));assert($('log-description').textContent.includes('op-B'));
 const lastLog=requests.filter(item=>item.path.startsWith('/ui/api/logs?')).at(-1);
 assert.equal(new URL('http://localhost'+lastLog.path).searchParams.get('offset'),'0');
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))


def test_late_task_selection_cannot_move_focus_after_leaving_tasks():
    run_node(r"""
context.window={};const listeners={};document.addEventListener=(name,callback)=>{listeners[name]=callback;};
let finish;
context.fetch=async(path)=>({ok:true,status:200,json:async()=>({ok:true,result:path.endsWith('/overview')?{server:{},targets:[],tasks:[],sessions:[],operations:[]}:path.endsWith('/update')?{installation:{},history:[]}:await new Promise(resolve=>{finish=resolve;})})});
(async()=>{run(SCRIPT_PATH);await flush();const $=id=>document.getElementById(id);
 listeners['rmg:view-changed']({detail:{view:'tasks'}});const selecting=context.window.rmgDashboard.selectTask('old-task');await flush();
 listeners['rmg:view-changed']({detail:{view:'settings'}});$('page-heading').focus();
 finish({id:'old-task',title:'Old task',steps:[],state:'completed'});await selecting;
 assert.equal(document.activeElement,$('page-heading'));
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT_PATH", json.dumps(str(ASSETS / "app.js"))))
