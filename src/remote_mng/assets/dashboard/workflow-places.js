"use strict";

(() => {
  const ui = window.rmgWorkflowEditor;
  const {choiceGroup, field, input} = ui;

  function locationName(doc, key, bindings = {}) {
    const role = doc.roles.find(item => item.key === key);
    if (!role) return "待选择";
    return [role.label, bindings[key] || "待绑定"].join(" · ");
  }

  function workflowDevices(targets, actions) {
    return targets.filter(t => t.target_generation && actions.every(action => t.workflow_actions?.includes(action)));
  }

  function roleDevices(targets, doc, role) {
    const required = new Set();
    for (const step of doc.steps) {
      if (step.from_role === role.key) required.add("download");
      if (step.role !== role.key) continue;
      const action = {remote:"exec", transfer:"upload", job:"job", session:"session", test:"test"}[step.kind];
      if (action) required.add(action);
      if (step.produces) required.add("download");
    }
    return workflowDevices(targets, [...required]);
  }

  function outputReference(step) { return "{{steps." + step.id + ".output}}"; }

  function outputLabel(doc, id) {
    const index = doc.steps.findIndex(step => step.id === id);
    if (index < 0) return null;
    const s=doc.steps[index];
    return "第 " + (index + 1) + " 步" + (s.kind === "transfer" ? "收到的文件" : s.produces||s.artifact ? "生成的文件" : "的输出");
  }

  function readable(doc, text) {
    return (text || "").replace(/\{\{\s*steps\.([\w-]+)\.output\s*\}\}/g, (ref, id) =>
      outputLabel(doc,id) ? "〔" + outputLabel(doc,id) + "〕" : ref);
  }

  // Definition roles travel with exports. Only the separate binding request carries a device or project.
  function places(doc, {bindings, generations, targets, system}, changed) {
    const values = {...bindings}, identities = {...generations};
    function role(key) { return doc.roles.find(item => item.key === key); }
    function add(kind, labelBase) {
      let key = kind, n = 1;
      while (role(key)) key = kind + (++n);
      const base = labelBase || (kind === "workspace" ? "项目目录" : "目标设备");
      let label = base, suffix = 1;
      while (doc.roles.some(item => item.label === label)) label = base + " " + (++suffix);
      doc.roles.push({key, kind, label});
      return key;
    }
    function first(kind, except) {
      return doc.roles.find(item => item.kind === kind && item.key !== except)?.key || add(kind);
    }
    function summary(key) {
      const bound = role(key)?.kind === "device" && targets.find(t => t.name === values[key] &&
        t.target_generation && identities[key] === t.target_generation);
      return locationName(doc, key, bound?.display_name ? {[key]:bound.display_name} : values);
    }
    function display(r) {
      if (r.kind === "workspace") return r.label + " · " + (system || "管理器") + (values[r.key] ? " · " + values[r.key] : "");
      return summary(r.key);
    }
    function picker(label, selected, onPick, allowed = ["workspace","device"]) {
      const options = [];
      for (const r of doc.roles.filter(r => allowed.includes(r.kind))) options.push([r.key, display(r)]);
      if (allowed.includes("device")) {
        const bound = new Set(doc.roles.filter(r => r.kind === "device" && identities[r.key] &&
          targets.some(t => t.name === values[r.key] && t.target_generation === identities[r.key])).map(r => values[r.key]));
        for (const t of targets.filter(t => t.target_generation && !bound.has(t.name)))
          options.push(["device:" + t.name, [t.display_name||t.name,t.config?.host].filter(Boolean).join(" · ")]);
      }
      if (allowed.includes("workspace")) options.push(["+workspace","＋ 本机项目"]);
      if (allowed.includes("device")) options.push(["+device","＋ 待绑定设备"]);
      const choose = choiceGroup(label, options, selected, async v => {
        const editor = choose.closest("form");
        let key = v;
        if (v.startsWith("+")) key = add(v.slice(1));
        if (v.startsWith("device:")) {
          const target = targets.find(t => "device:" + t.name === v);
          if (!target) return;
          key = add("device");
          values[key] = target.name; identities[key] = target.target_generation;
        }
        const accepted = await onPick(key);
        // A cancelled change must not leave an unused role or binding in the editor.
        if (accepted === false && key !== v) {
          doc.roles = doc.roles.filter(r => r.key !== key);
          delete values[key]; delete identities[key];
        }else if(accepted!==false && v.startsWith("+")){
          const newName=[...(editor?.querySelectorAll("[data-wf-place-name]")||[])].find(entry=>entry.dataset.wfPlaceName===key);
          if(newName){
            const group = newName.closest("[data-detail-view]");
            if (group) window.rmgDetailViews.setOpen(group,true);
            newName.focus();newName.select();
            return accepted;
          }
        }
        if (accepted!==false && !choose.isConnected) {
          [...(editor?.querySelectorAll("[data-wf-place]") || [])]
            .find(group => group.dataset.wfPlace === label)?.focus({preventScroll:true});
        }
        return accepted;
      });
      choose.dataset.wfPlace = label;
      return choose;
    }
    function project(key) {
      const entry = input(values[key], system?.includes("Windows") ? "如 D:\\projects\\app，或运行前选择" : "如 /home/me/project，或运行前选择");
      entry.addEventListener("input", () => { values[key] = entry.value.trim(); changed(); });
      return field("本机项目目录 · " + (system || "管理器"), entry);
    }
    function binding(docToSave) {
      const selected = {}, pinned = {};
      for (const {key,kind} of docToSave.roles) {
        if (!values[key]) continue;
        selected[key] = values[key];
        if (kind === "device" && identities[key]) pinned[key] = identities[key];
      }
      return {bindings:selected,expected_target_generations:pinned};
    }
    function name(key, label="分享时的环境名称") {
      const r=role(key), entry=input(r.label);
      entry.maxLength=100;
      entry.dataset.wfPlaceName=key;
      entry.addEventListener("change",()=>{
        const value=entry.value.trim();
        if(value){
          r.label=value;changed();
          for(const option of entry.closest("form").querySelectorAll('.wf-choice input[type="radio"]')){
            if(option.value===key)option.nextElementSibling.textContent=display(r);
          }
        }
        entry.value=r.label;
      });
      return field(label,entry);
    }
    return {add,first,role,summary,picker,project,binding,name};
  }

  Object.assign(ui,{locationName, workflowDevices, roleDevices, outputReference, outputLabel, readable, places});
})();
