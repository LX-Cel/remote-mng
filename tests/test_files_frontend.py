"""Exercise browser file workflows without connecting to a real device."""
import json
from pathlib import Path
import shutil

import pytest

from frontend_scenario import run_scenario


NODE = shutil.which("node")
SCRIPT = Path(__file__).parents[1] / "src/remote_mng/assets/dashboard/files.js"
pytestmark = pytest.mark.skipif(not NODE, reason="Node is required for shipped files UI checks")

HARNESS = r"""
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),{webcrypto}=require('node:crypto');
class Element {
 constructor(tag,id=''){this.tagName=tag;this.id=id;this.children=[];this.handlers={};this.hidden=false;this.disabled=false;this.checked=false;this.textContent='';this._value='';this.classList={toggle(){},add(){},remove(){}};this.files=[];}
 get options(){return this.children.filter(n=>n.tagName==='option');}
 get value(){return this._value;}
 set value(v){const s=String(v);this._value=this.tagName==='select'&&!this.options.some(n=>n.value===s)?'':s;}
 append(...nodes){for(const n of nodes){n.parent=this;this.children.push(n);}if(this.tagName==='select'&&!this.options.some(n=>n.value===this._value))this._value=this.options[0]?.value||'';}
 insertBefore(item,before){item.remove();item.parent=this;this.children.splice(before?this.children.indexOf(before):this.children.length,0,item);}
 replaceChildren(...nodes){this.children=[];this.append(...nodes);}
 addEventListener(name,fn){(this.handlers[name]||=[]).push(fn);}
 setAttribute(name,v){this[name]=v;} removeAttribute(name){delete this[name];}
 querySelector(selector){for(const child of this.children){if(child.tagName===selector)return child;const found=child.querySelector(selector);if(found)return found;}return null;}
 contains(item){return this===item||this.children.some(child=>child.contains(item));}
 remove(){if(this.parent)this.parent.children=this.parent.children.filter(n=>n!==this);}
 async fire(name,extra={}){for(const fn of this.handlers[name]||[])await fn({target:this,currentTarget:this,preventDefault(){},...extra});}
 click(){if(this.tagName==='a'){saves.push({name:this.download,url:this.href});return;}return this.fire('click');}
 focus(){} scrollIntoView(){}
}
const elements=new Map(),page=new Element('div');page.hidden=true;
const document={handlers:{},body:new Element('body'),getElementById(id){if(!elements.has(id))elements.set(id,new Element(['files-target','files-protocol'].includes(id)?'select':'div',id));return elements.get(id);},createElement(tag){return new Element(tag);},querySelector(){return page;},addEventListener(name,fn){(this.handlers[name]||=[]).push(fn);},async emit(name,detail){for(const fn of this.handlers[name]||[])await fn({type:name,detail});}};
const $=id=>document.getElementById(id),calls=[],uploads=[],downloads=[],saves=[],confirmations=[],ticks=[],memory=new Map();
let authenticated=true,confirmValue=true,customApi=null,customUpload=null,admin={revision:'r1',targets:[
 {name:'lab',target_generation:'lab-generation',target_config_fingerprint:'lab-config',config:{protocol:'ssh'},file_endpoint:{available:true,protocol:'ssh',host:'lab.test',port:22}},
 {name:'other',target_generation:'other-generation',target_config_fingerprint:'other-config',config:{protocol:'telnet',transfer:{host:'transfer.local'}},file_endpoint:{available:true,protocol:'ssh',host:'transfer.local',port:22}}
]},records=[];
const listing={path:'/tmp',parent:'/',entries:[{name:'output',path:'/tmp/output',kind:'directory',size:0,modified:1},{name:'log.txt',path:'/tmp/log.txt',kind:'file',size:12,modified:1},{name:'link',path:'/tmp/link',kind:'symlink'}],truncated:false};
async function api(path,method='GET',body={}){
 calls.push({path,method,body:structuredClone(body)});if(customApi){const v=customApi(path,method,body);if(v!==undefined)return v;}
 if(path==='admin')return structuredClone(admin);
 if(path==='files/transfers'&&method==='GET')return {transfers:structuredClone(records),config_revision:admin.revision,limits:{max_file_bytes:536870912}};
 if(path==='files/list')return {...structuredClone(listing),path:body.path,config_revision:admin.revision};
 if(path==='files/transfers'&&method==='POST'){const row={...body,id:'op-'+records.length,operation_id:'op-'+records.length,state:'running',source:'developer_console'};records.unshift(row);return row;}
 if(path.startsWith('files/requests/'))return {operation_id:'existing',state:'running'};
 if(path==='files/cleanup')return {removed:1};
 throw Error('Unexpected '+path);
}
const window={handlers:{},addEventListener(name,fn){(this.handlers[name]||=[]).push(fn);},rmgDashboard:{api,hasToken:()=>authenticated,confirm:async(message,options)=>{confirmations.push({message,options});return typeof confirmValue==='function'?confirmValue():confirmValue;},upload:async(path,file,progress,signal)=>{uploads.push({path,file});if(customUpload)return customUpload(signal);progress(file.size,file.size);return {upload_id:'stage-1',name:file.name,size:file.size,sha256:'abc'};},download:async(path)=>{downloads.push(path);return new Blob(['data']);}}};
const context={document,window,sessionStorage:{getItem:k=>memory.get(k)||null,setItem:(k,v)=>memory.set(k,v),removeItem:k=>memory.delete(k)},crypto:webcrypto,Date,Map,Set,Promise,JSON,Object,Number,String,Array,URL:{createObjectURL:()=> 'blob:download',revokeObjectURL(){}},setTimeout:()=>0,setInterval:fn=>ticks.push(fn),AbortController,Blob,console};
function allText(el){return el.textContent+el.children.map(allText).join('');}
function find(el,label){if(el.tagName==='button'&&el.textContent===label)return el;for(const child of el.children){const value=find(child,label);if(value)return value;}}
async function flush(){for(let n=0;n<12;n++)await new Promise(setImmediate);}
async function load(){const option=new Element('option');option.value='sftp';$('files-protocol').append(option);const legacy=new Element('option');legacy.value='scp';$('files-protocol').append(legacy);$('files-protocol').value='sftp';$('files-path').value='/tmp';vm.runInNewContext(fs.readFileSync(SCRIPT_PATH,'utf8'),context);page.hidden=false;await document.emit('rmg:view-changed',{view:'files'});await flush();}
async function choose(name='lab'){$('files-target').value=name;await $('files-target').fire('change');}
async function selectFile(name='package.tar.gz',size=10){$('files-input').files=[{name,size}];await $('files-input').fire('change');}
async function submitUpload(){await $('files-upload-form').fire('submit');await flush();}
"""


