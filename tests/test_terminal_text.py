"""Check the browser's bounded text projection independently of HTTP and session state."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from remote_mng.session_shell import enable_command, frame_command


NODE = shutil.which("node")
SCRIPT = Path(__file__).parents[1] / "src/remote_mng/assets/dashboard/terminal-text.js"
pytestmark = pytest.mark.skipif(not NODE, reason="Node is required for terminal display checks")


def run_node(script):
    harness = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const context = {};
vm.runInNewContext(fs.readFileSync(SCRIPT, 'utf8'), context);
function fixture(maxChars) {
  const element = {textContent: ''};
  Object.defineProperty(element, 'innerHTML', {set() { throw Error('HTML must never be interpreted'); }});
  const view = context.RmgTerminalText.createView(element, {maxChars});
  return {element, view};
}
""".replace("SCRIPT", json.dumps(str(SCRIPT)))
    completed = subprocess.run([NODE, "-e", harness + script], capture_output=True, text=True, timeout=20)
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_shell_banner_and_unicode_are_correct_at_every_page_boundary():
    run_node(r"""
const raw = 'Welcome\r\n\x1b[?2004h\x1b]0;root@host: ~\x07\x1b[01;32mroot@host\x1b[00m:~# echo 中文😀\r\n中文😀\r\n';
const expected = 'Welcome\nroot@host:~# echo 中文😀\n中文😀\n';
for (let split = 0; split <= raw.length; split++) {
  const {element, view} = fixture();
  view.write(raw.slice(0, split)); view.write(raw.slice(split));
  assert.equal(element.textContent, expected, 'split at UTF-16 index ' + split);
}
const {element, view} = fixture();
for (const character of raw.split('')) view.write(character);
assert.equal(element.textContent, expected);
""")


def test_shared_shell_display_filters_real_bash_wrapped_echo_and_markers_at_each_split():
    nonce = "a6858f61f576e082093ff4146316c5ae"
    run_node(r"""
const nonce = NONCE;
const probe = PROBE;
const command = COMMAND;
const frame = body => '\x1eRMG:' + nonce + ':' + body + '\x1f';
const pasteOn = '\x1b[?2004h', pasteOff = '\x1b[?2004l';
const prompt = pasteOn + 'lab@qa:~$ ';
// GNU Readline inserts CR at a wrap, sometimes repainting the last
// character. Wrapping can fall inside the wrapper's literals or nonces.
function wrap(text) {
  let wrapped = text[0] + '\r' + text[0];
  for(let at = 1; at < text.length; at++) {
    wrapped += text[at];
    if(at % 39 === 0 && at + 1 < text.length) wrapped += '\r' + (at % 2 ? text[at] : '');
  }
  return wrapped + '\r\n' + pasteOff + '\r';
}
const body = '\x1b[32m结果😀\x1b[0m';
const raw = 'Welcome\r\n' + prompt +
  wrap(probe) + frame('READY:himBHs:500:5:bf:8a3b:3:1c:7f') + prompt +
  wrap(command) + frame('BEGIN') + body +
  frame('END:0:himBHs:500:5:bf:8a3b:3:1c:7f') + prompt;
const expected = 'Welcome\r\n' + prompt + pasteOff + '\r\n' + prompt + pasteOff + '\r\n' +
  body + '\r\n' + prompt;
for (let split = 0; split <= raw.length; split++) {
  const projector = context.RmgTerminalText.createShellDisplay();
  const display = projector.write(raw.slice(0, split)) + projector.write(raw.slice(split), true);
  assert.equal(display, expected, 'ANSI bytes at page split ' + split);
  const element = {textContent: ''};
  const view = context.RmgTerminalText.createView(element, {shellDisplay: true});
  view.write(raw.slice(0, split)); view.write(raw.slice(split), true);
  assert.equal(element.textContent, 'Welcome\nlab@qa:~$ \nlab@qa:~$ \n结果😀\nlab@qa:~$ ');
}
const live = context.RmgTerminalText.createShellDisplay();
assert.equal(live.write(prompt + frame('BEGIN'), false, true), prompt + '\r\n');
assert.equal(live.write('abc', false, true), 'abc', 'business stdout streams while the command runs');
assert.equal(live.write('\x1b[0m\r\n' + frame('END:0:hi:0:1') + prompt, true, true),
  '\x1b[0m\r\n' + prompt, 'no extra blank row when stdout already ended with newline');
assert.equal(live.write('c', true, true), 'c', 'idle human input echoes without waiting for further characters');
""".replace("NONCE", json.dumps(nonce)).replace("PROBE", json.dumps(enable_command(nonce))).replace(
        "COMMAND", json.dumps(frame_command("/opt/rmg-lab/native-build/verify.sh", nonce))))



