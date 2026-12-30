import {prefix} from "./release";
import * as vscode from "vscode";
import {Doc, doc, display, errorMessage, identifier, integer, label, owner, rows, str, time} from "./model";
import {Scope, targetLabel} from "./scope";
import {Entry, lookup, outstanding} from "./journal";
import {contextArgs, deployment, deviceNames, matchBoard} from "./verification";

export const views = ["devices","tasks","boards","records"] as const;
export type View = typeof views[number];
export type Run = (command: string, data: Doc) => Promise<void>;

export class Item extends vscode.TreeItem {
    constructor(title: string, icon: string, readonly action: string, readonly data: Doc = {},
        detail = "", help = "", readonly children?: Item[], kind?: string) {
        super(display(title),children?.length ? vscode.TreeItemCollapsibleState.Expanded : vscode.TreeItemCollapsibleState.None);
        this.iconPath = new vscode.ThemeIcon(icon);
        this.description = display(detail);
        this.tooltip = [display(title),display(detail),display(help)].filter(Boolean).join("\n");
        if (kind) this.contextValue = prefix + kind;
        if (action) this.command = {title:"打开",command:prefix + "_open",arguments:[this]};
        this.accessibilityInformation = {label:[display(title), display(detail)].filter(Boolean).join("，")};
    }
}

export class Tree implements vscode.TreeDataProvider<Item>, vscode.Disposable {
    private readonly event = new vscode.EventEmitter<Item|undefined>();
    readonly onDidChangeTreeData = this.event.event;
    items: Item[] = [];
    private readonly view: vscode.TreeView<Item>;
    constructor(readonly name: View, reveal: () => void) {
        this.view = vscode.window.createTreeView(prefix + name,{treeDataProvider:this,showCollapseAll:false});
        this.view.onDidChangeVisibility(() => { if (this.view.visible) reveal(); });
    }
    get visible(): boolean { return this.view.visible; }
    getTreeItem(element: Item): Item { return element; }
    getChildren(element?: Item): Item[] { return element ? element.children ?? [] : this.items; }
    show(items: Item[], description = ""): void {
        this.items = items;
        this.view.description = description;
        this.event.fire(undefined);
    }
    dispose(): void { this.view.dispose(); this.event.dispose(); }
}

const flag = (state: unknown): string => {
    switch (state) {
        case "open": case "running": case "queued": return "pulse";
        case "succeeded": case "pass": case "completed": return "pass";
        case "unknown": case "needs_attention": case "waiting": return "warning";
        case "failed": case "fail": return "error";
        default: return "history";
    }
};

export function sessionItem(session: Doc): Item {
    const id = str(session.id);
    const source = doc(session.created_by);
    const actor = str(source.name) || label(source.kind);
    const profile = str(doc(session.profile).name) || (typeof session.profile === "string" && session.profile);
    const title = profile || (session.shared ? "共享终端" : "终端");
    return new Item(title + (session.created_at ? " · "+time(session.created_at) : ""),"terminal","terminal",{id},
        owner(session),[str(session.target_display_name) || str(session.target),actor,id,time(session.last_activity_at)].join("\n"));
}

export function activityItem(row: Doc): Item {
    const kind = str(row.kind);
    return new Item(str(row.label) || label(kind) + " · " + (str(row.target_display_name) || str(row.target,str(row.id).slice(0,8))),
        flag(row.state),"activity",row,label(row.verdict || row.state),[time(row.created_at),
            str(doc(row.source).name),str(row.id)].join("\n"));
}