def run_node(script):
    source = HARNESS.replace("SCRIPT_PATH", json.dumps(str(SCRIPT))) + script
    run_scenario(NODE, source, timeout=25)


def test_open_refresh_and_device_selection_do_not_connect_or_transfer():
    run_node(r"""
(async()=>{await load();assert.equal($('files-target').value,'');assert($('files-workspace').hidden);await choose();assert(!$('files-workspace').hidden);assert($('files-table-wrap').hidden);for(const tick of ticks)tick();await flush();assert(calls.every(c=>c.method==='GET'));assert.equal(uploads.length,0);assert.equal($('files-target').value,'lab');})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_transfer_history_distinguishes_empty_history_from_an_empty_search():
    run_node(r"""
(async()=>{
 await load();
 assert.equal(allText($('files-history')), '暂无传输记录');
 customApi=path=>path.startsWith('files/transfers?') ? {transfers:[],config_revision:'r1'} : undefined;
 $('files-history-search').value='missing';
 await $('files-history-search').fire('input');await flush();
 assert.equal(allText($('files-history')), '没有符合筛选条件的传输记录');
 $('files-history-search').value='';
 await $('files-history-search').fire('input');await flush();
 assert.equal(allText($('files-history')), '暂无传输记录');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_file_channel_names_ssh_account_and_never_inherits_telnet_root_permission():
    run_node(r"""
(async()=>{
 admin.targets=[{...admin.targets[0],name:'lab',config:{protocol:'telnet',username:'root',host:'bmc.test',transfer:{host:'bmc.test',username:'Administrator'}},
   file_endpoint:{available:true,protocol:'ssh',host:'bmc.test',port:22,username:'Administrator'}}];
 await load();await choose();
 assert.equal($('files-path').value,'/tmp');
 const note=$('files-target-note').textContent;
 assert(note.includes('SSH · Administrator（配置值）'));assert(!note.includes('root'));
 assert(note.includes('bmc.test:22'));assert(calls.every(c=>c.method==='GET'));
 await selectFile();confirmValue=false;await submitUpload();
 assert(confirmations[0].message.includes('Administrator'));assert.equal(uploads.length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_menu_transfer_confirmation_displays_resolved_file_route():
    run_node(r"""
(async()=>{admin.targets=[{...admin.targets[0],name:'lab',config:{protocol:'ssh',host:'menu',port:2222,login_steps:[{expect:'menu'}],
transfer:{host:'files'}},file_endpoint:{available:true,host:'files',port:22,username:'uploader'}}];
await load();await choose();await selectFile();confirmValue=false;await submitUpload();
assert(confirmations[0].message.includes('uploader（配置值） · files:22'));assert(!confirmations[0].message.includes(':2222'));
assert.equal(uploads.length,0);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_telnet_without_transfer_channel_shows_configuration_action_and_history():
    run_node(r"""
(async()=>{
 admin.targets=[{name:'lab',config:{protocol:'telnet',host:'bmc.test'}}];
 await load();await choose();
 assert($('files-workspace').hidden);assert(!$('files-configure-channel').hidden);
 assert(!$('files-refresh').disabled);assert(calls.every(c=>c.method==='GET'));
 admin.targets[0].config.transfer={host:'files.test',username:'Administrator'};
 admin.targets[0].file_endpoint={available:true,protocol:'ssh',host:'files.test',port:22,username:'Administrator'};
 await $('files-refresh').click();await flush();
 assert(!$('files-workspace').hidden);assert($('files-configure-channel').hidden);
 assert($('files-target-note').textContent.includes('Administrator'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_permission_recovery_browses_tmp_only_after_click_and_does_not_replay_upload():
    run_node(r"""
(async()=>{
 await load();await choose();await selectFile();
 customApi=(path,method,body)=>{
   if(path==='files/list'&&body.path==='/protected')throw Object.assign(new Error('Permission denied'),{code:'permission_denied'});
 };
 $('files-path').value='/protected';await $('files-browse-form').fire('submit');await flush();
 assert($('files-notice').textContent.includes('SSH 文件账号无权访问'));
 assert(calls.filter(c=>c.path==='files/list').length===1);
 await $('files-tmp').click();await flush();
 assert.equal(calls.filter(c=>c.path==='files/list').length,2);assert.equal($('files-path').value,'/tmp');
 assert.equal(uploads.length,0);assert(!calls.some(c=>c.path==='files/transfers'&&c.method==='POST'));
 assert(!$('files-table-wrap').hidden);assert($('files-tmp').hidden);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_upload_confirmation_defaults_to_no_overwrite_and_shared_operation():
    run_node(r"""
(async()=>{await load();await choose();await selectFile();assert.equal($('files-destination').value,'/tmp/package.tar.gz');assert.equal(uploads.length,0);await submitUpload();const transfer=calls.find(c=>c.path==='files/transfers'&&c.method==='POST');assert(transfer);assert.equal(transfer.body.target,'lab');assert.equal(transfer.body.overwrite,false);assert.equal(transfer.body.expected_revision,'r1');assert.equal(transfer.body.upload_id,'stage-1');assert.equal(uploads.length,1);assert(confirmations[0].message.includes('不覆盖'));assert(allText($('files-history')).includes('网页发起'));assert.equal($('files-pending').hidden,true);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_overwrite_requires_explicit_confirmation_and_cancel_sends_nothing():
    run_node(r"""
(async()=>{await load();await choose();await selectFile();$('files-overwrite').checked=true;confirmValue=false;await submitUpload();assert.equal(uploads.length,0);assert(!calls.some(c=>c.method==='POST'));assert.equal(confirmations[0].options.title,'确认覆盖并上传');confirmValue=true;await submitUpload();assert(calls.find(c=>c.path==='files/transfers'&&c.method==='POST').body.overwrite);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_double_submit_while_confirmation_pending_starts_once():
    run_node(r"""
(async()=>{await load();await choose();await selectFile();let decide;confirmValue=()=>new Promise(r=>decide=r);await $('files-upload-form').fire('submit');await $('files-upload-form').fire('submit');await flush();assert.equal(confirmations.length,1);decide(true);await flush();assert.equal(calls.filter(c=>c.path==='files/transfers'&&c.method==='POST').length,1);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_ambiguous_response_queries_original_request_without_replay():
    run_node(r"""
(async()=>{await load();await choose();await selectFile();customApi=(path,method)=>{if(path==='files/transfers'&&method==='POST'){const e=new Error('Network lost');e.code='manager_unreachable';return Promise.reject(e);}};await submitUpload();const request=calls.find(c=>c.path==='files/transfers'&&c.method==='POST');assert.equal($('files-pending').hidden,false);await submitUpload();assert.equal(calls.filter(c=>c.path==='files/transfers'&&c.method==='POST').length,1);await $('files-query').click();await flush();assert(calls.some(c=>c.path==='files/requests/'+request.body.request_id));assert.equal($('files-pending').hidden,true);assert.equal(calls.filter(c=>c.path==='files/transfers'&&c.method==='POST').length,1);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_original_upload_receipt_after_unrelated_config_change_clears_original_draft():
    run_node(r"""
(async()=>{
  await load(); await choose(); await selectFile();
  $('files-overwrite').checked=true;
  customApi=(path,method)=>{if(path==='files/transfers' && method==='POST')throw Error('lost receipt');};
  await submitUpload();
  admin.revision='changed-another-device';
  await $('files-refresh').click(); await flush();
  await $('files-query').click(); await flush();
  assert($('files-pending').hidden);
  assert($('files-upload').disabled);
  assert.equal($('files-selected').textContent,'');
  assert.equal($('files-overwrite').checked,false);
  assert.equal(calls.filter(c=>c.path==='files/transfers' && c.method==='POST').length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_lock_protects_new_upload_draft_while_original_transfer_is_unknown():
    run_node(r"""
(async()=>{
  await load();await choose();await selectFile('original.tar.gz');
  customApi=(path,method)=>{if(path==='files/transfers'&&method==='POST')throw Error('lost receipt');};
  await submitUpload();assert(!$('files-pending').hidden);
  const draftCheck=async()=>{const review={dirty:false};await document.emit('rmg:check-console-lock',review);return review.dirty;};
  assert.equal(await draftCheck(),false);
  await selectFile('next.tar.gz');
  assert.equal(await draftCheck(),true);
  let warned=false;
  for(const handler of window.handlers.beforeunload)handler({preventDefault(){warned=true;}});
  assert(warned);
  await $('files-query').click();await flush();
  assert($('files-pending').hidden);
  assert($('files-selected').textContent.includes('next.tar.gz'));
  assert.equal(calls.filter(c=>c.path==='files/transfers'&&c.method==='POST').length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_device_readdress_and_directory_navigation_reset_overwrite():
    run_node(r"""
(async()=>{
  await load(); await choose(); await selectFile();
  $('files-overwrite').checked=true;
  admin.targets[0].target_generation='new-device';
  await $('files-refresh').click(); await flush();
  assert.equal($('files-overwrite').checked,false);
  await $('files-browse-form').fire('submit'); await flush();
  $('files-overwrite').checked=true;
  await find($('files-entries'),'output').click(); await flush();
  assert.equal($('files-destination').value,'/tmp/output/package.tar.gz');
  assert.equal($('files-overwrite').checked,false);
  assert.equal(calls.filter(c=>c.path==='files/transfers' && c.method==='POST').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_late_directory_response_cannot_replace_new_target_or_path():
    run_node(r"""
(async()=>{await load();await choose();let reply;customApi=(path,method,body)=>{if(path==='files/list'&&body.target==='lab')return new Promise(r=>reply=r);};await $('files-browse-form').fire('submit');await flush();await choose('other');$('files-path').value='/opt';await $('files-browse-form').fire('submit');await flush();reply({...listing,path:'/secret-old'});await flush();assert.equal($('files-path').value,'/opt');assert($('files-list-note').textContent.includes('other'));assert(!$('files-list-note').textContent.includes('secret-old'));assert.equal($('files-browse').disabled,false);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_target_removed_never_silently_switches_to_remaining_device():
    run_node(r"""
(async()=>{await load();await choose();admin.targets=admin.targets.filter(t=>t.name!=='lab');admin.revision='r2';await $('files-refresh').click();await flush();assert.equal($('files-target').value,'');assert.equal($('files-upload').disabled,true);assert($('files-notice').textContent.includes('已被删除'));assert(calls.every(c=>c.method==='GET'));})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_directory_listing_never_downloads_symlinks_and_shows_truncation():
    run_node(r"""
(async()=>{await load();await choose();listing.truncated=true;listing.entries[1].name='<script>alert(1)</script>';await $('files-browse-form').fire('submit');await flush();const rows=$('files-entries').children;assert(find(rows[0],'output'));assert(find(rows[1],'下载'));assert(!find(rows[2],'下载'));assert(allText(rows[1]).includes('<script>'));assert($('files-list-note').textContent.includes('500'));})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_download_requires_separate_explicit_browser_save():
    run_node(r"""
(async()=>{await load();await choose();$('files-download-path').value='/tmp/log.txt';await $('files-download-form').fire('submit');await flush();assert.equal(confirmations.length,0);assert.equal(downloads.length,0);records[0].state='succeeded';records[0].can_download=true;records[0].name='log.txt';records[0].result={verification:'sha256'};await $('files-refresh').click();await flush();assert(allText($('files-history')).includes('SHA-256 校验通过'));assert.equal($('files-active-receipt-status').textContent,'已取回，可保存到电脑');await $('files-active-receipt-save').click();await flush();assert.equal(downloads.length,1);assert.equal(saves[0].name,'log.txt');})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_oversized_file_and_invalid_path_never_stage_or_transfer():
    run_node(r"""
(async()=>{await load();await choose();await selectFile('huge.tar',536870913);await submitUpload();assert.equal(uploads.length,0);await selectFile();$('files-destination').value='relative';await submitUpload();assert.equal(uploads.length,0);assert(!calls.some(c=>c.method==='POST'));assert($('files-notice').textContent.includes('绝对路径'));})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_changed_target_during_staging_never_dispatches_old_intent():
    run_node(r"""
(async()=>{await load();await choose();await selectFile();let reply;customUpload=()=>new Promise(r=>reply=r);await $('files-upload-form').fire('submit');await flush();await choose('other');reply({upload_id:'old-file'});await flush();assert(!calls.some(c=>c.path==='files/transfers'&&c.method==='POST'));})().catch(e=>{console.error(e);process.exitCode=1});
""")


@pytest.mark.parametrize("phase", ["confirmation", "staging"])
def test_same_name_same_revision_replacement_invalidates_browser_confirmation(phase):
    run_node(r"""
(async()=>{
  await load(); await choose(); await selectFile();
  let release;
  if (PHASE === 'confirmation') confirmValue = () => new Promise(resolve => release = resolve);
  else customUpload = () => new Promise(resolve => release = resolve);
  await $('files-upload-form').fire('submit'); await flush(); assert(release);
  admin = {...admin, targets: [{...admin.targets[0], target_generation: 'replacement'}, admin.targets[1]]};
  await $('files-refresh').click(); await flush();
  release(PHASE === 'confirmation' ? true : {upload_id:'stage-1'}); await flush();
  assert(!calls.some(c=>c.path==='files/transfers'&&c.method==='POST'));
  assert.equal(uploads.length, PHASE === 'confirmation' ? 0 : 1);
  confirmValue = true; customUpload = null;
  await submitUpload();
  const request = calls.find(c=>c.path==='files/transfers'&&c.method==='POST');
  assert.equal(request.body.expected_target_generation,'replacement');
  assert.equal(request.body.expected_target_config_fingerprint,'lab-config');
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("PHASE", json.dumps(phase)))


def test_lock_and_draft_navigation_boundary():
    run_node(r"""
(async()=>{await load();await choose();await selectFile();const detail={from:'files',to:'tasks',confirmations:[]};await document.emit('rmg:before-navigate',detail);assert.equal(detail.confirmations.length,0);await document.emit('rmg:view-changed',{view:'tasks'});await document.emit('rmg:view-changed',{view:'files'});await flush();assert.equal($('files-destination').value,'/tmp/package.tar.gz');authenticated=false;calls.length=0;for(const tick of ticks)tick();await $('files-browse-form').fire('submit');await submitUpload();await flush();assert.equal(calls.length,0);assert.equal(uploads.length,0);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_confirmed_upload_survives_navigation_and_stage_cancel_does_not_send():
    run_node(r"""
(async()=>{
 admin.targets=admin.targets.slice(0,1);await load();
 assert.equal($('files-target').value,'lab');assert(calls.every(c=>c.method==='GET'));
 await selectFile();let release;
 customUpload=signal=>new Promise((resolve,reject)=>{
   release=resolve;signal.addEventListener('abort',()=>reject(signal.reason),{once:true});
 });
 await submitUpload();
 assert.equal($('files-stage-cancel').disabled,false);
 await $('files-stage-cancel').click();await flush();
 assert.equal($('files-destination').value,'/tmp/package.tar.gz');
 assert($('files-notice').textContent.includes('已取消上传'));
 assert(!calls.some(c=>c.path==='files/transfers'&&c.method==='POST'));
 await submitUpload();
 await document.emit('rmg:view-changed',{view:'tasks'});
 release({upload_id:'stage-ok'});await flush();
 assert.equal(calls.filter(c=>c.path==='files/transfers'&&c.method==='POST').length,1);
 await document.emit('rmg:view-changed',{view:'files'});await flush();
 assert.equal($('files-active-receipt').hidden,false);
 assert.equal($('files-active-receipt-path').textContent,'lab · /tmp/package.tar.gz');
 assert.equal($('files-destination').value,'');
 admin.targets[0].target_generation='replaced';
 await $('files-refresh').click();await flush();
 assert.equal($('files-active-receipt').hidden,true);
 assert(allText($('files-history')).includes('/tmp/package.tar.gz'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_revision_conflict_is_rejected_without_automatic_retry():
    run_node(r"""
(async()=>{await load();await choose();await selectFile();customApi=(path,method)=>{if(path==='files/transfers'&&method==='POST'){admin.revision='r2';const e=new Error('changed');e.code='revision_conflict';return Promise.reject(e);}};await submitUpload();assert.equal(calls.filter(c=>c.path==='files/transfers'&&c.method==='POST').length,1);assert.equal($('files-pending').hidden,true);assert($('files-notice').textContent.includes('重新核对'));})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_device_shortcut_waits_for_inflight_initial_refresh():
    run_node(r"""
(async()=>{let resolveAdmin;customApi=(path)=>{if(path==='admin')return new Promise(r=>resolveAdmin=r);};await load();const selected=document.emit('rmg:files-select','other');resolveAdmin(admin);await selected;await flush();assert.equal($('files-target').value,'other');assert(calls.every(c=>c.method==='GET'));})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_shortcut_late_refresh_cannot_override_new_user_selection():
    run_node(r"""
(async()=>{await load();await choose();let reply;customApi=path=>path==='admin'?new Promise(r=>reply=r):undefined;const shortcut=document.emit('rmg:files-select','other');await flush();await choose('lab');reply(admin);await shortcut;await flush();assert.equal($('files-target').value,'lab');})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_switching_device_resets_paths_and_confirmation_names_file_endpoint():
    run_node(r"""
(async()=>{await load();await choose();await selectFile();$('files-path').value='/old';$('files-download-path').value='/old/private.log';$('files-destination').value='/old/custom.tar';await $('files-destination').fire('input');await choose('other');assert.equal($('files-path').value,'/tmp');assert.equal($('files-download-path').value,'');assert.equal($('files-destination').value,'/tmp/package.tar.gz');assert($('files-target-note').textContent.includes('transfer.local:22'));confirmValue=false;await submitUpload();assert(confirmations[0].message.includes('transfer.local:22'));})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_unknown_request_with_no_operation_remains_pending_until_explicit_release():
    run_node(r"""
(async()=>{await load();await choose();await selectFile();customApi=(path,method)=>{if(path==='files/transfers'&&method==='POST')return {id:'request-only',state:'unknown',operation_id:null};if(path.startsWith('files/requests/'))return {id:'request-only',state:'unknown',operation_id:null};};await submitUpload();assert.equal($('files-pending').hidden,false);await $('files-query').click();await flush();assert.equal($('files-pending').hidden,false);confirmValue=false;await $('files-release-pending').click();assert.equal($('files-pending').hidden,false);confirmValue=true;await $('files-release-pending').click();assert.equal($('files-pending').hidden,true);assert.equal(calls.filter(c=>c.path==='files/transfers'&&c.method==='POST').length,1);assert(confirmations.at(-1).message.includes('原传输可能仍在进行'));})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_recovered_failed_request_shows_rejection_instead_of_claiming_transfer():
    run_node(r"""
(async()=>{await load();await choose();await selectFile();customApi=(path,method)=>{if(path==='files/transfers'&&method==='POST')return Promise.reject(new Error('lost'));if(path.startsWith('files/requests/'))return {id:'request-only',state:'failed',operation_id:null,error:{code:'file_cache_expired',message:'cache lost'}};};await submitUpload();await $('files-query').click();await flush();assert.equal($('files-pending').hidden,true);assert($('files-notice').textContent.includes('原请求未执行'));assert(!$('files-notice').textContent.includes('已找到原传输记录'));})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_listing_from_new_config_requires_refresh_and_explicit_rebrowse():
    run_node(r"""
(async()=>{await load();await choose();customApi=(path)=>{if(path==='files/list'){admin.revision='r2';admin.targets[0].config.host='new-host';admin.targets[0].file_endpoint.host='new-host';return {...listing,config_revision:'r2'};}};await $('files-browse-form').fire('submit');await flush();assert.equal($('files-entries').children.length,0);assert($('files-target-note').textContent.includes('new-host:22'));assert($('files-notice').textContent.includes('重新核对'));assert.equal(calls.filter(c=>c.path==='files/list').length,1);})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_draft_changes_while_confirming_never_submit():
    run_node(r"""
(async()=>{await load();await choose();await selectFile();let decide;confirmValue=()=>new Promise(r=>decide=r);await $('files-upload-form').fire('submit');await flush();$('files-destination').value='/changed';await $('files-destination').fire('input');decide(true);await flush();assert.equal(uploads.length,0);assert(!calls.some(c=>c.path==='files/transfers'&&c.method==='POST'));assert($('files-notice').textContent.includes('本次未提交'));})().catch(e=>{console.error(e);process.exitCode=1});
""")
