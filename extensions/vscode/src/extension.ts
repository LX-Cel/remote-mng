import * as vscode from "vscode";
import * as path from "node:path";
import {Doc, doc, display, errorMessage, Failure, identifier, rows, str, time, verdict} from "./model";
import {defaultRoot, discover, hash, identify, Installation, Runtime} from "./runtime";
import {Entry, Journal} from "./journal";
import {Navigation, Scope} from "./scope";
import {build, Item, Tree, View, views, boardHistory} from "./views";
import {Observer} from "./observer";
import {Sidebar} from "./sidebar";
import {act, choice, confirm, guard, Page, pick} from "./ui";
import {batchReport, recover, report} from "./reports";
import {bindProject, contextArgs, createSuite, deployment, deviceNames, verify} from "./verification";
import {connect, terminal} from "./terminal";
import {browse, fileHistory, fileReport, filesHome, relay, sendFile} from "./files";
import {route} from "./routes";

class Workbench implements vscode.Disposable, Navigation {
    private readonly sidebar: Sidebar;
    private readonly observer = new Observer();
    private readonly trees = new Map<View,Tree>();
    private readonly status = vscode.window.createStatusBarItem("remoteMng.host",vscode.StatusBarAlignment.Left,21);
    private scope?: Scope;
    private generation = 0;
    private viewRevision = 0;
    private initialized = false;
    private timer?: NodeJS.Timeout;
    private current?: Promise<void>;
    private install?: Installation;
    private root?: vscode.WorkspaceFolder;
    private disposed = false;
    private welcome?: Item;

    constructor(private readonly context: vscode.ExtensionContext) {
        const c = context.subscriptions;
        this.status.name = "remote-mng";
        this.status.command = "remoteMng.environment";
        this.sidebar = new Sidebar(context.extensionUri,{
            scope:()=>this.scope,read:name=>this.trees.get(name)?.items ?? [],open:(kind,data)=>this.open(kind,data),
            reveal:()=>{
                if (this.welcome) this.sidebar.reset(this.welcome);
                if (!this.initialized) void this.init(false);
                else if (this.scope && !this.current) this.refresh();
            }
        });
        c.push(this.observer,vscode.window.registerWebviewViewProvider("remoteMng.observer",this.observer,
            {webviewOptions:{retainContextWhenHidden:true}}));
        c.push(this.status,this.sidebar,vscode.window.registerWebviewViewProvider("remoteMng.overview",this.sidebar,
            {webviewOptions:{retainContextWhenHidden:true}}));
        for (const name of views) {
            const tree = new Tree(name,() => {
                if (this.welcome) this.showWelcome();
                if (!this.initialized) void this.init(false);
                else if (this.scope && !this.current) this.refresh();
            });
            this.trees.set(name,tree);
            c.push(tree);
        }
        this.placeholder("选择运行环境","environment");
        const commands = context.extension.packageJSON.contributes.commands as {command:string}[];
        for (const item of commands) {
            const id = item.command.slice("remoteMng.".length);
            c.push(vscode.commands.registerCommand(item.command,(arg?: unknown) => guard(async () => {
                if (arg instanceof Item && !this.valid(arg)) throw new Failure("selection_expired","列表已刷新，请重新选择原对象。");
                const data = arg instanceof Item ? arg.data : {};
                const uri = arg instanceof vscode.Uri ? arg : undefined;
                await this.open(id,data,uri);
            })));
        }
        c.push(vscode.commands.registerCommand("remoteMng._open",(item: unknown) => guard(async () => {
            if (item instanceof Item && this.valid(item)) await this.open(item.action,item.data);
        })));
        c.push(vscode.workspace.onDidChangeWorkspaceFolders(() => this.reset()),
            vscode.workspace.onDidChangeConfiguration(e => { if (e.affectsConfiguration("remoteMng.installRoot") || e.affectsConfiguration("remoteMng.stateHome")) this.reset(); }));
        if (this.sidebar.visible || [...this.trees.values()].some(t => t.visible)) void this.init(false);
    }
    private valid(item: Item): boolean {
        const contains = (v: Item): boolean => v === item || !!v.children?.some(contains);
        return [...this.trees.values()].some(tree => tree.items.some(contains));
    }
    dispose(): void {
        this.disposed = true;
        this.generation++;
        clearTimeout(this.timer);
        this.scope?.dispose();
    }
    private reset(): void {
        this.generation++;
        this.scope?.dispose();
        this.scope = undefined;
        this.install = undefined;
        this.initialized = false;
        this.current = undefined;
        this.placeholder("环境已变化，请重新选择","environment");
        if (this.sidebar.visible || [...this.trees.values()].some(t => t.visible)) void this.init(false);
    }
    private showWelcome(): void {
        const trees = [...this.trees.values()];
        const first = trees.find(t => t.visible) ?? trees[0];
        for (const tree of trees) tree.show(tree === first && this.welcome ? [this.welcome] : []);
    }
    private placeholder(title: string, action: string, help = ""): void {
        this.welcome = new Item(title,action === "start" ? "play" :
            action === "environment" ? "server-environment" : "settings-gear",action,{},"",help);
        this.showWelcome();
        this.sidebar.reset(this.welcome);
        this.status.text = "$(server-environment) " + (this.install?.host.title ?? "remote-mng");
        this.status.tooltip = help || title;
        this.status.command = "remoteMng." + action;
        this.status.show();
    }
    private config(): vscode.WorkspaceConfiguration { return vscode.workspace.getConfiguration("remoteMng"); }

