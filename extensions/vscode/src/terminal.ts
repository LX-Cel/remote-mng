import {prefix} from "./release";
import {recoverLogin} from "./identity";
import {contributedActions} from "./contributions";
import * as vscode from "vscode";
import {randomBytes, randomUUID} from "node:crypto";
import {mkdir, readdir, unlink, writeFile} from "node:fs/promises";
import {join} from "node:path";
import {doc, Doc, display, errorMessage, Failure, identifier, integer, label, owner, required, rows, str, time} from "./model";
import {binding, Scope, targetLabel} from "./scope";
import {act, ask, choice, confirm, evidence, nonce, pick} from "./ui";
import {boardsFor} from "./navigation";
import {terminalHtml, localTerminalResources} from "./terminalView";
import {EditorPipe} from "./pipe";

const panels = new WeakMap<Scope,Map<string,TerminalPanel>>();
const windowId = randomBytes(8).toString("hex");
const targetTitle = (v:Doc) => str(v.target_display_name) || str(v.target);
const sessionName = (v:Doc) => str(doc(v.profile).name) ||
    (typeof v.profile === "string" && v.profile) || (v.shared ? "共享 Shell" : "终端");
const started = (v:Doc) => typeof v.created_at === "number" ? time(v.created_at) : "";

export async function connect(s: Scope, data: Doc): Promise<void> {
    const t = await s.checked(data);
    if (!t) return;
    const name = required(t.name,"设备");
    if (!data.profile) return openSession(s,t);
    const profiles = await s.runtime.get(["profile","list"]);
    if (data.profile && (data.revision !== t.revision || !Object.hasOwn(profiles,str(data.profile))))
        throw new Failure("config_conflict","所选前台或设备已变化，请重新核对。");
    const profile = required(data.profile,"交互前台");
    const startup = "将应用 " + display(profile) + "，进入命令 " + display(doc(profiles[profile]).enter,"无");
    if (!await confirm("连接 " + name + " 并新建终端？",s.title + "\n" + targetLabel(t) + "\n" + startup +
        "\n新连接先观察，输入需要配对并接管。","新建终端")) return;
    await openSession(s,t,profile);
}

// Only internal actions on a displayed, open session take this path. Command
// arguments and saved profiles never select it. No foreground command is sent.
export async function openAnother(s: Scope, source: Doc): Promise<void> {
    if (source.state !== "open" || source.disconnect || !source.target_generation || !source.target_config_fingerprint)
        throw new Failure("target_binding_changed","原连接状态已变化，请回到设备页核对。");
    const t = await s.checked({name:required(source.target,"终端设备"),reviewed:source});
    if (t) await openSession(s,t);
}

async function openSession(s: Scope, t: Doc, profile?: string, verified = new Set<string>()): Promise<void> {
    const name = required(t.name,"设备");
    const args = ["session","open",name,"--unclaimed",...binding(t),"--revision",required(t.revision,"配置修订")];
    if (profile) args.push("--profile",profile);
    let result: Doc;
    try {
        result = await s.write("session","新建终端 · " + name,args,name,{timeout:90000});
    } catch (error) {
        if (profile) throw error;
        const fresh = await recoverLogin(s,t,error,verified);
        if (!fresh) return;
        return openSession(s,fresh,undefined,verified);
    }
    await terminal(s,{id:identifier(result.id)});
}

