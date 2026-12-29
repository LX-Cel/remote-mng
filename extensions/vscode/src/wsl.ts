import {installName, matchesRelease} from "./release";
import {execFile} from "node:child_process";
import {createHash} from "node:crypto";
import {lstat, realpath} from "node:fs/promises";
import {posix, win32} from "node:path";
import {doc, Failure, required} from "./model";
import type {Host, Installation} from "./runtime";

/** A Windows extension host retains ownership of the workspace and its file pickers. */
export interface WslChoice { distribution: string; user?: string; installRoot?: string; stateHome?: string; }
export interface Bridge { choice: WslChoice; accountId: string; }
export type PathUse = "directory" | "input" | "output";

const distributionName = /^[\p{L}\p{N}_][\p{L}\p{N}._() -]{0,127}$/u;
const accountName = /^[a-zA-Z_][a-zA-Z0-9_.-]{0,63}\$?$/;
const unsafe = /[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]/;
const digest = (value: string): string => createHash("sha256").update(value).digest("hex");

export function linuxPath(value: string): string {
    if (typeof value !== "string" || !value.startsWith("/") || unsafe.test(value) ||
        value.includes("\\") || value.split("/").includes("..")) {
        throw new Failure("invalid_path","请填写 WSL 内的绝对路径，例如 /home/用户名/.remote-mng。");
    }
    return posix.resolve(value);
}

export function wslChoice(value: unknown): WslChoice {
    const {distribution,user,installRoot,stateHome} = doc(value);
    if (typeof distribution !== "string" || !distributionName.test(distribution) || distribution.trim() !== distribution ||
        (user !== undefined && (typeof user !== "string" || !accountName.test(user))) ||
        (installRoot !== undefined && typeof installRoot !== "string") ||
        (stateHome !== undefined && typeof stateHome !== "string")) {
        throw new Failure("wsl_choice","请重新选择 WSL 发行版与 Linux 账户。");
    }
    return {distribution,user,installRoot:installRoot && linuxPath(installRoot),stateHome:stateHome && linuxPath(stateHome)};
}

