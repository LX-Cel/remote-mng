"""Execute the shipped device UI through helper operation feedback journeys."""
import pytest

from test_console_usability_frontend import NODE, run_node as run_console_node


pytestmark = pytest.mark.skipif(not NODE, reason="Node is required for helper card interaction checks")


def run_node(script):
    run_console_node(r"""
function findHelperAction(node,action){if(node.getAttribute('data-helper-action')===action)return node;for(const child of node.children){const result=findHelperAction(child,action);if(result)return result;}}
function helperTarget(name,extra={}){return {name,target_generation:name+'-generation',target_config_fingerprint:name+'-fingerprint',...extra};}
function helperHealth(name,extra){return {...helperTarget(name),...extra};}
function storagePlan(extra={}){return {...helperTarget('lab'),revision:'rev-1',plan_id:'directory-plan',expires_at:Date.now()/1000+600,execution:{protocol:'telnet',username:'root',uid:0,home:'/root'},configured_directory:'~/.local/share/remote-mng',candidates:[{path:'/root/.local/share/remote-mng',resolved_path:'/root/.local/share/remote-mng',configured:true,writable:false,persistence:'unknown',reason:'原目录不可写'},{path:'/tmp/remote-mng-root',resolved_path:'/tmp/remote-mng-root',writable:true,persistence:'volatile',reason:'写入检查通过'}],relocation:{allowed:true,blockers:[]},...extra};}
function helperPathButton(node,path){if(node.getAttribute('data-helper-path')===path)return node;for(const child of node.children){const result=helperPathButton(child,path);if(result)return result;}}
function helperElement(card,name){if(card.getAttribute('data-helper-target')===name)return card;for(const child of card.children){const found=helperElement(child,name);if(found)return found;}}
async function initializeHelperCards(){configState.targets=configState.targets.map(item=>({...helperTarget(item.name),...item}));load();await flush();await document.emit('rmg:overview',{targets:configState.targets.map(item=>({name:item.name,target_generation:item.target_generation,target_config_fingerprint:item.target_config_fingerprint})),sessions:[]});await flush();for(const card of $('device-list').children)await expandDevice(card);}

""" + script)