export async function terminal(s: Scope, data: Doc): Promise<void> {
    let id = str(data.id);
    if (!id) {
        const reviewed = data.name ? await s.checked(data) : undefined;
        let offset = 0, query = str(data.name);
        for (;;) {
            const list = await s.runtime.get(["session","page","--limit","40","--offset",str(offset),
                ...(query ? ["--query",query] : [])]);
            const onlyActive = reviewed && data.activeOnly && !offset && query===str(data.name);
            const sessions = [...rows(list.active),...onlyActive ? [] : rows(list.history)].filter(v => !reviewed ||
                v.target === reviewed.name && v.target_generation === reviewed.target_generation &&
                    v.target_config_fingerprint === reviewed.target_config_fingerprint);
            if (!sessions.length && (onlyActive || !query && !offset && !integer(list.next_offset))) {
                if (onlyActive && data.openIfEmpty) await connect(s,data);
                else void vscode.window.showInformationMessage("当前没有可观察的终端。");
                return;
            }
            if (sessions.length===1 && !offset && (onlyActive || !integer(list.next_offset)) && sessions[0]?.state==="open" &&
                query===str(data.name) && !data.list) {
                id=identifier(sessions[0]?.id);
                break;
            }
            const descriptor = (v:Doc) => [targetTitle(v),sessionName(v),started(v)].filter(Boolean).join(" · ");
            const titles = sessions.map(descriptor);
            const choices = sessions.map((v,i) => choice(titles[i]!,str(v.id),label(v.state) + " · " + owner(v),
                [doc(v.created_by).name,titles.indexOf(titles[i]!)!==titles.lastIndexOf(titles[i]!) ? str(v.id).slice(-6) : ""]
                    .filter(Boolean).join(" · ")));
            if (offset) choices.push(choice("上一页历史记录","@back"));
            if (!onlyActive && integer(list.next_offset)>offset) choices.push(choice("下一页历史记录","@next"));
            if (!onlyActive) choices.push(choice("搜索全部记录…","@search","按设备、编号或创建者查找"));
            if (query !== str(data.name)) choices.push(choice("清除搜索条件","@reset"));
            const selected = await pick("观察已有终端" + (query ? " · " + query : ""),choices,
                onlyActive ? "选择活动终端" : sessions.length ? "筛选此页或选择搜索全部记录" : "未找到匹配的终端");
            if (!selected) return;
            if (selected === "@back") offset = Math.max(0,offset-40);
            else if (selected === "@next") offset = integer(list.next_offset);
            else if (selected === "@search" || selected === "@reset") {
                const next = selected === "@reset" ? str(data.name) : await ask("搜索所有终端","设备、会话编号或创建者",query,undefined,true);
                if (next === undefined) continue;
                query = next.trim();
                offset = 0;
            } else { id = selected; break; }
        }
    }
    const sid = identifier(id);
    if (!panels.has(s)) panels.set(s,new Map());
    const open = panels.get(s)!;
    const existing = open.get(sid);
    if (existing) { existing.reveal(); return; }
    const record = await s.runtime.get(["session","get",sid]);
    if (record.id !== sid) throw new Failure("wrong_session","原终端编号不匹配。");
    s.active();
    if (open.has(sid)) { open.get(sid)!.reveal(); return; }
    const view = new TerminalPanel(s,sid,record,() => open.delete(sid));
    open.set(sid,view);
    s.disposables.push(view);
}

interface Draw {id: string; session: Doc; offset: number; event: number; gap: boolean; end: boolean; events: Doc[]}

class TerminalPanel implements vscode.Disposable {
    private readonly panel: vscode.WebviewPanel;
    private readonly name: string;
    private readonly originalDevice: Doc;
    private readonly files: string;
    private pipe?: EditorPipe;
    private session: Doc;
    private interval?: NodeJS.Timeout;
    private shown?: Draw;
    private frame?: Draw;
    private seq = 0;
    private busy = false;
    private disposed = false;
    private lost = false;
    private following = false;
    private pending = "";
    private offset = 0;
    private after = 0;
    private gap = false;
    private readOnly = false;
    private lastRenewal = 0;
    private renewing?: Promise<Doc>;
    private sending = false;
    private keyPrefix = "";
    private keyIndex = 0;
    private gridTimer?: NodeJS.Timeout;
    private sentGrid = "";
    private permission = "";
    private inputToken = "";
    private blockRefs = new Map<string,string>();
    private blockRequest = 0;
    private previousOperation?: string;
    private handoffs: Doc[] = [];

    constructor(private readonly s: Scope,private readonly id: string, initial: Doc, close: () => void) {
        this.session = initial;
        this.name = required(initial.target,"终端设备");
        this.originalDevice = {target_generation:initial.target_generation,
            target_config_fingerprint:initial.target_config_fingerprint};
        this.files = join(s.journal.directory,"input",id);
        this.panel = vscode.window.createWebviewPanel(prefix + "terminal",targetTitle(initial)+" · 共享终端",
            vscode.ViewColumn.Active,{enableScripts:true,enableCommandUris:false,retainContextWhenHidden:true,
                localResourceRoots:localTerminalResources(s)});
        this.panel.iconPath = vscode.Uri.joinPath(s.extension,"media","device.svg");
        this.panel.onDidDispose(() => {
            this.disposed = true;
            this.seq++;
            clearInterval(this.interval);
            clearTimeout(this.gridTimer);
            this.pipe?.close(false);
            close();
        });
        this.panel.onDidChangeViewState(() => {
            this.post({type:"focus",active:this.panel.active});
            if (this.panel.visible && !this.frame && !this.following && !this.lost) void this.observe();
        });
        const w = this.panel.webview;
        w.onDidReceiveMessage(m => { void this.message(doc(m)).catch(e => this.note(errorMessage(e))); });
        w.html = terminalHtml(w,s,initial);
    }

    reveal(): void { this.panel.reveal(); }
    dispose(): void { if (!this.disposed) this.panel.dispose(); }
    private post(m: Doc): void { if (!this.disposed) void this.panel.webview.postMessage(m); }
    private note(message: string): void { this.post({type:"note",message}); }
    private disconnect(error?: unknown): void {
        if (this.disposed) return;
        this.lost = true;
        clearTimeout(this.gridTimer);
        this.permission = this.inputToken = "";
        this.seq++;
        this.pipe?.close(false);
        this.pipe = undefined;
        clearInterval(this.interval);
        this.post({type:"lost",message:(error ? errorMessage(error) : "已断开。") +
            (this.pending ? " 输入 " + this.pending + " 尚待核实。" : "") + " 不会自动重发或归还。"});
    }

