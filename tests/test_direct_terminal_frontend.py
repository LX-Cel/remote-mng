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
  constructor(){this.handlers={};this.dataset={};this.clientWidth=560;this.clientHeight=410;this.scrollTop=this.scrollLeft=0;}
  get clientLeft(){return 2;} get clientTop(){return 2;}
  get offsetWidth(){return this.clientWidth+4;} get offsetHeight(){return this.clientHeight+4;}
  setAttribute(k,v){this[k]=v;}
  addEventListener(k,fn){this.handlers[k]=fn;}
  focus(){this.focused=true;}
  click(){return this.handlers.click();}
}
class Terminal {
  constructor(options){
    this.options=options;this.textarea=new Field();screens.push(this);
    this.cols=options.cols;this.rows=options.rows;this.writes=[];
    this.buffer={active:{type:'normal',baseY:0,viewportY:0,cursorX:0,cursorY:23}};
    this.classes=new Set();
    this.element={querySelector:selector=>selector==='.xterm-screen'
      ? {getBoundingClientRect:()=>({width:this.cols*this.options.fontSize*0.55,height:this.rows*this.options.fontSize*1.2})}
      : {children:[{classList:{add:x=>this.classes.add(x),remove:x=>this.classes.delete(x)}}]}};
  }
  open(){} dispose(){} focus(){this.focused=true;} loadAddon(){} attachCustomKeyEventHandler(fn){this.handleKey=fn;}
  onData(fn){this.input=fn;} onScroll(fn){this.onScrollHandler=fn;} onRender(fn){this.onRenderHandler=fn;}
  resize(cols,rows){this.cols=cols;this.rows=rows;this.afterResize?.();}
  reset(){this.output='';this.selection=false;this.buffer.active={type:'normal',baseY:0,viewportY:0,cursorX:0,cursorY:0};}
  hasSelection(){return Boolean(this.selection);} clearSelection(){this.selection=false;}
  getSelection(){return this.selection||'';}
  scrollToLine(row){this.buffer.active.viewportY=row;this.onScrollHandler(row);this.onRenderHandler();}
  scrollToBottom(){this.scrollToLine(this.buffer.active.baseY);}
  registerMarker(offset){
    const row=this.buffer.active;
    assert(Number.isInteger(offset));
    return this.anchor={line:row.baseY+row.cursorY+offset, prefix:this.output,
      onDispose(fn){this.removed=fn;},dispose(){this.isDisposed=true;this.removed?.();}};
  }
  write(text,done){
    this.writes.push({text,cols:this.cols,rows:this.rows});
    this.output=(this.output||'')+text;this.beforePaint?.();done();
  }
  writeln(text){this.write(text+'\r\n',()=>{});}
}
let fitSize={cols:100,rows:32};
const window={Terminal,FitAddon:{FitAddon:class{proposeDimensions(){return fitSize;}}},
 getComputedStyle(){return {paddingLeft:'8px',paddingRight:'8px',paddingTop:'8px',paddingBottom:'8px'};},
 requestAnimationFrame(fn){timers.set(++timerId,{fn,ms:0});return timerId;},
 cancelAnimationFrame(id){timers.delete(id);}};
const timers=new Map();
let timerId=0,rid=0,adapter,fields;
let ctx={id:'a',lease:100,visible:true,owns:true,protocol:'telnet',cols:80,rows:24};
let response=async(path,params)=>({id:ctx.id,request_id:params.request_id,written:true});
const field=id=>fields[id]||=(new Field());
const geometryOperation='\x1b[5;7H';
let requiredColumns=0;
const RmgTerminalText={createGeometryGuard(){
  let safe=true,alternate=false;
  return {accept(data){alternate=data.includes('\x1b[?1049h');safe &&= !alternate&&!data.includes(geometryOperation);return safe;},
    alternate(){return alternate;},minimumColumns(){return requiredColumns;},reset(){safe=true;alternate=false;}};
}};
const realm={window,sessionStorage,TextEncoder,RmgTerminalText,ResizeObserver:class{observe(){} disconnect(){}},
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
 options.open=open;if(open)adapter.render();else options.handlers.close();
}
function tick(ms){for(const [id,timer] of [...timers])if(timer.ms===ms){timers.delete(id);timer.fn();}}
async function flush(){for(let i=0;i<4;i++)await new Promise(setImmediate);}
"""


def run_node(scenario):
    run_scenario(NODE, HARNESS.replace("SCRIPT_PATH", json.dumps(str(SCRIPT))) + scenario)


def test_wide_character_at_right_margin_keeps_ime_and_cursor_without_consuming_wrap():
    run_node(r"""