def test_shared_shell_projector_echoes_original_command_and_anchors_every_utf8_page_split():
    nonce = "a6858f61f576e082093ff4146316c5ae"
    command = "printf '%s\\n' '中文😀'\nprintf 'done\\n'"
    run_node(r"""
const nonce = NONCE;
const command = COMMAND;
const wrapper = WRAPPER;
const marker = name => '\x1eRMG:' + nonce + ':' + name + '\x1f';
const begin = marker('BEGIN');
const end = marker('END:0:hi:0:1');
const prompt = '\x1b[32mlab@build\x1b[0m:~$ ';
const output = '中文😀\r\ndone\r\n';
const body = wrapper + '\r\n\x1b[?2004l\r';
const label = '命令 › ';
const byteLength = input => Buffer.byteLength(input, 'utf8');
for (const echo of [body, '']) {
  const prefix = '登录😀\r\n' + prompt;
  const beforeBegin = prefix + echo;
  const raw = beforeBegin + begin + output + end + prompt;
  const binding = {offset: byteLength(beforeBegin), nonce, id: 'original-operation', command};
  const markerEnd = binding.offset + byteLength(begin);
  for (let split = 0; split <= raw.length; split++) {
    // Web pages receive valid UTF-8, so a split cannot bisect a code point.
    if (/[\uDC00-\uDFFF]/.test(raw[split] || '')) continue;
    const projector = context.RmgTerminalText.createShellDisplay();
    let full = '', offsets = [];
    const pages = [raw.slice(0, split), raw.slice(split)];
    let cursor = 0;
    for (const data of pages) {
      const next = cursor + byteLength(data);
      const frames = cursor < markerEnd && next >= markerEnd ? [binding] : [];
      const page = projector.projectPage({data, offset: cursor, command_frames: frames}, next === byteLength(raw), true);
      offsets.push(...page.anchors.map(anchor => ({id: anchor.id, index: full.length + anchor.index})));
      full += page.data;
      cursor = next;
    }
    const renderedCommand = command.replaceAll('\n', '\r\n');
    const displayedPrefix = prefix + (echo ? '\x1b[?2004l' : '\r\n' + label);
    assert.equal(full, displayedPrefix + renderedCommand + '\r\n' + output + prompt, 'split ' + split);
    assert.deepEqual(JSON.parse(JSON.stringify(offsets)), [{id: binding.id, index: displayedPrefix.length}]);
  }
}
""".replace("NONCE", json.dumps(nonce)).replace("COMMAND", json.dumps(command)).replace(
        "WRAPPER", json.dumps(frame_command(command, nonce))))


