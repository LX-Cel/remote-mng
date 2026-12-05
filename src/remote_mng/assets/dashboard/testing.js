"use strict";

/* Tests share the manager's queue. This page never sends arbitrary terminal input. */
(() => {
  const $ = (id) => document.getElementById(id);
  const dashboard = window.rmgDashboard;
  if (!dashboard || !$('test-run-form')) return;
  const confirmAction = dashboard.confirm;
  const clone = (value) => JSON.parse(JSON.stringify(value));
  const text = (tag, value, css) => {
    const item = document.createElement(tag);
    if (value !== undefined && value !== null) item.textContent = String(value);
    if (css) item.className = css;
    return item;
  };
  const states = {queued: '排队中', running: '执行中', needs_attention: '等待核实', completed: '已结束', cancelled: '已取消', rejected: '未执行', paused: '已暂停', ready: '已就绪'};
  const verdicts = {not_evaluated: '尚未判定', pass: '通过', fail: '失败', unknown: '结果未知'};
  const validations = {unverified: '尚未验证', simulator: '仅模拟器验证', device: '已在设备验证'};
  const stateLabel = (value) => states[value] || value || '尚未确认';
  const stamp = (value) => value ? new Date(typeof value === 'number' ? value * 1000 : value).toLocaleString('zh-CN', {hour12: false}) : '—';
  const identifier = () => 'ui-test-' + (typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : Array.from(crypto.getRandomValues(new Uint8Array(24)), (n) => n.toString(16).padStart(2, '0')).join(''));
  const api = (path, method = 'GET', body = {}) => dashboard.api('testing/' + path, method, body);
  const pageVisible = () => document.querySelector('[data-page="testing"]')?.hidden === false;
  let config = {devices: {}, definitions: {}, settings: {}};
  let revision = null, admin = {targets: [], profiles: []}, catalog = {devices: []};
  let selected = null, displayedRun = null, runs = [], offset = 0, generation = 0, detailRequest = 0;
  let resolvingRun = null;
  let refreshBusy = false, referencesPending = false, configPending = false, historyPending = false;
  let configEpoch = 0;
  let historyCursor = null, nextCursor = null, historyStack = [], loadedHistory = null;
  const historyQuery = () => {
    let path = 'runs?limit=100';
    const query = ($('test-run-search')?.value || '').trim(), state = $('test-run-state')?.value;
    if (query) path += '&query=' + encodeURIComponent(query);
    if (state && state !== 'all') path += '&state=' + encodeURIComponent(state);
    if (historyCursor != null) path += '&cursor=' + encodeURIComponent(historyCursor);
    return path;
  };
  let logGeneration = null, logView = null, loaded = false;
  let definitionOriginal = {}, editingName = null, definitionBase = null, parameterRows = [], metricRows = [];
  let runFields = [], pendingRun = null, pendingChange = null, replayDefinition = null, pendingCleanup = null;
  let requestInDoubt = false, previewGeneration = 0, configGeneration = 0, configPreviewScope = 0, acceptedRunId = null;
  let submitting = false, currentTab = 'run', editingTarget = '', deviceBase = null, settingsBase = null, pendingForm = null, renderedRuns = '';
  let runView = 'draft', runDefinitionKey = '', runInteraction = 0;
  let pendingTestTarget = null;
  const runDrafts = new Map();
  const dirtyForms = new Set();
  const formGenerations = new Map();
  const formNames = {'test-definition-form': '测试规则', 'test-device-form': '设备测试配置', 'test-settings-form': '队列设置'};
  function markDirty(id) { dirtyForms.add(id); formGenerations.set(id, (formGenerations.get(id) || 0) + 1); }
  for (const id of Object.keys(formNames)) for (const event of ['input', 'change']) $(id).addEventListener(event, (event) => { if (event.target.id !== 'test-device-target') markDirty(id); });
  async function discardForm(id, relevant = () => true) {
    const current = formGenerations.get(id), dirty = dirtyForms.has(id);
    if (dirty && !await confirmAction(formNames[id] + '尚未保存，放弃修改？')) return false;
    if (!relevant() || current !== formGenerations.get(id) || dirty !== dirtyForms.has(id) || !dashboard.hasToken()) return false;
    dirtyForms.delete(id);
    formGenerations.set(id, (current || 0) + 1);
    return true;
  }
  const reasons = {connection_lost: '设备连接已断开', daemon_restarted: '管理器已重启', observation_timeout: '等待结果超时', completion_timeout: '等待完成超时', timeout: '等待结果超时', developer_control: '终端已由开发者接管', device_paused: '设备队列已暂停', explicit_pause: '手动暂停', resource_busy: '设备正在执行其他测试', cancelled_before_dispatch: '已取消排队'};
  const reasonLabel = (reason) => reasons[reason] || reason || '';
  const cancelRequests = new Map();
  const evidenceCache = new Map();

  function message(value = '', error = false, id = 'testing-message') {
    const output = $(id);
    if (output.textContent === value && output.hidden === !value) return;
    output.textContent = value;
    output.hidden = !value;
    output.classList.toggle('error-message', error);
    output.setAttribute('role', error ? 'alert' : 'status');
    if (value) window.rmgMotion?.reveal(output, 'status');
  }
  function errorMessage(error) {
    const messages = {config_conflict: '配置已在另一个入口更新。刷新后重新检查变更。', test_resource_busy: '设备资源仍被占用，请先查看当前测试。', test_state_changed: '测试状态已改变。刷新并核对当前记录后再操作。', test_unverified: '这项测试尚未验证，不能自动执行。', test_unknown: '原测试结果仍不确定，请先核实，不要重新提交。', credential_missing: '管理器缺少登录信息，请在设备连接中补填。'};
    return messages[error.code] || error.message || String(error);
  }
  async function busy(button, callback, relevant = () => true, messageId = 'testing-message') {
    if (button?.disabled) return;
    if (button) { button.disabled = true; button.setAttribute('aria-busy', 'true'); }
    try { await callback(); }
    catch (error) { if (relevant()) message(errorMessage(error), true, messageId); }
    finally { if (button && relevant()) { button.disabled = button.id === 'test-preflight' && requestInDoubt; button.removeAttribute('aria-busy'); } }
  }
  const button = (label, callback, css = 'quiet') => {
    const item = text('button', label, css); item.type = 'button';
    item.addEventListener('click', () => busy(item, callback)); return item;
  };
  function option(select, value, label) { const item = text('option', label); item.value = value; select.append(item); }
  function fill(select, items, placeholder = '请选择') {
    const before = select.value; select.replaceChildren();
    if (placeholder !== null) option(select, '', placeholder);
    for (const item of items) option(select, item.value, item.label);
    if ([...select.options].some((item) => item.value === before)) select.value = before;
  }
  function renderDeviceReferences() {
    for (const [id, entries] of [['test-device-target', admin.targets], ['test-device-profile', admin.profiles]]) {
      const select = $(id), selected = select.value;
      const choices = entries.map((item) => ({value: item.name, label: item.name}));
      if (selected && !choices.some((item) => item.value === selected)) choices.push({value: selected, label: selected + '（已移除，请重新选择）'});
      fill(select, choices);
    }
  }
  function badge(value, label) {
    return text('span', label || stateLabel(value), 'badge ' + (value === 'pass' ? 'good' : value === 'fail' ? 'bad' : ['unknown', 'needs_attention'].includes(value) ? 'warn' : ''));
  }
  function facts(container, values) {
    container.replaceChildren();
    for (const [label, value] of values) container.append(text('dt', label), text('dd', value ?? '—'));
  }
  function showResult(container, result, heading) {
    container.replaceChildren(text('h3', heading));
    if (typeof result === 'string') { container.append(text('pre', result)); return; }
    if (result.verdict) container.append(badge(result.verdict, verdicts[result.verdict] || result.verdict));
    if (result.state) container.append(text('p', stateLabel(result.state), 'small'));
    if (result.command_preview) container.append(text('p', '预计发送的命令', 'small'), text('pre', result.command_preview));
    const blockers = {disabled: '设备或测试已停用', target_not_allowed: '此测试不适用于当前设备', definition_unverified: '测试规则尚未验证', simulator_requires_loopback: '模拟验证的测试只能连接本机模拟器', high_risk_not_supported: '不允许自动运行高风险测试', missing_frontend_prompt: '前台模板缺少就绪提示符', archive_space: '本机剩余空间不足'};
    for (const reason of result.blockers || []) container.append(text('p', blockers[reason] || reason, 'advice'));
    if (result.message || result.advice || result.reason) {
      const value = result.message || result.advice || result.reason;
      const translated = {'Execution and evidence are managed by the local daemon.': '可以关闭 Agent 或网页；本地管理器和设备连接需保持运行。', 'Query this same run ID; do not replay the test. Verify device state before releasing resources.': '请查询原测试，不要重跑。确认设备状态后再解除占用。'};
      container.append(text('p', translated[value] || value, 'advice'));
    }
    const details = text('details'); details.append(text('summary', '查看完整检查结果'), text('pre', JSON.stringify(result, null, 2))); container.append(details);
  }
  function showTab(name, refreshPage = true) {
    const changed = currentTab !== name;
    if (changed) configPreviewScope += 1;
    currentTab = name;
    for (const page of document.querySelectorAll('[data-test-page]')) page.hidden = page.dataset.testPage !== name;
    for (const tab of document.querySelectorAll('[data-test-tab]')) {
      if (tab.dataset.testTab === name) { tab.setAttribute('aria-current', 'page'); tab.classList.remove('quiet'); }
      else { tab.removeAttribute('aria-current'); tab.classList.add('quiet'); }
    }
    if (changed) window.rmgMotion?.reveal(document.querySelector(`[data-test-page="${name}"] .panel-heading`), 'content');
    if (refreshPage && name === 'devices') refresh(false, true);
    if (refreshPage && changed && name === 'run') { historyPending = true; refresh(); }
  }
  function invalidatePreview() {
    if (requestInDoubt) return;
    previewGeneration += 1;
    acceptedRunId = null;
    pendingRun = null; $('test-submit').hidden = true; $('test-submit-retry').hidden = true;
    $('test-preview-dismiss').hidden = true;
    $('test-view-accepted').hidden = true;
    $('test-preflight').hidden = !$('test-run-target').value || !$('test-run-name').value;
    $('test-run-preview').replaceChildren();
    message('', false, 'test-draft-message');
  }
  function lockRun(locked) {
    for (const element of [$('test-run-target'), $('test-run-name'), $('test-preflight'), ...runFields.map((field) => field.input)]) element.disabled = locked;
    const entry = $('test-new-run');
    if (entry) entry.textContent = locked ? '查看提交状态' : acceptedRunId && !$('test-view-accepted').hidden ? '查看提交结果' : '新建测试';
  }
  function renderRunDefinition() {
    if (requestInDoubt) return;
    const name = $('test-run-name').value;
    const definition = config.definitions[name];
    const target = $('test-run-target').value;
    const hasChoices = [...$('test-run-name').options].some(option => option.value);
    const description = definition
      ? [definition.description, validations[definition.validation], `最长 ${definition.timeout_seconds || 1800} 秒`].filter(Boolean).join(' · ')
      : target && !hasChoices ? '此设备暂无可运行的测试。' : '';
    $('test-run-description').textContent = description;
    $('test-run-description').hidden = !$('test-run-description').textContent;
    const key = JSON.stringify([target, name, definition?.parameters]);
    if (runDefinitionKey === key) return;
    invalidatePreview();
    runDefinitionKey = key; runFields = [];
    const container = $('test-run-parameters'); container.replaceChildren();
    if (!definition) return;
    const stored = runDrafts.get(key) || new Map();
    for (const [name, schema] of Object.entries(definition.parameters || {})) {
      const label = text('label', name), input = document.createElement(schema.enum ? 'select' : 'input');
      input.name = name; input.setAttribute('aria-label', name);
      if (schema.enum) for (const value of schema.enum) option(input, JSON.stringify(value), String(value));
      else if (schema.type === 'boolean') { input.type = 'checkbox'; label.className = 'check-label'; }
      else { input.type = ['integer', 'number'].includes(schema.type) ? 'number' : 'text'; input.required = true; if (schema.type === 'number') input.step = 'any'; if (schema.minimum !== undefined) input.min = schema.minimum; if (schema.maximum !== undefined) input.max = schema.maximum; if (schema.pattern) input.pattern = schema.pattern; input.maxLength = 1024; }
      if (schema.default !== undefined) { if (schema.type === 'boolean' && !schema.enum) input.checked = schema.default; else input.value = schema.enum ? JSON.stringify(schema.default) : schema.default; }
      if (stored.has(name)) {
        if (input.type === 'checkbox') input.checked = stored.get(name);
        else input.value = stored.get(name);
      }
      const edit = () => {
        stored.set(name, input.type === 'checkbox' ? input.checked : input.value);
        runDrafts.set(key, stored);
        invalidatePreview();
      };
      input.addEventListener('input', edit); input.addEventListener('change', edit);
      label.append(input); if (schema.description) label.append(text('small', schema.description)); container.append(label); runFields.push({name, schema, input});
    }
  }
  function renderRunChoices(onTargetChange = false) {
    if (requestInDoubt) return;
    if (onTargetChange) invalidatePreview();
    const choose = (id, names, autoSelect) => {
      const control = $(id), before = control.value;
      fill(control, names.map(value => ({value, label: value})));
      if (autoSelect && names.length === 1) control.value = names[0];
      else if (!names.includes(before)) control.value = '';
      window.rmgWorkViews?.sync(id);
      return control.value;
    };
    const beforeTarget = $('test-run-target').value;
    const target = choose('test-run-target', Object.keys(config.devices).filter(name => config.devices[name].enabled), !beforeTarget);
    const names = target ? Object.keys(config.definitions).filter(name => config.definitions[name].enabled && config.definitions[name].allowed_targets?.includes(target)) : [];
    const beforeTest = $('test-run-name').value;
    choose('test-run-name', names, onTargetChange || (!beforeTarget || target === beforeTarget && !beforeTest));
    $('test-run-project').hidden = !target;
    renderRunDefinition();
  }
  function readRunParameters() {
    const values = {};
    for (const {name, schema, input} of runFields) {
      if (input.reportValidity && !input.reportValidity()) throw Error('请检查参数“' + name + '”。');
      if (['integer', 'number'].includes(schema.type) && !schema.enum && (input.value.trim() === '' || !Number.isFinite(Number(input.value)) || schema.type === 'integer' && !Number.isInteger(Number(input.value)))) { input.focus(); throw Error('参数“' + name + '”需要有效的' + (schema.type === 'integer' ? '整数。' : '数字。')); }
      values[name] = schema.enum ? JSON.parse(input.value) : schema.type === 'boolean' ? input.checked : ['integer', 'number'].includes(schema.type) ? Number(input.value) : input.value;
    }
    return values;
  }
  function renderCatalog() {
    const root = $('test-definitions'); root.replaceChildren();
    for (const [name, definition] of Object.entries(config.definitions)) {
      const card = text('article', null, 'target-card testing-definition');
      const top = text('div', null, 'row-top'); top.append(text('h3', name), badge(definition.validation === 'unverified' ? 'unknown' : '', validations[definition.validation]));
      card.append(top, text('p', definition.description, 'small'), text('p', '适用设备 · ' + (definition.allowed_targets || []).join('、'), 'small'), text('p', `${definition.enabled ? '已启用' : '已停用'} · ${definition.mode === 'async' ? '异步测试' : '同步测试'} · ${definition.timeout_seconds || 1800} 秒`, 'small'));
      const actions = text('div', null, 'actions');
      actions.append(button('编辑测试', () => editDefinition(name)), button('验证规则', () => { $('test-replay-name').value = name; setReplayDefinition(null); $('test-replay-panel').scrollIntoView({block: 'start'}); }), button('移除定义', async () => { const next = clone(config); delete next.definitions[name]; await previewConfig(next, `移除测试 ${name}`, revision); }, 'danger'));
      card.append(actions); root.append(card);
    }
    if (!Object.keys(config.definitions).length) root.append(text('p', '暂无测试项目', 'empty'));
    fill($('test-replay-name'), Object.keys(config.definitions).map((name) => ({value: name, label: name})));
  }
  function renderDevices(updateForms = false) {
    const root = $('test-devices'); root.replaceChildren();
    for (const [target, device] of Object.entries(config.devices)) {
      const state = (catalog.devices || []).find((item) => item.target === target) || {};
      const card = text('article', null, 'target-card');
      card.append(text('h3', target), text('p', `前台模板 · ${device.profile} · ${device.enabled ? '启用' : '停用'}`, 'small'), text('p', '资源 · ' + (device.resources || []).join('、'), 'small'));
      const paused = Boolean(state.control?.paused || state.paused || state.state === 'paused');
      if (paused) card.append(badge('needs_attention', '队列已暂停'));
      if (state.control?.reason || state.reason || state.blocked_by) card.append(text('p', reasonLabel(state.control?.reason || state.reason) || '占用任务 · ' + state.blocked_by, 'advice'));
      const actions = text('div', null, 'actions');
      actions.append(button('编辑配置', () => editDevice(target)), button(paused ? '恢复队列' : '暂停队列', async () => { if (paused && !await confirmAction('恢复 ' + target + ' 的队列？未结束的测试仍会继续占用设备。')) return; await api(paused ? 'resume' : 'pause', 'POST', {target}); await refresh(); }), button('移除配置', async () => { const next = clone(config); delete next.devices[target]; await previewConfig(next, `移除测试设备 ${target}`, revision); }, 'danger'));
      card.append(actions); root.append(card);
    }
    if (!Object.keys(config.devices).length) root.append(text('p', '尚未配置测试设备', 'empty'));
    if (!updateForms) return;
    if (!dirtyForms.has('test-device-form')) {
      deviceBase = {config: clone(config), revision};
    }
    if (!dirtyForms.has('test-settings-form')) {
      $('test-setting-queue').value = config.settings.max_queue ?? 100;
      $('test-setting-archive').value = (config.settings.archive_max_bytes ?? 268435456) / 1048576;
      $('test-setting-free').value = (config.settings.min_free_bytes ?? 16777216) / 1048576;
      settingsBase = {config: clone(config), revision};
    }
  }
  async function editDevice(target, relevant = () => true) {
    if (!await discardForm('test-device-form', relevant)) {
      if (relevant()) $('test-device-target').value = editingTarget;
      return;
    }
    editingTarget = target; deviceBase = {config: clone(config), revision};
    $('test-device-target').value = target;
    const device = config.devices[target];
    if (device) { $('test-device-profile').value = device.profile; $('test-device-resources').value = (device.resources || []).join(', '); $('test-device-enabled').checked = device.enabled; }
    else { $('test-device-resources').value = target ? 'ctp-' + target : ''; $('test-device-enabled').checked = true; }
    $('test-device-form').scrollIntoView({block: 'start'});
    $('test-device-profile').focus();
  }
  function renderRuns() {
    const root = $('test-runs');
    const query = ($('test-run-search')?.value || '').trim().toLowerCase(), filter = $('test-run-state')?.value || 'all';
    const active = runView === 'record' ? selected : null;
    const signature = JSON.stringify([runs, active, query, filter, nextCursor, historyStack.length, loadedHistory]); if (signature === renderedRuns) return; renderedRuns = signature;
    const focused = root.contains?.(document.activeElement) ? document.activeElement?.dataset?.runId : null;
    const scroll = root.scrollTop || 0;
    root.replaceChildren();
    const visible = loadedHistory === historyQuery() ? runs : runs.filter((run) => (filter === 'all' || filter === 'active' && ['queued', 'running'].includes(run.state) || filter === 'attention' && (run.state === 'needs_attention' || run.verdict === 'unknown') || filter === 'completed' && ['completed', 'cancelled', 'rejected'].includes(run.state)) && [run.id, run.target, run.test, run.test_name, run.definition_name].some((value) => String(value || '').toLowerCase().includes(query)));
    if ($('test-history-next')) $('test-history-next').hidden = nextCursor == null;
    if ($('test-history-prev')) $('test-history-prev').hidden = !historyStack.length;
    if ($('test-run-count')) $('test-run-count').textContent = '第 ' + (historyStack.length + 1) + ' 页 · ' + `${visible.length} / ${runs.length} 条`;
    const note = $('test-selection-note');
    if (note) note.hidden = !active || visible.some(run => run.id === active);
    for (const run of visible) {
      const item = text('button', '', 'test-run-row' + (run.id === active ? ' selected' : ''));
      item.type = 'button';
      item.dataset ||= {}; item.dataset.runId = run.id; item.dataset.workFocusKey = run.id;
      item.addEventListener('click', () => selectRun(run.id, item));
      item.setAttribute('aria-pressed', String(run.id === active));
      const top = text('div', null, 'row-top'); top.append(text('strong', run.test || run.test_name || run.definition_name || run.id), badge(run.verdict, verdicts[run.verdict]));
      item.append(top, text('span', `${run.target} · ${stateLabel(run.state)}`, 'small'), text('span', stamp(run.created_at), 'small')); root.append(item); if (focused === run.id) item.focus({preventScroll: true});
    }
    if (!visible.length) root.append(text('p', runs.length ? '没有匹配的记录。清除搜索或切换状态试试。' : '还没有测试记录。', 'empty'));
    root.scrollTop = scroll;
  }
  function resetRunControls() {
    for (const control of displayedRun?.busyControls || []) {
      control.disabled = false; control.removeAttribute('aria-busy');
    }
    resolvingRun = null;
    $('test-resolve-form').hidden = true;
    $('test-resolve-note').value = '';
    $('test-resolve-confirm').checked = false;
    pendingCleanup = null;
    $('test-cleanup-preview').hidden = true;
  }
  function hideDetail() {
    resetRunControls();
    displayedRun = null;
    $('test-run-detail').hidden = true;
    message('', false, 'test-run-message');
  }
  function isDisplayed(view) {
    return Boolean(view && view === displayedRun && dashboard.hasToken());
  }
  async function runAction(control, callback) {
    const view = displayedRun;
    if (!isDisplayed(view) || control?.hidden || control?.disabled) return;
    if (control) view.busyControls.add(control);
    try { await busy(control, () => callback(view), () => isDisplayed(view), 'test-run-message'); }
    finally { view.busyControls.delete(control); }
  }
  function renderDetail(record) {
    // A poll with the same action state preserves an in-progress confirmation.
    // Leaving the selection or changing its state invalidates every captured view.
    if (!displayedRun || displayedRun.record.state !== record.state ||
        Boolean(displayedRun.record.archive_cleaned) !== Boolean(record.archive_cleaned)) {
      resetRunControls();
      displayedRun = {path: 'runs/' + encodeURIComponent(record.id), record, busyControls: new Set()};
    } else { displayedRun.record = record; }
    const detail = $('test-run-detail');
    detail.hidden = false;
    if ($('test-run-message').textContent.startsWith('无法更新测试记录。')) message('', false, 'test-run-message');
    if (record.id === acceptedRunId) showResult($('test-run-preview'), record, '已提交');
    $('test-detail-title').textContent = record.test || record.test_name || record.definition_name || '测试详情';
    $('test-detail-subtitle').textContent = record.target + ' · ' + record.id;
    const verdict = $('test-detail-verdict');
    const result = verdicts[record.verdict] || record.verdict || '尚未判定';
    if (result !== verdict.textContent) {
      verdict.textContent = result;
      verdict.className = 'badge ' + (record.verdict === 'pass' ? 'good' : record.verdict === 'fail' ? 'bad' : record.verdict === 'unknown' ? 'warn' : '');
      window.rmgMotion?.reveal(verdict, 'status');
    }
    const seconds = record.started_at ? Math.max(0, Math.floor((record.finished_at || Date.now() / 1000) - record.started_at)) : null;
    facts($('test-detail-facts'), [['状态', stateLabel(record.state)], ['连接', record.connection_state === 'connected' ? '已连接' : '未连接'], ['开始时间', stamp(record.started_at)], ['耗时', seconds === null ? '尚未开始' : seconds + ' 秒'], ['最近输出', stamp(record.last_output_at)], ['结束时间', stamp(record.finished_at)], ['日志', record.archive_cleaned ? '已清理' : record.log_incomplete || record.archive?.incomplete ? '不完整，请核对设备' : '已保存收到的输出']]);
    const reason = record.state === 'needs_attention' ? (reasonLabel(record.reason) || '结果尚未确认') + '。点击“核实结果”查询原测试，不要重新提交。设备占用会保留到结果确认。' : record.blocked_by?.length ? '等待前序测试结束：' + record.blocked_by.join('、') : reasonLabel(record.reason || record.blocked_reason);
    $('test-detail-advice').textContent = typeof reason === 'string' ? reason : JSON.stringify(reason); $('test-detail-advice').hidden = !reason;
    $('test-reconcile').hidden = !['running', 'needs_attention'].includes(record.state);
    $('test-reconcile').textContent = '核实结果';
    $('test-cancel').hidden = !['queued', 'running', 'needs_attention'].includes(record.state);
    $('test-cancel').textContent = record.state === 'queued' ? '取消排队' : '请求设备取消';
    $('test-resolve').hidden = record.state !== 'needs_attention';
    $('test-terminal').hidden = !record.session_id;
    $('test-cleanup').hidden = Boolean(record.archive_cleaned || record.resource_held || !['completed', 'cancelled', 'rejected'].includes(record.state));
    $('test-export').hidden = Boolean(record.archive_cleaned);
    $('test-export').disabled = Boolean(record.archive_cleaned) || displayedRun.busyControls.has($('test-export'));
    $('test-export-raw').closest?.('label')?.toggleAttribute('hidden', Boolean(record.archive_cleaned));
    $('test-load-log').hidden = Boolean(record.archive_cleaned);
    $('test-follow-log').closest?.('label')?.toggleAttribute('hidden', Boolean(record.archive_cleaned));
    if (record.archive_cleaned) { displayLog().reset('[归档已按明确操作清理。任务结果、请求编号和审计仍保留。]'); $('test-log-note').textContent = '归档已清理，不能再读取完整日志。'; }
    const values = record.evidence || record.result?.evidence || [];
    $('test-events').textContent = JSON.stringify(record, null, 2);
    const evidenceSignature = JSON.stringify([record.id, record.archive_cleaned, values]);
    if (evidenceSignature === displayedRun.evidenceSignature) return;
    displayedRun.evidenceSignature = evidenceSignature;
    const evidence = $('test-evidence');
    const opened = new Set(), disclosures = evidence.querySelectorAll?.('details') || [];
    let focused = null;
    for (const detail of disclosures) {
      if (detail.open) opened.add(detail.dataset.key);
      if (detail.contains(document.activeElement)) focused = detail.dataset.key;
    }
    evidence.replaceChildren();
    for (const value of Array.isArray(values) ? values : [values]) {
      if (typeof value === 'string') { evidence.append(text('pre', value)); continue; }
      const card = text('div', null, 'testing-evidence-card');
      card.append(text('strong', ({started: '确认测试开始', pass: '最终通过证据', fail: '最终失败证据', cancelled: '取消确认'}[value.event] || '结果证据')));
      const excerpt = text('pre', record.archive_cleaned ? '原始归档已清理；下方仍保留证据位置与摘要。' : '正在读取对应的日志片段…'); card.append(excerpt);
      const details = text('details'); details.dataset ||= {}; details.dataset.key = JSON.stringify(value);
      details.open = opened.has(details.dataset.key);
      details.append(text('summary', '证据位置与校验摘要'), text('pre', JSON.stringify(value, null, 2))); card.append(details); evidence.append(card);
      if (focused === details.dataset.key) details.querySelector('summary').focus({preventScroll: true});
      if (!record.archive_cleaned && value.stream === 'normalized' && Number.isInteger(value.start) && value.end > value.start) {
        const key = record.id + ':' + value.start + ':' + value.end + ':' + value.sha256;
        if (evidenceCache.has(key)) excerpt.textContent = evidenceCache.get(key);
        else {
          api(`runs/${encodeURIComponent(record.id)}/logs?offset=${value.start}&limit=${Math.min(16384, value.end - value.start)}`).then((page) => {
            const content = page.gap ? '[证据区间有缺口，无法完整显示。]' : page.data || '[该区间未返回可读文本。]';
            evidenceCache.set(key, content); if (evidenceCache.size > 200) evidenceCache.delete(evidenceCache.keys().next().value);
            excerpt.textContent = content;
          }).catch((error) => { excerpt.textContent = '无法读取对应片段：' + errorMessage(error); });
        }
      } else if (!record.archive_cleaned) excerpt.textContent = '请查看证据位置和完整日志核对。';
    }
    if (!values.length) evidence.append(text('p', '还没有本次测试的完成证据。', 'small'));
  }
  function renderReport(value) {
    const report = value.report || value, root = $('test-metrics');
    if (report.events) $('test-events').textContent = JSON.stringify({events: report.events, run: report.run}, null, 2);
    const signature = JSON.stringify([report.metrics, report.comparison]);
    if (displayedRun.reportSignature === signature) return;
    displayedRun.reportSignature = signature;
    root.replaceChildren();
    const data = text('dl', null, 'facts');
    facts(data, Object.entries(report.metrics || {}).map(([name, value]) => [name, typeof value === 'object' && value !== null ? value.value ?? JSON.stringify(value) : value])); root.append(data);
    if (!Object.keys(report.metrics || {}).length) root.append(text('p', '暂无指标', 'small'));
    for (const old of report.comparison || []) {
      const row = text('div', null, 'testing-comparison-row'); row.append(badge(old.verdict, verdicts[old.verdict]), text('span', stamp(old.created_at), 'small'), button('查看历史结果', () => selectRun(old.id))); root.append(row);
    }
  }
  function displayLog() { if (!logView) logView = globalThis.RmgTerminalText.createView($('test-log-output')); return logView; }
  function showRunView(view, opener = null) {
    runView = view;
    $('test-run-work')?.setAttribute('data-run-view', view);
    window.rmgWorkViews?.showScreen('test-workspace', 'detail', opener);
  }
  async function selectRun(id, opener = null) {
    runInteraction++;
    const focused = document.activeElement, loading = $('test-detail-message');
    const opening = runView !== 'record' || selected !== id;
    showRunView('record', opener);
    if (selected !== id) {
      selected = id; generation++; offset = 0;
      hideDetail(); displayLog().reset(); $('test-log-note').textContent = '';
    }
    if (loading) loading.textContent = '正在读取测试记录…';
    $('test-detail-retry').hidden = true;
    renderRuns();
    await loadDetail(id, true);
    const active = document.activeElement;
    if (opening && displayedRun?.record.id === id && runView === 'record' && currentTab === 'run' && pageVisible() &&
        (active === focused || active === document.body || active?.dataset?.runId === id)) {
      window.rmgMotion?.reveal($('test-detail-title'), 'content');
      $('test-detail-title').focus({preventScroll: true});
      $('test-detail-title').scrollIntoView({block: 'nearest'});
    }
  }
  async function loadDetail(id, withLogs) {
    const serial = ++detailRequest, path = 'runs/' + encodeURIComponent(id);
    const current = () => serial === detailRequest && selected === id && dashboard.hasToken();
    try {
      const [record, report] = await Promise.all([api(path), api(path + '/report')]);
      if (!current()) return;
      if (record.id !== id || (report.id && report.id !== id)) {
        hideDetail();
        throw Error('收到的测试记录与选择不一致，请重新读取。');
      }
      renderDetail(record); renderReport(report);
    } catch (error) {
      if (!current()) return;
      if (displayedRun?.record.id === id) message('无法更新测试记录。仍显示上次结果。 ' + errorMessage(error), true, 'test-run-message');
      else {
        hideDetail();
        $('test-detail-message').textContent = '暂时无法读取记录。 ' + errorMessage(error);
        $('test-detail-retry').hidden = false;
      }
      return false;
    }
    if (withLogs) {
      try { await loadLogs(); }
      catch (error) { if (current()) $('test-log-note').textContent = '无法读取测试日志。 ' + errorMessage(error); }
    }
    return true;
  }
  async function loadLogs() {
    if (!isDisplayed(displayedRun) || logGeneration === generation || displayedRun.record.archive_cleaned) return;
    const id = selected, current = generation;
    const relevant = () => generation === current && isDisplayed(displayedRun) && !displayedRun.record.archive_cleaned;
    logGeneration = current;
    try {
      const value = await api(`runs/${encodeURIComponent(id)}/logs?offset=${offset}&limit=65536`);
      if (!relevant()) return;
      if (value.gap) displayLog().breakStream('[日志存在缺口，请检查归档完整性。]');
      displayLog().write(value.data || ''); offset = value.next_offset ?? offset;
      $('test-load-log').textContent = value.eof ? '检查新输出' : '读取下一页';
      $('test-log-note').textContent = value.log_incomplete ? '日志不完整，请结合设备状态核实结果。' : value.eof ? '已显示当前收到的输出。' : '还有较早输出可读取。';
      $('test-log-note').title = '读取位置：' + offset + ' 字节。网页保留最近 600000 个字符；完整记录请下载报告或证据包。';
      if ($('test-follow-log').checked) $('test-log-output').scrollTop = $('test-log-output').scrollHeight;
    } catch (error) {
      if (relevant()) throw error;
    } finally {
      if (logGeneration === current) logGeneration = null;
    }
  }
  async function refresh(reloadConfig = false, reloadReferences = false) {
    if (reloadConfig) configPending = true;
    if (reloadReferences) referencesPending = true;
    if (refreshBusy || !dashboard.hasToken()) return;
    refreshBusy = true;
    const epoch = configEpoch, loadReferences = referencesPending, loadConfig = !loaded || configPending, path = historyQuery();
    referencesPending = configPending = historyPending = false;
    try {
      if (loadConfig) {
        const values = await Promise.all([api('config'), dashboard.api('admin')]);
        if (epoch !== configEpoch || !dashboard.hasToken()) return;
        revision = values[0].revision; config = {...config, ...values[0].config}; config.devices ||= {}; config.definitions ||= {}; config.settings ||= {};
        admin = values[1]; loaded = true; renderRunChoices(); renderCatalog();
        if (pendingRun && !requestInDoubt && pendingRun.expected_revision !== revision) {
          invalidatePreview();
          message('测试配置已更新，请重新检查本次参数。', false, 'test-draft-message');
        }
      }
      else if (loadReferences) admin = await dashboard.api('admin');
      // Updating available connections must not reload drafts or run parameters.
      if (loadConfig || loadReferences) renderDeviceReferences();
      const values = await Promise.all([currentTab === 'run' ? api(path) : null, api('catalog')]);
      if (path !== historyQuery() || !dashboard.hasToken()) return;
      catalog = values[1];
      if (currentTab === 'run' && values[0]) {
        runs = values[0].runs || []; loadedHistory = path; nextCursor = values[0].next_cursor ?? null;
        message('', false, 'test-list-message');
        $('test-list-retry').hidden = true;
        renderRuns();
      }
      renderDevices(loadConfig);
      applyPendingTestTarget();
      if (currentTab === 'run' && runView === 'record' && selected) await loadDetail(selected, $('test-follow-log').checked);
    } catch (error) {
      if (currentTab === 'run' && path === historyQuery()) {
        message((loadedHistory ? '无法更新测试记录，仍显示上次结果。 ' : '无法读取测试记录。 ') + errorMessage(error), true, 'test-list-message');
        $('test-list-retry').hidden = false;
      } else if (currentTab !== 'run') message(errorMessage(error), true);
    }
    finally { refreshBusy = false; if ((referencesPending || configPending || historyPending) && dashboard.hasToken()) queueMicrotask(() => refresh()); }
  }
  async function previewConfig(next, title, expectedRevision, formId = null) {
    const current = ++configGeneration, scope = configPreviewScope, form = formGenerations.get(formId);
    const ownsPreview = () => current === configGeneration && scope === configPreviewScope && form === formGenerations.get(formId) &&
      dashboard.hasToken() && pageVisible();
    let value;
    try { value = await api('config', 'POST', {config: next, expected_revision: expectedRevision, dry_run: true}); }
    catch (error) { if (ownsPreview()) throw error; return; }
    if (!ownsPreview()) return;
    pendingForm = formId;
    pendingChange = {config: clone(next), expected_revision: expectedRevision};
    $('test-change-title').textContent = title;
    $('test-change-summary').replaceChildren(text('p', `测试设备 ${Object.keys(next.devices || {}).length} 台 · 测试定义 ${Object.keys(next.definitions || {}).length} 项`));
    $('test-change-detail').textContent = JSON.stringify(value, null, 2);
    $('test-change-error').hidden = true; $('test-change-dialog').showModal();
  }
  function parameterRow(name = '', schema = {type: 'integer'}) {
    const root = text('div', null, 'testing-parameter-row'), controls = {};
    function control(key, label, type = 'text', value = '') {
      const wrapper = text('label', label), input = document.createElement(type === 'select' ? 'select' : 'input');
      if (type !== 'select') input.type = type;
      if (type === 'number') input.step = 'any';
      controls[key] = input; wrapper.append(input); root.append(wrapper); input.value = value; return input;
    }
    control('name', '参数名', 'text', name).required = true;
    const type = control('type', '类型', 'select'); for (const value of ['integer', 'number', 'string', 'boolean']) option(type, value, {integer: '整数', number: '数字', string: '文本', boolean: '开关'}[value]); type.value = schema.type;
    control('default', '默认值', 'text', schema.default ?? '');
    control('minimum', '最小值', 'number', schema.minimum ?? ''); control('maximum', '最大值', 'number', schema.maximum ?? '');
    control('enum', '允许值（逗号分隔）', 'text', schema.enum?.join(', ') || '');
    control('pattern', '文本允许内容（正则）', 'text', schema.pattern || '');
    const row = {root, controls, original: clone(schema)};
    root.append(button('移除参数', () => { parameterRows = parameterRows.filter((item) => item !== row); root.remove(); $('test-parameter-note').hidden = !parameterRows.length; markDirty('test-definition-form'); }, 'danger'));
    parameterRows.push(row); $('test-parameter-editor').append(root);
    $('test-parameter-note').hidden = false;
  }
  function metricRow(name = '', rule = {type: 'number'}) {
    const root = text('div', null, 'testing-parameter-row'), controls = {};
    for (const [key, title] of [['name', '指标名称'], ['type', '类型'], ['pattern', '匹配规则（包含 value 捕获组）']]) {
      const label = text('label', title), input = document.createElement(key === 'type' ? 'select' : 'input');
      if (key === 'type') for (const item of ['integer', 'number', 'string']) option(input, item, {integer: '整数', number: '数字', string: '文本'}[item]);
      else { input.type = 'text'; input.required = true; }
      input.value = key === 'name' ? name : rule[key] || ''; label.append(input); root.append(label); controls[key] = input;
    }
    const row = {root, controls}; root.append(button('移除指标', () => { metricRows = metricRows.filter((item) => item !== row); root.remove(); markDirty('test-definition-form'); }, 'danger'));
    metricRows.push(row); $('test-metric-editor').append(root);
  }
  const defFields = {description: 'description', command: 'command', mode: 'mode', start_pattern: 'start', success_pattern: 'pass', failure_pattern: 'fail', query_command: 'query', cancel_command: 'cancel', cancel_pattern: 'cancel-pattern', validation: 'validation', risk: 'risk'};
  async function editDefinition(name = null) {
    if (!await discardForm('test-definition-form')) return;
    editingName = name; definitionOriginal = clone(config.definitions[name] || {}); definitionBase = {config: clone(config), revision}; parameterRows = []; metricRows = [];
    $('test-definition-editor').hidden = false; $('test-definition-editor-title').textContent = name ? '编辑测试 · ' + name : '添加测试';
    $('test-definition-name').value = name || ''; $('test-definition-name').disabled = Boolean(name);
    for (const [key, id] of Object.entries(defFields)) $('test-definition-' + id).value = definitionOriginal[key] ?? ({mode: 'sync', validation: 'unverified', risk: 'low'}[key] || '');
    $('test-definition-enabled').checked = Boolean(definitionOriginal.enabled); $('test-definition-timeout').value = definitionOriginal.timeout_seconds ?? 1800;
    $('test-definition-parser-version').value = definitionOriginal.parser_version || '1';
    $('test-definition-poll-interval').value = definitionOriginal.poll_interval_seconds ?? 5;
    fill($('test-definition-targets'), Object.keys(config.devices).map((target) => ({value: target, label: target})), null);
    for (const item of $('test-definition-targets').options) item.selected = (definitionOriginal.allowed_targets || []).includes(item.value);
    $('test-parameter-editor').replaceChildren(); $('test-parameter-note').hidden = true;
    for (const [key, schema] of Object.entries(definitionOriginal.parameters || {})) parameterRow(key, schema);
    $('test-metric-editor').replaceChildren(); for (const [key, rule] of Object.entries(definitionOriginal.metrics || {})) metricRow(key, rule);
    $('test-definition-editor').scrollIntoView({block: 'start'});
    $(name ? 'test-definition-description' : 'test-definition-name').focus();
  }
  function typed(value, type) {
    if (type === 'boolean') { if (!['true', 'false'].includes(value)) throw Error('开关值请填写 true 或 false。'); return value === 'true'; }
    if (['integer', 'number'].includes(type)) { const number = Number(value); if (!Number.isFinite(number) || (type === 'integer' && !Number.isInteger(number))) throw Error('请输入有效的数字参数。'); return number; }
    return value;
  }
  function readDefinition() {
    const value = clone(definitionOriginal);
    for (const [key, id] of Object.entries(defFields)) { const content = $('test-definition-' + id).value.trim(); if (content) value[key] = content; else delete value[key]; }
    value.enabled = $('test-definition-enabled').checked; value.timeout_seconds = Number($('test-definition-timeout').value);
    value.poll_interval_seconds = Number($('test-definition-poll-interval').value);
    value.allowed_targets = [...$('test-definition-targets').selectedOptions].map((item) => item.value); value.parameters = {};
    for (const {controls, original} of parameterRows) {
      const name = controls.name.value.trim(), type = controls.type.value;
      if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(name) || ['run_id', 'remote_id'].includes(name) || Object.hasOwn(value.parameters, name)) throw Error('参数名必须唯一，使用字母、数字或下划线；run_id 和 remote_id 是保留名称。');
      const schema = {...original, type};
      for (const key of ['minimum', 'maximum', 'enum', 'default', 'pattern']) delete schema[key];
      if (controls.default.value !== '') schema.default = typed(controls.default.value, type);
      for (const key of ['minimum', 'maximum']) if (controls[key].value !== '') schema[key] = Number(controls[key].value);
      if (controls.enum.value.trim()) schema.enum = controls.enum.value.split(',').map((item) => typed(item.trim(), type));
      if (controls.pattern.value.trim()) schema.pattern = controls.pattern.value.trim(); value.parameters[name] = schema;
    }
    value.metrics = {}; value.parser_version = $('test-definition-parser-version').value.trim();
    for (const {controls} of metricRows) { const name = controls.name.value.trim(); if (!name || Object.hasOwn(value.metrics, name)) throw Error('指标名称不能为空或重复。'); value.metrics[name] = {type: controls.type.value, pattern: controls.pattern.value.trim()}; }
    return value;
  }
  function download(name, content, type = 'application/json') {
    const url = URL.createObjectURL(content instanceof Blob ? content : new Blob([content], {type})), link = text('a');
    link.href = url; link.download = name; document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  async function submitRun(lookup = false) {
    if (!pendingRun || submitting || requestInDoubt !== lookup) return;
    submitting = true; const current = previewGeneration, interaction = runInteraction;
    requestInDoubt = true; lockRun(true); $('test-submit').hidden = true; $('test-submit-retry').hidden = true; $('test-submit-dismiss').hidden = true; $('test-preview-dismiss').hidden = true;
    message(lookup ? '正在查询原请求…' : '正在提交测试…', false, 'test-draft-message');
    try {
      const value = lookup
        ? await api('requests?target=' + encodeURIComponent(pendingRun.target) + '&request_id=' + encodeURIComponent(pendingRun.request_id))
        : await api('run', 'POST', pendingRun);
      if (current !== previewGeneration || !dashboard.hasToken()) return;
      if (!value.id) throw Error('没有收到测试编号。');
      requestInDoubt = false; pendingRun = null; acceptedRunId = value.id;
      $('test-view-accepted').hidden = false; lockRun(false);
      runDrafts.delete(runDefinitionKey);
      showResult($('test-run-preview'), value, '已提交');
      message('已提交 · ' + value.id, false, 'test-draft-message');
      if (interaction === runInteraction && currentTab === 'run' && pageVisible() && runView === 'draft') {
        await selectRun(value.id);
        if (displayedRun?.record.id === value.id) {
          $('test-view-accepted').hidden = true;
          $('test-new-run').textContent = '新建测试';
          message('测试已提交，可在本页查看进度与结果。', false, 'test-run-message');
        }
      }
      await refresh();
    } catch (error) {
      if (current !== previewGeneration) return;
      if (pendingRun) { $('test-submit-retry').hidden = false; $('test-submit-dismiss').hidden = false; message('提交结果待确认，请查询本次提交。请求编号 ' + pendingRun.request_id + '。 ' + errorMessage(error), true, 'test-draft-message'); }
      else message('测试已经提交，但详情暂时无法读取。刷新后按运行编号查看。', true);
    } finally { submitting = false; }
  }

  function openDraft(opener) {
    runInteraction++;
    if (acceptedRunId && $('test-view-accepted').hidden) invalidatePreview();
    showRunView('draft', opener);
    renderRuns();
    $('test-launch-title').focus({preventScroll: true});
    $('test-launch-title').scrollIntoView({block: 'nearest'});
  }

  function applyPendingTestTarget() {
    const context = pendingTestTarget;
    if (!context || !loaded || !pageVisible() || context.tab !== currentTab) return;
    pendingTestTarget = null;
    if (context.tab === 'devices') {
      if (admin.targets.some(item => item.name === context.target)) {
        const relevant = () => pageVisible() && currentTab === 'devices' && window.rmgNavigation?.testing === context;
        void editDevice(context.target, relevant);
      }
      return;
    }
    if (!config.devices[context.target]?.enabled) return;
    if (requestInDoubt || submitting) {
      message('请先查询正在提交或结果待核实的测试。', false, 'test-draft-message');
      return;
    }
    const target = $('test-run-target');
    if (target.value !== context.target) {
      target.value = context.target;
      renderRunChoices(true);
    }
    openDraft(null);
  }

  function openTestContext(context) {
    const tab = context?.tab || currentTab;
    pendingTestTarget = !context?.id && context?.target ? context : null;
    showTab(tab, false);
    if (tab === 'run' && context?.id && dashboard.hasToken()) {
      void selectRun(context.id).catch(error => { if (pageVisible()) message(errorMessage(error), true); });
    }
    refresh(false, true);
  }

  for (const tab of document.querySelectorAll('[data-test-tab]')) tab.addEventListener('click', () => {
    if (window.rmgNavigation) document.dispatchEvent(new CustomEvent('rmg:open-testing', {detail: {tab: tab.dataset.testTab}}));
    else showTab(tab.dataset.testTab);
  });
  document.addEventListener('rmg:navigate', (event) => { if (event.detail === 'testing') refresh(); });
  document.addEventListener('rmg:view-changed', (event) => {
    if ((event.detail?.view || event.detail) === 'testing') openTestContext(event.detail?.testing);
    else { pendingTestTarget = null; configPreviewScope += 1; }
  });
  document.addEventListener('rmg:select-test', async (event) => {
    if (!event.detail?.id || !dashboard.hasToken()) return;
    if (window.rmgNavigation) {
      if (window.rmgNavigation.testing?.id !== event.detail.id) {
        document.dispatchEvent(new CustomEvent('rmg:open-testing', {detail: {tab: 'run', id: event.detail.id}}));
      }
      return;
    }
    try {
      showTab('run');
      await selectRun(event.detail.id);
    } catch (error) { message(errorMessage(error), true); }
  });
  const hasDrafts = () => Boolean(dirtyForms.size || runDrafts.size || requestInDoubt);
  document.addEventListener('rmg:check-console-lock', (event) => { event.detail.dirty ||= hasDrafts(); });
  window.addEventListener?.('beforeunload', (event) => {
    if (!dashboard.isLocking?.() && hasDrafts()) { event.preventDefault(); event.returnValue = ''; }
  });
  function searchHistory() {
    historyStack = []; historyCursor = nextCursor = null; historyPending = true;
    if (loadedHistory && loadedHistory !== historyQuery()) message('正在搜索，暂时显示上一组结果', false, 'test-list-message');
    $('test-list-retry').hidden = true;
    return refresh();
  }
  $('test-run-search')?.addEventListener('input', searchHistory); $('test-run-state')?.addEventListener('change', searchHistory);
  $('test-history-next')?.addEventListener('click', () => {
    if (nextCursor == null) return;
    historyStack.push(historyCursor); historyCursor = nextCursor; nextCursor = null; historyPending = true; return refresh();
  });
  $('test-history-prev')?.addEventListener('click', () => {
    if (!historyStack.length) return;
    historyCursor = historyStack.pop(); nextCursor = null; historyPending = true; return refresh();
  });
  $('testing-refresh')?.addEventListener('click', () => busy($('testing-refresh'), () => refresh(true)));
  $('test-list-retry')?.addEventListener('click', () => busy($('test-list-retry'), () => refresh(!loaded)));
  $('test-detail-retry')?.addEventListener('click', () => { if (selected) return selectRun(selected); });
  $('test-workspace')?.addEventListener('rmg:work-screen', event => { if (event.detail === 'list') runInteraction++; });
  $('test-new-run')?.addEventListener('click', (event) => openDraft(event.currentTarget));
  $('test-run-target').addEventListener('change', () => renderRunChoices(true)); $('test-run-name').addEventListener('change', renderRunDefinition);
  $('test-run-form').addEventListener('submit', (event) => { event.preventDefault(); busy($('test-preflight'), async () => {
    if (requestInDoubt || submitting || pendingRun) return;
    if (!$('test-run-target').value || !$('test-run-name').value) throw Error('请选择设备和测试项目。');
    const current = ++previewGeneration;
    const focused = document.activeElement;
    const intent = {target: $('test-run-target').value, test: $('test-run-name').value, parameters: readRunParameters()};
    message('正在检查本次参数…', false, 'test-draft-message');
    let value;
    try { value = await api('preflight', 'POST', intent); }
    catch (error) {
      if (current === previewGeneration && dashboard.hasToken()) throw error;
      return;
    }
    if (current !== previewGeneration || !dashboard.hasToken()) return;
    const allowed = value.ready === true && value.allowed !== false && value.valid !== false && !value.blockers?.length;
    pendingRun = allowed ? {...intent, request_id: identifier(), expected_revision: value.revision} : null;
    message('', false, 'test-draft-message');
    showResult($('test-run-preview'), value, allowed ? '参数检查通过' : '暂时不能运行');
    const detail = text('dl', null, 'facts'); facts(detail, [['设备', intent.target], ['测试', intent.test], ['参数', JSON.stringify(intent.parameters)]]); $('test-run-preview').prepend(detail);
    window.rmgMotion?.reveal($('test-run-preview').firstElementChild, 'content');
    $('test-submit').hidden = !allowed; $('test-preview-dismiss').hidden = !allowed; $('test-preflight').hidden = allowed;
    if (allowed && pageVisible() && runView === 'draft' && (document.activeElement === focused || document.activeElement === document.body)) $('test-submit').focus();
  }, () => dashboard.hasToken(), 'test-draft-message'); });
  $('test-preview-dismiss').addEventListener('click', () => { invalidatePreview(); $('test-preflight').focus(); });
  $('test-view-accepted').addEventListener('click', async () => {
    const id = acceptedRunId;
    if (!id) return;
    await selectRun(id);
    if (displayedRun?.record.id === id) { $('test-view-accepted').hidden = true; $('test-new-run').textContent = '新建测试'; }
  });
  $('test-submit').addEventListener('click', () => busy($('test-submit'), submitRun));
  $('test-submit-retry').addEventListener('click', () => busy($('test-submit-retry'), () => submitRun(true)));
  $('test-submit-dismiss').addEventListener('click', async () => { const request = pendingRun; if (!request || submitting || !await confirmAction('结束查询不会取消已提交的测试。请先按请求编号核对记录，避免重复执行。继续？')) return; if (pendingRun !== request || submitting || !dashboard.hasToken()) return; requestInDoubt = false; lockRun(false); invalidatePreview(); $('test-submit-dismiss').hidden = true; });
  $('test-load-log').addEventListener('click', () => runAction($('test-load-log'), loadLogs));
  $('test-cancel').addEventListener('click', () => runAction($('test-cancel'), async view => {
    const {id, state} = view.record;
    if (!await confirmAction(state === 'queued' ? '取消这个尚未开始的排队测试？' : '向设备请求取消？只有设备确认结束后才能解除占用。') || !isDisplayed(view)) return;
    if (!cancelRequests.has(id)) cancelRequests.set(id, identifier());
    message('正在请求取消…', false, 'test-run-message');
    await api(view.path + '/cancel', 'POST', {request_id: cancelRequests.get(id), expected_state: state});
    if (isDisplayed(view)) { message('已提交取消请求，结束状态以本次记录为准。', false, 'test-run-message'); await refresh(); }
  }));
  $('test-reconcile').addEventListener('click', () => runAction($('test-reconcile'), async view => {
    message('正在核实本次测试…', false, 'test-run-message');
    await api(view.path + '/reconcile', 'POST', {expected_state: view.record.state});
    if (isDisplayed(view)) { message('已收到核实回执，正在更新记录。', false, 'test-run-message'); await refresh(); }
  }));
  $('test-terminal').addEventListener('click', () => {
    if (isDisplayed(displayedRun) && displayedRun.record.session_id) document.dispatchEvent(new CustomEvent('rmg:select-session', {detail: {id: displayedRun.record.session_id}}));
  });
  $('test-resolve').addEventListener('click', () => {
    if (!isDisplayed(displayedRun) || displayedRun.record.state !== 'needs_attention') return;
    resolvingRun = displayedRun;
    $('test-resolve-form').hidden = false; $('test-resolve-confirm').checked = false; $('test-resolve-note').value = '';
  });
  $('test-resolve-dismiss').addEventListener('click', () => { resolvingRun = null; $('test-resolve-form').hidden = true; });
  $('test-resolve-form').addEventListener('submit', event => {
    event.preventDefault();
    const view = resolvingRun;
    if (!isDisplayed(view) || !$('test-resolve-confirm').checked) return;
    return runAction(event.submitter, async () => {
      await api(view.path + '/resolve', 'POST', {note: $('test-resolve-note').value.trim(), confirm: true, expected_state: view.record.state});
      if (!isDisplayed(view)) return;
      resolvingRun = null; $('test-resolve-form').hidden = true;
      message('已解除占用。队列已暂停时，请到“设备与规则”恢复。', false, 'test-run-message');
      await refresh();
    });
  });
  for (const format of ['json', 'junit']) {
    const control = $('test-report-' + format);
    control.addEventListener('click', () => runAction(control, async view => {
      const report = await api(view.path + '/report?format=' + format);
      if (!isDisplayed(view)) return;
      const value = format === 'junit' ? (typeof report === 'string' ? report : report.content || report.xml || JSON.stringify(report)) : JSON.stringify(report, null, 2);
      download(view.record.id + (format === 'junit' ? '.xml' : '.json'), value, format === 'junit' ? 'application/xml' : 'application/json');
    }));
  }
  $('test-export').addEventListener('click', () => runAction($('test-export'), async view => {
    if (view.record.archive_cleaned) return;
    const includeRaw = $('test-export-raw').checked;
    if (includeRaw && !await confirmAction('原始流可能包含设备敏感数据，且不保证识别所有未知秘密。确认将受限原始流一起导出到本机？')) return;
    if (!isDisplayed(view) || view.record.archive_cleaned) return;
    const blob = await dashboard.download('testing/' + view.path + '/export', {include_raw: includeRaw, confirm_raw: includeRaw});
    if (isDisplayed(view)) download(view.record.id + '-evidence.zip', blob, 'application/zip');
  }));
  $('test-cleanup').addEventListener('click', () => runAction($('test-cleanup'), async view => {
    const value = await api(view.path + '/cleanup', 'POST', {dry_run: true, expected_state: view.record.state});
    if (!isDisplayed(view) || view.record.archive_cleaned) return;
    pendingCleanup = {view, plan: value.expected_plan || value.plan};
    $('test-cleanup-summary').textContent = `将清理本任务的 ${value.files?.length || 0} 个归档文件，共 ${value.bytes || 0} 字节。`;
    $('test-cleanup-preview').hidden = false;
    $('test-cleanup-dismiss').focus({preventScroll: true});
    window.rmgMotion?.reveal($('test-cleanup-preview'), 'content');
  }));
  $('test-cleanup-dismiss').addEventListener('click', () => { pendingCleanup = null; $('test-cleanup-preview').hidden = true; $('test-cleanup').focus({preventScroll: true}); });
  $('test-cleanup-apply').addEventListener('click', () => runAction($('test-cleanup-apply'), async view => {
    if (pendingCleanup?.view !== view || view.record.archive_cleaned) return;
    await api(view.path + '/cleanup', 'POST', {dry_run: false, expected_plan: pendingCleanup.plan, expected_state: view.record.state});
    if (!isDisplayed(view)) return;
    pendingCleanup = null; $('test-cleanup-preview').hidden = true;
    message('本机归档已清理，测试结论和审计记录已保留。', false, 'test-run-message');
    await refresh();
  }));
  $('test-add-definition').addEventListener('click', () => editDefinition()); $('test-close-definition').addEventListener('click', async () => { if (await discardForm('test-definition-form')) $('test-definition-editor').hidden = true; });
  $('test-add-parameter').addEventListener('click', () => { parameterRow(); markDirty('test-definition-form'); });
  $('test-add-metric').addEventListener('click', () => { metricRow(); markDirty('test-definition-form'); });
  $('test-definition-form').addEventListener('submit', (event) => { event.preventDefault(); busy(event.submitter, async () => { const next = clone(definitionBase.config), name = editingName || $('test-definition-name').value.trim(); next.definitions[name] = readDefinition(); await previewConfig(next, '保存测试 · ' + name, definitionBase.revision, 'test-definition-form'); }); });
  $('test-device-target').addEventListener('change', () => editDevice($('test-device-target').value));
  $('test-device-form').addEventListener('submit', (event) => { event.preventDefault(); busy(event.submitter, async () => { const base = deviceBase || {config, revision}, next = clone(base.config), target = $('test-device-target').value; next.devices[target] = {...next.devices[target], profile: $('test-device-profile').value, resources: $('test-device-resources').value.split(',').map((value) => value.trim()).filter(Boolean), enabled: $('test-device-enabled').checked}; await previewConfig(next, '保存设备测试配置 · ' + target, base.revision, 'test-device-form'); }); });
  $('test-edit-profiles').addEventListener('click', () => document.dispatchEvent(new CustomEvent('rmg:manage-profiles', {detail: null})));
  $('test-settings-form').addEventListener('submit', (event) => { event.preventDefault(); busy(event.submitter, async () => { const base = settingsBase || {config, revision}, next = clone(base.config); next.settings = {...next.settings, max_queue: Number($('test-setting-queue').value), archive_max_bytes: Number($('test-setting-archive').value) * 1048576, min_free_bytes: Number($('test-setting-free').value) * 1048576}; await previewConfig(next, '修改队列与日志设置', base.revision, 'test-settings-form'); }); });
  $('test-change-close').addEventListener('click', () => { configGeneration += 1; pendingChange = null; $('test-change-dialog').close(); });
  $('test-change-dialog').addEventListener('cancel', () => { configGeneration += 1; pendingChange = null; });
  $('test-change-apply').addEventListener('click', () => busy($('test-change-apply'), async () => {
    const change = pendingChange, current = configGeneration, form = pendingForm;
    if (!change) return;
    try {
      const saved = await api('config', 'POST', {...change, dry_run: false});
      if (current !== configGeneration || pendingChange !== change || !dashboard.hasToken()) return;
      pendingChange = null; dirtyForms.delete(form); if (form === 'test-definition-form') $('test-definition-editor').hidden = true;
      configEpoch++;
      revision = saved.revision;
      config = clone(saved.config || change.config);
      renderDevices(true);
      pendingForm = null; $('test-change-dialog').close(); await refresh(true); message('测试配置已保存。');
    } catch (error) {
      if (current !== configGeneration || pendingChange !== change || !dashboard.hasToken()) return;
      $('test-change-error').textContent = errorMessage(error); $('test-change-error').hidden = false;
    }
  }));
  function setReplayDefinition(definition) {
    replayDefinition = definition;
    $('test-replay-source').hidden = !definition;
  }
  $('test-replay-editor').addEventListener('click', () => busy($('test-replay-editor'), async () => { setReplayDefinition(readDefinition()); $('test-replay-panel').scrollIntoView({block: 'start'}); }));
  $('test-replay-name').addEventListener('change', () => setReplayDefinition(null));
  $('test-replay-form').addEventListener('submit', (event) => { event.preventDefault(); busy(event.submitter, async () => { const params = {text: $('test-replay-text').value, run_id: $('test-replay-id').value, ...(replayDefinition ? {definition: replayDefinition} : {test: $('test-replay-name').value})}; showResult($('test-replay-result'), await api('replay', 'POST', params), '本机规则回放'); }); });
  $('test-config-export').addEventListener('click', () => download('remote-mng-tests.json', JSON.stringify(config, null, 2)));
  $('test-config-import').addEventListener('click', () => $('test-config-file').click());
  $('test-config-file').addEventListener('change', () => busy($('test-config-import'), async () => { const file = $('test-config-file').files[0]; $('test-config-file').value = ''; if (!file) return; if (file.size > 250000) throw Error('测试配置文件最大 250 KB。'); await previewConfig(JSON.parse(await file.text()), '导入测试配置', revision); }));
  document.addEventListener('rmg:console-lock', () => { previewGeneration += 1; configGeneration += 1; referencesPending = false; selected = acceptedRunId = null; generation++; hideDetail(); pendingRun = pendingChange = null; runDrafts.clear(); setReplayDefinition(null); requestInDoubt = false; lockRun(false); $('test-replay-text').value = ''; $('test-resolve-note').value = ''; $('test-change-dialog').close(); });
  window.rmgTesting = Object.freeze({refresh: () => pageVisible() ? refresh(true, true) : undefined});
  if (pageVisible() && window.location) openTestContext(window.rmgNavigation?.testing);
  setInterval(() => { const page = document.querySelector('[data-page="testing"]'); if (!document.hidden && page && !page.hidden && loaded && currentTab !== 'catalog') refresh(); }, 3000);
})();
