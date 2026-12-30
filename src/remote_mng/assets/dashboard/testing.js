"use strict";

/* Tests share the manager's queue. This page never sends arbitrary terminal input. */
(() => {
  const $ = (id) => document.getElementById(id);
  const dashboard = window.rmgDashboard;
  if (!dashboard || !$('test-run-form')) return;
  const confirmAction = dashboard.confirm;
  const detailViews = window.rmgDetailViews;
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
  let runnableTargets = null;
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
  let runFields = [], pendingRun = null, pendingChange = null, pendingCleanup = null;
  const showResources=detailViews.disclosure($('test-resource-toggle'),$('test-resource-settings'));
  detailViews.disclosure($('test-storage-toggle'),$('test-settings-form'));
  let previewTimer;
  let requestInDoubt = false, previewGeneration = 0, configGeneration = 0, configPreviewScope = 0, acceptedRunId = null;
  let submitting = false, currentTab = 'run', editingTarget = '', deviceBase = null, settingsBase = null, pendingForm = null, renderedRuns = '';
  let runView = 'draft', runDefinitionKey = '', runInteraction = 0;
  let pendingTestTarget = null;
  const runDrafts = new Map();
  const dirtyForms = new Set();
  const formGenerations = new Map();
  const formNames = {'test-device-form': '设备测试配置', 'test-settings-form': '队列设置'};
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
      const choices = entries.filter(item=>id!=='test-device-profile'||!item.config||Boolean(item.config.prompt))
        .map(item=>({value:item.name,label:item.display_name||item.name}));
      if (selected && !choices.some((item) => item.value === selected)) choices.push({value: selected, label: selected + '（已移除，请重新选择）'});
      fill(select, choices);
      if(!selected && !dirtyForms.has('test-device-form') && choices.length===1){
        select.value=choices[0].value;
        if(id==='test-device-target')populateDevice(select.value);
      }
      if(id==='test-device-profile')$('test-edit-profiles').hidden=choices.length>0;
    }
    $('test-device-form').hidden=!admin.targets.length;
    $('test-storage-settings').hidden=!Object.keys(config.devices).length;
    $('test-config-export').hidden=!Object.keys(config.devices).length&&!Object.keys(config.definitions).length;
  }
  function badge(value, label) {
    return text('span', label || stateLabel(value), 'badge ' + (value === 'pass' ? 'good' : value === 'fail' ? 'bad' : ['unknown', 'needs_attention'].includes(value) ? 'warn' : ''));
  }
  function facts(container, values) {
    container.replaceChildren();
    for (const [label, value] of values) container.append(text('dt', label), text('dd', value ?? '—'));
  }
  function showResult(container, result, heading) {
    if (container.querySelector?.('dialog[open]')) return;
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
    container.append(detailViews.create('查看完整检查结果', text('pre', JSON.stringify(result, null, 2))));
  }
  function showTab(name, refreshPage = true) {
    const changed = currentTab !== name;
    if (changed) configPreviewScope += 1;
    if (changed) {
      closeResolve();
      closeCleanup();
      detailViews.closeWithin(document.querySelector('[data-page="testing"]'));
    }
    currentTab = name;
    for (const page of document.querySelectorAll('[data-test-page]')) page.hidden = page.dataset.testPage !== name;
    if (changed) window.rmgMotion?.reveal(document.querySelector(`[data-test-page="${name}"] .panel-heading`), 'content');
    if (refreshPage && name === 'devices') refresh(false, true);
    if (refreshPage && changed && name === 'run') { historyPending = true; refresh(); }
  }
  function invalidatePreview() {
    if (requestInDoubt) return;
    previewGeneration += 1;
    acceptedRunId = null;
    pendingRun = null; $('test-submit').hidden = true; $('test-submit-retry').hidden = true;
    $('test-view-accepted').hidden = true;
    $('test-preflight').hidden = true;
    schedulePreview();
    const preview = $('test-run-preview');
    detailViews.closeWithin(preview);
    preview.replaceChildren();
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
  function renderRunChoices(onTargetChange = false, requestedTarget = '') {
    if (requestInDoubt) return;
    if (onTargetChange) invalidatePreview();
    const choose = (id, names, autoSelect) => {
      const control = $(id), before = control.value;
      const titles = id==='test-run-target'?new Map(admin.targets.map(row=>[row.name,row.display_name])):new Map();
      fill(control, names.map(value => ({value, label: titles.get(value)||value})));
      if (autoSelect && names.length === 1) control.value = names[0];
      else if (!names.includes(before)) control.value = '';
      window.rmgWorkViews?.sync(id);
      return control.value;
    };
    const beforeTarget = requestedTarget || $('test-run-target').value;
    const targetsFor = name => runnableTargets?.[name] ?? config.definitions[name].allowed_targets ?? [];
    const rules = Object.keys(config.definitions).filter(name => config.definitions[name].enabled);
    const compatible = new Set(rules.flatMap(targetsFor));
    const readyTargets=Object.keys(config.devices).filter(name=>config.devices[name].enabled!==false&&(compatible.has(name)||name===beforeTarget));
    let target = choose('test-run-target', readyTargets, !beforeTarget);
    if (requestedTarget && readyTargets.includes(requestedTarget)) {
      target = $('test-run-target').value = requestedTarget;
      window.rmgWorkViews?.sync('test-run-target');
    }
    const names = target ? rules.filter(name => targetsFor(name).includes(target)) : [];
    const beforeTest = $('test-run-name').value;
    choose('test-run-name', names, onTargetChange || (!beforeTarget || target === beforeTarget && !beforeTest));
    $('test-run-project').hidden = !target || !names.length;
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
  function renderDevices(updateForms = false) {
    const root = $('test-devices'); root.replaceChildren();
    for (const [target, device] of Object.entries(config.devices)) {
      const state = (catalog.devices || []).find((item) => item.target === target) || {};
      const card = text('article', null, 'target-card');
      const title = state.display_name || dashboard.deviceTitle?.(target) || target;
      card.append(text('h3', title),text('p',device.profile+(device.enabled?'':' · 已停用'),'small'));
      if(device.resources?.length)card.append(text('p','共享资源 · '+device.resources.join('、'),'small'));
      const paused = Boolean(state.control?.paused || state.paused || state.state === 'paused');
      if (paused) card.append(badge('needs_attention', '队列已暂停'));
      if (state.control?.reason || state.reason || state.blocked_by) card.append(text('p', reasonLabel(state.control?.reason || state.reason) || '占用任务 · ' + state.blocked_by, 'advice'));
      const actions = text('div', null, 'actions');
      actions.append(button('编辑配置', () => editDevice(target)), button(paused ? '恢复队列' : '暂停队列', async () => { if (paused && !await confirmAction('恢复 ' + title + ' 的队列？未结束的测试仍会继续占用设备。')) return; await api(paused ? 'resume' : 'pause', 'POST', {target}); await refresh(); }), button('移除配置', async () => { const next = clone(config); delete next.devices[target]; await previewConfig(next, `移除测试设备 ${title}`, revision); }, 'danger'));
      card.append(actions); root.append(card);
    }
    if(!admin.targets.length)root.append(button('添加设备',()=>document.dispatchEvent(new CustomEvent('rmg:navigate',{detail:'devices'}))));
    else if(!Object.keys(config.definitions).length)root.append(text('p','导入项目提供的测试配置，或先指定设备和前台模板。','small'));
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
    populateDevice(target);
    $('test-device-form').scrollIntoView({block:'start'});
    $('test-device-profile').focus();
  }
  function populateDevice(target) {
    editingTarget = target; deviceBase = {config: clone(config), revision};
    $('test-device-target').value = target;
    const device = config.devices[target];
    if (device) { $('test-device-profile').value = device.profile; $('test-device-resources').value = (device.resources || []).join(', '); $('test-device-enabled').checked = device.enabled; }
    else {
      $('test-device-resources').value = '';
      $('test-device-enabled').checked = true;
      const choices=admin.profiles.filter(row=>!row.config||row.config.prompt);
      $('test-device-profile').value=choices.length===1?choices[0].name:'';
    }
    $('test-enabled-option').hidden=!device;
    showResources(Boolean(device?.resources?.length));
  }
  function renderRuns() {
    const root = $('test-runs');
    const query = ($('test-run-search')?.value || '').trim().toLowerCase(), filter = $('test-run-state')?.value || 'all';
    const active = runView === 'record' ? selected : null;
    const signature = JSON.stringify([runs, active, query, filter, nextCursor, historyStack.length, loadedHistory]); if (signature === renderedRuns) return; renderedRuns = signature;
    const focused = root.contains?.(document.activeElement) ? document.activeElement?.dataset?.runId : null;
    const scroll = root.scrollTop || 0;
    root.replaceChildren();
    const visible = loadedHistory === historyQuery() ? runs : runs.filter((run) => (filter === 'all' || filter === 'active' && ['queued', 'running'].includes(run.state) || filter === 'attention' && (run.state === 'needs_attention' || run.verdict === 'unknown') || filter === 'completed' && ['completed', 'cancelled', 'rejected'].includes(run.state)) && [run.id, run.target, run.target_display_name, run.test, run.test_name, run.definition_name].some((value) => String(value || '').toLowerCase().includes(query)));
    if ($('test-history-next')) $('test-history-next').hidden = nextCursor == null;
    if ($('test-history-prev')) $('test-history-prev').hidden = !historyStack.length;
    const tools = $('test-run-search')?.closest?.('.list-toolbar');
    if (tools && !tools.contains(document.activeElement)) {
      tools.hidden = runs.length <= 1 && !historyStack.length && nextCursor == null && !query && filter === 'all';
    }
    const count = $('test-run-count');
    if (count) {
      const paged = historyStack.length || nextCursor != null;
      const total = visible.length === runs.length ? runs.length : visible.length + ' / ' + runs.length;
      const label = (paged ? '第 ' + (historyStack.length + 1) + ' 页 · ' : '') + total + ' 条';
      count.hidden = !visible.length && !paged;
      if (window.rmgMotion) window.rmgMotion.text(count, label);
      else count.textContent = label;
    }
    const note = $('test-selection-note');
    if (note) note.hidden = !active || visible.some(run => run.id === active);
    for (const run of visible) {
      const item = text('button', '', 'test-run-row' + (run.id === active ? ' selected' : ''));
      item.type = 'button';
      item.dataset ||= {}; item.dataset.runId = run.id; item.dataset.workFocusKey = run.id;
      item.addEventListener('click', () => selectRun(run.id, item));
      item.setAttribute('aria-pressed', String(run.id === active));
      const top = text('div', null, 'row-top'); top.append(text('strong', run.test || run.test_name || run.definition_name || run.id), badge(run.verdict, verdicts[run.verdict]));
      item.append(top, text('span', `${run.target_display_name || run.target} · ${stateLabel(run.state)}`, 'small'), text('span', stamp(run.created_at), 'small')); root.append(item); if (focused === run.id) item.focus({preventScroll: true});
    }
    if (!visible.length) root.append(text('p', runs.length || query || filter !== 'all' ? '没有匹配的记录。清除搜索或切换状态试试。' : '还没有测试记录。', 'empty'));
    root.scrollTop = scroll;
  }
  function resetRunControls() {
    for (const control of displayedRun?.busyControls || []) {
      control.disabled = false; control.removeAttribute('aria-busy');
    }
    closeResolve();
    $('test-resolve-note').value = '';
    $('test-resolve-confirm').checked = false;
    closeCleanup();
    detailViews.closeWithin($('test-run-detail'));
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
    $('test-detail-subtitle').textContent = (record.target_display_name || record.target) + ' · ' + record.id;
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
    $('test-queue-settings').hidden = !record.control?.paused || !config.devices[record.target];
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
    const evidence = $('test-evidence');
    if (evidence.querySelector?.('dialog[open]')) return;
    displayedRun.evidenceSignature = evidenceSignature;
    const disclosures = evidence.querySelectorAll?.('[data-detail-view]') || [];
    let focused = null;
    for (const detail of disclosures) {
      if (detail.contains(document.activeElement)) focused = detail.dataset.key;
    }
    evidence.replaceChildren();
    for (const value of Array.isArray(values) ? values : [values]) {
      if (typeof value === 'string') { evidence.append(text('pre', value)); continue; }
      const card = text('div', null, 'testing-evidence-card');
      card.append(text('strong', ({started: '确认测试开始', pass: '最终通过证据', fail: '最终失败证据', cancelled: '取消确认'}[value.event] || '结果证据')));
      const excerpt = text('pre', record.archive_cleaned ? '原始归档已清理；下方仍保留证据位置与摘要。' : '正在读取对应的日志片段…'); card.append(excerpt);
      const details = detailViews.create('查看证据位置与校验摘要', text('pre', JSON.stringify(value, null, 2)));
      details.dataset.key = JSON.stringify(value);
      card.append(details); evidence.append(card);
      if (focused === details.dataset.key) detailViews.trigger(details).focus({preventScroll: true});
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
    // Restore a submitted request before slow configuration or history can start a new preview.
    restoreRequest();
    const epoch = configEpoch, loadReferences = referencesPending, loadConfig = !loaded || configPending, path = historyQuery();
    referencesPending = configPending = historyPending = false;
    try {
      if (loadConfig) {
        const values = await Promise.all([api('config'), dashboard.api('admin')]);
        if (epoch !== configEpoch || !dashboard.hasToken()) return;
        revision = values[0].revision; config = {...config, ...values[0].config}; config.devices ||= {}; config.definitions ||= {}; config.settings ||= {};
        runnableTargets = values[0].runnable_targets || null;
        admin = values[1]; loaded = true;
        if (!acceptedRunId) renderRunChoices();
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
      return false;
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
  function download(name, content, type = 'application/json') {
    const url = URL.createObjectURL(content instanceof Blob ? content : new Blob([content], {type})), link = text('a');
    link.href = url; link.download = name; document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  const locatorKey='remote-mng.testing.pending.v1';
  function rememberRequest(intent){
    try{
      if(intent)sessionStorage.setItem(locatorKey,JSON.stringify({target:intent.target,test:intent.test,request_id:intent.request_id}));
      else sessionStorage.removeItem(locatorKey);
    }catch{/* Keep recovery available in memory when storage is disabled. */}
  }
  function restoreRequest() {
    if (submitting || acceptedRunId || requestInDoubt || !dashboard.hasToken() ||
        !pageVisible() || currentTab !== 'run' || runView !== 'draft') return false;
    let info;
    try { info = JSON.parse(sessionStorage.getItem(locatorKey)); } catch { return false; }
    if (!info || typeof info.target !== 'string' || !info.target || typeof info.test !== 'string' ||
        !info.test || typeof info.request_id !== 'string' || !/^ui-test-[a-f0-9-]{32,48}$/.test(info.request_id)) return false;
    clearTimeout(previewTimer);
    previewGeneration++;
    pendingRun = {target: info.target, test: info.test, request_id: info.request_id};
    requestInDoubt = true;
    detailViews.closeWithin($('test-run-preview'));
    $('test-run-preview').replaceChildren();
    void submitRun(true);
    return true;
  }
  async function submitRun(lookup = false) {
    if (!lookup && restoreRequest()) return;
    if (!pendingRun || submitting || requestInDoubt !== lookup) return;
    submitting = true; const current = previewGeneration, interaction = runInteraction;
    requestInDoubt = true; lockRun(true); $('test-submit').hidden = true; $('test-submit-retry').hidden = true; $('test-submit-dismiss').hidden = true;
    message(lookup ? '正在查询原请求…' : '正在提交测试…', false, 'test-draft-message');
    const intent=pendingRun;
    const live=()=>current===previewGeneration&&dashboard.hasToken()&&pendingRun===intent;
    const retrieve=()=>api('requests?target='+encodeURIComponent(intent.target)+'&request_id='+encodeURIComponent(intent.request_id));
    const matches=result=>result?.id&&result.request_id===intent.request_id&&result.target===intent.target&&result.test===intent.test;
    try {
      let value;
      if(!lookup){
        rememberRequest(intent);
        try{value=await api('run','POST',intent);}
        catch(error){
          if(!live())return;
          if(error.details?.business_input==='not_sent'||['test_not_allowed','config_conflict','test_queue_full',
            'invalid_test_parameters','test_not_configured','target_binding_changed'].includes(error.code)){
            rememberRequest(null);requestInDoubt=false;lockRun(false);invalidatePreview();
            if(error.code==='config_conflict')void refresh(true);
            message(errorMessage(error),false,'test-draft-message');
            return;
          }
        }
      }
      if(!live())return;
      if(!matches(value)){
        message('正在查找本次测试…',false,'test-draft-message');
        for(const delay of lookup?[0]:[0,350,1100]){
          if(delay)await new Promise(resolve=>setTimeout(resolve,delay));
          if(!live())return;
          try{value=await retrieve();}catch{continue;}
          if(matches(value))break;
        }
      }
      if(!live())return;
      if(!matches(value))throw Error('尚未收到原测试的有效回执。');
      rememberRequest(null);
      requestInDoubt = false; pendingRun = null; acceptedRunId = value.id;
      $('test-view-accepted').hidden = false; lockRun(false);
      runDrafts.delete(runDefinitionKey);
      showResult($('test-run-preview'), value, '已提交');
      message('已提交 · '+(value.target_display_name || value.target)+' · '+value.test,false,'test-draft-message');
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
      if (pendingRun) { $('test-submit-retry').hidden = false; $('test-submit-dismiss').hidden = false; message('尚未找到原记录，已暂停重复提交。',false,'test-draft-message'); }
      else message('测试已经提交，但详情暂时无法读取。刷新后按运行编号查看。', true);
    } finally { submitting = false; }
  }

  function openDraft(opener) {
    runInteraction++;
    if (acceptedRunId && $('test-view-accepted').hidden) invalidatePreview();
    showRunView('draft', opener);
    restoreRequest();
    if (loaded && !acceptedRunId && !pendingRun) renderRunChoices();
    renderRuns();
    schedulePreview();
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
      renderRunChoices(true, context.target);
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
    schedulePreview();
  }

  document.addEventListener('rmg:navigate', (event) => { if (event.detail === 'testing') refresh(); });
  document.addEventListener('rmg:view-changed', (event) => {
    if ((event.detail?.view || event.detail) === 'testing') openTestContext(event.detail?.testing);
    else {
      pendingTestTarget = null; configPreviewScope += 1;
      closeResolve(); closeCleanup();
      detailViews.closeWithin(document.querySelector('[data-page="testing"]'));
    }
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
  function schedulePreview(){
    clearTimeout(previewTimer);
    previewTimer=setTimeout(()=>{
      if(!pageVisible()||document.hidden||currentTab!=='run'||runView!=='draft'||!dashboard.hasToken()||
          !$('test-run-target').value||!$('test-run-name').value||requestInDoubt||submitting||pendingRun||acceptedRunId||
          runFields.some(({input})=>input.validity?.valid===false))return;
      void busy(null,()=>checkRun(true),()=>dashboard.hasToken(),'test-draft-message');
    },220);
  }
  async function checkRun(automatic=false){
    clearTimeout(previewTimer);
    if (restoreRequest() || requestInDoubt || submitting || pendingRun || acceptedRunId) return;
    if (!$('test-run-target').value || !$('test-run-name').value) throw Error('请选择设备和测试项目。');
    const current = ++previewGeneration;
    const focused = document.activeElement;
    const intent = {target: $('test-run-target').value, test: $('test-run-name').value, parameters: readRunParameters()};
    if(!automatic)message('正在检查本次参数…',false,'test-draft-message');
    let value;
    try { value = await api('preflight', 'POST', intent); }
    catch (error) {
      if (current === previewGeneration && dashboard.hasToken()) {
        $('test-preflight').hidden=false;
        throw error;
      }
      return;
    }
    if (current !== previewGeneration || !dashboard.hasToken()) return;
    if(value.revision!==revision || value.target&&value.target!==intent.target || value.test&&value.test!==intent.test){
      $('test-preflight').hidden=false;
      void refresh(true);
      message('测试配置已变更，请核对当前设备和参数。',false,'test-draft-message');
      return;
    }
    const allowed = value.ready === true && value.allowed !== false && value.valid !== false && !value.blockers?.length;
    pendingRun = allowed ? {...intent, request_id: identifier(), expected_revision: value.revision} : null;
    message('', false, 'test-draft-message');
    const queued=Boolean(value.control?.paused||value.blocked_by?.length);
    const preview=$('test-run-preview');
    if(allowed){
      preview.replaceChildren(text('pre',value.command_preview));
      if(queued)preview.append(text('p',value.control?.paused?'队列已暂停，恢复后自动开始。':'设备被占用，释放后自动开始。','small'));
    }else showResult(preview,value,'暂时不能运行');
    $('test-submit').textContent=queued?'加入测试队列':'开始测试';
    window.rmgMotion?.reveal($('test-run-preview').firstElementChild, 'content');
    $('test-submit').hidden=!allowed;
    $('test-preflight').hidden=allowed;
    // A second Enter after preflight must not dispatch a remote test.
    if (!automatic && pageVisible() && runView === 'draft' && (document.activeElement === focused || document.activeElement === document.body)) preview.focus();
  }
  $('test-run-form').addEventListener('submit',event=>{
    event.preventDefault();
    void busy($('test-preflight'),()=>checkRun(),()=>dashboard.hasToken(),'test-draft-message');
  });
  $('test-view-accepted').addEventListener('click', async () => {
    const id = acceptedRunId;
    if (!id) return;
    await selectRun(id);
    if (displayedRun?.record.id === id) { $('test-view-accepted').hidden = true; $('test-new-run').textContent = '新建测试'; }
  });
  $('test-submit').addEventListener('click', () => busy($('test-submit'), submitRun));
  $('test-submit-retry').addEventListener('click', () => busy($('test-submit-retry'), () => submitRun(true)));
  $('test-submit-dismiss').addEventListener('click', async () => { const request = pendingRun; if (!request || submitting || !await confirmAction('结束查询不会取消已提交的测试。请先按请求编号核对记录，避免重复执行。继续？')) return; if (pendingRun !== request || submitting || !dashboard.hasToken()) return; rememberRequest(null); requestInDoubt = false; lockRun(false); invalidatePreview(); renderRunChoices(); $('test-submit-dismiss').hidden = true; });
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
  $('test-queue-settings').addEventListener('click', () => {
    if (!isDisplayed(displayedRun)) return;
    document.dispatchEvent(new CustomEvent('rmg:open-testing', {detail: {tab: 'devices'}}));
  });
  $('test-resolve').addEventListener('click', () => {
    if (!isDisplayed(displayedRun) || displayedRun.record.state !== 'needs_attention') return;
    resolvingRun = displayedRun;
    $('test-resolve-confirm').checked = false; $('test-resolve-note').value = '';
    $('test-resolve-dialog').showModal();
    $('test-resolve-note').focus();
  });
  function closeResolve() {
    resolvingRun = null;
    if ($('test-resolve-dialog').open) $('test-resolve-dialog').close();
  }
  $('test-resolve-dismiss').addEventListener('click', closeResolve);
  $('test-resolve-dialog').addEventListener('close', () => { if (!$('test-resolve-dialog').open) resolvingRun = null; });
  $('test-resolve-form').addEventListener('submit', event => {
    event.preventDefault();
    const view = resolvingRun;
    if (!isDisplayed(view) || !$('test-resolve-confirm').checked) return;
    return runAction(event.submitter, async () => {
      await api(view.path + '/resolve', 'POST', {note: $('test-resolve-note').value.trim(), confirm: true, expected_state: view.record.state});
      if (!isDisplayed(view)) return;
      closeResolve();
      message('已解除占用。队列暂停时，请通过「管理测试队列」恢复。', false, 'test-run-message');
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
    const archive = $('test-cleanup').closest?.('[data-detail-view]');
    const value = await api(view.path + '/cleanup', 'POST', {dry_run: true, expected_state: view.record.state});
    if (!isDisplayed(view) || view.record.archive_cleaned || (archive && !detailViews.isOpen(archive))) return;
    pendingCleanup = {view, plan: value.expected_plan || value.plan};
    $('test-cleanup-summary').textContent = `将清理本任务的 ${value.files?.length || 0} 个归档文件，共 ${value.bytes || 0} 字节。`;
    $('test-cleanup-preview').showModal();
    $('test-cleanup-dismiss').focus({preventScroll: true});
    window.rmgMotion?.reveal($('test-cleanup-preview'), 'content');
  }));
  function closeCleanup() {
    pendingCleanup = null;
    if ($('test-cleanup-preview').open) $('test-cleanup-preview').close();
  }
  $('test-cleanup-dismiss').addEventListener('click', closeCleanup);
  $('test-cleanup-preview').addEventListener('close', () => { if (!$('test-cleanup-preview').open) pendingCleanup = null; });
  $('test-cleanup-apply').addEventListener('click', () => runAction($('test-cleanup-apply'), async view => {
    if (pendingCleanup?.view !== view || view.record.archive_cleaned) return;
    await api(view.path + '/cleanup', 'POST', {dry_run: false, expected_plan: pendingCleanup.plan, expected_state: view.record.state});
    if (!isDisplayed(view)) return;
    closeCleanup();
    message('本机归档已清理，测试结论和审计记录已保留。', false, 'test-run-message');
    await refresh();
  }));
  $('test-device-target').addEventListener('change', () => editDevice($('test-device-target').value));
  $('test-device-form').addEventListener('submit', (event) => { event.preventDefault(); busy(event.submitter, async () => { const base = deviceBase || {config, revision}, next = clone(base.config), target = $('test-device-target').value; next.devices[target] = {...next.devices[target], profile: $('test-device-profile').value, resources: $('test-device-resources').value.split(',').map((value) => value.trim()).filter(Boolean), enabled: $('test-device-enabled').checked}; await previewConfig(next, '保存设备测试配置 · ' + (dashboard.deviceTitle?.(target) || target), base.revision, 'test-device-form'); }); });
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
      pendingChange = null; dirtyForms.delete(form);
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
  $('test-config-export').addEventListener('click', () => download('remote-mng-tests.json', JSON.stringify(config, null, 2)));
  $('test-config-import').addEventListener('click', () => $('test-config-file').click());
  $('test-config-file').addEventListener('change', () => busy($('test-config-import'), async () => { const file = $('test-config-file').files[0]; $('test-config-file').value = ''; if (!file) return; if (file.size > 250000) throw Error('测试配置文件最大 250 KB。'); await previewConfig(JSON.parse(await file.text()), '导入测试配置', revision); }));
  document.addEventListener('rmg:console-lock', () => { previewGeneration += 1; configGeneration += 1; referencesPending = false; selected = acceptedRunId = null; generation++; hideDetail(); pendingRun = pendingChange = null; runDrafts.clear(); requestInDoubt = false; lockRun(false); $('test-resolve-note').value = ''; $('test-change-dialog').close(); });
  window.rmgTesting = Object.freeze({refresh: () => pageVisible() ? refresh(true, true) : undefined});
  if (pageVisible() && window.location) openTestContext(window.rmgNavigation?.testing);
  setInterval(() => { const page = document.querySelector('[data-page="testing"]'); if (!document.hidden && page && !page.hidden && loaded) refresh(); }, 3000);
})();