    private async resolve(selected?: vscode.WorkspaceFolder): Promise<Installation> {
        if (!vscode.workspace.isTrusted || (vscode.workspace.workspaceFolders ?? []).some(f =>
            !["file","vscode-remote"].includes(f.uri.scheme))) throw new Failure("unsupported_host","请选择受信任的本机或远程工程。");
        const host = identify(vscode.env.remoteName,selected?.uri.authority ?? "");
        // A test instance uses a separate VS Code profile and a fixed checkout
        // interpreter. Production never accepts an executable from the environment.
        const fixture = process.env.RMG_VSCODE_LAB;
        if (this.context.extensionMode !== vscode.ExtensionMode.Production && fixture && path.isAbsolute(fixture) &&
            path.normalize(fixture).split(path.sep).includes(".test-state")) {
            const root = path.resolve(this.context.extensionUri.fsPath,"../..");
            const executable = path.join(root,process.platform === "win32" ? ".venv/Scripts/rmg.exe" : ".venv-linux/bin/rmg");
            return {host,root,home:path.join(fixture,"state"),version:"回环联调",executable,prefix:[],test:true,
                identity:hash(JSON.stringify([host,root,fixture]))};
        }
        const root = this.config().inspect<string>("installRoot")?.globalValue ?? "";
        const home = this.config().inspect<string>("stateHome")?.globalValue ?? "";
        return discover(host,root,home);
    }

    private async configure(): Promise<void> {
        const cfg = this.config();
        const root = await vscode.window.showInputBox({title:"受管安装根目录",value:cfg.inspect<string>("installRoot")?.globalValue ?? "",
            placeHolder:defaultRoot(),prompt:"在当前宿主上读取安装标记和启动器摘要。留空使用默认目录。",ignoreFocusOut:true});
        if (root === undefined) return;
        const home = await vscode.window.showInputBox({title:"管理器状态目录",value:cfg.inspect<string>("stateHome")?.globalValue ?? "",
            prompt:"留空使用该安装的状态目录。与 Agent 协作时须使用同一账户和目录。",ignoreFocusOut:true});
        if (home === undefined) return;
        const found = await discover(identify(vscode.env.remoteName,this.root?.uri.authority ?? ""),root,home);
        if (!await confirm("保存到此宿主的用户设置？",found.root + "\n" + found.home +
            "\n更换环境将关闭此窗口的编辑器通道，原会话保留。","保存环境")) return;
        await cfg.update("installRoot",root || undefined,vscode.ConfigurationTarget.Global);
        await cfg.update("stateHome",home || undefined,vscode.ConfigurationTarget.Global);
        this.reset();
        await this.init(true);
    }

