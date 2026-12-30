import * as vscode from "vscode";
import {Doc, str} from "./model";
import {Scope} from "./scope";
import {nonce} from "./ui";
import {chip, escape, Glyph, icon} from "./visual";

export function localTerminalResources(s: Scope): vscode.Uri[] {
    return [vscode.Uri.joinPath(s.extension,"media"),vscode.Uri.joinPath(s.extension,"dist","terminal")];
}

const command = (action:string, text:string, glyph:Glyph) =>
    '<button type="button" class="flat icon-only" aria-label="'+text+'" title="'+text+'" data-action="'+action+'">'+icon(glyph)+'</button>';

function tools(s: Scope, name:string, id:string): string {
    return '<header><div class="device-bar"><div class="device-name">'+chip(name)+
        '<button type="button" title="切换设备" data-action="switch" class="flat"><strong id="terminal-device">'+escape(name)+'</strong>'+icon("down")+
        '</button></div><nav class="segments" aria-label="当前设备"><button data-action="overview">概览</button>'+
        '<button data-action="verify">验证</button><span aria-current="page">终端</span><button data-action="files">文件</button></nav>'+
        '<div class="primary-group"><button id="main" class="primary" data-action="pair" disabled>配对此窗口</button>'+
        command("more","其他操作","menu")+'</div></div>'+
        '<div class="identity"><button data-action="sessions" class="flat" title="'+escape(id)+'"><i id="connection"></i>'+
        '<strong id="session-name">终端</strong>'+icon("down")+'</button><span id="protocol"></span>'+
        '<span>'+icon("agent")+'输入方 <strong id="writer" role="status">读取中</strong></span>'+
        '<span>'+icon("link")+'<span id="paired">核对配对</span></span><span>'+icon("lock")+'<span id="mode">仅观察</span></span>'+
        '<small>'+escape(s.title)+'</small></div></header>';
}

function transcript(dockable:boolean): string {
    return '<section class="transcript"><div class="output-tools"><h2>终端输出</h2>'+
        '<div class="font-tools" role="group" aria-label="终端字号">'+
        '<button class="flat" id="font-down" aria-label="缩小字号" title="缩小字号 (Ctrl+-)">−</button>'+
        '<button class="flat" id="font-size" aria-label="还原字号" title="还原字号 (Ctrl+0)">16</button>'+
        '<button class="flat" id="font-up" aria-label="放大字号" title="放大字号 (Ctrl++)">+</button></div>'+
        '<button class="flat icon-only" title="复制所选输出" aria-label="复制所选输出" id="copy" disabled>'+icon("copy")+'</button>'+
        '<button class="flat icon-only" title="查找原始记录" aria-label="查找原始记录" id="find">'+icon("search")+'</button>'+
        (dockable ? command("dock","在底部观察","layers") : "")+
        '<button id="toggle" class="flat icon-only" title="显示或隐藏记录" aria-label="显示或隐藏记录" aria-controls="history" aria-expanded="true">'+
        icon("history")+'</button></div><div id="screen" aria-label="设备终端"></div>'+
        '<button class="primary" id="bottom" hidden>'+icon("down")+'回到最新</button></section>'+
        '<aside id="history"><div class="segments" aria-label="终端历史" role="tablist">'+
        '<button id="commands-tab" role="tab" aria-controls="commands" aria-selected="true">命令记录</button>'+
        '<button id="events-tab" role="tab" aria-controls="events" aria-selected="false" tabindex="-1">交接记录</button></div>'+
        '<div id="commands" role="tabpanel" aria-labelledby="commands-tab"><div class="items"><p>正在读取…</p></div>'+
        '<div class="history-tools"><button class="quiet" data-action="blocks">全部命令'+icon("expand")+'</button>'+
        command("refreshBlocks","刷新命令记录","refresh")+'</div></div>'+
        '<div id="events" role="tabpanel" aria-labelledby="events-tab" hidden><div class="items"><p>暂无交接记录。</p></div></div>'+
        '<button class="flat" data-action="console">'+icon("expand")+'原控制台</button></aside>';
}

export function terminalHtml(w:vscode.Webview,s:Scope,session:Doc,dock = false, key = nonce()): string {
    const name = str(session.target_display_name) || str(session.target), id = str(session.id);
    const [media,assets] = localTerminalResources(s) as [vscode.Uri,vscode.Uri];
    const uri = (folder: vscode.Uri,file: string) => w.asWebviewUri(vscode.Uri.joinPath(folder,file)).toString();
    const script = (folder: vscode.Uri,file: string) => '<script nonce="' + key + '" src="' + uri(folder,file) + '"></script>';
    const style = (folder:vscode.Uri,file:string) => '<link rel="stylesheet" href="'+uri(folder,file)+'">';
    const body = dock ? '<header class="dock"><strong>'+escape(name)+'</strong><span id="writer">读取中</span>'+
        '<span>'+icon("lock")+'仅观察</span><span id="mode" role="status"></span>'+
        '<button class="quiet" data-action="open">'+icon("expand")+'展开终端</button>'+
        command("stop","停止观察","close")+'</header><div id="screen" aria-label="只读终端输出"></div>'+
        '<button id="bottom" class="primary" hidden>回到最新</button>' :
        tools(s,name,id)+'<div id="pairing" hidden></div>'+
        '<main>'+transcript(!!s.nav?.observe)+'</main><footer><span class="hint">'+icon("info")+
        '<span id="note" role="status"></span><span id="guidance">核对原终端中</span></span><span id="cursor"></span></footer>';
    return '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">' +
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; base-uri \'none\'; form-action \'none\'; ' +
        'style-src ' + w.cspSource + ' \'nonce-' + key + '\'; script-src \'nonce-' + key + '\'">' +
        '<meta name="rmg-style-nonce" content="' + key + '"><meta name="viewport" content="width=device-width, initial-scale=1">' +
        style(media,"base.css")+style(assets,"xterm.css")+style(media,"terminal.css")+
        '</head><body>' + body +
        script(assets,"xterm.js")+script(assets,"xterm-fit.js")+script(assets,"terminal-text.js")+
        script(media,"viewport.js")+script(media,dock ? "observer.js" : "terminal.js")+'</body></html>';
}
