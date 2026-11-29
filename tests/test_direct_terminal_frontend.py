"""Exercise browser direct-input ordering and receipt recovery without a transport."""
import json
from pathlib import Path
import shutil

import pytest

from frontend_scenario import run_scenario


NODE = shutil.which("node")
SCRIPT = Path(__file__).parents[1] / "src/remote_mng/assets/dashboard/direct-terminal.js"
pytestmark = pytest.mark.skipif(not NODE, reason="Node is required for browser input checks")

HARNESS = r"""
const assert = require('node:assert/strict');
const source = require('node:fs').readFileSync(SCRIPT_PATH,'utf8');
const storage=new Map(), calls=[], screens=[], notices=[];
const sessionStorage={getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
class Field {
  constructor(){this.handlers={};this.clientWidth=560;}
  setAttribute(k,v){this[k]=v;}
  addEventListener(k,fn){this.handlers[k]=fn;}
  focus(){this.focused=true;}
  click(){return this.handlers.click();}
}
class Terminal {
  constructor(options){
    this.options=options;this.textarea=new Field();screens.push(this);
    this.buffer={active:{type:'normal',baseY:0,viewportY:0,cursorY:23}};
    this.classes=new Set();
    this.element={querySelector:()=>({children:[{classList:{add:x=>this.classes.add(x),remove:x=>this.classes.delete(x)}}]})};
  }
  open(){} dispose(){} focus(){this.focused=true;} loadAddon(){} attachCustomKeyEventHandler(fn){this.handleKey=fn;}
  onData(fn){this.input=fn;} onScroll(fn){this.onScrollHandler=fn;} onRender(fn){this.onRenderHandler=fn;}
  resize(cols,rows){this.cols=cols;this.rows=rows;}
  hasSelection(){return Boolean(this.selection);} clearSelection(){this.selection=false;}
  scrollToLine(row){this.buffer.active.viewportY=row;this.onScrollHandler(row);this.onRenderHandler();}
  scrollToBottom(){this.scrollToLine(this.buffer.active.baseY);}
  registerMarker(offset){
    const row=this.buffer.active;
    assert(offset===0 || offset===-row.cursorY);
    return this.anchor={line:row.baseY+row.cursorY+offset, prefix:this.output,
      onDispose(fn){this.removed=fn;},dispose(){this.isDisposed=true;this.removed?.();}};
  }
  write(text,done){this.output=(this.output||'')+text;this.beforePaint?.();done();}
}
let fitSize={cols:100,rows:32};
const window={Terminal,FitAddon:{FitAddon:class{proposeDimensions(){return fitSize;}}},
 requestAnimationFrame(fn){timers.set(++timerId,{fn,ms:0});return timerId;},
 cancelAnimationFrame(id){timers.delete(id);}};
const timers=new Map();
let timerId=0,rid=0,adapter,fields;
let ctx={id:'a',lease:100,visible:true,owns:true,protocol:'telnet',cols:80,rows:24};
let response=async(path,params)=>({id:ctx.id,request_id:params.request_id,written:true});
const field=id=>fields[id]||=(new Field());
const realm={window,sessionStorage,TextEncoder,ResizeObserver:class{observe(){} disconnect(){}},
 setTimeout:(fn,ms)=>{timers.set(++timerId,{fn,ms});return timerId;},clearTimeout:id=>timers.delete(id)};
require('node:vm').runInNewContext(source,realm);
function open() {
 fields={};
 adapter=window.rmgDirectTerminal({field,context:()=>ctx,identifier:()=>String(++rid),
   api:async(path,params)=>{calls.push({path,params});return response(path,params);},
   feedback:message=>notices.push(message),refresh(){},confirm:async()=>true,stateChanged:()=>adapter.render()});
 adapter.reset(ctx.id);adapter.render();
}
function showOptions(open=true) {
 const options=field('session-options');
 options.open=open;options.handlers.toggle();
}
function tick(ms){for(const [id,timer] of [...timers])if(timer.ms===ms){timers.delete(id);timer.fn();}}
async function flush(){for(let i=0;i<4;i++)await new Promise(setImmediate);}
"""


def run_node(scenario):
    run_scenario(NODE, HARNESS.replace("SCRIPT_PATH", json.dumps(str(SCRIPT))) + scenario)