    private async start(): Promise<void> {
        clearInterval(this.interval);
        this.pipe?.close(false);
        this.pipe = undefined;
        this.lost = false;
        this.permission = this.inputToken = this.sentGrid = "";
        this.previousOperation = undefined;
        this.handoffs = [];
        this.blockRequest++;
        this.blockRefs.clear();
        this.frame = this.shown = undefined;
        this.offset = this.after = 0;
        this.gap = this.following = false;
        const generation = ++this.seq;
        this.post({type:"reset"});
        try {
            await this.loadPending();
            if (generation !== this.seq) return;
            this.readOnly = !this.s.runtime.editor || this.session.state !== "open";
            if (!this.readOnly) {
                const child = await this.s.runtime.pipe(this.id,windowId);
                if (generation !== this.seq) { child.stdin.end(); return; }
                this.pipe = new EditorPipe(child,e => { if (generation === this.seq) this.disconnect(e); });
                await this.pipe.ready;
                if (generation !== this.seq) return;
                this.interval = setInterval(() => void this.renew(),5000);
            }
            if (this.pending) {
                // A lost acknowledgment may already have a definitive receipt.
                // Inspect once on reconnect. Never resend or silently hand back.
                try { await this.receipt(); }
                catch (error) { if (generation===this.seq) this.note(errorMessage(error)); }
                if (generation!==this.seq) return;
            }
            await this.observe();
        } catch (error) { this.disconnect(error); }
    }

    private async loadPending(): Promise<void> {
        try {
            const files = await readdir(this.files);
            this.pending = files.find(v => /^(?:input-[0-9a-f-]{36}|key-[0-9a-f]{32}-[0-9a-f]{2,8})\.pending$/.test(v))?.slice(0,-8) ?? "";
        } catch (error) {
            if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
            this.pending = "";
        }
    }

    private async renew(): Promise<void> {
        const pipe = this.pipe;
        if (!pipe || this.busy || this.renewing) return;
        const paired = pipe.pairing.state === "paired";
        if (!paired || !this.session.owned_by_requester) {
            // Output can be paused while reading history. Expiry or revocation
            // must still take effect without consuming the pending output page.
            if (this.frame && this.panel.visible && (paired || pipe.pairing.state === "pending")) {
                try { await pipe.call("status"); if (pipe === this.pipe) this.publish(); }
                catch (error) { if (this.pipe === pipe) this.disconnect(error); }
            }
            return;
        }
        if (Date.now() - this.lastRenewal < 9000) return;
        const work = this.renewing = pipe.call("heartbeat",{expected_control_changed_at:this.session.control_changed_at});
        try {
            await work;
            this.lastRenewal = Date.now();
        } catch (error) {
            if (pipe !== this.pipe) return;
            if (error instanceof Failure && error.code === "editor_unpaired" && pipe.pairing.state !== "paired") {
                this.publish();
            } else this.disconnect(error);
        }
        finally { if (this.renewing === work) this.renewing = undefined; }
    }
    private async observe(): Promise<void> {
        if (this.lost || this.disposed || this.frame || this.following || !this.panel.visible) return;
        const generation = this.seq;
        this.following = true;
        try {
            const args = {offset:this.offset,after_event:this.after,wait:this.shown?.end ? 1 : 0};
            const result = this.pipe ? await this.pipe.call("observe",args) :
                await this.s.runtime.get(["session","observe",this.id,"--offset",str(this.offset),
                    "--after-event",str(this.after),"--wait",this.shown?.end ? "3" : "0"]);
            if (generation !== this.seq) return;
            const session = doc(result.session), page = doc(result.output);
            const offset = integer(page.next_offset,-1), event = integer(result.next_event,-1);
            if (session.id !== this.id || session.target !== this.name || offset < this.offset || event < this.after ||
                (page.offset !== this.offset && !page.gap)) throw new Failure("cursor_changed","终端输出游标不连续。");
            this.frame = {id:nonce(),session,offset,event,gap:!!page.gap || !!page.log_truncated,end:!!page.eof,events:rows(result.events)};
            this.post({type:"output",frame:this.frame.id,page,framed:doc(session.shell).protocol === "posix-framed-v1",
                live:session.state === "open"});
        } catch (error) { if (generation === this.seq) this.disconnect(error); }
        finally { if (generation === this.seq) this.following = false; }
    }

