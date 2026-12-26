import {randomBytes} from "node:crypto";
import * as vscode from "vscode";
import {display, doc, errorMessage, Failure, publicData, readable, str} from "./model";

export type Job = () => unknown | Promise<unknown>;
export interface Choice<T> extends vscode.QuickPickItem { value: T }
export interface Action { label: string; run: Job; style?: "primary" | "danger" | "quiet"; }
export const act = (label: string, run: Job, style?: Action["style"]): Action => ({label,run,style});
export type Facts = [string,unknown][];
export type Tone = "good" | "bad" | "warn" | "info";
export interface Row {
    title: string; sub?: string; status?: string; tone?: Tone; facts?: Facts; code?: string;
    actions?: Action[]; meta?: string;
}
export interface Section { title: string; rows?: Row[]; facts?: Facts; code?: string; note?: string; collapsed?: boolean; sequence?: boolean; }
export interface Page {
    title: string; kicker: string; summary?: string; status?: string; tone?: Tone; facts?: Facts;
    actions?: Action[]; sections: Section[]; autoRefresh?: number;
}

export function tone(state: unknown): Tone {
    const name = str(state);
    if (/fail|mismatch|失败|不一致|未通过/.test(name)) return "bad";
    if (/unknown|inconclusive|waiting|pending|attention|expired|未知|未确认|待核实|不足|等待|中断|保护/.test(name)) return "warn";
    if (/pass|succeeded|ready|^open$|通过|完成|就绪|已连接/.test(name)) return "good";
    return "info";
}
export function choice<T>(label: string, value: T, description?: string, detail?: string): Choice<T> {
    return {label:display(label), value, description:display(description), detail:display(detail)};
}
export async function pick<T>(title: string, items: Choice<T>[], placeHolder?: string): Promise<T | undefined> {
    if (!items.length) { await vscode.window.showInformationMessage("当前没有可选项。"); return; }
    return (await vscode.window.showQuickPick(items,{title, placeHolder,matchOnDescription:true,matchOnDetail:true,
        ignoreFocusOut:true}))?.value;
}
export async function multi<T>(title: string, items: Choice<T>[], placeHolder?: string): Promise<T[] | undefined> {
    const selected = await vscode.window.showQuickPick(items,{title,canPickMany:true,placeHolder,matchOnDescription:true,
        matchOnDetail:true,ignoreFocusOut:true});
    return selected?.map(c => c.value);
}
export async function ask(title: string, prompt?: string, value = "", validate?: (s: string) => string | undefined,
    allowEmpty = false): Promise<string | undefined> {
    return vscode.window.showInputBox({title, prompt, value,ignoreFocusOut:true,
        validateInput: s => /[\0\r\n]/.test(s) ? "请输入单行文本。" : !allowEmpty && !s.trim() ? "此项不能为空。" : validate?.(s)});
}
export async function confirm(title: string, detail: string, label: string): Promise<boolean> {
    return await vscode.window.showWarningMessage(readable(title),{modal:true,detail:readable(detail)},label) === label;
}
export async function guard(job: Job): Promise<void> {
    try { await job(); }
    catch (error) {
        const id = error instanceof Failure ? str(error.details.request_id) : "";
        const button = "复制请求号";
        const result = await vscode.window.showErrorMessage(errorMessage(error),...(id ? [button] : []));
        if (id && result === button) await vscode.env.clipboard.writeText(id);
    }
}
export function evidence(data: unknown, title = "查看脱敏回执"): Section {
    return {title,collapsed:true,code:JSON.stringify(publicData(data),null,2).slice(0,128*1024)};
}
export function escape(value: unknown): string {
    return readable(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;")
        .replaceAll('"',"&quot;").replaceAll("'","&#39;");
}
export const nonce = () => randomBytes(20).toString("hex");

function render(page: Page, jobs: Job[]): string {
    const actions = (items?: Action[]) => items?.length ? '<div class="actions">' + items.map(a =>
        '<button type="button" class="' + (a.style ?? "") + '" data-action="' + (jobs.push(a.run)-1) +
        '">' + escape(a.label) + '</button>').join("") + '</div>' : "";
    const facts = (fields?: Facts) => {
        const wide = (v: unknown) => str(v).length > 48 ? ' class="wide-value"' : "";
        const visible = fields?.filter(([,v]) => str(v) !== "");
        return visible?.length ? '<dl>' + visible.map(([k,v]) => '<div' + wide(v) + '><dt>' + escape(k) +
            '</dt><dd>' + escape(v) + '</dd></div>').join("") + '</dl>' : "";
    };
    const tag = (r: Row | Page) => r.status ? '<span class="badge ' + (r.tone ?? tone(r.status)) + '">' +
        escape(r.status) + '</span>' : "";
    const pre = (s?: string) => s ? '<pre tabindex="0">' + escape(s) + '</pre>' : "";
    const rows = (s: Section) => (s.rows ?? []).map((row,i) =>
        '<article>' + (s.sequence ? '<span class="step" aria-hidden="true">' + (i+1) + '</span>' : "") +
        '<div class="body"><div class="line"><h3>' + escape(row.title) + '</h3>' + tag(row) +
        (row.meta ? '<small>' + escape(row.meta) + '</small>' : "") +
        '</div>' + (row.sub ? '<p>' + escape(row.sub) + '</p>' : "") + facts(row.facts) + pre(row.code) +
        actions(row.actions) + '</div></article>').join("");
    return '<header><div class="eyebrow">' + escape(page.kicker) + '</div><div class="line"><h1>' +
        escape(page.title) + '</h1>' + tag(page) + '</div>' +
        (page.summary ? '<p>' + escape(page.summary) + '</p>' : "") + facts(page.facts) + actions(page.actions) +
        '</header>' + page.sections.filter(s => s.note || s.code || s.facts?.length || s.rows?.length).map(s => {
            const content = (s.note ? '<p>' + escape(s.note) + '</p>' : "") + facts(s.facts) + rows(s) + pre(s.code);
            return s.collapsed ? '<details><summary>' + escape(s.title) + '</summary>' + content + '</details>' :
                '<section><h2>' + escape(s.title) + '</h2>' + content + '</section>';
        }).join("");
}

export class Pages implements vscode.Disposable {
    private readonly open = new Map<string,{panel:vscode.WebviewPanel; refresh: () => Promise<void>}>();
    constructor(readonly extension: vscode.Uri) {}
    dispose(): void {
        for (const view of this.open.values()) view.panel.dispose();
        this.open.clear();
    }
    refresh(): void {
        for (const view of this.open.values()) if (view.panel.visible) void view.refresh();
    }
    show(key: string, title: string, build: () => Promise<Page>): void {
        const previous = this.open.get(key);
        if (previous) { previous.panel.reveal(); void previous.refresh(); return; }
        const media = vscode.Uri.joinPath(this.extension,"media");
        const panel = vscode.window.createWebviewPanel("remoteMng.detail",title,{viewColumn:vscode.ViewColumn.Active,
            preserveFocus:false},{enableScripts:true,enableCommandUris:false,localResourceRoots:[media],retainContextWhenHidden:true});
        const w = panel.webview;
        const res = (file: string) => w.asWebviewUri(vscode.Uri.joinPath(media,file)).toString();
        const token = nonce();
        let jobs: Job[] = [], frame = "", disposed = false, busy = false, serial = 0;
        let timer: NodeJS.Timeout | undefined;
        const refresh = async (complete = false): Promise<void> => {
            if (disposed || !panel.visible || (busy && !complete)) return;
            clearTimeout(timer);
            const call = ++serial;
            let page: Page;
            try { page = await build(); }
            catch (error) {
                page = {title,kicker:"remote-mng",status:"暂时无法读取",tone:"warn",summary:errorMessage(error),
                    sections:[],actions:[act("重新读取",refresh,"primary")]};
            }
            if (disposed || (busy && !complete) || call !== serial) return;
            const next: Job[] = [];
            const content = render(page,next);
            frame = nonce();
            jobs = next;
            if (complete) busy = false;
            await w.postMessage({type:"page",frame,content,complete});
            if (page.autoRefresh && !disposed && panel.visible) timer = setTimeout(refresh,Math.max(1500,page.autoRefresh));
        };
        this.open.set(key,{panel,refresh});
        panel.onDidDispose(() => { disposed = true; clearTimeout(timer); jobs = []; this.open.delete(key); });
        panel.onDidChangeViewState(() => { if (panel.visible) void refresh(); else clearTimeout(timer); });
        w.onDidReceiveMessage(async (message: unknown) => {
            const m = doc(message);
            if (disposed || busy) return;
            if (m.type === "ready") { await refresh(); return; }
            if (m.type !== "action" || m.frame !== frame || typeof m.index !== "number" ||
                !Number.isSafeInteger(m.index) || !panel.active || !panel.visible || !jobs[m.index]) {
                await w.postMessage({type:"idle"});
                if (panel.visible) await refresh();
                return;
            }
            const job = jobs[m.index]!;
            // Retire the old action list immediately, including while the refreshed receipt is in flight.
            busy = true;
            serial++;
            frame = "";
            jobs = [];
            clearTimeout(timer);
            try { await guard(job); }
            finally {
                if (!disposed && panel.visible) await refresh(true);
                else if (!disposed) {
                    busy = false;
                    await w.postMessage({type:"idle"});
                }
            }
        });
        w.html = '<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8">' +
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; base-uri \'none\'; form-action \'none\'; style-src ' +
            w.cspSource + '; script-src \'nonce-' + token + '\'"><meta name="viewport" content="width=device-width, initial-scale=1">' +
            '<link rel="stylesheet" href="' + res("detail.css") + '"><title>' + escape(title) + '</title></head>' +
            '<body><main aria-busy="true">正在读取…</main><div role="status" id="status"></div>' +
            '<script nonce="' + token + '" src="' + res("detail.js") + '"></script></body></html>';
    }
}