    private init(interactive: boolean, start = false): Promise<void> {
        if (this.current) return this.current;
        const id = ++this.generation;
        this.initialized = true;
        const work = this.prepare(id,interactive,start).catch(error => {
            if (this.generation !== id || this.disposed) return;
            const message = errorMessage(error);
            const stopped = error instanceof Failure && error.code === "daemon_not_running";
            this.placeholder(stopped ? "启动此环境的管理器" : "检查受管安装",stopped ? "start" : "manage",message);
            if (!stopped && interactive) void vscode.window.showErrorMessage(message);
        }).finally(() => { if (this.current === work) this.current = undefined; });
        this.current = work;
        return work;
    }
    private async prepare(id: number, interactive: boolean, start: boolean): Promise<void> {
        const folders = vscode.workspace.workspaceFolders ?? [];
        const key = "remoteMng.root";
        const previous = this.context.workspaceState.get<string>(key);
        let selected = folders.find(f => f.uri.toString() === previous) ?? (folders.length === 1 ? folders[0] : undefined);
        if (interactive && folders.length > 1 && !start) {
            selected = await vscode.window.showWorkspaceFolderPick({placeHolder:"选择工程。仅使用该工程的验证规则。"});
            if (!selected) return;
        }
        if (folders.length > 1 && !selected) { this.placeholder("选择工作区工程","environment"); return; }
        if (id !== this.generation || this.disposed) return;
        const installed = await this.resolve(selected);
        if (id !== this.generation || this.disposed) return;
        this.install = installed;
        const consent = "approved." + installed.identity;
        if (!installed.test && !this.context.globalState.get<boolean>(consent)) {
            if (!interactive) { this.placeholder("核对 " + installed.host.title,"environment",installed.root); return; }
            const warn = installed.host.kind === "wsl" && /^\/mnt\/[a-z]\//i.test(installed.home)
                ? "\n此路径可能无法满足凭据存储所需的 Linux 私有权限，建议使用 WSL 原生目录。" : "";
            if (!await confirm("使用此环境的 remote-mng？",installed.host.title + " · " + installed.host.account +
                "\n安装 " + installed.root + " · " + installed.version + "\n状态 " + installed.home +
                "\n先读取本机能力和运行状态。不会自动启动管理器或连接设备。" + warn,"核对并使用")) return;
            await this.context.globalState.update(consent,true);
        }
        if (id !== this.generation || this.disposed) return;
        if (selected) await this.context.workspaceState.update(key,selected.uri.toString());
        if (id !== this.generation || this.disposed) return;
        clearTimeout(this.timer);
        this.scope?.dispose();
        this.scope = undefined;
        this.root = selected;
        this.placeholder("正在核对运行环境…","environment");
        const runtime = new Runtime(installed);
        try {
            const status = await runtime.inspect(start);
            if (id !== this.generation || this.disposed) { runtime.dispose(); return; }
            if (!runtime.editor) throw new Failure("incompatible","管理器 " + str(status.version) +
                " 不支持完整编辑器协议，请使用同分支配套安装。原会话已保留。");
        } catch (e) { runtime.dispose(); throw e; }
        this.scope = new Scope(this.context.extensionUri,{runtime,root:selected,secrets:this.context.secrets,
            journal:new Journal(this.context.globalStorageUri.fsPath,installed,selected?.uri.fsPath)},this);
        await this.load();
    }

    private async load(recordsOnly = false): Promise<void> {
        clearTimeout(this.timer);
        const s = this.scope;
        if (!s || this.disposed) return;
        this.welcome = undefined;
        // A periodic refresh must not invalidate a pending root or environment choice.
        const epoch = ++this.viewRevision;
        const tracked = (): unknown[] => (this.trees.get("records")?.items ?? [])
            .filter(item => item.data.tracking).map(item => item.data.id);
        const previous = tracked();
        const host = s.runtime.install.host;
        const setStatus = (items: Item[]): void => {
            const attention = items.find(item => item.action === "receipt" ||
                ["running","unknown","waiting","needs_attention"].includes(str(item.data.state)));
            if (attention) {
                this.status.text = "$(pulse) " + display(attention.label) + " · " + display(attention.description);
                this.status.command = {command:"remoteMng._open",title:"查看原记录",arguments:[attention]};
                this.status.tooltip = display(attention.tooltip);
                this.status.show();
                return;
            }
            this.status.text = "$(circuit-board) " + display(host.title);
            this.status.command = "remoteMng.environment";
            this.status.tooltip = s.title + "\n" + s.runtime.install.home;
            this.status.show();
        };
        const names: readonly View[] = recordsOnly ? ["records"] : views;
        await Promise.all(names.map(async name => {
            const items = await build(name,s);
            if (this.scope !== s || epoch !== this.viewRevision) return;
            this.trees.get(name)?.show(items,name === "boards" ? s.root?.name : undefined);
            if (name === "records") setStatus(items);
            if (recordsOnly || name === "devices") this.sidebar.update();
        }));
        if (this.scope !== s || epoch !== this.viewRevision || this.disposed) return;
        const live = tracked();
        if (recordsOnly && previous.some(id => !live.includes(id))) {
            // A board may have just become available. Refresh bindings even when its report is closed.
            return this.load();
        }
        this.sidebar.update();
        const visible = this.sidebar.visible || [...this.trees.values()].some(t => t.visible);
        if (live.length || visible) {
            const follow = !!live.length && visible;
            this.timer = setTimeout(() => void this.load(follow),follow ? 2500 : 30000);
        }
    }
    refresh(): void {
        this.viewRevision++;
        clearTimeout(this.timer);
        this.timer = setTimeout(() => void this.load(),250);
    }