    private publish(): void {
        if (this.lost || this.sending) return;
        const session = this.session;
        const pairing = this.pipe?.pairing ?? {};
        const stillOpen = session.state === "open" && !session.disconnect;
        const paired = pairing.state === "paired" && stillOpen;
        const mine = paired && !!session.owned_by_requester;
        const busy = !!doc(session.shell).active_operation;
        const canIdle = paired && !!session.idle_claimable && this.shown?.end && !this.gap && session.cursor === this.offset;
        const action = this.pending ? "receipt" : !stillOpen || this.readOnly ? "blocks" :
            !paired ? pairing.state === "pending" ? "console" : "pair" :
            mine ? "release" : session.queued_request ? "cancel" : busy ? "queue" : "claim";
        const names = {receipt:"核对输入回执",blocks:"查看记录",console:"打开配对控制台",pair:"配对此窗口",
            release:session.has_agent || doc(session.handoff).waiting ? "归还给 Agent" : "释放控制权",
            cancel:"取消预约",queue:"本条结束后接管",claim:"接管终端"};
        // Log cursors may advance while typing. Only an idle claim depends on the cursor.
        const permission = this.pending || (!mine && !canIdle) ? "" : JSON.stringify([this.seq,mine,
            session.control_changed_at,...(mine ? [] : [session.cursor,session.input_generation])]);
        if (permission !== this.permission) {
            clearTimeout(this.gridTimer);
            this.sentGrid = mine ? session.cols + "x" + session.rows : "";
            this.keyPrefix = "";
            this.permission = permission;
            this.inputToken = permission ? nonce() : "";
        }
        const device = targetTitle(session) || this.name;
        if (this.panel.title !== device+" · 共享终端") this.panel.title = device+" · 共享终端";
        this.post({type:"state",device,frame:this.shown?.id,inputToken:this.inputToken,action,title:names[action],writer:owner(session),
            pairing:pairing.state === "pending" ? "核对 " + pairing.code + " · 窗口 " + windowId +
                " · 剩余 " + pairing.remaining + " 秒。请在原控制台顶部打开「编辑器配对」。" : "",
            mode:this.pending ? "输入待核实" : !stillOpen ? "历史记录" : mine ? "可输入" : canIdle ? "聚焦后键入可接管" :
                paired ? "已配对 · 仅观察" : "仅观察",offset:this.offset,event:this.after,gap:this.gap,
            protocol:str(session.protocol).toUpperCase(),sessionName:[sessionName(session),started(session).split(" ").at(-1)].filter(Boolean).join(" · "),
            connection:stillOpen,paired:paired ? "已配对" : this.readOnly ? "只读" : pairing.state==="pending" ? "配对中" : "未配对",
            hint:this.pending ? "请核对上次输入回执，未确认前暂停输入。" : !stillOpen ? "原会话已结束，当前为历史输出。" :
                this.gap && !mine ? "历史输出有缺口，请核对原始记录。" : mine ? "输入由你控制，归还前请核对前台。" :
                canIdle ? "终端空闲，聚焦后键入会请求接管。" : busy ? "正在执行命令，当前只读。" :
                paired ? "当前只读，接管后可以输入。" :
                pairing.state === "revoked" ? "已撤销配对，仍可观察。重新配对后才能接管。" :
                pairing.state === "rejected" ? "申请已拒绝，仍可观察。" :
                pairing.state === "expired" ? "配对申请已过期，可重新申请。" : this.readOnly ? "仅观察此终端。" : "配对后可请求接管。配对本身不会取得输入权。",
            mine,canInput:!this.pending && (mine || canIdle),active:this.panel.active});
    }

    private grid(m: Doc): [number,number] | undefined {
        const cols = integer(m.cols), rows = integer(m.rows);
        if (this.session.protocol !== "ssh" || !this.session.owned_by_requester ||
            cols < 2 || rows < 1 || cols > 1000 || rows > 1000 || this.sentGrid === cols+"x"+rows) return;
        return [cols,rows];
    }

    private scheduleGrid(m: Doc): void {
        if (!this.inputToken || m.inputToken !== this.inputToken || !this.panel.active || !this.panel.visible) return;
        clearTimeout(this.gridTimer);
        if (this.grid(m)) this.gridTimer = setTimeout(() => void this.syncGrid(m),65);
    }

    private async syncGrid(m: Doc): Promise<void> {
        const pipe = this.pipe, size = this.grid(m);
        if (!size || this.disposed || this.lost || !pipe || pipe.pairing.state !== "paired" ||
            !this.panel.active || !this.panel.visible || !this.inputToken || m.inputToken !== this.inputToken) return;
        // Serialize with renewals and input. Keys take priority and can carry
        // the latest SSH dimensions under the same manager lock.
        if (this.busy || this.renewing) { this.scheduleGrid(m); return; }
        if (this.pending) return;
        const [cols,rows] = size;
        const work = this.renewing = pipe.call("resize",{cols,rows,expected_control_changed_at:this.session.control_changed_at});
        try {
            await work;
            if (pipe===this.pipe && m.inputToken===this.inputToken) {
                this.sentGrid = cols+"x"+rows;
                this.lastRenewal = Date.now();
            }
        } catch (error) {
            if (pipe===this.pipe && !this.lost && m.inputToken===this.inputToken) this.note(errorMessage(error));
        } finally { if (this.renewing === work) this.renewing = undefined; }
    }

