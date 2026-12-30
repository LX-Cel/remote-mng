import {installName, matchesRelease} from "./release";
import {spawn, ChildProcessWithoutNullStreams} from "node:child_process";
import {createHash} from "node:crypto";
import {lstat, readFile, realpath} from "node:fs/promises";
import {homedir, hostname, release, userInfo} from "node:os";
import * as path from "node:path";
import {Doc, doc, isDoc, Failure, required, str, wire} from "./model";
import {Bridge, mapWsl, PathUse, requireRunning, wslEnv, wslError, wslSystem} from "./wsl";

export type HostKind = "windows" | "wsl" | "ssh" | "linux";
export interface Host { kind: HostKind; title: string; account: string; authority: string; }
export interface Installation {
    host: Host; root: string; home: string; version: string; executable: string; prefix: string[];
    identity: string; test?: boolean; bridge?: Bridge;
}
export function hash(value: string | Buffer): string {
    return createHash("sha256").update(value).digest("hex");
}

export function hostKind(remote: string | undefined, platform: NodeJS.Platform, wsl: boolean): HostKind {
    if (remote === "wsl" && platform === "linux" && wsl) return "wsl";
    if (remote === "ssh-remote" && platform === "linux") return "ssh";
    if (!remote && platform === "win32") return "windows";
    if (!remote && platform === "linux") return wsl ? "wsl" : "linux";
    throw new Failure("unsupported_host", "请在 Windows、WSL 或 Remote SSH 的 Linux 工作区侧安装并运行扩展。");
}

export function identify(remote: string | undefined, authority: string): Host {
    const kind = hostKind(remote, process.platform, !!process.env.WSL_DISTRO_NAME || /microsoft/i.test(release()));
    const name = {windows:"Windows", linux:"Linux", wsl:"WSL " + (process.env.WSL_DISTRO_NAME ?? ""),
        ssh:"Remote SSH"}[kind];
    return {kind, title:name.trim() + " · " + hostname(), account:userInfo().username, authority};
}

function absolute(value: string): string {
    if (!path.isAbsolute(value) || /[\r\n\0]/.test(value) ||
        (process.platform === "win32" && !/^[a-z]:[\\/]/i.test(value))) {
        throw new Failure("invalid_path", "请使用当前宿主上的本机绝对路径。");
    }
    return path.normalize(value);
}

export function samePath(a: string, b: string): boolean {
    return path.relative(path.resolve(a), path.resolve(b)) === "";
}

export function inside(root: string, candidate: string, paths: typeof path.posix = path): boolean {
    const relative = paths.relative(root, candidate);
    return relative !== ".." && !relative.startsWith(".." + paths.sep) && !paths.isAbsolute(relative);
}

async function validate(file: string, directory: boolean): Promise<void> {
    let current = file;
    for (;;) {
        const entry = await lstat(current);
        if (entry.isSymbolicLink() || (current === file && (directory ? !entry.isDirectory() : !entry.isFile()))) {
            throw new Failure("unsafe_install", "安装路径包含链接或类型不符，请检查受管安装。");
        }
        const parent = path.dirname(current);
        if (parent === current) break;
        current = parent;
    }
    if (!samePath(await realpath(file), file)) throw new Failure("unsafe_install", "安装路径发生了重定向。");
}

async function metadata(file: string): Promise<Buffer> {
    await validate(file, false);
    if ((await lstat(file)).size > 262144) throw new Failure("unsafe_install", "安装记录过大，请检查安装。");
    return readFile(file);
}

export function defaultRoot(): string {
    return process.platform === "win32" ? path.join(process.env.LOCALAPPDATA ?? path.join(homedir(),"AppData","Local"),installName) :
        path.join(homedir(),".local","share",installName);
}

export async function discover(host: Host, selected: string, stateHome: string): Promise<Installation> {
    const root = absolute(selected || defaultRoot());
    const windows = process.platform === "win32";
    try {
        const marker = doc(JSON.parse((await metadata(path.join(root, ".remote-mng-install.json"))).toString("utf8")));
        if (marker.managed_by !== "remote-mng.distribution" || marker.format !== 1 || !matchesRelease(marker)) {
            throw new Failure("invalid_install", "未能识别受管安装记录，请核对安装根目录。");
        }
        const home = absolute(stateHome || required(marker.home, "状态目录"));
        const pointer = (await metadata(path.join(root, "current-version"))).toString("utf8").trim();
        if (!/^\d+\.\d+\.\d+(?:[-+][A-Za-z\d.-]+)?$/.test(pointer)) {
            throw new Failure("invalid_install", "版本指针无效，请检查当前安装。");
        }
        const name = windows ? "rmg.ps1" : "rmg";
        const launcher = path.join(root,"bin",name);
        const record = doc(JSON.parse((await metadata(path.join(root,".remote-mng-launchers.json"))).toString("utf8")));
        const digest = hash(await metadata(launcher));
        if (record[name] !== digest) throw new Failure("unsafe_install","启动器与安装记录不符，已阻止运行。");
        await validate(path.join(root,"versions",pointer,windows ? "rmg.exe" : "rmg"),false);
        await validate(home,true);
        const executable = windows ? path.join(absolute(process.env.SystemRoot || "C:\\Windows"),
            "System32","WindowsPowerShell","v1.0","powershell.exe") : "/bin/sh";
        const prefix = windows ? ["-NoLogo","-NoProfile","-NonInteractive","-File",launcher] : [launcher];
        return {host, root, home, version:pointer, executable, prefix,
            identity:hash(JSON.stringify([host,root,home,pointer,digest]))};
    } catch (error) {
        if (error instanceof Failure) throw error;
        throw new Failure("install_missing", "请核对 " + host.title + " 的安装目录、状态目录和读取权限。");
    }
}