    async observe(id:string):Promise<void> {
        if (this.scope) await this.observer.open(this.scope,id);
    }

    followBoard(scope: Scope, receipt: Doc): void {
        if (scope===this.scope) this.sidebar.followBoard(scope,receipt);
    }

    inspect(page: Page, reveal: boolean): void {
        if (this.config().get<boolean>("nativeViews")) {
            if (reveal) void vscode.window.showInformationMessage("要固定报告，请在设置中关闭 remoteMng.nativeViews。");
            return;
        }
        this.sidebar.inspect(page,reveal);
    }

    async entry(entry: Entry, result: Doc): Promise<void> {
        if (entry.kind === "board") return this.open("boardReport",result);
        if (entry.kind === "batch") return this.open("batchReport",result);
        if (entry.kind === "workflow") return this.open("taskReport",result);
        if (entry.kind === "session") return this.open("terminal",result);
        if (entry.kind === "test") return this.open("testReport",result);
        if (entry.kind === "relay") return this.open("fileReport",result);
        if (entry.kind === "draft") {
            await vscode.window.showInformationMessage("原变更已登记 · " +
                display(result.workflow_id ?? result.environment_id ?? result.group_id,entry.id) +
                (result.revision ? " · 修订 " + str(result.revision) : ""));
            return this.open("taskLibrary");
        }
        if (entry.kind === "inspect") return this.open("inspection",result);
        if (entry.kind === "agent") return this.open("agentReport",{...result,locator:entry.id});
        return this.open("operation",result);
    }

