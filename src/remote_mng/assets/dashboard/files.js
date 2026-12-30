"use strict";

/* Browser files are staged in the manager; each remote transfer has its own receipt. */
(() => {
  const $ = id => document.getElementById(id);
  const dashboard = window.rmgDashboard, dialog = $('files-dialog');
  if (!dashboard || !dialog) return;

  const MAX_BYTES = 512 * 1024 * 1024, pendingKey = 'remote-mng.files.pending';
  const labels = {running:'正在传输', queued:'等待传输', pending:'正在提交', succeeded:'传输完成',
    waiting:'等待处理同名文件', failed:'传输失败', unknown:'结果待确认', interrupted:'传输中断', cancelled:'已取消'};
  const directions = {upload:'上传到设备',download:'从设备下载',relay:'设备间互传'};
  const working = record => ['queued','pending','running'].includes(record?.state);
  const api = (path, method = 'GET', body = {}) => dashboard.api('files/' + path, method, body);
  const recordId = record => record?.operation_id || record?.id;
  const receiptKey = record => record?.request_id || recordId(record);
  const requestPath = id => 'requests/' + encodeURIComponent(id);
  const operationPath = id => 'transfers/' + encodeURIComponent(id);
  const newId = () => 'ui-file-' + (typeof crypto.randomUUID === 'function' ? crypto.randomUUID() :
    Array.from(crypto.getRandomValues(new Uint8Array(24)), v => v.toString(16).padStart(2, '0')).join(''));
  const bytes = n => typeof n !== 'number' ? '—' : n < 1024 ? n + ' B' :
    n < 1048576 ? (n / 1024).toFixed(1) + ' KiB' : (n / 1048576).toFixed(1) + ' MiB';
  const targetErrors = ['config_conflict','revision_conflict','target_binding_changed','target_not_found','unknown_target'];
  const repairs = {action_denied:'检查设备设置',transfer_endpoint_required:'配置文件通道',credential_missing:'补填登录信息',
    authentication_failed:'更新登录信息',login_required:'补填登录信息',
    credential_locked:'解锁登录信息',vault_locked:'解锁登录信息',host_key_untrusted:'核对 SSH 指纹',
    host_key_changed:'核对 SSH 指纹',host_key_mismatch:'核对 SSH 指纹'};
  const definite = new Set([...targetErrors, ...Object.keys(repairs), 'invalid_path','invalid_params','invalid_request_id',
    'upload_not_found','cache_full','file_cache_full','file_cache_expired','file_too_large','source_changed','already_exists',
    'permission_denied','unsupported']);
  const drafts = new Map(), pending = new Map(), saving = new Set();
  const directionButtons = [...dialog.querySelectorAll('[data-files-direction]')];
  const protocolButtons = [...dialog.querySelectorAll('[data-file-protocol]')];
  let view = null, opener = null, restoreFocus = null;
  // Keep the user's focus and scroll position when selecting from a long listing.
  let listingView = null;
  const reveal = (id, kind = 'content') => window.rmgMotion?.reveal($(id), kind);
  const text = (tag, value, css) => {
    const node = document.createElement(tag);
    if (value !== undefined) node.textContent = value;
    if (css) node.className = css;
    return node;
  };
  const button = (label, action) => {
    const node = text('button', label, 'quiet');
    node.type = 'button'; node.addEventListener('click', action);
    return node;
  };
  const setText = (id, value) => { const node = $(id); if (node.textContent !== value) node.textContent = value; };
  const setInput = (id, value) => { const node = $(id); if (node.value !== value) node.value = value; };

  try {
    const stored = JSON.parse(sessionStorage.getItem(pendingKey) || 'null');
    for (const request of Array.isArray(stored) ? stored : [stored]) {
      if (typeof request?.target === 'string' && /^ui-file-[A-Za-z0-9-]+$/.test(request.request_id))
        pending.set(request.request_id, request);
    }
  } catch { /* Pending requests in this page remain recoverable in memory. */ }
  function remember(request, keep) {
    if (keep) pending.set(request.request_id, request);
    else pending.delete(request.request_id);
    try {
      if (pending.size) sessionStorage.setItem(pendingKey, JSON.stringify([...pending.values()]));
      else sessionStorage.removeItem(pendingKey);
    } catch { /* Keep the in-memory receipt. */ }
  }
  const pendingFor = draft => draft.info && [...pending.values()].find(request => {
    const origin = request.source_target || request.target;
    const generation = request.expected_source_generation || request.expected_target_generation;
    return origin === draft.target && (!generation || generation === draft.info.target_generation);
  });

  const listingRequest = (device,path,remember = false) => ({target:device.name,path,remember,
    expected_target_generation:device.target_generation,expected_target_config_fingerprint:device.target_config_fingerprint});
  const sourceLocation = request => (request.source_target || request.target) + ':' +
    (request.source_remote_path || request.remote_path || '');
  const targetLocation = request => request.target + ':' + (request.remote_path || '');
  const relayPhases = {reading:'正在读取来源文件', sending:'正在发送到接收设备', verifying:'正在校验文件'};
  const relayMode = draft => draft.direction === 'relay';
  const completedRelay = record => record?.direction === 'relay' && record.state === 'succeeded';
  const relayUnconfirmed = record => record?.direction === 'relay' && ['unknown','interrupted'].includes(record.state);
  const inFlight = record => working(record) || record?.state === 'waiting';
  const entryPath = (dir, name) => dir.replace(/\/+$/, '') + '/' + name;
  const canTransfer = item => Boolean(item?.target_generation && item.target_config_fingerprint &&
    item.binding_state !== 'unavailable' && item.file_endpoint?.available &&
    (!item.config?.allowed_actions || item.config.allowed_actions.includes('transfer')));

  function newDraft(target) {
    return {target, file:null, staged:null, folder:'/tmp', downloadPath:'', browsePath:'/tmp', direction:'browse',
      protocol:'sftp', renaming:false, rename:'', browseOpen:true, edit:0, browseRead:0, progress:0,
      relay:{peer:null, path:'/', read:0, query:'', listing:null}};
  }
  const activeDraft = () => dialog.open && view?.mode === 'transfer' ? view.draft : null;
  const visible = draft => activeDraft() === draft;
  // The table switches to stacked rows at this breakpoint. Keep a keyboard
  // user's current row in the viewport without moving focus or the outer page.
  window.matchMedia?.('(max-width: 560px)')?.addEventListener?.('change', () => {
    const focus = document.activeElement;
    if (activeDraft() && $('files-entries').contains(focus)) {
      focus.scrollIntoView({block:'nearest',inline:'nearest',behavior:'instant'});
    }
  });

  function notice(value = '', bad = false) {
    const node = $('files-notice');
    const changed = node.textContent !== value || node.hidden;
    node.hidden = !value; node.className = 'notice' + (bad ? ' bad' : '');
    node.setAttribute('role', bad ? 'alert' : 'status'); setText('files-notice', value);
    if (value && changed) reveal('files-notice','status');
  }
  function errorText(error) {
    if (error?.code === 'unsupported' && error.details?.diagnostic?.stage === 'sftp') return '设备未接受 SFTP 请求，可指定独立的文件通道。';
    const hints = {target_binding_changed:'设备身份已变化，请重新从设备打开传文件。',
      config_conflict:'设备配置已变化，请核对后重新提交。',revision_conflict:'设备配置已变化，请核对后重新提交。',
      unknown_target:'设备已被移除。可从任务查看原传输。',target_not_found:'设备已被移除。可从任务查看原传输。',
      credential_missing:'需要补填文件通道的登录信息。',login_required:'需要补填文件通道的登录信息。',credential_locked:'文件通道的登录信息已锁定。',
      authentication_failed:'设备未接受文件通道的登录信息，请更新后重试。',
      vault_locked:'文件通道的登录信息已锁定。',host_key_untrusted:'请先核对并保存文件通道的 SSH 指纹。',
      host_key_changed:'SSH 指纹已变化，请核对设备后更新。',host_key_mismatch:'SSH 指纹已变化，请核对设备后更新。',
      already_exists:'设备上已有同名文件。',file_too_large:'文件超过 512 MiB 的上限。',
      upload_not_found:'所选文件的本机暂存已失效，可重新提交暂存。',source_changed:'本机暂存已变化，可重新提交暂存。',
      cache_full:'本机暂存空间不足。',file_cache_full:'本机暂存空间不足。',file_cache_expired:'本机暂存已过期，可重新取回或上传。',
      transfer_endpoint_required:'请先配置此设备的 SSH 文件通道。',action_denied:'设备设置未允许文件传输。',
      permission_denied:'文件通道的账号无权访问此路径，请核对权限或选择其他位置。'};
    return hints[error?.code] || error?.message || '操作未完成，请查看原记录。';
  }
  const validPath = path => typeof path === 'string' && path.startsWith('/') && path.length <= 4096 &&
    !/[\x00-\x1f\x7f]/.test(path) && !path.split('/').includes('..');
  const validName = name => Boolean(name) && name.length <= 255 && !['.','..'].includes(name) &&
    !/[\x00-\x1f\x7f/\\]/.test(name);
  const uploadName = draft => draft.renaming ? draft.rename : draft.file?.name || '';
  const uploadPath = draft => draft.folder.trim().replace(/\/+$/, '') + '/' + uploadName(draft);
  const cacheFull = error => ['cache_full','file_cache_full'].includes(error?.code);
  const stageInvalid = error => ['source_changed','file_cache_expired','upload_not_found'].includes(error?.code);
  const blocked = draft => draft.busy || Boolean(pendingFor(draft)) || inFlight(draft.receipt?.record);
  function changed(draft) {
    draft.edit++; draft.collision = draft.problem = null;
    if (visible(draft)) notice();
  }

  const missingKey = error => error?.code === 'credential_missing' &&
    error.details?.diagnostic?.recovery_actions?.includes('inspect_client_keys_path');
  function externalLogin(info,error) {
    if (!info || !["credential_missing","authentication_failed","login_required"].includes(error?.code)) return false;
    const route = error.details?.diagnostic?.route || error.details?.route;
    return dashboard.canPromptFilePassword?.(info,route) === false;
  }
  const keyOwners = {login:'终端与文件通道', transfer:'文件账号', jump:'跳板机', 'transfer.jump':'文件跳板机'};
  function keyIssue(info, error, directory, read) {
    if (!missingKey(error)) return;
    const route = error.details.diagnostic.route || error.details.route || 'target';
    const slot = ['jump','transfer.jump'].includes(route) ? 'jump' : ['target','transfer'].includes(route) ? 'target' : '';
    const source = info?.file_key_endpoints?.[slot], index = error.details.client_key_index;
    if (!Object.hasOwn(keyOwners,source) || !Number.isSafeInteger(index)) return;
    const path = source === 'login' ? [] : source.split('.');
    const keys = path.reduce((cfg,field) => cfg?.[field], info.config)?.client_keys;
    if (!Array.isArray(keys) || !keys[index]) return;
    return {source,keys,index,path,info,error,directory,read};
  }
  function channel(draft) {
    if (view.keyIssue && (view.keyIssue.read !== draft.browseRead || view.keyIssue.info !== draft.info ||
        view.keyIssue.error !== draft.problem || draft.direction !== 'browse')) {
      if (draft.problem === view.keyIssue.error) draft.problem = null;
      view.keyIssue = null;
      setInput('files-key-path','');
    }
    const endpoint = draft.info?.file_endpoint;
    const problem = endpoint?.available && !canTransfer(draft.info) ? {code:'action_denied'}
      : endpoint && !endpoint.available ?
        {code:endpoint.reason === 'unsupported' ? 'transfer_endpoint_required' : endpoint.reason,
          message:'此设备的文件通道不可用。'} : draft.problem;
    const repairTarget = problem?.details?.target || draft.target;
    const info = draft.target === repairTarget ? draft.info : draft.targets?.find(item => item.name === repairTarget);
    const issue = view.keyIssue;
    if (issue && $('files-key-field').hidden) {
      setText('files-key-name',keyOwners[issue.source] + ' · 私钥文件路径');
      setInput('files-key-path',issue.keys[issue.index]);
    }
    $('files-key-field').hidden = !issue;
    $('files-key-path').disabled = blocked(draft);
    const external = externalLogin(info,problem);
    const repair = external ? '检查登录设置' : info && (problem?.code === 'unsupported' && problem.details?.diagnostic?.stage === 'sftp'
      ? '配置文件通道' : repairs[problem?.code]);
    const showProblem = problem !== draft.receipt?.record.error && (repair || endpoint?.available === false);
    const note = !showProblem ? '' : missingKey(problem) ? '找不到文件通道使用的 SSH 密钥文件，请检查本机路径。' :
      external ? '请核对文件通道的密钥、环境变量或其他登录设置。' : errorText(problem);
    setText('files-target-note', view.loading ? '正在读取设备配置…' : note);
    const action = $('files-configure-channel');
    action.hidden = view.loading || !(repair || cacheFull(problem));
    action.disabled = Boolean(issue && blocked(draft));
    if (!action.hidden) action.textContent = issue ? (draft.busy ? '保存中…' : '保存路径并重连') : repair || '清理本机暂存';
    action.dataset.code = problem?.code || '';
    action.dataset.target = repairTarget;
  }
  const saveTask = button('保存为常用任务', () => {
    const record = view?.mode === 'record' ? view.record : view?.draft?.receipt?.record;
    if (!dashboard.hasToken() || !record || saveTask.hidden || view?.draft?.busy || view?.draft?.staging) return;
    const id = recordId(record);
    closeDrawer();
    void window.rmgWorkbench.preview([id], opener);
  });
  saveTask.id = 'files-save-task';
  saveTask.hidden = true;
  saveTask.setAttribute('aria-haspopup', 'dialog');
  $('files-receipt-actions').append(saveTask);
  function renderReceipt(receipt, readonly = false) {
    const record = receipt?.record;
    const box = $('files-active-receipt'), complete = completedRelay(record);
    const statusChanged = box.hidden || box.dataset.state !== record?.state;
    box.hidden = !record;
    $('files-device-name').hidden = complete;
    if (!record) { setText('files-heading',readonly ? '传输详情' : '传文件'); return; }
    const id = recordId(record);
    box.dataset.state = record.state;
    box.dataset.transferId = id || '';
    box.dataset.phase = record.progress?.phase || '';
    box.dataset.direction = record.direction || '';
    box.dataset.relayComplete = String(complete);
    const relay = record.direction === 'relay', waiting = relay && record.state === 'waiting' && record.conflict?.id;
    const ready = record.direction === 'download' && record.state === 'succeeded' && record.can_download;
    const progress = record.progress, result = record.result || {};
    saveTask.hidden = !(id && window.rmgWorkbench?.preview && ['relay', 'upload'].includes(record.direction) &&
      record.state === 'succeeded' && result.verification === 'sha256' && (result.total_files ?? 1) === 1 &&
      /^[0-9a-f]{64}$/i.test(result.sha256 || ''));
    saveTask.disabled = Boolean(view?.draft?.busy || view?.draft?.staging);
    const success = result.skipped_files > 0 ? record.target + ' 已有相同文件' : '已发送到 ' + record.target;
    setText('files-active-receipt-status', ready ? '已取回，可保存到电脑' : complete ? success : labels[record.state] || '已提交');
    setText('files-active-receipt-path', complete ? '' : relay ? '来源  ' + sourceLocation(record) + '\n接收位置  ' + targetLocation(record) :
      [directions[record.direction],record.remote_path].filter(Boolean).join(' · '));
    $('files-relay-check').hidden = $('files-relay-summary').hidden = !complete;
    if (complete) {
      const location = record.remote_path || '', split = location.lastIndexOf('/');
      setText('files-relay-filename', location.slice(split + 1));
      setText('files-relay-origin', [record.source_target && '来自 ' + record.source_target,
        Number.isFinite(result.bytes) && bytes(result.bytes)].filter(Boolean).join(' · '));
      setText('files-relay-directory', location.slice(0, split) || '/');
    }
    const meter = $('files-relay-progress');
    meter.hidden = !relay || !working(record);
    if (!meter.hidden && progress?.total_bytes > 0 && typeof progress.bytes_transferred === 'number')
      meter.value = Math.max(0, Math.min(100, progress.bytes_transferred / progress.total_bytes * 100));
    else meter.removeAttribute('value');
    let detail = '';
    if (record.error) detail = errorText(record.error);
    else if (relay && working(record)) {
      const amount = typeof progress?.bytes_transferred === 'number' ? bytes(progress.bytes_transferred) +
        (typeof progress.total_bytes === 'number' ? ' / ' + bytes(progress.total_bytes) : '') : '';
      detail = [relayPhases[progress?.phase] || '正在准备传输',amount].filter(Boolean).join(' · ');
    }
    else if (progress && working(record)) {
      const size = bytes(progress.bytes_transferred) + ' / ' + bytes(progress.total_bytes);
      detail = progress.phase === 'verifying' ? '正在校验 · ' + size : size;
    } else if (['unknown','interrupted'].includes(record.state)) detail = '请核对原传输记录和设备上的文件。';
    else if (record.cache_expired) detail = '下载暂存已过期，需从设备重新取回。';
    else if (record.state === 'succeeded') {
      if (['sha256','verified','sha256_verified'].includes(result.verification) || result.sha256) detail = '文件校验通过';
      else if (result.verification === 'not_performed') detail = '文件完整性未校验';
    }
    setText('files-active-receipt-detail', detail);
    const technical = {
      source: record.source_remote_path && sourceLocation(record),
      destination: record.remote_path && targetLocation(record),
      protocol: result.protocol?.toUpperCase(),
      checksum: result.sha256,
      'operation-id': record.operation_id,
      'request-id': record.request_id,
    };
    const key = receiptKey(record);
    const hasDetails = Boolean(key) && (readonly || complete) && Object.values(technical).some(Boolean);
    const detailsPage = hasDetails && view?.receiptDetails === key;
    setText('files-heading', detailsPage ? '传输详情' : complete ? '传输结果' : readonly ? '传输详情' : '传文件');
    $('files-receipt-summary').hidden = $('files-receipt-actions').hidden = detailsPage;
    $('files-receipt-technical').hidden = !detailsPage;
    $('files-receipt-technical-open').hidden = !hasDetails;
    if (detailsPage) {
      setText('files-receipt-destination-label',relay ? '接收文件' : '设备文件');
      for (const [field,value] of Object.entries(technical)) {
        const row = 'files-receipt-' + field;
        $(row).parentElement.hidden = !value;
        setText(row,value || '');
      }
    }
    const conflict = $('files-relay-conflict');
    conflict.hidden = !waiting;
    setText('files-relay-conflict', waiting ?
      '接收位置已有同名文件。保留两份会为新文件改名。覆盖将替换现有文件，无法撤销。' : '');
    $('files-relay-keep').hidden = $('files-relay-overwrite').hidden = !waiting;
    $('files-relay-cancel').hidden = !relay || !inFlight(record);
    $('files-relay-retry').hidden = !relay || record.state !== 'failed' || !Number.isInteger(record.retryable?.attempt);
    $('files-relay-result-back').hidden = !relay || readonly || inFlight(record) ||
      (relayUnconfirmed(record) && pending.has(record.request_id));
    setText('files-relay-result-back', complete ? '继续传文件' : '返回文件');
    $('files-relay-result-back').classList.toggle('quiet', !complete);
    for (const key of ['keep','overwrite','cancel','retry'])
      $('files-relay-' + key).disabled = Boolean(receipt?.requesting);
    $('files-active-receipt-save').hidden = !ready;
    $('files-active-receipt-save').disabled = saving.has(id);
    $('files-active-receipt-details').hidden = readonly || complete || !record.operation_id && !record.request_id;
    if (statusChanged && !detailsPage) {
      reveal('files-active-receipt-status','status');
      if (complete) reveal('files-relay-check','status');
    }
  }
  function renderConflict(draft) {
    const box = $('files-upload-conflict'), collision = draft.collision;
    box.hidden = !collision;
    if (!collision) { box.replaceChildren(); return; }
    if (box.dataset.requestId !== collision.request.request_id || !box.childElementCount) {
      box.dataset.requestId = collision.request.request_id;
      const rename = button('改名上传', () => {
        draft.rename = uploadName(draft); draft.renaming = true;
        render(draft); $('files-upload-name').focus(); $('files-upload-name').select();
      });
      rename.id = 'files-rename-on-conflict';
      const replace = button('覆盖并上传', () => submit(draft,'upload',uploadPath(draft),collision));
      replace.id = 'files-overwrite-on-conflict'; replace.classList.add('danger');
      const actions = text('div', undefined, 'actions'); actions.append(rename, replace);
      box.replaceChildren(text('p','已有同名文件。可换个名字，或确认替换设备上的文件。'), actions);
    }
    for (const item of box.querySelectorAll('button')) item.disabled = blocked(draft);
  }
  function render(draft) {
    if (!visible(draft)) return;
    const available = !view.loading && canTransfer(draft.info);
    const writing = !available || draft.busy || !dashboard.hasToken();
    const request = pendingFor(draft);
    const pendingVisible = request && (!draft.receipt?.record.operation_id ||
      draft.receipt.request?.request_id !== request.request_id || relayUnconfirmed(draft.receipt.record));
    const inactive = writing || blocked(draft);
    const pickingDirectory = draft.browseOpen && draft.protocol === 'sftp' && ['upload','download'].includes(draft.direction);
    channel(draft);
    $('files-workspace').hidden = !available || completedRelay(draft.receipt?.record);
    $('files-protocol-group').hidden = !available || relayMode(draft) || pickingDirectory ||
      (draft.direction === 'browse' && draft.protocol === 'sftp' && draft.problem?.code !== 'unsupported');
    $('files-upload-panel').hidden = draft.direction !== 'upload' || pickingDirectory;
    $('files-download-panel').hidden = draft.direction !== 'download' || pickingDirectory;
    for (const choice of directionButtons) choice.setAttribute('aria-pressed', String(choice.dataset.filesDirection === draft.direction));
    for (const choice of protocolButtons) choice.setAttribute('aria-pressed', String(choice.dataset.fileProtocol === draft.protocol));
    window.rmgMotion?.segment?.(protocolButtons[0]?.parentElement);
    for (const item of [...directionButtons,...protocolButtons]) item.disabled = writing;
    for (const choice of directionButtons) {
      const direction = choice.dataset.filesDirection;
      choice.hidden = !available || relayMode(draft) || pickingDirectory ||
        direction === draft.direction || direction === 'download' && draft.direction === 'upload';
    }
    setText('files-protocol-note', draft.protocol === 'scp' ? '旧版 SCP 不校验文件完整性，需直接填写路径。' : 'SFTP 支持浏览目录和校验文件。');
    $('files-protocol-note').classList.toggle('warn',draft.protocol === 'scp');
    setInput('files-protocol',draft.protocol); setInput('files-destination',draft.folder); setInput('files-upload-name',draft.rename);
    setInput('files-download-path',draft.downloadPath); setInput('files-path',draft.browsePath);
    if (!draft.file) $('files-input').value = '';
    $('files-clear').hidden = !draft.file;
    $('files-upload-name-field').hidden = !draft.file || !draft.renaming;
    setText('files-selected', draft.file ? draft.file.name + ' · ' + bytes(draft.file.size) : '');
    $('files-upload-destination').hidden = !draft.file;
    const folderValid = validPath(draft.folder.trim()), nameValid = validName(uploadName(draft));
    setText('files-upload-destination',!draft.file ? '' : !folderValid ? '请输入以 / 开头的目标目录。' :
      !nameValid ? '请输入文件名，文件名中不能包含路径。' : '上传到 ' + uploadPath(draft));
    for (const id of ['files-input','files-clear','files-destination','files-upload-name','files-download-path']) $(id).disabled = writing;
    $('files-upload').disabled = inactive || !draft.file || !folderValid || !nameValid || Boolean(draft.collision);
    $('files-download').disabled = inactive || !draft.downloadPath.trim();
    $('files-browser').hidden = !['browse','relay'].includes(draft.direction) && !pickingDirectory;
    $('files-browser-content').hidden = !draft.browseOpen || draft.protocol !== 'sftp';
    setText('files-toggle-browser',pickingDirectory ? (draft.direction === 'upload' ? '返回上传' : '返回下载')
      : draft.direction === 'upload' ? '选择目录' : '浏览目录');
    $('files-toggle-browser').hidden = !available || ['browse','relay'].includes(draft.direction) || draft.protocol !== 'sftp';
    $('files-browse-form').hidden = !draft.pathEditing && Boolean(draft.listing || draft.browsing);
    $('files-source-path-edit').hidden = !draft.listing;
    setText('files-source-path-edit', draft.pathEditing ? '返回目录' : '输入目录');
    $('files-source-crumbs').hidden = Boolean(draft.pathEditing);
    $('files-list-note').hidden = Boolean(draft.pathEditing || draft.browsing);
    setText('files-read-note', draft.browsing ? '正在读取 ' + draft.readPath + '…' : '');
    if (draft.browsing) $('files-browser-content').setAttribute('aria-busy','true');
    else $('files-browser-content').removeAttribute('aria-busy');
    $('files-table-wrap').hidden = !draft.listing || Boolean(draft.pathEditing) ||
      draft.browsing && draft.listing.path !== draft.readPath;
    $('files-browse').disabled = writing || draft.browsing;
    $('files-tmp').disabled = $('files-browse').disabled;
    $('files-tmp').hidden = draft.browsePath.trim() === '/tmp';
    $('files-up').disabled = $('files-browse').disabled || !draft.listing?.parent || draft.listing.path !== draft.browsePath.trim();
    if (listingView && listingView.inactive !== inactive) {
      listingView.inactive = inactive;
      for (const item of listingView.actions) item.disabled = inactive;
    }
    if (listingView?.useDirectory) listingView.useDirectory.disabled = writing;
    $('files-pending').hidden = !pendingVisible;
    const recovering = draft.querying || draft.recovering;
    $('files-query').hidden = $('files-release-pending').hidden = Boolean(draft.busy || recovering);
    setText('files-pending-title',recovering ? '正在核对传输结果…' : draft.busy ? '正在提交传输' : '上次传输的结果待确认');
    if (pendingVisible) setText('files-pending-text',(request.source_target ? sourceLocation(request) + ' → ' +
      targetLocation(request) : directions[request.direction] + ' · ' + request.remote_path) + '\n请求编号：' + request.request_id);
    $('files-query').disabled = $('files-release-pending').disabled = draft.querying || !request || draft.busy;
    $('files-staging').hidden = !draft.staging;
    $('files-stage-progress').value = draft.progress;
    setText('files-stage-note', draft.stageNote || '');
    $('files-stage-cancel').disabled = !draft.staging || draft.staging.signal.aborted;
    renderReceipt(draft.receipt);
    renderConflict(draft);
    renderRelay(draft,available,inactive);
  }

  function show(scope, trigger, focus) {
    if (!dialog.open) {
      opener = trigger || document.activeElement;
      restoreFocus = focus || null;
    }
    view = scope;
    listingView = null;
    notice(); $('files-input').value = ''; window.rmgDetailViews.setOpen($('files-protocol-group'), false);
    for (const id of ['files-workspace','files-pending','files-active-receipt','files-configure-channel','files-key-field'])
      $(id).hidden = true;
    for (const button of directionButtons) button.hidden = true;
    $('files-toggle-browser').hidden = true;
    dialog.classList.remove('files-wide');
    setText('files-target-note','');
    setText('files-heading', scope.mode === 'transfer' ? '传文件' : scope.mode === 'record' ? '传输详情' : '清理本机文件暂存');
    setText('files-device-name', scope.target || '');
    $('files-device-name').hidden = false;
    if (!dialog.open) dialog.showModal();
    const body = dialog.querySelector('.files-drawer-body');
    if (body) body.scrollTop = 0;
    $('files-heading').focus({preventScroll:true});
  }
  async function loadTarget(scope) {
    scope.loading = true; render(scope.draft);
    const observed = scope.draft;
    try {
      const admin = await dashboard.api('admin');
      if (view !== scope || !dialog.open || !dashboard.hasToken()) return;
      const info = admin.targets?.find(item => item.name === observed.target);
      const expected = scope.expectedGeneration;
      if (expected && expected !== info?.target_generation) {
        scope.draft = newDraft(observed.target); drafts.set(observed.target,scope.draft);
        notice(errorText({code:'target_binding_changed'}),true); return;
      }
      if (observed.info && (!info || info.target_generation !== observed.info.target_generation)) {
        scope.draft = newDraft(observed.target); drafts.set(observed.target,scope.draft);
      } else if (observed.info && (info?.target_config_fingerprint !== observed.info.target_config_fingerprint ||
        observed.revision !== admin.revision)) {
        if (info?.target_config_fingerprint !== observed.info.target_config_fingerprint) {
          observed.browsePath = info?.file_endpoint?.last_directory || '/tmp';
          observed.folder = observed.file ? '' : observed.browsePath;
          observed.folderChosen = false;
          observed.downloadPath = '';
        }
        changed(observed); observed.listing = observed.selectedSource = null; observed.browseRead++; observed.browsing = false;
        observed.relay.peer = observed.relay.listing = null; observed.relay.read++; observed.relay.loading = false;
        if (relayMode(observed)) observed.direction = 'browse';
        notice('设备配置已变化，请核对文件通道和目标路径。',true);
      } else if (scope.expectedFingerprint && scope.expectedFingerprint !== info?.target_config_fingerprint) {
        notice('设备配置已更新，请核对后传输。',true);
      }
      if (!scope.draft.info && !scope.draft.file && info?.file_endpoint?.last_directory && validPath(info.file_endpoint.last_directory)) {
        scope.draft.browsePath = info.file_endpoint.last_directory;
      }
      setText('files-device-name', info?.display_name || observed.target);
      scope.draft.info = info; scope.draft.revision = admin.revision;
      scope.draft.targets = admin.targets || [];
      scope.draft.groups = admin.device_groups;
      if (!info) notice(errorText({code:'unknown_target'}),true);
    } catch (error) {
      if (view === scope) { observed.info = null; notice(errorText(error),true); }
    } finally {
      scope.loading = false;
      if (view === scope) {
        const draft = scope.draft;
        render(draft); renderListing(draft);
        if (relayMode(draft)) { renderTargetChoices(draft); renderTargetListing(draft); }
        if (pendingFor(draft) && !draft.receipt?.record.operation_id) void recoverPending(draft);
      }
    }
  }
  function openTransfer(detail) {
    if (detail && typeof detail === 'object' && (detail.binding_state === 'unavailable' ||
        ('target_generation' in detail || 'target_config_fingerprint' in detail) &&
        !(detail.target_generation && detail.target_config_fingerprint))) return;
    const target = typeof detail === 'string' ? detail : detail?.target;
    if (!target || !dashboard.hasToken()) return;
    if (!drafts.has(target)) drafts.set(target,newDraft(target));
    const draft = drafts.get(target);
    if (completedRelay(draft.receipt?.record)) {
      draft.receipt = null; draft.selectedSource = null; draft.direction = 'browse';
    }
    const scope = {mode:'transfer',target,draft,repairs:detail?.repairs || new Set(),expectedGeneration:detail?.target_generation,
      expectedFingerprint:detail?.target_config_fingerprint};
    show(scope,detail?.trigger,detail?.restoreFocus);
    void loadTarget(scope).then(() => {
      const draft = scope.draft;
      if (view === scope && draft.direction === 'browse' && draft.browseOpen && !draft.browsing && !draft.pathEditing &&
          (!scope.expectedFingerprint || scope.expectedFingerprint === draft.info?.target_config_fingerprint)) {
        const resume = !draft.file && !draft.selectedSource && !scope.repairs.size && !pendingFor(draft);
        void browse(draft,scope.repairs.size ? draft.browsePath : draft.browsePath.trim(),resume);
      }
    });
    void refreshReceipt(scope.draft);
  }
  function openRecord(detail) {
    if ((!detail?.id && !detail?.request_id) || !dashboard.hasToken()) return;
    const scope = {mode:'record',target:detail.target,id:detail.id,request_id:detail.request_id};
    show(scope,detail.trigger,detail.restoreFocus); void refreshRecord(scope);
  }
  async function refreshRecord(scope) {
    if (scope.reading || !dashboard.hasToken()) return;
    scope.reading = true;
    if (!scope.record) notice('正在读取传输记录…');
    try {
      const id = scope.record?.operation_id || (!scope.request_id && scope.id);
      const record = await api(id ? operationPath(id) : requestPath(scope.request_id));
      if (view !== scope || !dialog.open) return;
      scope.record = record;
      setText('files-device-name', record.target || scope.target || '');
      dialog.classList.toggle('files-wide',record.direction === 'relay');
      renderReceipt(scope,true); notice();
    } catch (error) {
      if (view === scope) notice(errorText(error),true);
    } finally { scope.reading = false; }
  }

  function renderCrumbs(node, path, go) {
    node.replaceChildren();
    if (!path) return;
    const parts = path.split('/').filter(Boolean);
    let prefix = '';
    const crumbs = [{label:'/',path:'/'}];
    for (const label of parts) {
      prefix += '/' + label;
      crumbs.push({label,path:prefix});
    }
    for (const [i, crumb] of crumbs.entries()) {
      if (i) {
        const separator = text('span','›');
        separator.setAttribute('aria-hidden','true');
        node.append(separator);
      }
      if (i === crumbs.length - 1) {
        const current = text('span',crumb.label);
        current.setAttribute('aria-current','location');
        node.append(current);
      } else {
        const item = button(crumb.label,() => go(crumb.path));
        item.setAttribute('aria-label','打开目录 ' + crumb.path);
        node.append(item);
      }
    }
  }

  function renderTargetChoices(draft) {
    const root = $('files-target-results'), query = draft.relay.query.trim().toLocaleLowerCase();
    root.replaceChildren();
    const groups = draft.groups?.groups || [], members = draft.groups?.members || {};
    const names = new Map(groups.map(group => [group.id,group.name]));
    const choices = new Map(groups.map(group => [group.id,[]]).concat([['',[]]]));
    for (const item of draft.targets || []) {
      if (item.name === draft.target || !canTransfer(item) || !item.target_generation || !item.target_config_fingerprint) continue;
      const group = names.has(members[item.name]) ? members[item.name] : '';
      if ([item.name, item.display_name, names.get(group)].some(value => value?.toLocaleLowerCase().includes(query))) choices.get(group).push(item);
    }
    for (const [group, devices] of choices) {
      if (!devices.length) continue;
      if (groups.length) root.append(text('p',names.get(group) || '未分组','files-group-label'));
      const list = text('ul',undefined,'files-directory-list');
      for (const device of devices) {
        const row = text('li'), pick = button(device.display_name || device.name,() => chooseTarget(draft,device));
        pick.dataset.fileRelayTarget = device.name;
        row.append(pick); list.append(row);
      }
      root.append(list);
    }
    if (!root.children.length) root.append(text('p',query ? '没有匹配的接收设备。' : '没有可接收文件的其他设备。','small'));
  }

  function renderSelection(draft, available, inactive) {
    const selection = draft.selectedSource;
    const tooLarge = selection?.size > MAX_BYTES;
    if (relayMode(draft)) {
      const {peer,listing,loading,pathEditing} = draft.relay;
      setText('files-relay-source',selection ? draft.target + ' · ' + selection.name : '');
      $('files-relay-send').disabled = inactive || !selection || tooLarge || !peer || !listing || loading || pathEditing;
      setText('files-relay-destination',listing && selection && peer ?
        peer.name + ':' + entryPath(listing.path,selection.name) : '选择接收目录');
    }
    const bar = $('files-source-actions');
    const hidden = !available || draft.direction !== 'browse' || !selection || !draft.browseOpen;
    if (bar.hidden !== hidden) bar.hidden = hidden;
    setText('files-source-selected',selection ? selection.name : '');
    if (hidden) return;
    $('files-download-selected').disabled = inactive || Boolean(tooLarge);
    $('files-send-selected').disabled = inactive || Boolean(tooLarge);
    $('files-send-selected').hidden = draft.protocol !== 'sftp' || !(draft.targets || []).some(item => item.name !== draft.target && canTransfer(item));
  }

  function renderRelay(draft, available, inactive) {
    const relay = relayMode(draft), peer = draft.relay.peer, listing = draft.relay.listing;
    const currentReceipt = draft.receipt?.record;
    const keepSetup = currentReceipt?.direction !== 'relay';
    dialog.classList.toggle('files-wide', relay || currentReceipt?.direction === 'relay');
    $('files-panes').classList.toggle('files-two-panes',relay && keepSetup);
    $('files-relay-pane').hidden = !available || !relay || !keepSetup;
    if (relay && !keepSetup) $('files-browser').hidden = true;
    setText('files-browser-heading',relay ? '来源' : draft.protocol === 'scp' ? '文件操作' : '设备文件');
    renderSelection(draft,available,inactive);
    $('files-relay-actions').hidden = !available || !relay || !keepSetup;
    setText('files-relay-heading',peer ? '接收位置 · ' + peer.name : '选择接收设备');
    $('files-target-options').hidden = Boolean(peer);
    $('files-change-target').hidden = !peer;
    $('files-target-browser').hidden = !peer;
    $('files-target-form').hidden = Boolean(listing && !draft.relay.pathEditing);
    $('files-target-path-edit').hidden = !listing;
    setText('files-target-path-edit', draft.relay.pathEditing ? '返回目录' : '输入目录');
    $('files-target-crumbs').hidden = $('files-target-folders').hidden = Boolean(draft.relay.pathEditing);
    setInput('files-target-path',draft.relay.path);
    setInput('files-target-search',draft.relay.query);
    $('files-target-browse').disabled = inactive || draft.relay.loading;
    $('files-change-target').disabled = inactive;
    $('files-relay-back').disabled = $('files-relay-narrow-back').disabled = inactive;
  }

  function renderTargetListing(draft) {
    if (!visible(draft) || !relayMode(draft)) return;
    const listing = draft.relay.listing, folders = $('files-target-folders');
    renderCrumbs($('files-target-crumbs'),listing?.path,path => void browseTarget(draft,path));
    folders.replaceChildren();
    setText('files-target-status',listing ?
      (listing.truncated ? '仅显示前 500 项。可输入其他目录路径。' : '') : draft.relay.loading ? '正在读取目录…' : '');
    const entries = listing?.entries.filter(entry => entry.kind === 'directory') || [];
    for (const entry of entries) {
      const row = text('li'), open = button(entry.name + '/',() => browseTarget(draft,entry.path));
      open.dataset.fileRelayDirectory = entry.path;
      row.append(open); folders.append(row);
    }
    if (listing && !entries.length) folders.append(text('li','此处没有子目录。','small'));
  }

  async function browseTarget(draft,path) {
    if (!visible(draft) || !relayMode(draft) || blocked(draft) || !draft.relay.peer) return;
    if (!validPath(path)) { notice('请输入以 / 开头的接收目录。',true); return; }
    const scope = view, peer = draft.relay.peer, revision = draft.revision, read = ++draft.relay.read;
    const current = () => view === scope && visible(draft) && relayMode(draft) &&
      draft.relay.peer === peer && draft.relay.read === read && draft.revision === revision;
    const origin = document.activeElement;
    const previous = draft.relay.listing?.path;
    draft.relay.loading = true;
    render(draft); renderTargetListing(draft); notice();
    try {
      const listing = await api('list','POST',listingRequest(peer,path));
      if (!current()) return;
      if (listing.config_revision && listing.config_revision !== revision) {
        draft.relay.listing = null; draft.relay.pathEditing = true;
        await loadTarget(scope);
        if (view === scope) notice('设备配置已变化，请重新选择接收位置。',true);
        return;
      }
      draft.relay.listing = listing; draft.relay.path = listing.path; draft.relay.pathEditing = false;
      draft.problem = null;
      notice();
    } catch (error) {
      if (!current()) return;
      draft.relay.pathEditing = true;
      draft.relay.path = path;
      draft.problem = {code:error?.code, message:error?.message, details:{...error?.details,target:peer.name}};
      notice(errorText(draft.problem),true);
    } finally {
      if (draft.relay.read === read) draft.relay.loading = false;
      if (current()) {
        render(draft); renderTargetListing(draft);
        if (draft.relay.listing?.path !== previous) {
          $('files-target-folders').scrollTop = 0;
          reveal('files-target-folders', previous?.startsWith(path) ? 'back' : 'forward');
        }
        if (document.activeElement === origin || document.activeElement === document.body)
          $(draft.relay.pathEditing ? 'files-target-path' : 'files-relay-heading').focus({preventScroll:true});
      }
    }
  }

  function chooseTarget(draft,device) {
    if (!visible(draft) || blocked(draft)) return;
    draft.relay.peer = device; draft.relay.path = '/'; draft.relay.listing = null;
    draft.relay.pathEditing = false; draft.problem = null;
    void browseTarget(draft,draft.relay.path);
  }

  function renderListing(draft) {
    if (!visible(draft)) return;
    const list = draft.listing, entries = $('files-entries'), listNote = $('files-list-note');
    $('files-table-wrap').hidden = !list || Boolean(draft.pathEditing);
    const selectable = ['browse','relay'].includes(draft.direction);
    const mode = selectable ? 'browse' : draft.direction;
    const status = list?.truncated ? '仅显示前 500 项。可输入其他目录路径。' : '';
    if (list && listingView?.list === list && listingView.mode === mode && selectable) {
      setText('files-list-note',status);
      listingView.select(draft.selectedSource?.path);
      return;
    }
    const selections = new Map();
    const table = listingView = {list,mode,actions:[],inactive:blocked(draft)};
    table.select = path => {
      if (table.selected === path) return;
      for (const key of [table.selected,path]) {
        const item = selections.get(key);
        if (!item) continue;
        item.button.setAttribute('aria-pressed',String(key === path));
        item.row.classList.toggle('is-selected',key === path);
      }
      table.selected = path;
    };
    entries.replaceChildren();
    renderCrumbs($('files-source-crumbs'),list?.path,path => void browse(draft,path));
    listNote.textContent = status;
    if (list && draft.direction === 'upload') {
      const select = button('用作目标目录',() => {
        if (draft.busy || !visible(draft)) return;
        changed(draft); draft.folder = list.path; draft.folderChosen = true; draft.browseOpen = false;
        render(draft); $('files-destination').focus();
        reveal('files-upload-panel','back');
      });
      select.dataset.fileUseDirectory = ''; select.disabled = draft.busy;
      table.useDirectory = select;
      listNote.append(' ',select);
    }
    for (const entry of list?.entries || []) {
      const row = text('tr',undefined,'file-entry'), name = text('td'), facts = text('td'), actions = text('td');
      row.setAttribute('role','row'); for (const cell of [name,facts,actions]) cell.setAttribute('role','cell');
      if (entry.kind === 'directory') {
        const open = button(entry.name + '/',() => browse(draft,entry.path));
        open.classList.add('files-entry-folder');
        name.append(open);
      } else if (entry.kind === 'file' && selectable) {
        const select = button(entry.name,() => {
          if (table.inactive || !visible(draft) || listingView !== table || !dashboard.hasToken()) return;
          const first = !draft.selectedSource;
          draft.selectedSource = draft.selectedSource?.path === entry.path ? null : entry;
          table.select(draft.selectedSource?.path);
          renderSelection(draft,true,false);
          const tooLarge = draft.selectedSource?.size > MAX_BYTES;
          notice(tooLarge ? errorText({code:'file_too_large'}) : '', tooLarge);
          if (first) reveal(relayMode(draft) ? 'files-relay-destination' : 'files-source-actions','status');
        });
        select.addEventListener('dblclick',() => {
          if (!table.inactive && visible(draft) && listingView === table && draft.direction === 'browse' &&
              !draft.browsing && !draft.pathEditing && entry.size <= MAX_BYTES) void submit(draft,'download',entry.path);
        });
        select.title = '双击下载 ' + entry.name;
        select.dataset.fileSelectSource = entry.path;
        select.setAttribute('aria-pressed','false');
        selections.set(entry.path,{button:select,row});
        table.actions.push(select);
        select.disabled = table.inactive;
        name.append(select);
      } else name.append(text('strong',entry.name));
      const kind = {directory:'文件夹',symlink:'符号链接'}[entry.kind] || '特殊文件';
      facts.append(text('span',entry.kind === 'file' ? bytes(entry.size) : entry.kind === 'directory' ? '' : kind));
      if (entry.kind === 'file' && draft.direction === 'download') {
        const download = button('下载',() => submit(draft,'download',entry.path));
        download.dataset.fileDirectDownload = ''; download.disabled = table.inactive;
        table.actions.push(download);
        download.setAttribute('aria-label','下载 ' + entry.path); actions.append(download);
      }
      row.append(name,facts,actions); entries.append(row);
    }
    table.select(draft.selectedSource?.path);
    if (list && !list.entries.length) {
      const row = text('tr'), cell = text('td','此目录为空。','empty'); cell.colSpan = 3;
      row.append(cell); entries.append(row);
    }
  }
  async function browse(draft,path,resume = false) {
    if (!visible(draft) || view.loading || draft.busy || draft.protocol !== 'sftp' || !canTransfer(draft.info)) return;
    const scope = view, reviewed = draft.info, read = ++draft.browseRead;
    const current = () => view === scope && visible(draft) && draft.browseRead === read;
    draft.browsing = true; draft.readPath = path;
    render(draft);
    try {
      if (!validPath(path)) throw new Error('请输入以 / 开头的远端绝对目录。');
      const result = await api('list','POST',listingRequest(reviewed,resume ? undefined : path,draft.direction === 'browse'));
      if (!current()) return;
      if ((result.config_revision && result.config_revision !== draft.revision) || reviewed !== draft.info) {
        draft.listing = null; await loadTarget(scope);
        if (view === scope && dialog.open && dashboard.hasToken()) notice('设备配置已变化，请重新打开目录。',true);
        return;
      }
      if (draft.selectedSource) draft.selectedSource = result.entries.find(
        entry => entry.kind === 'file' && entry.path === draft.selectedSource.path) || null;
      const previous = draft.listing?.path;
      const restoreFocus = $('files-browser-content').contains(document.activeElement);
      draft.listing = result; draft.browsePath = result.path; draft.pathEditing = false; draft.problem = null;
      renderListing(draft); notice(result.previous_directory_unavailable ? '上次目录已不存在，当前显示根目录。' : '');
      if (previous !== result.path) {
        $('files-table-wrap').scrollTop = 0;
        reveal('files-table-wrap',previous?.startsWith(result.path) ? 'back' : 'forward');
      }
      if (restoreFocus) {
        render(draft);
        ($('files-entries').querySelector('button') || $('files-source-path-edit')).focus({preventScroll:true});
      }
    } catch (error) {
      if (!current()) return;
      draft.problem = error;
      if (draft.direction === 'browse') {
        const resolved = error.details?.requested_directory;
        if (resolved !== undefined) {
          draft.readPath = validPath(resolved) && (resume || resolved === path) ? resolved : null;
        }
        scope.keyIssue = keyIssue(reviewed,error,draft.readPath,read);
      }
      const route = error.details?.diagnostic?.route || error.details?.route || 'target';
      const repairKey = error.code+':'+route;
      if (['host_key_untrusted','host_key_changed','host_key_mismatch','authentication_failed',
           'credential_missing','credential_locked','vault_locked','login_required'].includes(error.code) &&
           !externalLogin(reviewed,error) && !scope.repairs.has(repairKey)) {
        let probe;
        if (error.code.startsWith('host_key_') && dashboard.inspectHostKey) {
          try { probe = await dashboard.inspectHostKey(reviewed,'file',route); }
          catch (failure) {
            if (!current()) return;
            draft.problem = failure;
            notice(errorText(failure),true);
            renderListing(draft);
            return;
          }
        }
        if (!current()) return;
        const endpointKey = probe ? error.code+':'+probe.route : repairKey;
        if (!scope.repairs.has(endpointKey)) {
          scope.repairs.add(endpointKey);
          requestChannelRepair(draft,reviewed,error,draft.readPath,probe);
          return;
        }
      }
      if (error.code === 'unsupported' && error.details?.diagnostic?.stage === 'sftp') {
        draft.listing = draft.selectedSource = null;
        notice();
      } else if (!repairs[error.code]) notice(errorText(error),true);
      renderListing(draft);
    } finally {
      if (draft.browseRead === read) {
        draft.browsing = false;
        const drop = draft.waitingDrop;
        draft.waitingDrop = null;
        if (drop && current() && drop.read === read && draft.direction === 'browse' && drop.file === draft.file &&
            !draft.pathEditing && !draft.problem && draft.listing?.path === path && draft.browsePath === path &&
            !blocked(draft) && draft.info === reviewed && draft.edit === drop.edit) {
          draft.folder = path;
          void submit(draft,'upload',uploadPath(draft));
        } else if (drop && visible(draft) && drop.file === draft.file) {
          draft.direction = 'upload'; draft.browseOpen = false;
          notice('文件已保留，请核对接收目录。');
        }
      }
      render(draft);
    }
  }
  function selectFile(draft,files) {
    if (draft.busy) return;
    const file = files?.length === 1 ? files[0] : null;
    changed(draft); draft.file = null; draft.staged = null; draft.rename = ''; draft.renaming = false;
    if (file && file.size <= MAX_BYTES && validName(file.name)) draft.file = file;
    render(draft);
    if (files && !draft.file) notice(!file ? '请选择一个文件。目录或多个文件可以先打包。' :
      file.size > MAX_BYTES ? errorText({code:'file_too_large'}) : '文件名不能包含路径或控制字符。',true);
  }
  function sameUpload(draft,intent) {
    return Boolean(intent?.direction === 'upload' && draft.file && draft.file === intent.file &&
      draft.edit === intent.edit && uploadPath(draft) === intent.remote_path);
  }
  function accept(draft,request,record,intent) {
    if (record.request_id && record.request_id !== request.request_id ||
        record.target && record.target !== request.target ||
        record.direction && record.direction !== request.direction ||
        record.target_generation && request.expected_target_generation && record.target_generation !== request.expected_target_generation) {
      throw new Error('传输回执与原请求不一致。');
    }
    draft.receipt = {request,record,intent};
    if (record.direction === 'relay') draft.direction = 'relay';
    if (['unknown','interrupted'].includes(record.state) || record.direction === 'relay' && inFlight(record)) remember(request,true);
    else if (record.operation_id || record.state === 'failed') remember(request,false);
    if (record.state === 'failed') {
      if (sameUpload(draft,intent)) {
        if (intent.dropped) { draft.direction = 'upload'; draft.browseOpen = false; }
        if (record.error?.code === 'already_exists') draft.collision = {request,intent};
        if (stageInvalid(record.error)) draft.staged = null;
      }
      draft.problem = record.error || null;
    } else if (record.state === 'succeeded' && sameUpload(draft,intent)) {
      selectFileAfterSuccess(draft);
    }
    render(draft);
    if (record.state === 'succeeded' && record.can_download && intent?.saveIn === view &&
        visible(draft) && record.request_id === intent.request_id && record.remote_path === intent.remote_path) {
      intent.saveIn = null;
      void saveDownload(record);
    }
    if (record.state === 'succeeded' && intent?.dropped && visible(draft) && draft.direction === 'browse' &&
        draft.listing?.path === intent.directory && !draft.pathEditing && !draft.browsing) {
      intent.dropped = false;
      setTimeout(() => {
        if (visible(draft) && !draft.browsing && draft.listing?.path === intent.directory && !draft.pathEditing)
          void browse(draft,intent.directory);
      },0);
    }
  }
  function selectFileAfterSuccess(draft) {
    draft.file = draft.staged = null; draft.rename = ''; draft.renaming = false; draft.edit++;
  }
  async function refreshReceipt(draft) {
    const receipt = draft.receipt, id = receipt?.record?.operation_id;
    if (!id || !inFlight(receipt.record) || receipt.reading || receipt.requesting || !dashboard.hasToken()) return;
    receipt.reading = true;
    try {
      const record = await api(operationPath(id));
      if (draft.receipt === receipt) accept(draft,receipt.request,record,receipt.intent);
    } catch { /* Keep the original operation addressable and try reading again. */ }
    finally { receipt.reading = false; }
  }
  async function recoverPending(draft) {
    const request = pendingFor(draft);
    if (!request || draft.querying || draft.recovering || draft.busy) return;
    draft.recovering = true;
    try {
      for (const delay of [0,300,900,2400,5000]) {
        if (delay) await new Promise(resolve => setTimeout(resolve,delay));
        if (!visible(draft) || !dashboard.hasToken() || pendingFor(draft) !== request) return;
        await queryPending(draft);
        if (pendingFor(draft) !== request || draft.receipt?.record.operation_id) return;
      }
    } finally {
      draft.recovering = false;
      render(draft);
    }
  }
  window.addEventListener('online',() => {
    const draft = activeDraft();
    if (draft && pendingFor(draft)) void recoverPending(draft);
  });
  async function queryPending(draft) {
    const request = pendingFor(draft);
    if (!request || draft.querying || draft.busy) return;
    draft.querying = true; render(draft);
    try {
      const record = await api(requestPath(request.request_id));
      if (!pending.has(request.request_id) || !dashboard.hasToken()) return;
      const intent = draft.intent?.request_id === request.request_id ? draft.intent : null;
      accept(draft,request,record,intent);
      if (visible(draft)) notice(record.operation_id || record.state === 'failed' || draft.recovering ? '' : '原请求仍待确认，可以稍后再查。');
    } catch (error) {
      if (visible(draft) && !draft.recovering) notice('原请求尚未确认。' + errorText(error),true);
    } finally { draft.querying = false; render(draft); }
  }
  async function stageFile(draft,file) {
    const controller = draft.staging = new AbortController();
    draft.progress = 0; draft.stageNote = '尚未发送到设备。'; render(draft);
    const staged = await dashboard.upload('files/uploads',file,(loaded,total) => {
      if (total) draft.progress = Math.min(100,loaded / total * 100);
      draft.stageNote = bytes(loaded) + (total ? ' / ' + bytes(total) : '') + ' · 尚未发送到设备';
      if (visible(draft)) {
        $('files-stage-progress').value = draft.progress;
        setText('files-stage-note',draft.stageNote);
      }
    },controller.signal);
    if (controller.signal.aborted) throw new Error('已取消上传。');
    draft.staging = null;
    return staged;
  }
  async function submit(draft,direction,path,collision = null) {
    if (!visible(draft) || view.loading || blocked(draft) || !dashboard.hasToken() || !draft.info?.file_endpoint?.available) return;
    const scope = view, {target:origin,info,revision,file,edit} = draft, relay = direction === 'relay';
    const recipient = relay ? draft.relay.peer : info, selection = draft.selectedSource, destination = draft.relay.listing;
    const target = relay ? recipient?.name : origin, protocol = relay ? 'sftp' : draft.protocol;
    if (!recipient || relay && (!selection || !destination || draft.relay.pathEditing || draft.relay.loading)) return;
    const {target_generation,target_config_fingerprint,file_endpoint} = recipient;
    const current = () => dashboard.hasToken() && drafts.get(origin) === draft && draft.edit === edit &&
      draft.revision === revision && draft.info?.target_config_fingerprint === info.target_config_fingerprint &&
      (!relay || (draft.relay.peer === recipient && draft.selectedSource === selection && draft.relay.listing === destination));
    const overwrite = Boolean(collision);
    const matches = () => draft.collision === collision && sameUpload(draft,collision.intent) && path === collision.request.remote_path;
    if (overwrite && !matches()) return;
    const request = {request_id:newId(),target,direction,remote_path:path,
      expected_target_generation:target_generation,expected_target_config_fingerprint:target_config_fingerprint};
    if (relay) Object.assign(request,{source_target:origin,source_remote_path:selection.path,
      expected_source_generation:info.target_generation,expected_source_config_fingerprint:info.target_config_fingerprint});
    const intent = {...request,edit,file,saveIn:direction === 'download' ? scope : null,
      dropped:direction === 'upload' && draft.direction === 'browse',directory:draft.folder};
    draft.busy = true; render(draft); notice();
    try {
      if (!validPath(path) || /(?:\/|\/\.)$/.test(path)) throw new Error('请输入以 / 开头、包含文件名的远端路径。');
      if (!revision || !target_generation || !target_config_fingerprint) throw new Error('正在核对设备身份，请稍后重试。');
      if (relay && (!validPath(selection.path) || !info.target_generation || !info.target_config_fingerprint || !validName(selection.name)))
        throw new Error('请重新核对来源设备和文件。');
      if (direction === 'upload' && (!file || !validPath(draft.folder.trim()) || !validName(uploadName(draft))))
        throw new Error('请核对目标目录和文件名。');
      if (overwrite || protocol === 'scp') {
        const lines = [directions[direction] + '：' + target,'远端文件：' + path];
        const endpoint = [file_endpoint.username,file_endpoint.host].filter(Boolean).join('@') +
          (file_endpoint.port ? ':' + file_endpoint.port : '');
        if (endpoint) lines.push('文件通道：' + endpoint);
        if (direction === 'upload') lines.push('本地文件：' + file.name + ' · ' + bytes(file.size));
        if (overwrite) lines.push('现有同名文件将被替换，无法撤销。');
        if (protocol === 'scp') lines.push('旧版 SCP 不校验文件完整性。');
        if (!await dashboard.confirm(lines.join('\n'),{title:overwrite ? '替换设备上的文件？' :
          direction === 'upload' ? '确认上传文件' : '确认下载文件',
          acceptLabel:overwrite ? '覆盖并上传' : direction === 'upload' ? '开始上传' : '开始下载'})) return;
      }
      if (!visible(draft) || !current() || overwrite && !matches()) return;
      if (direction === 'upload' && !draft.staged) draft.staged = await stageFile(draft,file);
      if (!current()) throw new Error('设备配置已变化，请核对后重新传输。');
      if (!visible(draft)) return;
      draft.intent = intent; draft.problem = draft.collision = null;
      remember(request,true);
      draft.receipt = null; render(draft);
      const body = {...request,overwrite,protocol,expected_revision:revision};
      if (direction === 'upload') body.upload_id = draft.staged.upload_id;
      const record = await api('transfers','POST',body);
      accept(draft,request,record,intent);
    } catch (error) {
      if (intent.dropped && sameUpload(draft,intent) && !pending.has(request.request_id)) {
        draft.direction = 'upload'; draft.browseOpen = false;
      }
      if (draft.staging?.signal.aborted) {
        if (visible(draft)) notice('已取消上传。所选文件仍在。');
      } else {
        if (pending.has(request.request_id) && definite.has(error.code))
          accept(draft,request,{...request,state:'failed',error},intent);
        else draft.problem = error;
        if (visible(draft)) {
          if (!pending.has(request.request_id)) notice(errorText(error),true);
        }
        if (targetErrors.includes(error.code) && view === scope) await loadTarget(scope);
      }
    } finally {
      draft.staging = null; draft.busy = false; render(draft);
      if (visible(draft) && pending.has(request.request_id) && !draft.receipt?.record.operation_id)
        void recoverPending(draft);
      else void refreshReceipt(draft);
    }
  }

  async function relayOperation(action) {
    const scope = view, draft = activeDraft(), readonly = scope?.mode === 'record';
    const receipt = readonly ? scope : draft?.receipt, record = receipt?.record, id = record?.operation_id;
    if (record?.direction !== 'relay' || !id || receipt.requesting || !dashboard.hasToken()) return;
    let endpoint = action, body = {};
    if (action === 'keep' || action === 'overwrite') {
      if (record.state !== 'waiting' || !record.conflict?.id) return;
      endpoint = 'resolve'; body = {conflict_id:record.conflict.id,action};
    } else if (action === 'retry') {
      if (record.state !== 'failed' || !Number.isInteger(record.retryable?.attempt)) return;
      body = {attempt:record.retryable.attempt};
    } else if (action === 'cancel' && !inFlight(record)) return;
    receipt.requesting = true; renderReceipt(receipt,readonly);
    try {
      if (action === 'overwrite') {
        const confirmed = await dashboard.confirm('来自 ' + sourceLocation(record) + '\n将替换 ' +
          targetLocation(record) + '，无法撤销。',{title:'替换接收设备上的文件？',acceptLabel:'覆盖并发送'});
        if (!confirmed || view !== scope || !dialog.open || !dashboard.hasToken() ||
          (readonly ? view.record !== record : draft.receipt !== receipt)) return;
      }
      const updated = await api(operationPath(id) + '/' + endpoint,'POST',body);
      if (readonly && view === scope) {
        scope.record = updated; renderReceipt(scope,true);
      } else if (draft?.receipt === receipt && dashboard.hasToken()) {
        accept(draft,receipt.request,updated,receipt.intent);
      }
      if (view === scope) notice();
    } catch (error) {
      if (view === scope) notice(errorText(error) + ' 请查看原记录。',true);
    } finally {
      receipt.requesting = false;
      if (view === scope) {
        if (readonly) { renderReceipt(scope,true); void refreshRecord(scope); }
        else if (draft) { render(draft); void refreshReceipt(draft); }
      }
    }
  }

  async function saveDownload(record) {
    const scope = view, id = recordId(record);
    if (!dashboard.hasToken() || saving.has(id)) return;
    saving.add(id); $('files-active-receipt-save').disabled = true;
    try {
      const blob = await dashboard.download('files/' + operationPath(id) + '/content');
      if (!dashboard.hasToken()) return;
      const url = URL.createObjectURL(blob), link = text('a'); link.href = url;
      link.download = String(record.name || record.remote_path?.split('/').pop() || 'download').replace(/[\x00-\x1f/\\]/g,'_');
      // The document outside a native modal is inert until that modal closes.
      (dialog.open ? dialog : document.body).append(link);
      link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url),60000);
      if (view === scope) notice('已交给浏览器保存，可查看浏览器下载列表。');
    } catch (error) {
      if (error.code === 'file_cache_expired') {
        record.can_download = false; record.cache_expired = true;
      }
      if (view === scope) notice(errorText(error),true);
    } finally {
      saving.delete(id);
      if (view === scope) {
        if (scope.mode === 'record') renderReceipt(scope,true);
        else render(scope.draft);
      }
    }
  }
  async function cleanup(scope) {
    if (scope.cleaning || !dashboard.hasToken()) return;
    scope.cleaning = true;
    try {
      const accepted = await dashboard.confirm('已完成和未使用的本机暂存将被清理，之后需重新取回已暂存的下载。活动传输、设备上的文件和传输记录保留。',
        {title:'清理本机文件暂存？',acceptLabel:'清理本机暂存'});
      if (view !== scope || !dashboard.hasToken()) return;
      if (!accepted) {
        if (scope.mode === 'maintenance') closeDrawer();
        return;
      }
      const result = await api('cleanup','POST');
      for (const draft of drafts.values()) {
        draft.staged = null;
        if (cacheFull(draft.problem)) draft.problem = null;
        const record = draft.receipt?.record;
        if (record?.can_download) { record.can_download = false; record.cache_expired = true; }
      }
      if (view === scope) {
        if (scope.draft) render(scope.draft);
        notice('已清理 ' + result.removed_files + ' 份暂存，释放 ' + bytes(result.freed_bytes) + '。');
      }
    } catch (error) {
      if (view === scope) notice(errorText(error),true);
    } finally { scope.cleaning = false; }
  }

  function closeDrawer() {
    const origin = opener, fallback = restoreFocus;
    window.rmgDetailViews.closeWithin(dialog);
    dialog.close();
    const focus = origin?.isConnected && !origin.disabled && !origin.hidden && !origin.closest?.('[hidden]') ?
      origin : fallback?.();
    if (focus?.isConnected && !focus.disabled) focus.focus({preventScroll:true});
  }
  dashboard.onBackdropClick?.(dialog, () => {
    // Closing aborts a local upload that is still staging. Keep its explicit cancel control available.
    if (!view?.draft?.staging) closeDrawer();
  });
  $('files-close').addEventListener('click',closeDrawer);
  dialog.addEventListener('cancel',event => { event.preventDefault(); closeDrawer(); });
  dialog.addEventListener('close',() => {
    if (dialog.open) return;
    const previous = view?.draft; view = null;
    listingView = null;
    previous?.staging?.abort();
    $('files-browser-content').removeAttribute('aria-busy');
    if (previous?.browsing) {
      if (previous.waitingDrop) {
        previous.waitingDrop = null; previous.direction = 'upload'; previous.browseOpen = false;
      }
      previous.browseRead++;
      previous.browsing = false;
    }
    opener = restoreFocus = null;
  });
  for (const choice of directionButtons) choice.addEventListener('click',() => {
    const draft = activeDraft(); if (!draft || draft.busy) return;
    const direction = choice.dataset.filesDirection;
    if (direction === 'upload' && draft.direction === 'browse' && !draft.file && !draft.folderChosen &&
        draft.listing && !draft.pathEditing && !draft.browsing && draft.protocol === 'sftp') {
      draft.folder = draft.listing.path;
    }
    draft.direction = direction;
    draft.browseOpen = draft.direction === 'browse';
    render(draft); renderListing(draft);
    reveal(direction === 'browse' ? 'files-browser' : 'files-' + direction + '-panel',
      direction === 'browse' ? 'back' : 'forward');
    if (draft.direction === 'upload') $('files-input').focus({preventScroll:true});
    if (draft.direction === 'download') $('files-download-path').focus({preventScroll:true});
    if (draft.direction === 'browse') {
      $('files-browser-heading').focus({preventScroll:true});
      if (!draft.browsing && !draft.pathEditing) void browse(draft,draft.browsePath.trim());
    }
  });
  for (const choice of protocolButtons) choice.addEventListener('click',() => {
    const draft = activeDraft();
    if (!draft || draft.busy || draft.protocol === choice.dataset.fileProtocol) return;
    changed(draft); draft.protocol = choice.dataset.fileProtocol; draft.browseRead++; draft.browsing = false;
    if (draft.protocol === 'scp' && draft.direction === 'browse') {
      draft.direction = 'download'; draft.browseOpen = false;
    }
    render(draft);
    if (draft.browseOpen && !draft.listing) void browse(draft,draft.browsePath.trim());
  });
  $('files-toggle-browser').addEventListener('click',() => {
    const draft = activeDraft(); if (!draft) return;
    draft.browseOpen = !draft.browseOpen; render(draft); renderListing(draft);
    reveal(draft.browseOpen ? 'files-browser' : 'files-' + draft.direction + '-panel',
      draft.browseOpen ? 'forward' : 'back');
    if (draft.browseOpen) $('files-browser-heading').focus({preventScroll:true});
    if (draft.browseOpen && !draft.listing && !draft.browsing) void browse(draft,draft.browsePath.trim());
  });
  $('files-source-path-edit').addEventListener('click',() => {
    const draft = activeDraft(); if (!draft) return;
    draft.pathEditing = !draft.pathEditing;
    draft.browseRead++;
    draft.browsing = false;
    if (!draft.pathEditing && draft.listing) draft.browsePath = draft.listing.path;
    render(draft);
    if (draft.pathEditing) $('files-path').focus({preventScroll:true});
  });
  $('files-path').addEventListener('input',event => {
    const draft = activeDraft(); if (!draft) return;
    draft.browsePath = event.target.value; draft.browseRead++; draft.browsing = false; render(draft);
  });
  $('files-browse-form').addEventListener('submit',event => {
    event.preventDefault(); const draft = activeDraft(); if (draft) void browse(draft,draft.browsePath.trim());
  });
  $('files-tmp').addEventListener('click',() => { const draft = activeDraft(); if (draft) void browse(draft,'/tmp'); });
  $('files-up').addEventListener('click',() => { const draft = activeDraft(); if (draft?.listing?.parent) void browse(draft,draft.listing.parent); });
  for (const [id,field] of [['files-destination','folder'],['files-upload-name','rename'],['files-download-path','downloadPath']]) {
    $(id).addEventListener('input',event => {
      const draft = activeDraft(); if (!draft) return;
      if (field !== 'downloadPath') changed(draft);
      if (field === 'folder') draft.folderChosen = true;
      draft[field] = event.target.value; render(draft);
    });
  }
  $('files-input').addEventListener('change',event => { const draft = activeDraft(); if (draft) selectFile(draft,event.target.files); });
  $('files-clear').addEventListener('click',() => { const draft = activeDraft(); if (draft) selectFile(draft,null); });
  // The destination is the last directory actually listed in this view.
  for (const zone of [$('files-browser-content'),$('files-dropzone')]) {
    for (const event of ['dragenter','dragover','dragleave','drop']) zone.addEventListener(event,e => {
      e.preventDefault();
      const draft = activeDraft();
      const here = zone === $('files-browser-content');
      const ready = draft && !view.loading && !blocked(draft) && canTransfer(draft.info) &&
        (!here || draft.direction === 'browse' && !draft.pathEditing && draft.protocol === 'sftp' &&
          (draft.browsing ? validPath(draft.readPath) : draft.listing && draft.listing.path === draft.browsePath.trim()));
      const drag = event === 'dragenter' || event === 'dragover';
      zone.classList.toggle('dragging',Boolean(ready && drag));
      if (event !== 'drop') return;
      if (!ready) { if (draft) notice('请等当前目录可用后再拖入文件。'); return; }
      if (here && draft.file) { notice('有待上传的文件，请先完成或移除它。'); return; }
      if (Array.from(e.dataTransfer?.items || []).some(item => item.webkitGetAsEntry?.()?.isDirectory)) {
        notice('目录请先打包，再拖入上传。',true); return;
      }
      const files = e.dataTransfer?.files;
      if (!files?.length) return;
      if (here) { draft.folder = draft.browsing ? draft.readPath : draft.listing.path; draft.folderChosen = false; }
      selectFile(draft,files);
      if (here && draft.browsing && draft.file) {
        draft.waitingDrop = {read:draft.browseRead,file:draft.file,edit:draft.edit};
        notice('等目录就绪后上传到 ' + uploadPath(draft));
        return;
      }
      // Dropping on an actual directory chooses a destination. The upload
      // form only chooses a local file until the user submits its path.
      if (here && draft.file) void submit(draft,'upload',uploadPath(draft));
    });
  }
  $('files-upload-form').addEventListener('submit',event => {
    event.preventDefault(); const draft = activeDraft(); if (draft && !draft.collision) void submit(draft,'upload',uploadPath(draft));
  });
  $('files-download-form').addEventListener('submit',event => {
    event.preventDefault(); const draft = activeDraft(); if (draft) void submit(draft,'download',draft.downloadPath.trim());
  });
  $('files-download-selected').addEventListener('click',() => {
    const draft = activeDraft(); if (draft?.selectedSource) void submit(draft,'download',draft.selectedSource.path);
  });
  $('files-send-selected').addEventListener('click',() => {
    const draft = activeDraft();
    if (!draft?.selectedSource || blocked(draft) || draft.protocol !== 'sftp') return;
    // The receipt from a completed send remains in history instead of covering
    // the newly selected source and destination.
    draft.receipt = null; draft.direction = 'relay';
    render(draft); renderListing(draft); renderTargetChoices(draft); renderTargetListing(draft);
    reveal('files-relay-pane','forward');
    $(draft.relay.peer ? 'files-relay-heading' : 'files-target-search').focus({preventScroll:true});
  });
  $('files-target-search').addEventListener('input',event => {
    const draft = activeDraft(); if (!draft || !relayMode(draft)) return;
    draft.relay.query = event.target.value; renderTargetChoices(draft);
  });
  $('files-change-target').addEventListener('click',() => {
    const draft = activeDraft(); if (!draft || blocked(draft)) return;
    Object.assign(draft.relay,{peer:null, listing:null, path:'/', query:'', pathEditing:false, loading:false});
    draft.relay.read++;
    render(draft); renderTargetChoices(draft); notice();
    $('files-target-search').focus({preventScroll:true});
  });
  $('files-target-path-edit').addEventListener('click',() => {
    const draft = activeDraft(); if (!draft || blocked(draft)) return;
    draft.relay.pathEditing = !draft.relay.pathEditing;
    draft.relay.read++;
    draft.relay.loading = false;
    if (!draft.relay.pathEditing && draft.relay.listing) draft.relay.path = draft.relay.listing.path;
    render(draft); renderTargetListing(draft);
    if (draft.relay.pathEditing) $('files-target-path').focus({preventScroll:true});
  });
  $('files-target-path').addEventListener('input',event => {
    const draft = activeDraft(); if (!draft || blocked(draft)) return;
    draft.relay.path = event.target.value; draft.relay.pathEditing = true;
    draft.relay.read++; draft.relay.loading = false; render(draft);
  });
  $('files-target-form').addEventListener('submit',event => {
    event.preventDefault();
    const draft = activeDraft();
    if (draft) void browseTarget(draft,draft.relay.path.trim());
  });
  $('files-relay-send').addEventListener('click',() => {
    const draft = activeDraft();
    if (draft?.relay.listing && draft.selectedSource)
      void submit(draft,'relay',entryPath(draft.relay.listing.path,draft.selectedSource.name));
  });
  for (const id of ['files-relay-back','files-relay-narrow-back','files-relay-result-back'])
    $(id).addEventListener('click',() => {
      const draft = activeDraft(); if (!draft || blocked(draft)) return;
      const previous = draft.selectedSource?.path;
      if (id === 'files-relay-result-back' && completedRelay(draft.receipt?.record)) draft.selectedSource = null;
      draft.receipt = null; draft.direction = 'browse'; notice();
      render(draft); renderListing(draft);
      reveal('files-browser','back');
      const selected = [...$('files-entries').querySelectorAll('[data-file-select-source]')].find(
        item => item.dataset.fileSelectSource === previous);
      (selected || $('files-browser-heading')).focus({preventScroll:true});
    });
  for (const key of ['keep','overwrite','cancel','retry'])
    $('files-relay-' + key).addEventListener('click',() => { void relayOperation(key); });
  $('files-stage-cancel').addEventListener('click',() => { const draft = activeDraft(); if (draft) { draft.staging?.abort(); render(draft); } });
  $('files-query').addEventListener('click',() => { const draft = activeDraft(); if (draft) void queryPending(draft); });
  $('files-release-pending').addEventListener('click',async () => {
    const draft = activeDraft(), request = draft && pendingFor(draft);
    if (!request || draft.busy || draft.querying) return;
    const accepted = await dashboard.confirm('请先核对设备上的文件和传输记录。\n设备：' + request.target + '\n远端文件：' + request.remote_path +
      '\n解除只清除本页的待确认标记，原传输可能仍在进行。',
      {title:'解除待确认标记？',acceptLabel:'已核实，解除标记'});
    if (!accepted || pendingFor(draft) !== request || !dashboard.hasToken()) return;
    remember(request,false);
    if (!draft.receipt?.record.operation_id && draft.receipt?.request === request) draft.receipt = null;
    if (visible(draft)) notice('已解除待确认标记。');
    render(draft);
  });
  $('files-active-receipt-save').addEventListener('click',() => {
    const record = view?.mode === 'record' ? view.record : activeDraft()?.receipt?.record;
    if (record?.can_download) void saveDownload(record);
  });
  $('files-active-receipt-details').addEventListener('click',() => {
    const record = activeDraft()?.receipt?.record;
    if (record) openRecord({id:record.operation_id,request_id:record.operation_id ? undefined : record.request_id,target:record.target});
  });
  function changeReceiptPage(showDetails) {
    if (!dialog.open) return;
    const readonly = view?.mode === 'record';
    const receipt = readonly ? view : activeDraft()?.receipt;
    if (!receipt?.record) return;
    view.receiptDetails = showDetails ? receiptKey(receipt.record) : null;
    renderReceipt(receipt,readonly);
    if (showDetails) dialog.querySelector('.files-drawer-body').scrollTop = 0;
    $(showDetails ? 'files-heading' : 'files-receipt-technical-open').focus();
  }
  $('files-receipt-technical-open').addEventListener('click',() => changeReceiptPage(true));
  $('files-receipt-technical-back').addEventListener('click',() => changeReceiptPage(false));
  function requestChannelRepair(draft,info,error,path,probe) {
    const scope = view, edit = draft.edit, trigger = opener, focus = restoreFocus;
    const code = error.code, route = error.details?.diagnostic?.route || error.details?.route;
    const resume = latest => {
      if (dialog.open || (view && scope !== view) || drafts.get(draft.target) !== draft ||
          draft.edit !== edit || !dashboard.hasToken() || latest.target_generation !== info.target_generation) return;
      draft.problem = null;
      draft.info = latest;
      draft.revision = latest.revision;
      draft.listing = draft.selectedSource = null;
      draft.browsePath = path ?? '';
      draft.pathEditing = path === null;
      openTransfer({target:draft.target,target_generation:latest.target_generation,
        target_config_fingerprint:latest.target_config_fingerprint,trigger,restoreFocus:focus,repairs:scope.repairs});
    };
    dialog.close();
    document.dispatchEvent(new CustomEvent('rmg:file-channel',{detail:{target:info.name,code,route,probe,missingKey:missingKey(error),
      resume:info.name === draft.target ? resume : undefined,
      target_generation:info.target_generation,target_config_fingerprint:info.target_config_fingerprint}}));
  }
  async function repairKey(draft,issue) {
    const scope = view, field = $('files-key-path'), value = field.value.trim();
    const current = () => visible(draft) && view === scope && scope.keyIssue === issue &&
      draft.info === issue.info && draft.problem === issue.error && dashboard.hasToken();
    if (blocked(draft) || !current()) return;
    if (!value || /PRIVATE KEY/i.test(value)) {
      notice('请填写管理器所在主机的私钥文件路径，勿粘贴密钥内容。',true);
      field.focus();
      return;
    }
    const retryRead = () => {
      if (issue.directory !== null) return browse(draft,issue.directory);
      draft.problem = draft.listing = draft.selectedSource = null;
      draft.browsePath = ''; draft.pathEditing = true;
      render(draft); renderListing(draft);
      $('files-path').focus({preventScroll:true});
    };
    if (value === issue.keys[issue.index]) return retryRead();
    const keys = [...issue.keys];
    keys[issue.index] = value;
    const patch = issue.path.reduceRight((entry,name) => ({[name]:entry}), {client_keys:keys});
    const params = {name:draft.target, expected_target_generation:issue.info.target_generation,
      expected_revision:draft.revision, patch};
    draft.busy = true;
    render(draft); notice();
    try {
      const update = dry_run => dashboard.api('admin/target.patch','POST',{...params,dry_run});
      const plan = await update(true);
      if (!current()) return;
      if (!plan.dry_run || plan.revision !== draft.revision) throw remoteChange();
      const saved = await update(false);
      if (!current()) return;
      const admin = await dashboard.api('admin');
      if (!current()) return;
      const next = admin.targets.find(t => t.name === draft.target);
      if (!next || next.target_generation !== issue.info.target_generation ||
          !saved.target_config_fingerprint || next.target_config_fingerprint !== saved.target_config_fingerprint ||
          saved.revision !== admin.revision) throw remoteChange();
      draft.info = next; draft.revision = admin.revision; draft.targets = admin.targets;
      scope.expectedFingerprint = next.target_config_fingerprint;
      draft.problem = draft.listing = draft.selectedSource = draft.waitingDrop = null;
      draft.edit++;
    } catch (error) {
      if (current()) notice(errorText(error),true);
      return;
    } finally {
      draft.busy = false;
      render(draft);
    }
    // Only the interrupted directory read may resume. No transfer is retried.
    if (visible(draft) && view === scope) await retryRead();

    function remoteChange() {
      return Object.assign(new Error('设备配置已变化，请重新打开文件页。'),{code:'config_conflict'});
    }
  }
  $('files-key-path').addEventListener('keydown',event => {
    if (event.key === 'Enter' && !event.isComposing && view?.keyIssue) {
      event.preventDefault(); $('files-configure-channel').click();
    }
  });
  $('files-configure-channel').addEventListener('click',() => {
    const draft = activeDraft(); if (!draft) return;
    if (view.keyIssue) { void repairKey(draft,view.keyIssue); return; }
    if (cacheFull(draft.problem)) { void cleanup(view); return; }
    const {code,target} = $('files-configure-channel').dataset;
    const info = target === draft.target ? draft.info : draft.targets?.find(item => item.name === target);
    if (!info) return;
    const destination = draft.direction === 'browse' && draft.readPath !== undefined ? draft.readPath : draft.browsePath;
    requestChannelRepair(draft,info,{code,details:draft.problem?.details},destination);
  });
  document.addEventListener('rmg:files-target',event => openTransfer(event.detail));
  document.addEventListener('rmg:transfer-history',event => openRecord(event.detail));
  document.addEventListener('rmg:file-cache-maintenance',event => {
    if (!dashboard.hasToken()) return;
    const scope = {mode:'maintenance'}; show(scope,event.detail?.trigger,event.detail?.restoreFocus); void cleanup(scope);
  });
  const hasDraft = () => [...drafts.values()].some(draft => draft.file && !(
    sameUpload(draft,draft.intent) && (pending.has(draft.intent.request_id) || working(draft.receipt?.record))));
  document.addEventListener('rmg:check-console-lock',event => { event.detail.dirty ||= hasDraft(); });
  window.addEventListener('beforeunload',event => {
    if (!dashboard.isLocking?.() && hasDraft()) { event.preventDefault(); event.returnValue = ''; }
  });
  document.addEventListener('rmg:console-lock',() => {
    for (const draft of drafts.values()) draft.staging?.abort();
    drafts.clear(); $('files-input').value = ''; if (dialog.open) dialog.close();
  });
  setInterval(() => {
    if (!dialog.open || document.hidden || !view || !dashboard.hasToken()) return;
    if (view.mode === 'record' && !view.requesting && view.record?.direction !== 'relay' && working(view.record)) void refreshRecord(view);
    if (view.mode === 'transfer' && view.draft.receipt?.record.direction !== 'relay') void refreshReceipt(view.draft);
  },1500);
  setInterval(() => {
    if (!dialog.open || document.hidden || !view || !dashboard.hasToken()) return;
    if (view.mode === 'record' && !view.requesting && view.record?.direction === 'relay' && inFlight(view.record)) void refreshRecord(view);
    if (view.mode === 'transfer' && view.draft.receipt?.record.direction === 'relay') void refreshReceipt(view.draft);
  },500);
})();
