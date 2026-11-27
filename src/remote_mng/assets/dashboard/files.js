"use strict";

/* Browser files enter a bounded local cache; remote work uses normal transfer records. */
(() => {
  const $ = (id) => document.getElementById(id);
  const dashboard = window.rmgDashboard;
  if (!dashboard || !$('files-target')) return;
  const protocolButtons = document.querySelectorAll?.('[data-file-protocol]') || [];
  const historyStateButtons = document.querySelectorAll?.('[data-file-state]') || [];
  const MAX_BYTES = 512 * 1024 * 1024;
  const pendingKey = 'remote-mng.files.pending';
  const api = (path, method = 'GET', body = {}) => dashboard.api('files/' + path, method, body);
  const text = (tag, value, css) => {
    const element = document.createElement(tag);
    if (value !== undefined) element.textContent = String(value);
    if (css) element.className = css;
    return element;
  };
  const bytes = (n) => typeof n !== 'number' ? '—' : n < 1024 ? n + ' B' : n < 1048576 ? (n / 1024).toFixed(1) + ' KiB' : (n / 1048576).toFixed(1) + ' MiB';
  const stamp = (n) => n ? new Date(typeof n === 'number' ? n * 1000 : n).toLocaleString('zh-CN', {hour12: false}) : '时间未知';
  const labels = {running: '正在传输', pending: '正在提交', succeeded: '传输完成', failed: '传输失败', unknown: '结果未知', interrupted: '传输中断', cancelled: '已取消'};
  const identifier = () => 'ui-file-' + (typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : Array.from(crypto.getRandomValues(new Uint8Array(24)), (v) => v.toString(16).padStart(2, '0')).join(''));
  let admin = {targets: []}, revision = null, records = [], currentFile = null, staged = null;
  let selectedTarget = '', renderedPath = null, parentPath = null, generation = 0, browseGeneration = 0, targetIntent = 0;
  let submitting = false, refreshing = false, browsing = false, querying = false, active = false;
  let pending = null, autoDestination = true, historySignature = '', refreshPromise = null;
  let mayPickDefault = true, targetOptions = '';
  let stagingController = null, latestReceipt = null;
  // Kept only in this page. A recovered receipt must never clear a newer file selection.
  let submittedUploadDraft = null, revealTransfer = null;
  const saving = new Set(), directoryDownloads = new Set();

  function notice(value = '', bad = false) {
    const item = $('files-notice');
    item.className = 'notice' + (bad ? ' bad' : '');
    if (item.textContent === value && item.hidden === !value) return;
    item.textContent = value; item.hidden = !value;
    if (value && active) window.rmgMotion?.reveal(item, 'status');
  }
  function errorText(error) {
    if (error.code === 'target_binding_changed') return '设备身份已改变，请刷新并重新确认文件通道和路径。';
    const hints = {revision_conflict: '设备配置已经变化。已刷新配置，请重新核对设备和路径后提交。', config_conflict: '设备配置已经变化。请刷新并重新核对设备和路径。', unknown_target: '这台设备已被删除。请重新选择设备。', credential_missing: '登录信息已失效，请到设备页补填密码。', host_key_untrusted: '请先在设备页核对并保存 SSH 主机指纹。', already_exists: '远端已有同名文件。若要替换，请勾选“允许覆盖同名文件”后重新确认。', file_too_large: '文件超过网页单文件 512 MiB 的上限。', cache_full: '本机文件暂存空间不足。请先清理已完成的暂存，或释放磁盘空间。', transfer_endpoint_required: '请在设备配置中设置独立 SSH 传包通道。', unsupported: '此操作需要 SSH 文件通道；目录浏览需要 SFTP。可检查设备配置，或使用 SCP 直接填写文件路径。'};
    if (error.code === 'file_cache_full') return hints.cache_full;
    if (error.code === 'file_cache_expired') return '本机暂存已清理或过期，请重新选择上传文件，或重新确认下载。';
    if (error.code === 'permission_denied') return 'SSH 文件账号无权访问这个路径。可点击“浏览 /tmp”检查其他位置；浏览成功也不代表允许写入。未自动重试上传。';
    return hints[error.code] || error.message || '操作未完成，请查看原记录。';
  }
  function rememberPending() {
    try { if (pending) sessionStorage.setItem(pendingKey, JSON.stringify(pending)); else sessionStorage.removeItem(pendingKey); } catch { /* In-memory recovery remains available. */ }
    $('files-pending').hidden = !pending;
    $('files-pending-text').textContent = pending ? `${pending.target} · ${pending.direction === 'upload' ? '上传' : '下载'} · ${pending.remote_path}\n请求编号：${pending.request_id}` : '';
    controls();
  }
  try {
    const saved = JSON.parse(sessionStorage.getItem(pendingKey) || 'null');
    if (saved && typeof saved.request_id === 'string' && /^ui-file-[A-Za-z0-9-]+$/.test(saved.request_id)) pending = saved;
  } catch { /* A missing or invalid previous request is not submitted. */ }

  function controls() {
    const locked = !dashboard.hasToken();
    for (const id of ['files-target', 'files-input', 'files-destination', 'files-overwrite', 'files-protocol', 'files-download-path', 'files-clear']) $(id).disabled = submitting || locked;
    $('files-target').disabled ||= !admin.targets.length;
    for (const choice of protocolButtons) choice.disabled = submitting || locked;
    $('files-upload').disabled = submitting || Boolean(pending) || locked || !currentFile || !selectedTarget;
    $('files-download').disabled = submitting || Boolean(pending) || locked || !selectedTarget;
    $('files-browse').disabled = browsing || submitting || locked || !selectedTarget;
    $('files-tmp').hidden = $('files-path').value.trim() === '/tmp';
    $('files-tmp').disabled = browsing || submitting || locked || !selectedTarget;
    $('files-up').disabled = browsing || submitting || locked || !parentPath || renderedPath !== $('files-path').value.trim();
    $('files-query').disabled = querying || submitting || locked;
    $('files-release-pending').disabled = querying || submitting || locked;
    $('files-cleanup').disabled = submitting || locked;
    $('files-refresh').disabled = refreshing || locked;
    $('files-stage-cancel').disabled = !stagingController || stagingController.signal.aborted;
    for (const item of directoryDownloads) item.disabled = submitting || Boolean(pending) || locked;
  }
  function clearListing(message = '') {
    $('files-table-wrap').hidden = true;
    renderedPath = parentPath = null; directoryDownloads.clear(); $('files-entries').replaceChildren(); $('files-list-note').textContent = message; controls();
  }
  function pathValue(value) {
    if (!value || !value.startsWith('/') || /[\x00\r\n]/.test(value)) throw new Error('请输入以 / 开头的远端绝对路径，不要输入命令。');
    return value;
  }
  function resetOverwrite() {
    submittedUploadDraft = null;
    $('files-overwrite').checked = false;
  }
  function defaultDestination() {
    if (!currentFile || !autoDestination) return;
    const path = ($('files-path').value.trim().replace(/\/+$/, '') || '') + '/' + currentFile.name;
    if ($('files-destination').value !== path) {
      generation += 1;
      resetOverwrite();
      $('files-destination').value = path;
    }
  }
  function selectTarget(value) {
    targetIntent += 1;
    mayPickDefault = false;
    $('files-target').value = value;
    if (value === selectedTarget) return;
    generation += 1; browseGeneration += 1; browsing = false; selectedTarget = value;
    resetOverwrite();
    $('files-path').value = '/tmp'; $('files-download-path').value = ''; $('files-destination').value = '';
    autoDestination = true; defaultDestination();
    clearListing();
    targetNote();
    controls();
    renderLatestReceipt();
  }
  function endpoint(value) {
    const {host, port, username} = admin.targets.find((item) => item.name === value)?.file_endpoint || {};
    return `SSH · ${username || '系统默认账号'}（配置值） · ${host ? host + ':' + port : '使用已保存的 SSH 配置'}`;
  }
  function targetNote() {
    const value = selectedTarget;
    const target = admin.targets.find((item) => item.name === value);
    const missingChannel = Boolean(target && !target.file_endpoint?.available);
    $('files-target-note').classList.toggle('channel-unavailable', missingChannel);
    $('files-workspace').hidden = !target || missingChannel;
    $('files-protocol-group').hidden = !target || missingChannel;
    $('files-configure-channel').hidden = !missingChannel;
    $('files-add-device').hidden = admin.targets.length > 0;
    const note = !target ? (admin.targets.length ? '选择设备后可浏览目录或传文件。' : '添加一台设备即可传文件。')
      : target.file_endpoint?.reason === 'action_denied' ? '设备设置未允许文件传输'
      : missingChannel ? '尚未配置 SSH 传包通道' : endpoint(value);
    if ($('files-target-note').textContent !== note) $('files-target-note').textContent = note;
  }
  function fillTargets() {
    const wanted = selectedTarget, select = $('files-target');
    const signature = JSON.stringify(admin.targets.map(item => item.name));
    if (signature !== targetOptions) {
      targetOptions = signature;
      const placeholder = text('option', '请选择设备'); placeholder.value = '';
      select.replaceChildren(placeholder);
      for (const item of admin.targets) { const option = text('option', item.name); option.value = item.name; select.append(option); }
    }
    if (wanted && !admin.targets.some((item) => item.name === wanted)) {
      selectTarget(''); notice(`设备 ${wanted} 已被删除。原传输记录保留，请重新选择设备。`, true);
    } else {
      select.value = wanted;
      if (mayPickDefault) {
        const usable = admin.targets.filter(item => item.file_endpoint?.available);
        if (usable.length === 1) selectTarget(usable[0].name);
        else if (admin.targets.length) mayPickDefault = false;
      }
    }
  }
  function button(label, fn, disabled = false) {
    const item = text('button', label, 'quiet'); item.type = 'button'; item.disabled = disabled;
    item.addEventListener('click', () => { if (!item.disabled) fn(item); }); return item;
  }
  function renderListing(result) {
    const body = $('files-entries'); directoryDownloads.clear(); body.replaceChildren();
    $('files-table-wrap').hidden = false;
    parentPath = result.parent || null; renderedPath = $('files-path').value = result.path;
    defaultDestination();
    $('files-list-note').textContent = `${selectedTarget} · ${result.path} · ${result.entries.length} 项${result.truncated ? '（仅显示前 500 项；请进入更具体的目录，或直接填写文件路径）' : ''}`;
    if (!result.entries.length) { const row = text('tr'); const cell = text('td', '此目录为空。', 'empty'); cell.colSpan = 3; row.append(cell); body.append(row); }
    for (const entry of result.entries) {
      const row = text('tr', undefined, 'file-entry'), name = text('td'), details = text('td'), actions = text('td');
      row.setAttribute('role', 'row');
      for (const cell of [name, details, actions]) cell.setAttribute('role', 'cell');
      const kind = {directory: '文件夹', file: '文件', symlink: '符号链接', other: '特殊文件'}[entry.kind] || '特殊文件';
      if (entry.kind === 'directory') name.append(button(entry.name, () => browse(entry.path)));
      else name.append(text('strong', entry.name));
      name.append(text('span', kind, entry.kind === 'file' ? 'sr-only' : 'file-kind'));
      details.append(text('span', entry.kind === 'file' ? bytes(entry.size) : '—'), text('small', stamp(entry.modified)));
      if (entry.kind === 'file') {
        const download = button('下载', () => submitDownload(entry.path), submitting || Boolean(pending));
        download.setAttribute('aria-label', '下载 ' + entry.path);
        directoryDownloads.add(download);
        actions.append(download);
      }
      else if (entry.kind !== 'directory') actions.append(text('span', '不跟随或下载', 'small'));
      row.append(name, details, actions); body.append(row);
    }
    controls();
  }
  async function browse(path) {
    if (!dashboard.hasToken() || !selectedTarget || submitting) return;
    const target = selectedTarget, request = ++browseGeneration;
    browsing = true; controls(); $('files-list-note').textContent = '正在读取 ' + target + ' 的目录…';
    try {
      const result = await api('list', 'POST', {target, path: pathValue(path)});
      if (request !== browseGeneration || target !== selectedTarget || !dashboard.hasToken()) return;
      if (result.config_revision && result.config_revision !== revision) {
        await refresh();
        if (request !== browseGeneration || target !== selectedTarget || !dashboard.hasToken()) return;
        if (result.config_revision !== revision) {
          clearListing('设备配置已经变化，请重新核对设备后浏览目录。');
          notice('设备配置已经变化，请重新核对文件通道和目录。', true); return;
        }
      }
      renderListing(result); notice();
    } catch (error) {
      if (request === browseGeneration) {
        $('files-list-note').textContent = renderedPath ? '目录未打开 · 仍显示 ' + renderedPath : '目录未读取成功，可修正路径后重试。';
        notice(errorText(error), true);
      }
    }
    finally { if (request === browseGeneration) browsing = false; controls(); }
  }
  function selectFile(files) {
    if (submitting) return;
    if (!files || files.length !== 1) {
      clearFile();
      notice('请选择一个文件；目录或多个文件请先打包。', true);
      return;
    }
    const file = files[0];
    if (file.size > MAX_BYTES || !file.name || /[\x00\r\n/\\]/.test(file.name)) {
      clearFile();
      notice(file.size > MAX_BYTES ? '文件超过 512 MiB，未向本机管理器或设备发送。' : '文件名包含不支持的路径或控制字符，请重命名后选择。', true); controls(); return;
    }
    generation += 1; staged = null; resetOverwrite();
    currentFile = file; $('files-selected').textContent = file.name + ' · ' + bytes(file.size); $('files-clear').hidden = false;
    autoDestination = true; defaultDestination(); notice(); controls();
  }
  function clearFile() {
    generation += 1; currentFile = staged = null; resetOverwrite();
    $('files-input').value = ''; $('files-selected').textContent = ''; $('files-clear').hidden = true;
    $('files-destination').value = ''; autoDestination = true; controls();
  }
  function recordId(record) { return record.operation_id || record.id; }
  function historyKey(record) {
    return record.source === 'developer_console' && record.request_id ? 'request/' + record.request_id : 'operation/' + recordId(record);
  }
  function latestMatchesTarget() {
    const item = admin.targets.find(target => target.name === selectedTarget);
    return Boolean(latestReceipt?.generation && latestReceipt.target === selectedTarget &&
      item?.target_generation === latestReceipt.generation && item.target_config_fingerprint === latestReceipt.fingerprint);
  }
  function renderLatestReceipt() {
    const box = $('files-active-receipt');
    const record = latestReceipt?.record;
    box.hidden = !record || !latestMatchesTarget();
    if (box.hidden) return;
    const progress = record.progress;
    const ready = record.direction === 'download' && record.state === 'succeeded' && record.can_download;
    const state = ready ? '已取回，可保存到电脑' : labels[record.state] || '已提交';
    const status = $('files-active-receipt-status');
    if (status.textContent !== state) {
      status.textContent = state;
      if (active) window.rmgMotion?.reveal(status, 'status');
    }
    const path = latestReceipt.target + ' · ' + latestReceipt.remote_path;
    if ($('files-active-receipt-path').textContent !== path) $('files-active-receipt-path').textContent = path;
    const verification = record.result?.verification;
    let detail = '';
    if (record.error) detail = errorText(record.error);
    else if (progress && ['pending', 'running'].includes(record.state)) {
      const size = bytes(progress.bytes_transferred) + ' / ' + bytes(progress.total_bytes);
      detail = progress.phase === 'verifying' ? '正在校验 · ' + size : size;
    } else if (['unknown', 'interrupted'].includes(record.state)) detail = '请查看原传输记录并核对远端文件。';
    else if (record.state === 'succeeded') {
      if (['sha256', 'verified', 'sha256_verified'].includes(verification)) detail = 'SHA-256 校验通过';
      if (verification === 'not_performed') detail = 'SCP 未进行完整性校验';
    }
    if ($('files-active-receipt-detail').textContent !== detail) $('files-active-receipt-detail').textContent = detail;
    $('files-active-receipt-save').hidden = !ready;
    $('files-active-receipt-save').disabled = saving.has(latestReceipt.id);
  }
  async function refreshLatestReceipt() {
    const current = latestReceipt;
    if (!active || !current || !latestMatchesTarget() || !dashboard.hasToken()) return;
    const known = records.find(row => recordId(row) === current.id);
    if (known) {
      current.record = known;
      renderLatestReceipt();
    } else if (['pending', 'running', undefined].includes(current.record?.state)) {
      try {
        const row = await api('transfers/' + encodeURIComponent(current.id));
        if (latestReceipt === current && dashboard.hasToken() && recordId(row) === current.id) {
          current.record = row; renderLatestReceipt();
        }
      } catch { /* The original record remains addressable from the receipt. */ }
    }
  }
  let historyCursor = null, nextCursor = null, historyStack = [], historyPending = false;
  const historyPath = () => {
    const parts = [], query = ($('files-history-search')?.value || '').trim(), state = $('files-history-state')?.value;
    if (query) parts.push('query=' + encodeURIComponent(query));
    if (state) parts.push('state=' + encodeURIComponent(state));
    if (historyCursor != null) parts.push('cursor=' + encodeURIComponent(historyCursor));
    return 'transfers' + (parts.length ? '?' + parts.join('&') : '');
  };
  const historyRowSignatures = new WeakMap();
  function renderHistory() {
    const filtered = Boolean($('files-history-search').value.trim() || $('files-history-state').value);
    const signature = JSON.stringify([records, [...saving], Boolean(pending), submitting, filtered]);
    if (signature === historySignature) return; historySignature = signature;
    const container = $('files-history'), existing = new Map();
    let focus = null;
    for (const row of container.children) {
      if (row.dataset?.historyKey) existing.set(row.dataset.historyKey, row);
    }
    const next = [];
    if (!records.length) next.push(text('p', filtered ? '没有符合筛选条件的传输记录' : '暂无传输记录', 'empty'));
    for (const record of records) {
      const id = recordId(record), key = historyKey(record), old = existing.get(key);
      const signature = JSON.stringify([record, saving.has(id)]);
      if (old && historyRowSignatures.get(old) === signature) { next.push(old); continue; }
      if (old?.contains(document.activeElement)) focus = {key, tag: document.activeElement.tagName};
      const row = text('article', undefined, 'files-record'), top = text('div', undefined, 'row-top');
      row.dataset ||= {}; row.dataset.transferId = id; row.dataset.historyKey = key;
      historyRowSignatures.set(row, signature);
      top.append(text('h3', `${record.direction === 'upload' ? '上传到' : '下载自'} ${record.target || '设备'}`), text('span', labels[record.state] || record.state || '尚未确认', 'badge ' + (record.state === 'succeeded' ? 'good' : record.state === 'failed' ? 'bad' : record.state === 'unknown' ? 'warn' : '')));
      row.append(top, text('p', record.remote_path || record.name || '文件路径未记录', 'files-record-path'));
      row.append(text('p', `${record.source === 'developer_console' ? '网页发起' : 'CLI / Agent 发起'} · ${stamp(record.created_at || record.updated_at)} · ${id}`, 'small'));
      if (record.progress) {
        const progress = record.progress, value = text('progress');
        if (typeof progress.total_bytes === 'number' && progress.total_bytes > 0) { value.max = progress.total_bytes; value.value = Math.min(progress.bytes_transferred || 0, progress.total_bytes); }
        row.append(value, text('p', `${progress.phase === 'verifying' ? '正在校验' : '传输进度'} · ${bytes(progress.bytes_transferred)} / ${bytes(progress.total_bytes)}`, 'small'));
      }
      const result = record.result || {}, verification = result.verification;
      if (record.state === 'succeeded') {
        row.append(text('p', verification === 'sha256' || verification === 'verified' || verification === 'sha256_verified' ? 'SHA-256 校验通过。' : verification === 'not_performed' ? '传输完成；SCP 未进行完整性校验。' : '传输完成。校验信息见详情。', 'small'));
        if (record.direction === 'upload') row.append(text('p', '文件已传输，尚未执行部署或安装。', 'small'));
      }
      if (record.error) row.append(text('p', errorText(record.error), 'error-message'));
      if (record.state === 'unknown' || record.state === 'interrupted') row.append(text('p', '结果未确认。先核对远端文件和本记录，不会自动重传或覆盖。', 'advice'));
      const actions = text('div', undefined, 'actions');
      if (record.can_download) actions.append(button(saving.has(id) ? '正在保存…' : '保存到电脑', () => saveDownload(record), saving.has(id)));
      else if (record.direction === 'download' && record.source === 'developer_console' && record.state === 'succeeded') row.append(text('p', '本机暂存已清理或不可用，需要时重新确认下载。', 'small'));
      const details = text('details'); details.append(text('summary', '查看传输详情'), text('pre', JSON.stringify(record, null, 2)));
      details.open = Boolean(old?.querySelector('details')?.open); row.append(actions, details); next.push(row);
    }
    const retained = new Set(next);
    for (const row of [...container.children]) if (!retained.has(row)) row.remove();
    next.forEach((row, index) => {
      if (container.children[index] !== row) container.insertBefore(row, container.children[index] || null);
    });
    if (focus) {
      const row = next.find(item => item.dataset?.historyKey === focus.key);
      const action = row?.querySelector(focus.tag.toLowerCase());
      (action && !action.disabled ? action : row?.querySelector('summary'))?.focus({preventScroll: true});
    }
  }
  function refresh(poll = false) {
    if (refreshPromise) return refreshPromise;
    if (!dashboard.hasToken()) return Promise.resolve();
    refreshPromise = refreshNow(poll).finally(() => {
      refreshPromise = null;
      if (historyPending && dashboard.hasToken()) { historyPending = false; refresh(); }
    });
    return refreshPromise;
  }
  async function refreshNow(poll) {
    refreshing = true; controls();
    try {
      const path = historyPath();
      const [initial, history] = await Promise.all([poll && revision ? null : dashboard.api('admin'), api(path)]);
      if (!dashboard.hasToken() || path !== historyPath()) return;
      const next = initial || (history.config_revision === revision ? admin : await dashboard.api('admin'));
      if (!dashboard.hasToken() || path !== historyPath()) return;
      const current = admin.targets.find(item => item.name === selectedTarget);
      const replacement = next.targets.find(item => item.name === selectedTarget);
      const targetChanged = current?.target_generation !== replacement?.target_generation ||
        current?.target_config_fingerprint !== replacement?.target_config_fingerprint ||
        JSON.stringify(current?.file_endpoint) !== JSON.stringify(replacement?.file_endpoint);
      if (revision && selectedTarget && targetChanged) {
        generation += 1; browseGeneration += 1; browsing = false;
        resetOverwrite();
        clearListing('设备配置已更新，请重新核对设备并浏览目录。');
        notice('设备已变化，请重新核对当前文件通道和路径。', true);
      }
      admin = next; revision = next.revision || history.config_revision; records = history.transfers || [];
      fillTargets(); targetNote(); renderHistory(); renderLatestReceipt();
      if (revealTransfer && active && $('files-history-search').value === (revealTransfer.request_id || revealTransfer.id)) {
        const row = [...$('files-history').children].find(item => item.dataset?.transferId === revealTransfer.id ||
          (revealTransfer.request_id && item.dataset?.historyKey === 'request/' + revealTransfer.request_id));
        if (row) {
          row.querySelector('details').open = true;
          row.querySelector('summary').focus();
          revealTransfer = null;
        }
      }
      nextCursor = history.next_cursor ?? null;
      if ($('files-history-next')) $('files-history-next').hidden = nextCursor == null;
      if ($('files-history-prev')) $('files-history-prev').hidden = !historyStack.length;
      const note = records.length ? '第 ' + (historyStack.length + 1) + ' 页 · ' + records.length + ' 条' : '';
      if ($('files-history-note').textContent !== note) $('files-history-note').textContent = note;
      await refreshLatestReceipt();
    } catch (error) {
      if (active) $('files-history-note').textContent = '暂未更新 · ' + errorText(error);
    }
    finally { refreshing = false; controls(); }
  }
  function acceptTransfer(request, result) {
    const direction = request.direction;
    latestReceipt = {id: result.operation_id, target: request.target, remote_path: request.remote_path,
      generation: request.expected_target_generation, fingerprint: request.expected_target_config_fingerprint,
      record: {...result, direction}};
    if (request.request_id === submittedUploadDraft) clearFile();
    pending = null;
    submittedUploadDraft = null;
    rememberPending();
    renderLatestReceipt();
  }
  async function queryPending() {
    if (!pending || querying || submitting || !dashboard.hasToken()) return;
    const original = pending; querying = true; controls();
    try {
      const result = await api('requests/' + encodeURIComponent(original.request_id));
      if (pending !== original || !dashboard.hasToken()) return;
      if (result.operation_id) { acceptTransfer(original, result); notice('已找到原传输记录：' + result.operation_id); await refresh(); }
      else if (result.state === 'failed') { pending = null; if (result.error?.code === 'file_cache_expired' || result.error?.code === 'source_changed') staged = null; rememberPending(); notice('原请求未执行：' + errorText(result.error || {}) + ' 核对后可以重新确认提交。', true); await refresh(); }
      else notice('原请求仍未确认，请稍后继续查询。未重新提交传输。', true);
    } catch (error) { if (pending === original) notice('原请求尚未确认：' + errorText(error) + ' 请继续查询，未重新提交。', true); }
    finally { querying = false; controls(); }
  }
  async function startTransfer(body) {
    submittedUploadDraft = body.direction === 'upload' ? body.request_id : null;
    pending = {request_id: body.request_id, target: body.target, direction: body.direction, remote_path: body.remote_path,
      expected_target_generation: body.expected_target_generation, expected_target_config_fingerprint: body.expected_target_config_fingerprint};
    rememberPending();
    try {
      const result = await api('transfers', 'POST', body);
      if (result.operation_id) { acceptTransfer(body, result); return result; }
      if (result.state === 'failed') { pending = null; rememberPending(); const error = new Error(errorText(result.error || {})); error.code = result.error?.code; throw error; }
      throw new Error('未收到传输编号，请查询原请求。');
    } catch (error) {
      // Validation responses are definite rejections; uncertain transport failures keep the original ID.
      if (['revision_conflict', 'config_conflict', 'target_binding_changed', 'target_not_found', 'invalid_params', 'invalid_path', 'unknown_target', 'upload_not_found', 'cache_full', 'file_cache_full', 'file_cache_expired', 'file_too_large'].includes(error.code)) { pending = null; if (error.code === 'file_cache_expired') staged = null; rememberPending(); }
      throw error;
    }
  }
  async function submit(direction, remotePath) {
    if (submitting || pending || !dashboard.hasToken()) return;
    const target = selectedTarget, context = generation, file = currentFile, expectedRevision = revision;
    try {
      const reviewed = admin.targets.find(item => item.name === target);
      if (!reviewed?.file_endpoint?.available) throw new Error('请选择已配置文件通道的设备。');
      const {target_generation, target_config_fingerprint} = reviewed;
      pathValue(remotePath);
      if (!expectedRevision || !target_generation || !target_config_fingerprint) throw new Error('设备身份尚未读取，请先刷新记录。');
      const stillCurrent = () => {
        const current = admin.targets.find(item => item.name === target);
        return context === generation && selectedTarget === target && expectedRevision === revision && dashboard.hasToken() &&
          current?.target_generation === target_generation && current?.target_config_fingerprint === target_config_fingerprint;
      };
      if (direction === 'upload' && !file) throw new Error('请先选择一个本地文件。');
      const overwrite = direction === 'upload' && $('files-overwrite').checked;
      const protocol = $('files-protocol').value;
      submitting = true; controls(); renderHistory();
      if (direction === 'upload' || protocol === 'scp') {
        const message = `${direction === 'upload' ? '上传到设备' : '从设备下载'}：${target}\n文件通道：${endpoint(target)}\n远端路径：${remotePath}${direction === 'upload' ? '\n本地文件：' + file.name + ' · ' + bytes(file.size) : ''}\n${overwrite ? '允许替换该路径的同名文件。' : direction === 'upload' ? '遇到同名文件会停止，不覆盖。' : '先取回到本机缓存，成功后可保存到电脑。'}${protocol === 'scp' ? '\n旧版 SCP 不提供 SHA-256 完整性校验。' : ''}`;
        if (!await dashboard.confirm(message, {title: overwrite ? '确认覆盖并上传' : direction === 'upload' ? '确认上传文件' : '确认下载文件', acceptLabel: overwrite ? '覆盖并上传' : direction === 'upload' ? '开始上传' : '开始下载'})) return;
      }
      if (!stillCurrent()) { notice('设备、路径或配置已变化，本次未提交。请核对后重新确认。', true); return; }
      const body = {request_id: identifier(), target, direction, remote_path: remotePath, overwrite, protocol,
        expected_revision: expectedRevision, expected_target_generation: target_generation,
        expected_target_config_fingerprint: target_config_fingerprint};
      if (direction === 'upload') {
        if (!staged) {
          const controller = stagingController = new AbortController();
          $('files-staging').hidden = false; $('files-stage-progress').value = 0;
          $('files-stage-note').textContent = '尚未发送到设备。';
          controls();
          staged = await dashboard.upload('files/uploads', file, (loaded, total) => {
            if (context !== generation) return;
            if (total) $('files-stage-progress').value = Math.min(100, loaded / total * 100);
            $('files-stage-note').textContent = `暂存到本机 · ${bytes(loaded)}${total ? ' / ' + bytes(total) : ''} · 尚未发送到设备`;
          }, controller.signal);
          if (controller.signal.aborted) {
            notice('已取消上传。所选文件仍在，可重新上传。');
            return;
          }
          stagingController = null;
          $('files-staging').hidden = true; controls();
        }
        if (!stillCurrent()) { notice('设备、路径或配置已变化，文件仅暂存到本机，未提交到设备。请核对后重新确认。', true); return; }
        body.upload_id = staged.upload_id;
      }
      await startTransfer(body);
      await refresh();
    } catch (error) {
      if (stagingController?.signal.aborted) notice('已取消上传。所选文件仍在，可重新上传。');
      else notice(errorText(error) + (pending ? ' 请点击“查询原请求”，不要重复提交。' : ''), true);
      if (['revision_conflict', 'config_conflict', 'target_binding_changed', 'target_not_found'].includes(error.code)) await refresh();
    } finally {
      stagingController = null; submitting = false;
      $('files-staging').hidden = true; controls(); renderHistory();
    }
  }
  const submitDownload = (path) => submit('download', path);
  async function saveDownload(record) {
    const id = recordId(record); if (!dashboard.hasToken() || saving.has(id)) return;
    saving.add(id); renderHistory(); renderLatestReceipt();
    try {
      const blob = await dashboard.download('files/transfers/' + encodeURIComponent(id) + '/content');
      if (!dashboard.hasToken()) return;
      const url = URL.createObjectURL(blob), link = text('a'); link.href = url;
      link.download = String(record.name || record.remote_path?.split('/').pop() || 'download').replace(/[\x00-\x1f/\\]/g, '_');
      document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 60000);
      notice('已交给浏览器保存，请查看浏览器下载列表。');
    } catch (error) { notice(errorText(error), true); }
    finally { saving.delete(id); renderHistory(); renderLatestReceipt(); }
  }

  $('files-configure-channel').addEventListener('click', () => {
    if (selectedTarget) document.dispatchEvent(new CustomEvent('rmg:edit-target', {detail: selectedTarget}));
  });
  $('files-target').addEventListener('change', () => selectTarget($('files-target').value));
  function reflectProtocol() {
    const value = $('files-protocol').value;
    for (const choice of protocolButtons) choice.setAttribute('aria-pressed', String(choice.dataset.fileProtocol === value));
    $('files-protocol-note').textContent = value === 'scp' ? '旧版 SCP 不校验文件完整性' : '校验 SHA-256';
  }
  for (const choice of protocolButtons) choice.addEventListener('click', () => {
    const protocol = $('files-protocol');
    if (protocol.disabled || protocol.value === choice.dataset.fileProtocol) return;
    protocol.value = choice.dataset.fileProtocol;
    protocol.dispatchEvent(new Event('change'));
  });
  $('files-path').addEventListener('input', () => {
    generation += 1; browseGeneration += 1; browsing = false;
    const note = renderedPath ? '当前显示 ' + renderedPath + ' · 按回车打开新目录' : '按回车打开目录。';
    if ($('files-list-note').textContent !== note) $('files-list-note').textContent = note;
    defaultDestination(); controls();
  });
  for (const id of ['files-destination', 'files-overwrite', 'files-protocol', 'files-download-path']) {
    for (const event of ['input', 'change']) $(id).addEventListener(event, () => {
      generation += 1;
      if (id === 'files-destination') { autoDestination = false; resetOverwrite(); }
      if (id === 'files-protocol' || id === 'files-overwrite') submittedUploadDraft = null;
      if (id === 'files-protocol' && protocolButtons.length) reflectProtocol();
    });
  }
  $('files-browse-form').addEventListener('submit', (event) => { event.preventDefault(); browse($('files-path').value.trim()); });
  $('files-up').addEventListener('click', () => { if (!$('files-up').disabled && parentPath) browse(parentPath); });
  $('files-tmp').addEventListener('click', () => { if (!$('files-tmp').disabled) browse('/tmp'); });
  $('files-input').addEventListener('change', () => selectFile($('files-input').files));
  $('files-clear').addEventListener('click', clearFile);
  for (const event of ['dragenter', 'dragover']) $('files-dropzone').addEventListener(event, (e) => { e.preventDefault(); $('files-dropzone').classList.add('dragging'); });
  for (const event of ['dragleave', 'drop']) $('files-dropzone').addEventListener(event, (e) => {
    e.preventDefault(); $('files-dropzone').classList.remove('dragging');
    if (event !== 'drop' || submitting) return;
    if (Array.from(e.dataTransfer?.items || []).some((item) => item.webkitGetAsEntry?.()?.isDirectory)) { clearFile(); notice('目录请先打包为一个文件，再拖入上传。', true); return; }
    selectFile(e.dataTransfer?.files);
  });
  $('files-upload-form').addEventListener('submit', (event) => { event.preventDefault(); submit('upload', $('files-destination').value.trim()); });
  $('files-stage-cancel').addEventListener('click', () => { stagingController?.abort(); controls(); });
  $('files-download-form').addEventListener('submit', (event) => { event.preventDefault(); submitDownload($('files-download-path').value.trim()); });
  $('files-active-receipt-save').addEventListener('click', () => {
    if (latestMatchesTarget() && latestReceipt.record.can_download) saveDownload(latestReceipt.record);
  });
  function refreshHistory() { if (refreshPromise) historyPending = true; return refresh(); }
  function searchHistory() {
    for (const choice of historyStateButtons) choice.setAttribute('aria-pressed', String(choice.dataset.fileState === $('files-history-state').value));
    historyStack = []; historyCursor = nextCursor = null; return refreshHistory();
  }
  for (const choice of historyStateButtons) choice.addEventListener('click', () => {
    if ($('files-history-state').value === choice.dataset.fileState) return;
    $('files-history-state').value = choice.dataset.fileState;
    searchHistory();
  });
  document.addEventListener('rmg:transfer-history', event => {
    if (!active || !event.detail?.id) return;
    revealTransfer = event.detail;
    $('files-history-state').value = '';
    $('files-history-search').value = revealTransfer.request_id || revealTransfer.id;
    searchHistory();
  });
  $('files-history-search')?.addEventListener('input', () => { revealTransfer = null; return searchHistory(); });
  $('files-history-state')?.addEventListener('change', searchHistory);
  $('files-history-next')?.addEventListener('click', () => {
    if (nextCursor == null) return;
    historyStack.push(historyCursor); historyCursor = nextCursor; nextCursor = null; return refreshHistory();
  });
  $('files-history-prev')?.addEventListener('click', () => {
    if (!historyStack.length) return;
    historyCursor = historyStack.pop(); nextCursor = null; return refreshHistory();
  });
  $('files-refresh').addEventListener('click', refreshHistory);
  $('files-query').addEventListener('click', queryPending);
  $('files-active-receipt-details').addEventListener('click', () => {
    if (latestMatchesTarget()) document.dispatchEvent(new CustomEvent('rmg:transfer-history', {detail: {id: latestReceipt.id}}));
  });
  $('files-release-pending').addEventListener('click', async () => {
    if (!pending || submitting || querying || !dashboard.hasToken()) return;
    const original = pending;
    if (!await dashboard.confirm(`设备：${original.target}\n远端路径：${original.remote_path}\n原请求：${original.request_id}\n请先核对远端文件和传输记录。原传输可能仍在进行；解除只清除此网页的待确认标记，不取消、不重新发送原传输。确认已核实并继续？`, {title: '人工解除待确认', acceptLabel: '已核实，解除标记'})) return;
    if (pending !== original || !dashboard.hasToken()) return;
    pending = null; rememberPending(); notice('已解除本页待确认标记。未取消或重发原传输；原记录仍保留。');
  });
  $('files-cleanup').addEventListener('click', async () => {
    if (submitting || !dashboard.hasToken()) return;
    if (!await dashboard.confirm('清理已完成和未使用的本机暂存文件。活动传输与远端文件不会被删除，历史记录仍保留；已清理的下载需要重新取回。', {title: '清理本机暂存', acceptLabel: '清理暂存'})) return;
    if (submitting || !dashboard.hasToken()) return;
    try { await api('cleanup', 'POST'); staged = null; notice('本机非活动暂存已清理；远端文件和传输记录保留。'); await refresh(); }
    catch (error) { notice(errorText(error), true); }
  });
  document.addEventListener('rmg:view-changed', (event) => {
    const view = event.detail?.view || event.detail; active = view === 'files';
    if (!active) { revealTransfer = null; targetIntent += 1; }
    else refresh();
  });
  document.addEventListener('rmg:files-select', async (event) => {
    mayPickDefault = false;
    const intent = ++targetIntent;
    await refresh();
    if (intent === targetIntent && dashboard.hasToken() && active) selectTarget(admin.targets.some((item) => item.name === event.detail) ? event.detail : '');
  });
  const hasDraft = () => Boolean(currentFile && (!pending || submittedUploadDraft !== pending.request_id));
  document.addEventListener('rmg:check-console-lock', (event) => { event.detail.dirty ||= hasDraft(); });
  window.addEventListener('beforeunload', (event) => {
    if (!dashboard.isLocking?.() && hasDraft()) { event.preventDefault(); event.returnValue = ''; }
  });
  document.addEventListener('rmg:console-lock', () => {
    stagingController?.abort();
    latestReceipt = null;
    renderLatestReceipt();
    browseGeneration += 1; clearFile();
  });
  rememberPending();
  if (document.querySelector('[data-page="files"]')?.hidden === false) { active = true; refresh(); }
  setInterval(() => { if (active && !document.hidden) refresh(true); }, 3000);
})();
