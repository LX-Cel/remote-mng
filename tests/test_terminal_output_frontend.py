"""Replay terminal output through the shipped console and log-viewer scripts."""
import json
from pathlib import Path
import shutil

import pytest

from frontend_scenario import run_scenario


NODE = shutil.which("node")
ASSETS = Path(__file__).parents[1] / "src/remote_mng/assets/dashboard"
pytestmark = pytest.mark.skipif(not NODE, reason="Node is required for browser-script checks")

HARNESS = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const {webcrypto} = require('node:crypto');
class Element {
  constructor(tag='div', id='') {
    this.tagName=tag; this.id=id; this.children=[]; this.handlers={};this.dataset={};
    this.textContent=''; this.value=''; this.hidden=false; this.disabled=false;
    this.scrollHeight=100; this.scrollTop=100; this.clientHeight=100;
    const classes=new Set();
    this.classList={
      contains: name=>classes.has(name),
      toggle(name, force=!classes.has(name)) { if(force)classes.add(name);else classes.delete(name);return force; },
      add: name=>classes.add(name),
      remove: name=>classes.delete(name),
    };
  }
  contains(other) {
    for(let node=other;node;node=node.parentNode)if(node===this)return true;
    return false;
  }
  get options() { return this.children.filter(child=>child.tagName==='option'); }
  append(...items) {
    for (const child of items) {
      child.remove();
      this.children.push(child);
      child.parentNode=this;
    }
  }
  replaceChildren(...items) {
    for (const child of this.children) child.parentNode=null;
    this.children=[];
    this.textContent='';
    this.append(...items);
  }
  remove() {
    if (!this.parentNode) return;
    this.parentNode.children=this.parentNode.children.filter(child=>child!==this);
    this.parentNode=null;
  }
  addEventListener(event,handler) { (this.handlers[event] ||= []).push(handler); }
  setAttribute(key,value) { this[key]=value; }
  getAttribute(key) { return this[key]; }
  removeAttribute(key) { delete this[key]; }
  scrollIntoView() {}
  focus() {}
  async fire(event,extra={}) { for(const handler of this.handlers[event]||[])await handler({target:this,currentTarget:this,preventDefault(){},...extra}); }
  click() { return this.fire('click'); }
}
const elements=new Map();
const document={handlers:{},activeElement:null,
  body: new Element('body'),
  getElementById(id) { if(!elements.has(id))elements.set(id,new Element('div',id));return elements.get(id); },
  createElement(tag) { return new Element(tag); },
  createTextNode(text) { const node=new Element('text');node.textContent=text;return node; },
  querySelectorAll() { return []; },
  addEventListener(event,handler) { (this.handlers[event] ||= []).push(handler); },
  dispatchEvent(event) { for(const handler of this.handlers[event.type]||[])handler(event); },
};
const $=id=>document.getElementById(id);
const calls=[];
const pages=[];
const session={id:'session-one',target:'loopback',state:'open',controller:'agent'};
const overview={server:{},targets:[],tasks:[],sessions:[session],operations:[]};
const location={hash:'#token=isolated-test',pathname:'/ui/',search:'',href:'http://127.0.0.1:1234/ui/',reload(){}};
const context={document,location,URL,URLSearchParams,Date,Map,Set,queueMicrotask,
  crypto:webcrypto,structuredClone,Blob,console,
  CustomEvent:class { constructor(type,options={}) { this.type=type;this.detail=options.detail; } },
  sessionStorage:{setItem(){},getItem(){return '';},removeItem(){}},history:{replaceState(){}},
  addEventListener(){},scrollTo(){},setInterval(){},setTimeout,clearTimeout,AbortController,confirm:()=>false,
  fetch:async (url,options)=>{
    calls.push({url,options});
    let result;
    if(url==='/ui/api/overview?scope=workspace')result=overview;
    else if(url==='/ui/api/update')result={installation:{kind:'standalone'},history:[]};
    else if(url==='/ui/api/admin')result={revision:'r1',targets:[],profiles:[],operation_templates:[],credentials:[],settings:{},paths:{},diagnostics:{checks:[]}};
    else if(url.startsWith('/ui/api/sessions?'))result={active:overview.sessions,history:[],matched_active:overview.sessions.length,matched_history:0,offset:0,limit:25,next_offset:null};
    else if(url.includes('/observe?')||url.startsWith('/ui/api/logs?')) {
      const query=new URL('http://127.0.0.1'+url).searchParams;
      if(query.get('wait')==='10')return new Promise(()=>{});
      const page=pages.shift();
      assert(page,'unexpected extra log read');
      if(page.offset!==undefined)assert.equal(Number(query.get('offset')),page.requested_offset??page.offset);
      result={data:'',next_offset:Number(query.get('offset')),eof:true,...page};
      if(url.includes('/observe?'))result={session:{...session,id:url.split('/')[4]},output:result,events:[],next_event:0};
    } else throw Error('Unexpected route '+url);
    return {ok:true,status:200,json:async()=>({ok:true,result})};
  },
};
context.window=context;
const realm=vm.createContext(context);
function loadThrough(last) {
  const html=fs.readFileSync(path.join(ASSETS_PATH,'index.html'),'utf8');
  const scripts=[...html.matchAll(/<script\b[^>]*\bsrc=["']([^"']+)["'][^>]*>/g)].map(match=>path.basename(match[1]));
  for(const name of scripts) {
    // These checks exercise the plain text transcript. The shared-terminal
    // Chromium fixture runs the real DOM emulator with the same output bytes.
    if(['xterm.js','xterm-fit.js','direct-terminal.js'].includes(name))continue;
    vm.runInContext(fs.readFileSync(path.join(ASSETS_PATH,name),'utf8'),realm,{filename:name});
    if(name===last)return;
  }
  throw Error('Script not included in shipped page: '+last);
}
async function flush() { for(let i=0;i<10;i++)await new Promise(setImmediate); }
async function selectSession() {
  document.dispatchEvent(new context.CustomEvent('rmg:navigate',{detail:'sessions'}));
  await flush();
  await $('session-list').children[0].click(); await flush();
}
async function pollSession() { await $('refresh-workspace').click(); await flush(); }
function outputHasNoTerminalCodes(text) {
  assert(!/[\u0000-\u0008\u000b-\u001f\u007f-\u009f]/u.test(text),'control characters must not appear as terminal text: '+JSON.stringify(text));
  assert(!text.includes('?2004h'),'bracketed-paste mode must not be visible');
  assert(!text.includes('0;root@title'),'OSC window title must not be visible');
}
"""


def run_node(script):
    source = HARNESS.replace("ASSETS_PATH", json.dumps(str(ASSETS))) + script
    run_scenario(NODE, source)


def test_terminal_prompt_sequences_split_over_log_pages_are_not_shown():
    run_node(r"""