def test_helper_storage_pending_has_local_feedback_before_response():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1',helper_dir:'~/.local/share/remote-mng'},authentication:{state:'ready'}}];
 let resolveHealth;
 customApi=path=>path==='targets/lab/health'?new Promise(resolve=>{resolveHealth=resolve;}):undefined;
 await initializeHelperCards();
 const pending=findText($('device-list'),'button','检查状态与存储').click();await flush();
 assert(textTree($('device-list')).includes('正在检查'),'Storage check must show progress on the device card before the network responds');
 resolveHealth(helperHealth('lab',{protocol:1,supported:true,storage_protocol:1,free_bytes:1048576,used_bytes:2048,helper_dir:'~/.local/share/remote-mng',min_free_bytes:1024,max_log_bytes:16777216,space_ready:true}));
 await pending;await flush();
 assert(textTree($('device-list')).includes('可用空间'));
 assert(textTree($('device-list')).includes('1 MiB'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_directory_probe_shows_actual_execution_identity_separate_from_transfer_without_installing():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'lab.test',shell:'auto',transfer:{host:'lab.test',username:'Administrator'}},authentication:{state:'ready'}}];
 let done;customApi=path=>path==='targets/lab/helper/storage'?new Promise(resolve=>{done=resolve;}):undefined;
 await initializeHelperCards();assert(textTree($('device-list')).includes('实际账号尚未检测'));
 assert(!textTree($('device-list')).includes('uid=0'));
 const pending=findHelperAction($('device-list'),'directories').click();await flush();
 assert(textTree($('device-list')).includes('正在检查可用目录'));assert(textTree($('device-list')).includes('临时写测并清理'));
 await findHelperAction($('device-list'),'directories').click();
 assert.equal(calls.filter(c=>c.path==='targets/lab/helper/storage').length,1);
 done(storagePlan());await pending;
 const visible=textTree($('device-list'));
 assert(visible.includes('TELNET · root（uid=0）'));assert(visible.includes('SSH · Administrator（配置值）'));
 assert(visible.includes('系统重启或临时目录清理可能丢失'));
 assert.equal(helperPathButton($('device-list'),'/root/.local/share/remote-mng').disabled,true);
 assert.equal(helperPathButton($('device-list'),'/tmp/remote-mng-root').disabled,false);
 assert.equal(calls.filter(c=>c.path.endsWith('/install')).length,0);
 assert(!calls.some(c=>c.path==='admin/target.patch'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_selected_temporary_directory_has_one_explicit_confirmation_and_fresh_bound_health():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'lab.test',shell:'auto'},authentication:{state:'ready'}}];
 const confirmations=[];dashboard.confirm=async text=>{confirmations.push(text);return true;};
 customApi=(path,method,params)=>{
  if(path==='targets/lab/helper/storage')return storagePlan();
  if(path==='targets/lab/helper/storage/install'){
    assert.equal(params.plan_id,'directory-plan');assert.equal(params.path,'/tmp/remote-mng-root');assert.equal(params.confirmed,true);
    assert.equal(params.expected_revision,'rev-1');assert.equal(params.expected_target_generation,'lab-generation');
    configState.revision='rev-2';configState.targets[0].config.helper_dir=params.path;
    configState.targets[0].target_config_fingerprint='directory-new';
    return {...helperTarget('lab'),target_config_fingerprint:'directory-new',revision:'rev-2',installed:true,verified:true,helper_dir:params.path,execution:storagePlan().execution};
  }
  if(path==='targets/lab/health'){
    assert.equal(params.expected_revision,'rev-2');assert.equal(params.expected_target_generation,'lab-generation');
    return helperHealth('lab',{target_config_fingerprint:'directory-new',protocol:1,supported:true,storage_protocol:1,free_bytes:20000000,used_bytes:100,space_ready:true});
  }
 };
 await initializeHelperCards();await findHelperAction($('device-list'),'directories').click();
 await helperPathButton($('device-list'),'/tmp/remote-mng-root').click();await flush();
 assert.equal(confirmations.length,1);assert(confirmations[0].includes('系统重启或清理可能丢失'));
 assert(confirmations[0].includes('root（uid=0）'));assert(confirmations[0].includes('不搬迁或删除旧数据'));
 assert(textTree($('device-list')).includes('Helper 安装并验证成功'));
 assert(textTree($('device-list')).includes('/tmp/remote-mng-root'));
 assert.equal(calls.filter(c=>c.path==='targets/lab/helper/storage/install').length,1);
 assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,1);
 assert(!calls.some(c=>c.path==='admin/target.patch'||c.path==='targets/lab/helper/install'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_directory_relocation_blockers_leave_current_install_available_but_block_temporary_move():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'lab.test',shell:'auto'},authentication:{state:'ready'}}];
 const plan=storagePlan({relocation:{allowed:false,blockers:['existing_jobs']}});plan.candidates[0].writable=true;
 customApi=path=>path==='targets/lab/helper/storage'?plan:undefined;
 await initializeHelperCards();await findHelperAction($('device-list'),'directories').click();
 assert.equal(helperPathButton($('device-list'),'/tmp/remote-mng-root').disabled,true);
 assert.equal(helperPathButton($('device-list'),'/root/.local/share/remote-mng').disabled,false);
 assert(textTree($('device-list')).includes('旧数据不会搬迁或删除'));
 await helperPathButton($('device-list'),'/tmp/remote-mng-root').click();
 assert.equal(calls.filter(c=>c.path.endsWith('/storage/install')).length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_directory_install_failure_after_saved_config_shows_new_path_without_retry():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'lab.test',shell:'auto'},authentication:{state:'ready'}}];confirmValue=true;
 customApi=(path,method,params)=>{
  if(path==='targets/lab/helper/storage')return storagePlan();
  if(path==='targets/lab/helper/storage/install'){
    configState.revision='rev-2';configState.targets[0].config.helper_dir=params.path;configState.targets[0].target_config_fingerprint='saved-dir';
    throw Object.assign(new Error('Directory became unwritable'),{code:'helper_directory_unwritable',details:{config_saved:true,helper_dir:params.path,revision:'rev-2',execution:storagePlan().execution}});
  }
 };
 await initializeHelperCards();await findHelperAction($('device-list'),'directories').click();await helperPathButton($('device-list'),'/tmp/remote-mng-root').click();
 const visible=textTree($('device-list'));assert(visible.includes('目录已保存 · 安装未完成'));assert(visible.includes('已保存目录：/tmp/remote-mng-root'));
 assert(visible.includes('TELNET · root（uid=0）'));assert(!visible.includes('已安装 · 可用'));
 assert.equal(calls.filter(c=>c.path.endsWith('/storage/install')).length,1);
 assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_directory_probe_for_replaced_target_is_discarded_and_stale_button_does_nothing():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'lab.test',shell:'auto'},authentication:{state:'ready'}}];
 let done;customApi=path=>path==='targets/lab/helper/storage'?new Promise(resolve=>{done=resolve;}):undefined;
 await initializeHelperCards();const old=findHelperAction($('device-list'),'directories');const pending=old.click();await flush();
 configState.targets[0].target_generation='replacement';await $('refresh-workspace').click();done(storagePlan());await pending;
 assert(!helperPathButton($('device-list'),'/tmp/remote-mng-root'));await old.click();
 assert.equal(calls.filter(c=>c.path==='targets/lab/helper/storage').length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_directory_install_succeeded_but_health_failed_is_not_reported_as_failed_install():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'lab.test',shell:'auto'},authentication:{state:'ready'}}];confirmValue=true;
 customApi=(path,method,params)=>{
  if(path==='targets/lab/helper/storage')return storagePlan();
  if(path==='targets/lab/helper/storage/install'){
    configState.revision='rev-2';configState.targets[0].config.helper_dir=params.path;configState.targets[0].target_config_fingerprint='saved-dir';
    throw Object.assign(new Error('Read failed after install'),{code:'connection_timeout',details:{config_saved:true,installed:true,helper_dir:params.path,revision:'rev-2',execution:storagePlan().execution}});
  }
 };
 await initializeHelperCards();await findHelperAction($('device-list'),'directories').click();await helperPathButton($('device-list'),'/tmp/remote-mng-root').click();
 const visible=textTree($('device-list'));assert(visible.includes('安装完成 · 检查未通过'));assert(visible.includes('请先检查状态与存储'));
 assert(!visible.includes('安装未完成'));assert(!visible.includes('已安装 · 可用'));
 assert.equal(calls.filter(c=>c.path.endsWith('/storage/install')).length,1);
 assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_directory_identity_change_shows_latest_measured_identity_without_saving_or_retry():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'lab.test',shell:'auto'},authentication:{state:'ready'}}];confirmValue=true;
 customApi=(path,method,params)=>{
  if(path==='targets/lab/helper/storage')return storagePlan();
  if(path==='targets/lab/helper/storage/install')throw Object.assign(new Error('Identity changed'),{code:'helper_storage_identity_changed',details:{config_saved:false,installed:false,execution:{protocol:'telnet',username:'operator',uid:1000,home:'/home/operator'}}});
 };
 await initializeHelperCards();await findHelperAction($('device-list'),'directories').click();await helperPathButton($('device-list'),'/tmp/remote-mng-root').click();
 const visible=textTree($('device-list'));assert(visible.includes('与确认时不同'));assert(visible.includes('TELNET · operator（uid=1000）'));
 assert(!visible.includes('目录已保存'));assert.equal(configState.targets[0].config.helper_dir,undefined);
 assert.equal(calls.filter(c=>c.path.endsWith('/storage/install')).length,1);
 assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_custom_directory_checks_only_user_path_and_rejects_relative_input_before_request():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'lab.test',shell:'auto'},authentication:{state:'ready'}}];
 customApi=(path,method,params)=>{
  if(path==='targets/lab/helper/storage'){assert.equal(JSON.stringify(params.paths),JSON.stringify(['/data/my-helper']));return storagePlan();}
 };
 await initializeHelperCards();const panel=helperElement($('device-list'),'lab');
 function input(n){if(n.getAttribute('data-helper-input')==='directory')return n;for(const c of n.children){const r=input(c);if(r)return r;}}
 input(panel).value='relative';await findHelperAction(panel,'custom-directory').click();
 assert.equal(calls.filter(c=>c.path==='targets/lab/helper/storage').length,0);
 input(panel).value='/data/my-helper';await findHelperAction(panel,'custom-directory').click();
 assert.equal(calls.filter(c=>c.path==='targets/lab/helper/storage').length,1);
 assert.equal(calls.filter(c=>c.path.endsWith('/install')).length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_directory_cancel_or_expired_plan_never_saves_or_installs():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'lab.test',shell:'auto'},authentication:{state:'ready'}}];
 const plan=storagePlan();customApi=path=>path==='targets/lab/helper/storage'?plan:undefined;
 await initializeHelperCards();await findHelperAction($('device-list'),'directories').click();
 confirmValue=false;await helperPathButton($('device-list'),'/tmp/remote-mng-root').click();
 assert.equal(calls.filter(c=>c.path.endsWith('/install')).length,0);
 plan.expires_at=1;confirmValue=true;await helperPathButton($('device-list'),'/tmp/remote-mng-root').click();
 assert.equal(calls.filter(c=>c.path.endsWith('/install')).length,0);
 assert(textTree($('device-list')).includes('检查结果已过期'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_legacy_telnet_has_explicit_auto_detection_repair_preserving_login_and_credentials():
    run_node(r"""
(async()=>{
 const original={protocol:'telnet',host:'lab.test',shell:'unknown',password_ref:'vault:saved',login_steps:[{expect:'Password:',send_ref:'vault:saved'}],transfer:{host:'lab.test',username:'Administrator',password_ref:'vault:transfer'}};
 configState.targets=[{name:'lab',config:structuredClone(original),authentication:{state:'ready'}}];
 let resolveApply;
 customApi=(path,method,params)=>{
   if(path==='admin/target.patch'){
     assert.deepEqual(JSON.parse(JSON.stringify(params.patch)),{shell:'auto'});
     assert.equal(params.expected_revision,'rev-1');assert.equal(params.expected_target_generation,'lab-generation');
     assert.equal(params.password,undefined);assert.equal(params.config,undefined);
     if(params.dry_run)return {revision:'rev-1',config:{...original,shell:'auto'}};
     return new Promise(resolve=>{resolveApply=()=>{
       configState.revision='rev-2';configState.targets[0].config.shell='auto';configState.targets[0].target_config_fingerprint='auto-fingerprint';
       resolve({revision:'rev-2',config:configState.targets[0].config});
     };});
   }
   if(path==='targets/lab/health'){
     assert.equal(params.expected_revision,'rev-2');assert.equal(params.expected_target_generation,'lab-generation');
     return helperHealth('lab',{target_config_fingerprint:'auto-fingerprint',protocol:1,supported:true,storage_protocol:1,free_bytes:20000000,used_bytes:100,space_ready:true});
   }
 };
 await initializeHelperCards();
 assert(textTree($('device-list')).includes('不代表设备是受限命令行'));
 assert.equal(calls.filter(c=>c.method==='POST').length,0,'Viewing legacy devices must never probe or migrate');
 const repair=findHelperAction($('device-list'),'auto');assert.equal(repair.hidden,false);
 const pending=repair.click();await flush();
 assert(textTree($('device-list')).includes('正在启用自动识别'));
 await repair.click();assert.equal(calls.filter(c=>c.path==='admin/target.patch').length,2);
 assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,0);
 resolveApply();await pending;await flush();
 assert.deepEqual(configState.targets[0].config,{...original,shell:'auto'});
 assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,1);
 assert(textTree($('device-list')).includes('已安装 · 可用'));
 assert.equal(findHelperAction($('device-list'),'auto').hidden,true);
 assert.notEqual($('change-dialog').open,true,'The explicit repair click does not need another generic confirmation');
 assert.equal(notices.length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


@pytest.mark.parametrize("code", ["config_conflict", "target_binding_changed"])
def test_auto_detection_repair_stops_on_changed_config_or_recreated_device(code):
    import json
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'lab.test',shell:'unknown'},authentication:{state:'ready'}}];
 customApi=(path,method,params)=>{
   if(path==='admin/target.patch'&&params.dry_run)return {revision:'rev-1',config:{...configState.targets[0].config,shell:'auto'}};
   if(path==='admin/target.patch')throw Object.assign(new Error('Configuration changed'),{code:CODE});
 };
 await initializeHelperCards();await findHelperAction($('device-list'),'auto').click();await flush();
 assert.equal(configState.targets[0].config.shell,'unknown');
 assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,0);
 assert(textTree($('device-list')).includes('配置已变化'));
 assert.equal(findHelperAction($('device-list'),'auto').getAttribute('aria-disabled'),'false');
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace('CODE', json.dumps(code)))


@pytest.mark.parametrize("changed", ["generation", "revision"])
def test_auto_detection_repair_does_not_check_device_changed_after_save(changed):
    import json
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'lab.test',shell:'unknown'},authentication:{state:'ready'}}];
 customApi=(path,method,params)=>{
   if(path==='admin/target.patch'){
     const config={...configState.targets[0].config,shell:'auto'};
     if(params.dry_run)return {revision:'rev-1',config};
     configState.revision=CHANGED==='revision'?'rev-3':'rev-2';
     configState.targets[0].config=config;
     configState.targets[0].target_config_fingerprint='changed-fingerprint';
     if(CHANGED==='generation')configState.targets[0].target_generation='replacement';
     return {revision:'rev-2',config};
   }
 };
 await initializeHelperCards();await findHelperAction($('device-list'),'auto').click();await flush();
 assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,0);
 assert(textTree($('device-list')).includes('未自动向变化后的设备发送检查命令'));
 assert(!textTree($('device-list')).includes('已安装 · 可用'));
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace('CHANGED', json.dumps(changed)))


def test_auto_detection_repair_does_not_apply_after_device_removed_during_preview():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'lab.test',shell:'unknown'},authentication:{state:'ready'}}];
 let resolvePreview;
 customApi=(path,method,params)=>path==='admin/target.patch'?new Promise(resolve=>{resolvePreview=resolve;}):undefined;
 await initializeHelperCards();const pending=findHelperAction($('device-list'),'auto').click();await flush();
 configState.targets=[];await $('refresh-workspace').click();
 resolvePreview({revision:'rev-1',config:{protocol:'telnet',host:'lab.test',shell:'auto'}});await pending;
 assert.equal(calls.filter(c=>c.path==='admin/target.patch'&&!c.params.dry_run).length,0);
 assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_stale_auto_detection_button_cannot_change_a_replacement_with_same_name():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'lab.test',shell:'unknown'},authentication:{state:'ready'}}];
 await initializeHelperCards();const old=findHelperAction($('device-list'),'auto');
 configState.targets[0].target_generation='replacement';await $('refresh-workspace').click();
 await old.click();await flush();
 assert.equal(calls.filter(c=>c.method==='POST').length,0);
 assert.equal(configState.targets[0].config.shell,'unknown');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_auto_repair_missing_helper_is_a_successful_shell_check_with_install_next_step():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'lab.test',shell:'unknown'},authentication:{state:'ready'}}];
 customApi=(path,method,params)=>{
   if(path==='admin/target.patch'){
     const config={...configState.targets[0].config,shell:'auto'};
     if(params.dry_run)return {revision:'rev-1',config};
     configState.revision='rev-2';configState.targets[0].config=config;
     configState.targets[0].target_config_fingerprint='auto-fingerprint';
     return {revision:'rev-2',config};
   }
   if(path==='targets/lab/health')throw Object.assign(new Error('No readable helper'),{code:'helper_not_installed'});
 };
 await initializeHelperCards();await findHelperAction($('device-list'),'auto').click();
 const visible=textTree($('device-list'));
 assert(visible.includes('自动识别已保存'));
 assert(visible.includes('已确认 Linux Shell，Helper 尚未安装'));
 assert(visible.includes('需要后台任务时点击“安装 Helper”'));
 assert(!visible.includes('检查未完成'));assert(!visible.includes('未确认成功'));
 assert(!visible.includes('已安装 · 可用'));
 const panel=helperElement($('device-list'),'lab');
 const feedback=panel.children.find(child=>child.className?.startsWith('helper-feedback'));
 assert.equal(feedback.getAttribute('role'),'status');assert(!feedback.className.includes('error-message'));
 assert.equal(findHelperAction($('device-list'),'install').textContent,'安装 Helper');
 assert.equal(calls.filter(c=>c.path.endsWith('/helper/install')).length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_cached_missing_helper_is_information_without_claiming_current_shell_status():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'telnet',host:'lab.test',shell:'auto'},authentication:{state:'ready'}}];
 await initializeHelperCards();
 await document.emit('rmg:overview',{targets:[{...helperTarget('lab'),storage:{checked_at:10,error:{code:'helper_not_installed',message:'No readable helper'}}}],sessions:[]});
 const panel=helperElement($('device-list'),'lab');
 const feedback=panel.children.find(child=>child.className?.startsWith('helper-feedback'));
 assert.equal(feedback.getAttribute('role'),'status');assert(!feedback.className.includes('error-message'));
 assert(textTree(panel).includes('上次检查：Helper 尚未安装'));
 assert(!textTree(panel).includes('已安装 · 可用'));
 assert.equal(calls.filter(c=>c.method==='POST').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_install_and_storage_error_cannot_leave_success_message():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1'},authentication:{state:'ready'}}];
 confirmValue=true;
 customApi=path=>{
   if(path==='targets/lab/helper/install')return {installed:true,helper_dir:'~/.local/share/remote-mng',protocol:1};
   if(path==='targets/lab/health')throw Object.assign(new Error('No readable helper; no job command was executed'),{code:'helper_not_installed'});
 };
 await initializeHelperCards();await findHelperAction($('device-list'),'install').click();await flush();
 const visible=textTree($('device-list'));
 assert(visible.includes('安装后的检查未通过'),'Install response alone must not promise a working helper');
 assert(visible.includes('未找到可读取的 Helper'));
 assert(!visible.includes('已安装 · 可用'));
 assert.equal(notices.length,0,'Helper errors belong beside the device, not in an unrelated global banner');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_controls_are_available_in_device_details_without_automatic_remote_calls():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1'},authentication:{state:'ready'}}];
 await initializeHelperCards();
 const card=$('device-list').children[0];
 const panel=helperElement(card,'lab');assert(panel);
 assert(!panel.hidden&&panel.tagName==='section');
 assert(textTree(panel).includes('尚未检查'));
 assert(findText(panel,'button','安装 / 更新'));
 assert(findText(panel,'button','检查状态与存储'));
 assert.equal(calls.filter(c=>c.path.startsWith('targets/')).length,0,'Rendering a list must not connect to or install on devices');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_failure_then_install_success_replaces_only_its_own_feedback():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1'},authentication:{state:'ready'}}];
 let installed=false;confirmValue=true;
 customApi=path=>{
   if(path==='targets/lab/helper/install'){installed=true;return {installed:true,verified:true,resolved_helper_dir:'/home/test/.local/share/remote-mng'};}
   if(path==='targets/lab/health'){
     if(!installed)throw Object.assign(new Error('No readable helper; no job command was executed'),{code:'helper_not_installed'});
     return helperHealth('lab',{protocol:1,supported:true,storage_protocol:1,free_bytes:1048576,used_bytes:2048,resolved_helper_dir:'/home/test/.local/share/remote-mng',space_ready:true});
   }
 };
 await initializeHelperCards();await findText($('device-list'),'button','检查状态与存储').click();
 assert(textTree($('device-list')).includes('已确认 Linux Shell，Helper 尚未安装'));
 assert.equal(notices.length,0);
 notices.push('Unrelated operation failure');
 await findHelperAction($('device-list'),'install').click();await flush();
 const visible=textTree($('device-list'));
 assert(visible.includes('Helper 安装并验证成功'));assert(visible.includes('已安装 · 可用'));
 assert(!visible.includes('未找到可读取的 Helper'));assert(!visible.includes('No readable helper'));
 assert(visible.includes('/home/test/.local/share/remote-mng'));
 assert.deepEqual(notices,['Unrelated operation failure'],'Helper must not clear unrelated global errors');
 assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,2,'Installation requires a fresh health readback');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_pending_survives_refresh_keeps_focus_and_rejects_duplicate_clicks():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1'},authentication:{state:'ready'}}];
 let complete;
 customApi=path=>path==='targets/lab/health'?new Promise(resolve=>{complete=resolve;}):undefined;
 await initializeHelperCards();
 const button=findText($('device-list'),'button','检查状态与存储');button.focus();
 const pending=button.click();await flush();
 await document.emit('rmg:overview',{targets:[helperTarget('lab',{inspection:{checked_at:2,checks:[]}})],sessions:[]});await flush();
 const retained=findText($('device-list'),'button','正在检查…');
 assert.equal(retained,button,'Refresh should retain the exact helper controls');
 assert.equal(document.activeElement,button);
 assert.equal(button.getAttribute('aria-disabled'),'true');
 await button.click();await findHelperAction($('device-list'),'install').click();
 assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,1);
 complete(helperHealth('lab',{protocol:1,supported:true,storage_protocol:1,free_bytes:20000000,used_bytes:1000,space_ready:true}));
 await pending;assert.equal(button.getAttribute('aria-disabled'),'false');
 assert.equal(document.activeElement,button);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_results_stay_with_original_target_and_changed_config_discards_old_response():
    run_node(r"""
(async()=>{
 configState.targets=['one','two'].map(name=>({name,config:{protocol:'ssh',host:name+'.test'},authentication:{state:'ready'}}));
 let complete;
 customApi=path=>path==='targets/one/health'?new Promise(resolve=>{complete=resolve;}):undefined;
 await initializeHelperCards();
 const pending=findText($('device-list').children[0],'button','检查状态与存储').click();await flush();
 $('manage-target').value='two';await $('manage-target').fire('change');
 complete(helperHealth('one',{protocol:1,supported:true,storage_protocol:1,free_bytes:1000,used_bytes:1,space_ready:false}));await pending;
 assert(textTree($('device-list').children[0]).includes('已安装 · 空间不足'));
 assert(textTree($('device-list').children[1]).includes('尚未检查'));
 const retry=findText($('device-list').children[0],'button','检查状态与存储').click();await flush();
 configState.targets[0].config.host='replacement.test';
 await document.emit('rmg:navigate','devices');await flush();
 complete(helperHealth('one',{protocol:1,supported:true,storage_protocol:1,free_bytes:100000,used_bytes:100,space_ready:true}));await retry;
 assert(textTree($('device-list').children[0]).includes('尚未检查'));
 assert(!textTree($('device-list').children[0]).includes('已安装 · 可用'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_conflict_error_is_actionable_and_does_not_run_health():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1'},authentication:{state:'ready'}}];confirmValue=true;
 customApi=path=>{if(path==='targets/lab/helper/install')throw Object.assign(new Error('Helper script path is occupied by a directory'),{code:'helper_path_conflict'});};
 await initializeHelperCards();await findHelperAction($('device-list'),'install').click();
 const visible=textTree($('device-list'));
 assert(visible.includes('安装路径被其他文件或目录占用'));
 assert(visible.includes('不要删除不明文件'));assert(visible.includes('Helper 安装未完成'));
 assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_cached_storage_refresh_replaces_prior_success_with_failure():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1'},authentication:{state:'ready'}}];
 await initializeHelperCards();
 const target=helperTarget('lab');
 await document.emit('rmg:overview',{targets:[{...target,storage:{checked_at:10,state:'ready',available:true,protocol:1,supported:true,storage_protocol:1,free_bytes:1073741824,used_bytes:4096,space_ready:true,resolved_helper_dir:'/home/test/jobs'}}],sessions:[]});await flush();
 let visible=textTree($('device-list'));
 assert(visible.includes('上次检查可用'));assert(visible.includes('1 GiB'));assert(visible.includes('/home/test/jobs'));
 await document.emit('rmg:overview',{targets:[{...target,storage:{checked_at:20,state:'error',available:false,error:{code:'helper_not_installed',message:'No readable helper'}}}],sessions:[]});await flush();
 visible=textTree($('device-list'));
 assert(visible.includes('上次检查：Helper 尚未安装'),'A newer missing-helper check must replace prior success');
 assert(!visible.includes('上次检查可用'));assert(!visible.includes('1 GiB'));
 assert.equal(calls.filter(c=>c.path.startsWith('targets/')).length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_same_name_recreated_target_discards_pending_result():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1'},authentication:{state:'ready'}}];
 let complete;
 customApi=path=>path==='targets/lab/health'?new Promise(resolve=>{complete=resolve;}):undefined;
 await initializeHelperCards();
 await document.emit('rmg:overview',{targets:[{name:'lab',target_generation:'original',target_config_fingerprint:'same-config'}],sessions:[]});await flush();
 const pending=findHelperAction($('device-list'),'health').click();await flush();
 await document.emit('rmg:overview',{targets:[{name:'lab',target_generation:'replacement',target_config_fingerprint:'same-config'}],sessions:[]});await flush();
 complete({protocol:1,supported:true,storage_protocol:1,free_bytes:9999999,used_bytes:100,space_ready:true});await pending;
 assert(textTree($('device-list')).includes('尚未检查'));
 assert(!textTree($('device-list')).includes('已安装 · 可用'),'A recreated target must never inherit an old request result');
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_install_captures_revision_before_confirmation():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1'},authentication:{state:'ready'}}];
 let confirm;
 dashboard.confirm=()=>new Promise(resolve=>{confirm=resolve;});
 customApi=path=>{if(path==='targets/lab/helper/install')throw Object.assign(new Error('Configuration has changed'),{code:'config_conflict'});};
 await initializeHelperCards();
 const pending=findHelperAction($('device-list'),'install').click();await flush();
 configState.revision='new-revision';await document.emit('rmg:navigate','devices');await flush();
 confirm(true);await pending;
 const request=calls.find(c=>c.path==='targets/lab/helper/install');
 assert.equal(request.params.expected_revision,'rev-1','The server must reject changes made while confirmation was open');
 assert(textTree($('device-list')).includes('配置已变化'));
 assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_connection_check_reports_low_space_instead_of_reinstall_advice():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1'},authentication:{state:'ready'}}];
 await initializeHelperCards();
 await document.emit('rmg:overview',{targets:[helperTarget('lab',{inspection:{checked_at:10,checks:[
  {name:'helper',state:'pass',protocol:1},
  {name:'helper_storage',state:'warning',protocol:1,supported:true,storage_protocol:1,free_bytes:1024,used_bytes:4096,min_free_bytes:8388608,space_ready:false}
 ]}})],sessions:[]});await flush();
 const visible=textTree($('device-list'));
 assert(visible.includes('已安装 · 空间不足'));
 assert(visible.includes('1 KiB'));assert(!visible.includes('需要更新'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_connection_check_later_failure_overrides_initial_protocol_pass():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1'},authentication:{state:'ready'}}];
 await initializeHelperCards();
 await document.emit('rmg:overview',{targets:[helperTarget('lab',{inspection:{checked_at:10,checks:[
  {name:'helper',state:'pass',protocol:1},
  {name:'helper',state:'warning',message:'Installed helper could not confirm support'}
 ]}})],sessions:[]});await flush();
 const visible=textTree($('device-list'));
 assert(visible.includes('检查未通过'));
 assert(!visible.includes('上次检查可用'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_parallel_devices_keep_independent_pending_and_results():
    run_node(r"""
(async()=>{
 configState.targets=['one','two'].map(name=>({name,config:{protocol:'ssh',host:name+'.test'},authentication:{state:'ready'}}));
 const completed={};
 customApi=path=>path.endsWith('/health')?new Promise(resolve=>{completed[path]=resolve;}):undefined;
 await initializeHelperCards();
 const first=findHelperAction($('device-list').children[0],'health').click();
 const second=findHelperAction($('device-list').children[1],'health').click();await flush();
 assert.equal(calls.filter(c=>c.path.endsWith('/health')).length,2);
 completed['targets/two/health'](helperHealth('two',{protocol:1,supported:true,storage_protocol:1,free_bytes:2000,used_bytes:1,space_ready:true}));await second;
 assert.equal(findHelperAction($('device-list').children[0],'health').getAttribute('aria-disabled'),'true');
 assert(textTree($('device-list').children[1]).includes('已安装 · 可用'));
 completed['targets/one/health'](helperHealth('one',{protocol:1,supported:true,storage_protocol:0,free_bytes:1000,used_bytes:1,space_ready:true}));await first;
 assert(textTree($('device-list').children[0]).includes('Helper 需要更新'));
 assert(!textTree($('device-list').children[0]).includes('可以提交后台长任务'));
 assert(textTree($('device-list').children[1]).includes('已安装 · 可用'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_canceling_helper_install_preserves_previous_problem_and_sends_nothing():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1'},authentication:{state:'ready'}}];
 customApi=path=>{if(path==='targets/lab/health')throw Object.assign(new Error('No readable helper'),{code:'helper_not_installed'});};
 await initializeHelperCards();await findHelperAction($('device-list'),'health').click();
 const previous=textTree($('device-list'));
 confirmValue=false;await findHelperAction($('device-list'),'install').click();
 assert.equal(textTree($('device-list')),previous);
 assert.equal(findHelperAction($('device-list'),'install').getAttribute('aria-disabled'),'false');
 assert.equal(calls.filter(c=>c.path==='targets/lab/helper/install').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_malformed_health_cannot_be_reported_as_ready():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1'},authentication:{state:'ready'}}];
 customApi=path=>path==='targets/lab/health'?helperHealth('lab',{protocol:1,supported:true,storage_protocol:1,free_bytes:'unknown',used_bytes:0,space_ready:true}):undefined;
 await initializeHelperCards();await findHelperAction($('device-list'),'health').click();
 const visible=textTree($('device-list'));
 assert(visible.includes('Helper 返回的状态不完整或不兼容'));
 assert(!visible.includes('已安装 · 可用'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


@pytest.mark.parametrize("install_first", [False, True])
def test_helper_response_cannot_verify_a_different_target_before_browser_refresh(install_first):
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'original.test'},authentication:{state:'ready'}}];
 const original={name:'lab',target_generation:'original',target_config_fingerprint:'old-config'};
 const replacement={name:'lab',target_generation:'replacement',target_config_fingerprint:'new-config'};
 let refreshes=0;confirmValue=true;
 dashboard.refreshOverview=async()=>{refreshes++;configState.targets[0].config.host='replacement.test';Object.assign(configState.targets[0],replacement);await document.emit('rmg:overview',{targets:[replacement],sessions:[]});};
 customApi=path=>path==='targets/lab/health'?{...replacement,protocol:1,supported:true,storage_protocol:1,free_bytes:20000000,used_bytes:100,space_ready:true}:path==='targets/lab/helper/install'?{installed:true,verified:true}:undefined;
 Object.assign(configState.targets[0],original);await initializeHelperCards();await document.emit('rmg:overview',{targets:[original],sessions:[]});await flush();
 await findHelperAction($('device-list'),ACTION).click();await flush();
 const visible=textTree($('device-list'));
 assert(!visible.includes('已安装 · 可用'),'A response for a different target must not verify the old card');
 assert(!visible.includes('安装并验证成功'));assert(!visible.includes('20000000'));
 assert(visible.includes('配置已变化'));assert(visible.includes('重新检查'));
 assert(refreshes>0,'Refresh local configuration after detecting a changed binding');
 assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,1,'Do not silently retry against another device');
 if(ACTION==='install')assert.equal(calls.find(c=>c.path==='targets/lab/helper/install').params.expected_target_generation,'original');
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("ACTION", "'install'" if install_first else "'health'"))


def test_helper_health_without_binding_is_not_verified():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'original.test'},authentication:{state:'ready'}}];
 customApi=path=>path==='targets/lab/health'?{protocol:1,supported:true,storage_protocol:1,free_bytes:20000000,used_bytes:100,space_ready:true}:undefined;
 await initializeHelperCards();await document.emit('rmg:overview',{targets:[{name:'lab',target_generation:'original',target_config_fingerprint:'old-config'}],sessions:[]});await flush();
 await findHelperAction($('device-list'),'health').click();await flush();
 const visible=textTree($('device-list'));
 assert(!visible.includes('已安装 · 可用'));assert(visible.includes('未能核实结果对应的设备'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_new_overview_cache_cannot_verify_old_admin_address():
    run_node(r"""
(async()=>{
 configState.targets=[{...helperTarget('lab'),config:{protocol:'ssh',host:'original.test'},authentication:{state:'ready'}}];
 await initializeHelperCards();
 await document.emit('rmg:overview',{targets:[{name:'lab',target_generation:'replacement',target_config_fingerprint:'new-config',storage:{checked_at:100,protocol:1,supported:true,storage_protocol:1,free_bytes:20000000,used_bytes:100,space_ready:true}}],sessions:[]});await flush();
 const visible=textTree($('device-list'));
 assert(visible.includes('original.test'));assert(visible.includes('尚未检查'));
 assert(!visible.includes('上次检查可用'));assert(!visible.includes('20000000'));
 assert.equal(calls.filter(c=>c.path.startsWith('targets/')).length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_retry_after_binding_refresh_requires_new_explicit_check():
    run_node(r"""
(async()=>{
 configState.targets=[{...helperTarget('lab'),config:{protocol:'ssh',host:'original.test'},authentication:{state:'ready'}}];
 const replacement={name:'lab',target_generation:'replacement',target_config_fingerprint:'new-config'};
 const health={...replacement,protocol:1,supported:true,storage_protocol:1,free_bytes:20000000,used_bytes:100,space_ready:true};
 dashboard.refreshOverview=async()=>{
  Object.assign(configState.targets[0],replacement);configState.targets[0].config.host='replacement.test';
  await document.emit('rmg:overview',{targets:[{...replacement,storage:{...health,checked_at:Date.now()/1000+1}}],sessions:[]});
 };
 customApi=path=>path==='targets/lab/health'?health:undefined;
 await initializeHelperCards();await findHelperAction($('device-list'),'health').click();
 let visible=textTree($('device-list'));
 assert(visible.includes('replacement.test'));assert(visible.includes('配置已变化'));
 assert(!visible.includes('上次检查可用'));assert(!visible.includes('已安装 · 可用'));
 assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,1);
 await findHelperAction($('device-list'),'health').click();
 visible=textTree($('device-list'));
 assert(visible.includes('已安装 · 可用')||visible.includes('上次检查可用'));
 assert(!visible.includes('配置已变化'));assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,2);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_install_rejects_deleted_and_recreated_target_with_same_revision():
    run_node(r"""
(async()=>{
 configState.targets=[{...helperTarget('lab'),config:{protocol:'ssh',host:'original.test'},authentication:{state:'ready'}}];
 let confirm;dashboard.confirm=()=>new Promise(resolve=>{confirm=resolve;});
 customApi=path=>{if(path==='targets/lab/helper/install')throw Object.assign(new Error('Target was recreated'),{code:'target_binding_changed'});};
 await initializeHelperCards();
 const pending=findHelperAction($('device-list'),'install').click();await flush();
 configState.targets[0].target_generation='replacement';confirm(true);await pending;
 const request=calls.find(c=>c.path==='targets/lab/helper/install');
 assert.equal(request.params.expected_revision,'rev-1');assert.equal(request.params.expected_target_generation,'lab-generation');
 assert(textTree($('device-list')).includes('配置已变化'));
 assert.equal(calls.filter(c=>c.path==='targets/lab/health').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_helper_compatibility_settings_opens_directory_without_remote_mutation():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1',helper_dir:'/data/rmg'},authentication:{state:'ready'}}];
 await initializeHelperCards();
 await findHelperAction($('device-list'),'settings').click();
 assert.equal($('device-helper').value,'/data/rmg');
 assert.equal($('device-helper-settings').open,true);
 assert.equal($('device-auth-advanced').open,true);
 assert.equal(document.activeElement,$('device-helper'));
 assert.equal(calls.filter(c=>c.path.startsWith('targets/')||c.path==='admin/target.save').length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


@pytest.mark.parametrize(('code', 'message'), [
    ('helper_shell_required', '当前配置尚未启用 Shell 检测'),
    ('shell_not_confirmed', '请检查登录步骤是否已到达 Shell'),
    ('login_required', '设备仍在等待用户名或密码'),
    ('helper_home_unavailable', '主目录'),
    ('helper_directory_unwritable', '目录不可写'),
    ('helper_storage_busy', '正在安装 Helper'),
    ('helper_storage_identity_changed', '与确认时不同'),
    ('helper_storage_change_blocked', '暂不能安全切换保存目录'),
    ('unsupported_tool', '命令功能不完整'),
])
def test_helper_environment_errors_are_actionable_on_card(code, message):
    import json
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1'},authentication:{state:'ready'}}];
 customApi=path=>{if(path==='targets/lab/health')throw Object.assign(new Error('Remote capability unavailable'),{code:CODE});};
 await initializeHelperCards();await findHelperAction($('device-list'),'health').click();
 assert(textTree($('device-list')).includes(MESSAGE));
 assert(!textTree($('device-list')).includes('已安装 · 可用'));
 assert.equal(notices.length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace('CODE', json.dumps(code)).replace('MESSAGE', json.dumps(message)))


def test_helper_volatile_storage_is_visible_even_when_health_passes():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1',helper_dir:'/tmp/rmg'},authentication:{state:'ready'}}];
 customApi=path=>path==='targets/lab/health'?helperHealth('lab',{protocol:1,supported:true,storage_protocol:1,free_bytes:20000000,used_bytes:100,space_ready:true,resolved_helper_dir:'/tmp/rmg',storage_persistence:'volatile',runtime_mode:'busybox',busybox_path:'/opt/debug/busybox'}):undefined;
 await initializeHelperCards();await findHelperAction($('device-list'),'health').click();
 const visible=textTree($('device-list'));
 assert(visible.includes('重启'));assert(visible.includes('易失'));
 assert(visible.includes('/opt/debug/busybox'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_new_inspection_environment_failure_replaces_old_helper_ready():
    run_node(r"""
(async()=>{
 configState.targets=[{name:'lab',config:{protocol:'ssh',host:'127.0.0.1'},authentication:{state:'ready'}}];
 await initializeHelperCards();const target=helperTarget('lab');
 await document.emit('rmg:overview',{targets:[{...target,storage:{checked_at:10,protocol:1,supported:true,storage_protocol:1,free_bytes:99999999,used_bytes:100,space_ready:true}}],sessions:[]});await flush();
 assert(textTree($('device-list')).includes('上次检查可用'));
 await document.emit('rmg:overview',{targets:[{...target,storage:{checked_at:10,protocol:1,supported:true,storage_protocol:1,free_bytes:99999999,used_bytes:100,space_ready:true},inspection:{checked_at:20,checks:[{name:'helper',state:'fail',code:'helper_shell_required',message:'No authorized shell'}]}}],sessions:[]});await flush();
 assert(!textTree($('device-list')).includes('上次检查可用'));
 assert(textTree($('device-list')).includes('当前配置尚未启用 Shell 检测'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")