// powershell.exe -File rejects a bare '-' before the verified launcher sees it.
// argparse's joined option syntax retains stdin semantics without a shell command.
export function launcherArgs(args: string[]): string[] {
    const stdin = new Set(["--file","--input","--script","--params-file","--settings","--request-id","--owner"]);
    const result: string[] = [];
    for (let i=0;i<args.length;i++) {
        const item = args[i]!;
        if (item === "--") return [...result, ...args.slice(i)];
        if (stdin.has(item) && args[i+1] === "-") {
            result.push(item + "=-");
            i++;
        } else result.push(item);
    }
    return result;
}

export interface CallOptions { timeout?: number; input?: string; limit?: number; start?: boolean; }
const readOnlyOnOld = new Set(["schema","runtime-info","doctor","server status"]);
export class Runtime {
    private readonly children = new Set<ChildProcessWithoutNullStreams>();
    private readonly reading = new Map<string, Promise<unknown>>();
    private live = true;
    private checked = false;
    private cliSupportsNoStart = false;
    private concurrent = 0;
    private readonly waiters: Array<() => void> = [];
    online = false;
    editor = false;
    extensionRevision = "";
    pid = 0;

    constructor(readonly install: Installation) {}

    dispose(): void {
        this.live = false;
        for (const process of this.children) {
            process.stdin.end();
            // Closing the pipe is not a cancellation or return of an input lease.
            const expire = setTimeout(() => { if (process.exitCode === null) process.kill(); }, 1500);
            expire.unref();
            process.once("close", () => clearTimeout(expire));
        }
        for (const resume of this.waiters.splice(0)) resume();
    }

    assertLive(): void {
        if (!this.live) throw new Failure("context_changed", "运行环境已更换，请从当前视图重新选择。");
    }

    get paths(): typeof path.posix { return this.install.bridge ? path.posix : path; }

    async managerPath(value: string, use: PathUse): Promise<string> {
        this.assertLive();
        const mapped = this.install.bridge ? await mapWsl(this.install.bridge,value,use) : value;
        this.assertLive();
        return mapped;
    }

    private async launch(args: string[], start = false): Promise<ChildProcessWithoutNullStreams> {
        const i = this.install;
        this.assertLive();
        // A bridged launch revalidates its pinned installation inside the same wsl.exe process.
        if (i.bridge) await requireRunning(i.bridge);
        if (!i.bridge && !i.test && (await discover(i.host, i.root, i.home)).identity !== i.identity) {
            throw new Failure("install_changed", "安装或启动器已变化。请重新选择环境。");
        }
        this.assertLive();
        if (args.some(arg => typeof arg !== "string" || arg.includes("\0"))) {
            throw new Failure("invalid_argument", "参数包含无效字符。");
        }
        const command = args.slice(0, 2).join(" ");
        if (!this.cliSupportsNoStart && !readOnlyOnOld.has(command)) {
            throw new Failure("incompatible", "当前 CLI 缺少禁止自动启动的能力，请更新此环境的配套程序。");
        }
        if (start && command !== "server start") throw new Failure("invalid_command", "启动请求无效。");
        const flags = !start && this.cliSupportsNoStart ? ["--no-autostart"] : [];
        const env = {...process.env, RMG_HOME:i.home, PYTHONUTF8:"1", PYTHONNOUSERSITE:"1"};
        for (const key of ["RMG_CLIENT_ID","RMG_CLIENT_NAME","CLAUDE_CODE_SESSION_ID","CODEX_THREAD_ID",
            "PYTHONPATH","PYTHONHOME","NODE_OPTIONS","ELECTRON_RUN_AS_NODE"]) delete (env as NodeJS.ProcessEnv)[key];
        const child = spawn(i.executable, [...i.prefix,"--home",i.home,"--json",...flags,...launcherArgs(args)], {
            cwd:i.bridge ? wslSystem().cwd : i.root, shell:false, windowsHide:true, env:i.bridge ? wslEnv() : env, stdio:["pipe","pipe","pipe"]
        });
        this.children.add(child);
        child.once("close", () => this.children.delete(child));
        child.stdin.on("error", () => { /* The close event decides recovery. */ });
        child.stderr.resume();
        return child;
    }

