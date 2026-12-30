"""Exercise browser file workflows without connecting to a real device."""
from html.parser import HTMLParser
import json
from pathlib import Path
import shutil

import pytest

from frontend_scenario import run_scenario


NODE = shutil.which("node")
SCRIPT = Path(__file__).parents[1] / "src/remote_mng/assets/dashboard/files.js"
pytestmark = pytest.mark.skipif(not NODE, reason="Node is required for shipped files UI checks")


class DrawerMarkup(HTMLParser):
    """Build the mock's static controls from the IDs and attributes we actually ship."""

    def __init__(self):
        super().__init__()
        self.active = False
        self.controls = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "dialog" and attributes.get("id") == "files-dialog":
            self.active = True
        if self.active and ("id" in attributes or any(k.startswith("data-") for k in attributes)):
            self.controls.append((tag, attributes))

    def handle_endtag(self, tag):
        if tag == "dialog":
            self.active = False


markup = DrawerMarkup()
markup.feed(SCRIPT.with_name("index.html").read_text(encoding="utf-8"))

HARNESS = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const {webcrypto} = require('node:crypto');

const dataKey = name => name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());

class Element {
  constructor(tag, attrs = {}) {
    this.tagName = tag;
    this.id = attrs.id || '';
    this.attributes = {...attrs};
    this.dataset = {};
    for (const [key, value] of Object.entries(attrs)) {
      if (key.startsWith('data-')) {
        this.dataset[dataKey(key)] = value;
      }
    }
    this.children = [];
    this.handlers = {};
    this.files = [];
    this.textContent = '';
    this.className = attrs.class || '';
    this.classList = {
      contains: name => this.className.split(' ').includes(name),
      add: name => { if (!this.classList.contains(name)) this.className += ' ' + name; },
      remove: name => { this.className = this.className.split(' ').filter(part => part !== name).join(' '); },
      toggle: (name, force) => (force ?? !this.classList.contains(name)) ? this.classList.add(name) : this.classList.remove(name),
    };
    this.value = attrs.value || '';
    this.disabled = 'disabled' in attrs;
    this.hidden = 'hidden' in attrs;
    this.open = false;
    this.isConnected = true;
  }
  get childNodes() { return this.children; }
  append(...nodes) {
    for (const node of nodes) {
      const child = typeof node === 'string' ? Object.assign(new Element('#text'), {textContent: node}) : node;
      child.parent = this;
      this.children.push(child);
    }
  }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  addEventListener(name, fn) { (this.handlers[name] ||= []).push(fn); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
  removeAttribute(name) { delete this.attributes[name]; }
  matches(selector) {
    if (selector.startsWith('#')) return this.id === selector.slice(1);
    const match = /^\[(data-[\w-]+)(?:=["']?([\w-]+)["']?)?\]$/.exec(selector);
    if (match) return dataKey(match[1]) in this.dataset && (!match[2] || this.dataset[dataKey(match[1])] === match[2]);
    return this.tagName === selector;
  }
  querySelectorAll(selector) {
    return this.children.flatMap(child => [...(child.matches(selector) ? [child] : []), ...child.querySelectorAll(selector)]);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  contains(item) { return this === item || this.children.some(child => child.contains(item)); }
  remove() {
    if (this.parent) this.parent.children = this.parent.children.filter(node => node !== this);
    this.isConnected = false;
  }
  fire(name, extra = {}) {
    const event = {type: name, target: this, currentTarget: this, defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; }, ...extra};
    for (const fn of this.handlers[name] || []) fn(event);
    return event;
  }
  click() {
    if (!this.disabled) this.fire('click');
  }
  focus() { document.activeElement = this; }
  scrollIntoView() {}
  select() {}
  showModal() { assert(!this.open); this.open = true; }
  close() { if (this.open) { this.open = false; this.fire('close'); } }
}

const elements = new Map(), body = new Element('body');
const document = {
  handlers: {},
  body,
  activeElement: body,
  getElementById: id => elements.get(id) || null,
  createElement: tag => new Element(tag),
  querySelector: selector => body.querySelector(selector),
  querySelectorAll: selector => body.querySelectorAll(selector),
  addEventListener(name, fn) { (this.handlers[name] ||= []).push(fn); },
  dispatchEvent(event) {
    for (const fn of this.handlers[event.type] || []) fn(event);
    return !event.defaultPrevented;
  },
  emit(type, detail) { this.dispatchEvent(new CustomEvent(type, {detail})); },
};
class CustomEvent {
  constructor(type, {detail} = {}) { this.type = type; this.detail = detail; }
  preventDefault() { this.defaultPrevented = true; }
}
const $ = id => document.getElementById(id);
for (const [tag, attrs] of DRAWER_MARKUP) {
  const control = new Element(tag, attrs);
  if (control.id) elements.set(control.id, control);
  (tag === 'dialog' ? body : $('files-dialog')).append(control);
}
const opener = new Element('button');
body.append(opener);

const calls = [], uploads = [], ticks = [], memory = new Map();
let authenticated = true, confirmValue = true, customApi, customUpload;
let admin = {revision: 'r1', targets: [
  {name: 'lab', target_generation: 'lab-generation', target_config_fingerprint: 'lab-config', config: {protocol: 'ssh'},
    file_endpoint: {available: true, protocol: 'ssh', host: 'lab.test', port: 22}},
  {name: 'other', target_generation: 'other-generation', target_config_fingerprint: 'other-config',
    config: {protocol: 'telnet', transfer: {host: 'transfer.local'}},
    file_endpoint: {available: true, protocol: 'ssh', host: 'transfer.local', port: 22}}
]}, records = [];
const listing = {path: '/tmp', parent: '/', entries: [
  {name: 'output', path: '/tmp/output', kind: 'directory', size: 0, modified: 1},
  {name: 'log.txt', path: '/tmp/log.txt', kind: 'file', size: 12, modified: 1},
  {name: 'link', path: '/tmp/link', kind: 'symlink'}
], truncated: false};

function remoteError(code, message = code) { return Object.assign(Error(message), {code}); }
async function api(path, method = 'GET', body = {}) {
  calls.push({path, method, body: structuredClone(body)});
  if (customApi) {
    const response = customApi(path, method, body);
    if (response !== undefined) return response;
  }
  if (path === 'admin') return structuredClone(admin);
  if (path === 'files/list') return {...structuredClone(listing), path: body.path ?? listing.path, config_revision: admin.revision};
  if (path === 'files/transfers' && method === 'POST') {
    const id = 'op-' + records.length;
    const {expected_target_generation, expected_target_config_fingerprint, ...request} = body;
    const row = {...request, id, operation_id: id, target_generation: expected_target_generation,
      target_config_fingerprint: expected_target_config_fingerprint, state: 'running', source: 'developer_console'};
    records.unshift(row);
    return structuredClone(row);
  }
  if (path === 'files/transfers' || path.startsWith('files/transfers?'))
    return {transfers: structuredClone(records), config_revision: admin.revision, limits: {max_file_bytes: 536870912}};
  if (path.startsWith('files/transfers/')) {
    const row = records.find(item => item.operation_id === decodeURIComponent(path.split('/').at(-1)));
    if (!row) throw remoteError('not_found');
    return structuredClone(row);
  }
  if (path.startsWith('files/requests/')) {
    const row = records.find(item => item.request_id === decodeURIComponent(path.split('/').at(-1)));
    if (!row) throw remoteError('not_found');
    return structuredClone(row);
  }
  if (path === 'files/cleanup') return {removed_files: 1, freed_bytes: 16};
  throw Error('Unexpected ' + path);
}

const window = {
  handlers: {},
  addEventListener(name, fn) { (this.handlers[name] ||= []).push(fn); },
  rmgDashboard: {
    api, hasToken: () => authenticated,
    confirm: async () => confirmValue,
    upload: async (path, file, progress, signal) => {
      uploads.push({path, file});
      if (customUpload) return customUpload(signal);
      progress(file.size, file.size);
      return {upload_id: 'stage-' + uploads.length, name: file.name, size: file.size, sha256: 'abc'};
    },
  },
};
const context = {
  document, window, CustomEvent, crypto: webcrypto, AbortController, Blob, console,
  sessionStorage: {getItem: key => memory.get(key) || null, setItem: (key, value) => memory.set(key, value),
    removeItem: key => memory.delete(key)},
  URL: {createObjectURL: () => 'blob:download', revokeObjectURL() {}},
  setTimeout: () => 0, setInterval: fn => ticks.push(fn), queueMicrotask,
};

function allText(el) { return el.textContent + el.children.map(allText).join(''); }
function find(el, label) {
  const matches = typeof label === 'string' ? value => value === label : value => label.test(value);
  if (el.tagName === 'button' && matches(el.textContent)) return el;
  for (const child of el.children) {
    const value = find(child, label);
    if (value) return value;
  }
}
function writes() { return calls.filter(call => call.path === 'files/transfers' && call.method === 'POST'); }
function listCalls() { return calls.filter(call => call.path === 'files/list'); }
function load() {
  const paths=require('node:path');
  vm.runInNewContext(fs.readFileSync(paths.join(paths.dirname(SCRIPT_PATH), 'help.js'), 'utf8'), context);
  vm.runInNewContext(fs.readFileSync(SCRIPT_PATH, 'utf8'), context);
}
async function flush() { for (let n = 0; n < 8; n++) await new Promise(setImmediate); }
async function choose(target = 'lab') {
  opener.focus();
  document.emit('rmg:files-target', {target, trigger: opener});
  await flush();
}
async function openDrawer() { load(); await choose(); }
async function close() { $('files-close').click(); await flush(); }
async function tick() { for (const handler of ticks) handler(); await flush(); }
async function chooseDirection(direction) {
  document.querySelector('[data-files-direction="' + direction + '"]').click();
  await flush();
}
async function toggleBrowser() { $('files-toggle-browser').click(); await flush(); }
function change(id, value) {
  $(id).value = value;
  $(id).fire('input');
}
async function browse(path) {
  if (path) change('files-path', path);
  if ($('files-browser-content').hidden) await toggleBrowser();
  else { $('files-browse-form').fire('submit'); await flush(); }
}
async function selectFile(name = 'package.tar.gz', size = 10) {
  if ($('files-upload-panel').hidden) await chooseDirection('upload');
  $('files-input').files = [{name, size}];
  $('files-input').fire('change');
  await flush();
}
async function submitUpload() { $('files-upload-form').fire('submit'); await flush(); }
async function showRecord(detail) { document.emit('rmg:transfer-history', detail); await flush(); }
function isDirty() {
  const detail = {dirty: false};
  document.emit('rmg:check-console-lock', detail);
  return detail.dirty;
}
"""


def run_node(script):
    source = HARNESS.replace("SCRIPT_PATH", json.dumps(str(SCRIPT))).replace(
        "DRAWER_MARKUP", json.dumps(markup.controls)
    ) + "\n(async () => {\n" + script + "\n})();"
    run_scenario(NODE, source, timeout=25)


def test_reopen_uses_the_managers_last_location_and_no_implied_transfer():
    run_node(r"""
  admin.targets[0].file_endpoint.last_directory = '/old';
  customApi = (path, method, body) => {
    if (path === 'files/list') {
      assert.equal(body.remember, true);
      assert.equal(body.path, undefined);
      return {...listing, path: '/', previous_directory_unavailable: true, config_revision: admin.revision};
    }
  };
  await openDrawer();
  assert.equal(listCalls().length, 1);
  assert.equal($('files-path').value, '/');
  assert.match($('files-notice').textContent, /根目录/);
  assert.equal(writes().length, 0);
""")


@pytest.mark.parametrize(("code", "destination"), [
    ("authentication_failed", "/work/token tests"), ("login_required", "/logs"), ("authentication_failed", None),
])
def test_login_repair_resumes_only_the_actual_directory_requested_by_the_manager(code, destination):
    run_node(r"""
  const destination = DESTINATION, repairs = [];
  window.rmgDashboard.canPromptFilePassword = () => true;
  document.addEventListener('rmg:file-channel', e => repairs.push(e.detail));
  customApi = path => {
    if (path === 'files/list' && admin.revision === 'r1')
      throw Object.assign(remoteError(LOGIN_ERROR), {details:{requested_directory:destination}});
  };
  await openDrawer();
  assert.equal(repairs.length, 1);
  assert.equal(listCalls()[0].body.path, undefined);
  admin.revision = 'r2';
  admin.targets[0].target_config_fingerprint = 'new-account';
  repairs[0].resume({...admin.targets[0],revision:admin.revision});await flush();
  if (destination) {
    assert.deepEqual(listCalls().map(c=>c.body.path),[undefined,destination]);
    assert.equal($('files-path').value,destination);
  } else {
    assert.equal(listCalls().length,1);
    assert(!$('files-browse-form').hidden);
    assert.equal($('files-path').value,'');
  }
  assert.equal(writes().length,0);
""".replace("DESTINATION", json.dumps(destination)).replace("LOGIN_ERROR", json.dumps(code)))


@pytest.mark.parametrize("hint", [None, "/other"])
def test_an_explicit_subdirectory_with_an_unverified_receipt_is_not_replayed_after_login(hint):
    run_node(r"""
  const repairs=[];
  window.rmgDashboard.canPromptFilePassword = () => true;
  document.addEventListener('rmg:file-channel', e=>repairs.push(e.detail));
  await openDrawer();
  customApi=path=>{
    if(path==='files/list' && admin.revision==='r1')
      throw Object.assign(remoteError('authentication_failed'),{details:{requested_directory:HINT}});
  };
  find($('files-entries'),'output/').click();await flush();
  assert.equal(repairs.length,1);
  admin.revision='r2';admin.targets[0].target_config_fingerprint='fresh';
  repairs[0].resume({...admin.targets[0],revision:admin.revision});await flush();
  assert.deepEqual(listCalls().map(c=>c.body.path),[undefined,'/tmp/output']);
  assert(!$('files-browse-form').hidden);
  assert.equal($('files-path').value,'');
  assert.equal(writes().length,0);
""".replace("HINT", json.dumps(hint)))


def test_file_card_with_an_unavailable_identity_does_not_read_a_fresh_same_name_endpoint():
    run_node(r"""
  load();
  document.emit('rmg:files-target',{target:'lab',target_generation:undefined,target_config_fingerprint:undefined});
  await flush();
  assert.equal(listCalls().length,0);
  assert(!$('files-dialog').open);
  assert.equal(writes().length,0);
""")


def test_external_authentication_keeps_browser_in_place_and_offers_connection_settings():
    run_node(r"""
  window.rmgDashboard.canPromptFilePassword = () => false;
  customApi = path => {
    if (path === 'files/list') throw Object.assign(remoteError('credential_missing'),
      {details:{diagnostic:{recovery_actions:['inspect_client_keys_path']}}});
  };
  const repairs = [];
  document.addEventListener('rmg:file-channel', e => repairs.push(e.detail));
  await openDrawer();
  assert.equal(listCalls().length, 1);
  assert.equal(repairs.length, 0);
  assert.match($('files-target-note').textContent, /找不到.*密钥文件/);
  assert.doesNotMatch($('files-target-note').textContent, /密码|环境变量/);
  assert.equal($('files-configure-channel').textContent,'检查登录设置');
  assert(!$('files-configure-channel').hidden);
  $('files-configure-channel').click();await flush();
  assert.equal(repairs[0].missingKey,true);
  assert.equal(writes().length, 0);
""")


def test_missing_key_repairs_only_the_failed_file_account_and_resumes_browsing():
    run_node(r"""
  const target=admin.targets[0];
  Object.assign(target,{file_key_endpoints:{target:'transfer',jump:'transfer.jump'},
    config:{protocol:'telnet',host:'board',transfer:{host:'files',client_keys:['keep-file-key'],
      jump:{host:'gateway',client_keys:['keep-hop-key','missing-key']}}}});
  const saved=[];
  window.rmgDashboard.canPromptFilePassword=()=>false;
  customApi=(path,method,body)=>{
    if(path==='files/list'&&admin.revision==='r1')throw Object.assign(remoteError('credential_missing'),
      {details:{client_key_index:1,requested_directory:'/logs',diagnostic:{route:'jump',recovery_actions:['inspect_client_keys_path']}}});
    if(path!=='admin/target.patch')return;
    saved.push(structuredClone(body));
    if(body.dry_run)return {dry_run:true,revision:'r1'};
    admin.revision='r2';
    target.target_config_fingerprint='updated';
    target.config.transfer.jump.client_keys[1]='correct-key';
    return {...target,revision:admin.revision,dry_run:false};
  };
  await openDrawer();
  assert.equal($('files-key-path').value,'missing-key');
  assert.match($('files-key-name').textContent,/文件跳板/);
  assert(!$('files-key-field').hidden);
  $('files-key-path').value='correct-key';
  $('files-configure-channel').click();$('files-configure-channel').click();await flush();
  assert.deepEqual(saved,[true,false].map(dry_run=>({name:'lab',expected_target_generation:'lab-generation',
    expected_revision:'r1',patch:{transfer:{jump:{client_keys:['keep-hop-key','correct-key']}}},dry_run})));
  assert($('files-key-field').hidden);
  assert($('files-dialog').open);
  assert.equal(listCalls().length,2);
  assert.equal(listCalls()[1].body.path,'/logs');
  assert.equal(writes().length,0);
""")


@pytest.mark.parametrize("changed", [True, False])
def test_file_key_repair_resumes_requested_subdirectory_even_if_previous_directory_is_still_visible(changed):
    run_node(r"""
  const target=admin.targets[0];
  target.config.client_keys=['original'];
  target.file_key_endpoints={target:'login'};
  window.rmgDashboard.canPromptFilePassword=()=>false;
  await openDrawer();
  let fail;
  const pending=new Promise((resolve,reject)=>{fail=reject;});
  customApi=(path,method,body)=>{
    if(path==='files/list' && fail)return pending;
    if(path==='admin/target.patch'){
      if(body.dry_run)return {dry_run:true,revision:'r1'};
      target.config.client_keys=body.patch.client_keys;
      target.target_config_fingerprint='fresh';
      admin.revision='r2';
      return {...target,revision:'r2',dry_run:false};
    }
  };
  find($('files-entries'),'output/').click();await flush();
  assert.equal(listCalls().at(-1).body.path,'/tmp/output');
  assert($('files-read-note').textContent.includes('/tmp/output'));
  assert.equal($('files-browser-content').getAttribute('aria-busy'),'true');
  fail(Object.assign(remoteError('credential_missing'),
    {details:{client_key_index:0,diagnostic:{route:'target',recovery_actions:['inspect_client_keys_path']}}}));
  await flush();
  assert(!$('files-key-field').hidden);
  assert(!$('files-list-note').textContent.includes('正在读取'));
  assert.equal($('files-read-note').textContent,'');
  assert.notEqual($('files-browser-content').getAttribute('aria-busy'),'true');
  if (CHANGE_PATH) $('files-key-path').value='updated';
  fail=null;
  $('files-configure-channel').click();await flush();
  assert.deepEqual(listCalls().slice(-2).map(c=>c.body.path),['/tmp/output','/tmp/output']);
  assert.equal(calls.filter(c=>c.path==='admin/target.patch').length,CHANGE_PATH?2:0);
  assert($('files-key-field').hidden);assert.equal(writes().length,0);
""".replace("CHANGE_PATH", json.dumps(changed)))


def test_file_key_path_does_not_submit_key_material_or_commit_after_leaving_the_preview():
    run_node(r"""
  const target=admin.targets[0];
  target.config.client_keys=['missing'];
  target.file_key_endpoints={target:'login'};
  window.rmgDashboard.canPromptFilePassword=()=>false;
  let unpause;
  customApi=(path,method,body)=>{
    if(path==='files/list')throw Object.assign(remoteError('credential_missing'),
      {details:{client_key_index:0,diagnostic:{route:'target',recovery_actions:['inspect_client_keys_path']}}});
    if(path==='admin/target.patch')return new Promise(resolve=>{unpause=resolve});
  };
  await openDrawer();
  const path=$('files-key-path'),submit=$('files-configure-channel');
  path.value='-----BEGIN OPENSSH PRIVATE KEY-----';submit.click();await flush();
  assert(!unpause);assert(!JSON.stringify(calls).includes('PRIVATE KEY'));
  path.value='/local/key';submit.click();await flush();
  assert.equal(typeof unpause,'function');
  $('files-close').click();await flush();
  unpause({dry_run:true,revision:'r1'});await flush();
  assert.deepEqual(calls.filter(c=>c.path==='admin/target.patch').map(c=>c.body.dry_run),[true]);
  assert.equal(writes().length,0);
  assert.equal(listCalls().length,1);
""")


def test_unsupported_sftp_offers_file_setup_without_opening_a_password_prompt():
    run_node(r"""
  customApi = path => {
    if (path === 'files/list') throw Object.assign(remoteError('unsupported'), {details:{diagnostic:{stage:'sftp'}}});
  };
  const repairs = [];
  document.addEventListener('rmg:file-channel', e => repairs.push(e.detail));
  await openDrawer();
  assert.equal(listCalls().length, 1);
  assert.equal(repairs.length, 0);
  assert.match($('files-target-note').textContent, /SFTP/);
  assert(!$('files-configure-channel').hidden);
  $('files-configure-channel').click();
  await flush();
  assert.equal(repairs[0].code, 'unsupported');
  assert.equal(writes().length, 0);
""")


def test_telnet_without_a_file_channel_shows_configuration_action():
    run_node(r"""
  admin.targets[0].config = {protocol: 'telnet', host: 'bmc.test', username: 'root'};
  admin.targets[0].file_endpoint = {available: false, reason: 'transfer_endpoint_required'};
  await openDrawer();
  assert($('files-workspace').hidden);
  assert(!$('files-configure-channel').hidden);
  assert(calls.every(call => call.method === 'GET'));
  const repairs = [];
  document.addEventListener('rmg:file-channel', event => repairs.push(event.detail));
  $('files-configure-channel').click();
  await flush();
  assert.equal(repairs.length, 1);
  assert.equal(repairs[0].target, 'lab');
  assert.equal(repairs[0].code, 'transfer_endpoint_required');
""")


def test_upload_uses_selected_devices_file_channel_and_defaults_to_no_overwrite():
    run_node(r"""
  admin.targets[0].config = {protocol: 'telnet', username: 'root', host: 'bmc.test',
    transfer: {host: 'files.test', username: 'Administrator'}};
  admin.targets[0].file_endpoint = {available: true, host: 'files.test', port: 22, username: 'Administrator'};
  await openDrawer();
  await selectFile();
  assert.equal($('files-destination').value, '/tmp');
  assert($('files-upload-destination').textContent.includes('/tmp/package.tar.gz'));
  assert.equal(uploads.length, 0);
  await submitUpload();
  assert.equal(writes().length, 1);
  const transfer = writes()[0].body;
  assert.equal(transfer.target, 'lab');
  assert.equal(transfer.remote_path, '/tmp/package.tar.gz');
  assert.equal(transfer.overwrite, false);
  assert.equal(transfer.expected_revision, 'r1');
  assert.equal(transfer.expected_target_generation, 'lab-generation');
  assert.equal(transfer.expected_target_config_fingerprint, 'lab-config');
  assert.equal(transfer.upload_id, 'stage-1');
  assert.equal(uploads.length, 1);
  assert($('files-pending').hidden);
""")


def test_double_submit_during_staging_dispatches_once():
    run_node(r"""
  await openDrawer();
  await selectFile();
  let finish;
  customUpload = () => new Promise(resolve => { finish = resolve; });
  await submitUpload();
  await submitUpload();
  assert.equal(uploads.length, 1);
  assert.equal(writes().length, 0);
  finish({upload_id: 'staged'});
  await flush();
  assert.equal(writes().length, 1);
""")

@pytest.mark.parametrize("new_file", [False, True])
def test_original_query_never_resends_or_discards_a_new_draft(new_file):
    run_node(r"""
  await openDrawer();
  await selectFile('original.tar.gz');
  let resume;
  customApi = (path, method, body) => {
    if (path === 'files/transfers' && method === 'POST') {
      records = [{...body, id: 'existing', operation_id: 'existing', state: 'succeeded'}];
      throw remoteError('manager_unreachable');
    }
    if (path.startsWith('files/requests/')) return new Promise(resolve=>{resume=()=>resolve(records[0]);});
  };
  await submitUpload();
  assert(!$('files-pending').hidden);
  assert.equal(isDirty(), false);
  await submitUpload();
  assert.equal(writes().length, 1);
  if (NEW_FILE) {
    await selectFile('next.tar.gz');
    assert.equal(isDirty(), true);
    let warned = false;
    for (const handler of window.handlers.beforeunload) handler({preventDefault() { warned = true; }});
    assert(warned);
  }
  assert(resume,"The original request must be checked without a second click");
  resume();
  await flush();
  assert(calls.some(call => call.path === 'files/requests/' + writes()[0].body.request_id));
  assert($('files-pending').hidden);
  assert.equal(writes().length, 1);
  assert.equal($('files-selected').textContent.includes('next.tar.gz'), NEW_FILE);
  assert(!$('files-selected').textContent.includes('original.tar.gz'));
""".replace("NEW_FILE", json.dumps(new_file)))


def test_directory_listing_does_not_offer_download_for_symbolic_links():
    run_node(r"""
  listing.truncated = true;
  listing.entries[1].name = '<script>alert(1)</script>';
  await openDrawer();
  await browse();
  const rows = $('files-entries').children;
  assert(find(rows[0], 'output/'));
  assert(rows[1].querySelector('[data-file-select-source]'));
  assert(!rows[2].querySelector('[data-file-select-source]'));
  assert(allText(rows[1]).includes('<script>'));
  assert($('files-list-note').textContent.includes('500'));
""")


def test_file_selection_keeps_large_directory_and_upload_uses_browsed_folder_unless_edited():
    run_node(r"""
  const folder = '/tmp/产品 文件';
  listing.entries = Array.from({length:500},(_,i)=>({
    name:String(i),path:folder+'/'+i,kind:'file',size:10,
  }));
  await openDrawer();
  await browse(folder);
  const buttons = $('files-entries').querySelectorAll('[data-file-select-source]');
  assert.equal(buttons.length,500);
  buttons[458].focus(); buttons[458].click();
  assert.equal(buttons[458].getAttribute('aria-pressed'),'true');
  assert.equal(document.activeElement,buttons[458]);
  buttons[16].click();
  assert.equal(buttons[458].getAttribute('aria-pressed'),'false');
  assert.equal(buttons[16].getAttribute('aria-pressed'),'true');
  assert.equal($('files-entries').querySelector('[data-file-select-source]'),buttons[0]);
  buttons[16].click();
  assert($('files-source-actions').hidden);
  await chooseDirection('upload');
  assert.equal($('files-destination').value, folder);
  change('files-destination','/user-choice');
  await chooseDirection('browse');
  await chooseDirection('upload');
  assert.equal($('files-destination').value, '/user-choice');
  assert.equal(writes().length,0);
""")


def test_relay_overwrite_requires_confirmation_for_the_same_conflict():
    run_node(r"""
  load();
  const waiting = {direction:'relay',target:'other',source_target:'lab',remote_path:'/data/log.txt',
    source_remote_path:'/tmp/log.txt',operation_id:'move-log',state:'waiting',conflict:{id:'collision-1'}};
  records.push(waiting);
  let confirmations = 0;
  window.rmgDashboard.confirm = async (message,options) => {
    assert(message.includes('other:/data/log.txt') && message.includes('lab:/tmp/log.txt'));
    assert(message.includes('无法撤销'));
    assert.equal(options.acceptLabel,'覆盖并发送');
    return ++confirmations > 1;
  };
  document.emit('rmg:transfer-history',{target:'other',id:'move-log'});
  await flush();
  const resolves = () => calls.filter(call => call.path.endsWith('/resolve'));
  $('files-relay-overwrite').click();
  await flush();
  assert.equal(resolves().length,0);
  $('files-relay-overwrite').click();
  await flush();
  assert.equal(resolves().length,1);
  assert.deepEqual(resolves()[0].body,{conflict_id:'collision-1',action:'overwrite'});
""")


def test_device_relay_pins_both_file_endpoints_without_uploading_browser_bytes():
    run_node(r"""
  await openDrawer();
  await browse();
  document.querySelector('[data-file-select-source]').click();
  $('files-send-selected').click();
  await flush();
  assert($('files-relay-send').disabled);
  assert(!document.querySelector('[data-file-relay-target="lab"]'));
  document.querySelector('[data-file-relay-target="other"]').click();
  await flush();
  document.querySelector('[data-file-relay-directory]').click();
  await flush();
  $('files-relay-send').click();
  await flush();
  assert.equal(writes().length, 1);
  const body = writes()[0].body;
  assert.equal(body.direction, 'relay');
  assert.equal(body.source_target, 'lab');
  assert.equal(body.source_remote_path, '/tmp/log.txt');
  assert.equal(body.expected_source_generation, 'lab-generation');
  assert.equal(body.expected_source_config_fingerprint, 'lab-config');
  assert.equal(body.target, 'other');
  assert.equal(body.remote_path, '/tmp/output/log.txt');
  assert.equal(body.expected_target_generation, 'other-generation');
  assert.equal(body.expected_target_config_fingerprint, 'other-config');
  assert.equal(body.expected_revision, 'r1');
  assert.equal(uploads.length, 0);
""")


def test_old_scp_mode_keeps_manual_download_reachable_from_the_file_view():
    run_node(r"""
  await openDrawer();
  document.querySelector('[data-file-protocol="scp"]').click();
  await flush();
  assert($('files-browser').hidden);
  assert(!$('files-download-panel').hidden);
  change('files-download-path', '/tmp/log.txt');
  $('files-download-form').fire('submit');
  await flush();
  assert.equal(writes().length, 1);
  assert.equal(writes()[0].body.protocol, 'scp');
  assert.equal(writes()[0].body.remote_path, '/tmp/log.txt');
""")


def test_oversized_file_and_invalid_path_never_stage_or_transfer():
    run_node(r"""
  await openDrawer();
  await selectFile('huge.tar', 536870913);
  assert($('files-notice').textContent.includes('512'));
  await submitUpload();
  assert.equal(uploads.length, 0);
  await selectFile();
  change('files-destination', 'relative');
  await submitUpload();
  assert.equal(uploads.length, 0);
  assert.equal(writes().length, 0);
  assert($('files-notice').textContent.includes('路径'));
""")


def test_same_name_replacement_does_not_inherit_an_unsubmitted_upload():
    run_node(r"""
  await openDrawer();
  await selectFile();
  let finish;
  customUpload = () => new Promise(resolve => { finish = resolve; });
  await submitUpload();
  assert(finish);
  admin.targets[0].target_generation = 'replacement';
  await close();
  await choose();
  finish({upload_id: 'staged'});
  await flush();
  assert.equal(writes().length, 0);
  assert.equal(uploads.length, 1);
  customUpload = null;
  await selectFile();
  await submitUpload();
  assert.equal(writes().length, 1);
  assert.equal(writes()[0].body.expected_target_generation, 'replacement');
  assert.equal(writes()[0].body.expected_target_config_fingerprint, 'lab-config');
""")


def test_lock_and_closed_drawer_do_not_poll_or_write_and_unsubmitted_draft_is_protected():
    run_node(r"""
  await openDrawer();
  await selectFile();
  assert(isDirty());
  await close();
  assert(isDirty());
  await choose();
  assert($('files-selected').textContent.includes('package.tar.gz'));
  authenticated = false;
  document.emit('rmg:console-lock');
  assert(!$('files-dialog').open);
  assert(!isDirty());
  calls.length = 0;
  await tick();
  $('files-browse-form').fire('submit');
  await submitUpload();
  assert.equal(calls.length, 0);
  assert.equal(uploads.length, 0);
""")


def test_staging_cancellation_does_not_send_and_keeps_the_draft():
    run_node(r"""
  await openDrawer();
  await selectFile();
  let finish;
  customUpload = signal => new Promise((resolve, reject) => {
    finish = resolve;
    signal.addEventListener('abort', () => reject(signal.reason), {once: true});
  });
  await submitUpload();
  assert(!$('files-staging').hidden);
  assert(!$('files-stage-cancel').disabled);
  $('files-stage-cancel').click();
  await flush();
  assert.equal(writes().length, 0);
  assert($('files-selected').textContent.includes('package.tar.gz'));
  assert($('files-notice').textContent.includes('已取消上传'));
  await submitUpload();
  finish({upload_id: 'staged'});
  await flush();
  assert.equal(writes().length, 1);
  await close();
  await choose();
  assert(!$('files-active-receipt').hidden);
  assert($('files-active-receipt-path').textContent.includes('/tmp/package.tar.gz'));
""")


def test_revision_conflict_is_rejected_without_automatic_retry():
    run_node(r"""
  await openDrawer();
  await selectFile();
  customApi = (path, method) => {
    if (path === 'files/transfers' && method === 'POST') {
      admin.revision = 'r2';
      throw remoteError('revision_conflict', 'changed');
    }
  };
  await submitUpload();
  assert.equal(writes().length, 1);
  assert($('files-pending').hidden);
  assert($('files-notice').textContent.includes('请核对'));
""")


def test_latest_target_wins_if_device_read_is_delayed():
    run_node(r"""
  load();
  const pendingReads = [];
  customApi = path => {
    if (path === 'admin') return new Promise(resolve => pendingReads.push(resolve));
  };
  document.emit('rmg:files-target', 'lab');
  await flush();
  document.emit('rmg:files-target', 'other');
  await flush();
  assert(pendingReads.length);
  for (const resolve of pendingReads.reverse()) resolve(admin);
  await flush();
  assert.equal($('files-device-name').textContent, 'other');
  assert.deepEqual(listCalls().map(call => call.body.target), ['other']);
  assert.equal(writes().length, 0);
""")


def test_unknown_request_without_an_operation_remains_pending_until_explicit_release():
    run_node(r"""
  await openDrawer();
  await selectFile();
  customApi = (path, method) => {
    if (path === 'files/transfers' && method === 'POST' || path.startsWith('files/requests/'))
      return {id: 'request-only', state: 'unknown', operation_id: null};
  };
  await submitUpload();
  assert(!$('files-pending').hidden);
  $('files-query').click();
  await flush();
  assert(!$('files-pending').hidden);
  confirmValue = false;
  $('files-release-pending').click();
  await flush();
  assert(!$('files-pending').hidden);
  confirmValue = true;
  $('files-release-pending').click();
  await flush();
  assert($('files-pending').hidden);
  assert.equal(writes().length, 1);
""")


def test_recovers_the_pre_upgrade_pending_request_without_resubmitting():
    run_node(r"""
  const request = {request_id: 'ui-file-legacy-1', target: 'lab', expected_target_generation: 'lab-generation',
    expected_target_config_fingerprint: 'lab-config', direction: 'upload', remote_path: '/tmp/legacy.tgz'};
  memory.set('remote-mng.files.pending', JSON.stringify(request));
  records = [{...request, id: 'legacy', operation_id: 'legacy', state: 'succeeded'}];
  await openDrawer();
  assert(calls.some(call => call.path === 'files/requests/ui-file-legacy-1'));
  assert($('files-pending').hidden);
  assert.equal(writes().length, 0);
  assert.equal(uploads.length, 0);
""")


def test_recovered_failed_request_explains_cache_expiry_without_claiming_success():
    run_node(r"""
  await openDrawer();
  await selectFile();
  customApi = (path, method) => {
    if (path === 'files/transfers' && method === 'POST') throw remoteError('manager_unreachable');
    if (path.startsWith('files/requests/')) return {id: 'request-only', state: 'failed', operation_id: null,
      error: {code: 'file_cache_expired', message: 'cache lost'}};
  };
  await submitUpload();
  $('files-query').click();
  await flush();
  assert($('files-pending').hidden);
  assert($('files-active-receipt-detail').textContent.includes('暂存'));
  assert($('files-active-receipt-status').textContent.includes('失败'));
  assert.equal(writes().length, 1);
""")


def test_listing_from_new_config_requires_explicit_rebrowse():
    run_node(r"""
  await openDrawer();
  assert.equal(listCalls().length, 1, 'Opening the drawer browses the initial directory once');
  customApi = path => {
    if (path === 'files/list') {
      admin.revision = 'r2';
      admin.targets[0].file_endpoint.host = 'new-host';
      return {...listing, config_revision: 'r2'};
    }
  };
  await browse();
  assert.equal($('files-entries').children.length, 0);
  assert($('files-notice').textContent.includes('重新打开目录'));
  assert.equal(listCalls().length, 2, 'A stale result does not automatically reissue the browse');
""")


def test_request_only_history_is_read_only_and_fetches_the_original_request():
    run_node(r"""
  records = [{id: 'console-request', request_id: 'ui-file-historical', operation_id: null, target: 'gone',
    state: 'unknown', direction: 'upload', remote_path: '/old/path/package.tar.gz'}];
  load();
  await showRecord({id: 'console-request', request_id: 'ui-file-historical', trigger: opener});
  assert($('files-dialog').open);
  assert($('files-workspace').hidden);
  assert(!$('files-active-receipt').hidden);
  assert($('files-active-receipt-path').textContent.includes('/old/path/package.tar.gz'));
  assert(calls.some(call => call.path === 'files/requests/ui-file-historical'));
  assert.equal(writes().length, 0);
""")


def test_cache_cleanup_from_operations_requires_explicit_confirmation():
    run_node(r"""
  load();
  confirmValue = false;
  document.emit('rmg:file-cache-maintenance', {trigger: opener});
  await flush();
  assert(!calls.some(call => call.path === 'files/cleanup'));
  confirmValue = true;
  document.emit('rmg:file-cache-maintenance', {trigger: opener});
  await flush();
  assert.equal(calls.filter(call => call.path === 'files/cleanup' && call.method === 'POST').length, 1);
  assert($('files-notice').textContent.includes('1 份暂存'));
  assert.equal(writes().length, 0);
""")