(async()=>{
  loadThrough('console.js');await flush();
  pages.push({offset:0,data:'Welcome to Ubuntu\r\n\x1b[?20',next_offset:25});
  await selectSession();outputHasNoTerminalCodes($('session-output').textContent);
  pages.push({offset:25,data:'04h\x1b]0;root@title\x07\x1b[32mroot@lab\x1b[0m:~# 中文正常',next_offset:92});
  await pollSession();
  const text=$('session-output').textContent;outputHasNoTerminalCodes(text);
  assert(text.includes('root@lab:~# 中文正常'),JSON.stringify(text));
  assert(text.includes('Welcome to Ubuntu'),JSON.stringify(text));
})().catch(error=>{console.error(error);process.exitCode=1});
""")


def test_saved_log_viewer_handles_terminal_controls_across_pages():
    run_node(r"""
(async()=>{
  loadThrough('app.js');await flush();
  pages.push({offset:0,data:'任务输出\r\n\x1b]0;root@',next_offset:20});
  await context.rmgDashboard.chooseLog({kind:'session',id:'session-one'},'loopback');
  outputHasNoTerminalCodes($('log-output').textContent);
  pages.push({offset:20,data:'title\x1b\\\x1b[?2004hroot@lab:~# ',next_offset:55});
  await $('load-log').click();await flush();
  const text=$('log-output').textContent;outputHasNoTerminalCodes(text);
  assert(text.includes('root@lab:~# '),JSON.stringify(text));
  assert(text.includes('任务输出'),JSON.stringify(text));
})().catch(error=>{console.error(error);process.exitCode=1});
""")


def test_terminal_progress_and_backspace_update_the_visible_line():
    run_node(r"""
(async()=>{
  loadThrough('console.js');await flush();
  pages.push({offset:0,data:'进度 10%',next_offset:10});await selectSession();
  pages.push({offset:10,data:'\r进度 75%\x1b[K\r\nroot@lab:~# echo abc\b \bX',next_offset:50});
  await pollSession();
  const text=$('session-output').textContent;outputHasNoTerminalCodes(text);
  assert(text.includes('进度 75%\nroot@lab:~# echo abX'),JSON.stringify(text));
  assert(!text.includes('进度 10%'),JSON.stringify(text));
})().catch(error=>{console.error(error);process.exitCode=1});
""")


def test_session_switch_drops_pending_control_sequence_state():
    run_node(r"""