    async open(action: string, data: Doc = {}, uri?: vscode.Uri): Promise<void> {
        if (this.disposed || !vscode.workspace.isTrusted) return;
        if (this.current) await this.current;
        if (action === "environment" && this.scope) {
            const current = this.scope;
            const i = current.runtime.install;
            const selected = await pick("当前环境 · " + current.title,[
                choice("管理器与工具设置","manage",i.host.account + " · " + i.version,i.home),
                choice("重新选择工作区工程","project",current.root?.name),
                choice("指定此宿主的安装与状态目录","configure",i.root),
                choice("重新核对运行环境","reload","重新连接需要重新配对")]);
            if (!selected) return;
            if (selected === "configure") return this.configure();
            if (selected === "manage") return route(current,"manage",{});
            if (!await confirm("切换或重新核对环境？","将关闭当前插件面板并停止续租。原终端和已提交的任务会保留。","重新核对")) return;
            return this.init(true);
        }
        if (action === "manage" && !this.scope) {
            const choiceId = await pick("配置当前环境",[
                choice("核对受管安装","environment",this.install?.root ?? defaultRoot()),
                choice("指定安装根目录与状态目录","configure"),
                choice("打开 VS Code 用户设置","settings")]);
            if (choiceId === "configure") return this.configure();
            if (choiceId === "settings") { await vscode.commands.executeCommand("workbench.action.openSettings","@ext:remote-mng.remote-mng"); return; }
            if (!choiceId) return;
        }
        if (action === "start") {
            if (this.scope) { await vscode.window.showInformationMessage("管理器已运行。"); return; }
            if (!await confirm("启动此环境的管理器？",this.install?.home ?? "仅启动所选安装。","启动管理器")) return;
            return this.init(true,true);
        }
        if (!this.scope) {
            await this.init(true);
            if (!this.scope || ["refresh","manage","environment"].includes(action)) return;
        }
        const s: Scope = this.scope;
        s.active();
        if (action === "refresh") { s.pages.refresh(); await this.load(); return; }
        if (action === "receipt") {
            const entry = (await s.journal.list()).find(e => e.id === data.id);
            if (entry) await s.recover(entry);
            return;
        }
        if (action === "device" && data.name) this.sidebar.select(str(data.name));
        if (action === "terminal") return terminal(s,data);
        if (action === "connect") return connect(s,data);
        if (action === "upload" || action === "download") return sendFile(s,action,data,uri);
        if (action === "filesHome") return filesHome(s,data);
        if (action === "files") return browse(s,data);
        if (action === "fileHistory") return fileHistory(s);
        if (action === "fileReport") return fileReport(s,data);
        if (action === "transfer") return relay(s,data);
        if (action === "boardReport" || action === "taskReport") return report(s,data,action === "boardReport");
        if (action === "batchReport") return batchReport(s,data);
        if (action === "createSuite") return createSuite(s);
        if (action === "bindings") return bindProject(s,data);
        if (action === "verifyPackage" || action === "deployPackage") {
            const source = uri ?? (await vscode.window.showOpenDialog({title:"选择当前工程的输入包",defaultUri:s.root?.uri}))?.[0];
            if (source) await verify(s,action === "deployPackage" ? "deploy" : "verify",data,source);
            return;
        }
        if (action === "verify" || action === "deploy" || action === "batch") return verify(s,action,data,uri);
        if (action === "recover") return recover(s);
        if (action === "boardHome") return boardHome(s,data);
        if (action === "activity") {
            if (data.kind === "session") return terminal(s,data);
            if (data.kind === "workflow") {
                const id = identifier(data.workflow_run_id ?? data.id);
                const info = await s.runtime.get(["workflow","report",id]);
                return report(s,{id},!!info.verification);
            }
            if (data.kind === "test") return this.open("testReport",data);
            if (data.record_kind === "console_file_request") return fileReport(s,data);
            return this.open("operation",data);
        }
        return route(s,action,data);
    }
}

function boardHome(s: Scope, data: Doc): void {
    s.pages.show("board:" + data.workflow_id + ":" + data.target,str(data.target) + " · " + str(data.suite),async () => {
        const ctx = await s.runtime.get(contextArgs(s.project(),str(data.suite)));
        const suite = rows(ctx.suites)[0] ?? {};
        const board = rows(suite.targets).find(t => t.target === data.target && t.workflow_id === data.workflow_id);
        if (!board) throw new Failure("target_binding_changed","原绑定已失效。");
        const history = await boardHistory(s,suite,board);
        const deploy = deployment(suite);
        const artifact = str(doc(board.artifact).name);
        return {layout:"library",icon:"chip",title:str(board.target),kicker:s.title + "  /  " + str(suite.suite),summary:deviceNames(board,suite),
            status:board.ready ? "就绪" : "待核对",facts:[["方案",suite.name],["执行范围",deploy ? "仅部署并回读版本" : "上板验证 · 含 TI"],
                ["可替换的输入包",artifact],["规则 SHA-256",suite.sha256]],
            actions:[...(board.ready ? [act(deploy ? "预检部署" : "预检上板验证",() => verify(s,deploy ? "deploy" : "verify",data),"primary"),
                ...(artifact ? [act("选择输入包",() => s.nav.open(deploy ? "deployPackage" : "verifyPackage",data))] : [])] : []),
                act("核对绑定",() => bindProject(s,data)),...(!deploy && rows(suite.targets).filter(t => t.ready).length>1 ?
                    [act("多板验证",() => verify(s,"batch",data))] : [])],
            sections:[{title:"当前方案与设备的近期运行",note:history.length ? "" : "没有匹配的历史记录。",
                rows:history.map(v => ({key:str(v.id),icon:"history",title:time(v.created_at),status:verdict(v),
                    facts:[["运行编号",v.id]],
                    sub:str(doc(v.issue).reason),actions:[act("查看证据",() => report(s,v,true))]}))}]};
    });
}
export function activate(context: vscode.ExtensionContext): void {
    context.subscriptions.push(new Workbench(context));
}
