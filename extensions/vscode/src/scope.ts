import * as vscode from "vscode";
import {isAbsolute, posix, win32} from "node:path";
import {linuxPath} from "./wsl";
import {Doc, doc, display, Failure, identifier, required, rows, str, strs} from "./model";
import {CallOptions, hash, inside, Runtime} from "./runtime";
import {Entry, Journal, Kind, lookup, passwordUncertain} from "./journal";
import {choice, confirm, Page, Pages, pick} from "./ui";

export interface Location { root?: vscode.WorkspaceFolder; managerRoot?: string; runtime: Runtime; journal: Journal; secrets: vscode.SecretStorage; }
export interface Navigation {
    refresh(): void;
    inspect?(page: Page, reveal: boolean): void;
    observe?(id: string): Promise<void>;
    followBoard?(scope: Scope, receipt: Doc): void;
    open(kind: string, data?: Doc, uri?: vscode.Uri): Promise<void>;
    entry(entry: Entry, result: Doc): Promise<void>;
}

export function targetLabel(t: Doc): string {
    const c = doc(t.config);
    return [str(c.protocol,"ssh").toUpperCase(),str(c.username),str(c.host),str(c.port)].filter(Boolean).join(" · ");
}

export function roleDevices(devices: Doc[], task: Doc, key: string): Doc[] {
    if (!Array.isArray(doc(task.role_actions)[key])) return [];
    const actions = strs(doc(task.role_actions)[key]);
    const tests = strs(doc(task.role_tests)[key]);
    return workflowDevices(devices,actions,tests);
}

export function workflowDevices(devices: Doc[], actions: string[], tests: string[] = []): Doc[] {
    return devices.filter(d => d.binding_state==="available" &&
        tests.every(test=>Array.isArray(d.runnable_tests) && d.runnable_tests.includes(test)) && actions.every(action => {
        if (Array.isArray(d.workflow_actions)) return d.workflow_actions.includes(action);
        // Older managers only report the explicit allowlist. They still run preflight.
        const allow = doc(d.config).allowed_actions;
        const permission = action==="download" || action==="upload" ? "transfer" : action==="test" ? "session" : action;
        return !Array.isArray(allow) || allow.includes(permission);
    }));
}

export const binding = (t: Doc): string[] => ["--expected-generation",required(t.target_generation,"设备代次"),
    "--expected-fingerprint",required(t.target_config_fingerprint,"设备配置指纹")];