    private async message(m: Doc): Promise<void> {
        if (this.disposed) return;
        if (m.type === "ready" && !this.seq) return this.start();
        if (m.type === "resize") return this.scheduleGrid(m);
        if (m.type === "drawn" && this.frame && m.frame === this.frame.id) {
            const current = this.frame;
            this.frame = undefined;
            this.shown = current;
            this.gap ||= current.gap;
            this.session = current.session;
            this.offset = current.offset;
            this.after = current.event;
            this.history(current);
            this.publish();
            if (this.session.state === "open" && !this.session.disconnect || !current.end) void this.observe();
            return;
        }
        const stale = m.type === "input" ? !this.inputToken || m.inputToken !== this.inputToken : m.frame !== this.shown?.id;
        if (!this.panel.active || !this.panel.visible || this.busy || stale) {
            if (m.type === "input") this.post({type:"ack",ok:false,message:"画面正在变化，本次按键未发送。"});
            else if (m.type === "action") this.note("画面已更新。请核对当前输入方。");
            return;
        }
        if (m.type !== "action" && m.type !== "input") return;
        this.busy = true;
        try {
            if (this.renewing) await this.renewing;
            this.s.active();
            if (!this.panel.active || !this.panel.visible || (m.type === "input" ?
                !this.inputToken || m.inputToken !== this.inputToken : m.frame !== this.shown?.id)) {
                throw new Failure("control_changed","终端已变化，本次操作未发送。");
            }
            if (m.type === "input") { this.sending = true; await this.input(m); }
            else await this.action(str(m.action));
        } catch (error) {
            if (m.type === "input") this.post({type:"ack",ok:false,message:errorMessage(error)});
            else this.note(errorMessage(error));
        } finally {
            this.busy = this.sending = false;
            this.publish();
        }
    }

    private history(frame: Draw): void {
        const operation = str(doc(frame.session.shell).active_operation);
        if (operation !== this.previousOperation) {
            this.previousOperation = operation;
            void this.loadBlocks();
        }
        // Do not project keystrokes, control tokens or raw event payloads into the activity list.
        const types = new Map([["claim","接管终端"],["release","归还输入权"],["abandon","释放控制权"],
            ["disconnect","连接中断"],["close","关闭终端"],["leave","离开前台"],["queue","预约接管"],
            ["cancel","取消预约"],["interrupt","发送中断"]]);
        const changes = frame.events.filter(v=>types.has(str(v.kind))).map(v=>({
            title:types.get(str(v.kind)),when:time(v.at),status:display(doc(v.actor).name) || label(doc(v.actor).kind),
            appearance:["unknown","close_failed"].includes(str(v.outcome)) ? "warn" : "info"
        }));
        if (changes.length) {
            this.handoffs = [...changes.reverse(),...this.handoffs].slice(0,40);
            this.post({type:"events",items:this.handoffs});
        }
    }

    private async loadBlocks(): Promise<void> {
        const token = ++this.blockRequest;
        try {
            const result = await this.s.runtime.get(["terminal","blocks",this.id,"--limit","20"]);
            if (this.disposed || token!==this.blockRequest) return;
            if (result.session_id!==this.id || result.target!==this.name)
                throw new Failure("wrong_session","命令记录不属于当前终端。");
            this.blockRefs.clear();
            const items = rows(result.blocks).map(row=>{
                const key = nonce();
                if (row.id && !row.hidden) this.blockRefs.set(key,identifier(row.id));
                return {title:row.hidden ? "受保护命令" : display(row.command,"命令"),
                    when:time(row.started_at),status:label(row.state),
                    appearance:row.state==="succeeded" ? "good" : row.state==="running" ? "active" :
                        row.state==="failed" ? "bad" : "info",key:this.blockRefs.has(key) ? key : ""};
            });
            this.post({type:"commands",items});
        } catch (error) {
            if (token===this.blockRequest) this.post({type:"commands",notice:errorMessage(error),items:[]});
        }
    }