def test_shared_shell_projector_uses_exact_offset_nonce_and_keeps_ansi_and_secrets_inert():
    run_node(r"""
const nonce = 'c'.repeat(32);
const begin = '\x1eRMG:' + nonce + ':BEGIN\x1f';
const end = '\x1eRMG:' + nonce + ':END:0:hi:0:1\x1f';
const prompt = 'lab@qa:~$ ';
const content = begin + '\x1b[34mreal output\x1b[0m\r\n' + end + prompt;
const binding = {offset: prompt.length, nonce, id: 'receipt', command: 'echo private'};
function project(data, command_frames, offset = 0) {
  return context.RmgTerminalText.createShellDisplay().projectPage({data, offset, command_frames}, true, true);
}
const raw = prompt + content;
for (const frame of [{...binding, offset: binding.offset + 1}, {...binding, nonce: 'd'.repeat(32)}]) {
  const page = project(raw, [frame]);
  assert.equal(page.anchors.length, 0);
  assert.equal(page.data, prompt + '\r\n\x1b[34mreal output\x1b[0m\r\n' + prompt);
}
const sensitive = project(raw, [{...binding, hidden: true}]);
assert.equal(sensitive.data, prompt + '\r\n命令 › 敏感命令已隐藏\r\n\x1b[34mreal output\x1b[0m\r\n' + prompt);
assert.equal(sensitive.anchors.length, 1);
const control = project(raw, [{...binding, command: 'printf \x1b]0;fake\x07 \u202e'}]);
assert(control.data.includes('printf \\u001b]0;fake\\u0007 \\u202e'));
const oscPrefix = '\x1b]0;';
const osc = oscPrefix + begin + '\x07normal\r\n';
const insideOsc = project(osc, [{...binding, offset: oscPrefix.length}]);
assert.equal(insideOsc.anchors.length, 0);
assert.equal(insideOsc.data, osc);
const intact = project('normal\r\n', [binding], binding.offset + begin.length);
assert.equal(intact.data, 'normal\r\n');
assert.equal(intact.anchors.length, 0);
const projector = context.RmgTerminalText.createShellDisplay();
const first = projector.projectPage({data: raw, offset: 0, command_frames: [binding]}, false, true);
const repeated = projector.projectPage({data: raw, offset: raw.length,
  command_frames: [{...binding, offset: raw.length + binding.offset}]}, true, true);
assert.equal(first.anchors.length, 1);
assert.equal(repeated.anchors.length, 0);
assert(!repeated.data.includes(binding.command));
projector.reset();
assert.equal(projector.projectPage({data: raw, offset: 0, command_frames: [binding]}, true, true).anchors.length, 1);
""")


def test_unrelated_terminal_text_and_unclosed_display_prefix_are_preserved():
    run_node(r"""
const projector = context.RmgTerminalText.createShellDisplay();
const unrelated = 'RMG: ordinary text\r\n\x1eRMG:' + 'a'.repeat(32) + ':END:0:hi:0:1\x1f';
const binary = '\x1eRMG:' + 'a'.repeat(32) + ':BEGIN\x1f';
assert.equal(projector.write(unrelated + binary, true), unrelated + binary);
assert.equal(projector.write(unrelated, true, true), unrelated);
const echoPrefix = "command printf '\\036%s%s";
assert.equal(projector.write('prior ' + echoPrefix.slice(0, 15)), 'prior ');
assert.equal(projector.write(echoPrefix.slice(15), true), echoPrefix);
projector.write(echoPrefix.slice(0, 15));
projector.reset();
assert.equal(projector.write('new text', true), 'new text');
""")


def test_control_strings_never_expose_payloads_and_accept_each_terminator():
    run_node(r"""
const cases = [
  ['\x1b]0;hidden\x07', ''], ['\x1b]0;hidden\x1b\\', ''],
  ['\x9d0;hidden\x9c', ''], ['\x1bPdata\x07still hidden\x1b\\', ''],
  ['\x90data\x9c', ''], ['\x1b_secret\x1b\\', ''],
  ['\x1b^secret\x1b\\', ''], ['\x1bXsecret\x1b\\', ''],
  ['\x1b(B', ''], ['\x9b31mred\x9b0m', 'red'],
];
for (const [raw, expected] of cases) {
  for (let split = 0; split <= raw.length; split++) {
    const {element, view} = fixture();
    view.write('before' + raw.slice(0, split)); view.write(raw.slice(split) + 'after');
    assert.equal(element.textContent, 'before' + expected + 'after');
  }
}
const {element, view} = fixture();
view.write('safe\x1b]52;clipboard;' + 'hidden'.repeat(500000));
assert.equal(element.textContent, 'safe');
view.write('\x1b'); view.write('\\visible');
assert.equal(element.textContent, 'safevisible');
view.write('\x1b[' + '9'.repeat(10000)); view.write('mplain');
assert.equal(element.textContent, 'safevisibleplain');
""")