export class Scope {
    readonly pages: Pages;
    deviceCount?: number;
    groupCount?: number;
    readonly runtime: Runtime;
    readonly root?: vscode.WorkspaceFolder;
    readonly journal: Journal;
    private readonly managerRoot?: string;
    readonly title: string;
    readonly secrets: vscode.SecretStorage;
    readonly disposables: vscode.Disposable[] = [];
    constructor(readonly extension: vscode.Uri, value: Location, readonly nav: Navigation) {
        this.runtime = value.runtime;
        this.secrets = value.secrets;
        this.root = value.root;
        this.managerRoot = value.managerRoot;
        this.journal = value.journal;
        this.title = this.runtime.install.host.title + "  /  " + (this.root?.name ?? "独立设备管理");
        this.pages = new Pages(extension,page => nav.inspect?.(page,false));
    }
    dispose(): void {
        this.pages.dispose();
        for (const d of this.disposables.splice(0)) d.dispose();
        this.runtime.dispose();
    }
    active(): void {
        if (!vscode.workspace.isTrusted) throw new Failure("untrusted","请先核对工作区信任状态。");
        this.runtime.assertLive();
    }
    project(): string {
        if (!this.root) throw new Failure("no_project","请先通过环境选择器指定一个工作区工程。");
        if (this.runtime.install.bridge && !this.managerRoot) throw new Failure("wsl_path","请重新核对 WSL 工程目录。");
        return this.managerRoot ?? this.root.uri.fsPath;
    }
    get fileHost(): string {
        return this.runtime.install.bridge ? "Windows 本机" : this.runtime.install.host.title;
    }
    async workspaceBinding(value: string): Promise<string> {
        if (this.runtime.install.bridge) return value.startsWith("/") && !value.startsWith("//")
            ? linuxPath(value) : this.runtime.managerPath(value,"directory");
        if (!isAbsolute(value)) throw new Failure("invalid_field","请选择当前宿主的绝对目录。");
        return value;
    }
    /** Only fields owned by workspace roles may cross the filesystem boundary. */
    async workflowPath(roles: Doc[], role: unknown, field: string, value: string): Promise<string> {
        if (!this.runtime.install.bridge || !roles.some(r => r.key === role && r.kind === "workspace") ||
            !/^(?:[a-z]:|[\\/]{2})/i.test(value)) return value;
        if (field === "produces") {
            const pattern = win32.basename(value);
            if (!pattern || /[\\/]$/.test(value) || pattern === "." || pattern === "..")
                throw new Failure("invalid_field","请填写产物文件名。");
            return posix.join(await this.runtime.managerPath(win32.dirname(value),"directory"),pattern);
        }
        return this.runtime.managerPath(value,field === "source" ? "input" :
            field === "destination" ? "output" : "directory");
    }
    file(uri: vscode.Uri, project = false): string {
        this.active();
        if (!(uri instanceof vscode.Uri) || !["file","vscode-remote"].includes(uri.scheme) ||
            (this.root && (uri.scheme !== this.root.uri.scheme || uri.authority !== this.root.uri.authority)) ||
            (this.runtime.install.bridge && (uri.scheme !== "file" || uri.authority)) ||
            !isAbsolute(uri.fsPath) || (project && (!this.root || !inside(this.root.uri.fsPath,uri.fsPath)))) {
            throw new Failure("wrong_file","请选择当前工作区宿主上的文件，或切换到它所属的工程。");
        }
        return uri.fsPath;
    }
    async chooseFile(title: string, supplied?: vscode.Uri, project = false): Promise<string | undefined> {
        const uri = supplied ?? (await vscode.window.showOpenDialog({title,canSelectMany:false,canSelectFiles:true,
            canSelectFolders:false,defaultUri:this.root?.uri}))?.[0];
        if (uri) return this.file(uri, project);
        return undefined;
    }

