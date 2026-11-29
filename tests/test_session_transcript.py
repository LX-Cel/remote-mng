"""Run byte-cursor merge scenarios against the shipped read-only transcript."""
import json
from pathlib import Path
import shutil

import pytest

from frontend_scenario import run_scenario


NODE = shutil.which("node")
ASSETS = Path(__file__).parents[1] / "src/remote_mng/assets/dashboard"
pytestmark = pytest.mark.skipif(not NODE, reason="Node is required for transcript checks")


def scenario(body):
    scripts = ["terminal-text.js", "session-transcript.js"]
    code = "\n".join((ASSETS / name).read_text(encoding="utf-8") for name in scripts)
    run_scenario(NODE, "const sources=" + json.dumps(code) + ";\n" + HARNESS + "\n(async()=>{" + body + "})();")


HARNESS = r"""
const assert = require('node:assert/strict');
class Element {
  constructor(tag){this.tag=tag;this.children=[];this.scrollHeight=50;this.scrollTop=0;this.clientHeight=50;this.textContent='';}
  append(...items){this.children.push(...items);}
  replaceChildren(){this.children=[];}
  set innerHTML(_){throw Error('HTML parsing is forbidden');}
}
globalThis.document={createElement:tag=>new Element(tag)};
eval(sources);
const host=new Element('section');
const view=rmgSessionTranscript.create(host,{formatCommand(event){
  if (!['agent','cli'].includes(event.actor?.kind) || (!event.command && !event.command_hidden)) return null;
  return {meta:event.outcome==='unknown'?'送达待核实':'已发送',
    text:event.command_hidden?'敏感命令已隐藏':event.command};
}});
const len=text=>Buffer.byteLength(text,'utf8');
const log=(offset,data='',extra={})=>({offset,next_offset:offset+len(data),data,...extra});
const cmd=(sequence,cursor,command,extra={})=>({sequence,cursor,command,actor:{kind:'agent'},...extra});
const parts=()=>host.children.map(el=>el.className==='session-transcript-command'?
  [el.children[0].textContent,el.children[1].textContent]:el.textContent);
"""


def test_multibyte_pages_late_commands_and_continuous_output():
    scenario(r"""
      const prompt='主机😀# ', a='准备\r\n', b='response\r\n', tail='[still running]';
      const start=len(prompt), second=start+len(a);
      view.update(log(0,prompt+a),[cmd(1,second+len(b),'future')]);
      assert.deepEqual(parts(),['主机😀# 准备\n']);
      view.update(log(second,b),[cmd(2,start,'printf "<img>"'),cmd(3,second,'run'),cmd(4,second,'retry?',{outcome:'unknown'})]);
      assert.deepEqual(parts(),[prompt,['已发送','printf "<img>"'],'准备\n',['已发送','run'],
        ['送达待核实','retry?'],'response\n',['已发送','future']]);
      const earlier=host.children[0], at=second+len(b);
      view.update(log(at,tail),[]);
      assert.equal(host.children[0],earlier,'append should preserve previous DOM and current selection');
      assert.equal(parts().at(-1),tail);
      // A re-read with an overlapping UTF-8 page and event page never repeats output or input.
      view.update(log(second,b+tail+'中'),[cmd(3,second,'run')]);
      assert.equal(parts().at(-1),tail+'中'); assert.equal(parts().length,8);
      view.update(log(at+len(tail)+len('中'),'\rcompleted\x1b[K'),[]);
      assert.equal(parts().at(-1),'completed');
    """)


