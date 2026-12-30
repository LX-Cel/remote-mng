"use strict";

(() => {
  const routes = {target: "设备登录", jump: "跳板机", transfer: "独立传包入口", "transfer.jump": "传包跳板机"};
  const required = {password: "补填密码", private_key: "选择私钥", passphrase: "配置私钥口令",
    proxy_auth: "补填代理认证", host_key: "核对 SSH 指纹", ssh_config: "补齐本机 SSH 设置",
    login_flow: "补齐登录步骤", transfer_endpoint: "配置 SSH 传包端点"};
  const states = {new: "新增", imported: "已导入", duplicate: "重复", conflict: "名称冲突", skipped: "已跳过"};
  const NEED_PREVIEW = new Set(["device_import_plan_changed", "config_conflict", "group_conflict"]);
  const MAX_FILE_BYTES = 2 * 1024 * 1024;

  function endpoint(value) {
    if (!value?.host) return "";
    const protocol = value.protocol || "ssh";
    const host = value.host.includes(":") && !value.host.startsWith("[") ? "[" + value.host + "]" : value.host;
    return `${protocol.toUpperCase()} · ${value.username ? value.username + "@" : ""}${host}:${value.port || (protocol === "telnet" ? 23 : 22)}`;
  }
  const proxyEndpoint = value => endpoint({...value, protocol: value.type});

  function requirementsList(node, requirements) {
    const list = node("ul", null, "device-package-requirements");
    const labels = new Set((requirements || []).map(({route, kind}) =>
      (routes[route] || "连接配置") + " · " + (required[kind] || "需补配置")));
    for (const label of labels) list.append(node("li", label));
    return list;
  }

  function receiptSummary(result) {
    const counts = result.counts || {};
    const imported = Array.isArray(result.imported) ? result.imported.length : counts.new || 0;
    return `已导入 ${imported} 台 · 重复 ${counts.duplicate || 0} 台 · 跳过 ${(counts.conflict || 0) + (counts.skipped || 0)} 台`;
  }

  function create({field: $, node, state, active, api, refresh, identifier, feedback, errorText, download}) {
    const exportDialog = $("device-export-dialog"), importDialog = $("device-import-dialog");
    let exporting = null, importing = null;
    const exportFeedback = $("device-export-feedback"), importFeedback = $("device-import-feedback");
    function report(element, description = "", error = false) {
      const changed = element.textContent !== description;
      element.textContent = description;
      element.hidden = !description;
      element.setAttribute("role", error ? "alert" : "status");
      element.classList.toggle("error-message", error);
      if (changed && description) window.rmgMotion?.reveal(element, "status");
    }
    function control(label, handler) {
      const button = node("button", label, "quiet");
      button.type = "button";
      button.addEventListener("click", handler);
      return button;
    }
    const validExport = request => exporting === request && exportDialog.open && active();
    const validImport = request => importing === request && importDialog.open && active();

    function syncExport(request) {
      const review = Boolean(request.package);
      const allSelected = request.targets.length === request.selected.size;
      const count = $("device-export-count"), value = `已选 ${request.selected.size} / ${request.targets.length} 台`;
      if (count.textContent !== value) {
        count.textContent = value;
        if (exportDialog.open && !review) window.rmgMotion?.reveal(count, "status");
      }
      $("device-export-select-all").textContent = allSelected ? "清空选择" : "全选";
      $("device-export-selection").hidden = review || request.single && request.busy;
      $("device-export-preview").hidden = !review;
      $("device-export-review").hidden = review || request.single && request.busy;
      $("device-export-back").hidden = !review;
      $("device-export-download").hidden = !review;
      $("device-export-review").disabled = request.busy || !request.selected.size;
      $("device-export-select-all").disabled = request.busy;
      for (const [name, input] of request.checkboxes) {
        input.checked = request.selected.has(name);
        input.disabled = request.busy;
      }
      for (const {button, group} of request.groups) {
        const label = group.targets.every(item => request.selected.has(item.name)) ? "取消整组" : "选择整组";
        button.textContent = label;
        button.setAttribute("aria-label", label + " " + group.label);
        button.disabled = request.busy;
      }
    }
    function openExport(name, trigger) {
      const snapshot = state();
      if (!active() || !snapshot?.targets?.length || exporting) return;
      const request = exporting = {trigger, targets: snapshot.targets, selected: new Set(), checkboxes: new Map(), groups: []};
      if (name && snapshot.targets.some(item => item.name === name)) request.selected.add(name);
      const grouped = new Map((snapshot.device_groups?.groups || []).map(group => [group.id, {label: group.name, targets: []}]));
      const ungrouped = {label: "未分组", targets: []};
      for (const item of snapshot.targets) {
        const group = grouped.get(snapshot.device_groups?.members?.[item.name]) || ungrouped;
        group.targets.push(item);
      }
      const content = $("device-export-devices");
      content.replaceChildren();
      for (const group of [...grouped.values(), ungrouped]) {
        if (!group.targets.length) continue;
        const fieldset = node("fieldset", null, "device-package-group");
        if (grouped.size) {
          fieldset.append(node("legend", group.label));
          const toggle = control("选择整组", () => {
            const select = group.targets.some(item => !request.selected.has(item.name));
            for (const item of group.targets) select ? request.selected.add(item.name) : request.selected.delete(item.name);
            syncExport(request);
          });
          request.groups.push({button: toggle, group});
          fieldset.append(toggle);
        }
        for (const item of group.targets) {
          const label = node("label", null, "device-package-choice");
          const input = node("input");
          input.type = "checkbox";
          input.setAttribute("aria-label", item.display_name || item.name);
          input.addEventListener("change", () => {
            if (input.checked) request.selected.add(item.name);
            else request.selected.delete(item.name);
            syncExport(request);
          });
          request.checkboxes.set(item.name, input);
          const text = node("span", null, "device-package-choice-copy");
          text.append(node("strong", item.display_name || item.name),
            node("small", [item.display_name && item.name,endpoint(item.config)].filter(Boolean).join(" · ")));
          label.append(input, text);
          fieldset.append(label);
        }
        content.append(fieldset);
      }
      report(exportFeedback);
      request.single = Boolean(name && request.selected.has(name));
      if (request.single) void reviewExport();
      else syncExport(request);
      exportDialog.showModal();
      $("device-export-title").focus();
    }
    function renderExportReview(entries) {
      const list = $("device-export-reviewed");
      list.replaceChildren();
      for (const entry of entries) {
        const row = node("li", null, "device-package-row");
        const config = entry.config;
        row.append(node("strong", entry.name), node("p", [endpoint(config), entry.group].filter(Boolean).join(" · ")));
        if (config.jump) row.append(node("p", "跳板机 · " + endpoint(config.jump)));
        if (config.proxy) row.append(node("p", "代理 · " + proxyEndpoint(config.proxy)));
        if (config.jump?.proxy) row.append(node("p", "跳板机代理 · " + proxyEndpoint(config.jump.proxy)));
        if (config.transfer) row.append(node("p", "文件传输 · " + endpoint({...config.transfer, host: config.transfer.host || config.host})));
        if (config.transfer?.jump) row.append(node("p", "传包跳板机 · " + endpoint(config.transfer.jump)));
        if (config.transfer?.proxy) row.append(node("p", "传包代理 · " + proxyEndpoint(config.transfer.proxy)));
        if (config.transfer?.jump?.proxy) row.append(node("p", "传包跳板机代理 · " + proxyEndpoint(config.transfer.jump.proxy)));
        if (entry.requirements?.length) row.append(requirementsList(node, entry.requirements));
        list.append(row);
      }
    }
    $("device-export-select-all").addEventListener("click", () => {
      const request = exporting;
      if (!request || request.busy) return;
      request.selected = request.selected.size === request.targets.length ? new Set() : new Set(request.targets.map(item => item.name));
      syncExport(request);
    });
    async function reviewExport() {
      const request = exporting;
      if (!request?.selected.size || request.busy) return;
      request.busy = true;
      syncExport(request);
      report(exportFeedback, "正在读取所选设备…");
      try {
        const result = await api("device-packages/export", "POST", {names: [...request.selected]});
        if (!validExport(request)) return;
        renderExportReview(result.package.devices);
        request.package = result.package;
        report(exportFeedback);
      } catch (error) {
        if (validExport(request)) report(exportFeedback, errorText(error), true);
      } finally {
        if (validExport(request)) {
          request.busy = false;
          syncExport(request);
          if (request.package) {
            window.rmgMotion?.reveal($("device-export-preview"), "forward");
            $("device-export-download").focus();
          }
        }
      }
    }
    $("device-export-review").addEventListener("click", reviewExport);
    $("device-export-back").addEventListener("click", () => {
      exporting.package = null;
      exporting.single = false;
      syncExport(exporting);
      window.rmgMotion?.reveal($("device-export-selection"), "back");
      $("device-export-review").focus();
    });
    $("device-export-download").addEventListener("click", () => {
      const request = exporting;
      if (!validExport(request) || !request.package) return;
      download(request.package, "remote-mng-devices.json");
      feedback(`已导出 ${request.package.devices.length} 台设备。`);
      exportDialog.close();
    });

    function syncImport(request) {
      const busy = request.busy, completed = Boolean(request.result);
      $("device-import-close").disabled = Boolean(request.submission && busy);
      $("device-import-choose").disabled = busy || Boolean(request.submission);
      $("device-import-file-control").hidden = completed;
      $("device-import-preview").hidden = !request.preview;
      $("device-import-repreview").hidden = !request.package || !request.dirty || completed || Boolean(request.submission);
      $("device-import-repreview").disabled = busy;
      $("device-import-apply").hidden = completed || !request.preview || Boolean(request.dirty);
      $("device-import-apply").disabled = busy || request.dirty || !request.preview?.counts?.new;
      $("device-import-apply").textContent = request.submission ? "重试本次导入" : "确认导入";
      $("device-import-done").hidden = !completed;
      for (const input of request.inputs) input.disabled = busy || Boolean(request.submission);
    }
    function renderImportReview(request, rows, counts, completed = false) {
      const list = $("device-import-rows");
      list.replaceChildren();
      request.inputs = [];
      const setup = rows.filter(row => row.state === "new" && row.requirements?.length).length;
      $("device-import-summary").textContent = completed ? receiptSummary(request.result) :
        `新增 ${counts.new || 0} 台 · 重复 ${counts.duplicate || 0} 台 · 冲突 ${counts.conflict || 0} 台 · 需补配置 ${setup} 台`;
      for (const row of rows) {
        const card = node("li", null, "device-package-row");
        const header = node("div", null, "device-package-row-heading");
        const imported = completed && request.result.imported?.includes(row.import_name);
        const label = imported ? "已导入" : completed && row.state === "new" ? "需核对" : states[row.state] || "待确认";
        header.append(node("strong", row.import_name || row.name), node("span", label, "small"));
        card.append(header);
        if (row.import_name && row.import_name !== row.name) card.append(node("p", "原名称 · " + row.name));
        if (row.endpoint) card.append(node("p", endpoint(row.endpoint)));
        if (row.group) card.append(node("p", (row.group_action === "create" ? "新建分组 · " : "分组 · ") + row.group));
        if (row.requirements?.length) card.append(requirementsList(node, row.requirements));
        if (row.state === "conflict") {
          request.conflicts.add(row.name);
          const local = state()?.targets?.find(item => item.name === (row.import_name || row.name));
          if (local) card.append(node("p", "本机 · " + endpoint(local.config)));
        }
        if (!completed && request.conflicts.has(row.name)) {
          const label = node("label", "改名导入");
          const input = node("input");
          input.value = request.renames.get(row.name) || "";
          input.placeholder = "留空则跳过这台设备";
          input.autocomplete = "off";
          input.setAttribute("aria-label", "改名导入 " + row.name);
          input.addEventListener("input", () => {
            const name = input.value.trim();
            if (name) request.renames.set(row.name, name);
            else request.renames.delete(row.name);
            request.dirty = true;
            report(importFeedback, "名称已更改，请更新预览。");
            syncImport(request);
          });
          request.inputs.push(input);
          label.append(input);
          card.append(label);
        }
        list.append(card);
      }
    }
    async function previewImport(request) {
      if (!request.package || request.submission) return;
      request.busy = true;
      syncImport(request);
      report(importFeedback, "正在检查设备配置…");
      try {
        const selection = {package: request.package, renames: Object.fromEntries(request.renames)};
        const result = await api("device-packages/preview", "POST", selection);
        if (!validImport(request)) return;
        request.preview = result;
        request.selection = selection;
        request.dirty = false;
        renderImportReview(request, result.rows, result.counts);
        report(importFeedback, result.counts.new ? result.counts.conflict ?
          "确认后将保存新增设备，名称冲突的设备会跳过。" : "确认后将保存到本机。" : "当前没有可新增的设备。");
      } catch (error) {
        if (validImport(request)) {
          request.dirty = true;
          report(importFeedback, errorText(error), true);
        }
      } finally {
        if (validImport(request)) {
          request.busy = false;
          syncImport(request);
          if (request.preview && !request.dirty) window.rmgMotion?.reveal($("device-import-summary"), "status");
        }
      }
    }
    for (const id of ["import-devices", "import-first-device"]) $(id)?.addEventListener("click", event => {
      if (!active() || importing) return;
      importing = {trigger: event.currentTarget, renames: new Map(), conflicts: new Set(), inputs: []};
      $("device-import-filename").textContent = "";
      $("device-import-rows").replaceChildren();
      report(importFeedback);
      syncImport(importing);
      importDialog.showModal();
      $("device-import-choose").focus();
    });
    $("device-import-choose").addEventListener("click", () => $("device-import-file").click());
    $("device-import-file").addEventListener("change", async event => {
      const file = event.currentTarget.files[0], request = importing;
      event.currentTarget.value = "";
      if (!file || !validImport(request) || request.busy) return;
      Object.assign(request, {package: null, preview: null, busy: true, dirty: false});
      request.conflicts.clear();
      request.renames.clear();
      $("device-import-filename").textContent = file.name;
      report(importFeedback);
      syncImport(request);
      try {
        if (file.size > MAX_FILE_BYTES) throw new Error("请选择 2 MiB 以内的设备配置包。");
        const content = await file.text();
        if (!validImport(request)) return;
        let parsed;
        try { parsed = JSON.parse(content.replace(/^\uFEFF/, "")); }
        catch { throw new Error("文件不是有效的 JSON。请重新选择设备导出文件。"); }
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("请选择设备导出文件。");
        request.package = parsed;
        await previewImport(request);
        if (validImport(request) && request.preview) $("device-import-title").focus();
      } catch (error) {
        if (validImport(request)) report(importFeedback, errorText(error), true);
      } finally {
        if (validImport(request)) {
          request.busy = false;
          syncImport(request);
        }
      }
    });
    $("device-import-repreview").addEventListener("click", () => previewImport(importing));
    $("device-import-apply").addEventListener("click", async () => {
      const request = importing;
      if (!request?.selection || request.busy || request.dirty || !request.preview?.counts?.new) return;
      request.submission ||= {...request.selection, plan_id: request.preview.plan_id, request_id: identifier()};
      request.busy = true;
      syncImport(request);
      report(importFeedback, "正在保存设备…");
      try {
        const result = await api("device-packages/import", "POST", request.submission);
        if (!validImport(request)) return;
        request.result = result;
        renderImportReview(request, result.rows, result.counts, true);
        const followUp = result.grouping_needs_review ? "部分设备的分组需核对，请在设备列表查看。" :
          result.state === "superseded" ? "本次导入已结束，请重新预览文件。" :
          result.state === "needs_attention" ? "部分结果需核对，请查看设备列表。" : "";
        report(importFeedback, followUp, Boolean(followUp));
        feedback(receiptSummary(result) + "。" + followUp);
        await refresh();
      } catch (error) {
        if (!validImport(request)) return;
        if (NEED_PREVIEW.has(error.code)) {
          request.submission = null;
          request.dirty = true;
          report(importFeedback, "设备或分组已变化，请更新预览后再导入。", true);
        } else {
          report(importFeedback, error.code ? errorText(error) : "结果尚未确认，可重试本次导入。", true);
        }
      } finally {
        if (validImport(request)) {
          request.busy = false;
          syncImport(request);
          if (request.result) $("device-import-done").focus();
        }
      }
    });
    for (const [dialog, closeId, getRequest] of [[exportDialog, "device-export-close", () => exporting],
      [importDialog, "device-import-close", () => importing]]) {
      $(closeId).addEventListener("click", () => dialog.close());
      window.rmgDashboard?.onBackdropClick?.(dialog, () => {
        const request = getRequest();
        if (request && !request.busy && !request.submission && !request.renames?.size) dialog.close();
      });
      dialog.addEventListener("cancel", event => { if ($(closeId).disabled) event.preventDefault(); });
      dialog.addEventListener("close", () => {
        if (dialog.open) return;
        const request = getRequest();
        if (dialog === exportDialog) {
          exporting = null;
          $("device-export-reviewed").replaceChildren();
          $("device-export-devices").replaceChildren();
        } else {
          importing = null;
          $("device-import-rows").replaceChildren();
          $("device-import-filename").textContent = "";
        }
        if (active() && request?.trigger?.isConnected) request.trigger.focus({preventScroll: true});
      });
    }
    $("device-import-done").addEventListener("click", () => importDialog.close());
    $("export-devices").addEventListener("click", event => openExport(null, event.currentTarget));
    function closePackages() {
      if (exportDialog.open) exportDialog.close();
      if (importDialog.open) importDialog.close();
    }
    document.addEventListener("rmg:view-changed", event => {
      if (event.detail.view !== "devices") closePackages();
    });
    document.addEventListener("rmg:console-lock", () => {
      closePackages();
      $("export-devices").disabled = true;
    });
    return {
      openExport,
      availability: () => { $("export-devices").disabled = !state()?.targets?.length; },
      setupPanel(item, edit, verifyFingerprint) {
        if (!item.import_requirements?.length) return null;
        const section = node("section", null, "device-import-requirements");
        const heading = node("h3", "需补配置");
        const actions = node("div", null, "actions");
        if (!verifyFingerprint || item.import_requirements.some(item => item.kind !== "host_key")) {
          actions.append(control("补齐连接配置", edit));
        }
        if (verifyFingerprint) actions.append(control("核对 SSH 指纹", verifyFingerprint));
        section.append(heading, requirementsList(node, item.import_requirements), actions);
        return section;
      },
    };
  }

  window.rmgDevicePackages = {create};
})();