def test_only_current_writer_sends_ordered_frames_and_interrupting_a_batch_allows_new_input():
    run_node(r"""
(async()=>{
 open();showOptions();const term=screens.at(-1);
 term.input('未发送');
 ctx.lease++;adapter.render();
 assert.equal(field('session-direct-loss-count').textContent,'9 字节输入未发送，已从暂存队列移除。');
 const text='a'.repeat(2047)+'😀中文\t\r';
 let sent;
 response=async(path,params)=>new Promise(resolve=>{sent=()=>resolve({id:'a',request_id:params.request_id,written:true});});
 term.input(text);field('session-draft-mode').click();assert.equal(adapter.mode(),'direct');
 tick(12);await flush();
 assert.equal(calls.length,1);assert.equal(calls[0].params.data,'a'.repeat(2047));
 term.input('\x03');tick(12);await flush();assert.equal(calls.length,1);
 ctx.visible=false;adapter.render();term.input('hidden');sent();await flush();
 assert.equal(calls[1].params.data,'😀中文\t\r\x03');
 assert.equal(calls[1].params.expected_control_changed_at,101);
 assert.notEqual(calls[0].params.request_id,calls[1].params.request_id);
 sent();await flush();assert(!adapter.pending('a'));ctx.visible=true;adapter.render();
 field('session-draft-mode').click();assert.equal(adapter.mode(),'draft');
 field('session-direct-mode').click();
 ctx.owns=false;adapter.render();term.input('observer');tick(12);
 assert.equal(term.options.disableStdin,true);assert.equal(calls.length,2);
})()
""")


def test_dropped_input_receipt_survives_reload_without_replaying_typed_or_buffered_keys():
    run_node(r"""
(async()=>{
 open();const term=screens.at(-1);let lose;
 response=()=>new Promise((resolve,reject)=>{lose=()=>reject(Error('dropped'));});
 term.input('private-contents');tick(12);await flush();term.input('more-private');
 lose();await flush();const original=calls[0].params.request_id;
 assert(screens.at(-1).options.disableStdin);assert(!field('session-input-recovery').hidden);
 assert(field('session-direct-loss-count').textContent.startsWith('12 '));
 assert(!JSON.stringify([...storage]).includes('private'));
 open();assert(field('session-direct-loss-count').textContent.startsWith('12 '));
 screens.at(-1).input('no-replay');tick(12);assert.equal(calls.length,1);
 response=async()=>({id:'other',request_id:original,written:true});
 await field('session-direct-query').click();assert(adapter.pending('a'));
 response=async()=>({id:'a',request_id:original,written:true});
 await field('session-direct-query').click();assert(!adapter.pending('a'));
 assert.deepEqual(calls.map(x=>x.path),['sessions/a/input','sessions/a/inputs/'+original,'sessions/a/inputs/'+original]);
 assert(calls.slice(1).every(call=>call.params===undefined));
})()
""")


def test_resize_updates_remote_ssh_only_for_the_selected_writer_and_local_size_for_observers():
    run_node(r"""
(async()=>{
 ctx.protocol='ssh';ctx.owns=false;open();
 const term=screens.at(-1);
 tick(0);assert.equal(term.cols,80);assert.equal(calls.length,0);
 ctx.cols=120;ctx.rows=30;adapter.render();tick(0);assert.equal(term.cols,120);
 ctx.owns=true;adapter.render();tick(0);assert.equal(term.cols,100);assert.equal(calls.length,0);
 tick(80);await flush();
 assert.equal(calls[0].path,'sessions/a/resize');assert.deepEqual({...calls[0].params},{cols:100,rows:32,expected_control_changed_at:100});
 adapter.scheduleFit();tick(0);tick(80);assert.equal(calls.length,1);
 ctx.protocol='telnet';adapter.scheduleFit();tick(0);tick(80);
 assert.equal(term.cols,120);assert.equal(term.rows,30);assert.equal(calls.length,1);
})()
""")


def test_resize_tracks_pointer_on_next_frame_without_stacking_remote_requests():
    run_node(r"""
(async()=>{
 ctx.protocol='ssh';open();
 const term=screens.at(-1), replies=[];
 response=()=>new Promise(resolve=>replies.push(resolve));
 tick(0);assert.equal(term.cols,100);tick(80);await flush();
 fitSize={cols:110,rows:30};adapter.scheduleFit();tick(0);
 assert.equal(term.cols,110);tick(80);
 fitSize={cols:118,rows:27};adapter.scheduleFit();tick(0);
 assert.equal(term.cols,118);tick(80);assert.equal(calls.length,1);
 replies.shift()({});await flush();assert.equal(calls.length,2);
 assert.equal(calls[1].params.cols,118);assert.equal(calls[1].params.rows,27);
 replies.shift()({});await flush();
 adapter.scheduleFit();tick(0);tick(80);assert.equal(calls.length,2);
})()
""")


def test_resize_preserves_single_flight_per_lease_when_switching_sessions():
    run_node(r"""
(async()=>{
 ctx.protocol='ssh';open();
 const replies=[];
 response=()=>new Promise((resolve,reject)=>replies.push({resolve,reject}));
 tick(0);tick(80);await flush();
 assert.equal(calls[0].path,'sessions/a/resize');

 ctx.id='b';ctx.lease=200;fitSize={cols:88,rows:23};
 adapter.reset('b');adapter.render();tick(0);tick(80);await flush();
 assert.equal(calls[1].path,'sessions/b/resize');

 ctx.id='a';ctx.lease=100;fitSize={cols:118,rows:27};
 adapter.reset('a');adapter.render();tick(0);tick(80);await flush();
 assert.equal(screens.at(-1).cols,118);
 assert.equal(calls.length,2,'wait for the original resize on this lease');
 replies[1].reject(Error('stale resize failure'));await flush();
 assert.deepEqual(notices,[],'a previous session cannot report into the current terminal');
 replies[0].resolve({});await flush();
 assert.equal(calls.length,3);
 assert.equal(calls[2].path,'sessions/a/resize');
 assert.deepEqual({...calls[2].params},{cols:118,rows:27,expected_control_changed_at:100});
 replies[2].resolve({});await flush();
 adapter.scheduleFit();tick(0);tick(80);
 assert.equal(calls.length,3);
})()
""")