def test_carriage_return_backspace_and_common_cursor_erase_operations():
    run_node(r"""
const cases = [
  ['Downloading 0%\rDownloading 50%\x1b[K\rDownloading 100%\x1b[K\nDone', 'Downloading 100%\nDone'],
  ['abcdef\rxy\x1b[K', 'xy'], ['abc\b\bX', 'aXc'], ['A\tB', 'A       B'],
  ['abcdef\r\x1b[3C\x1b[2P', 'abcf'], ['abcd\r\x1b[2C\x1b[2@', 'ab  cd'],
  ['abcd\r\x1b[C\x1b[2X', 'a  d'], ['abcdef\r\x1b[2C\x1b[1K', '   def'],
  ['abcdef\r\x1b[3C\x1b[2KZ', '   Z'],
  ['old\nstatus 0%\x1b[A\rNEW\x1b[K', 'NEW\nstatus 0%'],
  ['abc\x1b[sXYZ\x1b[u!', 'abc!YZ'], ['abc\x1b7XYZ\x1b8!', 'abc!YZ'],
  ['old output\x1b[2J\x1b[Hfresh', 'fresh'],
  ['first\nsecond\x1b[H\x1b[Jreplacement', 'replacement'],
];
for (const [raw, expected] of cases) {
  const {element, view} = fixture();
  for (const character of raw) view.write(character);
  assert.equal(element.textContent, expected, JSON.stringify(raw));
}
""")


def test_text_record_uses_terminal_columns_when_editing_wide_and_combining_text():
    run_node(r"""
const cases = [
  ['中A\x1b[3GZ', '中Z'], ['界A\x1b[3G\x1b[K', '界'],
  ['e\u0301A\x1b[2GZ', 'e\u0301Z'], ['中\u0301A\x1b[3GZ', '中\u0301Z'],
  ['𠀀A\x1b[3GZ', '𠀀Z'], ['中文\tX', '中文    X'],
  ['中A\rX', 'X A'], ['中AB\x1b[2GZ', ' ZAB'], ['abc\r你', '你c'],
  ['中A\x1b[2G\x1b[P', ' A'], ['中A\x1b[2G\x1b[@', '   A'],
  ['中A\r\x1b[X', '  A'], ['中A\r\x1b[1K', '  A'],
  ['ab中d\x1b[2G界', 'a界 d'], ['中A\x1b[2G\x1b[K!', ' !'],
];
for (const [raw, expected] of cases) {
  for (let split = 0; split <= raw.length; split++) {
    const {element, view} = fixture();
    view.write(raw.slice(0, split)); view.write(raw.slice(split));
    assert.equal(element.textContent, expected, JSON.stringify(raw) + ' at ' + split);
  }
}
const tiny = fixture(3);
tiny.view.write('甲乙丙丁戊己');
assert.equal(tiny.element.textContent, '丁戊己');
tiny.view.write('\x1b[5G庚');
assert.equal(tiny.element.textContent, '丁戊庚');
tiny.view.write('\rX');
assert.equal(tiny.element.textContent, ' 戊庚');
const batch = fixture();
batch.view.write('中文'.repeat(100000) + '\r好');
assert.equal(batch.element.textContent, '好文' + '中文'.repeat(99999));
""")


def test_reset_and_stream_break_clear_pending_sequences_without_mixing_views():
    run_node(r"""
const left = fixture(); const right = fixture();
left.view.write('left\x1b]0;private'); right.view.write('right\x1b[31');
left.view.breakStream('[日志缺口]'); left.view.write('new output');
assert.equal(left.element.textContent, 'left\n[日志缺口]\nnew output');
right.view.write('mred'); assert.equal(right.element.textContent, 'rightred');
left.view.write('\x1b['); left.view.reset('切换会话\n'); left.view.write('plain');
assert.equal(left.element.textContent, '切换会话\nplain');
right.view.reset(); assert.equal(right.element.textContent, '');
left.view.write('<img src=x onerror=alert(1)>');
assert(left.element.textContent.endsWith('<img src=x onerror=alert(1)>'));
""")


