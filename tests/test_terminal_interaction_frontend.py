"""Browser-side trust and ownership transitions, without a device or clipboard."""
import pytest

from test_console_usability_frontend import NODE, run_node as console
from test_direct_terminal_frontend import run_node as terminal

pytestmark = pytest.mark.skipif(not NODE, reason="Node is required for terminal interaction checks")


OBSERVER = r"""
ctx={...ctx,owns:false,idleClaimable:true,generation:3,cursor:144};
realm.document={activeElement:null};
Terminal.prototype.onKey=function(listener){this.key=listener;};
const makeAdapter=window.rmgDirectTerminal;
window.rmgDirectTerminal=options=>makeAdapter({...options,context:()=>({...ctx}),claimed(lease,original){
 assert.equal(original.lease,100);
 if(ctx.owns&&ctx.lease!==lease)return false;
 ctx={...ctx,lease,owns:true,idleClaimable:false};
 return true;
}});
open();const term=screens.at(-1),box=term.textarea,grid=field("session-terminal-grid");
realm.document.activeElement=box;
function click(){grid.handlers.pointerdown({button:0,isTrusted:true});}
function key(data,options={}){
 const e={type:'keydown',key:data,eventPhase:2,isTrusted:true,...options};
 if(term.handleKey(e)){term.key({domEvent:e});term.input(data);}
 e.eventPhase=0;
}
function paste(value,trusted=true){
 const e={type:'paste',isTrusted:trusted,eventPhase:2};
 grid.handlers.paste(e);term.input(value);e.eventPhase=0;
}
function receipt(params){return {id:'a',request_id:params.request_id,written:true,
 claimed:!!params.claim_if_idle,control_changed_at:110};}
response=async(path,params)=>receipt(params);
"""


def test_takeover_requires_a_real_gesture_not_focus_device_replies_copy_or_shortcuts():
    terminal(OBSERVER + r"""
(async()=>{
 assert.equal(field('session-type-hint').hidden,false);
 adapter.focus();key('x');term.input('\x1b[6;8R');tick(12);
 assert.equal(calls.length,0);
 click();
 term.input('\x1b[?1;2c');term.input('\x1b[A');term.input('\x1b[I');
 key('c',{ctrlKey:true});key('d',{ctrlKey:true});key('z',{ctrlKey:true});key('q',{altKey:true});
 term.selection='selected';key('c',{metaKey:true});key('d',{isTrusted:false});
 paste('script',false);key('\x1b[1;2R');tick(12);assert.equal(calls.length,0);
 ctx.idleClaimable=false;adapter.render();key('ignored');tick(12);
 assert.equal(field('session-type-hint').hidden,true);
 assert.equal(calls.length,0);assert(term.options.disableStdin);
 ctx.idleClaimable=true;adapter.render();click();key('a');box.handlers.blur();tick(12);
 assert.equal(calls.length,0);assert(!adapter.pending('a'));
 click();key('b');ctx.cursor++;adapter.render();tick(12);
 assert.equal(calls.length,0);assert(!adapter.pending('a'));
 click();key('c');ctx.generation++;tick(12);assert.equal(calls.length,0);
 click();key('d');ctx.lease++;adapter.render();tick(12);assert.equal(calls.length,0);
})()
""")


def test_ime_immediate_enter_and_fast_following_keys_use_only_one_idle_grant():
    terminal(OBSERVER + r"""
(async()=>{
 let ack;response=async(path,p)=>p.claim_if_idle?new Promise(resolve=>{ack=()=>resolve(receipt(p));}):receipt(p);
 click();box.handlers.compositionstart({isTrusted:true});
 key('n',{isComposing:true});key('i',{isComposing:true});
 grid.handlers.input({type:'input',inputType:'insertCompositionText',isTrusted:true,data:'你好'});
 box.handlers.compositionend({data:'你好',isTrusted:false});
 term.input('你好');key('\r');tick(12);await flush();
 assert.equal(calls.length,1);
 assert.deepEqual({...calls[0].params},{request_id:'1',expected_control_changed_at:100,data:'你好\r',
   claim_if_idle:true,expected_input_generation:3,expected_cursor:144});
 key('r');key('u');
 // A poll announcing this page's successful claim can arrive before the receipt.
 ctx={...ctx,owns:true,idleClaimable:false,lease:110,generation:4,cursor:154};adapter.render();
 key('n');tick(12);assert.equal(calls.length,1);
 ack();await flush();assert.equal(calls.length,2);
 assert.deepEqual({...calls[1].params},{request_id:'2',data:'run',expected_control_changed_at:110});
 assert(!adapter.pending('a'));
})()
""")


