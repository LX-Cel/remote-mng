import {prefix} from "./release";
import {Group, validateFields, Values} from "./fields";
import {clipboardJobs, render} from "./presentation";
import {escape, Glyph, Tone} from "./visual";
export {escape, tone, Tone} from "./visual";
import {randomBytes} from "node:crypto";
import * as vscode from "vscode";
import {display, doc, errorMessage, Failure, publicData, readable, str} from "./model";

export type Job = () => unknown | Promise<unknown>;
export interface Choice<T> extends vscode.QuickPickItem { value: T }
export interface Action {
    label: string; run: Job; style?: "primary" | "danger" | "quiet" | "flat"; icon?: Glyph;
}
export const act = (label: string, run: Job, style?: Action["style"], icon?: Glyph): Action => ({label,run,style,icon});
export type Facts = [string,unknown][];
export interface Row {
    title: string; sub?: string; status?: string; tone?: Tone; facts?: Facts; code?: string;
    actions?: Action[]; meta?: string; key?: string; icon?: Glyph; duration?: string;
    evidence?: boolean; highlight?: string; short?: string; detail?: string; progress?: {title:string; status:string}[];
}
export interface Section {
    title: string; rows?: Row[]; facts?: Facts; code?: string; note?: string;
    collapsed?: boolean; sequence?: boolean; selected?: string;
    view?: "steps" | "editor" | "batch" | "services" | "list" | "directions";
    action?: Action;
}
export interface DeviceBar {
    name: string;
    active: "概览" | "验证" | "终端" | "文件";
    tabs: Action[]; switch?: Action; rename?: Action;
}
export interface FileSide {
    host: string; path: string; size?: unknown; digest?: string;
}
export interface FileReview {
    from: FileSide; to: FileSide;
    options: {title:string; note:string; action:Action}[];
    cancel: Action; hint: string;
}
export interface StepEditor {
    key: string; groups: Group[]; apply: (input: Values) => Promise<boolean>; cancel: Job;
}
export interface Page {
    title: string; kicker: string; summary?: string; status?: string; tone?: Tone; facts?: Facts;
    actions?: Action[]; sections: Section[]; autoRefresh?: number;
    layout?: "report" | "batch" | "device" | "task" | "author" | "preview" | "files" | "library" | "settings";
    bar?: DeviceBar; icon?: Glyph; caption?: string;
    review?: FileReview; editor?: StepEditor;
    reorder?: (from: number, to: number) => void;
    /** Preserve the record locator for subsequent reads. Never sent to the webview as a command. */
    inspector?: {id:string; board:boolean; suite?:string; target?:string; session?:string; device?:string};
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
export const nonce = () => randomBytes(20).toString("hex");

export class Pages implements vscode.Disposable {
    private readonly open = new Map<string,{panel:vscode.WebviewPanel; refresh: () => Promise<void>}>();
    constructor(readonly extension: vscode.Uri, private readonly inspected?: (page: Page) => void) {}
    dispose(): void {
        for (const view of this.open.values()) view.panel.dispose();
        this.open.clear();
    }
    close(key: string): void { this.open.get(key)?.panel.dispose(); }
    isActive(key: string): boolean { return this.open.get(key)?.panel.active === true; }
    refresh(key?: string): void {
        for (const [id,view] of this.open) if ((!key || key === id) && view.panel.visible) void view.refresh();
    }
    show(key: string, title: string, build: () => Promise<Page>): void {
        const previous = this.open.get(key);
        if (previous) { previous.panel.reveal(); void previous.refresh(); return; }
        const media = vscode.Uri.joinPath(this.extension,"media");
        const panel = vscode.window.createWebviewPanel(prefix + "detail",title,{viewColumn:vscode.ViewColumn.Active,
            preserveFocus:false},{enableScripts:true,enableCommandUris:false,localResourceRoots:[media],retainContextWhenHidden:true});
        const w = panel.webview;
        const res = (file: string) => w.asWebviewUri(vscode.Uri.joinPath(media,file)).toString();
        const token = nonce();
        let jobs: Job[] = [], frame = "", disposed = false, busy = false, serial = 0;
        let timer: NodeJS.Timeout | undefined;
        let editor: StepEditor | undefined, reorder: Page["reorder"], count = 0;
        let interval = 0;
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
            if (page.caption) panel.title = display(page.caption);
            if (page.inspector && panel.active) this.inspected?.(page);
            frame = nonce();
            editor = page.editor;
            reorder = page.reorder;
            count = reorder ? (page.sections.find(section=>section.view==="editor")?.rows?.length ?? 0) : 0;
            jobs = next;
            if (complete) busy = false;
            await w.postMessage({type:"page",frame,content,complete});
            interval = page.autoRefresh ? Math.max(1500,page.autoRefresh) : 0;
            if (interval && !disposed && panel.visible) timer = setTimeout(refresh,interval);
        };
        this.open.set(key,{panel,refresh});
        panel.onDidDispose(() => { disposed = true; clearTimeout(timer); jobs = []; this.open.delete(key); });
        panel.onDidChangeViewState(() => { if (panel.visible) void refresh(); else clearTimeout(timer); });
        w.onDidReceiveMessage(async (message: unknown) => {
            const m = doc(message);
            if (disposed || busy) return;
            if (m.type === "ready") { await refresh(); return; }
            const editing = editor && (m.type === "apply" || m.type === "cancel") ? editor : undefined;
            const inList = (n:unknown):n is number => typeof n==="number" && Number.isSafeInteger(n) && n>=0 && n<count;
            const {from,to} = m;
            const move = reorder;
            const job = m.type === "reorder" && move && inList(from) && inList(to) && from!==to
                ? () => move(from,to)
                : m.type === "action" && typeof m.index === "number" && Number.isSafeInteger(m.index) ? jobs[m.index] : undefined;
            if (m.frame !== frame || !panel.active || !panel.visible || !vscode.workspace.isTrusted ||
                (!editing && (editor || !job))) {
                await w.postMessage({type:"idle"});
                if (panel.visible) await refresh();
                return;
            }
            if (job && clipboardJobs.has(job)) {
                busy = true;
                clearTimeout(timer);
                const nextFrame = frame = nonce();
                let copied = false;
                try { await job(); copied = true; }
                catch { /* No clipboard content or platform error details leave the extension. */ }
                finally {
                    busy = false;
                    if (!disposed) await w.postMessage({type:"copied",frame:nextFrame,copied});
                    if (interval && !disposed && panel.visible) timer = setTimeout(refresh,interval);
                }
                return;
            }
            // Retire the old action list immediately, including while the refreshed receipt is in flight.
            busy = true;
            serial++;
            frame = "";
            jobs = [];
            clearTimeout(timer);
            if (editing) {
                try {
                    if (m.type === "cancel") await editing.cancel();
                    else await editing.apply(validateFields(editing.groups.flatMap(g=>g.fields),doc(m.values)));
                } catch (error) {
                    busy = false;
                    frame = nonce();
                    if (!disposed) await w.postMessage({type:"invalid",frame,notice:errorMessage(error),
                        field:error instanceof Failure ? str(error.details.field) : ""});
                    return;
                }
                editor = undefined;
            }
            try { if (job) await guard(job); }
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
            '<link rel="stylesheet" href="' + res("base.css") + '"><link rel="stylesheet" href="' + res("detail.css") + '"><title>' + escape(title) + '</title></head>' +
            '<body><main aria-busy="true"><div class="loading">正在读取…</div></main><div role="status" id="status"></div>' +
            '<script nonce="' + token + '" src="' + res("detail.js") + '"></script></body></html>';
    }
}
