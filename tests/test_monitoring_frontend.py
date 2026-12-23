"""Exercise the shipped monitor view in the same minimal DOM used by console tests."""
from test_terminal_output_frontend import run_node


def test_monitor_view_escapes_logs_and_keeps_real_sources():
    run_node(r"""
(async()=>{
  Element.prototype.showModal=function(){this.open=true;};
  Element.prototype.close=function(){this.open=false;return this.fire('close');};
  const original=context.fetch;
  const status={revision:0,target_generation:'one',target_config_fingerprint:'f',settings:{enabled:true,interval:15,watch_paths:[],log_paths:[]},local_sessions:0,stale:false,
    snapshot:{state:'online',observed_at:Date.now()/1000,metrics:{cpu_percent:10},sessions:{count:2,rows:[
      {username:'root',source:'192.0.2.1',terminal:'pts/0',login_time:'today'},
      {username:'root',source:'192.0.2.2',terminal:'pts/1',login_time:'today'}]}}};
  const dangerous='<img src=x onerror=alert(1)>';
  context.fetch=async(url,options)=>{
    if(!url.includes('/monitor'))return original(url,options);
    return {ok:true,status:200,json:async()=>({ok:true,result:url.endsWith('/events')?
      {target:'board',target_generation:'one',target_config_fingerprint:'f',events:[{id:1,kind:'log',title:dangerous,observed_at:1,path:'/var/log/operation.log'}],next_before:null}:status})};
  };
  loadThrough('monitor.js');await flush();
  overview.targets=[{name:'board',target_generation:'one',target_config_fingerprint:'f',monitor:status}];
  document.dispatchEvent(new context.CustomEvent('rmg:overview',{detail:overview}));
  function texts(element){return [element.textContent,...element.children.flatMap(texts)];}
  await context.rmgMonitor.open(overview.targets[0]);await flush();
  const dialog=document.body.children.find(e=>e.id==='monitor-dialog');
  assert(dialog.open);
  assert(texts(dialog).includes('192.0.2.1')&&texts(dialog).includes('192.0.2.2'));
  assert(texts(dialog).includes(dangerous));
  function tags(element){return [element.tagName,...element.children.flatMap(tags)];}
  assert(!tags(dialog).includes('img'),'Log text must never become markup');
  assert(!tags(dialog).includes('details'),'Monitor settings must not expand within the status dialog');
  const settingsButton=dialog.children
    .flatMap(child=>child.children).find(child=>child.textContent==='监测设置');
  const requestCount=calls.length;
  await settingsButton.click();
  assert(context.rmgDetailViews.isOpen(settingsButton.parentNode));
  const detailDialog=settingsButton.parentNode.children.find(child=>child.tagName==='dialog');
  const back=detailDialog.children[0].children.find(child=>child.textContent==='返回');
  await back.click();
  assert(!context.rmgDetailViews.isOpen(settingsButton.parentNode));
  assert.equal(calls.length,requestCount,'Reading and closing settings must not request new device observations');
  status.stale=true;
  document.dispatchEvent(new context.CustomEvent('rmg:overview',{detail:overview}));
  assert(texts(dialog).includes('数据已过期'));
  status.snapshot.metrics_unavailable='文件入口不提供系统指标。';
  document.dispatchEvent(new context.CustomEvent('rmg:overview',{detail:overview}));
  assert(texts(dialog).includes('文件入口不提供系统指标。'));assert(!texts(dialog).includes('CPU'));
})().catch(error=>{console.error(error);process.exitCode=1});
""")