def test_cutover_cannot_resend_paste_after_takeover_race_or_transport_loss():
    terminal(OBSERVER + r"""
(async()=>{
 click();let reject;
 response=async()=>new Promise((resolve,no)=>{reject=no;});
 paste('SECRET'.repeat(500));await Promise.resolve();key('x');assert.equal(calls.length,1);
 reject(Object.assign(Error('changed'),{details:{business_input:'not_sent'}}));await flush();
 assert(!adapter.pending('a'));assert(!JSON.stringify([...storage]).includes('SECRET'));
 assert.equal(calls.length,1);
 click();paste('confidential');await Promise.resolve();key('y');
 response=async()=>{throw Error('still offline');};
 reject(Error('network'));await flush();
 assert(adapter.pending('a'));key('z');tick(12);assert.equal(calls.length,3);
 assert(!JSON.stringify([...storage]).includes('confidential'));
 const request=calls[1].params.request_id;
 response=async()=>({id:'a',request_id:request,written:true});
 await field('session-direct-query').click();tick(12);await flush();
 assert.equal(calls[2].path,'sessions/a/inputs/'+request);assert.equal(calls.length,4);
 assert.deepEqual(calls[2],calls[3]);assert.equal(calls[2].params,undefined);
 assert(!adapter.pending('a'));
})()
""")


def test_reply_after_another_lease_cannot_deliver_buffered_keys():
    terminal(OBSERVER + r"""
(async()=>{
 click();let done;
 response=async(path,p)=>new Promise(resolve=>{done=()=>resolve(receipt(p));});
 key('a');await Promise.resolve();key('b');ctx={...ctx,owns:true,lease:115};adapter.render();
 done();await flush();tick(12);
 assert.equal(calls.length,1);assert(!adapter.pending('a'));
})()
""")


def test_arrow_before_enter_and_bracketed_paste_keep_the_first_gesture_distinct():
    terminal(OBSERVER + r"""
(async()=>{
 click();key('\x1b[A',{key:'ArrowUp'});key('\r');
 tick(12);await flush();
 assert.deepEqual(calls.map(c=>c.params.data),['\x1b[A','\r']);
 assert.equal(calls[0].params.claim_if_idle,true);assert(!calls[1].params.claim_if_idle);
 assert.equal(calls[1].params.expected_control_changed_at,110);
})()
""")
    terminal(OBSERVER + r"""
(async()=>{
 const text='\x1b[200~'+'z'.repeat(2039)+'\x1b[201~';
 click();paste(text);key('\r');tick(12);await flush();
 assert.equal(calls.length,2);
 assert.equal(calls[0].params.data,text.slice(0,-6));
 assert.equal(calls[1].params.data,'\x1b[201~\r');
 assert(!calls[1].params.claim_if_idle);
})()
""")


def test_ime_cancellation_and_focus_loss_during_claim_do_not_leak_text_to_the_next_controller():
    terminal(OBSERVER + r"""
(async()=>{
 click();box.handlers.compositionstart({isTrusted:true});
 box.handlers.compositionend({data:'fake',isTrusted:false});term.input('fake');
 box.handlers.compositionstart({isTrusted:true});
 box.handlers.compositionend({data:'',isTrusted:true});
 tick(12);assert.equal(calls.length,0);
 let done;response=async(path,p)=>new Promise(resolve=>{done=()=>resolve(receipt(p));});
 key('a');await Promise.resolve();key('b');
 realm.document.activeElement=null;box.handlers.blur();
 done();await flush();
 assert.equal(calls.length,1);assert(!adapter.pending('a'));assert.equal(calls[0].params.data,'a');
})()
""")


