"use strict";
(() => {
  const ui=window.rmgWorkflowEditor;
  const {el,button,input,field,select}=ui;
  const key=item=>item.step_id+"."+item.field;
  const directory=item=>["destination_dir","cwd","command_dir"].includes(item.field);
  const normalize=(path,local)=>local?path.replaceAll("\\","/"):path;
  const short=path=>path.replace(/\/+$/,"");
  function join(base,child,local){
    if(!base||!child)return base;
    const win=local&&(base.includes("\\")||/^[a-z]:/i.test(base));
    const result=short(normalize(base,local))+"/"+child;
    return win?result.replaceAll("/","\\"):result;
  }
  // Existing links have priority. Only suggest a common directory on whole
  // path boundaries in the same role. Nothing is written into the source task.
  function groupPaths(fields,local){
    const roots=fields.filter(f=>!f.linked_to);
    const parents=roots.filter(f=>directory(f)&&f.value).sort((a,b)=>
      a.value.length-b.value.length||Number(b.field==="destination_dir")-Number(a.field==="destination_dir"));
    const groups=[];
    const ordered=[...parents,...roots.filter(f=>!parents.includes(f))];
    for(const root of ordered){
      const existing=fields.filter(f=>f.linked_to===key(root)).map(f=>({f,suffix:f.suffix,linked:true}));
      let attached=false;
      if(root.value&&!existing.length){
        for(const group of groups){
          if(!directory(group.root)||!group.root.value)continue;
          const base=short(normalize(group.root.value,local)), path=normalize(root.value,local);
          if(!base||base==="."||/^[a-z]:$/i.test(base)||base.split("/").includes(".."))continue;
          if(!path.startsWith(base+"/")&&!(path===base&&directory(root)))continue;
          const suffix=path.slice(base.length+1);
          if((suffix&&suffix.split("/").some(p=>!p||p==="."||p===".."))||/[\\:]/.test(suffix))continue;
          if(!suffix&&!directory(root))continue;
          group.children.push({f:root,suffix,linked:false});attached=true;break;
        }
      }
      if(!attached)groups.push({root,children:existing});
    }
    return groups;
  }

  function check(label){
    const text=el("label",null,"task-move-check"),box=el("input");
    box.type="checkbox";text.append(box,el("span",label));
    return {box,text};
  }
  function roleFields(form,role,config,targets,record){
    const shell=role.kind==="device",local=!shell, previous=config.bindings[role.key];
    if(shell)targets=ui.roleDevices(targets,record.definition,role);
    const place=el("fieldset"), bindings=targets.map(t=>[t.name,[t.display_name||t.name,t.config?.host].filter(Boolean).join(" · ")]);
    place.append(el("legend",role.label));
    const target=shell?select([["","选择设备"],...bindings],previous||""):input(previous,"项目目录");
    target.required=true;
    const identity=config.expected_target_generations[role.key];
    const old=targets.find(t=>t.name===previous);
    if(shell&&previous&&(!old||identity&&old.target_generation!==identity)){
      target.value="";
      place.append(el("p","原设备已移除或身份已变化，请重新核对设备。","bad"));
    }
    place.append(field(shell?"设备":"项目目录",target));
    // A missing value is deliberately unresolved after changing devices in
    // the details pane. Never refill it from the previous device's definition.
    const fields=config.fields.filter(f=>f.role===role.key);
    const groups=groupPaths(fields,local);
    const updates=[], onMove=[];
    for(const {root,children} of groups){
      const value=input(root.value,"填写"+root.label);
      value.required=true;value.maxLength=4096;
      const rootLabel=groups.filter(g=>g.root.label===root.label).length>1?root.step_label+" · "+root.label:root.label;
      place.append(field(rootLabel,value));
      const map=el("div",null,"task-map");
      const split=check("分别填写这些路径");
      const rows=children.map(({f,suffix,linked})=>{
        const line=el("div",null,"task-move-line"), path=el("code");
        const name=f.step_label+" · "+f.label;
        const override=input(f.value,"独立路径");override.maxLength=4096;
        const editor=field(name,override);editor.hidden=true;
        line.append(el("span",name),path);map.append(line,editor);
        return {f,suffix,line,path,override,editor,linked};
      });
      function paint(){
        for(const r of rows){
          r.line.hidden=split.box.checked;
          r.editor.hidden=!split.box.checked;r.override.required=split.box.checked;
          r.path.textContent=join(value.value.trim(),r.suffix,local)||"待填写";
        }
      }
      if(rows.length){
        const inferred=rows.some(r=>!r.linked);
        map.prepend(el("strong",(inferred?"建议一起调整 ":"同步调整 ")+rows.length+" 处路径"));
        if(shell&&root.field==="destination_dir"&&rows.some(r=>r.f.field==="cwd"||r.f.field==="command_dir"))
          map.append(el("small","文件通道与终端看到的目录不同时，请分别填写。","muted"));
        map.append(split.text);place.append(map);
        value.oninput=paint;split.box.onchange=paint;paint();
      }
      onMove.push(()=>[value,...rows.filter(r=>split.box.checked).map(r=>r.override)]);
      updates.push((paths,links)=>{
        const base=value.value.trim();
        paths(root,base);
        for(const row of rows){
          if(!split.box.checked&&record.definition.version===2&&["cwd","destination_dir"].includes(root.field)&&
            ["cwd","destination_dir","produces","source"].includes(row.f.field)){
            links.push({source:key(root),target:key(row.f),suffix:row.suffix});
          }else paths(row.f,split.box.checked?row.override.value.trim():join(base,row.suffix,local));
        }
      });
    }
    const changed=()=>shell?target.value!==previous||old?.target_generation!==identity:target.value.trim()!==previous;
    const keep=check(shell?"确认在新设备上继续使用以上未改动的路径":"确认换项目后仍使用以上未改动的绝对路径");
    const original=new Map();
    for(const item of place.querySelectorAll("input:not([type=checkbox])"))original.set(item,item.value.trim());
    const review=()=>{
      const unresolved=changed()&&onMove.flatMap(fn=>fn()).some(item=>{
        const path=item.value.trim();
        return path&&path===original.get(item)&&(shell||/^(?:[a-z]:|[\\/])/i.test(path));
      });
      keep.text.hidden=!unresolved;keep.box.required=unresolved;
    };
    target.addEventListener("change",()=>{keep.box.checked=false;review();});
    place.addEventListener("input",event=>{if(event.target!==keep.box)keep.box.checked=false;review();});
    review();place.append(keep.text);
    form.append(place);
    return (next,paths,links)=>{
      next.bindings[role.key]=target.value.trim();
      if(shell){
        const selected=targets.find(t=>t.name===target.value);
        if(!selected?.target_generation)throw Error("请核对设备身份，再重新选择设备。");
        next.expected_target_generations[role.key]=selected.target_generation;
      }
      for(const update of updates)update(paths,links);
    };
  }

  ui.changeLocations=async function({row,environment,trigger,seed,api,picker,write,apply}){
    const view=picker("换设备或目录 · "+row.name,trigger);
    if(!view)return;
    const {dialog,body}=view;
    dialog.classList.add("task-move");
    const message=el("p","正在读取设备和目录…","muted");
    message.setAttribute("role","status");body.append(message);dialog.showModal();
    const version={id:row.id,revision:row.revision};
    const save=write("environment-save");
    const resolve=()=>api("environment-resolve",{...version,environment_id:environment});
    try{
      const [rec,locations,settings]=await Promise.all([
        api("get",{id:row.id}),api("environments",{id:row.id}),
        environment?resolve().then(r=>r.run_settings):seed||{}
      ]);
      if(!dialog.open)return;
      if(rec.revision!==row.revision||locations.revision!==row.revision)throw Error("任务已变化，请刷新后重新选择。");
      const [config,admin]=await Promise.all([api("run-config",{...version,run_settings:settings}),
        rec.definition.roles.some(r=>r.kind==="device")?window.rmgDashboard.api("admin"):{}]);
      if(!dialog.open)return;
      message.textContent="";
      const form=el("form");
      form.autocomplete="off";
      let changed=false;
      form.addEventListener("input",event=>{if(event.target.closest("fieldset"))changed=true;});
      const parts=rec.definition.roles.map(r=>roleFields(form,r,config,admin.targets||[],rec));
      const literals=rec.definition.steps.filter(s=>s.script||s.action&&/(?:^|\s|=)["']?\/[A-Za-z0-9_.-]/.test(s.action)
        &&!config.fields.some(f=>f.step_id===s.id&&f.field==="command_dir"));
      if(literals.length)form.append(el("small","请核对「"+literals.map(s=>s.label).join("、")+"」中的固定路径。脚本和复杂命令保持原样。","muted"));
      const remember=check("保存为新环境，下次直接选择"), label=input("","例如 样机 B");
      label.maxLength=80;
      const name=field("新环境名称",label);name.hidden=true;
      const primary=check("下次打开时默认选中");primary.text.hidden=true;
      remember.box.onchange=()=>{
        name.hidden=primary.text.hidden=!remember.box.checked;
        label.required=remember.box.checked;
        if(remember.box.checked)label.focus();
      };
      const actions=el("div",null,"task-move-actions");
      const preview=el("button","核对运行","primary"),only=el("button","应用到任务详情","quiet");
      preview.type=only.type="submit";
      remember.box.addEventListener("change",()=>{only.textContent=remember.box.checked?"仅保存环境":"应用到任务详情";});
      actions.append(only,preview);form.append(remember.text,name,primary.text,message,actions);body.append(form);
      form.onsubmit=async event=>{
        event.preventDefault();
        if(form.inert)return;
        const run=event.submitter===preview;
        event.submitter?.setAttribute("aria-busy","true");
        form.inert=true;message.textContent="";
        try{
          if(environment){
            await resolve();
            if(!dialog.open)return;
            if(!changed&&!remember.box.checked){
              dialog.close();apply(null,environment,run);return;
            }
          }
          const next={...structuredClone(settings),bindings:Object.create(null),expected_target_generations:Object.create(null),paths:Object.create(null)};
          const paths=(f,value)=>{(next.paths[f.step_id]??=Object.create(null))[f.field]=value;};
          const links=[];
          for(const part of parts)part(next,paths,links);
          if(links.length||config.path_links.length||settings.path_links)next.path_links=links;
          const checked=await api("run-config",{...version,run_settings:next});
          if(!dialog.open)return;
          if(checked.missing_roles.length||checked.missing_paths.length)throw Error("请填好所有位置和路径。");
          let saved;
          if(remember.box.checked){
            saved=await save({...version,environment_revision:locations.environment_revision,run_settings:next,
              name:label.value.trim(),make_default:primary.box.checked});
          }
          if(!dialog.open)return;
          dialog.close();apply(next,saved?.environment_id,run);
        }catch(error){message.textContent=error.message;message.className="bad";}
        finally{form.inert=false;event.submitter?.removeAttribute("aria-busy");}
      };
      form.querySelector("input:not([type=checkbox]),select")?.focus({preventScroll:true});
    }catch(error){message.textContent=error.message;message.className="bad";}
  };
})();