async function devices(s: Scope): Promise<Item[]> {
    const [targets, sessions, grouping] = await Promise.all([s.targets(),s.runtime.get(["session","page","--limit","100"]),
        s.runtime.get(["target","group","list"])]);
    s.groupCount = rows(grouping.groups).length;
    const groups = new Map<string,Item[]>();
    const byId = new Map(rows(grouping.groups).map(g => [str(g.id),str(g.name)]));
    const active = rows(sessions.active);
    const items = [new Item(s.runtime.install.host.title,"server-environment","environment",{},
        s.root?.name ?? "独立设备管理",s.runtime.install.home)];
    if (!targets.length) items.push(new Item("添加第一台设备","add","addTarget"));
    for (const t of targets.sort((a,b) =>
        Number(active.some(row => row.target === b.name)) - Number(active.some(row => row.target === a.name)))) {
        const config = doc(t.config);
        if (t.binding_state !== "available") {
            items.push(new Item(str(t.name),"warning","refresh",{},"身份待核实","设备正在删除或配置已经变化，请刷新并重新核对。"));
            continue;
        }
        const children = active.filter(row => row.target === t.name && row.target_generation === t.target_generation &&
            row.target_config_fingerprint === t.target_config_fingerprint).map(sessionItem);
        const data = {name:t.name,target_generation:t.target_generation,target_config_fingerprint:t.target_config_fingerprint,
            config:{host:config.host,port:config.port,protocol:config.protocol,username:config.username}};
        const group = byId.get(str(doc(grouping.members)[str(t.name)]));
        if (group && !groups.has(group)) groups.set(group,[]);
        const parent = group ? groups.get(group)! : items;
        parent.push(new Item(str(t.display_name,str(t.name)),children.length ? "vm-active" : "device-desktop","device",data,
            str(config.protocol,"ssh").toUpperCase() + (children.length ? " · " + children.length + " 在线" : ""),
            targetLabel(t),children,"device"));
    }
    for (const [name,children] of groups)
        items.push(new Item(name,"folder","",{},str(children.length),"",children));
    if (targets.length) items.push(new Item("文件传输与记录","arrow-swap","fileHistory"));
    if (integer(sessions.active_total)>active.length || integer(sessions.history_total))
        items.push(new Item("查找其他终端","search","terminal"));
    return items;
}

async function tasks(s: Scope): Promise<Item[]> {
    const list = await s.runtime.get(["workflow","list","--limit","40","--summary"]);
    const groups = new Map<string,Item[]>();
    const items: Item[] = [];
    for (const f of rows(list.workflows)) {
        const item = new Item(str(f.name),"list-tree","task",{id:f.id,latest_run:f.latest_run,repeatable:f.repeatable,revision:f.revision},str(f.step_count) + " 步",str(f.description),undefined,"task");
        const name = str(f.group_name);
        if (!name) items.push(item);
        else { if (!groups.has(name)) groups.set(name,[]); groups.get(name)!.push(item); }
    }
    for (const [name,children] of groups)
        items.push(new Item(name,"folder","",{},str(children.length),"",children));
    if (!items.length) items.push(new Item("从模板或回执创建","add","createTask"));
    if (integer(list.total)>40) items.push(new Item("搜索全部任务","search","task"));
    items.push(new Item("管理任务与环境","settings-gear","taskLibrary"));
    return items;
}

async function boards(s: Scope): Promise<Item[]> {
    if (!s.root) return [new Item("选择工作区工程","folder-opened","environment"),
        new Item("独立运行交互测试","run-all","test")];
    const ctx = await s.runtime.get(contextArgs(s.project()));
    const suites = rows(ctx.suites);
    const items: Item[] = [];
    for (const suite of suites) {
        const boards = rows(suite.targets);
        for (const board of boards) {
            const ready = board.ready === true;
            if (!ready && board.reason === "board_busy") {
                const id = str(board.run_id);
                items.push(new Item(str(board.target),"lock",id ? "boardReport" : "history",id ? {id} : {},
                    str(suite.suite) + " · 资源占用",deviceNames(board,suite) +
                    "\n打开占用资源的上板记录" + (id ? " · " + id : "")));
                continue;
            }
            const data = {suite:suite.suite,target:board.target,workflow_id:board.workflow_id};
            const deploy = deployment(suite);
            items.push(new Item(str(board.target),ready ? "circuit-board" : "warning",ready ? "boardHome" : "bindings",
                data, str(suite.suite) + (deploy ? " · 仅部署" : "") + (ready ? board.default ? " · 默认" : "" : " · 待核对"),
                deviceNames(board,suite) + "\n" + str(board.reason),undefined,ready ? deploy ? "deployment" : "board" : "binding"));
        }
        if (!boards.length) items.push(new Item("绑定 " + str(suite.suite),"link","bindings",{suite:suite.suite}));
    }
    if (!suites.length) items.push(new Item("创建项目验证方案","new-file","createSuite"));
    if (suites.some(v => !deployment(v) && rows(v.targets).filter(t => t.ready).length>1)) items.push(new Item("多板验证","layers","batch"));
    items.push(new Item("独立运行交互测试","run-all","test"));
    return items;
}

function candidate(row: Doc, suite: Doc, board: Doc, targets: Doc[]): boolean {
    if (Object.entries(doc(board.devices)).some(([key,value])=>doc(row.bindings)[key]!==value)) return false;
    // Older managers only return role names. Those rows still require a
    // full report before they can be shown. Do not trust a matching alias.
    if (!row.project_board) return true;
    const ref = doc(row.project_board);
    const nodes = Object.entries(doc(ref.devices)).map(([key,value])=>({
        ...doc(value), key, target:doc(row.bindings)[key]
    }));
    return matchBoard({nodes,workflow_id:row.workflow_id,devices:row.bindings,
        verification:{...ref,source:"project"}},suite,board,targets);
}