export function windowsPath(value: string): string {
    if (!/^[a-z]:[\\/]/i.test(value) || unsafe.test(value) || /[:<>|"?*]/.test(value.slice(2)) ||
        value.split(/[\\/]/).some(part => /[. ]$/.test(part))) {
        throw new Failure("wsl_path","请选择 WSL 可访问的 Windows 本地盘符路径。网络共享和 UNC 路径请在对应工作区打开。");
    }
    return win32.normalize(value);
}

export function wslSystem(): {executable:string; cwd:string} {
    const cwd = windowsPath(process.env.SystemRoot || "C:\\Windows");
    if (process.platform !== "win32") throw new Failure("unsupported_host","请在 Windows 本地窗口选择 WSL。");
    return {cwd,executable:win32.join(cwd,"System32","wsl.exe")};
}

export function wslEnv(): NodeJS.ProcessEnv {
    // No user-selected forwarding into the Linux process, including other manager/agent identities.
    return Object.fromEntries(Object.entries(process.env).filter(([key]) =>
        !/^(WSLENV$|WSL_DISTRO_NAME$|RMG_|CLAUDE_|CODEX_|PYTHON|NODE_OPTIONS$|ELECTRON_)/i.test(key)));
}

export function wslError(code: unknown, distribution = ""): Failure {
    switch (code) {
        case 81: return new Failure("wsl_identity","WSL 发行版或账户发生变化，请重新选择管理器。");
        case 82: return new Failure("install_missing","未找到 WSL "+distribution+" 的受管安装。请核对 Linux 账户和安装目录。");
        case 83: return new Failure("unsafe_install","WSL 安装记录、启动器或状态路径已变化。请重新核对环境。");
        case 84: return new Failure("wsl_path","WSL 无法核对这个 Windows 路径。请检查磁盘挂载、链接和读写权限。");
        default: return new Failure("wsl_unavailable","无法访问 WSL "+distribution+"，请核对发行版、账户和 wsl.exe。原请求请按编号查询。");
    }
}

function inspect(args: string[], distribution?: string): Promise<Buffer> {
    const {executable,cwd} = wslSystem();
    return new Promise((resolve,reject) => {
        execFile(executable,args,{cwd,shell:false,windowsHide:true,encoding:"buffer",env:wslEnv(),
            timeout:20000,maxBuffer:1024*1024},(error,output) =>
            error ? reject(wslError(error.code,distribution)) : resolve(output)).stdin?.end();
    });
}

export function distributions(output: Buffer): string[] {
    const value = output.toString(output.includes(0) ? "utf16le" : "utf8").replace(/^\uFEFF/,"");
    return [...new Set(value.split(/\r?\n/).filter(line=>distributionName.test(line) && line.trim() === line))];
}

export async function listWsl(running = false): Promise<string[]> {
    return distributions(await inspect(["--list",...(running ? ["--running"] : []),"--quiet"]));
}

// Share concurrent queries, never reuse an earlier answer after a shutdown.
let running: Promise<string[]> | undefined;
export async function requireRunning(bridge: Bridge): Promise<void> {
    const list = running ??= listWsl(true).finally(()=>{ running = undefined; });
    if (!(await list).includes(bridge.choice.distribution)) throw new Failure("wsl_stopped",
        bridge.choice.distribution+" 已停止。请在管理器选择器重新连接，已提交的请求请按原编号查询。",{business_input:"not_sent"});
}

// This is constant shell source. Paths, install pins and CLI arguments are always positional parameters.
// The exec branch keeps stdin/stdout untouched for both JSON and the long-lived editor protocol.
const script = String.raw`
set -efu
original_path=$PATH
export PATH=/usr/bin:/bin
unset CDPATH ENV BASH_ENV PYTHONHOME PYTHONPATH RMG_CLIENT_ID RMG_CLIENT_NAME CLAUDE_CODE_SESSION_ID CODEX_THREAD_ID
umask 077
mode=$1
[ "$WSL_DISTRO_NAME" = "$2" ] || exit 81
account=$(id -un) || exit 81
identity=$(id -u):$(sha256sum </etc/machine-id 2>/dev/null || printf 'local')
shift 2
if [ "$mode" != probe ]; then
    [ "$identity" = "$1" ] && [ "$account" = "$2" ] || exit 81
    shift 2
fi
ordinary() {
    [ -f "$1" ] && [ ! -L "$1" ] && [ "$(realpath -e -- "$1")" = "$1" ]
}
directory() {
    [ -d "$1" ] && [ "$(realpath -e -- "$1")" = "$1" ]
}
if [ "$mode" = map ]; then
    mapped=$(wslpath -a -u "$1") || exit 84
    case "$2" in
        directory) directory "$mapped" || exit 84 ;;
        input) ordinary "$mapped" && [ -r "$mapped" ] || exit 84 ;;
        output)
            parent=$(dirname -- "$mapped")
            directory "$parent" && [ -w "$parent" ] && [ ! -L "$mapped" ] || exit 84
            if [ -e "$mapped" ]; then ordinary "$mapped" || exit 84; fi ;;
        *) exit 84 ;;
    esac
    reverse=$(wslpath -w "$mapped") || exit 84
    printf '%s\0' "$mapped" "$reverse"
    exit 0
fi
root=$1
if [ -z "$root" ]; then root="$HOME/.local/share/${installName}"; fi
shift
[ -d "$root" ] || exit 82
directory "$root" || exit 83
cd "$root" || exit 83
marker="$root/.remote-mng-install.json"
pointer="$root/current-version"
record="$root/.remote-mng-launchers.json"
launcher="$root/bin/rmg"
for file in "$marker" "$pointer" "$record" "$launcher"; do
    ordinary "$file" && [ "$(stat -c %s -- "$file")" -le 262144 ] || exit 83
done
checksum() {
    set -- $(sha256sum <"$1")
    printf '%s' "$1"
}
version=$(cat "$pointer")
case "$version" in ''|*[!0-9a-zA-Z.+-]*) exit 83 ;; esac
binary="$root/versions/$version/rmg"
ordinary "$binary" && [ -x "$binary" ] || exit 83
if [ "$mode" = probe ]; then
    printf '%s\0' "$account" "$identity" "$root" "$version" "$(checksum "$launcher")"
    cat "$marker"
    printf '\0'
    cat "$record"
    printf '\0'
    exit 0
fi
directory "$1" && [ "$version" = "$2" ] && [ "$(checksum "$launcher")" = "$3" ] &&
    [ "$(checksum "$marker")" = "$4" ] && [ "$(checksum "$record")" = "$5" ] || exit 83
if [ "$mode" = check ]; then exit 0; fi
[ "$mode" = run ] || exit 83
export PATH="/usr/bin:/bin:$original_path" RMG_HOME="$1" PYTHONNOUSERSITE=1 PYTHONUTF8=1
shift 5
exec /bin/sh "$launcher" "$@"
`;

function command(choice: WslChoice, mode: string, args: string[]): string[] {
    return ["--distribution",choice.distribution,...(choice.user ? ["--user",choice.user] : []),
        "--cd","/","--exec","/bin/sh","-c",script,"remote-mng",mode,choice.distribution,...args];
}

function fields(output: Buffer, count: number): string[] {
    const parts = output.toString("utf8").split("\0");
    if (parts.pop() !== "" || parts.length !== count || parts.some(s=>!s || s.includes("\uFFFD"))) {
        throw new Failure("wsl_response","WSL 返回的信息不完整，请检查发行版及其系统工具。");
    }
    return parts;
}

export async function discoverWsl(local: Host, request: WslChoice): Promise<Installation> {
    if (local.kind !== "windows") throw new Failure("unsupported_host","请在 Windows 本地窗口选择 WSL。");
    const choice = wslChoice(request);
    const output = await inspect(command(choice,"probe",[choice.installRoot ?? ""]),choice.distribution);
    const [user,accountId,base,version,sha,marker,record] = fields(output,7) as [string,string,string,string,string,string,string];
    if (!accountName.test(user) || (choice.user && user !== choice.user) ||
        !/^\d+:(?:[a-f0-9]{64}  -|local)$/.test(accountId)) throw wslError(81);
    const root = linuxPath(base);
    if ((choice.installRoot && root !== choice.installRoot) || !/^\d+\.\d+\.\d+(?:[-+][A-Za-z\d.-]+)?$/.test(version) ||
        !/^[a-f0-9]{64}$/.test(sha)) throw wslError(83);
    let info;
    try {
        info = doc(JSON.parse(marker));
        if (info.managed_by !== "remote-mng.distribution" || info.format !== 1 || !matchesRelease(info) || doc(JSON.parse(record)).rmg !== sha)
            throw wslError(83);
    } catch { throw wslError(83); }
    const home = linuxPath(choice.stateHome || required(info.home,"WSL 状态目录"));
    const pinned = {...choice,user};
    const pins = [accountId,user,root,home,version,sha,digest(marker),digest(record)];
    await inspect(command(pinned,"check",pins),choice.distribution);
    const host: Host = {kind:"wsl",title:"Windows → WSL · "+choice.distribution,account:user,
        authority:digest(JSON.stringify([local,choice.distribution,accountId]))};
    return {host,root,home,version,executable:wslSystem().executable,prefix:command(pinned,"run",pins),
        bridge:{choice:pinned,accountId},identity:digest(JSON.stringify([host,root,home,version,sha]))};
}

export async function mapWsl(bridge: Bridge, value: string, use: PathUse): Promise<string> {
    const file = windowsPath(value);
    const {choice,accountId} = bridge;
    const check = use === "output" ? win32.dirname(file) : file;
    try {
        const entry = await lstat(check);
        if (entry.isSymbolicLink() || (use === "input" ? !entry.isFile() : !entry.isDirectory()) ||
            win32.relative(check,await realpath(check))) throw wslError(84);
    } catch { throw wslError(84); }
    await requireRunning(bridge);
    const reply = await inspect(command(choice,"map",[accountId,choice.user!,file,use]),choice.distribution);
    const [mapped,reverse] = fields(reply,2) as [string,string];
    if (win32.relative(file,windowsPath(reverse)) || mapped !== linuxPath(mapped)) throw wslError(84);
    return mapped;
}
