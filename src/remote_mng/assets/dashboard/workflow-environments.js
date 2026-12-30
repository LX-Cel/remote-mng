"use strict";
(() => {
  const ui = window.rmgWorkflowEditor;
  const {el,button,input,select,field} = ui;
  const key = f => f.step_id+"."+f.field;
  const describe = f => f.step_label+" · "+f.label;
  const positions = ["cwd","destination_dir"];
  const escapePath = s => s.replace(/[\\/]+$/u,"");
  const check = (label,checked=false) => {
    const box = el("input"), wrap=el("label",null,"wf-env-check");
    box.type="checkbox";box.checked=checked;wrap.append(box,el("span",label));
    return {box,wrap};
  };

  function addArgument(step,host,onChange) {
    const toggle=check("运行时选择一个命令参数",Boolean(step.argument));
    const fields=el("div",null,"wf-env-args");
    const label=input(step.argument?.label,"例如 构建类型");
    const ordered=step.argument&&[step.argument.default_option,...step.argument.options.filter(v=>v!==step.argument.default_option)];
    const options=input(ordered?.join(", "),"debug, release");
    label.maxLength=60;
    fields.append(field("参数名称",label),field("可选值（逗号分隔，第一项为默认值）",options),
      el("small","将所选值追加到单行命令末尾。请勿填写密码或密钥。","muted"));
    fields.hidden=!toggle.box.checked;
    function update(){
      fields.hidden=!toggle.box.checked;
      const items=options.value.split(/[,，]/).map(v=>v.trim()).filter(Boolean);
      if(toggle.box.checked)step.argument={label:label.value.trim(),options:items,default_option:items[0]||""};
      else delete step.argument;
      onChange();
    }
    toggle.box.onchange=update;label.oninput=options.oninput=update;
    host.append(toggle.wrap,fields);
  }

  function taskEnvironments(rec,host,{api,picker,write,load,live,fail,notify,busy,listChanged}) {
    let state, selected=null, base={}, blocked=false;
    const version={id:rec.id,revision:rec.revision};
    const save=write("environment-save"), setDefault=write("environment-default"), remove=write("environment-delete");
    const panel=el("div",null,"wf-env-panel");
    panel.hidden=true;
    const controls=el("div",null,"wf-env-ops");
    const choose=el("div",null,"wf-env-choices");
    choose.setAttribute("role","group");choose.setAttribute("aria-label","运行环境");
    const adjustment=el("small","本次调整","muted");
    choose.append(el("strong","运行环境"),adjustment);
    panel.append(choose);host.prepend(panel);
    const guarded=async fn=>{
      if(!live()||blocked)return;
      blocked=true;panel.inert=true;busy(true);
      try {await fn();}
      catch(error){if(live())fail(error);}
      finally {blocked=false;panel.inert=false;busy(false);}
    };
    const resolve=async env=>env?(await api("environment-resolve",{...version,environment_id:env})).run_settings:{};
    const remember=(env,settings)=>{selected=env;base=structuredClone(settings);};
    const revision=()=>({...version,environment_revision:state.environment_revision});
    function modal(trigger,title,content,accept,submit,danger=false){
      const view=picker(title,trigger);
      if(!view)return;
      const {dialog,body}=view;
      const message=el("p",null,"muted");message.setAttribute("role","alert");
      const form=el("form",null,"wf-bind-form"), confirm=el("button",accept,danger?"danger":"primary");
      confirm.type="submit";
      form.append(...content,message,confirm);
      form.onsubmit=async event=>{
        event.preventDefault();
        if(confirm.disabled)return;
        confirm.disabled=true;confirm.setAttribute("aria-busy","true");message.textContent="";
        try{await submit();if(dialog.open)dialog.close();}
        catch(error){if(dialog.open)message.textContent=error.message;}
        finally{confirm.disabled=false;confirm.removeAttribute("aria-busy");}
      };
      body.append(form);dialog.showModal();(form.querySelector("input,select")||confirm).focus();
    }
    function paths(trigger,config,settings){
      const items=new Map(config.fields.map(f=>[key(f),f]));
      const current=new Map(config.path_links.map(l=>[l.target,l]));
      const rows=[], fields=[el("p","只联动同一位置下的路径。文件通道和终端看到的目录不同，请保留独立路径。","muted")];
      for(const f of config.fields){
        const sources=config.fields.filter(root=>root.role===f.role&&root!==f&&positions.includes(root.field));
        if(!sources.length||!["cwd","destination_dir","produces","source"].includes(f.field))continue;
        const saved=current.get(key(f));
        const source=select([["","独立路径"],...sources.map(r=>[key(r),describe(r)])],saved?.source||"");
        const title="第 "+(rec.definition.steps.findIndex(s=>s.id===f.step_id)+1)+" 步 · "+describe(f);
        const suffix=input(saved?.suffix,"与起始目录相同可留空");
        const box=el("div",null,"wf-env-map");
        const rel=field("相对子目录或文件名",suffix);rel.hidden=!source.value;
        source.onchange=()=>{
          rel.hidden=!source.value;
          const root=items.get(source.value);
          const original=x=>rec.definition.steps.find(s=>s.id===x.step_id)?.[x.field];
          const normalize=v=>rec.definition.roles.some(r=>r.key===f.role&&r.kind==="workspace")?v?.replaceAll("\\","/"):v;
          const prefix=escapePath(normalize(root?.value||root&&original(root)||""))+"/", before=normalize(f.value||original(f));
          suffix.value=root&&before?.startsWith(prefix)?before.slice(prefix.length):"";
        };
        box.append(field(title,source),rel);
        fields.push(box);rows.push({f,source,suffix});
      }
      modal(trigger,"关联目录",fields,"应用目录关联",async()=>{
        const next=structuredClone(settings);
        next.path_links=[];
        next.paths??={};
        for(const {f,source,suffix} of rows){
          if(source.value){
            next.path_links.push({source:source.value,target:key(f),suffix:suffix.value.trim()});
            if(next.paths[f.step_id]){
              delete next.paths[f.step_id][f.field];
              if(!Object.keys(next.paths[f.step_id]).length)delete next.paths[f.step_id];
            }
          }else if(f.linked_to&&f.value){
            (next.paths[f.step_id]??={})[f.field]=f.value;
          }
        }
        const error=await load(next);if(error)throw error;
      });
    }
    function parameters(config,settings) {
      const editable=rec.definition.steps.filter(s=>s.argument||s.kind==="test");
      if(!editable.length)return;
      const edit=button("本次参数",()=>guarded(async()=>{
        let catalog;
        if(editable.some(s=>s.kind==="test")){
          try {catalog=await window.rmgDashboard.api("testing/catalog");}
          catch {throw Error("读取测试目录失败，请重新打开本次参数。");}
          if(!live()||!edit.isConnected)return;
        }
        const fields=[], entries=[], checks=[];
        for(const s of editable){
          const title="第 "+(rec.definition.steps.indexOf(s)+1)+" 步 · "+s.label;
          if(s.argument){
            const value=settings.arguments?.[s.id]??s.argument.default_option;
            const choice=select(s.argument.options.map(v=>[v,v]),value);
            fields.push(el("strong",title),field(s.argument.label,choice));
            entries.push(next=>{if(choice.value!==value)(next.arguments??={})[s.id]=choice.value;});
            continue;
          }
          // The identity and target are fixed by the workflow. Only expose the
          // public fields from that test's current, device-specific definition.
          const target=config.bindings[s.role];
          const spec=catalog.tests.find(t=>t.name===s.test&&ui.usableTest(t)&&(t.runnable_targets??t.allowed_targets).includes(target));
          fields.push(el("strong",[title,s.test,target].filter(Boolean).join(" · ")));
          if(!spec||!catalog.devices.some(d=>d.target===target&&d.enabled!==false)){
            fields.push(el("small","请先选择已启用且可运行此测试的设备。","muted"));
            continue;
          }
          const previous=settings.test_parameters?.[s.id]||{};
          const params=[];
          for(const [name,schema] of Object.entries(spec.parameters||{})){
            const base=Object.hasOwn(s.parameters||{},name)?s.parameters[name]:schema.default;
            const initial=Object.hasOwn(previous,name)?previous[name]:base;
            const item=ui.testParameter(name,schema,initial);
            // A full-match string rule can explicitly permit the empty string.
            const emptyText=schema.type==="string"&&!schema.enum&&(base===""||initial==="");
            item.control.required=!emptyText;
            fields.push(item.label);
            params.push({...item,name,base,initial,emptyText});
          }
          if(!params.length){
            fields.push(el("small","此测试没有可调整的参数。","muted"));
            continue;
          }
          const reset=button("恢复此步参数",()=>{
            for(const p of params)p.control.value=p.serialize(p.base);
            params[0].control.focus();
          });
          reset.setAttribute("aria-label","恢复此步参数 · "+title);
          fields.push(reset);
          entries.push(next=>{
            const values=Object.assign(Object.create(null),previous);
            for(const p of params){
              const value=p.emptyText?p.control.value:p.read();
              if(value===p.initial)continue;
              if(value===p.base)delete values[p.name];
              else values[p.name]=value;
            }
            if(JSON.stringify(values)===JSON.stringify(previous))return;
            if(Object.keys(values).length)(next.test_parameters??={})[s.id]=values;
            else delete next.test_parameters[s.id];
            checks.push({target,test:s.test,parameters:{...s.parameters,...values}});
          });
        }
        modal(edit,"本次参数",fields,"应用参数",async()=>{
          const next=structuredClone(settings);
          checks.length=0;
          entries.forEach(fill=>fill(next));
          if(next.test_parameters&&!Object.keys(next.test_parameters).length)delete next.test_parameters;
          // Use the same read-only validator as the test page, including its
          // full-match string rules. This never submits to the test queue.
          const dialog=fields[0].closest("dialog");
          for(const request of checks){
            await window.rmgDashboard.api("testing/preflight","POST",request);
            if(!live()||!dialog?.open||!edit.isConnected)return;
          }
          if(JSON.stringify(next)===JSON.stringify(settings))return;
          const error=await load(next);if(error)throw error;
        });
      }));
      controls.append(edit);
    }
    async function reviewSaved(item,trigger) {
      const record=await api("environment-resolve",{...version,environment_id:item.id,review_only:true});
      if(!live()||!trigger.isConnected)return;
      const view=picker("核对环境「"+item.name+"」",trigger);
      if(!view)return;
      const {dialog,body}=view, settings=record.run_settings;
      const label=id=>rec.definition.steps.find(s=>s.id===id)?.label||id;
      const add=(name,value)=>{
        const row=el("div",null,"wf-env-snapshot");
        row.append(el("span",name),el("code",String(value)));body.append(row);
      };
      body.append(el("p","保存于第 "+record.saved_revision+" 版，当前为第 "+rec.revision+" 版。","muted"));
      for(const [role,value] of Object.entries(settings.bindings))
        add(rec.definition.roles.find(r=>r.key===role)?.label||role,value);
      const names={cwd:"工作目录",source:"来源",produces:"产物",destination_dir:"接收目录",destination:"目标",artifact:"产物",command_dir:"命令中的目录"};
      for(const [id,paths] of Object.entries(settings.paths))
        for(const [k,value] of Object.entries(paths))add(label(id)+" · "+(names[k]||k),value);
      for(const link of settings.path_links||[]){
        const side=key=>{const [id,k]=key.split(".");return label(id)+" · "+(names[k]||k);};
        add(side(link.target),"跟随 "+side(link.source)+(link.suffix?" / "+link.suffix:""));
      }
      for(const [id,v] of Object.entries(settings.arguments||{}))add(label(id)+" · 参数",v);
      for(const [id,params] of Object.entries(settings.test_parameters||{}))
        for(const [k,v] of Object.entries(params))add(label(id)+" · "+k,v);
      const status=el("p",record.can_reuse?"确认这些位置仍适合当前步骤，再应用并另存新环境。":"请按当前设备与步骤重新选择位置。此处仅供参考。","muted");
      status.setAttribute("role","status");body.append(status);
      if(record.can_reuse){
        const apply=button("应用到本次配置",async()=>{
          apply.disabled=true;
          try {
            const checked=await api("environment-resolve",{...version,environment_id:item.id,review_only:true});
            if(!dialog.open||!live())return;
            if(!checked.can_reuse)throw Error("环境已变化，请重新核对。");
            const error=await load(checked.run_settings);
            if(error)throw error;
            dialog.close();notify("已应用到本次配置，确认运行前请核对当前步骤。");
          }catch(error){status.textContent=error.message;}
          finally{apply.disabled=false;}
        },"primary");
        body.append(apply);
      }
      dialog.showModal();
    }
    function paint(config,settings){
      if(!state)return;
      const previous=new Map([...choose.querySelectorAll("button")].map(node=>[node.dataset.wfEnvironment,node]));
      controls.replaceChildren();
      host.dataset.hasEnvironments=String(Boolean(state.environments.length));
      listChanged(Boolean(state.environments.length));
      const different=JSON.stringify(settings)!==JSON.stringify(base);
      const activate=async item=>{
        const target=item.id;
        const next=await resolve(target);
        if(!live())return;
        const last=[selected,base];
        remember(target,next);
        const error=await load(next);
        if(error){remember(...last);throw error;}
        if(live())notify();
      };
      let position=1;
      for(const item of [{id:null,name:"原始位置"},...state.environments]){
        const name=item.name+(item.stale?" · 需更新":item.id&&item.id===state.default_environment_id?" · 默认":"");
        if(!item.id&&!state.environments.length&&!different)continue;
        const key=item.id||"";
        const pick=previous.get(key)||el("button",name,"quiet");
        previous.delete(key);
        pick.type="button";
        if(pick.textContent!==name)pick.textContent=name;
        pick.onclick=async()=>{
          if(blocked||pick.getAttribute("aria-pressed")==="true")return;
          pick.setAttribute("aria-busy","true");
          try{await guarded(()=>item.stale?reviewSaved(item,pick):activate(item));}
          finally{pick.removeAttribute("aria-busy");}
          if(live() && document.activeElement===document.body)pick.focus({preventScroll:true});
        };
        pick.setAttribute("aria-label",name);
        pick.setAttribute("aria-pressed",String(!different&&selected===item.id));
        pick.dataset.wfEnvironment=key;
        const slot=choose.children[position++];
        if(slot!==pick)choose.insertBefore(pick,slot||null);
      }
      for(const node of previous.values())node.remove();
      panel.hidden=!state.environments.length;
      adjustment.hidden=!different;
      const persist=button("另存环境",()=>{
        const name=input("","例如 联调样机");name.maxLength=80;name.required=true;
        const primary=check("下次打开此任务时默认选中");
        const locations=rec.definition.roles.map(r=>el("p",r.label+" · "+config.bindings[r.key]));
        modal(persist,"保存本机运行环境",[field("环境名称",name),...locations,
          el("small","仅保存本任务的设备、目录、关联与公开参数。原位置和历史记录不变。","muted"),primary.wrap],
          "保存环境",async()=>{
            const settingsToSave=structuredClone(settings);
            settingsToSave.expected_target_generations={...config.expected_target_generations};
            const result=await save({...revision(),run_settings:settingsToSave,name:name.value.trim(),make_default:primary.box.checked});
            if(!live())return;
            state=result;
            await activate({id:result.environment_id});
            notify("已保存运行环境。");
          });
      });
      persist.hidden=Boolean(config.missing_roles.length||config.missing_paths.length);
      const link=button("关联目录",()=>paths(link,config,settings));
      if(rec.definition.version===2 && config.fields.some(r=>positions.includes(r.field)&&config.fields.some(f=>f.role===r.role&&f!==r)))
        controls.append(link);
      parameters(config,settings);
      controls.append(persist);
      if(state.environments.length){
        const manage=button("管理环境",()=>{
          const view=picker("管理本机运行环境",manage);
          if(!view)return;
          const {body,dialog}=view;
          const alert=el("p",null,"muted");alert.setAttribute("role","alert");
          const update=async(fn,after)=>{
            body.inert=true;
            try{
              const updated=await fn();
              if(!live())return;
              state=updated;after?.();paint(config,settings);dialog.close();
            }catch(error){alert.textContent=error.message;}
            finally{body.inert=false;}
          };
          for(const item of state.environments){
            const row=el("div",null,"wf-env-manager"), isDefault=state.default_environment_id===item.id;
            const def=button(isDefault?"取消默认":"设为默认",()=>update(()=>setDefault({...revision(),environment_id:isDefault?null:item.id})));
            def.disabled=item.stale&&!isDefault;
            const del=button("删除",()=>{
              const warn=el("p","将永久删除本机环境「"+item.name+"」，无法撤销。设备、工作流和历史记录保留。");
              const cancel=button("取消",()=>{row.replaceChildren(...baseRow);del.focus();});
              row.replaceChildren(warn,cancel,
                button("永久删除环境",()=>update(()=>remove({...revision(),environment_id:item.id}),
                  ()=>{if(item.id===selected)remember(null,{});}),"danger"));
              cancel.focus();
              window.rmgMotion?.reveal(warn,"status");
            });
            const baseRow=[el("strong",item.name+(item.stale?" · 需更新":"")),def,del];
            row.append(...baseRow);body.append(row);
          }
          body.append(alert);dialog.showModal();
        });
        controls.append(manage);
      }
    }
    async function init(restored,chosen){
      state=await api("environments",{id:rec.id});
      if(state.revision!==rec.revision)throw Error("工作流已修改，请重新选择。");
      if(restored!=null)return restored;
      const environment=chosen===undefined?state.default_environment_id:chosen;
      if(!environment)return {};
      const initial=await resolve(environment);
      remember(environment,initial);
      return initial;
    }
    return {init,paint,controls,reset:()=>structuredClone(base),
      changed:settings=>JSON.stringify(settings)!==JSON.stringify(base),
      useOriginal:()=>remember(null,{}),
      named:settings=>selected&&JSON.stringify(settings)===JSON.stringify(base)?selected:null};
  }
  // If a user edits a linked child directly, keep that explicit path. Editing
  // only its parent updates every linked child without touching any scripts.
  function syncPathLinks(doc,original){
    function locate(record,key){
      const [id,field]=key.split(".");
      const step=record.steps.find(s=>s.id===id);
      return {step,field,value:step?.[field],role:field==="source"?step?.from_role:step?.role};
    }
    doc.path_links=doc.path_links.filter(link=>{
      const from=locate(doc,link.source),to=locate(doc,link.target);
      const previous=locate(original,link.target);
      if(!from.value||!to.value||from.role!==to.role||to.value.includes("{{"))return false;
      if(previous.value&&previous.value!==to.value)return false;
      const windows=doc.roles.find(r=>r.key===from.role)?.kind==="workspace" &&
        (from.value.includes("\\")||/^[a-z]:/i.test(from.value));
      const sep=windows?"\\":"/";
      const base=escapePath(from.value);
      to.step[to.field]=link.suffix?(base==="."?"":base+sep)+link.suffix.split("/").join(sep):from.value;
      return true;
    });
  }
  Object.assign(ui,{taskEnvironments,addArgument,syncPathLinks});
})();
