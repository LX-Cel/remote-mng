"use strict";

globalThis.RmgSettingsDraft = {
  create({field, latest, active, visible, confirm, label, feedback, error, errorText, apply}) {
    let baseline = null, saving = false, undo = null;
    const form = field("settings-form"), log = field("settings-log-limit"), timeout = field("settings-timeout");
    const submit = field("settings-save"), revert = field("settings-revert");
    const values = (settings) => ({
      local_log_max_bytes: settings?.local_log_max_bytes ?? 67108864,
      default_timeout: settings?.default_timeout ?? 30,
    });
    const inputs = () => ({
      local_log_max_bytes: Math.round(Number(log.value) * 1048576),
      default_timeout: Number(timeout.value),
    });
    const equal = (left, right) => Object.keys(left).every(key => left[key] === right[key]);
    const display = (key, value) => key === "local_log_max_bytes" ? `${Number((value / 1048576).toFixed(6))} MiB` : `${value} 秒`;
    const isDirty = () => Boolean(baseline && !equal(baseline, inputs()));
    function controls() {
      const dirty = isDirty();
      const status = field("settings-draft-state");
      const note = saving ? "正在保存…" : dirty ? "有未保存的修改" : "";
      if (status.textContent !== note) status.textContent = note;
      status.hidden = !note;
      log.disabled = timeout.disabled = !baseline;
      submit.disabled = saving || !dirty;
      revert.hidden = !dirty && !undo;
      revert.disabled = saving;
      revert.textContent = dirty ? "还原未保存的修改" : "撤销上次保存";
    }
    function sync(settings, submitted = null) {
      const draft = inputs();
      baseline = values(settings);
      if (!submitted || submitted.local_log_max_bytes === draft.local_log_max_bytes) log.value = baseline.local_log_max_bytes / 1048576;
      if (!submitted || submitted.default_timeout === draft.default_timeout) timeout.value = baseline.default_timeout;
      controls();
    }
    function load(settings) {
      if (!saving) sync(settings);
    }
    function begin(button) {
      saving = true; controls(); button.setAttribute("aria-busy", "true"); error("");
    }
    function finish(button) {
      saving = false; controls(); button.removeAttribute("aria-busy");
      if (revert.hidden && document.activeElement === revert) log.focus({preventScroll: true});
    }
    form.addEventListener("input", controls);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (saving || !isDirty() || !active()) return;
      begin(submit);
      try {
        const original = baseline, draft = inputs();
        const currentDraft = () => active() && baseline === original && equal(draft, inputs());
        const snapshot = await latest();
        if (!currentDraft()) return;
        const current = values(snapshot.settings), patch = {}, conflicts = [];
        for (const key of Object.keys(draft)) {
          if (draft[key] === original[key] || draft[key] === current[key]) continue;
          patch[key] = draft[key];
          if (original[key] !== current[key]) conflicts.push(`${label(key)}（原值 ${display(key, original[key])}，当前 ${display(key, current[key])}，草稿 ${display(key, draft[key])}）`);
        }
        if (!Object.keys(patch).length) { sync(snapshot.settings); feedback("当前设置已是这些值"); return; }
        if (conflicts.length && !visible()) {
          feedback("检测到设置冲突，草稿已保留。返回后可重新保存。");
          return;
        }
        if (conflicts.length && !await confirm("这些设置已在别处修改。使用当前草稿覆盖？\n" + conflicts.join("\n"), {
          title: "核对设置变更", acceptLabel: "覆盖这些设置", cancelLabel: "保留草稿",
        })) {
          if (currentDraft()) feedback("草稿已保留");
          return;
        }
        if (!currentDraft()) return;
        const result = await apply(patch, snapshot.revision);
        if (!active()) return;
        undo = {
          before: Object.fromEntries(Object.keys(patch).map(key => [key, snapshot.settings?.[key] ?? null])),
          after: patch,
        };
        sync(result.config?.settings || {...current, ...patch}, draft);
        feedback("设置已保存");
      } catch (ex) { error(errorText(ex)); }
      finally { finish(submit); }
    });
    revert.addEventListener("click", async () => {
      if (saving || !active()) return;
      if (isDirty()) {
        const focused = document.activeElement === revert;
        sync(baseline); error(""); feedback("已还原未保存的修改");
        if (focused && revert.hidden) log.focus({preventScroll: true});
        return;
      }
      if (!undo) return;
      begin(revert);
      try {
        const draft = inputs(), snapshot = await latest();
        if (!active() || !equal(draft, inputs())) return;
        const current = values(snapshot.settings);
        if (!equal(undo.after, current)) {
          undo = null; sync(snapshot.settings);
          error("这些设置已在别处更新，已显示当前值。");
          return;
        }
        const result = await apply(undo.before, snapshot.revision);
        if (!active()) return;
        sync(result.config?.settings || {...current, ...undo.before}, draft);
        undo = null;
        feedback("已撤销上次保存");
      } catch (ex) { error(errorText(ex)); }
      finally { finish(revert); }
    });
    controls();
    return {load, isDirty};
  },
};