def test_display_budget_and_malicious_cursor_parameters_are_bounded():
    run_node(r"""
const {element, view} = fixture(17);
view.write('x'.repeat(20000) + 'latest');
assert.equal(element.textContent, 'x'.repeat(11) + 'latest');
view.reset(); view.write(('line\n').repeat(12000) + 'latest');
assert(element.textContent.length <= 17); assert(element.textContent.endsWith('latest'));
view.reset(); view.write('\x1b[999999999999999999999999C!');
assert(element.textContent.length <= 17); assert(element.textContent.endsWith('!'));
view.write('\x1b[999999999999999999999999B!');
assert(element.textContent.length <= 17); assert(element.textContent.endsWith('!'));
view.write('\x1b[999999999999999999999999;999999999999999999999999H!');
assert(element.textContent.length <= 17); assert(element.textContent.includes('!'));
const tiny = fixture(1);
tiny.view.write('😀'); assert.equal(tiny.element.textContent, '');
tiny.view.write('中'); assert.equal(tiny.element.textContent, '中');
// More than 10000 ordinary lines must continue rather than freeze the cursor.
const normal = fixture();
normal.view.write(Array.from({length: 10050}, (_, index) => String(index)).join('\n'));
assert(normal.element.textContent.endsWith('\n10049'));
assert(normal.element.textContent.split('\n').length <= 10000);
// One normal HTTP log page can contain thousands of malicious cursor moves.
// This case used to allocate up to 600000 individual blank line objects.
const jumps = fixture();
const start = Date.now();
jumps.view.write(('\x1b[999999999999B').repeat(2000) + 'tail');
assert(jumps.element.textContent.endsWith('tail'));
assert(jumps.element.textContent.split('\n').length <= 10000);
assert(jumps.element.textContent.length <= 600000);
jumps.view.write(('\x1b[999999999999;999999999999H').repeat(1200) + '!');
assert(jumps.element.textContent.includes('!'));
assert(jumps.element.textContent.split('\n').length <= 10000);
assert(Date.now() - start < 3000, 'cursor projection must not stall on a log page');
""")


def test_shell_geometry_guard_accepts_split_text_color_titles_and_hyperlinks():
    run_node(r"""
const safe = '中文😀\ttext\r\r\n' +
  '\x1b[?25lbusy\x07\x1b[?25h\r\n' +
  '\x1b[38:2::42:100:200mcolored\x1b[m\x9b1;34mblue\x1b[0m' +
  '\x1b[?2004hprompt\x1b[K\x1b[0K\x1b[?2004l\r\n' +
  '\x1b]0;window title\x07\x1b]1;icon\x1b\\\x9d2;other title\x9c' +
  '\x1b]8;id=one;https://example.invalid/file\x1b\\link\x1b]8;;\x07';
for (let split = 0; split <= safe.length; split++) {
  const guard = context.RmgTerminalText.createGeometryGuard();
  assert.equal(guard.accept(safe.slice(0, split)), true, 'prefix at ' + split);
  assert.equal(guard.accept(safe.slice(split)), true, 'suffix at ' + split);
}
const guard = context.RmgTerminalText.createGeometryGuard();
for (const character of safe) assert.equal(guard.accept(character), true);
""")


def test_shell_geometry_guard_accepts_bash_carriage_return_at_a_known_empty_column():
    run_node(r"""
const bash = '\x1b[?2004hfixture-prompt$ printf RESULT\r\n' +
  '\x1b[?2004l\rRESULT\r\n\x1b[?2004hfixture-prompt$ ';
for (const safe of ['\r\rstart', '\r\n\x1b[31m\rcolored', bash]) {
  for (let split = 0; split <= safe.length; split++) {
    const guard = context.RmgTerminalText.createGeometryGuard();
    assert.equal(guard.accept(safe.slice(0, split)), true, 'prefix at ' + split);
    assert.equal(guard.accept(safe.slice(split)), true, 'suffix at ' + split);
  }
}
for (const before of ['progress 10%', '\t', 'text\n', 'text\x1b[?2004l', 'text\x1b[K']) {
  const guard = context.RmgTerminalText.createGeometryGuard();
  assert.equal(guard.accept(before + '\r'), true);
  assert.equal(guard.accept('overwritten'), false, 'must retain the original grid for ' + JSON.stringify(before));
  guard.reset();
  assert.equal(guard.accept('\rreset'), true);
}
""")