    async pipe(session: string, window: string): Promise<ChildProcessWithoutNullStreams> {
        if (!this.editor || !this.online) throw new Failure("incompatible", "此管理器当前仅支持观察。");
        return this.launch(["editor","--session",session,"--window",window,"--environment",this.install.host.kind]);
    }

    private async execute(args: string[], opts: CallOptions): Promise<unknown> {
        if (this.concurrent >= 4) await new Promise<void>(resolve => this.waiters.push(resolve));
        this.concurrent++;
        let launched = false;
        try {
            const child = await this.launch(args,opts.start);
            // spawn may return a child without a PID, then emit a launch error.
            launched = child.pid !== undefined;
            return await new Promise<unknown>((resolve,reject) => {
                const parts: Buffer[] = [];
                let size = 0;
                const stop = (code: string, message: string) => {
                    clearTimeout(timeout);
                    reject(new Failure(code,message));
                    child.kill();
                };
                const timeout = setTimeout(() => stop("timeout","未在规定时间内收到回执。请按原编号查询，不会自动重试。"),
                    opts.timeout ?? 25_000);
                child.stdout.on("data", (data: Buffer) => {
                    size += data.length;
                    if (size > (opts.limit ?? 8*1024*1024)) stop("output_limit","回执超过大小限制。请按原编号分段查看。");
                    else parts.push(data);
                });
                child.once("error", () => stop("start_failed","无法启动受管入口。请核对路径、权限和系统策略。"));
                child.once("close", code => {
                    clearTimeout(timeout);
                    try {
                        this.assertLive();
                        if (this.install.bridge && !size && code !== 0) throw wslError(code,this.install.bridge.choice.distribution);
                        resolve(wire(Buffer.concat(parts).toString("utf8"),code));
                    } catch (error) { reject(error); }
                });
                child.stdin.end(opts.input ?? "");
            });
        } catch (error) {
            // After a successful launch even a context change can hide a completed write.
            const protectedStart = (args[0] === "extension" && args[1] === "run") ||
                (args[0] === "agent" && args[1] === "run" && args[2] === "start");
            if (!launched && protectedStart && error instanceof Failure) {
                throw new Failure(error.code,error.message,{...error.details,business_input:"not_sent"});
            }
            throw error;
        } finally {
            this.concurrent--;
            this.waiters.shift()?.();
        }
    }

    /** Deduplicate concurrent reads only. A write is never implicitly retried. */
    async read(args: string[], opts: CallOptions = {}): Promise<unknown> {
        const key = JSON.stringify([args,opts.input === undefined ? null : hash(opts.input)]);
        const running = this.reading.get(key);
        if (running) return running;
        const work = this.execute(args,opts).finally(() => this.reading.delete(key));
        this.reading.set(key,work);
        return work;
    }

    async get(args: string[], opts: CallOptions = {}): Promise<Doc> {
        const data = await this.read(args,opts);
        if (!isDoc(data)) throw new Failure("invalid_response","管理器没有返回预期的对象。");
        if (args[0] === "server" && args[1] === "status" && matchesRelease(data)) {
            this.extensionRevision = str(data.extension_revision);
        }
        return data;
    }

    async submit(args: string[], opts: CallOptions = {}): Promise<Doc> {
        this.assertLive();
        if (!this.online || !this.editor) throw new Failure("incompatible","配套管理器尚未就绪，已阻止写入。");
        const data = await this.execute(args,opts);
        if (!isDoc(data)) throw new Failure("invalid_response","回执格式不同，请先查原记录。");
        return data;
    }

    async inspect(start = false): Promise<Doc> {
        this.assertLive();
        if (!this.checked) {
            const schema = await this.get(["schema"]);
            const cli = doc(schema.cli);
            this.cliSupportsNoStart = Array.isArray(cli.arguments) &&
                cli.arguments.some(arg => doc(arg).name === "no_autostart");
            if (schema.schema_version !== 1 || !matchesRelease(schema) || (!this.install.test && schema.tool_version !== this.install.version)) {
                throw new Failure("incompatible","CLI 版本与所选安装不符，请检查当前环境。");
            }
            this.checked = true;
        }
        this.online = this.editor = false;
        if (start) await this.get(["server","start"], {start:true,timeout:45000});
        const status = await this.get(["server","status"]);
        if (!status.running) throw new Failure("daemon_not_running","管理器未启动。");
        const home = required(status.home,"管理器状态目录");
        if ((this.install.bridge ? home !== this.install.home : !samePath(home,this.install.home)) || status.protocol_version !== 2 || !matchesRelease(status) ||
            (!this.install.test && str(status.version) !== this.install.version)) {
            throw new Failure("wrong_manager","正在运行的管理器与所选环境不一致，原会话已保留。");
        }
        this.online = true;
        const editor = doc(status.editor);
        this.editor = this.cliSupportsNoStart && editor.protocol === 1 && editor.pairing === true &&
            editor.pinned_transfer === true && editor.batch_preview === true && editor.file_inspect === true && editor.pinned_jobs === true &&
            editor.workflow_changes === true && editor.target_identity === true && editor.reviewed_bindings === true;
        this.pid = Number(status.pid);
        return status;
    }
}