def test_agent_observer_and_controller_use_the_same_live_emulator():
    run_node(r"""
(async()=>{
 ctx.owns=false;open();
 const terminal=screens.at(-1);
 assert.equal(adapter.mode(),'direct');assert(!field('session-terminal').hidden);
 assert(terminal.options.disableStdin);
 ctx.owns=true;adapter.takeControl();adapter.render();
 assert.equal(screens.at(-1),terminal);assert(terminal.focused);assert(!terminal.options.disableStdin);
 ctx.owns=false;adapter.render();assert(terminal.options.disableStdin);
 assert.deepEqual(calls,[]);
})()
""")


def test_command_position_anchors_the_original_terminal_line_and_expires_with_scrollback():
    run_node(r"""
(async()=>{
 ctx.owns=false;ctx.protocol='ssh';ctx.cols=90;open();
 const term=screens.at(-1);
 const before='prompt $ ', command='printf 出力\r\nRESULT\r\n';
 await adapter.write(before+command,false,[{id:'op',index:before.length}]);
 assert.equal(term.output,before+command);assert.equal(term.anchor.prefix,before);
 assert(adapter.locateCommand('op'));assert.equal(term.buffer.active.viewportY,term.anchor.line);
 assert(term.classes.has('rmg-command-target'));
 assert(!adapter.locateCommand('other'));
 ctx.cols=132;ctx.rows=45;adapter.render();
 await adapter.write('\x1b[?1049hFULL\x1b[?1049l',false);
 assert.equal(term.cols,132);assert.equal(term.rows,45);assert(term.options.disableStdin);
 term.anchor.dispose();assert(!adapter.locateCommand('op'));
 adapter.reset('new');assert(!adapter.locateCommand('op'));assert.deepEqual(calls,[]);
})()
""")


def test_restoring_an_observed_session_focuses_live_terminal_and_can_visit_optional_text():
    run_node(r"""
(async()=>{
 open();showOptions();
 field('session-draft-mode').click();
 assert(field('session-input').focused);
 ctx.owns=false;ctx.shared=true;open();
 assert.equal(adapter.mode(),'direct');
 adapter.focus();
 assert(screens.at(-1).focused);
 showOptions();
 assert.equal(adapter.mode(),'draft');
 assert(field('session-input-form').hidden);
 assert(!field('session-input').focused);
 field('session-draft-mode').click();
 assert(field('session-output').focused);
 showOptions(false);assert.equal(adapter.mode(),'direct');assert(field('session-output').hidden);
 assert.deepEqual(calls,[]);
})()
""")


def test_selection_keeps_terminal_in_place_and_follow_button_returns_to_latest():
    run_node(r'''
(async()=>{
 open();const term=screens.at(-1), active=term.buffer.active;
 assert.equal(field('session-follow-output').hidden,true);
 term.selection=true;
 term.beforePaint=()=>{active.baseY=12;active.viewportY=12;};
 await adapter.write('new output',false);
 assert.equal(active.viewportY,0);assert.equal(term.anchor.isDisposed,true);
 assert.equal(field('session-follow-output').hidden,false);
 field('session-follow-output').click();
 assert.equal(active.viewportY,12);assert.equal(term.selection,false);
 assert.equal(field('session-follow-output').hidden,true);
 term.scrollToLine(4);
 term.beforePaint=()=>{active.baseY=13;};
 await adapter.write('more output',false);
 assert.equal(active.viewportY,4,'do not override observer scrollback');
 active.type='alternate';term.onScrollHandler(0);
 assert.equal(field('session-follow-output').hidden,true);
})()
''')



def test_replacement_observation_waits_until_all_chunks_of_projected_page_are_written():
    run_node(r'''
(async()=>{
 open();const term=screens.at(-1), prior=term.write.bind(term);
 const prefix='prompt $ ', firstCommand='compile.sh\r\ncompiled\r\n', next='next page';
 let finishPrefix;
 term.write=(data,done)=>prior(data,data===prefix?()=>{finishPrefix=done;}:done);
 const one=adapter.write(prefix+firstCommand,false,[{id:'compile',index:prefix.length}]);
 const two=adapter.write(next,false);
 await flush();assert.equal(term.output,prefix);
 finishPrefix();await Promise.all([one,two]);
 assert.equal(term.output,prefix+firstCommand+next);
 assert.equal(term.anchor.prefix,prefix);
 assert(adapter.locateCommand('compile'));
})()
''')
