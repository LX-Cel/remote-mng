import {prefix} from "./release";
import * as vscode from "vscode";
import {Doc, doc, Failure, identifier, rows, str} from "./model";
import {Markup, field, versionDiff} from "./presentation";
import {resultPage} from "./reports";
import {Scope} from "./scope";
import {act, guard, Job, nonce, Page} from "./ui";
import {contextArgs, deployment, deviceNames} from "./verification";
import {boardPage, Item, View} from "./views";
import {badge, chip, escape as e, Glyph, icon, tile, tone} from "./visual";

type Area = "home" | "inspect" | View;
const areas: Record<View,string> = {devices:"设备与终端",tasks:"常用任务",boards:"上板验证",records:"执行记录"};
const glyphFor: Record<string,Glyph> = {device:"chip",terminal:"terminal",addTarget:"add",task:"tasks",createTask:"add",
    environment:"network",connection:"network",fileHistory:"transfer",taskLibrary:"settings",boardHome:"chip",boardReport:"lock",test:"flask",
    batch:"layers",bindings:"link",createSuite:"add",recover:"search",history:"history",manage:"settings",refresh:"refresh",
    receipt:"monitor",start:"run"};

interface Source {
    scope(): Scope | undefined;
    read(area: View): Item[];
    open(action: string,data?: Doc): Promise<void>;
    reveal(): void;
}

/** Only opaque indices from the current frame cross this bridge. The sidebar
 * can show a record and open its original panel, never replay a submission. */
export class Sidebar implements vscode.WebviewViewProvider, vscode.Disposable {
    private view?: vscode.WebviewView;
    private frame = "";
    private lastList?: {scope: Scope; content: string; targets: string};
    private jobs: Job[] = [];
    private area: Area = "home";
    private previous: Area = "home";
    private welcome?: Item;
    private board?: Doc;
    private pinned?: Page;
    private current = "";
    private busy = false;
    private epoch = 0;
    private timer?: NodeJS.Timeout;
    private redraw?: NodeJS.Timeout;

    constructor(private readonly root: vscode.Uri, private readonly source: Source) {}

    get visible(): boolean { return this.view?.visible === true; }
    dispose(): void {
        clearTimeout(this.timer);
        clearTimeout(this.redraw);
        this.epoch++;
        this.view = undefined;
        this.lastList = undefined;
        this.jobs = [];
        this.pinned = this.board = undefined;
    }

    reset(item: Item): void {
        this.epoch++;
        this.jobs = [];
        this.frame = "";
        this.welcome = item;
        this.current = "";
        this.area = this.previous = "home";
        this.board = this.pinned = undefined;
        clearTimeout(this.timer);
        this.paint(true);
    }
    update(): void {
        this.welcome = undefined;
        clearTimeout(this.redraw);
        this.redraw = setTimeout(()=>this.paint(),55);
    }
    select(device: string): void {
        this.current = device;
        this.paint();
    }
    /** Only a freshly accepted run can replace the automatic selection. Explicit pins stay on their original id. */
    followBoard(s: Scope, receipt: Doc): void {
        const current = this.board, v = doc(receipt.verification);
        if (!current || this.area!=="inspect" || s!==this.source.scope() || !receipt.id ||
            receipt.workflow_id!==current.workflow_id || v.source!=="project" || v.recipe_sha256!==current.sha256 ||
            v.target!==current.target || v.suite!==current.suite) return;
        this.epoch++;
        this.pinned = resultPage(s,receipt,true);
        this.paint();
        this.schedule();
    }

    inspect(page: Page, reveal: boolean): void {
        if (!page.inspector) return;
        if (!reveal && this.pinned?.inspector?.id !== page.inspector.id) return;
        this.pinned = page;
        if (reveal) {
            this.epoch++;
            this.previous = this.area === "inspect" ? "home" : this.area;
            this.area = "inspect";
            this.board = undefined;
            if (this.view) this.view.show?.(true);
            else void vscode.commands.executeCommand(prefix + "overview.focus");
        }
        this.paint();
        this.schedule();
    }