(async()=>{
const line={getWidth:col=>col===32 ? 2 : col===33 ? 0 : 1};
const buffer={isCursorInViewport:true,x:34,y:0,ybase:0,lines:{get:()=>line}};
const factory={createRow:(line,row,active,style,inactive,col)=>col};
const style={};
Terminal.prototype.open=function(){
  this.cols=34;
  this._core={buffer,textarea:{style},_compositionHelper:{isComposing:false},
    _renderService:{_renderer:{value:{_rowFactory:factory}},dimensions:{css:{cell:{width:8.5}}}},
    _syncTextArea(){if(!this._compositionHelper.isComposing)style.width='0px';}};
};
open();
const core=screens.at(-1)._core;
assert.equal(factory.createRow(line,0,true,'block','outline',33),32);
assert.equal(factory.createRow(line,1,false,'block','outline',33),33);
assert.equal(factory.createRow(line,0,true,'block','outline',11),11);
core._syncTextArea();
assert.deepEqual(style,{left:'272px',width:'17px'});
assert.equal(buffer.x,34);
core._compositionHelper.isComposing=true;
Object.assign(style,{left:'8px',width:'0px'});
core._syncTextArea();
assert.deepEqual(style,{left:'8px',width:'0px'});
assert.equal(calls.length,0);
})()
""")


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


def test_late_receipt_resolves_automatically_and_the_original_input_is_never_sent_twice():
    run_node(r"""
(async()=>{
 open();const term=screens.at(-1);
 let done=false;
 response=async(path,params)=>{
   if(params)throw Error('lost acknowledgement');
   return {id:'a',request_id:calls[0].params.request_id,written:done,outcome:done?'input_sent':'unknown'};
 };
 term.input('x');await flush();
 assert(term.options.disableStdin);assert.equal(calls.length,2);
 tick(450);await flush();assert.equal(calls.length,3);assert(adapter.pending('a'));
 done=true;tick(1800);await flush();
 assert(!adapter.pending('a'));assert(!term.options.disableStdin);
 assert.equal(calls.length,4);
 assert(calls.slice(1).every(c=>c.path==='sessions/a/inputs/'+calls[0].params.request_id && c.params===undefined));
})()
""")


def test_unavailable_input_lookup_stops_and_never_crosses_a_terminal_switch():
    run_node(r"""
(async()=>{
 open();response=async()=>{throw Error('unavailable');};
 screens.at(-1).input('x');await flush();
 for(let i=0;i<5;i++){adapter.render();tick(450);await flush();tick(1800);await flush();}
 assert.equal(calls.length,4);assert(adapter.pending('a'));
 assert(!field('session-direct-query').disabled);
 await field('session-direct-query').click();await flush();assert.equal(calls.length,5);
 ctx.id='b';adapter.reset('b');adapter.render();screens.at(-1).input('b');await flush();
 assert.equal(calls.length,7);
 ctx.id='c';adapter.reset('c');adapter.render();tick(450);await flush();tick(1800);await flush();
 assert.equal(calls.length,7);assert(adapter.pending('a')&&adapter.pending('b')&&!adapter.pending('c'));
 assert.equal(calls.filter(c=>c.params!==undefined).length,2);
})()
""")


def test_reconnecting_after_an_outage_only_reads_the_pending_input_id_once():
    run_node(r"""
(async()=>{
 open();const term=screens.at(-1);
 response=async()=>{throw Error('offline');};
 term.input('x');await flush();
 assert(adapter.pending('a'));assert.equal(calls.length,2);
 const rid=calls[0].params.request_id;
 response=async()=>({id:'a',request_id:rid,written:true});
 adapter.reconnected('a');adapter.reconnected('a');await flush();
 assert(!adapter.pending('a'));assert(!term.options.disableStdin);
 assert.deepEqual(calls.map(c=>c.path),['sessions/a/input','sessions/a/inputs/'+rid,'sessions/a/inputs/'+rid]);
 adapter.reconnected('a');await flush();assert.equal(calls.length,3);
})()
""")


def test_dropped_input_receipt_survives_reload_without_replaying_typed_or_buffered_keys():
    run_node(r"""
(async()=>{
 open();const term=screens.at(-1);let lose;
 response=()=>new Promise((resolve,reject)=>{lose=()=>reject(Error('dropped'));});
 term.input('private-contents');tick(12);await flush();term.input('more-private');
 response=async()=>{throw Error("still offline");};
 lose();await flush();const original=calls[0].params.request_id;
 assert(screens.at(-1).options.disableStdin);assert(!field('session-input-recovery').hidden);
 assert(field('session-direct-loss-count').textContent.startsWith('12 '));
 assert(!JSON.stringify([...storage]).includes('private'));
 response=async()=>({id:'other',request_id:original,written:true});
 open();await flush();assert(field('session-direct-loss-count').textContent.startsWith('12 '));
 screens.at(-1).input('no-replay');tick(12);assert.equal(calls.length,3);
 assert(adapter.pending('a'));
 response=async()=>({id:'a',request_id:original,written:true});
 open();await flush();assert(!adapter.pending('a'));
 assert.deepEqual(calls.map(x=>x.path),['sessions/a/input',...Array(3).fill('sessions/a/inputs/'+original)]);
 assert(calls.slice(1).every(call=>call.params===undefined));
})()
""")


def test_resize_updates_remote_ssh_only_for_the_selected_writer_and_local_size_for_observers():
    run_node(r"""