def test_timeline_rejects_replaced_devices_on_first_and_older_pages():
    run_node(r"""
(async()=>{
  Element.prototype.showModal=function(){this.open=true;};
  Element.prototype.close=function(){this.open=false;return this.fire('close');};
  const own={target:'board',target_generation:'original',target_config_fingerprint:'original-account'};
  const status={...own,revision:0,settings:{enabled:false,interval:15,watch_paths:[],log_paths:[]},local_sessions:0};
  const original=context.fetch, pages=[];
  let onPage;
  context.fetch=async(url,options)=>{
    if(!url.includes('/monitor'))return original(url,options);
    const page=url.includes('/events');if(page)pages.push(url);
    return {ok:true,status:200,json:async()=>({ok:true,result:page?onPage(url):status})};
  };
  loadThrough('monitor.js');await flush();
  const dialog=document.body.children.find(e=>e.id==='monitor-dialog');
  const all=el=>[el,...el.children.flatMap(all)];
  const older=all(dialog).find(e=>e.textContent==='加载更早记录');
  const download=all(dialog).find(e=>e.textContent==='导出当前已加载记录');
  for(const mismatchFirst of [true,false]){
    const initialCount=pages.length;
    onPage=url=>{
      const different=mismatchFirst || url.endsWith('?before=3');
      const binding=mismatchFirst?{target_generation:'replacement'}:{target_config_fingerprint:'new-account'};
      return {...own,...(different?binding:{}),events:[{id:3,kind:'log',title:different?'replacement record':'original record'}],next_before:3};
    };
    await context.rmgMonitor.open({name:'board',...own});await flush();
    if(!mismatchFirst){
      assert(dialog.open);assert(!older.hidden);assert(!download.disabled);
      assert(all(dialog).some(e=>e.textContent==='original record'));
      await older.click();await flush();
    }
    assert(!dialog.open);assert(older.hidden);assert(download.disabled);
    assert(!all(dialog).some(e=>e.textContent==='replacement record' || e.textContent==='original record'));
    assert.equal(pages.length-initialCount,mismatchFirst?1:2);
  }
})().catch(error=>{console.error(error);process.exitCode=1});
""")


def test_monitor_preserves_custom_paths_and_does_not_rebuild_unchanged_samples():
    run_node(r"""
(async()=>{
  Element.prototype.showModal=function(){this.open=true;};
  Element.prototype.close=function(){this.open=false;return this.fire('close');};
  const own={target:'lab',target_generation:'one',target_config_fingerprint:'same'};
  const status={...own,revision:0,settings:{enabled:false,interval:15,watch_paths:[],
    log_paths:['/custom.log','/var/log/framework.log']},local_sessions:0,
    snapshot:{state:'online',observed_at:1,metrics:{cpu_percent:10},sessions:{count:0,rows:[]}}};
  const original=context.fetch, posts=[];
  context.fetch=async(url,options)=>{
    if(!url.includes('/monitor'))return original(url,options);
    if(url.endsWith('/configure')) {
      const payload=JSON.parse(options.body);
      posts.push(payload);
      status.settings=payload.settings;
      status.revision++;
    }
    return {ok:true,status:200,json:async()=>({ok:true,result:url.endsWith('/events')?
      {...own,events:[{id:7,kind:'log',title:'same row',observed_at:1}],next_before:null}:status})};
  };
  loadThrough('monitor.js');await flush();
  overview.targets=[{name:'lab',...own,monitor:status}];
  await context.rmgMonitor.open(overview.targets[0]);await flush();
  const all=el=>[el,...el.children.flatMap(all)];
  const dialog=document.body.children.find(e=>e.id==='monitor-dialog');
  const find=text=>all(dialog).find(e=>e.textContent===text);
  const byClass=name=>all(dialog).find(e=>e.className===name);
  const form=byClass('monitor-settings'),tracking=byClass('monitor-tracking');
  const enabled=all(dialog).find(e=>e.type==='checkbox');
  const logs=all(dialog).find(e=>e['aria-label']==='采集日志的文件');
  const row=find('same row'), metric=find('10.0%'),saved=logs.value;
  assert(tracking.hidden); assert(find('保存监测设置').disabled);
  await find('监测设置').click();
  enabled.checked=true; await form.fire('input',{target:enabled});
  assert(!tracking.hidden);
  await find('添加 openUBMC 常用日志').click();
  assert(logs.value.startsWith(saved)); assert.equal(logs.value.split('\n').length,5);
  await find('撤销添加').click();
  assert.equal(logs.value,saved);
  logs.value+='\n/keep-me'; await form.fire('input',{target:logs});
  status.snapshot.metrics.cpu_percent=21;
  document.dispatchEvent(new context.CustomEvent('rmg:overview',{detail:overview}));await flush();
  assert.equal(find('same row'),row); assert.equal(find('21.0%'),metric);
  assert(logs.value.endsWith('/keep-me'));assert(find('监测设置 · 未保存'));
  await find('还原设置').click();assert.equal(logs.value,saved);assert(tracking.hidden);
  assert.equal(posts.length,0);
  enabled.checked=true;await form.fire('input',{target:enabled});
  await form.fire('submit');await flush();
  assert.equal(posts.length,1);
  assert.deepEqual(posts[0].settings.log_paths,['/custom.log','/var/log/framework.log']);
  assert.equal(posts[0].expected_revision,0);
  assert(find('监测设置'));assert(!find('监测设置 · 未保存'));
})().catch(error=>{console.error(error);process.exitCode=1});
""")