def test_shell_geometry_guard_fits_an_unwrapped_prompt_cleared_before_redraw():
    run_node(r"""
const prompt = 'lab-build@fixture:~$ ';
for (const clear of ['\x1b[K', '\x1b[0K', '\x9bK', '\x9b0K']) {
  const safe = prompt + '\r' + clear + '\x1b[32mreplacement\x1b[0m\r\n' + 'x'.repeat(120) + '\r\n';
  for (let split = 0; split <= safe.length; split++) {
    const guard = context.RmgTerminalText.createGeometryGuard();
    assert.equal(guard.accept(safe.slice(0, split), 80), true, 'prefix at ' + split);
    assert.equal(guard.accept(safe.slice(split), 80), true, 'suffix at ' + split);
    assert.equal(guard.minimumColumns(), prompt.length + 1);
    guard.reset();
    assert.equal(guard.minimumColumns(), 0);
  }
}
const wide = context.RmgTerminalText.createGeometryGuard();
assert.equal(wide.accept('界😀a\r\x1b[0Kdone', 10), true);
assert.equal(wide.minimumColumns(), 6, 'reserve up to two cells for each non-ASCII code point');
""")


def test_shell_geometry_guard_rejects_cursor_rewrites_and_unproven_prompt_clears():
    run_node(r"""
const cases = [
  ['progress 10%\r99%', 80],
  ['prompt\r\x1b[2Kother', 80],
  ['prompt\r\x1b[Hother', 80],
  ['prompt\r\x1b]0;new title\x07other', 80],
  ['prompt\r\x1b[?1049hother', 80],
  ['prompt\t\r\x1b[Kother', 80],
  ['prompt\nnext\r\x1b[Kother', 80],
  ['12345\r\x1b[Kother', 5],
  ['123456\r\x1b[Kother', 5],
  ['prompt\r\x1b[Kother', 0],
  ['p\r\x1b[K' + 'x'.repeat(90) + '\r\x1b[Kother', 80],
];
for (const [stream, columns] of cases) {
  for (let split = 0; split <= stream.length; split++) {
    const guard = context.RmgTerminalText.createGeometryGuard();
    assert.equal(guard.accept(stream.slice(0, split), columns) &&
      guard.accept(stream.slice(split), columns), false, JSON.stringify(stream));
    assert.equal(guard.accept('still fixed', columns), false);
  }
}
""")


def test_shell_geometry_guard_rejects_screen_controls_before_the_page_is_painted():
    run_node(r"""
const unsafe = [
  '\x1b[A', '\x1b[20;5f', '\x1b[2J', '\x1b[1K', '\x1b[2K', '\x1b[1;24r',
  '\x1b[?6h', '\x1b[?1049h', '\x1b[?47l', '\x9b?1047h', '\x1bc',
  '\x1b7', '\x1b[20;32H', '\x1b]52;c;clipboard\x07', '\x1b]8;broken\x07',
  '\x1b]2;malformed\x1b[J', '\x1bP$qm\x1b\\', 'progress 10%\rprogress rewrite',
  '\b', '\x0b', '\x7f', '\x1b[' + '1'.repeat(257), '\x1b]0;' + 'x'.repeat(4097),
];
for (const action of unsafe) {
  for (let split = 0; split <= action.length; split++) {
    const guard = context.RmgTerminalText.createGeometryGuard();
    const prefix = guard.accept('safe\r\n' + action.slice(0, split));
    const suffix = guard.accept(action.slice(split) + '\r\nmore');
    assert.equal(prefix && suffix, false, JSON.stringify(action.slice(0, 15)));
    assert.equal(guard.accept('ordinary data'), false, 'fallback remains sticky');
    guard.reset();
    assert.equal(guard.accept('ordinary data\r\n'), true);
  }
}
const guard = context.RmgTerminalText.createGeometryGuard();
assert.equal(guard.accept('safe\r'), true);
assert.equal(guard.accept('\n\x1b[?10'), true);
assert.equal(guard.accept('49hfirst screen row'), false);
guard.reset();
assert.equal(guard.accept('\x1b['), true);
guard.reset();
assert.equal(guard.accept('2J as printed text'), true);
""")
