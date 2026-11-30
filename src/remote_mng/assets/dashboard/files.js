"use strict";

/* Browser files are staged in the manager; each remote transfer has its own receipt. */
(() => {
  const $ = id => document.getElementById(id);
  const dashboard = window.rmgDashboard, dialog = $('files-dialog');
  if (!dashboard || !dialog) return;

  const MAX_BYTES = 512 * 1024 * 1024, pendingKey = 'remote-mng.files.pending';
  const labels = {running:'正在传输', queued:'等待传输', pending:'正在提交', succeeded:'传输完成',
    failed:'传输失败', unknown:'结果待确认', interrupted:'传输中断', cancelled:'已取消'};
  const directions = {upload:'上传到设备',download:'从设备下载'};
  const working = record => ['queued','pending','running'].includes(record?.state);
  const api = (path, method = 'GET', body = {}) => dashboard.api('files/' + path, method, body);
  const recordId = record => record?.operation_id || record?.id;
  const requestPath = id => 'requests/' + encodeURIComponent(id);
  const operationPath = id => 'transfers/' + encodeURIComponent(id);
  const newId = () => 'ui-file-' + (typeof crypto.randomUUID === 'function' ? crypto.randomUUID() :
    Array.from(crypto.getRandomValues(new Uint8Array(24)), v => v.toString(16).padStart(2, '0')).join(''));
  const bytes = n => typeof n !== 'number' ? '—' : n < 1024 ? n + ' B' :
    n < 1048576 ? (n / 1024).toFixed(1) + ' KiB' : (n / 1048576).toFixed(1) + ' MiB';
  const targetErrors = ['config_conflict','revision_conflict','target_binding_changed','target_not_found','unknown_target'];
  const repairs = {action_denied:'检查设备设置',transfer_endpoint_required:'配置文件通道',credential_missing:'补填登录信息',
    authentication_failed:'更新登录信息',
    credential_locked:'解锁登录信息',vault_locked:'解锁登录信息',host_key_untrusted:'核对 SSH 指纹',
    host_key_changed:'核对 SSH 指纹',host_key_mismatch:'核对 SSH 指纹'};
  const definite = new Set([...targetErrors, ...Object.keys(repairs), 'invalid_path','invalid_params','invalid_request_id',
    'upload_not_found','cache_full','file_cache_full','file_cache_expired','file_too_large','source_changed','already_exists',
    'permission_denied','unsupported']);
  const drafts = new Map(), pending = new Map(), saving = new Set();
  const directionButtons = [...dialog.querySelectorAll('[data-files-direction]')];
  const protocolButtons = [...dialog.querySelectorAll('[data-file-protocol]')];
  let view = null, opener = null, restoreFocus = null;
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
  const pendingFor = draft => draft.info && [...pending.values()].find(request =>
    request.target === draft.target && (!request.expected_target_generation ||
      request.expected_target_generation === draft.info.target_generation));

  function newDraft(target) {
    return {target, file:null, staged:null, folder:'/tmp', downloadPath:'', browsePath:'/tmp', direction:'upload',
      protocol:'sftp', renaming:false, rename:'', browseOpen:false, edit:0, browseRead:0, progress:0};
  }
  const activeDraft = () => dialog.open && view?.mode === 'transfer' ? view.draft : null;
  const visible = draft => activeDraft() === draft;

  function notice(value = '', bad = false) {
    const node = $('files-notice');
    node.hidden = !value; node.className = 'notice' + (bad ? ' bad' : '');
    node.setAttribute('role', bad ? 'alert' : 'status'); setText('files-notice', value);
  }
  function errorText(error) {
    const hints = {target_binding_changed:'设备身份已变化，请重新从设备打开传文件。',
      config_conflict:'设备配置已变化，请核对后重新提交。',revision_conflict:'设备配置已变化，请核对后重新提交。',
      unknown_target:'设备已被移除。可从任务查看原传输。',target_not_found:'设备已被移除。可从任务查看原传输。',
      credential_missing:'需要补填文件通道的登录信息。',credential_locked:'文件通道的登录信息已锁定。',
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
  const validPath = path => path.startsWith('/') && path.length <= 4096 &&
    !/[\x00-\x1f\x7f]/.test(path) && !path.split('/').includes('..');
  const validName = name => Boolean(name) && name.length <= 255 && !['.','..'].includes(name) &&
    !/[\x00-\x1f\x7f/\\]/.test(name);
  const uploadName = draft => draft.renaming ? draft.rename : draft.file?.name || '';
  const uploadPath = draft => draft.folder.trim().replace(/\/+$/, '') + '/' + uploadName(draft);
  const cacheFull = error => ['cache_full','file_cache_full'].includes(error?.code);
  const stageInvalid = error => ['source_changed','file_cache_expired','upload_not_found'].includes(error?.code);
  const blocked = draft => draft.busy || Boolean(pendingFor(draft)) || working(draft.receipt?.record);
  function changed(draft) {
    draft.edit++; draft.collision = draft.problem = null;
    if (visible(draft)) notice();
  }

  function channel(draft) {
    const endpoint = draft.info?.file_endpoint;
    const problem = endpoint && !endpoint.available ?
      {code:endpoint.reason === 'unsupported' ? 'transfer_endpoint_required' : endpoint.reason,
        message:'此设备的文件通道不可用。'} : draft.problem;
    const repair = repairs[problem?.code];
    setText('files-target-note', view.loading ? '正在读取设备配置…' : (repair || endpoint?.available === false) ? errorText(problem) : '');
    const action = $('files-configure-channel');
    action.hidden = view.loading || !(repair || cacheFull(problem));
    if (!action.hidden) action.textContent = repair || '清理本机暂存';
    action.dataset.code = problem?.code || '';
  }
  function renderReceipt(receipt, readonly = false) {
    const record = receipt?.record;
    $('files-active-receipt').hidden = !record;
    if (!record) return;
    const id = recordId(record);
    $('files-active-receipt').dataset.transferId = id || '';
    const ready = record.direction === 'download' && record.state === 'succeeded' && record.can_download;
    setText('files-active-receipt-status', ready ? '已取回，可保存到电脑' : labels[record.state] || '已提交');
    setText('files-active-receipt-path', [directions[record.direction],record.remote_path].filter(Boolean).join(' · '));
    const progress = record.progress, result = record.result || {};
    let detail = '';
    if (record.error) detail = errorText(record.error);
    else if (progress && working(record)) {
      const size = bytes(progress.bytes_transferred) + ' / ' + bytes(progress.total_bytes);
      detail = progress.phase === 'verifying' ? '正在校验 · ' + size : size;
    } else if (['unknown','interrupted'].includes(record.state)) detail = '请核对原传输记录和设备上的文件。';
    else if (record.cache_expired) detail = '下载暂存已过期，需从设备重新取回。';
    else if (record.state === 'succeeded') {
      if (['sha256','verified','sha256_verified'].includes(result.verification) || result.sha256) detail = 'SHA-256 校验通过';
      else if (result.verification === 'not_performed') detail = 'SCP 未进行完整性校验';
    }
    if (readonly) detail = [detail, result.protocol && '传输方式：' + result.protocol.toUpperCase(),
      result.sha256 && 'SHA-256：' + result.sha256, record.operation_id && '传输编号：' + record.operation_id,
      record.request_id && '请求编号：' + record.request_id].filter(Boolean).join('\n');
    setText('files-active-receipt-detail', detail);
    $('files-active-receipt-save').hidden = !ready;
    $('files-active-receipt-save').disabled = saving.has(id);
    $('files-active-receipt-details').hidden = readonly || !record.operation_id && !record.request_id;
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
    const available = !view.loading && Boolean(draft.info?.file_endpoint?.available);
    const writing = !available || draft.busy || !dashboard.hasToken();
    const request = pendingFor(draft);
    const inactive = writing || blocked(draft);
    channel(draft);
    $('files-mode-actions').hidden = $('files-workspace').hidden = $('files-protocol-group').hidden = !available;
    $('files-upload-panel').hidden = draft.direction !== 'upload';
    $('files-download-panel').hidden = draft.direction !== 'download';
    for (const choice of directionButtons) choice.setAttribute('aria-pressed', String(choice.dataset.filesDirection === draft.direction));
    for (const choice of protocolButtons) choice.setAttribute('aria-pressed', String(choice.dataset.fileProtocol === draft.protocol));
    for (const item of [...directionButtons,...protocolButtons]) item.disabled = writing;
    setText('files-protocol-note', draft.protocol === 'scp' ? '旧版 SCP 不校验文件完整性，需直接填写路径。' : 'SFTP 支持浏览目录和校验文件。');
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
    $('files-browser').hidden = draft.protocol !== 'sftp';
    $('files-browser-content').hidden = !draft.browseOpen;
    $('files-toggle-browser').setAttribute('aria-expanded',String(draft.browseOpen));
    $('files-browse').disabled = writing || draft.browsing;
    $('files-tmp').disabled = $('files-browse').disabled;
    $('files-tmp').hidden = draft.browsePath.trim() === '/tmp';
    $('files-up').disabled = $('files-browse').disabled || !draft.listing?.parent || draft.listing.path !== draft.browsePath.trim();
    for (const item of dialog.querySelectorAll('[data-file-direct-download]')) item.disabled = inactive;
    for (const item of dialog.querySelectorAll('[data-file-use-directory]')) item.disabled = writing;
    $('files-pending').hidden = !request;
    setText('files-pending-title',draft.busy ? '正在提交传输' : '上次传输的结果待确认');
    if (request) setText('files-pending-text',directions[request.direction] + ' · ' + request.remote_path + '\n请求编号：' + request.request_id);
    $('files-query').disabled = $('files-release-pending').disabled = draft.querying || !request || draft.busy;
    $('files-staging').hidden = !draft.staging;
    $('files-stage-progress').value = draft.progress;
    setText('files-stage-note', draft.stageNote || '');
    $('files-stage-cancel').disabled = !draft.staging || draft.staging.signal.aborted;
    renderReceipt(draft.receipt);
    renderConflict(draft);
  }

  function show(scope, trigger, focus) {
    if (!dialog.open) {
      opener = trigger || document.activeElement;
      restoreFocus = focus || null;
    }
    view = scope;
    notice(); $('files-input').value = ''; $('files-protocol-group').open = false;
    for (const id of ['files-mode-actions','files-workspace','files-pending','files-active-receipt','files-configure-channel'])
      $(id).hidden = true;
    setText('files-target-note','');
    setText('files-heading', scope.mode === 'transfer' ? '传文件' : scope.mode === 'record' ? '传输详情' : '清理本机文件暂存');
    setText('files-device-name', scope.target || '');
    if (!dialog.open) dialog.showModal();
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
      } else if (observed.info && info?.target_config_fingerprint !== observed.info.target_config_fingerprint) {
        changed(observed); observed.listing = null; observed.browseRead++; observed.browsing = false;
        notice('设备配置已变化，请核对文件通道和目标路径。',true);
      } else if (scope.expectedFingerprint && scope.expectedFingerprint !== info?.target_config_fingerprint) {
        notice('设备配置已更新，请核对后传输。',true);
      }
      scope.draft.info = info; scope.draft.revision = admin.revision;
      if (!info) notice(errorText({code:'unknown_target'}),true);
    } catch (error) {
      if (view === scope) { observed.info = null; notice(errorText(error),true); }
    } finally {
      scope.loading = false;
      if (view === scope) { render(scope.draft); renderListing(scope.draft); }
    }
  }
  function openTransfer(detail) {
    const target = typeof detail === 'string' ? detail : detail?.target;
    if (!target || !dashboard.hasToken()) return;
    if (!drafts.has(target)) drafts.set(target,newDraft(target));
    const scope = {mode:'transfer',target,draft:drafts.get(target),expectedGeneration:detail?.target_generation,
      expectedFingerprint:detail?.target_config_fingerprint};
    show(scope,detail?.trigger,detail?.restoreFocus);
    void loadTarget(scope); void refreshReceipt(scope.draft);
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
      renderReceipt(scope,true); notice();
    } catch (error) {
      if (view === scope) notice(errorText(error),true);
    } finally { scope.reading = false; }
  }

  function renderListing(draft) {
    if (!visible(draft)) return;
    const list = draft.listing, entries = $('files-entries'), listNote = $('files-list-note');
    $('files-table-wrap').hidden = !list; entries.replaceChildren();
    const status = list ? list.path + ' · ' + list.entries.length + ' 项' + (list.truncated ? '（仅显示前 500 项）' : '') : '';
    listNote.textContent = status;
    if (list && draft.direction === 'upload') {
      const select = button('用作目标目录',() => {
        if (draft.busy || !visible(draft)) return;
        changed(draft); draft.folder = list.path; draft.browseOpen = false;
        render(draft); $('files-destination').focus();
      });
      select.dataset.fileUseDirectory = ''; select.disabled = draft.busy;
      listNote.append(' ',select);
    }
    for (const entry of list?.entries || []) {
      const row = text('tr',undefined,'file-entry'), name = text('td'), facts = text('td'), actions = text('td');
      row.setAttribute('role','row'); for (const cell of [name,facts,actions]) cell.setAttribute('role','cell');
      if (entry.kind === 'directory') name.append(button(entry.name,() => browse(draft,entry.path)));
      else name.append(text('strong',entry.name));
      const kind = {directory:'文件夹',symlink:'符号链接'}[entry.kind] || '特殊文件';
      facts.append(text('span',entry.kind === 'file' ? bytes(entry.size) : kind),
        text('small',entry.modified ? new Date(entry.modified * 1000).toLocaleString('zh-CN',{hour12:false}) : '—'));
      if (entry.kind === 'file' && draft.direction === 'download') {
        const download = button('下载',() => submit(draft,'download',entry.path));
        download.dataset.fileDirectDownload = ''; download.disabled = blocked(draft);
        download.setAttribute('aria-label','下载 ' + entry.path); actions.append(download);
      }
      row.append(name,facts,actions); entries.append(row);
    }
    if (list && !list.entries.length) {
      const row = text('tr'), cell = text('td','此目录为空。','empty'); cell.colSpan = 3;
      row.append(cell); entries.append(row);
    }
  }
  async function browse(draft,path) {
    if (!visible(draft) || view.loading || draft.busy || draft.protocol !== 'sftp') return;
    const scope = view, reviewed = draft.info, read = ++draft.browseRead;
    const current = () => view === scope && visible(draft) && draft.browseRead === read;
    draft.browsing = true; render(draft); setText('files-list-note','正在读取目录…');
    try {
      if (!validPath(path)) throw new Error('请输入以 / 开头的远端绝对目录。');
      const result = await api('list','POST',{target:draft.target,path});
      if (!current()) return;
      if ((result.config_revision && result.config_revision !== draft.revision) || reviewed !== draft.info) {
        draft.listing = null; await loadTarget(scope);
        if (current()) notice('设备配置已变化，请重新打开目录。',true);
        return;
      }
      draft.listing = result; draft.browsePath = result.path; draft.problem = null;
      renderListing(draft); notice();
    } catch (error) {
      if (!current()) return;
      draft.problem = error; notice(errorText(error),true);
      if (error.code === 'unsupported') $('files-protocol-group').open = true;
      renderListing(draft);
    } finally {
      if (draft.browseRead === read) draft.browsing = false;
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
    draft.receipt = {request,record,intent};
    if (['unknown','interrupted'].includes(record.state)) remember(request,true);
    else if (record.operation_id || record.state === 'failed') remember(request,false);
    if (record.state === 'failed') {
      if (sameUpload(draft,intent)) {
        if (record.error?.code === 'already_exists') draft.collision = {request,intent};
        if (stageInvalid(record.error)) draft.staged = null;
      }
      draft.problem = record.error || null;
    } else if (record.state === 'succeeded' && sameUpload(draft,intent)) {
      selectFileAfterSuccess(draft);
    }
    render(draft);
  }
  function selectFileAfterSuccess(draft) {
    draft.file = draft.staged = null; draft.rename = ''; draft.renaming = false; draft.edit++;
  }
  async function refreshReceipt(draft) {
    const receipt = draft.receipt, id = receipt?.record?.operation_id;
    if (!id || !working(receipt.record) || receipt.reading || !dashboard.hasToken()) return;
    receipt.reading = true;
    try {
      const record = await api(operationPath(id));
      if (draft.receipt === receipt) accept(draft,receipt.request,record,receipt.intent);
    } catch { /* Keep the original operation addressable and try reading again. */ }
    finally { receipt.reading = false; }
  }
  async function queryPending(draft) {
    const request = pendingFor(draft);
    if (!request || draft.querying || draft.busy) return;
    draft.querying = true; render(draft);
    try {
      const record = await api(requestPath(request.request_id));
      if (!pending.has(request.request_id) || !dashboard.hasToken()) return;
      const intent = draft.intent?.request_id === request.request_id ? draft.intent : null;
      accept(draft,request,record,intent);
      if (visible(draft)) notice(record.operation_id || record.state === 'failed' ? '' : '原请求仍待确认，可以稍后再查。');
    } catch (error) {
      if (visible(draft)) notice('原请求尚未确认。' + errorText(error),true);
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
    const scope = view, {target,info,revision,protocol,file,edit} = draft;
    const {target_generation,target_config_fingerprint,file_endpoint} = info;
    const current = () => dashboard.hasToken() && drafts.get(target) === draft && draft.edit === edit &&
      draft.revision === revision && draft.info?.target_config_fingerprint === target_config_fingerprint;
    const overwrite = Boolean(collision);
    const matches = () => draft.collision === collision && sameUpload(draft,collision.intent) && path === collision.request.remote_path;
    if (overwrite && !matches()) return;
    const request = {request_id:newId(),target,direction,remote_path:path,
      expected_target_generation:target_generation,expected_target_config_fingerprint:target_config_fingerprint};
    const intent = {...request,edit,file};
    draft.busy = true; render(draft); notice();
    try {
      if (!validPath(path) || /(?:\/|\/\.)$/.test(path)) throw new Error('请输入以 / 开头、包含文件名的远端路径。');
      if (!revision || !target_generation || !target_config_fingerprint) throw new Error('正在核对设备身份，请稍后重试。');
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
      if (!record.operation_id && record.state !== 'failed' && visible(draft)) notice('传输结果待确认，可查询原请求。',true);
    } catch (error) {
      if (draft.staging?.signal.aborted) {
        if (visible(draft)) notice('已取消上传。所选文件仍在。');
      } else {
        if (pending.has(request.request_id) && definite.has(error.code))
          accept(draft,request,{...request,state:'failed',error},intent);
        else draft.problem = error;
        if (visible(draft)) {
          notice(errorText(error) + (pending.has(request.request_id) ? ' 请查询原请求。' : ''),true);
          if (error.code === 'unsupported') $('files-protocol-group').open = true;
        }
        if (targetErrors.includes(error.code) && view === scope) await loadTarget(scope);
      }
    } finally {
      draft.staging = null; draft.busy = false; render(draft);
      void refreshReceipt(draft);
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
    dialog.close();
    const focus = origin?.isConnected && !origin.disabled ? origin : fallback?.();
    if (focus?.isConnected && !focus.disabled) focus.focus({preventScroll:true});
  }
  $('files-close').addEventListener('click',closeDrawer);
  dialog.addEventListener('cancel',event => { event.preventDefault(); closeDrawer(); });
  dialog.addEventListener('close',() => {
    if (dialog.open) return;
    const previous = view?.draft; view = null;
    previous?.staging?.abort();
    opener = restoreFocus = null;
  });
  for (const choice of directionButtons) choice.addEventListener('click',() => {
    const draft = activeDraft(); if (!draft || draft.busy) return;
    draft.direction = choice.dataset.filesDirection; render(draft); renderListing(draft);
  });
  for (const choice of protocolButtons) choice.addEventListener('click',() => {
    const draft = activeDraft();
    if (!draft || draft.busy || draft.protocol === choice.dataset.fileProtocol) return;
    changed(draft); draft.protocol = choice.dataset.fileProtocol; draft.browseRead++; draft.browsing = false;
    render(draft);
  });
  $('files-toggle-browser').addEventListener('click',() => {
    const draft = activeDraft(); if (!draft) return;
    draft.browseOpen = !draft.browseOpen; render(draft);
    if (draft.browseOpen && !draft.listing && !draft.browsing) void browse(draft,draft.browsePath.trim());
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
      draft[field] = event.target.value; render(draft);
    });
  }
  $('files-input').addEventListener('change',event => { const draft = activeDraft(); if (draft) selectFile(draft,event.target.files); });
  $('files-clear').addEventListener('click',() => { const draft = activeDraft(); if (draft) selectFile(draft,null); });
  for (const event of ['dragenter','dragover']) $('files-dropzone').addEventListener(event,e => {
    e.preventDefault(); $('files-dropzone').classList.add('dragging');
  });
  for (const event of ['dragleave','drop']) $('files-dropzone').addEventListener(event,e => {
    e.preventDefault(); $('files-dropzone').classList.remove('dragging');
    const draft = activeDraft(); if (event !== 'drop' || !draft || draft.busy) return;
    if (Array.from(e.dataTransfer?.items || []).some(item => item.webkitGetAsEntry?.()?.isDirectory)) {
      selectFile(draft,null); notice('目录请先打包，再拖入上传。',true); return;
    }
    selectFile(draft,e.dataTransfer?.files);
  });
  $('files-upload-form').addEventListener('submit',event => {
    event.preventDefault(); const draft = activeDraft(); if (draft && !draft.collision) void submit(draft,'upload',uploadPath(draft));
  });
  $('files-download-form').addEventListener('submit',event => {
    event.preventDefault(); const draft = activeDraft(); if (draft) void submit(draft,'download',draft.downloadPath.trim());
  });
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
  $('files-configure-channel').addEventListener('click',() => {
    const draft = activeDraft(); if (!draft) return;
    if (cacheFull(draft.problem)) { void cleanup(view); return; }
    const code = $('files-configure-channel').dataset.code, info = draft.info;
    dialog.close();
    document.dispatchEvent(new CustomEvent('rmg:file-channel',{detail:{target:draft.target,code,route:draft.problem?.details?.route,
      target_generation:info?.target_generation,target_config_fingerprint:info?.target_config_fingerprint}}));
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
    if (view.mode === 'record' && working(view.record)) void refreshRecord(view);
    if (view.mode === 'transfer') void refreshReceipt(view.draft);
  },1500);
})();
