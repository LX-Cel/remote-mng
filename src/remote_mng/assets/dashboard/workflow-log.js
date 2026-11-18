"use strict";

(() => {
  const {el, button, field, input, select} = window.rmgWorkflowEditor;
  const pageBytes = 65536;

  // Pages point at the original operation, session or job. Searching fixes the end
  // cursor at the first read and keeps only one page plus a possible partial match.
  function logViewer(host, reference, initialStream, live) {
    const stream = select(reference.kind === "session" ? [["stdout","终端输出"]]
      : [["stderr","错误输出"],["stdout","标准输出"]], reference.kind === "session" ? "stdout" : initialStream);
    const query = input("", "输入要查找的文字");
    query.maxLength=512;
    const notice=el("p",null,"muted"), output=el("pre",null,"wf-log-output");
    notice.setAttribute("role","status");output.tabIndex=0;
    const navigation=el("div",null,"actions"), form=el("form",null,"wf-log-search");
    const first=button("开头",()=>page("first")), last=button("末尾",()=>page("last"));
    const previous=button("上一页",()=>page("previous")), next=button("下一页",()=>page("next"));
    const find=el("button","搜索原日志"), cancel=button("取消搜索",cancelSearch);
    first.dataset.wfLogFirst="";last.dataset.wfLogLast="";query.dataset.wfLogQuery="";
    find.type="submit";cancel.hidden=true;output.dataset.wfLogOutput="";
    navigation.append(first,previous,next,last);
    form.append(field("在当前输出流中查找",query),find,cancel);
    host.append(field("日志来源",stream),navigation,form,notice,output);
    let active=null, scan=null, bounds=null, range=null;

    function stop() {
      active?.abort();
      active=null;
    }
    function cancelSearch() {
      stop(); scan=null; find.disabled=false;find.textContent="搜索原日志";cancel.hidden=true;
      notice.textContent="搜索已取消。";navState();
    }
    function navState() {
      previous.disabled=!range || range.start<=bounds?.start;
      next.disabled=!range || range.end>=bounds?.end;
    }
    function read(offset,limit,signal) {
      const params=new URLSearchParams({kind:reference.kind,stream:stream.value,offset:String(offset),limit:String(limit)});
      if(reference.kind==="job"){
        params.set("target",reference.target);params.set("job_id",reference.id);
        params.set("text_page","1");
        if(reference.generation)params.set("generation",reference.generation);
      }else params.set("id",reference.id);
      return window.rmgDashboard.api("logs?"+params,"GET",{}, {},false,signal);
    }
    function unavailable(log) {
      if(log.logs_deleted)return "原日志已清理。";
      if(log.log_incomplete)return "日志记录不完整。";
      if(log.gap || log.log_truncated || log.base_offset>0)return "部分较早的日志未保留。";
      return "";
    }
    function current(signal) {return !signal.aborted && live();}
    function display(log, warning) {
      range={start:log.offset,end:log.next_offset};
      output.textContent=log.data || "该输出流暂无内容。";
      notice.textContent=[warning,"已显示字节 "+range.start+"–"+range.end+"，共 "+bounds.end+" 字节。"].filter(Boolean).join(" ");
      navState();
    }
    async function page(where) {
      stop();scan=null;find.disabled=false;find.textContent="搜索原日志";cancel.hidden=true;
      active=new AbortController();const signal=active.signal;
      notice.textContent="正在读取原日志…";
      try{
        // Reading offset zero also obtains the retained start and current end for old runs.
        let log;
        if(!bounds || where==="first" || where==="last"){
          log=await read(0,where==="last"?1:pageBytes,signal);
          if(!current(signal))return;
          bounds={start:log.base_offset??log.offset,end:log.snapshot_size??log.next_offset};
        }
        const offset=where==="first"?bounds.start:where==="last"?Math.max(bounds.start,bounds.end-pageBytes)
          :where==="previous"?Math.max(bounds.start,range.start-pageBytes):range.end;
        if(!log || log.offset!==offset || where==="last")log=await read(offset,pageBytes,signal);
        if(!current(signal))return;
        bounds.end=log.snapshot_size??Math.max(bounds.end,log.next_offset);
        bounds.start=log.base_offset??bounds.start;
        display(log,unavailable(log));
      }catch(error){if(current(signal)){notice.textContent="无法读取这份原日志。"+error.message;navState();}}
    }
    async function search() {
      const term=query.value;
      if(!term){query.focus();return;}
      stop();active=new AbortController();const signal=active.signal;
      if(!scan || scan.term!==term)scan={term,offset:0,end:null,carry:"",text:"",position:0,count:0,warning:""};
      const s=scan;
      cancel.hidden=false;find.disabled=true;
      try{
        for(;;){
          const index=s.text.indexOf(term,s.position);
          if(index!==-1){
            s.position=index+term.length;s.count++;
            const hit=el("mark",term);
            output.replaceChildren(document.createTextNode(s.text.slice(Math.max(0,index-512),index)),hit,
              document.createTextNode(s.text.slice(s.position,s.position+1024)));
            range={start:s.page.offset,end:s.page.next_offset};navState();
            notice.textContent=[s.warning,"第 "+s.count+" 处匹配，已显示附近内容。"].filter(Boolean).join(" ");
            find.textContent="查找下一处";return;
          }
          if(s.end!==null && s.offset>=s.end){
            notice.textContent=[s.warning,s.count?"已查到这份日志末尾。":"在本次保留的日志中未找到。"].filter(Boolean).join(" ");
            find.textContent="重新搜索";scan=null;return;
          }
          const size=s.end===null?pageBytes:Math.min(pageBytes,s.end-s.offset);
          const log=await read(s.offset,size,signal);
          if(!current(signal))return;
          if(s.end===null){
            s.end=log.snapshot_size??log.next_offset;
            bounds={start:log.base_offset??log.offset,end:s.end};
          }
          if(unavailable(log))s.warning=unavailable(log);
          if(log.offset>=s.end){s.offset=s.end;s.text="";continue;}
          if(log.next_offset>s.end){
            // An incomplete character at the original end may have been completed by later output.
            // Do not search beyond the snapshot.
            s.offset=s.end;s.text="";continue;
          }
          const gap=log.gap || log.offset>s.offset;
          if(gap)s.carry="";
          s.text=s.carry+(log.data||"");s.position=0;s.page=log;
          s.carry=term.length>1?s.text.slice(1-term.length):"";
          if(log.next_offset<=s.offset || log.eof)s.end=Math.min(s.end,log.next_offset);
          s.offset=log.next_offset;
          notice.textContent="已搜索 "+s.offset+" / "+s.end+" 字节";
        }
      }catch(error){if(current(signal)){notice.textContent="搜索未完成。"+error.message;scan=null;}}
      finally{if(current(signal)){cancel.hidden=true;find.disabled=false;}}
    }
    stream.addEventListener("change",()=>{bounds=range=null;find.disabled=false;navState();page("first");});
    query.addEventListener("input",()=>{stop();scan=null;find.disabled=false;find.textContent="搜索原日志";cancel.hidden=true;});
    form.addEventListener("submit",event=>{event.preventDefault();search();});
    navState();page("first");
    return ()=>{if(scan)cancelSearch();else stop();};
  }
  window.rmgWorkflowEditor.logViewer=logViewer;
})();