(async()=>{
 ctx.protocol='ssh';ctx.owns=false;open();
 const term=screens.at(-1);
 tick(0);assert.equal(term.cols,80);assert.equal(calls.length,0);
 ctx.cols=120;ctx.rows=30;adapter.render();tick(0);await flush();assert.equal(term.cols,120);
 ctx.owns=true;adapter.render();tick(0);assert.equal(term.cols,100);assert.equal(calls.length,0);
 tick(80);await flush();
 assert.equal(calls[0].path,'sessions/a/resize');assert.deepEqual({...calls[0].params},{cols:100,rows:32,expected_control_changed_at:100});
 adapter.scheduleFit();tick(0);tick(80);assert.equal(calls.length,1);
 ctx.protocol='telnet';adapter.scheduleFit();tick(0);tick(80);await flush();
 assert.equal(term.cols,120);assert.equal(term.rows,30);assert.equal(calls.length,1);
})()
""")


def test_density_only_changes_remeasure_ssh_and_remove_the_old_listener_on_switch():
    run_node(r"""
(async()=>{
 const listeners=new Map(), motion="(prefers-reduced-motion: reduce)";
 let reduce=false;
 window.matchMedia=query=>({
   get matches(){return query===motion && reduce;},
   addEventListener:(name,fn)=>listeners.set(query,fn),
   removeEventListener:()=>listeners.delete(query),
 });
 ctx.protocol='ssh';window.devicePixelRatio=1;open();
 tick(0);tick(80);await flush();
 const term=screens.at(-1), host=field('session-terminal');
 assert.equal(term.options.reflowCursorLine,true);
 assert.equal(calls.length,1);
 window.devicePixelRatio=1.25;fitSize={cols:99,rows:28};
 listeners.get('(resolution: 1dppx)')();
 assert.deepEqual([...listeners.keys()],[motion,'(resolution: 1.25dppx)']);
 assert.equal(term.options.cursorBlink,true);
 reduce=true;listeners.get(motion)();
 assert.equal(term.options.cursorBlink,false);
 reduce=false;listeners.get(motion)();
 assert.equal(term.options.cursorBlink,true);
 tick(0);tick(80);await flush();
 assert.deepEqual([term.cols,term.rows],[99,28]);
 assert.equal(calls.length,2);
 host.clientHeight=0;fitSize={cols:2,rows:1};
 adapter.scheduleFit();tick(0);tick(80);await flush();
 assert.deepEqual([term.cols,term.rows],[99,28],'list-only layout must not collapse the PTY');
 assert.equal(calls.length,2);
 term.selection='选中内容';assert.equal(adapter.getSelection(),'选中内容');
 adapter.reset(null);
 assert.equal(listeners.size,0);
 assert.equal(adapter.getSelection(),'');
})()
""")


def test_shell_zoom_rounds_the_full_grid_independently_of_the_previous_column_count():
    run_node(r"""
(async()=>{
 ctx.protocol='ssh';ctx.owns=false;ctx.fitObserver=true;window.devicePixelRatio=1.25;open();
 const term=screens.at(-1),grid=field('session-terminal-grid');
 const cell={width:8.796875*1.25,height:26};
 term._core={_renderService:{dimensions:{device:{cell}}}};
 grid.clientWidth=1307;grid.clientHeight=686;
 for(const cols of [130,156,235]){
   term.cols=cols;
   adapter.scheduleFit();tick(0);await flush();
   assert.deepEqual([term.cols,term.rows],[147,33]);
 }
 grid.clientWidth--;grid.clientHeight--;
 adapter.scheduleFit();tick(0);await flush();
 assert.deepEqual([term.cols,term.rows],[146,32]);
 assert.deepEqual(calls,[]);
})()
""")


def test_fixed_grid_scales_with_both_axes_and_respects_manual_scrolling():
    run_node(r"""