    resolveWebviewView(view: vscode.WebviewView): void {
        this.view = view;
        const w = view.webview;
        const media = vscode.Uri.joinPath(this.root,"media");
        const res = (file: string) => w.asWebviewUri(vscode.Uri.joinPath(media,file)).toString();
        const token = nonce();
        w.options = {enableScripts:true, enableCommandUris:false,localResourceRoots:[media]};
        view.onDidDispose(()=>{ if (this.view === view) { this.view = undefined; this.lastList = undefined; this.jobs = []; clearTimeout(this.timer); } });
        view.onDidChangeVisibility(()=>{
            if (view.visible) { this.source.reveal(); this.paint(); this.schedule(true); }
            else clearTimeout(this.timer);
        });
        w.onDidReceiveMessage(async (raw: unknown)=>{
            if (this.view !== view) return;
            const m = doc(raw);
            if (m.type === "ready") {
                this.source.reveal();
                this.paint(true);
                this.schedule();
                return;
            }
            if (this.busy) return;
            const job = typeof m.index === "number" && Number.isSafeInteger(m.index) ? this.jobs[m.index] : undefined;
            if (!view.visible || !vscode.workspace.isTrusted || m.frame !== this.frame || m.type !== "action" || !job) {
                await w.postMessage({type:"idle"});
                this.paint();
                return;
            }
            this.jobs = [];
            this.frame = "";
            this.busy = true;
            clearTimeout(this.timer);
            try { await guard(job); }
            finally { this.busy = false; this.paint(true); this.schedule(); }
        });
        w.html = '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'+
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; base-uri \'none\'; form-action \'none\'; style-src '+
            w.cspSource+'; script-src \'nonce-'+token+'\'"><meta name="viewport" content="width=device-width, initial-scale=1">'+
            '<link rel="stylesheet" href="'+res("base.css")+'"><link rel="stylesheet" href="'+res("sidebar.css")+'"></head>'+
            '<body><main aria-busy="true"><div class="loading">正在读取…</div></main><div role="status" id="status"></div>'+
            '<script nonce="'+token+'" src="'+res("detail.js")+'"></script><script nonce="'+token+'" src="'+res("sidebar.js")+'"></script></body></html>';
    }

    private schedule(now = false): void {
        clearTimeout(this.timer);
        if (!this.visible || this.area !== "inspect" || !this.pinned?.inspector || (!now && !this.pinned.autoRefresh)) return;
        const s = this.source.scope(), epoch = this.epoch;
        const {id,board} = this.pinned.inspector;
        if (!s) return;
        this.timer = setTimeout(async()=>{
            try {
                const page = await this.readRun(s,id,board);
                if (epoch === this.epoch && this.pinned?.inspector?.id === id) this.inspect(page,false);
            } catch {
                if (epoch !== this.epoch || !this.pinned) return;
                this.pinned = {...this.pinned,status:"读取中断",tone:"warn",autoRefresh:undefined,
                    summary:"请重新查询原记录。",facts:[],sections:[]};
                this.paint();
            }
        },now ? 50 : 2600);
    }

    private async readRun(s: Scope, id: string, board: boolean): Promise<Page> {
        const result = await s.runtime.get([board ? "verify" : "workflow","report",identifier(id)]);
        s.active();
        if (result.id !== id) throw new Failure("wrong_receipt","原记录编号已变化，请重新打开。");
        return resultPage(s,result,board);
    }

