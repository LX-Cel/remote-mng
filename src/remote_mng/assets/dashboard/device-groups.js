"use strict";

window.rmgDeviceGroups = function ({field, node, button, state, mutate, refresh, edit, redraw, revealTarget, active, errorText, feedback}) {
  const panels = new Map();
  const expanded = new Set([""]);
  const dialog = field("device-group-dialog");
  const titles = {create: "新建分组", rename: "重命名分组", move: "移至分组", collect: "移入已有连接", dissolve: "解散分组"};
  const actions = {create: "创建分组", rename: "保存名称", move: "移动连接", collect: "移入分组", dissolve: "解散分组"};
  let draft = null;
  const snapshot = () => state()?.device_groups;
  const member = name => {
    const members = snapshot()?.members;
    return members && Object.hasOwn(members, name) ? members[name] : "";
  };
  const groupName = id => snapshot()?.groups.find(group => group.id === id)?.name || "未分组";

  function fillOptions(select, value) {
    select.replaceChildren();
    for (const {id, name} of [{id: "", name: "未分组"}, ...(snapshot()?.groups || [])]) {
      const option = node("option", name);
      option.value = id;
      select.append(option);
    }
    select.value = value;
  }
  function close() {
    draft = null;
    if (dialog.open) dialog.close();
  }
  function cancel() {
    const request = draft;
    close();
    if (request && active()) (panels.get(request.id)?.toggle || field("new-device-group")).focus({preventScroll: true});
  }
  function report(text) {
    field("group-error").textContent = text;
    field("group-error").hidden = !text;
  }
  function open(mode, id = "", target = null) {
    const data = snapshot();
    if (!data || !active()) return;
    const named = mode === "create" || mode === "rename";
    const pickTargets = mode === "create" || mode === "collect";
    const name = groupName(id);
    draft = {mode, id, target, revision: data.revision, choices: [], busy: false};
    field("device-group-title").textContent = titles[mode] + (mode === "create" ? "" : " · " + (target?.name || name));
    field("group-name-field").hidden = !named;
    field("group-name").required = named;
    field("group-name").value = mode === "rename" ? name : "";
    field("group-destination-field").hidden = mode !== "move";
    if (mode === "move") fillOptions(field("group-destination"), member(target.name));
    const members = field("group-targets");
    members.replaceChildren();
    if (pickTargets) {
      for (const item of state().targets) {
        if (mode === "collect" && member(item.name) === id) continue;
        const label = node("label", null, "check-label"), input = node("input");
        input.type = "checkbox";
        input.disabled = !item.target_generation;
        const details = [item.config.host, member(item.name) ? groupName(member(item.name)) : ""].filter(Boolean);
        label.append(input, node("span", item.name), node("small", details.join(" · "), "small"));
        members.append(label);
        draft.choices.push({input, target: {name: item.name, generation: item.target_generation}});
      }
    }
    field("group-targets-field").hidden = !pickTargets || !draft.choices.length;
    const count = Object.values(data.members).filter(groupId => groupId === id).length;
    const description = mode === "dissolve" ? (count ? count + " 个连接将移至未分组，已有终端和任务继续保留。" : "此空分组将被移除。") :
      mode === "collect" && !draft.choices.length ? "所有连接都已在此分组。" : "";
    field("group-description").textContent = description;
    field("group-description").hidden = !description;
    field("group-submit").textContent = actions[mode];
    field("group-submit").disabled = mode === "collect" && !draft.choices.length;
    field("group-submit").className = mode === "dissolve" ? "danger" : "";
    report("");
    if (!dialog.open) dialog.showModal();
    (named ? field("group-name") : mode === "move" ? field("group-destination") :
      mode === "collect" && draft.choices.length ? draft.choices[0].input : field("group-cancel")).focus();
  }
  field("new-device-group").addEventListener("click", () => open("create"));
  field("group-cancel").addEventListener("click", cancel);
  dialog.addEventListener("cancel", event => { event.preventDefault(); cancel(); });
  document.addEventListener("rmg:view-changed", event => { if (event.detail.view !== "devices") close(); });

  field("device-group-form").addEventListener("submit", async event => {
    event.preventDefault();
    const request = draft;
    if (!request || request.busy || !active() || field("group-submit").disabled) return;
    const {mode, id, target} = request;
    const params = {expected_revision: request.revision};
    if (mode !== "create") params.group_id = id;
    if (mode === "create" || mode === "rename") {
      params.name = field("group-name").value.trim();
      if (!params.name) { report("请输入分组名称。"); field("group-name").focus(); return; }
    }
    if (mode === "create" || mode === "collect") params.targets = request.choices.filter(choice => choice.input.checked).map(choice => choice.target);
    if (mode === "collect" && !params.targets.length) { report("请选择要移入的连接。"); return; }
    if (mode === "move") {
      params.group_id = field("group-destination").value || null;
      params.targets = [{name: target.name, generation: target.target_generation}];
    }
    request.busy = true;
    field("group-submit").disabled = true;
    try {
      const result = await mutate(mode === "collect" ? "move" : mode, params);
      if (draft !== request || !active()) return;
      close();
      const destination = mode === "create" ? result.group_id : params.group_id;
      if (mode !== "dissolve") reveal(destination || "");
      redraw();
      const focus = mode === "move" ? revealTarget(target) : null;
      (focus || panels.get(destination || "")?.toggle || field("new-device-group")).focus({preventScroll: true});
      feedback({create: "已创建分组", rename: "已重命名分组", move: "已移动连接", collect: "已移入连接", dissolve: "已解散分组"}[mode]);
    } catch (error) {
      if (draft !== request || !active()) return;
      if (!["invalid_group_name", "group_name_exists", "invalid_argument"].includes(error.code)) {
        await refresh();
        if (draft !== request || !active()) return;
        report("请关闭窗口，核对设备列表后重新操作。" + (error.code ? " " + errorText(error) : " 请求结果待核实。"));
        return;
      }
      report(errorText(error));
      field("group-submit").disabled = false;
    } finally { request.busy = false; }
  });

  function reveal(id) {
    expanded.add(id);
    panels.get(id)?.setOpen(true);
  }
  function buildPanel(group, list, filtered) {
    const section = node("section", null, "device-group");
    section.dataset.groupId = group.id;
    const heading = node("div", null, "device-group-bar");
    const toggle = node("button", group.name, "group-toggle");
    toggle.type = "button";
    toggle.setAttribute("aria-label", group.name);
    const title = node("h3");
    title.append(toggle);
    const counts = node("span", null, "group-count");
    const body = node("div", null, "device-group-members");
    body.id = "group-members-" + (group.id || "ungrouped");
    counts.id = body.id + "-count";
    toggle.setAttribute("aria-controls", body.id);
    toggle.setAttribute("aria-describedby", counts.id);
    function setOpen(value) {
      toggle.setAttribute("aria-expanded", String(value));
      body.hidden = !value;
    }
    setOpen(filtered || expanded.has(group.id));
    toggle.addEventListener("click", () => {
      const value = body.hidden;
      if (!filtered) {
        if (value) expanded.add(group.id); else expanded.delete(group.id);
      }
      setOpen(value);
    });
    heading.append(title, counts);
    if (group.id) {
      const menu = node("details", null, "group-menu");
      const trigger = node("summary", "管理");
      trigger.setAttribute("aria-label", "管理分组 " + group.name);
      const options = node("div", null, "group-actions");
      const add = (label, callback) => options.append(button(label, () => { menu.open = false; return callback(); }));
      add("添加连接", () => edit(group.id));
      add("移入已有连接", () => open("collect", group.id));
      add("重命名", () => open("rename", group.id));
      add("解散分组", () => open("dissolve", group.id));
      menu.append(trigger, options);
      heading.append(menu);
    }
    section.append(heading, body);
    list.append(section);
    const panel = {body, counts, toggle, setOpen};
    panels.set(group.id, panel);
    return panel;
  }
  function layout(list, matched, urgent, query, protocol, rebuild) {
    const data = snapshot(), filtered = Boolean(query || protocol !== "all");
    field("new-device-group").disabled = !data;
    if (rebuild) panels.clear();
    if (!data?.groups.length) return;
    const buckets = new Map();
    for (const item of matched) {
      const id = member(item.name);
      if (!buckets.has(id)) buckets.set(id, []);
      buckets.get(id).push(item);
    }
    for (const group of [...data.groups, {id: "", name: "未分组"}]) {
      const matches = buckets.get(group.id) || [];
      if (!matches.length && (!group.id || (filtered && !(protocol === "all" && query && group.name.toLowerCase().includes(query))))) continue;
      const panel = rebuild ? buildPanel(group, list, filtered) : panels.get(group.id);
      const alerts = matches.filter(urgent).length;
      panel.counts.textContent = matches.length + " 个连接" + (alerts ? " · " + alerts + " 个需关注" : "");
    }
  }
  return {member, groupName, fillOptions, close, reveal, layout, panels,
    move: item => open("move", member(item.name), item)};
};