(async()=>{
 ctx.owns=false;open();
 const term=screens.at(-1), host=field('session-terminal');
 host.clientWidth=1320;host.clientHeight=480;
 tick(0);await flush();
 const fitted=term.options.fontSize;
 assert.equal(fitted,16,'short viewport, not the available width, limits font size');
 for(let i=0;i<3;i++){
   host.clientWidth=505;host.clientHeight=480;
   term.buffer.active.cursorX=75;
   adapter.scheduleFit();tick(0);await flush();
   assert.equal(term.options.fontSize,11,'the native grid still fits at its readable floor');
   host.clientWidth=400;host.clientHeight=235;
   adapter.scheduleFit();tick(0);await flush();
   assert.equal(term.options.fontSize,11,'crossing the fit boundary must not enlarge the text');
   assert(host.scrollTop>0 && host.scrollLeft>0);
   host.scrollTop=0;host.handlers.scroll();term.onRenderHandler();
   assert.equal(host.scrollTop,0,'manual scroll stays detached');
   assert.equal(field('session-follow-output').hidden,false);
   field('session-follow-output').click();
   assert(host.scrollTop>0);
   assert.equal(field('session-follow-output').hidden,true);
   term.buffer.active.cursorX=0;term.onRenderHandler();
   assert.equal(host.scrollLeft,0,'next prompt returns to the left margin');
   host.clientWidth=1320;host.clientHeight=480;
   adapter.scheduleFit();tick(0);await flush();
   assert.equal(term.options.fontSize,fitted);
   assert.deepEqual([term.cols,term.rows],[80,24]);
 }
 assert.deepEqual(calls,[],'a fixed grid must never resize a remote terminal');
})()
""")


def test_fixed_zoom_keeps_the_readers_row_and_column_until_following_again():
    run_node(r"""
(async()=>{
 ctx.owns=false;open();
 const host=field('session-terminal'),term=screens.at(-1);
 host.clientWidth=400;host.clientHeight=180;
 const zoom=async size=>{adapter.preferences({size,auto:false});tick(0);await flush();};
 await zoom(20);
 host.scrollLeft=154;host.scrollTop=120;host.handlers.scroll();
 for(const size of [27,18,25,20]){
   await zoom(size);
   host.handlers.scroll();term.onRenderHandler();
   assert(Math.abs(host.scrollLeft/(size*0.55)-14)<0.1,'stay at column 14');
   assert(Math.abs(host.scrollTop/(size*1.2)-5)<0.1,'stay at row 5');
   assert.equal(field('session-follow-output').hidden,false);
 }
 field('session-follow-output').click();
 assert.equal(host.scrollLeft,0);
 assert.equal(field('session-follow-output').hidden,true);
 assert.deepEqual(calls,[]);
})()
""")


def test_terminal_width_measurement_falls_back_when_canvas_is_restricted_or_incompatible():
    run_node(r"""
(async()=>{
 for(const mode of ['blocked','unavailable','incompatible','broken']){
   const doc={createElement(){return {getContext(){
     if(mode==='blocked')throw Error('disabled by browser');
     if(mode==='unavailable')return null;
     return {fontKerning:'',measureText(){
       if(mode==='broken')throw Error('measurement disabled');
       return {width:720};
     }};
   }};}};
   const cache={_container:{ownerDocument:doc,style:{fontSize:'16px',fontFamily:'monospace'}},
     _measureElements:[{style:{fontWeight:'400'}}],_measure(text){return text==='W'?8:16;}};
   Terminal.prototype.open=function(){this._core={_renderService:{_renderer:{value:{_widthCache:cache}}}};};
   open();
   assert.equal(cache._measure('板',0),16);
   adapter.preferences({size:20,auto:false});tick(0);await flush();
   assert.equal(screens.at(-1).options.fontSize,20);
   assert.deepEqual(calls,[]);
 }
})()
""")


def test_fixed_zoom_hands_off_the_visible_size_and_coalesces_rapid_changes():
    run_node(r"""
(async()=>{
 ctx.owns=false;open();
 const term=screens.at(-1),host=field('session-terminal'),shown=[];
 adapter.setFontListener(size=>shown.push(size));
 host.clientWidth=1300;host.clientHeight=690;
 tick(0);await flush();
 const fitted=term.options.fontSize;
 assert(Number.isInteger(fitted)&&fitted>16&&fitted<32);
 assert.equal(adapter.zoomSize(),fitted);
 assert.equal(shown.at(-1),fitted);
 let changes=0;
 const options=term.options;
 term.options=new Proxy(options,{set(obj,key,value){if(key==='fontSize')changes++;obj[key]=value;return true;}});
 for(const delta of [1,1,-1,1,-1])adapter.preferences({size:adapter.zoomSize()+delta,auto:false});
 tick(0);await flush();
 assert.equal(changes,1);
 assert.equal(term.options.fontSize,fitted+1);
 assert.equal(shown.at(-1),fitted+1);
 host.clientHeight=480;adapter.scheduleFit();tick(0);await flush();
 assert.equal(term.options.fontSize,fitted+1,'a window resize respects manual sizing');
 adapter.preferences({size:16,auto:true});tick(0);await flush();
 assert.equal(shown.at(-1),16,'reset uses the new viewport');
 host.clientHeight=690;adapter.scheduleFit();tick(0);await flush();
 assert.equal(shown.at(-1),fitted);
 adapter.preferences({size:29,auto:false});tick(0);await flush();
 adapter.preferences({size:16,auto:true});
 adapter.preferences({size:adapter.zoomSize()+1,auto:false});
 tick(0);await flush();
 assert.equal(shown.at(-1),fitted+1,'a step immediately after reset starts at the fitted size');
 assert.deepEqual([term.cols,term.rows],[80,24]);
 assert.deepEqual(calls,[]);
})()
""")


def test_telnet_writer_uses_negotiated_grid_when_session_metadata_arrives():
    run_node(r"""
