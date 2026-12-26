import * as vscode from "vscode";
import {Doc, doc, errorMessage, Failure, publicData, str} from "./model";
import {Scope} from "./scope";
import {escape, nonce} from "./ui";

export interface Field {
    name: string; label: string; initial?: unknown; help?: string; required?: boolean; wide?: boolean;
    hint?: string; options?: [string,string][]; lines?: number; when?: [string,string];
    type?: "number"|"text"; decimal?: boolean; min?: number; max?: number; locked?: boolean;
}
interface Group { title: string; fields: Field[]; advanced?: boolean }
export type Values = Record<string,string>;
const attr = (value: unknown) => str(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;")
    .replaceAll('"',"&quot;").replaceAll("'","&#39;").replace(/\n/g,"&#10;");

function control(f: Field): string {
    const common = ' id="' + attr(f.name) + '" name="' + attr(f.name) + '" ' +
        (f.locked ? "readonly " : "") + (f.required ? "required " : "") + 'placeholder="' + attr(f.hint) + '"' +
        (f.help ? ' aria-describedby="' + attr(f.name) + '-help"' : "");
    const value = str(f.initial);
    let input: string;
    if (f.options) input = '<select' + common + '>' + f.options.map(([v,title]) =>
        '<option value="' + attr(v) + '"' + (v === value ? " selected" : "") + '>' + escape(title) + '</option>').join("") + '</select>';
    else if (f.lines) input = '<textarea rows="' + f.lines + '" maxlength="131072" spellcheck="false"' +
        common + '>' + attr(value) + '</textarea>';
    else input = '<input type="' + (f.type || "text") + '" value="' + attr(value) + '" maxlength="4096"' +
        (f.decimal ? ' step="any"' : "") + (f.min !== undefined ? ' min="' + f.min + '"' : "") + (f.max !== undefined ? ' max="' + f.max + '"' : "") + common + '>';
    return '<div class="field' + (f.wide || f.lines ? " full" : "") + '"' +
        (f.when ? ' data-when="' + attr(f.when[0]) + '" data-is="' + attr(f.when[1]) + '"' : "") +
        '><label for="' + attr(f.name) + '">' + escape(f.label) + (f.required ? ' <span aria-hidden="true">*</span>' : "") +
        '</label>' + input + (f.help ? '<small id="' + attr(f.name) + '-help">' + escape(f.help) + '</small>' : "") + '</div>';
}

export function form(s: Scope, title: string, description: string, groups: Group[], button: string,
    submit: (values: Values) => Promise<boolean | undefined>): void {
    const media = vscode.Uri.joinPath(s.extension,"media");
    const panel = vscode.window.createWebviewPanel("remoteMng.form",title,vscode.ViewColumn.Active,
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
        if (message.type !== "review") return;
        busy = true;
        let notice = "";
        try {
            const input = doc(message.values);
            const result: Values = Object.create(null);
            for (const f of list) {
                if (f.when && result[f.when[0]] !== f.when[1]) { result[f.name] = ""; continue; }
                const field = f.locked ? str(f.initial) : input[f.name] ?? "";
                const number = Number(field);
                if (typeof field !== "string" || field.length > (f.lines ? 131072 : 4096) || field.includes("\0") ||
                    (f.required && !field.trim()) || (f.options && !f.options.some(([v]) => v === field)) ||
                    (f.type === "number" && field && (!Number.isFinite(number) || (!f.decimal && !Number.isInteger(number)) ||
                        (f.min !== undefined && number < f.min) || (f.max !== undefined && number > f.max)))) {
                    throw new Failure("invalid_field","请核对「" + f.label + "」。");
                }
                result[f.name] = field;
            }
            s.active();
            if (await submit(result)) panel.dispose();
        } catch (e) { notice = errorMessage(e); }
        finally { busy = false; if (!closed) await w.postMessage({notice}); }
    });
    const section = (g: Group) => {
        const fields = '<div class="fields">' + g.fields.map(control).join("") + '</div>';
        return g.advanced ? '<details><summary>' + escape(g.title) + '</summary>' + fields + '</details>' :
            '<section><h2>' + escape(g.title) + '</h2>' + fields + '</section>';
    };
    w.html = '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">' +
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; base-uri \'none\'; form-action \'none\'; style-src ' +
        w.cspSource + '; script-src \'nonce-' + key + '\'"><link rel="stylesheet" href="' + res("detail.css") +
        '"></head><body><main class="form"><header><div class="eyebrow">' + escape(s.title) + '</div><h1>' + escape(title) +
        '</h1><p>' + escape(description) + '</p></header><form autocomplete="off">' + groups.map(section).join("") +
        '<footer><div role="alert"></div><div class="actions"><button type="submit" class="primary">' + escape(button) +
        '</button><button type="button" id="cancel">取消</button></div></footer></form></main>' +
        '<script nonce="' + key + '" src="' + res("form.js") + '"></script></body></html>';
}

export function differences(result: Doc): string {
    const diff = Array.isArray(result.diff) ? result.diff.map(row => doc(publicData(row))) : [];
    const text = (v: unknown) => typeof v === "object" && v !== null ? JSON.stringify(v) : str(v,"未设置");
    return diff.map(row => /password|token|secret|passphrase|private|credential|client_keys/i.test(str(row.field)) ?
        str(row.field) + "   [受保护的配置]" : str(row.field) + "   " + text(row.before ?? row.old) + " → " + text(row.after ?? row.new))
        .join("\n").slice(0,2400);
}