    private async chooseBoard(ref: Doc): Promise<void> {
        const s = this.source.scope(), epoch = ++this.epoch;
        if (!s) return;
        const ctx = await s.runtime.get(contextArgs(s.project(),str(ref.suite)));
        const suite = rows(ctx.suites).find(r=>r.suite===ref.suite);
        const target = rows(suite?.targets).find(t=>t.target===ref.target && t.workflow_id===ref.workflow_id);
        if (!target || !suite) throw new Failure("target_binding_changed","原绑定已变化，请重新选择。");
        const {items:history,next} = await boardPage(s,suite,target,1);
        const page = history[0] ? resultPage(s,history[0],true) : undefined;
        if (epoch !== this.epoch || this.source.scope() !== s) return;
        this.previous = "boards";
        this.area = "inspect";
        this.pinned = page;
        this.board = {...ref,more:!!next,sha256:suite.sha256,mode:deployment(suite) ? "deploy" : "verify",summary:deviceNames(target,suite)};
    }

    private navigate(to: Area): void {
        if (this.area !== to) this.epoch++;
        this.area = to;
    }

    private render(ui: Markup, targets: [string,Doc][]): string {
        const s = this.source.scope();
        const nav = (label: string, to: Area, symbol: Glyph) => ui.button(act(label,()=>this.navigate(to),undefined,symbol),false,"source");
        const run = (key: string, data?: Doc) => () => s===this.source.scope() ? this.source.open(key,data) : undefined;
        const tools = (label: string, symbol: Glyph, job: Job) => ui.button(act(label,job,"flat",symbol),true);
        const container = (body: string) => '<div data-area="'+this.area+'">'+body+'</div>';
        const utilities = tools("刷新设备与任务","refresh",run("refresh"))+tools("管理安装与设置","settings",run("manage"));
        if (this.welcome || !s) {
            const w = this.welcome;
            if (!w) return '<div class="loading">正在核对…</div>';
            const name = str(w.label);
            const help = str(w.tooltip).split("\n").slice(1).join("\n");
            const upgrade = w.data.reason === "editor_incompatible";
            return container('<div class="welcome">'+tile(upgrade ? "tool" : "network")+
                '<h1>'+(upgrade ? "需要配套版本" : "连接管理器")+'</h1><p>'+
                e(help || "选择管理器所在的位置。")+'</p>'+
                (name.includes("正在") ? '<div class="loading">'+e(name)+'</div>' :
                    ui.button(act(name,run(w.action),"primary")))+
                (w.action !== "connection" && !name.includes("正在") ?
                    ui.button(act("选择管理器",run("connection"),"quiet")) : "")+
                (w.action !== "manage" && !name.includes("正在") ?
                    ui.button(act("检查安装位置",run("manage"),"flat")) : "")+'</div>');
        }
        const itemMarkup = (item: Item): string => {
            const name = str(item.label), device = item.action === "device";
            const children = item.children?.map(itemMarkup).join("") ?? "";
            if (!item.action) return '<details class="subgroup" data-group="'+e(name)+'"><summary>'+icon("right")+icon("folder")+e(name)+
                '<small>'+e(item.description)+'</small></summary>'+children+'</details>';
            targets.push([item.action,item.data]);
            const chosen = device && str(item.data.name,name) === this.current;
            const detail = str(item.description);
            const job = item.action === "boardHome" ? () => this.chooseBoard(item.data) : run(item.action,item.data);
            const active = Boolean(item.children?.length);
            const symbol = glyphFor[item.action] ?? (item.data.kind === "session" ? "terminal" : "history");
            return '<div class="entry" data-key="'+e(item.action+":"+str(item.data.id,item.data.name as string)+":"+name)+'">'+
                '<button type="button" class="source'+(chosen ? " selected" : "")+'" data-action="'+(ui.jobs.push(job)-1)+
                '" title="'+e(item.tooltip)+'"'+(chosen ? ' aria-current="page"' : "")+'>'+icon(symbol)+
                '<span>'+e(name)+'</span>'+(device ? '<i aria-label="'+(active ? "存在活动终端" : "没有活动终端")+
                    '" class="dot'+(active ? " live" : "")+'"></i><span class="sr">'+e(detail)+'</span>' :
                    detail ? '<small>'+e(detail)+'</small>' : "")+'</button>'+
                (children ? '<div class="children">'+children+'</div>' : "")+'</div>';
        };
        if (this.area === "home") {
            const devices = this.source.read("devices");
            const hardware = devices.filter(i=>!["environment","fileHistory","terminal"].includes(i.action));
            const recent = hardware.slice(0,6);
            const selected = (item:Item)=>item.action==="device" && item.data.name===this.current;
            const active = hardware.find(item=>selected(item) || (!item.action && item.children?.some(selected)));
            // Keep the current device (or its group) in view without reordering the others.
            if (active && !recent.includes(active)) recent[recent.length-1]=active;
            const pending = this.source.read("records").filter(r=>r.action==="receipt");
            const {host,bridge} = s.runtime.install;
            const workspaceName = s.root?.name ?? "独立设备管理";
            const location = [bridge ? "WSL · "+bridge.choice.distribution : host.title,host.account].filter(Boolean).join(" / ");
            const selector = (action:string,kind:string,text:string,label:string) =>
                '<button type="button" class="flat '+kind+'" data-action="'+(ui.jobs.push(run(action))-1)+'" title="'+
                e(label+" · "+text)+'" aria-label="'+e(label+" · "+text)+'"><span>'+e(text)+'</span>'+
                (kind==="manager-link" ? icon("down") : "")+'</button>';
            const head = '<div class="sidebar-head workspace-head">'+tile(s.root ? "folder" : "network")+
                '<div class="where">'+selector("environment","project",workspaceName,"选择工程与运行环境")+
                selector("connection","manager-link",location,"选择管理器")+'</div>'+utilities+'</div>';
            const workspace = nav("上板验证","boards","flask")+ui.button(act("文件传输",run("fileHistory"),undefined,"transfer"),false,"source")+
                nav("常用任务","tasks","tasks")+nav("执行记录","records","history");
            const moreDevices = hardware.length > 6 || devices.some(t => t.action === "terminal");
            return container(head+'<div class="group-heading"><h2>设备</h2>'+
                tools("查找设备与终端","search",()=>this.navigate("devices"))+tools("添加设备","add",run("addTarget"))+
                '</div><div class="hardware">'+(hardware.length ? recent.map(itemMarkup).join("") :
                    '<div class="loading">读取设备…</div>')+'</div>'+
                (moreDevices ? nav("全部设备与终端","devices","search") : "")+
                '<div class="group-heading"><h2>工作区</h2></div>'+workspace+
                (this.pinned ? nav("返回固定报告","inspect","file") : "")+
                (pending.length ? '<div class="group-heading"><h2>进行中与待核实</h2></div>'+pending.map(itemMarkup).join("") : ""));
        }

        const back = (to: Area) => tools("返回"+(to === "home" ? "工作区" : to === "inspect" ? "最近报告" : areas[to]),"back",()=>this.navigate(to));
        if (this.area === "inspect") {
            const p = this.pinned, ref = this.board, id = p?.inspector;
            const name = id?.target || str(ref?.target);
            const open = id ? ui.button(act("查看完整报告",run(id.board ? "boardReport" : "taskReport",{id:id.id}),"primary","file")) : "";
            const steps = p?.sections.find(section => section.view === "steps")?.rows;
            const metric = (key: string) => {
                const value = field(p?.facts,key);
                const metric = key==="实际回读" ? versionDiff(field(p?.facts,"预期版本"),value) : e(value);
                return value ? '<div><dt>'+key+'</dt><dd>'+metric+'</dd></div>' : "";
            };
            const again = () => id ? this.readRun(s,id.id,id.board).then(page=>{
                if (s === this.source.scope() && this.pinned?.inspector?.id === id.id) this.inspect(page,false);
            }) : ref ? this.chooseBoard(ref) : this.navigate("boards");
            const tabs = p?.bar?.active==="验证" ? '<nav class="segments" aria-label="本次运行">'+
                p.bar.tabs.filter(a=>a.label!=="概览").map(a=>
                    a.label==="验证" ? '<span aria-current="page">验证</span>' :
                    a.label==="终端" && id?.session && s.nav.observe ?
                        ui.button(act("终端",()=>s.nav.observe!(id.session!))) : ui.button(a)).join("")+'</nav>' : "";
            const primary = ref && !p?.autoRefresh && p?.status!=="结果未知" ? ui.button(act(ref.mode === "deploy" ? "预检部署" : "预检上板验证",
                run(str(ref.mode),ref),p ? "quiet" : "primary","flask")) : "";
            return container('<div class="sidebar-head">'+back(this.previous)+'<h1>验证与运行</h1>'+
                tools("刷新原记录","refresh",again)+'</div><div class="pinned-title">'+chip(name)+'<strong>'+e(name)+
                '</strong><small>'+e(id?.suite ?? ref?.suite)+'</small></div>'+tabs+
                (p ? '<section class="panel report"><h2>'+badge(p.status,p.tone)+'</h2><dl>'+
                    ["预期版本","实际回读","本轮 TI"].map(metric).join("")+'</dl>'+open+'</section>' :
                    '<section class="panel"><h2>'+(ref?.more ? "近期没有匹配记录，可查更早历史" : "暂无匹配记录")+'</h2><p>'+e(ref?.summary)+'</p></section>')+
                (steps?.length ? '<div class="group-heading"><h2>执行步骤</h2></div><section class="panel flow">'+steps.map(r =>
                    '<div>'+badge(r.title,r.tone ?? tone(r.status))+'<small>'+e(r.duration || r.status)+'</small></div>').join("")+'</section>' : "")+
                '<section class="inspect-actions">'+primary+
                (ref ? ui.button(act("板卡与历史",run("boardHome",ref),"flat","history")) : "")+
                (!tabs && id?.session && s.nav.observe ? ui.button(act("在底部观察终端",()=>s.nav.observe!(id.session!),"flat","terminal")) : "")+
                '</section>'+nav("常用任务","tasks","tasks")+nav("执行记录","records","history"));
        }
        const area = this.area;
        const add = area === "devices" ? tools("添加设备","add",run("addTarget")) :
            area === "tasks" ? tools("新建任务","add",run("createTask")) :
            area === "boards" ? tools("绑定项目与设备","link",run("bindings")) : "";
        const heading = '<div class="sidebar-head">'+back("home")+'<h1>'+areas[area]+'</h1>'+add+
            tools("刷新设备与任务","refresh",run("refresh"))+'</div>';
        const items = this.source.read(area).filter(i=>i.action!=="environment");
        const input = '<label class="filter">'+icon("search")+
            '<input type="search" autocomplete="off" placeholder="筛选'+areas[area]+'" aria-label="筛选'+areas[area]+'"></label>';
        return container(heading+input+'<div class="results">'+items.map(itemMarkup).join("")+'</div>'+
            '<p class="empty" hidden>没有匹配项</p>');
    }

    private paint(complete = false): void {
        if (!this.view || (this.busy && !complete)) return;
        const ui = new Markup([]);
        const targets: [string,Doc][] = [];
        const content = this.render(ui,targets);
        const scope = this.source.scope();
        const list = scope && !this.welcome && this.area !== "inspect" ?
            {scope,content,targets:JSON.stringify(targets)} : undefined;
        // Background polls can cross a click in transit. Keep the frame only for an
        // identical list, including hidden action arguments and the owning manager.
        const prior = this.lastList;
        if (complete || !this.frame || !list || prior?.scope !== list.scope ||
            prior.content !== content || prior.targets !== list.targets) this.frame = nonce();
        this.lastList = list;
        this.jobs = ui.jobs;
        void this.view.webview.postMessage({type:"page",frame:this.frame,content,complete});
    }
}