(async()=>{
 open();tick(0);await flush();
 const terminal=screens.at(-1);
 assert.deepEqual([terminal.cols,terminal.rows],[80,24]);
 ctx.cols=132;ctx.rows=40;adapter.render();
 await adapter.write('远端画面\r\n',false);
 assert.deepEqual([terminal.cols,terminal.rows],[132,40]);
 assert.deepEqual(terminal.writes.at(-1),{text:'远端画面\r\n',cols:132,rows:40});
 assert(!terminal.options.disableStdin);
 assert.deepEqual(calls,[],'Telnet geometry is negotiated by transport at open');
})()
""")


def test_typing_before_resize_reaches_the_pty_uses_the_visible_grid():
    run_node(r"""
(async()=>{
 ctx.protocol='ssh';open();tick(0);
 const term=screens.at(-1);
 term.input("A");await flush();
 assert.equal(calls.length,1);
 assert.equal(calls[0].path,'sessions/a/input');
 assert.deepEqual([...calls[0].params.grid],[100,32]);
 tick(80);await flush();
 assert.equal(calls.length,1,'acknowledged size must not be sent twice');
 term.input("B");await flush();
 assert(!('grid' in calls.at(-1).params));
 fitSize={cols:47,rows:25};adapter.scheduleFit();tick(0);
 let finish;
 response=(path,params)=>path.endsWith('/resize') ? new Promise(resolve=>finish=resolve)
     : Promise.resolve({id:ctx.id,request_id:params.request_id,written:true});
 tick(80);await flush();
 term.input("C");await flush();
 assert.equal(calls.at(-1).path,'sessions/a/input');
 assert.deepEqual([...calls.at(-1).params.grid],[47,25]);
 finish({});await flush();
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
 assert(field('session-activity-panel').hidden);
 showOptions(false);assert.equal(adapter.mode(),'direct');assert(field('session-output').hidden);
 assert(!field('session-activity-panel').hidden);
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


def test_observer_fit_only_applies_to_plain_shells_and_never_changes_remote_pty():
    run_node(r"""
(async()=>{
 ctx.protocol='ssh';ctx.owns=false;open();
 const terminal=screens.at(-1);
 tick(0);assert.deepEqual([terminal.cols,terminal.rows],[80,24],'unclassified observer retains PTY geometry');
 ctx.fitObserver=true;adapter.render();await adapter.write('',false);
 assert.deepEqual([terminal.cols,terminal.rows],[100,32]);
 fitSize={cols:136,rows:38};adapter.scheduleFit();tick(0);tick(80);await flush();
 assert.deepEqual([terminal.cols,terminal.rows],[136,38]);
 assert(terminal.options.disableStdin);

 ctx.id='profile';ctx.fitObserver=false;ctx.cols=72;ctx.rows=20;
 adapter.reset(ctx.id);adapter.render();tick(0);await flush();
 assert.deepEqual([screens.at(-1).cols,screens.at(-1).rows],[72,20],'application profiles retain their PTY grid');

 ctx.id='telnet';ctx.protocol='telnet';ctx.fitObserver=true;
 adapter.reset(ctx.id);adapter.render();tick(0);tick(80);await flush();
 const telnet=screens.at(-1);
 await adapter.write('普通输出\r\n',false);
 assert.deepEqual([telnet.cols,telnet.rows],[136,38],'plain Telnet output wraps locally');
 ctx.owns=true;adapter.render();tick(0);tick(80);await flush();
 assert.deepEqual([telnet.cols,telnet.rows],[136,38]);
 await adapter.write(geometryOperation+'固定位置',false);
 assert.deepEqual([telnet.cols,telnet.rows],[72,20],'Telnet applications use negotiated geometry');
 assert(telnet.writes.filter(write=>write.text.includes(geometryOperation)).every(write=>write.cols===72&&write.rows===20));
 assert.deepEqual(calls,[],'all observer geometry is browser-local');
})()
""")


def test_ssh_fit_survives_owner_resize_and_split_alternate_screen_return_without_replay():
    run_node(r"""
(async()=>{
 ctx.owns=false;ctx.protocol='ssh';ctx.fitObserver=true;open();
 const term=screens.at(-1);
 await adapter.write('历史\r\n',false);
 ctx.owns=true;adapter.render();tick(0);await flush();
 await adapter.write('控制方输入\r\n',false);
 ctx.cols=105;ctx.rows=42;ctx.owns=false;adapter.render();tick(0);await flush();
 fitSize={cols:110,rows:37};adapter.scheduleFit();tick(0);await flush();
 assert.deepEqual([term.cols,term.rows],[110,37]);
 term.beforePaint=()=>{if(term.writes.at(-1).text.includes('\x1b[?1049h'))term.buffer.active.type='alternate';};
 await adapter.write('\x1b[?1049h'+geometryOperation+'应用',false);
 assert.deepEqual([term.cols,term.rows],[105,42]);
 await adapter.write('末尾\x1b[?1049',false);
 term.buffer.active.type='normal';
 await adapter.write('l\r\n回到 Shell\r\n',false);
 assert.deepEqual([term.cols,term.rows],[110,37]);
 await adapter.write('继续输出\r\n',false);
 fitSize={cols:86,rows:25};adapter.scheduleFit();tick(0);tick(80);await flush();
 assert.deepEqual([term.cols,term.rows],[86,25]);
 assert.equal(term.output.split('历史').length,2);
 assert.equal(term.output.split('控制方输入').length,2);
 assert.equal(term.output.split('应用').length,2);
 assert.equal(term.output.split('继续输出').length,2);
 assert.deepEqual(calls,[],'local layout never writes to the server');
})()
""")


def test_newly_identified_shell_can_reflow_its_first_prompt_redraw():
    run_node(r"""
(async()=>{
 ctx.owns=false;ctx.protocol='ssh';ctx.fitObserver=false;open();tick(0);await flush();
 const term=screens.at(-1),host=field('session-terminal');
 assert.equal(host.dataset.grid,'fixed');
 ctx.fitObserver=true;requiredColumns=22;fitSize={cols:145,rows:35};
 await adapter.write('workflow history> \r\x1b[Kplain shell\r\n',false);
 assert.equal(host.dataset.grid,'fit','an initial native grid does not prove a narrow window');
 assert.deepEqual([term.cols,term.rows],[145,35]);
 assert.deepEqual(calls,[]);
})()
""")


def test_observer_can_refit_after_a_narrow_window_requires_native_redraw():
    run_node(r"""
(async()=>{
 ctx.owns=false;ctx.protocol='ssh';ctx.fitObserver=true;open();
 const term=screens.at(-1), transcript='a prompt to be erased\r\x1b[Knew output\r\n';
 requiredColumns=22;
 await adapter.write(transcript,false);
 assert.deepEqual([term.cols,term.rows],[100,32]);
 fitSize={cols:20,rows:32};adapter.scheduleFit();tick(0);await flush();
 assert.equal(field('session-terminal').dataset.grid,'fixed');
 assert.deepEqual([term.cols,term.rows],[80,24]);
 const host=field('session-terminal');
 host.clientWidth=300;host.clientHeight=190;
 adapter.preferences({size:20,auto:false});tick(0);await flush();
 host.scrollLeft=110;host.scrollTop=96;host.handlers.scroll();
 await adapter.write('next row\r\n',false);
 assert.equal(host.scrollLeft,110,'new output respects a panned native screen');
 adapter.preferences({size:24,auto:false});tick(0);await flush();
 assert.equal(Math.round(host.scrollLeft),132,'a failed refit must keep the same column');
 assert.equal(field('session-follow-output').hidden,false);
 host.clientWidth=1580;host.clientHeight=1200;
 fitSize={cols:130,rows:36};adapter.scheduleFit();tick(0);await flush();
 assert.equal(field('session-terminal').dataset.grid,'fit');
 assert.deepEqual([term.cols,term.rows],[130,36]);
 assert.equal(term.output,transcript+'next row\r\n');
 assert.equal(host.scrollLeft,0);
 assert.deepEqual(calls,[]);
})()
""")


def test_finished_observer_replay_does_not_resize_the_new_writers_font():
    run_node(r"""
(async()=>{
 ctx.owns=false;ctx.protocol='ssh';ctx.fitObserver=true;open();
 const term=screens.at(-1), opening='opening output\r\n';
 await adapter.write(opening,false);
 field('session-terminal').clientWidth=1024;
 const write=term.write.bind(term);
 let releaseReplay;
 term.write=(data,done)=>write(data,()=>{
   if(data===opening && !releaseReplay) releaseReplay=done;
   else done();
 });
 const replay=adapter.write(geometryOperation,false);
 await flush();assert(releaseReplay);
 ctx.owns=true;adapter.render();tick(0);await flush();
 assert.equal(field('session-terminal').dataset.grid,'fit');
 assert.equal(term.options.fontSize,14);
 releaseReplay();await replay;
 assert.equal(term.options.fontSize,14,'a late fixed-view repaint cannot scale the active writer');
 ctx.blocked=true;adapter.render();tick(0);await flush();
 assert.equal(term.options.fontSize,14,'temporarily blocking SSH input keeps the writer font');
})()
""")


def test_observer_fit_replays_from_opening_at_native_size_before_geometry_sensitive_output():
    run_node(r"""
(async()=>{
 ctx.owns=false;ctx.protocol='ssh';ctx.fitObserver=true;open();tick(0);
 const term=screens.at(-1), prefix='启动\r\nuser@host $ ', first='build.sh\r\n构建完成\r\n',
   second='部署中\r\n', sensitive=geometryOperation+'原始画面\r\n';
 await adapter.write(prefix+first,false,[{id:'build',index:prefix.length}]);
 const fittedAnchor=term.anchor;
 await adapter.write(second,false);
 assert.deepEqual([term.cols,term.rows],[100,32]);assert(term.output.endsWith(second));

 await adapter.write(sensitive,false);
 assert.deepEqual([term.cols,term.rows],[80,24]);
 assert.equal(term.output,prefix+first+second+sensitive);
 assert(term.writes.filter(write=>write.text.includes(geometryOperation)).every(write=>write.cols===80&&write.rows===24));
 assert(fittedAnchor.isDisposed);
 assert(adapter.locateCommand('build'),'the original command remains locatable after replay');
 assert.equal(term.anchor.prefix,prefix,'the command anchor was rebuilt at the original prompt');
 fitSize={cols:142,rows:41};adapter.scheduleFit();tick(0);tick(80);await flush();
 assert.deepEqual([term.cols,term.rows],[80,24],'geometry-sensitive sessions retain their PTY thereafter');
 assert.deepEqual(calls,[]);
})()
""")


def test_zoom_round_trip_keeps_history_even_when_all_remaining_rows_fit():
    run_node(r"""
(async()=>{
 ctx.owns=false;ctx.protocol='ssh';ctx.fitObserver=true;open();tick(0);await flush();
 const term=screens.at(-1),active=term.buffer.active;
 Object.assign(active,{baseY:100,viewportY:92,cursorY:20});
 term.scrollToLine=row=>{active.viewportY=Math.min(active.baseY,row);};
 const resize=async (rows,baseY)=>{
   term.afterResize=()=>{active.viewportY=active.baseY=baseY;};
   fitSize={cols:100,rows};adapter.scheduleFit();tick(0);await flush();
 };
 await resize(55,77);
 assert.equal(active.viewportY,77,'last row fits on screen');
 await resize(48,84);
 await resize(32,100);
 assert.equal(active.viewportY,92,'return to the same history line after zooming back in');
 await resize(55,77);
 await adapter.write('new output\r\n',false);
 await resize(32,101);
 assert.equal(active.viewportY,101,'new output at the visible bottom ends the zoom gesture');
 assert.deepEqual(calls,[]);
})()
""")


def test_zoom_keeps_the_same_part_of_a_wrapped_log_when_its_last_row_disappears():
    run_node(r"""
(async()=>{
 ctx.owns=false;ctx.protocol='ssh';ctx.fitObserver=true;open();tick(0);await flush();
 const term=screens.at(-1),active=term.buffer.active;
 Object.assign(active,{baseY:100,viewportY:42,cursorY:20});
 // A wide glyph wraps before the last column. The third row starts at
 // offset 199, which temporarily fits in the first row at 200 columns.
 active.getLine=row=>({
   isWrapped:row>40 && row<40+Math.ceil(240/term.cols),
   getCell:col=>({getWidth:()=>row===41 && col===0 ? 2 : 1,
                  getCode:()=>term.cols===100 && row===40 && col===99 ? 0 : 65})
 });
 const resize=async (cols,expected)=>{
   term.afterResize=()=>{
     active.viewportY=active.baseY;
     if(term.anchor?.line===42 && cols>120)term.anchor.dispose();
   };
   fitSize={cols,rows:32};adapter.scheduleFit();tick(0);await flush();
   assert.equal(active.viewportY,expected);
 };
 await resize(150,41);
 await resize(200,40);
 await resize(100,42);
 await resize(150,41);
 term.scrollToLine(27);
 await resize(100,27);
 assert.deepEqual(calls,[]);
})()
""")


def test_observer_fit_preserves_following_and_detached_scroll_position_through_replay():
    run_node(r"""
(async()=>{
 ctx.owns=false;ctx.protocol='ssh';ctx.fitObserver=true;open();tick(0);
 const term=screens.at(-1), active=()=>term.buffer.active;
 const prefix='prompt $ ', output='script.sh\r\ncommand output\r\n';
 await adapter.write('先前的输出\r\n',false);
 active().baseY=18;active().viewportY=18;
 term.beforePaint=()=>{active().baseY=13;active().viewportY=11;};
 // Switching between a fitted shell and its native grid still needs replay.
 ctx.fitObserver=false;ctx.cols=115;ctx.rows=30;adapter.scheduleFit();tick(0);await flush();
 assert.equal(active().viewportY,13,'a follower remains at the live bottom');

 Object.assign(active(),{baseY:0,viewportY:0,cursorY:1});
 term.beforePaint=undefined;
 await adapter.write(prefix+output,false,[{id:'reference',index:prefix.length}]);
 assert.equal(term.anchor.line,1);
 Object.assign(active(),{baseY:18,viewportY:4});
 term.afterResize=()=>{active().cursorY=2;};
 term.beforePaint=()=>{
   if(term.output.endsWith(output))Object.assign(active(),{baseY:15,viewportY:14});
 };
 ctx.fitObserver=true;fitSize={cols:130,rows:28};adapter.scheduleFit();tick(0);await flush();
 assert.equal(term.anchor.line,2);
 assert.equal(active().viewportY,5,'a detached viewer remains three rows from the rebuilt command anchor');

 Object.assign(active(),{baseY:17,viewportY:4});
 term.beforePaint=()=>{
   if(term.output.endsWith(output)){
     Object.assign(active(),{baseY:16,viewportY:2});
     term.anchor.dispose();
   }
 };
 ctx.fitObserver=false;ctx.cols=146;ctx.rows=34;adapter.scheduleFit();tick(0);tick(80);await flush();
 assert.equal(active().viewportY,3,'after eviction the viewer remains detached near its prior distance from bottom');
 assert(!adapter.locateCommand('reference'),'an evicted anchor cannot claim exact command location');
 assert.deepEqual(calls,[]);
})()
""")


def test_observer_fit_falls_back_on_log_gap_and_never_reuses_evicted_command_anchors():
    run_node(r"""
(async()=>{
 ctx.owns=false;ctx.protocol='ssh';ctx.fitObserver=true;open();tick(0);
 const term=screens.at(-1);
 await adapter.write('prompt $ before-gap.sh\r\n',false,[{id:'old',index:9}]);
 assert(adapter.locateCommand('old'));
 await adapter.write('日志留存尾部\r\n',true);
 assert.deepEqual([term.cols,term.rows],[80,24]);
 assert(!term.output.includes('before-gap.sh'));
 assert(term.output.includes('输出记录有缺口')&&term.output.includes('日志留存尾部'));
 assert(!adapter.locateCommand('old'));
 await adapter.write(geometryOperation+'留存画面',false);
 assert(term.writes.filter(write=>write.text.includes(geometryOperation)).every(write=>write.cols===80&&write.rows===24));
 assert.deepEqual(calls,[]);
})()
""")



def test_observer_zoom_reflows_in_place_and_bounds_opening_cache():
    run_node(r"""
(async()=>{
 ctx.owns=false;ctx.protocol='ssh';ctx.fitObserver=true;open();tick(0);
 const term=screens.at(-1), prefix='user@host $ ', first='compile.sh\r\nfirst command output\r\n';
 await adapter.write(prefix+first,false,[{id:'compile',index:prefix.length}]);
 const openingAnchor=term.anchor, openingWrites=term.writes.length;
 adapter.preferences({size:17,auto:false});
 fitSize={cols:145,rows:41};adapter.scheduleFit();tick(0);await flush();
 assert.deepEqual([term.cols,term.rows],[145,41]);
 assert.equal(term.output,prefix+first,'viewport reflow does not duplicate the opening page');
 assert(!openingAnchor.isDisposed&&adapter.locateCommand('compile'));
 assert.equal(term.writes.length,openingWrites,'a zoom must not clear and replay visible output');

 const oversized='x'.repeat(513*1024);
 await adapter.write(oversized,false);
 assert.deepEqual([term.cols,term.rows],[145,41],'long plain output remains fitted');
 assert.equal(term.output,prefix+first+oversized);
 const writes=term.writes.length;
 fitSize={cols:159,rows:43};adapter.scheduleFit();tick(0);tick(80);await flush();
 assert.deepEqual([term.cols,term.rows],[159,43]);
 assert.equal(term.writes.length,writes,'the bounded opening cache was dropped, not replayed');
 assert(adapter.locateCommand('compile'));
 await adapter.write(geometryOperation+'定位',false);
 assert.deepEqual([term.cols,term.rows],[80,24]);
 assert.equal(term.writes.at(-1).cols,80);
 assert.equal(term.output,prefix+first+oversized+geometryOperation+'定位');
 assert.deepEqual(calls,[]);
})()
""")
