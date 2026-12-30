"""Run the shipped testing UI script across submit, configuration and recovery journeys."""
import json
from pathlib import Path
import shutil

import pytest

from frontend_scenario import run_scenario


NODE = shutil.which("node")
SCRIPT = Path(__file__).parents[1] / "src/remote_mng/assets/dashboard/testing.js"
TERMINAL = SCRIPT.with_name("terminal-text.js")
DETAIL_VIEWS = SCRIPT.with_name("help.js")
pytestmark = pytest.mark.skipif(not NODE, reason="Node is required for real testing UI script checks")

HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs'); const vm = require('node:vm'); const {webcrypto} = require('node:crypto');
class Element {
 constructor(tag,id=''){this.tagName=tag;this.id=id;this.children=[];this.handlers={};this.dataset={};this.hidden=false;this.disabled=false;this.checked=false;this.textContent='';this._value='';this.classList={toggle(){},add(){},remove(){}};}
 get options(){return this.children.filter(n=>n.tagName==='option');}
 get selectedOptions(){return this.options.filter(n=>n.selected);}
 get value(){return this._value;}
 set value(v){const str=String(v);this._value=this.tagName==='select'&&!this.options.some(n=>n.value===str)?'':str;}
 append(...nodes){for(const n of nodes){n.parent=this;this.children.push(n);}if(this.tagName==='select'&&!this.options.some(n=>n.value===this._value))this._value=this.options[0]?.value||'';}
 prepend(...nodes){for(const n of nodes)n.parent=this;this.children.unshift(...nodes);}
 replaceChildren(...nodes){this.children=[];this.append(...nodes);}
 remove(){if(this.parent)this.parent.children=this.parent.children.filter(n=>n!==this);}
 contains(node){return this===node||this.children.some(n=>n.contains(node));}
 addEventListener(name,fn){(this.handlers[name]||=[]).push(fn);}
 setAttribute(name,value){this[name]=value;} removeAttribute(name){delete this[name];}
 showModal(){this.open=true;} close(){this.open=false;} scrollIntoView(){} focus(){document.activeElement=this;}
 async fire(name,extra={}){for(const fn of this.handlers[name]||[])await fn({currentTarget:this,target:this,preventDefault(){},...extra});}
 click(){return this.fire('click');}
}
const selectIds=new Set(['test-run-target','test-run-name','test-device-target','test-device-profile']);
const elements=new Map();
const document={handlers:{},body:new Element('body'),activeElement:null,
 getElementById(id){if(!elements.has(id))elements.set(id,new Element(selectIds.has(id)?'select':'div',id));return elements.get(id);},
 createElement(tag){return new Element(tag);},querySelectorAll(){return [];},querySelector(){return {hidden:false};},
 addEventListener(name,fn){(this.handlers[name]||=[]).push(fn);},
 dispatchEvent(event){for(const fn of this.handlers[event.type]||[])fn(event);},
 emit(name,detail){this.dispatchEvent({type:name,detail});}};
const $=id=>document.getElementById(id), calls=[], notices=[], downloads=[], ticks=[];
const saved={devices:{lab:{profile:'ctp',resources:['board-1'],enabled:true}},definitions:{safe:{description:'Safe test',allowed_targets:['lab'],parameters:{duration:{type:'integer',minimum:1,maximum:30,default:2}},command:'TI {run_id} {duration}',timeout_seconds:30,mode:'sync',start_pattern:'START {run_id}',success_pattern:'END {run_id} PASS',failure_pattern:'END {run_id} FAIL',enabled:true,validation:'simulator',risk:'low',parser_version:'1',metrics:{}}},settings:{max_queue:100,archive_max_bytes:1048576,min_free_bytes:1048576}};
let configuration=structuredClone(saved),revision='rev-1',customApi=null,confirmValue=true;
let records=[{id:'run-1',target:'lab',test:'safe',state:'queued',verdict:'not_evaluated',request_id:'stable',resources:['board-1'],evidence:[]}];
async function api(path,method='GET',body={}){
 calls.push({path,method,body:structuredClone(body)});
 if(customApi){const v=customApi(path,method,body);if(v!==undefined)return v;}
 if(path==='admin')return {targets:[{name:'lab'}],profiles:[{name:'ctp'}]};
 if(path==='testing/config'&&method==='GET')return {revision,config:structuredClone(configuration)};
 if(path==='testing/catalog')return {devices:[{target:'lab',control:{paused:false}}],tests:[]};
 if(path.startsWith('testing/runs?limit=100')){
  const query=decodeURIComponent(path.match(/(?:\?|&)query=([^&]*)/)?.[1]||'').toLowerCase();
  return {runs:structuredClone(records.filter(row=>[row.id,row.target,row.test].some(value=>String(value).toLowerCase().includes(query))))};
 }
 if(path==='testing/preflight')return {ready:true,allowed:true,revision,command_preview:'TI RUN_ID '+body.parameters.duration};
 if(path==='testing/run')return {...records[0],request_id:body.request_id};
 if(path==='testing/config'&&method==='POST'){if(!body.dry_run){configuration=structuredClone(body.config);revision='rev-2';}return {revision,dry_run:body.dry_run,diff:['changed']};}
 if(path.match(/^testing\/runs\/[^/]+\/report/))return {report:{events:[{event:'accepted'}],metrics:{},comparison:[]}};
 if(path.match(/^testing\/runs\/[^/]+\/logs/))return {data:'',next_offset:0,eof:true,size:0};
 if(path.match(/^testing\/runs\/[^/]+$/))return structuredClone(records.find(r=>path.endsWith(r.id))||records[0]);
 if(path.endsWith('/resolve'))return {state:'completed',verdict:'unknown'};
 if(path.endsWith('/cancel'))return {state:'running',cancel_requested:true};
 if(path.endsWith('/reconcile'))return {state:'needs_attention'};
 if(path==='testing/resume'||path==='testing/pause')return {};
 throw Error('Unexpected '+path);
}
const context={document,window:{rmgDashboard:{api,confirm:async()=>confirmValue,hasToken:()=>true,notice:v=>notices.push(v),download:async(path,body)=>{downloads.push({path,body});return new Blob(['zip']);}}},crypto:webcrypto,Date,Map,Set,URL:{createObjectURL:()=> 'blob:test',revokeObjectURL(){}},Blob,JSON,Object,Number,String,queueMicrotask,CustomEvent:class{constructor(type,{detail}){this.type=type;this.detail=detail;}},confirm:()=>confirmValue,setInterval:fn=>ticks.push(fn),setTimeout,clearTimeout,console};
function allText(n){return n.textContent+n.children.map(allText).join('');}
async function flush(){for(let i=0;i<10;i++)await new Promise(setImmediate);}
async function load(){vm.runInNewContext(fs.readFileSync(TERMINAL_PATH,'utf8'),context);vm.runInNewContext(fs.readFileSync(DETAIL_VIEWS_PATH,'utf8'),context);vm.runInNewContext(fs.readFileSync(SCRIPT_PATH,'utf8'),context);document.emit('rmg:navigate','testing');await flush();}
async function choose(){ $('test-run-target').value='lab';await $('test-run-target').fire('change');$('test-run-name').value='safe';await $('test-run-name').fire('change'); }
async function preflight(){await $('test-run-form').fire('submit',{submitter:$('test-preflight')});await flush();}
"""


def run_node(script):
    source = (
        HARNESS.replace("SCRIPT_PATH", json.dumps(str(SCRIPT)))
        .replace("TERMINAL_PATH", json.dumps(str(TERMINAL)))
        .replace("DETAIL_VIEWS_PATH", json.dumps(str(DETAIL_VIEWS)))
        + script
    )
    run_scenario(NODE, source, timeout=25)


def test_unselected_test_is_distinct_from_device_without_applicable_definitions():
    run_node(r"""