    private async finishInput(id: string): Promise<void> {
        // Acknowledged keystrokes need no local history. The manager owns their receipts.
        try { await unlink(join(this.files,id + ".pending")); }
        catch (error) {
            // Another window may already have verified the same receipt.
            if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
        }
        if (this.pending === id) await this.loadPending();
    }
    private async receipt(): Promise<void> {
        const id = this.pending;
        if (!id) return;
        let result: Doc;
        try {
            result = this.pipe ? await this.pipe.call("input-get",{request_id:id}) :
                await this.s.runtime.get(["session","input-get",this.id,id]);
        } catch (error) {
            if (!(error instanceof Failure) || error.code !== "not_found") throw error;
            this.note("尚未查到原输入回执。请稍后再查，勿重发。");
            return;
        }
        if (result.request_id !== id || (result.id !== undefined && result.id !== this.id))
            throw new Failure("wrong_receipt","回执与原终端或输入编号不符。");
        if (result.outcome === "input_sent" || result.outcome === "not_sent") {
            await this.finishInput(id);
            this.note(result.outcome === "input_sent" ? "管理器已送出这批输入。请核对回显后继续。" : "已确认这批输入没有发送。");
        } else this.note("输入结果仍未知。请在原控制台核对，勿重发。");
    }
    private async input(m: Doc): Promise<void> {
        const current = this.session, pipe = this.pipe;
        const auto = !current.owned_by_requester;
        const data = m.data;
        if (!pipe || this.lost || this.pending || pipe.pairing.state !== "paired" || !this.shown || (auto && this.frame && this.frame.offset !== this.offset) ||
            typeof data !== "string" || !data || Buffer.byteLength(data,"utf8") > 65536 ||
            (auto && (!current.idle_claimable || this.gap || current.cursor !== this.offset || !this.shown.end))) {
            throw new Failure("not_ready","目前只读或画面不完整，本次按键未发送。");
        }
        const plain = data.replace(/^\x1b\[200~([\s\S]*)\x1b\[201~$/,"$1");
        const lines = plain.split(/\r\n?|\n/).length;
        const reviewPaste = m.paste === true && (lines>1 || /[\x00-\x1f\x7f-\x9f]/.test(plain));
        if ((reviewPaste || plain.length > 64 || data.includes("\x03")) &&
            !await confirm(data.includes("\x03") ? "向原终端发送中断？" : "将内容粘贴到原终端？",
                this.name + " · " + this.id + "\n" + (data.includes("\x03") ? "当前程序可能中断。已执行操作不会撤销。" :
                    lines + " 行，" + str([...plain].length) + " 个字符。换行或控制字符可能立即执行命令。") +
                (auto ? "\n空闲时将同时接管。" : ""),data.includes("\x03") ? "发送中断" : "确认粘贴")) {
            this.post({type:"ack",ok:false,message:"已取消，本次输入未发送。"});
            return;
        }
        // Use the manager's durable typing window for single printable keys.
        // A fresh prefix on each lease prevents reuse across panes or restarts.
        const printable = !auto && !m.paste && data.length === 1 && data >= " " && data !== "\x7f";
        if (printable && (!this.keyPrefix || this.keyIndex > 0xffffffff)) {
            this.keyPrefix = "key-" + randomBytes(16).toString("hex") + "-";
            this.keyIndex = 0;
        }
        const id = printable ? this.keyPrefix + (this.keyIndex++).toString(16).padStart(2,"0") : "input-" + randomUUID();
        const path = join(this.files,id + ".pending");
        await mkdir(this.files,{recursive:true,mode:0o700});
        await writeFile(path,JSON.stringify({id,session:this.id}),{flag:"wx",mode:0o600,flush:true});
        this.pending = id;
        try {
            if (this.disposed || this.lost || !this.panel.active || pipe !== this.pipe ||
                current.control_changed_at !== this.session.control_changed_at ||
                (auto && (this.session.cursor !== current.cursor || this.session.input_generation !== current.input_generation))) {
                throw new Failure("control_changed","状态已变化。",{business_input:"not_sent"});
            }
            const params: Doc = {request_id:id,data,expected_control_changed_at:current.control_changed_at};
            if (auto) Object.assign(params,{claim_if_idle:true,expected_cursor:current.cursor,
                expected_input_generation:current.input_generation});
            const size = auto ? undefined : this.grid(m);
            if (size) params.grid = size;
            const result = await pipe.call("input",params);
            if (result.outcome !== "input_sent" || result.request_id !== id) {
                throw new Failure("unknown","未能确认输入。请先核对原回执。");
            }
            if (size && m.inputToken===this.inputToken) this.sentGrid = size.join("x");
            await this.finishInput(id);
            if (result.claimed) {
                this.session = {...this.session,owned_by_requester:true,control_changed_at:result.control_changed_at};
                this.lastRenewal = Date.now();
            }
            this.sending = false;
            this.publish();
            this.post({type:"ack",ok:true});
        } catch (error) {
            if (error instanceof Failure && error.details.business_input === "not_sent") await this.finishInput(id);
            throw error;
        }
    }

    private async action(key: string): Promise<void> {
        const s = this.s, pipe = this.pipe, session = this.session;
        const title = [targetTitle(session),sessionName(session),started(session)].filter(Boolean).join(" · ");
        if (key === "receipt") return this.receipt();
        if (key === "reconnect") return this.start();
        if (key === "console") return s.console({session:this.id});
        if (key === "blocks") return this.commands();
        if (key === "refreshBlocks") return this.loadBlocks();
        if (key === "dock") return s.nav.observe?.(this.id);
        if (key === "switch") {
            const target = await s.target(undefined,"切换设备");
            if (target) await s.nav.open("device",{name:target.name,reviewed:target});
            return;
        }
        if (key.startsWith("block:")) {
            const id = this.blockRefs.get(key.slice(6));
            if (id) await this.search(id);
            return;
        }
        if (["overview","verify","sessions","files"].includes(key)) {
            if (!this.originalDevice.target_generation || !this.originalDevice.target_config_fingerprint)
                throw new Failure("target_binding_changed","原终端缺少身份记录，请重新核对设备。");
            const ref = {name:this.name,reviewed:this.originalDevice};
            if (key==="verify") return boardsFor(s,ref);
            return s.nav.open(key==="overview" ? "device" : key==="files" ? "filesHome" : "terminal",ref);
        }
        if (key === "search") return this.search();
        if (key === "pair" && pipe) {
            const result = await pipe.call("pair");
            if (result.state === "pending") this.note("");
            return;
        }
        if (key === "more") {
            const items = [choice("查找原始记录","search"),choice("复制会话编号","copy"),
                choice("在此设备另开终端","new"),choice("核对并请 Agent 分析最近输出","consult")];
            if (this.pending) items.unshift(choice("查询原输入","receipt"));
            if (pipe?.pairing.state === "paired" && !this.pending) {
                if (session.owned_by_requester) {
                    items.unshift(choice("归还或释放控制权","release"),choice("确认当前为 POSIX Shell","shell"),
                        choice("断开此终端连接","close"));
                } else {
                    items.unshift(choice("立即接管，不发送中断","claim"));
                    if (session.controller === "agent") items.push(choice("发送中断并接管","break"));
                    if (session.queued_request) items.push(choice("取消预约","cancel"));
                }
            }
            const action = await pick(title,items);
            if (action === "consult") return s.nav.open("consult",{intent:"terminal",refs:{session_id:this.id,lines:40}});
            if (action === "copy") return void await vscode.env.clipboard.writeText(this.id);
            if (action === "new") {
                if (!this.originalDevice.target_generation || !this.originalDevice.target_config_fingerprint)
                    throw new Failure("target_binding_changed","原终端没有完整的身份记录，请在设备列表重新核对。");
                if (session.state === "open" && !session.disconnect) {
                    return openAnother(s,{...this.originalDevice,target:this.name,state:session.state});
                }
                return connect(s,{name:this.name,reviewed:this.originalDevice});
            }
            if (action) return this.action(action);
            return;
        }
        if (!pipe || pipe.pairing.state !== "paired" || this.pending || this.lost)
            throw new Failure("editor_unpaired","尚未配对或原输入待核实。");
        const params: Doc = {expected_control_changed_at:session.control_changed_at};
        if (["queue","cancel","claim","break"].includes(key)) {
            const interrupt = key === "break", after = key === "queue" || key === "cancel";
            const force = after || interrupt || !!session.controller || session.control_state === "developer_hold";
            const displacesHuman = !after && session.controller && session.controller !== "agent";
            if ((interrupt || displacesHuman) && !await confirm(interrupt ? "发送中断并接管？" : "接管终端？",
                title + "\n当前输入方 " + owner(session) + "\n" + (interrupt ?
                    "将发送 Ctrl+C，当前程序可能终止。已发生的操作不会撤销。" : "原输入方将停止写入。正在运行的程序仍可能继续。"),
                interrupt ? "发送中断并接管" : "接管终端")) return;
            const response = await pipe.call("claim",{...params,request_id:randomUUID(),force,interrupt,
                after_command:after,expected_operation_id:doc(session.shell).active_operation ?? null,
                expected_input_generation:session.input_generation,
                ...(key === "cancel" ? {cancel_queued:session.queued_request} : {})});
            this.note(response.queued ? "已预约。等本条命令结束后再输入。" :
                key === "cancel" ? "已取消预约。" : "接管已记录。请确认当前前台和输入方。");
            this.lastRenewal = Date.now();
        } else if (session.owned_by_requester && key === "release") {
            const handoff = doc(session.handoff);
            const label = session.has_agent || handoff.waiting ? "归还给 Agent" : "释放控制权";
            const receiver = handoff.waiting ? "原对话正在等待。" : "原对话没有在等待。需要时请回原对话继续。";
            // Clicking the named release action is explicit consent. Ask once only if the manager finds an unsafe foreground.
            let result = await pipe.call("release",{...params,smart:true});
            if (!result.released && result.review) {
                const review = doc(result.review);
                if (!await confirm("仍要" + label + "？",title + "\n" + (review.pending_input ?
                    "终端仍有未提交文字，下一次输入可能与这些文字连在一起。" :
                    "当前前台尚未确认空闲。请核对正在运行的程序。") + "\n" + receiver,"核对后" + label)) return;
                result = await pipe.call("release",{...params,smart:true,confirmation:required(review.confirmation,"归还确认")});
            }
            this.note(result.released ? "已释放输入权，后续操作请回原对话核对。" : "前台状态已经变化，请重新核对。");
        } else if (session.owned_by_requester && key === "close") {
            if (!await confirm("断开此终端？",title + "\n其他观察者也会失去连接。前台程序可能结束，无法撤销。","断开此终端")) return;
            await pipe.call("close",params);
        } else if (session.owned_by_requester && key === "shell") {
            if (!await confirm("确认当前是空闲的 POSIX Shell？",title + "\n将向当前前台发送 Shell 识别命令。请先退出应用程序。","确认并启用")) return;
            await pipe.call("shell-enable",{...params,confirm_posix:true});
        }
        s.nav.refresh();
    }

    private commands(): void {
        const s = this.s, pages: string[] = [];
        s.pages.show("blocks:" + this.id,"终端命令 · " + this.name,async () => {
            const before = pages.at(-1);
            const result = await s.runtime.get(["terminal","blocks",this.id,"--limit","40",
                ...(before ? ["--before",before] : [])]);
            if (result.session_id!==this.id || result.target!==this.name)
                throw new Failure("wrong_session","命令记录不属于当前终端。");
            return {title:this.name,icon:"terminal",kicker:"终端命令  /  " + this.id.slice(0,8),facts:[["会话编号",this.id]],summary:"仅显示可关联的命令。回显本身不证明执行成功。",
                actions:[act("回到终端",() => this.reveal(),"primary"),act("搜索输出",() => this.search()),
                    ...await contributedActions(s,"terminal.actions",{session_id:this.id}),
                    ...(before ? [act("上一页",()=>{ pages.pop(); })] : []),
                    ...(result.before && result.before !== before ? [act("更早命令",()=>{ pages.push(identifier(result.before)); })] : [])],
                sections:[{title:"命令记录",note:rows(result.blocks).length ? "" : "暂无可关联的命令。",
                    rows:rows(result.blocks).map(v => ({title:str(v.command,"受保护命令"),status:label(v.state),
                        meta:time(v.started_at),facts:[["退出码",v.exit_code],["操作编号",v.id]],
                        actions:v.id && !v.hidden ? [act("查看命令输出",() => this.search(identifier(v.id)))] : []}))},evidence(result)]};
        });
    }
    private async search(block?: string): Promise<void> {
        const query = block ? "" : await ask("搜索终端输出","仅在原日志内查找，输入内容不会发送到设备。");
        if (!block && !query) return;
        const offsets: number[] = [];
        this.s.pages.show("output:" + nonce(),"查找 · " + this.name,async () => {
            const offset = offsets.at(-1);
            const args = ["terminal","output",this.id,...(block ? ["--block",block] : ["--query="+query]),
                ...(offset===undefined ? [] : ["--offset",String(offset)])];
            const result = await this.s.runtime.get(args);
            if (result.session_id!==this.id || (result.block ?? undefined)!==block)
                throw new Failure("wrong_session","输出与原终端或所选命令不匹配。");
            const lines = rows(result.lines), next = integer(result.next_offset,-1);
            const more = result.has_more && next > (offset ?? 0);
            const messages = [result.gap ? "历史有缺口" : "",result.clipped ? "长行已截短" : "",
                result.masked ? "敏感内容已隐藏" : "",result.has_more && !more ? "无法继续读取，请核对原始日志" : ""];
            if (!lines.length) messages.unshift(more ? "此段未命中，可继续查找" :
                block ? "此段没有可显示的输出" : "此段没有匹配的文字");
            return {title:block ? "命令输出" : "搜索结果",kicker:this.name + "  /  " + this.id,
                facts:[[block ? "命令编号" : "搜索内容",block || query],["页码",offsets.length+1],
                    [block ? "行数" : "本页命中",block ? lines.length : integer(result.matches)]],
                actions:[act("返回终端",() => this.reveal()),
                    ...(offsets.length ? [act("上一页",()=>{ offsets.pop(); })] : []),
                    ...(more ? [act("下一页",()=>{ offsets.push(next); },"primary")] : [])],
                sections:[{title:"原始记录",code:lines.map(v=>str(v.text)).join("\n"),
                    note:messages.filter(Boolean).join(" · ")},evidence(result)]};
        });
    }
}