export async function boardPage(s: Scope, suite: Doc, board: Doc, count = 6, start = 0):
    Promise<{items:Doc[]; next?:number}> {
    if (count<=0) return {items:[]};
    const results: Doc[] = [];
    const list = (offset:number) => s.runtime.get(["workflow","runs","--id",identifier(board.workflow_id),
        "--limit","100","--offset",String(offset)]);
    let [history,targets] = await Promise.all([list(start),s.targets()]);
    let offset = start, inspected = 0;
    // Bound work even for an old manager with thousands of archived runs.
    // Only two report processes may run together. Preserve chronological order.
    for (let page=0; ;page++) {
        const records = rows(history.runs);
        const total = integer(history.total,offset+records.length);
        const possible = records.map((row,index)=>({row,next:offset+index+1}))
            .filter(v=>candidate(v.row,suite,board,targets));
        for (let i=0; i<possible.length;) {
            const batch = possible.slice(i,i+Math.min(2,count-results.length,8-inspected));
            const reports = await Promise.all(batch.map(async ({row})=>{
                try {
                    const result = await s.runtime.get(["verify","report",identifier(row.id)]);
                    if (result.id===row.id && matchBoard(result,suite,board,targets))
                        return {...result,created_at:row.created_at};
                } catch (error) {
                    if (doc(error).code !== "not_verification") throw error;
                }
                return undefined;
            }));
            for (const result of reports) if (result) results.push(result);
            i += batch.length;
            inspected += batch.length;
            const next = batch.at(-1)!.next;
            if (results.length>=count || inspected>=8) return {items:results,next:next<total ? next : undefined};
        }
        offset += records.length;
        if (!records.length || offset>=total) return {items:results};
        if (page>=2) return {items:results,next:offset};
        history = await list(offset);
    }
}

export async function boardHistory(s: Scope, suite: Doc, board: Doc, count = 6): Promise<Doc[]> {
    return (await boardPage(s,suite,board,count)).items;
}

// Only ask for the original manager receipt. Never reissue a submission or
// fetch protected Agent output, monitor a remote device, or confirm an action.
const trackable = new Set(["board","batch","workflow","test","exec","transfer","relay"]);
const polling = new Set(["running","starting","queued","preparing","pending","dispatching","cancel_requested"]);
const finished = new Set(["succeeded","failed","completed","cancelled","canceled","failed_to_start","rejected"]);

async function receipt(s: Scope,e: Entry): Promise<Item | undefined> {
    let state = "needs_attention";
    if (trackable.has(e.kind)) {
        try {
            const result = await s.runtime.get(lookup(e),{timeout:12000});
            s.active();
            if (result.request_id === e.id && (e.kind !== "batch" || Array.isArray(result.runs))) {
                state = str(result.state,"needs_attention");
                if (finished.has(state) && !outstanding(result)) {
                    await s.journal.settle(e,result);
                    return;
                }
                if (!polling.has(state) && state !== "waiting") state = "unknown";
            }
        } catch { /* Timeout, missing or mismatched evidence keeps the original intent lock. */ }
    }
    return new Item(e.label,polling.has(state) ? "sync" : "warning","receipt",
        {id:e.id,state,tracking:polling.has(state)},label(state),e.id);
}

async function records(s: Scope): Promise<Item[]> {
    const pending = (await s.journal.list(true)).slice(0,4);
    const [activity, actions] = await Promise.all([s.runtime.get(["activity","list","--limit","10","--grouped"]),
        Promise.all(pending.map(e => receipt(s,e)))]);
    return [...actions.filter((v): v is Item => !!v),
        ...rows(activity.items).map(activityItem),new Item("查找全部记录","history","history"),
        new Item("按原编号找回","search","recover")];
}

const builders = {devices,tasks,boards,records};
export async function build(name: View, s: Scope): Promise<Item[]> {
    try { return await builders[name](s); }
    catch (err) {
        if (s.runtime.install.bridge && ["wsl_stopped","wsl_unavailable","wsl_identity","unsafe_install","daemon_not_running"]
            .includes(str(doc(err).code))) {
            return [new Item("重新连接管理器","warning","connection",{},"连接中断",errorMessage(err))];
        }
        return [new Item("重新读取","warning","refresh",{},"读取失败",errorMessage(err)),
            new Item("查看环境","server-environment","manage")];
    }
}