def test_event_does_not_expose_control_string_and_reset_breaks_parser():
    scenario(r"""
      const prefix='before\x1b]52;c;', mid='hidden-payload\x1b\\\x1b[?2', suffix='004hOK';
      view.update(log(0,prefix+mid),[]);
      view.update(log(len(prefix+mid),suffix),[cmd(1,len(prefix),'safe-A'),
        cmd(2,len(prefix+mid),'should-not-appear',{command_hidden:true})]);
      const snapshot=JSON.stringify(parts());
      for(const secret of ['hidden-payload','004h','should-not-appear','52;','2004'])assert(!snapshot.includes(secret),snapshot);
      assert.deepEqual(parts().filter(p=>p!==''),['before',['已发送','safe-A'],['已发送','敏感命令已隐藏'],'OK']);
      view.reset();assert.deepEqual(parts(),[]);
      view.update(log(0,'first\x1b]0;not closed'),[cmd(1,0,'visit')]);
      let gap=100;
      view.update(log(gap,'新😀', {gap:true}),[cmd(2,80,'before rotation'),cmd(3,gap,'after rotation')]);
      assert.deepEqual(parts(),[['已发送','visit'],'first',['已发送','before rotation'],
        '日志已轮转，可用输出从 100 字节处继续。',['已发送','after rotation'],'新😀']);
      view.update(log(gap+len('新😀'),''),[cmd(4,gap+len('新'),'late')]);
      assert.deepEqual(parts().slice(-3),['新',['已发送','late'],'😀']);
    """)


def test_echo_is_kept_and_hidden_events_never_create_a_command():
    scenario(r"""
      const word='printf OK';
      view.update(log(0,word+'\r\nOK'),[cmd(1,0,word),cmd(2,0,'private',{actor:{kind:'console'}})]);
      assert.deepEqual(parts(),[['已发送',word],word+'\nOK']);
      view.update(log(len(word+'\r\nOK')),[cmd(3,len(word+'\r\nOK'),'secret',{command_hidden:true,outcome:'unknown'})]);
      assert.deepEqual(parts().at(-1),['送达待核实','敏感命令已隐藏']);
      view.update(log(len(word+'\r\nOK')),[cmd(3,len(word+'\r\nOK'),'duplicate')]);
      assert(!JSON.stringify(parts()).includes('secret'));
      assert(!JSON.stringify(parts()).includes('duplicate'));
      view.reset();
      view.update(log(0,'another session'),[cmd(1,0,'new')]);assert.deepEqual(parts(),[['已发送','new'],'another session']);
    """)


def test_framed_history_keeps_raw_byte_cursors_and_output_before_command_card():
    scenario(r"""
      const before='编译c', nonce='a'.repeat(32);
      const frame=body=>'\x1eRMG:'+nonce+':'+body+'\x1f';
      const first=frame('BEGIN')+'结果c', last=frame('END:0:hi:0:1')+'lab@qa:~$ ';
      view.update(log(0,before),[cmd(1,len(before),'printf result')],false,true);
      assert.deepEqual(parts(),[before,['已发送','printf result']]);
      view.update(log(len(before),first),[],false,true);
      assert.equal(parts().at(-1),'结果c');
      view.update(log(len(before+first),last),[],true,true);
      assert.equal(parts().at(-1),'结果c\nlab@qa:~$ ');
    """)


def test_retention_is_bounded_and_preserves_parser_continuation_after_pruning():
    scenario(r"""
      const first='very old\n\x1b]52;c;';
      view.update(log(0,first),[cmd(1,0,'very old cmd')]);
      let offset=len(first);
      for(let n=0;n<5;n++){
        const chunk='hidden-clipboard='.repeat(3860);
        view.update(log(offset,chunk),[]);offset+=len(chunk);
      }
      view.update(log(offset,'\x07visible'),[cmd(2,offset-7,'late, inside OSC')]);
      const snapshot=JSON.stringify(parts());
      for(const hidden of ['very old','hidden-clipboard'])assert(!snapshot.includes(hidden),snapshot.slice(0,150));
      assert(snapshot.includes('本页显示范围')&&snapshot.includes('late, inside OSC')&&snapshot.includes('visible'));
      offset+=len('\x07visible');
      for(let n=3;n<1003;n++)view.update(log(offset),[cmd(n,offset,'number '+n)]);
      assert(host.children.length<210,'DOM must remain bounded');
      assert(!JSON.stringify(parts()).includes('"number 3"'));
      assert.deepEqual(parts().at(-1),['已发送','number 1002']);
    """)
