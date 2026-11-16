"use strict";

globalThis.RmgSettingsDraft = {
  create({field, latest, context, confirm, label, remember, error, errorText, preview}) {
    let baseline = null, saving = false;
    const values = (settings) => ({
      local_log_max_bytes: settings?.local_log_max_bytes ?? 67108864,
      default_timeout: settings?.default_timeout ?? 30,
    });
    const inputs = () => ({
      local_log_max_bytes: Math.round(Number(field("settings-log-limit").value) * 1048576),
      default_timeout: Number(field("settings-timeout").value),
    });
    function load(settings) {
      baseline = values(settings);
      field("settings-log-limit").value = baseline.local_log_max_bytes / 1048576;
      field("settings-timeout").value = baseline.default_timeout;
      remember();
    }
    field("settings-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const submit = event.submitter || field("settings-form").querySelector?.('button[type="submit"]');
      if (saving || submit?.disabled) return;
      saving = true;
      if (submit) submit.disabled = true;
      try {
        if (!baseline) throw Error("请先刷新设置。");
        const original = baseline, draft = inputs(), active = context();
        const currentDraft = () => active() && baseline === original && JSON.stringify(draft) === JSON.stringify(inputs());
        const snapshot = await latest();
        if (!currentDraft()) return;
        const current = values(snapshot.settings), patch = {}, conflicts = [];
        for (const key of Object.keys(draft)) {
          if (draft[key] === original[key] || draft[key] === current[key]) continue;
          patch[key] = draft[key];
          if (original[key] !== current[key]) conflicts.push(label(key) + "（原值 " + original[key] + "，当前 " + current[key] + "，草稿 " + draft[key] + "）");
        }
        if (!Object.keys(patch).length) { load(snapshot.settings); error(""); return; }
        if (conflicts.length && !await confirm("以下设置已被其他操作修改。使用草稿覆盖这些字段？\n" + conflicts.join("\n"))) {
          if (currentDraft()) error("保留了草稿。请核对当前值后再保存。");
          return;
        }
        if (!currentDraft()) return;
        await preview(patch, snapshot.revision);
        error("");
      } catch (ex) { error(errorText(ex)); }
      finally {
        saving = false;
        if (submit) submit.disabled = false;
      }
    });
    return {load};
  },
};