    async targets(): Promise<Doc[]> {
        this.active();
        const list = await this.runtime.read(["target","list","--with-identity"]);
        if (!Array.isArray(list)) throw new Failure("incompatible","无法读取设备清单。");
        this.deviceCount = list.length;
        return rows(list).map(t => ({...t,binding_state:t.target_generation && t.target_config_fingerprint ? "available" : "unavailable"}));
    }
    async target(name?: unknown, title = "选择设备"): Promise<Doc | undefined> {
        const available = str(name) ? [] : (await this.targets()).filter(t => t.binding_state === "available");
        const selected = str(name) || (available.length===1 ? str(available[0]?.name) : await pick(title,available.map(t =>
            choice(str(t.display_name,str(t.name)),str(t.name),targetLabel(t),t.display_name ? str(t.name) : undefined))));
        if (!selected) return;
        this.active();
        const t = await this.runtime.get(["target","get",selected]);
        if (t.name !== selected) throw new Failure("wrong_target","设备名称与所选对象不符，请刷新。");
        const listed = available.find(v => v.name === selected);
        if (listed && (t.target_generation !== listed.target_generation ||
            t.target_config_fingerprint !== listed.target_config_fingerprint))
            throw new Failure("target_binding_changed","选择期间设备发生了变化。");
        return t;
    }
    async checked(data: Doc, title = "选择设备"): Promise<Doc | undefined> {
        const t = await this.target(data.name,title);
        if (!t) return;
        const previous = doc(data.reviewed);
        const incompatible = (v: Doc) => ["target_generation","target_config_fingerprint"].some(key =>
            !!v[key] && t[key] !== v[key]);
        if (previous.binding_state === "unavailable" || data.binding_state === "unavailable" ||
            incompatible(previous) || incompatible(data) ||
            data.config && targetLabel(t) !== targetLabel(data)) {
            throw new Failure("target_binding_changed","连接设置或设备已更换。请刷新设备并重新核对身份。");
        }
        return t;
    }
    ownerKey(id: string): string {
        return "agent.owner.v1." + hash(this.journal.directory + "/" + identifier(id));
    }
    async recover(e: Entry): Promise<void> {
        this.active();
        const auth = e.kind === "agent" ? await this.secrets.get(this.ownerKey(e.id)) : undefined;
        if (e.kind === "agent" && !auth) throw new Failure("owner_missing","本窗口没有原调用的授权，请只查看状态。");
        const result = await this.runtime.get(lookup(e),auth ? {input:JSON.stringify({request_id:auth})} : {});
        if (str(result.request_id) && result.request_id !== e.id) {
            throw new Failure("wrong_receipt","返回的请求号不匹配，已停止。");
        }
        if (auth) await this.secrets.store(this.ownerKey("map-" + identifier(result.id)),e.id);
        if (!passwordUncertain(e,result)) await this.journal.settle(e,result);
        await this.nav.entry(e,result);
        this.nav.refresh();
    }
    async write(kind: Kind, label: string, args: string[], target?: string, opts: CallOptions = {}): Promise<Doc> {
        this.active();
        const e = await this.journal.begin(kind,label,[...args,opts.input ?? ""],target);
        let submitted = false;
        try {
            this.active();
            submitted = true;
            const result = await this.runtime.submit([...args,"--request-id",e.id],opts);
            if (str(result.request_id) && result.request_id !== e.id) {
                throw new Failure("wrong_receipt","返回的请求号与本次提交不同。");
            }
            await this.journal.settle(e,result);
            return {...result, request_id:e.id};
        } catch (error) {
            const failure = error instanceof Failure ? error : new Failure("unknown","请按原请求号查询。");
            if (!submitted || failure.details.business_input === "not_sent" || failure.details.open_outcome === "not_started" ||
                ["workflow_review_changed","target_binding_changed","workflow_conflict","config_conflict",
                    "invalid_arguments","invalid_params","incompatible","test_interface_required","workflow_name_conflict",
                    "invalid_workflow","workflow_in_use","workflow_environment_stale","workflow_group_conflict",
                    "workflow_digest_mismatch","test_not_allowed","invalid_test_parameters",
                    "extension_changed","extension_disabled","extension_missing","extension_busy","extension_context",
                    "extension_permission","invalid_extension","invalid_extension_data"].includes(failure.code)) {
                await this.journal.settle(e,{state:"rejected"});
            } else if ((kind === "transfer" || kind === "session" || kind === "exec" || kind === "workflow" || kind === "test") &&
                ["timeout","daemon_unreachable","invalid_response","unknown","connection_lost"].includes(failure.code)) {
                // Lost transport acknowledgement: a bounded read of the original
                // request can recover a receipt, never submit the command again.
                this.active();
                const original = await this.runtime.get(lookup(e),{timeout:5000}).catch(()=>undefined);
                if (original) {
                    const matches = kind === "workflow" ? original.workflow_id === target :
                        kind === "test" ? original.target === target && original.test === args[2] :
                        original.target === target && original.kind === kind;
                    if (!original.id || original.request_id !== e.id || !matches)
                        throw new Failure("wrong_receipt","回执与原请求不匹配。",{request_id:e.id});
                    await this.journal.settle(e,original);
                    return original;
                }
            }
            throw new Failure(failure.code, failure.message + "  请求号 " + e.id, {...failure.details,request_id:e.id});
        } finally { this.nav.refresh(); }
    }

    async console(destination: {target: string} | {session: string}): Promise<void> {
        this.active();
        const bySession = "session" in destination;
        const name = bySession ? identifier(destination.session) : required(destination.target,"设备");
        if (this.runtime.install.host.kind === "ssh") {
            await vscode.window.showInformationMessage("请在开发机的私人终端运行 rmg ui 并按项目指南建立私有端口转发。" +
                " 核对此环境和" + (bySession ? "终端 " : "设备 ") + display(name) + "。请勿分享访问链接。",{modal:true});
            return;
        }
        if (!await confirm("在此环境打开控制台？",this.title + "\n" + (bySession ? "终端 " : "设备 ") + name +
            "\n仅在你的私人浏览器中打开。", "打开控制台")) return;
        const result = await this.runtime.get(["ui",bySession ? "--session" : "--device",name]);
        if (result.browser_opened !== true || (bySession ? result.session_id !== name : result.target !== name && result.device !== name)) {
            throw new Failure("browser_unavailable",this.runtime.install.bridge ?
                "请在 "+this.runtime.install.bridge.choice.distribution+" 的私人终端使用同一账户和状态目录运行 rmg ui。" :
                "请在当前宿主的私人终端通过 rmg ui 打开控制台。");
        }
    }
}
