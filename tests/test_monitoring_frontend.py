"""Exercise the shipped monitor view in the same minimal DOM used by console tests."""
from test_terminal_output_frontend import run_node


def test_monitor_view_escapes_logs_and_keeps_real_sources():
    run_node(r"""
(async()=>{
  Element.prototype.showModal=function(){this.open=true;};
  Element.prototype.close=function(){this.open=false;return this.fire('close');};
  const original=context.fetch;
  const status={revision:0,target_generation:'one',settings:{enabled:true,interval:15,watch_paths:[],log_paths:[]},local_sessions:0,stale:false,
    snapshot:{state:'online',observed_at:Date.now()/1000,metrics:{cpu_percent:10},sessions:{count:2,rows:[
      {username:'root',source:'192.0.2.1',terminal:'pts/0',login_time:'today'},
      {username:'root',source:'192.0.2.2',terminal:'pts/1',login_time:'today'}]}}};
  const dangerous='<img src=x onerror=alert(1)>';
  context.fetch=async(url,options)=>{
    if(!url.includes('/monitor'))return original(url,options);
    return {ok:true,status:200,json:async()=>({ok:true,result:url.endsWith('/events')?
      {events:[{id:1,kind:'log',title:dangerous,observed_at:1,path:'/var/log/operation.log'}],next_before:null}:status})};
  };
  loadThrough('monitor.js');await flush();
  overview.targets=[{name:'board',monitor:status}];
  document.dispatchEvent(new context.CustomEvent('rmg:overview',{detail:overview}));
  const card=context.rmgMonitor.card('board');
  function texts(element){return [element.textContent,...element.children.flatMap(texts)];}
  assert(texts(card).some(t=>t.includes('2 条')));
  await context.rmgMonitor.open('board');await flush();
  const dialog=document.body.children.find(e=>e.id==='monitor-dialog');
  assert(dialog.open);
  assert(texts(dialog).includes('192.0.2.1')&&texts(dialog).includes('192.0.2.2'));
  assert(texts(dialog).includes(dangerous));
  function tags(element){return [element.tagName,...element.children.flatMap(tags)];}
  assert(!tags(dialog).includes('img'),'Log text must never become markup');
  status.stale=true;
  document.dispatchEvent(new context.CustomEvent('rmg:overview',{detail:overview}));
  assert(texts(card).includes('数据已过期'));
})().catch(error=>{console.error(error);process.exitCode=1});
""")
