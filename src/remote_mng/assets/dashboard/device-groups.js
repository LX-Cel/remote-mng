"use strict";

window.rmgDeviceGroups = function ({field, node, state, saveView, mutateGroup, refresh, edit, revealTarget, active, errorText, feedback, deviceResult}) {
  const panels = new Map();
  const foldAll = field("device-fold-groups");
  const folded = new Set(), filteredFolds = new Set();
  const storageKey = "rmg.devices.folded";
  let restored = false, saving = Promise.resolve();
  let filter = "";
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey));
    if (Array.isArray(saved)) {
      restored = true;
      for (const id of saved) if (typeof id === "string") folded.add(id);
    }
  } catch { /* Use this page's choices if browser storage is unavailable. */ }
  const dialog = field("device-group-dialog");
  const manageButton = field("manage-device-groups");
  const submit = field("group-submit");
  const groupNameInput = field("group-name");
  const ungrouped = {id: "", name: "未分组"};
  const titles = {create: "新建分组", rename: "重命名分组", collect: "移入已有连接", dissolve: "解散分组"};
  const actions = {create: "创建分组", rename: "保存名称", collect: "移入分组", dissolve: "确认解散分组"};
  const receipts = {create: "已创建分组", rename: "已重命名分组", collect: "已移入连接", dissolve: "已解散分组"};
  let draft = null, origin = null, selectedGroup = "";
  const snapshot = () => state()?.device_groups;
  const member = name => {
    const members = snapshot()?.members;
    return members && Object.hasOwn(members, name) ? members[name] : "";
  };
  const groupName = id => snapshot()?.groups.find(group => group.id === id)?.name || ungrouped.name;
  const counts = () => {
    const sizes = new Map();
    for (const id of Object.values(snapshot()?.members || {})) sizes.set(id, (sizes.get(id) || 0) + 1);
    sizes.set("", (state()?.targets.length || 0) - Object.keys(snapshot()?.members || {}).length);
    return sizes;
  };

  function radioChoices(container, options, name, selected, onChange) {
    const sizes = counts();
    let focused = null;
    const labels = options.map(group => {
      const label = node("label", null, "group-choice"), input = node("input");
      input.type = "radio";
      input.name = name;
      input.value = group.id;
      input.checked = group.id === selected;
      input.addEventListener("change", () => onChange(group.id));
      if (input.checked) focused = input;
      label.append(input, node("span", group.name, "group-choice-label"),
        node("span", (sizes.get(group.id) || 0) + " 台", "group-choice-count"));
      return label;
    });
    container.replaceChildren(...labels);
    return focused;
  }
  function picker(item) {
    const input = node("select", null, "device-group-move");
    input.setAttribute("aria-label", "移动到分组");
    input.title = "移动到分组";
    let revision, selected, saving = false;
    function sync() {
      const data = snapshot();
      input.hidden = !item.target_generation || !data?.groups.length;
      if (input.hidden || saving || revision === data.revision) return;
      revision = data.revision;
      selected = member(item.name);
      input.replaceChildren(...[...data.groups, ungrouped].map(group => {
        const option = node("option", group.name);
        option.value = group.id;
        return option;
      }));
      input.value = selected;
    }
    async function move(from, to, expected, undo = false) {
      if (saving || !active() || from === to) return;
      const current = () => state()?.targets.find(target => target.name === item.name)?.target_generation === item.target_generation;
      if (!current() || member(item.name) !== from || snapshot()?.revision !== expected) {
        sync();
        feedback("分组已更新，请查看当前位置。");
        return;
      }
      saving = true;
      input.setAttribute("aria-busy", "true");
      try {
        try {
          await mutateGroup("move", {group_id: to || null, expected_revision: expected,
            targets: [{name: item.name, generation: item.target_generation}]});
        } catch {
          // A lost response can follow a committed move. Read back, never replay.
          if (!await refresh()) {
            if (active()) feedback("暂时无法确认分组，恢复连接后将显示当前位置。");
            return;
          }
        }
        if (!active() || !current()) return;
        if (member(item.name) !== to) {
          feedback("分组已更新，设备仍在「" + groupName(member(item.name)) + "」。");
          return;
        }
        const focus = revealTarget(item);
        if (!focus) return;
        if (document.activeElement === input || !document.activeElement || document.activeElement === document.body)
          focus.focus({preventScroll: true});
        let restore;
        const after = snapshot().revision;
        if (!undo) {
          restore = node("button", "撤销移动", "quiet link");
          restore.type = "button";
          restore.addEventListener("click", () => move(to, from, after, true));
        }
        deviceResult((undo ? "已移回「" : "已移至「") + groupName(to) + "」", restore,
          () => current() && member(item.name) === to && snapshot()?.revision === after);
      } finally {
        saving = false;
        input.removeAttribute("aria-busy");
        revision = undefined;
        sync();
      }
    }
    input.addEventListener("change", () => move(selected, input.value, revision));
    sync();
    return {input, sync};
  }
  function fillEditor(value) {
    const options = [ungrouped, ...(snapshot()?.groups || [])];
    const input = field("device-group");
    input.value = options.some(group => group.id === value) ? value : "";
    radioChoices(field("device-group-options"), options, "device-group-choice", input.value, id => {
      input.value = id;
      input.dispatchEvent(new Event("change"));
    });
  }
  function close(restoreFocus = false) {
    const opener = origin;
    draft = origin = null;
    if (dialog.open) dialog.close();
    if (restoreFocus && active()) (opener?.isConnected !== false && opener ? opener : manageButton).focus({preventScroll: true});
  }
  function report(text) {
    field("group-error").textContent = text;
    field("group-error").hidden = !text;
  }
  function display(mode, title, trigger) {
    const managing = mode === "manage", named = mode === "create" || mode === "rename";
    field("device-group-title").textContent = title;
    field("group-manager").hidden = !managing;
    field("group-name-field").hidden = !named;
    groupNameInput.required = named;
    field("group-targets-field").hidden = true;
    field("group-description").hidden = true;
    field("group-mutation-actions").hidden = managing;
    report("");
    if (!dialog.open) {
      origin = trigger || document.activeElement;
      dialog.showModal();
    } else window.rmgMotion?.reveal(field("device-group-form"), managing ? "back" : "forward");
  }
  function renderManager() {
    const data = snapshot();
    const groups = data?.groups || [];
    if (!groups.some(group => group.id === selectedGroup)) selectedGroup = groups[0]?.id || "";
    field("group-list-field").hidden = !groups.length;
    field("group-list-empty").hidden = Boolean(groups.length);
    field("group-members-actions").hidden = !groups.length;
    field("group-rename").hidden = field("group-dissolve").hidden = !groups.length;
    field("group-rename").disabled = field("group-dissolve").disabled = !groups.length;
    draft.revision = data?.revision;
    const updateCollect = () => {
      field("group-collect").hidden = !state().targets.some(item => item.target_generation && member(item.name) !== selectedGroup);
    };
    updateCollect();
    return radioChoices(field("group-list"), groups, "group-manager", selectedGroup, id => {
      selectedGroup = id;
      updateCollect();
    });
  }
  function openManager(trigger, status = "") {
    if (!snapshot() || !active()) return;
    draft = {mode: "manage"};
    const focus = renderManager();
    field("group-status").textContent = status;
    display("manage", "管理分组", trigger);
    (focus || field("group-create")).focus();
  }
  function cancel() {
    if (draft?.busy) return;
    if (draft && draft.mode !== "manage") openManager();
    else close(true);
  }
  function open(mode, id = "") {
    const data = snapshot();
    if (!data || !active()) return;
    if (id && !data.groups.some(group => group.id === id)) return openManager();
    const name = groupName(id);
    const request = {mode, id, revision: data.revision, choices: [], busy: false};
    draft = request;
    groupNameInput.value = mode === "rename" ? name : "";
    const members = field("group-targets");
    const choices = [];
    if (mode === "create" || mode === "collect") {
      for (const item of state().targets) {
        if (mode === "collect" && member(item.name) === id) continue;
        const label = node("label", null, "group-choice"), input = node("input");
        input.type = "checkbox";
        input.disabled = !item.target_generation;
        const choice = node("span", null, "group-choice-label");
        const details = [item.config.host, member(item.name) ? groupName(member(item.name)) : ""].filter(Boolean);
        choice.append(node("span", item.display_name || item.name), node("small", details.join(" · "), "group-choice-meta"));
        label.append(input, choice);
        choices.push(label);
        request.choices.push({input, target: {name: item.name, generation: item.target_generation}});
        if (mode === "collect") input.addEventListener("change", () => {
          if (draft === request && !request.busy) submit.disabled = !request.choices.some(option => option.input.checked);
        });
      }
    }
    members.replaceChildren(...choices);
    const count = counts().get(id) || 0;
    const description = mode === "dissolve"
      ? (count ? count + " 台设备将移至「未分组」，已有终端和任务继续保留。解散后无法撤销。" : "此空分组将被移除，无法撤销。")
      : mode === "collect" && !choices.length ? "没有可以移入的连接。" : "";
    submit.textContent = actions[mode];
    submit.disabled = mode === "collect";
    submit.className = mode === "dissolve" ? "danger" : "";
    field("group-cancel").textContent = "返回";
    display(mode, titles[mode] + (mode === "create" ? "" : " · " + name));
    field("group-targets-field").hidden = !choices.length;
    field("group-description").textContent = description;
    field("group-description").hidden = !description;
    (mode === "create" || mode === "rename" ? groupNameInput :
      (mode === "collect" && request.choices.find(choice => !choice.input.disabled)?.input) || field("group-cancel")).focus();
  }
  manageButton.addEventListener("click", () => openManager(manageButton));
  field("group-create").addEventListener("click", () => open("create"));
  field("group-rename").addEventListener("click", () => open("rename", selectedGroup));
  field("group-collect").addEventListener("click", () => open("collect", selectedGroup));
  field("group-dissolve").addEventListener("click", () => open("dissolve", selectedGroup));
  field("group-add").addEventListener("click", () => {
    const id = selectedGroup;
    close(true);
    return edit(id);
  });
  field("device-group-close").addEventListener("click", () => close(true));
  field("group-cancel").addEventListener("click", cancel);
  dialog.addEventListener("cancel", event => { event.preventDefault(); cancel(); });
  window.rmgDashboard?.onBackdropClick?.(dialog, () => {
    if (draft?.mode === "manage") close(true);
  });
  document.addEventListener("rmg:view-changed", event => { if (event.detail.view !== "devices") close(); });
  document.addEventListener("rmg:console-lock", () => close());

  field("device-group-form").addEventListener("submit", async event => {
    event.preventDefault();
    const request = draft;
    if (!request || request.mode === "manage" || request.busy || !active() || submit.disabled) return;
    const {mode, id} = request;
    const params = {expected_revision: request.revision};
    if (mode !== "create") params.group_id = id;
    if (mode === "create" || mode === "rename") {
      params.name = groupNameInput.value.trim();
      if (!params.name) { report("请输入分组名称。"); groupNameInput.focus(); return; }
    }
    if (mode === "create" || mode === "collect") params.targets = request.choices.filter(choice => choice.input.checked).map(choice => choice.target);
    if (mode === "collect" && !params.targets.length) { report("请选择要移入的连接。"); return; }
    request.busy = true;
    submit.disabled = true;
    submit.setAttribute("aria-busy","true");
    try {
      const result = await mutateGroup(mode === "collect" ? "move" : mode, params);
      if (draft !== request || !active()) return;
      if (mode === "create") selectedGroup = result.group_id;
      openManager(null, receipts[mode]);
      feedback(receipts[mode]);
    } catch (error) {
      if (draft !== request || !active()) return;
      if (!["invalid_group_name", "group_name_exists", "invalid_argument"].includes(error.code)) {
        await refresh();
        if (draft !== request || !active()) return;
        report("请关闭窗口，核对设备列表后重新操作。" + (error.code ? " " + errorText(error) : " 请求结果待核实。"));
        return;
      }
      report(errorText(error));
      submit.disabled = false;
    } finally { request.busy = false; submit.removeAttribute("aria-busy"); }
  });

  function rememberFolds(ids, collapse) {
    if (filter) return;
    // Only opaque group identifiers belong in a browser preference.
    try { localStorage.setItem(storageKey, JSON.stringify([...folded])); } catch { /* Memory still works. */ }
    // A manager restart changes the loopback port. Keep a local fallback
    // without letting an older page overwrite another group's selection.
    if (!saveView || !Array.isArray(state()?.folded_groups)) return;
    for (let start = 0; start < ids.length; start += 1024) {
      const groupIds = ids.slice(start, start + 1024);
      saving = saving.then(() => saveView(groupIds, collapse)).catch(() => {});
    }
  }
  function updateFoldAll() {
    const groups = [...panels.values()].filter(panel => panel.size > 0);
    foldAll.hidden = Boolean(filter) || groups.length < 2;
    const text = groups.some(panel => !panel.body.hidden) ? "全部收起" : "全部展开";
    if (foldAll.textContent !== text) foldAll.textContent = text;
  }
  function setFold(panel, collapse, animate = false) {
    const {body, button, size} = panel;
    button.disabled = !size;
    if (size) button.setAttribute("aria-expanded", String(!collapse));
    else button.removeAttribute("aria-expanded");
    if (body.hidden === collapse) return;
    if (collapse && body.contains(document.activeElement)) button.focus({preventScroll:true});
    body.hidden = collapse;
    if (animate && !collapse) window.rmgMotion?.reveal(body, "content");
  }
  function toggleGroup(id, collapse) {
    const panel = panels.get(id);
    if (!panel?.size || panel.body.hidden === collapse) return;
    const choices = filter ? filteredFolds : folded;
    if (collapse) choices.add(id);
    else choices.delete(id);
    setFold(panel, collapse, true);
    rememberFolds([id], collapse);
    updateFoldAll();
  }
  function reveal(id) {
    if (panels.get(id)?.body.hidden) toggleGroup(id, false);
  }
  function firstResult() {
    const list = field("device-list");
    list.scrollTop = 0;
    // On phones the document scrolls behind the sticky search bar.
    if (!window.scrollY || !window.matchMedia?.("(max-width: 760px)").matches) return;
    const tools = list.parentElement?.querySelector(".directory-tools");
    if (!tools) return;
    const top = list.getBoundingClientRect().top - tools.getBoundingClientRect().bottom;
    if (top < -1) window.scrollBy({top, behavior: "instant"});
  }
  foldAll.addEventListener("click", () => {
    if (filter) return;
    const collapse = [...panels.values()].some(p => p.size && !p.body.hidden);
    const changed = [];
    for (const [id, panel] of panels) {
      if (!panel.size || panel.body.hidden === collapse) continue;
      changed.push(id);
      if (collapse) folded.add(id);
      else folded.delete(id);
      setFold(panel, collapse);
    }
    rememberFolds(changed, collapse);
    updateFoldAll();
    firstResult();
  });
  function buildPanel(group, list) {
    const section = node("section", null, "device-group");
    section.dataset.groupId = group.id;
    const heading = node("h3", null, "device-group-bar");
    const button = node("button", null, "group-toggle quiet");
    button.type = "button";
    const title = node("span", group.name, "group-title");
    title.title = group.name;
    title.id = "device-group-" + (group.id || "ungrouped");
    section.setAttribute("aria-labelledby", title.id);
    heading.setAttribute("aria-labelledby", title.id);
    button.setAttribute("aria-labelledby", title.id);
    const count = node("span", null, "group-count");
    const attention = node("span", null, "sr-only");
    count.id = title.id + "-count";
    attention.id = title.id + "-attention";
    button.setAttribute("aria-describedby", count.id + " " + attention.id);
    button.append(title, count, attention);
    heading.append(button);
    const body = node("div", null, "device-group-members");
    body.id = title.id + "-members";
    button.setAttribute("aria-controls", body.id);
    button.addEventListener("click", () => toggleGroup(group.id, !body.hidden));
    button.addEventListener("keydown", event => {
      if (event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) return;
      if (!["ArrowLeft","ArrowRight"].includes(event.key)) return;
      event.preventDefault();
      toggleGroup(group.id, event.key === "ArrowLeft");
    });
    section.append(heading, body);
    list.append(section);
    const panel = {body, count, attention, button};
    panels.set(group.id, panel);
    return panel;
  }
  function layout(list, matched, urgent, query, protocol, rebuild) {
    const data = snapshot(), filtered = Boolean(query || protocol !== "all");
    if (data && !restored) {
      restored = true;
      for (const id of state().folded_groups || []) folded.add(id);
    }
    if (rebuild && data && folded.size) {
      const ids = new Set(data.groups.map(group => group.id));
      if (ids.size) ids.add("");
      for (const id of folded) if (!ids.has(id)) folded.delete(id);
    }
    manageButton.disabled = !data;
    if (draft?.mode === "manage" && draft.revision !== data?.revision) {
      const restore = field("group-list").contains(document.activeElement);
      const focus = renderManager();
      if (restore) (focus || field("group-create")).focus();
    }
    const criteria = filtered ? JSON.stringify([query, protocol]) : "";
    if (filter !== criteria) filteredFolds.clear();
    filter = criteria;
    if (rebuild) panels.clear();
    if (!data?.groups.length) { foldAll.hidden = true; return; }
    const buckets = new Map();
    for (const item of matched) {
      const id = member(item.name);
      if (!buckets.has(id)) buckets.set(id, []);
      buckets.get(id).push(item);
    }
    for (const group of [...data.groups, ungrouped]) {
      const matches = buckets.get(group.id) || [];
      // Empty groups remain available to move into and to manage. Avoid
      // disabled headings above active devices in the everyday directory.
      if (!matches.length) continue;
      const panel = rebuild ? buildPanel(group, list) : panels.get(group.id);
      panel.size = matches.length;
      setFold(panel, (filtered ? filteredFolds : folded).has(group.id));
      const alerts = matches.filter(urgent).length, count = matches.length + " 台";
      if (panel.count.textContent !== count) panel.count.textContent = count;
      const attention = alerts ? alerts + " 台需关注" : "";
      if (panel.attention.textContent !== attention) panel.attention.textContent = attention;
      panel.count.title = [count, attention].filter(Boolean).join(" · ");
    }
    updateFoldAll();
  }
  return {member, groupName, fillEditor, layout, panels, reveal, firstResult, picker};
};