def test_command_refresh_during_xterm_write_delivers_each_receipt_once():
    console(r"""
(async()=>{
 let refresh,finishWrite;
 const received=[],cursors=[];
 context.window.rmgDirectTerminal=()=>({
   reset(){},render(){},pending(){return false;},focus(){},scheduleFit(){},discardUnsent(){},
   write(data){if(data==='final output')return new Promise(done=>{finishWrite=done;});}
 });
 context.window.rmgTerminalWorkspace=options=>{
   refresh=options.refresh;
   return {sessions(){},last(){},viewed(id){return [id];},changing(){},render(){},pending(){},sending(){},
     observe(record,log,events){
       for(const event of events)received.push([record.id,event.sequence,event.command_receipt.state]);
     }};
 };
 const record={id:'shared',target:'lab',state:'open',owned_by_requester:true,control_changed_at:31};
 customApi=path=>{
   if(!observes(path,record.id))return;
   const query=new URLSearchParams(path.split('?')[1]), after=Number(query.get('after_event'));
   cursors.push([after,Number(query.get('offset'))]);
   const log=after===1?{data:'final output',next_offset:12}:{next_offset:after===2?12:0};
   const page=observation(record,log);
   if(after<2)page.events.push({sequence:after+1,kind:after?'command_update':'input',mode:'shell',
     actor:{kind:'console'},command_receipt:{id:'op',state:after?'succeeded':'running'}});
   page.next_event=Math.min(2,after+1);
   return page;
 };
 load();await flush();await document.emit('rmg:select-session',{id:record.id});
 const inProgress=refresh();await flush();
 assert.equal(typeof finishWrite,'function');
 // An /exec response starts a new read before xterm completes the previous page.
 const replacement=refresh();finishWrite();await Promise.all([inProgress,replacement]);
 assert.deepEqual(cursors,[[0,0],[1,0],[2,12]]);
 assert.deepEqual(received,[['shared',1,'running'],['shared',2,'succeeded']]);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_idle_takeover_requires_the_painted_cursor_and_cannot_overwrite_a_newer_observation():
    console(r"""
(async()=>{
 let terminal,paint;
 context.window.rmgDirectTerminal=options=>{
   terminal=options;
   return {focus(){},pending(){return false;},reset(){},render(){},scheduleFit(){},discardUnsent(){},
           write(){return new Promise(resolve=>{paint=resolve;});}};
 };
 const record={id:'shared',target:'lab',owned_by_requester:false,state:'open',control_changed_at:32,
               idle_claimable:true,cursor:8,input_generation:3};
 customApi=path=>{if(observes(path,'shared'))return observation({...record},{next_offset:record.cursor});};
 load();await flush();const select=document.emit('rmg:select-session',{id:'shared'});await flush();
 assert.equal(terminal.context().idleClaimable,false);
 paint();await select;
 const original=terminal.context();
 assert.equal(original.idleClaimable,true);
 assert.equal(original.cursor,8);assert.equal(original.generation,3);
 record.cursor=9;record.control_changed_at=34;
 const update=dashboard.refreshSessions();await flush();
 assert.equal(terminal.context().idleClaimable,false);
 assert.equal(terminal.claimed(33,original),false);
 paint();await update;
 assert.equal(terminal.context().lease,34);assert(!terminal.context().owns);
})()
""")


@pytest.mark.parametrize("edit", [
    "key('c',{ctrlKey:true})", "key('u',{ctrlKey:true})", "key('w',{ctrlKey:true})",
    "key('\\x1b[3~',{key:'Delete'})", "key('\\x1b[H',{key:'Home'})", "key('\\x1b',{key:'Escape'})",
])
def test_edit_during_takeover_discards_the_tail_and_enter_even_after_acknowledgement(edit):
    terminal(OBSERVER + r"""
(async()=>{
 let ack;
 response=async(path,p)=>p.claim_if_idle?new Promise(resolve=>{ack=()=>resolve(receipt(p));}):receipt(p);
 click();key('e');tick(12);await flush();key('c');key('h');key('o');
 EDIT;key('\r');ack();await flush();
 assert.deepEqual(calls.map(c=>c.params.data),['e']);
 assert.match(notices.at(-1),/首批输入/);
 assert.equal(field('session-direct-loss-count').textContent,'3 字节输入未发送，已从暂存队列移除。');
 key('\r');tick(12);await flush();assert.equal(calls.length,1);
 click();key('x');tick(12);await flush();
 assert.deepEqual(calls.map(c=>c.params.data),['e','x']);
 assert.equal(calls[1].params.expected_control_changed_at,110);
})()
""".replace("EDIT", edit))


def test_cancellation_before_first_dispatch_never_takes_control_and_copy_preserves_typing():
    terminal(OBSERVER + r"""
(async()=>{
 click();key('a');key('c',{ctrlKey:true});key('\r');tick(12);await flush();
 assert.equal(calls.length,0);assert(!adapter.pending('a'));
 click();key('b');term.selection='selected';
 key('Control',{ctrlKey:true});key('c',{ctrlKey:true});term.selection=false;
 key('v',{ctrlKey:true});paste('cd');key('\r');tick(12);await flush();
 assert.deepEqual(calls.map(c=>c.params.data),['bcd\r']);
})()
""")


def test_cancel_keeps_uncertain_receipt_and_cannot_rearm_before_resolution():
    terminal(OBSERVER + r"""
(async()=>{
 let fail;
 response=()=>new Promise((resolve,reject)=>{fail=reject;});
 click();key('e');await Promise.resolve();
 ctx={...ctx,owns:true,idleClaimable:false,lease:110,generation:4,cursor:154};adapter.render();
 key('x');key('c',{ctrlKey:true});click();key('\r');
 response=async()=>({outcome:"unknown"});fail(Error('network'));await flush();
 assert(adapter.pending('a'));assert(!field('session-input-recovery').hidden);
 click();key('\r');tick(12);assert.equal(calls.length,2);
 response=async()=>receipt(calls[0].params);
 await field('session-direct-query').click();key('\r');tick(12);await flush();
 assert.deepEqual(calls.map(c=>c.path),['sessions/a/input','sessions/a/inputs/1','sessions/a/inputs/1']);
 assert.match(notices.at(-1),/点击终端/);assert(!adapter.pending('a'));
})()
""")


WRITER = r"""
let record={id:'s1',target:'lab',state:'open',shared:true,owned_by_requester:true,controller:'this-page',
  controller_source:{kind:'console'},control_changed_at:105,control_state:'owned',has_agent:true};
const responses=[],questions=[],releases=[];
dashboard.confirm=async (message,options)=>{questions.push({message,options});return responses.shift()??false;};
const firstReview={reason:'foreground',foreground:'application',pending_input:true,operation_id:'run-3',confirmation:'first'};
let review=firstReview;
customApi=(path,method,p)=>{
 if(observes(path,'s1'))return observation(structuredClone(record));
 if(path==='sessions/s1/release'){
   releases.push(p);assert.equal(p.smart,true);assert.equal(p.expected_control_changed_at,105);
   if(review&&review.confirmation!==p.confirmation)return {id:'s1',released:false,review};
   record={...record,controller:null,owned_by_requester:false,control_state:'unclaimed',control_changed_at:106};
   return {id:'s1',released:true,control_state:record.control_state,control_changed_at:106};
 }
};
async function select(){load();await flush();await document.emit('rmg:select-session',{id:'s1'});}
"""


def test_review_can_be_cancelled_and_changed_foreground_requires_a_new_confirmation():
    console(WRITER + r"""
(async()=>{
 await select();
 await $('session-release').click();await flush();
 assert.equal(releases.length,1);assert(!releases[0].confirmation);assert(!$('session-release').hidden);
 assert.match(questions[0].message,/应用.*前台/);assert.match(questions[0].message,/run-3/);
 assert.match(questions[0].message,/未提交/);
 const original=customApi;
 customApi=(path,method,p)=>{
    if(p.confirmation==='first')review={...firstReview,foreground:'login',changed:true,confirmation:'second'};
    return original(path,method,p);
 };
 responses.push(true,true);await $('session-release').click();await flush();
 assert.equal(releases.length,4);
 assert.deepEqual(releases.map(r=>r.confirmation),[undefined,undefined,'first','second']);
 assert.match(questions[2].message,/变化.*登录/);assert($('session-release').hidden);
})()
""")


def test_unsubmitted_local_draft_stays_private_and_a_cancel_skips_release():
    console(WRITER + r"""
(async()=>{
 await select();review=null;
 $('session-input').value='private-test';await $('session-release').click();
 assert.match(questions[0].message,/未发送/);assert.equal(releases.length,0);
 assert(!$('session-release').hidden);responses.push(true);
 await $('session-release').click();await flush();assert($('session-release').hidden);
 assert.equal(releases.length,1);assert.equal($('session-input').value,'private-test');
 assert(!JSON.stringify([releases,questions]).includes('private-test'));
})()
""")


def test_continuous_output_preserves_control_instead_of_looping_confirmation_dialogs():
    console(WRITER + r"""
(async()=>{
 await select();
 const original=customApi;
 customApi=(path,method,p)=>{
   if(path==='sessions/s1/release')review={...firstReview,changed:true,confirmation:'new-'+releases.length};
   return original(path,method,p);
 };
 responses.push(true,true,true);
 await $('session-release').click();await flush();
 assert.equal(questions.length,2);
 assert.equal(releases.length,3);
 assert(!$('session-release').hidden);
 assert.match($('session-feedback').textContent,/保留控制权/);
})()
""")


def test_changing_lease_during_handback_dialog_invalidates_confirmation():
    console(WRITER + r"""
(async()=>{
 let accept;dashboard.confirm=()=>new Promise(resolve=>{accept=resolve;});
 await select();const attempt=$('session-release').click();await flush();
 record.control_changed_at=106;await dashboard.refreshSessions();
 accept(true);await attempt;await flush();
 assert.equal(releases.length,1);assert(!$('session-release').hidden);
})()
""")


def test_smart_handback_preserves_new_agent_request_through_both_checks():
    console(WRITER + r"""
(async()=>{
 record.handoff={requests:['123abc45']};await select();
 responses.push(true,true);await $('session-handoff-requests').children[0].click();await flush();
 assert.deepEqual(releases.map(p=>p.next_agent),['123abc45','123abc45']);
 assert.equal(releases[1].confirmation,'first');assert($('session-release').hidden);
})()
""")
