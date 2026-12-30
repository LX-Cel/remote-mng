"use strict";
(() => {
  const ui=window.rmgWorkflowEditor;
  const {el,button,select}=ui;
  const drawings={
    workflow:"M4 3h6v6H4zM14 15h6v6h-6zM7 9v5a4 4 0 0 0 4 4h3",
    command:"M4 5l7 7-7 7 M13 19h7",
    build:"M8 5l-6 7 6 7m8-14 6 7-6 7M14 3l-4 18",
    transfer:"M3 7h18l-4-4m4 14H3l4 4",
    deploy:"M3 7l9-5 9 5v10l-9 5-9-5z M3 7l9 5 9-5M12 12v10M8 4.5l9 5",
    "build-deploy":"M12 16V3m-5 5 5-5 5 5M4 14v6h16v-6",
    test:"M4 4h16v16H4zM8 12l3 3 5-6",
  };
  function icon(key){
    const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
    const path=document.createElementNS(svg.namespaceURI,"path");
    path.setAttribute("d",drawings[key]);
    svg.setAttribute("aria-hidden","true");svg.setAttribute("viewBox","0 0 24 24");
    svg.append(path);
    return svg;
  }
  function when(value){
    if(!value)return "";
    const time=new Date(value*1000);
    return time.toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit",hour12:false});
  }
  ui.taskHome=function({add,agent,open,relocate,status,viewRun,recover}){
    const box=el("section",null,"task-start"), actions=el("div",null,"actions");
    const selectedEnvironments=new Map();
    const recent=el("section",null,"task-suggestions");
    recent.hidden=true;
    const toolbar=el("div",null,"task-start-row");
    const fromRecords=button("从执行记录创建",()=>window.rmgWorkbench.fromRecords());
    fromRecords.hidden=true;
    actions.append(fromRecords,button(window.rmgAgentRuns?"让 Agent 创建":"生成 Agent 指令",agent),button("添加任务",add,"primary"));
    const title=el("h2","常用任务");title.tabIndex=-1;
    const intro=el("div",null,"task-intro");
    const symbol=icon("workflow");
    const tip=el("p","保存编译、传包或上板验证的步骤，下次换台设备也能用。");
    intro.append(symbol,title,tip);
    toolbar.append(intro,actions);box.append(toolbar,recent);
    function setEmpty(empty) {
      box.classList.toggle("task-empty",empty);
      fromRecords.hidden=recent.hidden;
    }
    let read=0,signature;
    async function refresh(){
      const token=++read;
      try{
        const groups=await window.rmgWorkbench.recent();
        if(token!==read||signature===JSON.stringify(groups))return;
        signature=JSON.stringify(groups);
        recent.hidden=!groups.length;recent.replaceChildren();
        fromRecords.hidden=recent.hidden;
        if(groups.length)recent.append(el("h3","最近做过，可以复用"));
        for(const entry of groups){
          const row=el("div",null,"task-suggestion");
          const caption=el("div");
          caption.append(el("strong",entry.detail),el("small",[entry.label,when(entry.created_at)].filter(Boolean).join(" · "),"muted"));
          const review=button("核对并保存",()=>window.rmgWorkbench.preview(entry.ids,review));
          row.append(caption);
          if(entry.ids.length>1&&window.rmgAgentRuns)row.append(button("让 Agent 整理",()=>window.rmgAgentRuns.open({intent:"reuse",refs:{ids:entry.ids},label:entry.label})));
          row.append(review);recent.append(row);
        }
      }catch{
        if(token===read){signature=null;recent.replaceChildren();recent.hidden=true;fromRecords.hidden=true;}
      }
    }
    function clear(){read++;signature=null;recent.hidden=true;fromRecords.hidden=true;recent.replaceChildren();selectedEnvironments.clear();}
    function card(row,use){
      const container=el("article",null,"task-card");
      const content=el("div",null,"task-content");
      const state=el("div",null,"task-last");
      const last=row.latest_run, pending=recover(row.id);
      if(last){
        const log=button(when(row.last_run_at),()=>viewRun(last.id),"quiet task-log");
        log.dataset.taskAction="history";
        log.prepend(status(last.state));
        log.setAttribute("aria-label","查看"+row.name+"最近运行记录，"+log.textContent);
        state.append(log);
      }else state.append(el("small","还未运行","muted"));
      if(row.description)content.append(el("p",row.description,"muted task-description"));
      content.append(state);
      const footer=el("div",null,"task-card-actions");
      const targets=el("div",null,"task-destination");
      const saved=row.environments||[];
      const prior=selectedEnvironments.get(row.id);
      if(prior&&(prior.revision!==row.revision||prior.defaultId!==row.default_environment_id))
        selectedEnvironments.delete(row.id);
      const preferred=selectedEnvironments.get(row.id)?.id??row.default_environment_id??"";
      const removed=preferred&&!saved.some(e=>e.id===preferred);
      const environments=select([["","原始位置"],...saved.map(e=>[e.id,e.name+
        (e.stale?" · 需更新":e.id===row.default_environment_id?" · 默认":"")]),
        ...(removed?[[preferred,"环境已移除，请重选"]]:[])],preferred);
      environments.setAttribute("aria-label",row.name+"的运行环境");
      environments.dataset.taskAction="environment";
      const selected=()=>saved.find(e=>e.id===environments.value);
      const route=el("span",null,"task-route");
      const compactRoute=el("small",null,"wf-flow-route muted");
      use.querySelector("strong").after(compactRoute);
      route.setAttribute("role","status");
      const run=button("核对运行",()=>{
        if(pending||selected()?.stale)open(row,environments.value,false);
        else if(["running","queued","waiting","unknown"].includes(last?.state))viewRun(last.id);
        else open(row,environments.value,row.repeatable&&!environments.value?last.id:true);
      },"primary");
      const change=button("换设备或目录",()=>relocate(row,environments.value,change),"quiet");
      run.dataset.taskAction="run";
      change.dataset.taskAction="relocate";
      change.setAttribute("aria-label","换设备或目录 · "+row.name);
      function paint(){
        const item=selected(), missing=Boolean(environments.value&&!item);
        run.disabled=missing;
        change.disabled=missing;
        const location=item||row, labels=location.target_display_names||{};
        const names=location.devices?.map(alias=>Object.hasOwn(labels,alias)?labels[alias]:alias);
        route.textContent=missing?"待选择":names?.length?names.join(" → "):"";
        compactRoute.textContent=route.textContent;
        compactRoute.hidden=!route.textContent;
        targets.hidden=!route.textContent&&!saved.length&&!removed;
        run.textContent=pending?"查询提交":item?.stale?"核对旧配置":
          ["running","queued","waiting","unknown"].includes(last?.state)?"查看进度":row.repeatable&&!environments.value?"再次运行":"核对运行";
        change.hidden=Boolean(item?.stale||pending);
      }
      environments.addEventListener("change",()=>{
        selectedEnvironments.set(row.id,{id:environments.value,revision:row.revision,defaultId:row.default_environment_id});
        const previous=route.textContent;
        paint();
        if(route.textContent!==previous)window.rmgMotion?.reveal(route,"status");
      });
      if(saved.length||removed)targets.append(environments);
      targets.append(route);content.append(targets);
      if(row.position_count)footer.append(change);
      use.title="查看"+row.name+"详情";
      footer.append(run);
      paint();
      container.append(use,content,footer);
      return container;
    }
    return {box,refresh,clear,card,title,setEmpty};
  };
})();
