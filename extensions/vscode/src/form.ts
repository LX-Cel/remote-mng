import {prefix} from "./release";
import * as vscode from "vscode";
import {Doc, doc, errorMessage, Failure, publicData, str} from "./model";
import {Scope} from "./scope";
import {escape, nonce} from "./ui";

import {Group, inputs, validateFields, Values} from "./fields";
export type {Field, Values} from "./fields";

export function form(s: Scope, title: string, description: string, groups: Group[], button: string,
    submit: (values: Values) => Promise<boolean | undefined>,
    alternate?: {label:string; open:(values:Doc) => Promise<void|false>}): void {
    const media = vscode.Uri.joinPath(s.extension,"media");
    const panel = vscode.window.createWebviewPanel(prefix + "form",title,vscode.ViewColumn.Active,
        {enableScripts:true,enableCommandUris:false,localResourceRoots:[media],retainContextWhenHidden:true});
    s.disposables.push(panel);
    const w = panel.webview;
    const res = (file: string) => w.asWebviewUri(vscode.Uri.joinPath(media,file)).toString();
    const key = nonce();
    const list = groups.flatMap(g => g.fields);
    let busy = false,closed = false;
    panel.onDidDispose(() => { closed = true; });
    w.onDidReceiveMessage(async (value: unknown) => {
        const message = doc(value);
        if (busy || closed || !panel.active || message.id !== key) return;
        if (message.type === "cancel") { panel.dispose(); return; }
        if (message.type !== "review" && !(message.type === "alternate" && alternate)) return;
        busy = true;
        let notice = "", field = "";
        try {
            const input = doc(message.values);
            s.active();
            if (message.type === "alternate" && alternate) {
                if(await alternate.open(input)!==false)panel.dispose();
                return;
            }
            const result = validateFields(list,input);
            if (await submit(result)) panel.dispose();
        } catch (e) { notice = errorMessage(e); field = e instanceof Failure ? str(e.details.field) : ""; }
        finally { busy = false; if (!closed) await w.postMessage(field ? {notice,field} : {notice}); }
    });
    w.html = '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">' +
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; base-uri \'none\'; form-action \'none\'; style-src ' +
        w.cspSource + '; script-src \'nonce-' + key + '\'"><link rel="stylesheet" href="' + res("base.css")+'"><link rel="stylesheet" href="'+res("detail.css") +
        '"></head><body><main class="form"><header><div class="eyebrow">' + escape(s.title) + '</div><h1>' + escape(title) +
        '</h1><p>' + escape(description) + '</p></header><form autocomplete="off">' + inputs(groups) +
        '<footer><div role="alert"></div><div class="actions"><button type="submit" class="primary">' + escape(button) +
        '</button>' + (alternate ? '<button type="button" id="alternate">'+escape(alternate.label)+'</button>' : '')+
        '<button type="button" id="cancel">取消</button></div></footer></form></main>' +
        '<script nonce="' + key + '" src="' + res("form.js") + '"></script></body></html>';
}

export function differences(result: Doc): string {
    const diff = Array.isArray(result.diff) ? result.diff.map(row => doc(publicData(row))) : [];
    const text = (v: unknown) => typeof v === "object" && v !== null ? JSON.stringify(v) : str(v,"未设置");
    return diff.map(row => /password|token|secret|passphrase|private|credential|client_keys/i.test(str(row.field)) ?
        str(row.field) + "   [受保护的配置]" : str(row.field) + "   " + text(row.before ?? row.old) + " → " + text(row.after ?? row.new))
        .join("\n").slice(0,2400);
}