(async()=>{
  overview.sessions.push({...session,id:'session-two',target:'second'});
  loadThrough('console.js');await flush();
  pages.push({offset:0,data:'first\x1b]0;unfinished title',next_offset:30});await selectSession();
  pages.push({offset:0,data:'second 中文\r\nroot@lab:~# ',next_offset:40});
  await $('session-list').children[1].click();await flush();
  const text=$('session-output').textContent;outputHasNoTerminalCodes(text);
  assert(text.includes('second 中文\nroot@lab:~# '),JSON.stringify(text));
  assert(!text.includes('first'),JSON.stringify(text));
})().catch(error=>{console.error(error);process.exitCode=1});
""")


def test_log_rotation_resets_pending_sequence_before_showing_gap_and_output():
    run_node(r"""
(async()=>{
  loadThrough('console.js');await flush();
  pages.push({offset:0,data:'before\x1b]0;unfinished title',next_offset:30});await selectSession();
  pages.push({offset:80,requested_offset:30,gap:true,data:'after 中文\r\nroot@lab:~# ',next_offset:120});
  await pollSession();
  const text=$('session-output').textContent;outputHasNoTerminalCodes(text);
  assert(text.includes('日志已轮转'),JSON.stringify(text));
  assert(text.includes('after 中文\nroot@lab:~# '),JSON.stringify(text));
})().catch(error=>{console.error(error);process.exitCode=1});
""")


def test_saved_log_stream_change_resets_pending_sequence_and_cursor():
    run_node(r"""
(async()=>{
  loadThrough('app.js');await flush();
  pages.push({offset:0,data:'stdout\x1b]0;unfinished title',next_offset:30});
  await context.rmgDashboard.selectJob('loopback','job-one','reviewed-generation');
  pages.push({offset:0,data:'stderr 中文\r\n',next_offset:20});
  $('log-stream').value='stderr';await $('log-stream').fire('change');await flush();
  const text=$('log-output').textContent;outputHasNoTerminalCodes(text);
  assert(text.includes('stderr 中文\n'),JSON.stringify(text));
  assert(!text.includes('stdout'),JSON.stringify(text));
  const query=new URL('http://127.0.0.1'+calls.filter(call=>call.url.startsWith('/ui/api/logs?')).at(-1).url).searchParams;
  assert.deepEqual(Object.fromEntries(query),{kind:'job',target:'loopback',job_id:'job-one',
    generation:'reviewed-generation',offset:'0',limit:'32768',stream:'stderr'});
})().catch(error=>{console.error(error);process.exitCode=1});
""")


def test_shared_log_page_preserves_reference_modes_and_retained_offsets():
    run_node(r"""
(async()=>{
loadThrough('log-page.js');
const logs=context.RmgLogPage;
function query(reference,options) {
  return Object.fromEntries(new URLSearchParams(logs.path(reference,options).split('?')[1]));
}
assert.deepEqual(query({kind:'session',id:'session:one'},{offset:14,limit:2048}),
  {kind:'session',id:'session:one',offset:'14',limit:'2048'});
assert.deepEqual(query({kind:'operation',id:'operation:two'},{offset:0,limit:65536,stream:'stderr',textPage:true}),
  {kind:'operation',id:'operation:two',offset:'0',limit:'65536',stream:'stderr'});
assert.deepEqual(query({kind:'job',id:'job&three',target:'测试',generation:'current'},
    {offset:0,limit:65536,stream:'stderr',textPage:true}),
  {kind:'job',target:'测试',job_id:'job&three',generation:'current',text_page:'1',offset:'0',limit:'65536',stream:'stderr'});
const page=logs.describe({offset:80,next_offset:84,base_offset:80,snapshot_size:120,data:'中文',
  log_truncated:true,log_incomplete:true,logs_deleted:true},20);
assert.equal(page.text,'中文');
assert.deepEqual([page.offset,page.nextOffset,page.baseOffset,page.snapshotSize],[80,84,80,120]);
assert.equal(page.skipped,true);
assert.equal(page.gap,false);
assert.equal(page.olderOutputMissing,true);
assert.equal(page.incomplete,true);
assert.equal(page.deleted,true);
})()
""")