(async()=>{
  configuration.definitions.second=structuredClone(configuration.definitions.safe);
  await load();$('test-run-target').value='lab';await $('test-run-target').fire('change');
  assert($('test-run-description').hidden);
  assert($('test-run-name').children.some(option=>option.value==='safe'));
  configuration.definitions.safe.allowed_targets=['another-device'];
  configuration.definitions.second.allowed_targets=['another-device'];
  await $('testing-refresh').click();await flush();
  assert(!$('test-run-description').hidden);
  assert($('test-run-description').textContent.includes('暂无可运行的测试'));
  assert(calls.every(c=>c.method==='GET'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_open_and_poll_are_read_only_and_preflight_never_runs_a_test():
    run_node(r"""
(async()=>{await load();for(const tick of ticks)tick();await flush();assert(calls.every(c=>c.method==='GET'));await choose();await preflight();assert.equal(calls.filter(c=>c.path==='testing/run').length,0);assert.equal($('test-submit').hidden,false);assert(allText($('test-run-preview')).includes('TI RUN_ID 2'));await $('test-submit').click();await flush();const run=calls.find(c=>c.path==='testing/run');assert.equal(run.body.expected_revision,'rev-1');assert.equal(run.body.parameters.duration,2);assert.equal($('test-run-detail').hidden,false);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_unique_test_choices_require_preview_and_changing_device_invalidates_it():
    run_node(r"""
(async()=>{
 await load();
 assert.equal($('test-run-target').value,'lab');assert.equal($('test-run-name').value,'safe');
 assert(calls.every(call=>call.method==='GET'));
 const parameter=$('test-run-parameters').children[0].children[0];parameter.value='17';await parameter.fire('input');
 configuration.devices.other={...configuration.devices.lab};
 configuration.definitions.safe.allowed_targets.push('other');
 await $('testing-refresh').click();await flush();
 assert.equal($('test-run-parameters').children[0].children[0],parameter);
 await preflight();assert.equal($('test-submit').hidden,false);
 $('test-run-target').value='other';await $('test-run-target').fire('change');
 assert.equal($('test-submit').hidden,true);assert.equal($('test-run-name').value,'safe');
 await $('test-submit').click();assert(!calls.some(call=>call.path==='testing/run'));
 await preflight();
 assert.deepEqual(calls.filter(call=>call.path==='testing/preflight').map(call=>[call.body.target,call.body.parameters.duration]),[['lab',17],['other',2]]);
 $('test-run-target').value='lab';await $('test-run-target').fire('change');
 assert.equal($('test-run-parameters').children[0].children[0].value,'17');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_test_submit_receipt_does_not_interrupt_a_new_record_selection():
    run_node(r"""
(async()=>{
 records.push({...records[0],id:'other-run'});
 await load();await choose();await preflight();
 let receive;customApi=path=>path==='testing/run'?new Promise(resolve=>receive=resolve):undefined;
 const submit=$('test-submit').click();await flush();
 await $('test-runs').children[1].click();await flush();
 receive({...records[0],request_id:calls.find(c=>c.path==='testing/run').body.request_id});await submit;await flush();
 assert($('test-detail-subtitle').textContent.endsWith('other-run'));
 assert.equal($('test-new-run').textContent,'查看提交结果');
 await $('test-new-run').click();await $('test-view-accepted').click();await flush();
 assert($('test-detail-subtitle').textContent.endsWith('run-1'));
 assert.equal(calls.filter(call=>call.path==='testing/run').length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_automatic_preview_never_runs_a_test_or_steals_focus():
    run_node(r"""
(async()=>{
 await load();await choose();
 const control=$('test-run-parameters').children[0].children[0];
 control.focus();control.value='5';await control.fire('input');control.value='8';await control.fire('input');
 await new Promise(resolve=>setTimeout(resolve,380));await flush();
 assert.equal(document.activeElement,control);
 assert.equal(calls.filter(c=>c.path==='testing/preflight').length,1);
 assert.equal($('test-submit').hidden,false);
 assert(allText($('test-run-preview')).includes('TI RUN_ID 8'));
 assert(!calls.some(c=>c.path==='testing/run'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_automatic_test_selection_uses_the_manager_eligible_pairs():
    run_node(r"""
(async()=>{
 configuration.devices.other={...configuration.devices.lab};
 const rule={...configuration.definitions.safe,allowed_targets:['lab','other']};
 configuration.definitions={safe:rule,blocked:rule};
 customApi=path=>path==='testing/config'?{revision,config:configuration,runnable_targets:{safe:['lab'],blocked:[]}}:undefined;
 await load();await new Promise(resolve=>setTimeout(resolve,300));await flush();
 assert.equal($('test-run-target').value,'lab');assert.equal($('test-run-name').value,'safe');
 assert.equal(calls.filter(c=>c.path==='testing/preflight').length,1);
 assert.equal(calls.filter(c=>c.path==='testing/run').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_test_run_rows_and_subtitle_read_the_bound_name():
    run_node(r"""
(async()=>{
 records[0].target_display_name='第一代验证板';
 customApi=path=>path==='admin'?{targets:[{name:'lab',display_name:'新板'}],profiles:[]}:undefined;
 await load();
 assert.equal($('test-run-target').value,'lab');
 assert(allText($('test-runs')).includes('第一代验证板'));
 await $('test-runs').children[0].click();await flush();
 assert.equal($('test-detail-subtitle').textContent,'第一代验证板 · run-1');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_pending_request_blocks_automatic_preview_even_while_history_loads():
    run_node(r"""
(async()=>{
 const original={target:'lab',test:'safe',request_id:'ui-test-'+'a'.repeat(32)};
 let stored=JSON.stringify(original),finish;
 context.sessionStorage={getItem:()=>stored,removeItem:()=>stored=null};
 customApi=path=>{
   if(path.startsWith('testing/runs?'))return new Promise(resolve=>finish=resolve);
   if(path.startsWith('testing/requests?'))throw Error('receipt unavailable');
 };
 await load();await new Promise(resolve=>setTimeout(resolve,280));await flush();
 assert.equal(calls.filter(c=>c.path.startsWith('testing/requests?')).length,1);
 assert.equal(calls.filter(c=>c.path==='testing/preflight').length,0);
 finish({runs:[]});await flush();
 assert.equal($('test-submit').hidden,true);assert.equal($('test-submit-retry').hidden,false);
 assert.equal($('test-run-target').disabled,true);
 await $('test-submit').click();assert.equal(calls.filter(c=>c.path==='testing/run').length,0);
 customApi=path=>path.startsWith('testing/requests?')?{...records[0],...original}:undefined;
 await $('test-submit-retry').click();await flush();
 assert.equal(stored,null);assert.equal($('test-run-detail').hidden,false);
 await $('test-new-run').click();await flush();
 assert.equal($('test-run-target').disabled,false);assert.equal($('test-run-target').value,'lab');
 assert.equal(calls.filter(c=>c.path==='testing/run').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_late_preflight_cannot_displace_a_recovered_request():
    run_node(r"""
(async()=>{
 await load();await choose();
 let finish;
 customApi=path=>{
   if(path==='testing/preflight')return new Promise(resolve=>finish=resolve);
   if(path.startsWith('testing/requests?'))throw Error('receipt unavailable');
 };
 await preflight();
 const old={target:'lab',test:'safe',request_id:'ui-test-'+'b'.repeat(32)};
 context.sessionStorage={getItem:()=>JSON.stringify(old)};
 await $('testing-refresh').click();await flush();
 finish({ready:true,revision:'rev-1',command_preview:'stale'});await flush();
 assert.equal($('test-submit').hidden,true);assert.equal($('test-submit-retry').hidden,false);
 assert.equal(calls.filter(c=>c.path.endsWith('request_id='+old.request_id)).length,1);
 assert.equal(calls.filter(c=>c.path==='testing/run').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_lost_submission_queries_only_original_receipt_and_freezes_parameters():
    run_node(r"""
(async()=>{
 await load();await choose();await preflight();
 let query,requestId,lookups=0;
 customApi=(path,method,body)=>{
   if(path==='testing/run'){requestId=body.request_id;query='testing/requests?target=lab&request_id='+encodeURIComponent(body.request_id);throw Error('response lost');}
   if(path===query){assert.equal(method,'GET');assert.equal(Object.keys(body).length,0);if(++lookups===1)throw Error('no receipt yet');return {...records[0],request_id:requestId};}
 };
 const response=$('test-submit').click();await flush();
 assert.equal($('test-run-target').disabled,true);assert.equal($('test-submit-retry').hidden,true);
 await response;await flush();assert.equal(lookups,2);
 assert.equal(calls.filter(c=>c.path==='testing/run').length,1);
 assert.equal($('test-run-target').disabled,false);assert.equal($('test-submit-retry').hidden,true);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_late_preflight_cannot_enable_stale_submit_after_parameter_change():
    run_node(r"""
(async()=>{await load();await choose();let resolve;customApi=(path)=>path==='testing/preflight'?new Promise(r=>resolve=r):undefined;await $('test-run-form').fire('submit');await flush();const input=$('test-run-parameters').children[0].children[0];input.value='5';await input.fire('input');resolve({ready:true,revision:'rev-1'});await flush();assert.equal($('test-submit').hidden,true);assert.equal(calls.filter(c=>c.path==='testing/run').length,0);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_config_preview_then_apply_and_poll_does_not_overwrite_settings_edit():
    run_node(r"""
(async()=>{await load();$('test-setting-queue').value='7';for(const tick of ticks)tick();await flush();assert.equal($('test-setting-queue').value,'7');await $('test-settings-form').fire('submit');await flush();assert.equal($('test-change-dialog').open,true);assert.equal(configuration.settings.max_queue,100);await $('test-change-apply').click();await flush();assert.equal(configuration.settings.max_queue,7);const writes=calls.filter(c=>c.path==='testing/config'&&c.method==='POST');assert.deepEqual(writes.map(c=>c.body.dry_run),[true,false]);assert(writes.every(c=>c.body.expected_revision==='rev-1'));})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_unknown_stays_unknown_and_manual_release_requires_confirmation():
    run_node(r"""
(async()=>{records[0]={...records[0],state:'needs_attention',verdict:'unknown',reason:'connection_lost'};await load();await $('test-runs').children[0].click();await flush();assert.equal($('test-resolve').hidden,false);assert(allText($('test-detail-advice')).includes('不要重新提交'));await $('test-resolve').click();$('test-resolve-note').value='Verified on device';await $('test-resolve-form').fire('submit');await flush();assert.equal(calls.filter(c=>c.path.endsWith('/resolve')).length,0);$('test-resolve-confirm').checked=true;await $('test-resolve-form').fire('submit');await flush();assert.equal(calls.filter(c=>c.path.endsWith('/resolve')).length,1);assert.equal(calls.filter(c=>c.path==='testing/resume').length,0);assert.equal($('test-detail-verdict').textContent,'结果未知');})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_raw_export_is_separate_explicit_action_and_remote_html_is_text():
    run_node(r"""
(async()=>{records[0].test='<img src=x onerror=alert(1)>';await load();await $('test-runs').children[0].click();await flush();assert.equal($('test-detail-title').textContent,records[0].test);await $('test-export').click();await flush();assert.equal(downloads[0].body.include_raw,false);$('test-export-raw').checked=true;confirmValue=false;await $('test-export').click();await flush();assert.equal(downloads.length,1);confirmValue=true;await $('test-export').click();await flush();assert.equal(downloads[1].body.confirm_raw,true);assert(calls.filter(c=>c.path.includes('/logs')).every(c=>!c.path.includes('raw')));})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_device_configuration_edit_preserves_saved_test_definitions():
    run_node(r"""
(async()=>{
 configuration.definitions.safe.metrics={errors:{type:'integer',pattern:'errors=(?<value>\\d+)'}};
 const definitions=structuredClone(configuration.definitions);
 await load();$('test-device-target').value='lab';await $('test-device-target').fire('change');
 $('test-device-resources').value='board-updated';await $('test-device-form').fire('input');
 await $('test-device-form').fire('submit');await flush();
 const preview=calls.find(c=>c.path==='testing/config'&&c.method==='POST');
 assert.deepEqual(preview.body.config.definitions,definitions);
 assert.deepEqual(preview.body.config.devices.lab.resources,['board-updated']);
 assert.equal(preview.body.dry_run,true);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_cleanup_requires_preview_plan_and_keeps_recorded_verdict():
    run_node(r"""
(async()=>{records[0]={...records[0],state:'completed',verdict:'fail',resource_held:false};customApi=(path,method,body)=>{if(path.endsWith('/cleanup')){if(!body.dry_run)records[0].archive_cleaned=true;return {plan:'exact-plan',files:[{size:12}],bytes:12};}};await load();await $('test-runs').children[0].click();await flush();assert.equal($('test-cleanup').hidden,false);await $('test-cleanup').click();await flush();assert.equal(records[0].archive_cleaned,undefined);assert.equal($('test-cleanup-preview').open,true);await $('test-cleanup-apply').click();await flush();const cleanup=calls.filter(c=>c.path.endsWith('/cleanup'));assert.deepEqual(cleanup.map(c=>c.body.dry_run),[true,false]);assert.equal(cleanup[1].body.expected_plan,'exact-plan');assert.equal($('test-detail-verdict').textContent,'失败');assert($('test-log-output').textContent.includes('归档已按明确操作清理'));assert.equal($('test-export').disabled,true);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_switching_run_drops_late_log_response():
    run_node(r"""
(async()=>{records.push({...records[0],id:'run-2'});await load();let resolve;customApi=(path)=>{if(path.startsWith('testing/runs/run-1/logs'))return new Promise(r=>resolve=r);if(path.startsWith('testing/runs/run-2/logs'))return {data:'ONLY_SECOND\n',next_offset:12,eof:true};};const first=$('test-runs').children[0].click();await flush();await $('test-runs').children[1].click();await flush();resolve({data:'STALE_FIRST\n',next_offset:12,eof:true});await first;await flush();assert.equal($('test-log-output').textContent,'ONLY_SECOND\n');assert($('test-detail-subtitle').textContent.endsWith('run-2'));})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_preflight_needs_explicit_ready_and_blank_numeric_parameter_never_posts():
    run_node(r"""
(async()=>{await load();await choose();const input=$('test-run-parameters').children[0].children[0];input.value='';await preflight();assert.equal(calls.filter(c=>c.path==='testing/preflight').length,0);input.value='2';customApi=path=>path==='testing/preflight'?{revision:'rev-1',message:'incomplete'}:undefined;await preflight();assert.equal($('test-submit').hidden,true);await $('test-submit').click();assert.equal(calls.filter(c=>c.path==='testing/run').length,0);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_submit_while_original_request_inflight_does_not_create_concurrent_request():
    run_node(r"""
(async()=>{await load();await choose();await preflight();let resolve;customApi=path=>path==='testing/run'?new Promise(r=>resolve=r):undefined;const first=$('test-submit').click();await flush();assert.equal($('test-submit-retry').hidden,true);await $('test-submit-retry').click();assert.equal(calls.filter(c=>c.path==='testing/run').length,1);resolve({...records[0],request_id:calls.find(c=>c.path==='testing/run').body.request_id});await first;await flush();assert.equal($('test-submit-retry').hidden,true);assert.equal($('test-run-target').disabled,false);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_terminal_action_selects_exact_session_without_claiming_or_replaying():
    run_node(r"""
(async()=>{records[0].session_id='terminal-for-this-run';await load();await $('test-runs').children[0].click();await flush();let selection;document.addEventListener('rmg:select-session',event=>selection=event.detail);await $('test-terminal').click();assert.equal(selection.id,'terminal-for-this-run');assert.equal(calls.filter(c=>c.method==='POST').length,0);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_config_refresh_keeps_dirty_settings_and_draft_revision():
    run_node(r"""
(async()=>{await load();$('test-setting-queue').value='9';await $('test-settings-form').fire('input');revision='rev-remote';configuration.settings.max_queue=25;await $('testing-refresh').click();await flush();assert.equal($('test-setting-queue').value,'9');await $('test-settings-form').fire('submit');await flush();const preview=calls.find(c=>c.path==='testing/config'&&c.method==='POST');assert.equal(preview.body.expected_revision,'rev-1');assert.equal(preview.body.config.settings.max_queue,9);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_history_filters_are_read_only():
    run_node(r"""
(async()=>{records.push({...records[0],id:'attention-run',target:'second-device',state:'needs_attention',verdict:'unknown'});await load();$('test-run-search').value='second-device';await $('test-run-search').fire('input');assert.equal($('test-runs').children.length,1);assert(allText($('test-runs')).includes('second-device'));assert.equal(calls.filter(c=>c.method==='POST').length,0);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_raw_export_confirmation_cannot_follow_a_changed_run_selection():
    run_node(r"""
(async()=>{
 let accept;context.window.rmgDashboard.confirm=()=>new Promise(resolve=>{accept=resolve;});
 records.push({...records[0],id:'run-2'});await load();await $('test-runs').children[0].click();await flush();
 $('test-export-raw').checked=true;const firstExport=$('test-export').click();await flush();
 await $('test-runs').children[1].click();await flush();accept(true);await firstExport;
 assert.equal(downloads.length,0);
 const secondExport=$('test-export').click();await flush();accept(true);await secondExport;
 assert.equal(downloads.length,1);assert.equal(downloads[0].path,'testing/runs/run-2/export');assert.equal(downloads[0].body.confirm_raw,true);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_delayed_discard_keeps_new_test_device_changes():
    run_node(r"""
(async()=>{
 let accept;context.window.rmgDashboard.confirm=()=>new Promise(resolve=>{accept=resolve;});
 customApi=path=>path==='admin'?{targets:[{name:'lab'},{name:'other'}],profiles:[{name:'ctp'}]}:undefined;
 await load();$('test-device-target').value='lab';await $('test-device-target').fire('change');
 $('test-device-resources').value='old-draft';await $('test-device-form').fire('input');
 $('test-device-target').value='other';const switching=$('test-device-target').fire('change');await flush();
 $('test-device-resources').value='newer-draft';await $('test-device-form').fire('input');accept(true);await switching;
 assert.equal($('test-device-target').value,'lab');assert.equal($('test-device-resources').value,'newer-draft');
 $('test-device-target').value='other';const retry=$('test-device-target').fire('change');await flush();accept(false);await retry;
 assert.equal($('test-device-target').value,'lab');assert.equal($('test-device-resources').value,'newer-draft');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_cancel_queued_confirmation_does_not_become_a_running_device_cancel():
    run_node(r"""
(async()=>{
 let accept;context.window.rmgDashboard.confirm=()=>new Promise(resolve=>{accept=resolve;});
 await load();await $('test-runs').children[0].click();await flush();const queuedCancel=$('test-cancel').click();await flush();
 records[0]={...records[0],state:'running'};await $('testing-refresh').click();await flush();accept(true);await queuedCancel;
 assert.equal(calls.filter(call=>call.path.endsWith('/cancel')).length,0);
 const runningCancel=$('test-cancel').click();await flush();accept(true);await runningCancel;
 assert.equal(calls.filter(call=>call.path.endsWith('/cancel')).length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_switch_hides_old_actions_until_the_matching_detail_loads():
    run_node(r"""
(async()=>{
 records[0]={...records[0],state:'needs_attention',verdict:'unknown'};
 records.push({...records[0],id:'run-2',test:'other'});
 await load();await $('test-runs').children[0].click();await flush();
 await $('test-resolve').click();$('test-resolve-note').value='Checked first device';$('test-resolve-confirm').checked=true;
 let rejectDetail;customApi=path=>path==='testing/runs/run-2'?new Promise((_,reject)=>{rejectDetail=reject;}):undefined;
 const pending=$('test-runs').children[1].click();await flush();
 assert.equal($('test-run-detail').hidden,true);
 await $('test-resolve').click();$('test-resolve-confirm').checked=true;
 await $('test-resolve-form').fire('submit');await $('test-reconcile').click();await $('test-report-json').click();
 assert.equal(calls.filter(c=>c.method==='POST').length,0);
 rejectDetail(Error('detail unavailable'));await pending;await flush();assert($('test-run-detail').hidden);
 customApi=null;await $('test-runs').children[1].click();await flush();assert(!$('test-run-detail').hidden);
 assert(allText($('test-detail-subtitle')).includes('run-2'));assert.equal($('test-resolve-note').value,'');
 await $('test-resolve').click();$('test-resolve-note').value='Checked second device';$('test-resolve-confirm').checked=true;
 await $('test-resolve-form').fire('submit');await flush();
 const sent=calls.filter(c=>c.method==='POST');assert.equal(sent.length,1);assert.equal(sent[0].path,'testing/runs/run-2/resolve');
 assert.deepEqual(sent[0].body,{note:'Checked second device',confirm:true,expected_state:'needs_attention'});
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_returning_to_a_run_requires_a_fresh_confirmation_and_cleanup_plan():
    run_node(r"""
(async()=>{
 let accept;context.window.rmgDashboard.confirm=()=>new Promise(resolve=>{accept=resolve;});
 records.push({...records[0],id:'run-2'});await load();
 const select=async index=>{await $('test-runs').children[index].click();await flush();};
 await select(0);
 const staleCancel=$('test-cancel').click();await flush();
 await select(1);await select(0);accept(true);await staleCancel;
 assert(!calls.some(c=>c.path.endsWith('/cancel')));
 const freshCancel=$('test-cancel').click();await flush();accept(true);await freshCancel;
 const cancels=calls.filter(c=>c.path.endsWith('/cancel'));
 assert.equal(cancels.length,1);assert.equal(cancels[0].path,'testing/runs/run-1/cancel');
 assert.equal(cancels[0].body.expected_state,'queued');
 records[0]={...records[0],state:'completed'};await select(0);
 let complete;customApi=path=>path.endsWith('/cleanup')?new Promise(resolve=>{complete=resolve;}):undefined;
 const stalePreview=$('test-cleanup').click();await flush();await select(1);await select(0);
 complete({plan:'old-plan',files:[]});await stalePreview;
 assert(!$('test-cleanup-preview').open);await $('test-cleanup-apply').click();
 assert(!calls.some(c=>c.path.endsWith('/cleanup')&&c.body.dry_run===false));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_out_of_order_refresh_cannot_restore_an_older_state_or_wrong_details():
    run_node(r"""
(async()=>{
 await load();await $('test-runs').children[0].click();await flush();
 let finish;customApi=path=>path==='testing/runs/run-1'?new Promise(resolve=>{finish=resolve;}):undefined;
 const poll=$('testing-refresh').click();await flush();
 customApi=null;records[0]={...records[0],state:'running'};await $('test-runs').children[0].click();await flush();
 finish({...records[0],state:'queued'});await poll;
 assert.equal($('test-cancel').textContent,'请求设备取消');
 customApi=path=>path==='testing/runs/run-1'?{...records[0],id:'other'}:undefined;
 await $('test-runs').children[0].click();await flush();
 assert($('test-run-detail').hidden);await $('test-cancel').click();
 assert(!calls.some(c=>c.method==='POST'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_ending_uncertain_query_does_not_unlock_an_inflight_retry():
    run_node(r"""
(async()=>{
 let accept,retryResolve;context.window.rmgDashboard.confirm=()=>new Promise(resolve=>{accept=resolve;});
 await load();await choose();await preflight();
 customApi=path=>path==='testing/run'?Promise.reject(Error('response lost')):undefined;
 await $('test-submit').click();await new Promise(resolve=>setTimeout(resolve,1570));await flush();
 const dismiss=$('test-submit-dismiss').click();await flush();
 customApi=path=>path.startsWith('testing/requests?')?new Promise(resolve=>{retryResolve=resolve;}):undefined;
 const lookup=$('test-submit-retry').click();await flush();accept(true);await dismiss;await flush();
 assert.equal($('test-run-target').disabled,true);assert.equal($('test-submit').hidden,true);
 retryResolve({...records[0],request_id:calls.find(c=>c.path==='testing/run').body.request_id});await lookup;await flush();assert.equal($('test-run-target').disabled,false);
 assert.equal(calls.filter(call=>call.path==='testing/run').length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_config_preview_returning_after_lock_cannot_reopen_confirmation():
    run_node(r"""
(async()=>{await load();let resolve;customApi=(path,method)=>path==='testing/config'&&method==='POST'?new Promise(r=>resolve=r):undefined;await $('test-settings-form').fire('submit');await flush();await document.emit('rmg:console-lock');resolve({revision:'rev-1',diff:['changed']});await flush();assert.equal($('test-change-dialog').open,false);await $('test-change-apply').click();assert.equal(calls.filter(c=>c.path==='testing/config'&&c.method==='POST').length,1);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_delayed_config_preview_does_not_interrupt_navigation_or_changed_draft():
    run_node(r"""
(async()=>{
 await load();
 const switchTo=async tab=>{document.emit('rmg:view-changed',{view:'testing',testing:{tab}});await flush();};
 async function previewWhile(move){
   await switchTo('devices');
   let reply;customApi=(path,method,body)=>path==='testing/config'&&method==='POST'&&body.dry_run?new Promise(resolve=>{reply=resolve;}):undefined;
   await $('test-settings-form').fire('submit');await flush();
   await move();reply({revision:'rev-1',diff:['changed']});await flush();
   assert(!$('test-change-dialog').open);
 }
 await previewWhile(()=>switchTo('run'));
 await previewWhile(async()=>{document.emit('rmg:view-changed',{view:'files'});document.emit('rmg:view-changed',{view:'testing'});});
 await previewWhile(async()=>{$('test-setting-queue').value='7';await $('test-settings-form').fire('input');});
 await $('test-change-apply').click();
 assert(!calls.some(call=>call.path==='testing/config'&&call.method==='POST'&&!call.body.dry_run));
 customApi=null;await $('test-settings-form').fire('submit');await flush();
 assert($('test-change-dialog').open);assert.equal($('test-setting-queue').value,'7');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_old_config_apply_response_cannot_close_a_new_preview():
    run_node(r"""
(async()=>{
 await load();$('test-setting-queue').value='7';await $('test-settings-form').fire('input');await $('test-settings-form').fire('submit');await flush();
 let applied;customApi=(path,method,body)=>path==='testing/config'&&method==='POST'&&!body.dry_run?new Promise(resolve=>{applied=resolve;}):undefined;
 const previousApply=$('test-change-apply').click();await flush();await $('test-change-close').click();
 $('test-setting-queue').value='9';await $('test-settings-form').fire('input');await $('test-settings-form').fire('submit');await flush();
 applied({revision:'rev-2'});await previousApply;
 assert.equal($('test-change-dialog').open,true);assert.equal($('test-setting-queue').value,'9');
 assert.notEqual($('testing-message').textContent,'测试配置已保存。');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_reenter_testing_refreshes_connections_without_rebuilding_run_parameters():
    run_node(r"""
(async()=>{
 await load();await choose();const parameter=$('test-run-parameters').children[0].children[0];parameter.value='17';await parameter.fire('input');await preflight();
 $('test-device-target').value='lab';$('test-device-profile').value='ctp';
 const configReads=calls.filter(call=>call.path==='testing/config'&&call.method==='GET').length;
 customApi=path=>path==='admin'?{targets:[{name:'lab'},{name:'new-ssh'}],profiles:[{name:'ctp'},{name:'new-profile'}]}:undefined;
 document.emit('rmg:view-changed',{view:'testing'});await flush();
 assert($('test-device-target').options.some(option=>option.value==='new-ssh'));
 assert($('test-device-profile').options.some(option=>option.value==='new-profile'));
 assert.equal($('test-device-target').value,'lab');assert.equal($('test-device-profile').value,'ctp');
 assert.equal($('test-run-parameters').children[0].children[0],parameter);assert.equal(parameter.value,'17');
 assert.equal($('test-run-target').value,'lab');assert.equal($('test-run-name').value,'safe');assert.equal($('test-submit').hidden,false);
 assert.equal(calls.filter(call=>call.path==='testing/config'&&call.method==='GET').length,configReads);
 const adminReads=calls.filter(call=>call.path==='admin').length;
 for(const tick of ticks)tick();await flush();assert.equal(calls.filter(call=>call.path==='admin').length,adminReads);
 assert.equal(calls.filter(call=>call.path==='testing/run').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_reference_refresh_preserves_device_draft_and_original_revision():
    run_node(r"""
(async()=>{
 await load();$('test-device-target').value='lab';await $('test-device-target').fire('change');
 $('test-device-resources').value='my-unsaved-board';await $('test-device-form').fire('input');
 revision='external-revision';configuration.settings.max_queue=999;
 customApi=path=>path==='admin'?{targets:[{name:'lab'},{name:'new-ssh'}],profiles:[{name:'ctp'},{name:'new-profile'}]}:undefined;
 document.emit('rmg:view-changed',{view:'testing'});await flush();
 assert($('test-device-target').options.some(option=>option.value==='new-ssh'));
 assert.equal($('test-device-target').value,'lab');assert.equal($('test-device-profile').value,'ctp');assert.equal($('test-device-resources').value,'my-unsaved-board');
 await $('test-device-form').fire('submit');await flush();
 const preview=calls.find(call=>call.path==='testing/config'&&call.method==='POST');
 assert(preview.body.dry_run&&preview.body.expected_revision==='rev-1');
 assert.deepEqual(preview.body.config.devices.lab.resources,['my-unsaved-board']);
 assert.equal(preview.body.config.settings.max_queue,100);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_reference_refresh_keeps_a_removed_selection_visible_until_user_changes_it():
    run_node(r"""
(async()=>{
 await load();$('test-device-target').value='lab';await $('test-device-target').fire('change');
 $('test-device-resources').value='keep-draft';await $('test-device-form').fire('input');
 customApi=path=>path==='admin'?{targets:[{name:'replacement'}],profiles:[{name:'replacement-profile'}]}:undefined;
 document.emit('rmg:view-changed',{view:'testing'});await flush();
 assert.equal($('test-device-target').value,'lab');assert.equal($('test-device-profile').value,'ctp');
 assert($('test-device-target').options.find(option=>option.value==='lab').textContent.includes('已移除'));
 assert($('test-device-profile').options.find(option=>option.value==='ctp').textContent.includes('已移除'));
 assert.equal($('test-device-resources').value,'keep-draft');assert(calls.every(call=>call.method==='GET'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_entering_during_poll_queues_one_reference_refresh_instead_of_losing_it():
    run_node(r"""
(async()=>{
 await load();let finishPoll,block=true;
 const adminReads=calls.filter(call=>call.path==='admin').length;
 customApi=path=>{
  if(path==='testing/runs?limit=100'&&block){block=false;return new Promise(resolve=>finishPoll=resolve);}
  if(path==='admin')return {targets:[{name:'lab'},{name:'added-during-poll'}],profiles:[{name:'ctp'}]};
 };
 ticks[0]();await flush();document.emit('rmg:view-changed',{view:'testing'});document.emit('rmg:view-changed',{view:'testing'});
 assert.equal(calls.filter(call=>call.path==='admin').length,adminReads);
 finishPoll({runs:records});await flush();
 assert.equal(calls.filter(call=>call.path==='admin').length,adminReads+1);
 assert($('test-device-target').options.some(option=>option.value==='added-during-poll'));
 assert(calls.every(call=>call.method==='GET'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_edit_immediately_after_saving_during_a_slow_poll_uses_committed_revision():
    run_node(r"""
(async()=>{
 await load();let finishPoll;
 customApi=path=>path==='testing/runs?limit=100'&&!finishPoll ? new Promise(resolve=>finishPoll=resolve):undefined;
 ticks[0]();await flush();
 $('test-setting-queue').value='7';await $('test-settings-form').fire('input');
 await $('test-settings-form').fire('submit');await flush();await $('test-change-apply').click();await flush();
 assert.equal(configuration.settings.max_queue,7);
 $('test-setting-queue').value='9';await $('test-settings-form').fire('input');
 await $('test-settings-form').fire('submit');await flush();
 const preview=calls.filter(c=>c.path==='testing/config'&&c.method==='POST').at(-1);
 assert.equal(preview.body.expected_revision,'rev-2');assert.equal(preview.body.config.settings.max_queue,9);
 const reads=calls.filter(c=>c.method==='GET'&&c.path==='testing/config').length;
 finishPoll({runs:records});await flush();
 assert.equal(calls.filter(c=>c.method==='GET'&&c.path==='testing/config').length,reads+1);
 assert.equal($('test-setting-queue').value,'9');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_device_settings_preserve_draft_without_interrupting_navigation():
    run_node(r"""
(async()=>{
 await load();$('test-setting-queue').value='7';await $('test-settings-form').fire('input');
 const adminReads=calls.filter(call=>call.path==='admin').length;
 customApi=path=>path==='admin'?{targets:[{name:'lab'},{name:'new-from-tab'}],profiles:[{name:'ctp'}]}:undefined;
 context.window.rmgDashboard.confirm=async()=>assert.fail('A retained draft must not interrupt tab navigation');
 document.emit('rmg:view-changed',{view:'testing',testing:{tab:'devices'}});
 await flush();assert.equal(calls.filter(call=>call.path==='admin').length,adminReads+1);
 assert($('test-device-target').options.some(option=>option.value==='new-from-tab'));assert.equal($('test-setting-queue').value,'7');
 calls.length=0;ticks[0]();await flush();assert(calls.some(c=>c.path==='testing/catalog'));assert(!calls.some(c=>c.path.startsWith('testing/runs')));
 document.hidden=true;calls.length=0;ticks[0]();await flush();assert.equal(calls.length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_explicit_pause_reason_is_readable_without_relabeling_unknown_reasons():
    run_node(r"""
(async()=>{
 let reason='explicit_pause';customApi=path=>path==='testing/catalog'?{devices:[{target:'lab',control:{paused:true,reason}}]}:undefined;
 await load();assert(allText($('test-devices')).includes('手动暂停'));assert(!allText($('test-devices')).includes('explicit_pause'));
 reason='vendor-specific-reason';ticks[0]();await flush();assert(allText($('test-devices')).includes('vendor-specific-reason'));
 records[0].control={paused:true};
 let opened;document.addEventListener('rmg:open-testing',event=>{opened=event.detail.tab;});
 await $('test-runs').children[0].click();await flush();
 assert.equal($('test-queue-settings').hidden,false);
 await $('test-queue-settings').click();assert.equal(opened,'devices');
 records[0].control.paused=false;ticks[0]();await flush();
 assert.equal($('test-queue-settings').hidden,true);
 assert(calls.every(call=>call.method==='GET'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")



def test_select_test_event_loads_exact_run_without_starting_or_canceling_work():
    run_node(r"""
(async()=>{
 await load();records.push({id:'run-blocking',target:'lab',test:'safe',state:'needs_attention',verdict:'unknown',resources:['board-1'],evidence:[]});
 calls.length=0;document.emit('rmg:select-test',{id:'run-blocking'});await flush();
 assert(calls.some(c=>c.path==='testing/runs/run-blocking'));
 assert(calls.some(c=>c.path==='testing/runs/run-blocking/report'));
 assert(!calls.some(c=>c.method==='POST'));assert.equal($('test-run-detail').hidden,false);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_contextual_routes_open_test_drafts_and_exact_records_read_only():
    run_node(r"""
(async()=>{
 configuration.devices.other={profile:'ctp',resources:['board-2'],enabled:true};
 configuration.definitions.otherOnly={...configuration.definitions.safe,allowed_targets:['other']};
 customApi=path=>path==='admin'?{targets:[{name:'lab'},{name:'other'}],profiles:[{name:'ctp'}]}:undefined;
 await load();await choose();calls.length=0;
 const enter=async testing=>{
  context.window.rmgNavigation={view:'testing',testing};
  document.emit('rmg:view-changed',{view:'testing',pane:'tests',testing});await flush();
 };
 await enter({tab:'run',target:'other'});
 assert.equal($('test-run-target').value,'other');
 assert.equal($('test-run-name').value,'otherOnly');
 assert.equal($('test-run-work')['data-run-view'],'draft');
 await enter({tab:'devices',target:'lab'});
 assert.equal($('test-device-target').value,'lab');
 assert.equal($('test-device-resources').value,'board-1');
 records.push({id:'run-historic',target:'lab',test:'safe',state:'completed',verdict:'pass',evidence:[]});
 await enter({tab:'run',id:'run-historic'});
 assert.equal($('test-run-work')['data-run-view'],'record');
 assert(calls.some(call=>call.path==='testing/runs/run-historic'));
 assert($('test-detail-subtitle').textContent.endsWith('run-historic'));
 assert(calls.every(call=>call.method==='GET'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")
