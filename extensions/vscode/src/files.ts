import * as path from "node:path";
import {lstat} from "node:fs/promises";
import * as vscode from "vscode";
import {bytes, doc, Doc, Failure, identifier, label, required, rows, str, time} from "./model";
import {binding, Scope} from "./scope";
import {act, Action, ask, choice, confirm, evidence, pick, Row} from "./ui";
import {fileHash} from "./verification";
import {settle} from "./reports";

function remotePath(value: string): string | undefined {
    if (!value.startsWith("/") || /[\0-\x1f\x7f]/.test(value) || value.split("/").some(p => p === ".." || p === ".")) {
        return "请填写以 / 开头的完整路径，不能含相对目录或控制字符。";
    }
    return undefined;
}

async function endpoint(s: Scope, target: Doc): Promise<string> {
    const name = required(target.name,"设备");
    const file = await s.runtime.get(["file","endpoint",name]);
    if (file.available !== true) throw new Failure("no_file_endpoint",name + " 没有可用的 SSH 文件通道。请先配置文件账号与地址。");
    const checked = await s.target(name);
    if (!checked || checked.target_generation !== target.target_generation ||
        checked.target_config_fingerprint !== target.target_config_fingerprint) {
        throw new Failure("target_binding_changed","文件通道已变化，请刷新。");
    }
    return name + " · " + [file.username,file.host].filter(Boolean).join("@") + ":" + str(file.port,"22");
}

export async function browse(s: Scope, data: Doc): Promise<void> {
    const target = await s.checked(data);
    if (!target) return;
    const name = required(target.name,"设备");
    const login = await endpoint(s,target);
    let directory = str(data.directory,"/");
    for (;;) {
        const prompt = async () => ask("远端目录",login,directory,remotePath);
        let listing: Doc;
        try { listing = await s.runtime.get(["file","list",name,directory,...binding(target)],{timeout:45000}); }
        catch (e) {
            if (!(e instanceof Failure) || !["not_found","permission_denied","unsafe_path"].includes(e.code)) throw e;
            const path = await ask("当前目录不可读，请指定文件账号可访问的目录",login,directory,remotePath);
            if (!path || path === directory) return;
            directory = path;
            continue;
        }
        const entries = rows(listing.entries);
        const controls: Doc[] = [{title:"转到目录…",command:"jump"},{title:"上传至当前目录…",command:"upload"}];
        if (directory !== "/") controls.unshift({title:"上一级",kind:"directory",path:listing.parent});
        const item = await pick(login + "  /  " + directory,[...controls,...entries].map(row =>
            choice(str(row.title) || str(row.name),row,row.kind === "directory" ? "目录" :
                row.kind === "file" ? bytes(row.size) : row.kind ? "不可选 · " + row.kind : undefined,
            row.modified ? time(row.modified) : undefined)),listing.truncated ? "仅显示前 500 项，可直接指定路径。" : "搜索文件和目录");
        if (!item) return;
        if (item.command === "jump") { directory = await prompt() ?? directory; continue; }
        if (item.kind === "directory") { directory = required(item.path,"目录"); continue; }
        const action = item.command === "upload" ? "upload" : item.kind === "file" ?
            await pick(str(item.name),[choice("下载到 " + s.runtime.install.host.title,"download"),
                choice("传至另一台设备","transfer"),choice("核对 SHA-256","digest")]) : undefined;
        if (action === "digest") {
            const checked = await inspect(s,target,required(item.path,"文件路径"));
            await vscode.window.showInformationMessage(str(checked.sha256,"文件已不存在"),{modal:true,detail:str(item.path)});
        } else if (action) {
            return s.nav.open(action,{name,directory,remote:item.path,reviewed:target});
        }
        if (item.kind !== "file") await vscode.window.showInformationMessage("请选择普通文件。不会跟随链接或读取设备文件。");
    }
}

async function inspect(s: Scope, target: Doc, file: string): Promise<Doc> {
    const check = await s.runtime.get(["file","list",required(target.name,"设备"),file,"--inspect-file",...binding(target)],
        {timeout:120000});
    if (typeof check.exists !== "boolean" || check.target_generation !== target.target_generation ||
        check.target_config_fingerprint !== target.target_config_fingerprint ||
        (check.exists && !/^[0-9a-f]{64}$/.test(str(check.sha256)))) {
        throw new Failure("invalid_response","文件身份或摘要无法核实，请重新检查设备。");
    }
    return check;
}

async function local(file: string): Promise<Doc> {
    try {
        const stat = await lstat(file);
        if (!stat.isFile() || stat.isSymbolicLink()) throw new Failure("unsafe_path","请选择普通文件。");
        return {exists:true,bytes:stat.size,sha256:await fileHash(file)};
    } catch (error) {
        if ((error as NodeJS.ErrnoException).code === "ENOENT") return {exists:false};
        throw error;
    }
}

export async function sendFile(s: Scope, direction: "upload"|"download", data: Doc, uri?: vscode.Uri): Promise<void> {
    const upload = direction === "upload";
    const target = await s.checked(data);
    if (!target) return;
    const name = required(target.name,"设备");
    const login = await endpoint(s,target);
    let client = "", remote = str(data.remote);
    if (upload) {
        client = await s.chooseFile("选择要上传的文件",uri) ?? "";
        if (!client) return;
    }
    remote ||= await ask(upload ? "远端写入路径（含文件名）" : "要下载的远端文件",login,
        path.posix.join(str(data.directory,"/"),upload ? path.basename(client) : ""),v =>
            remotePath(v) || (v.endsWith("/") ? "请填写完整文件名。" : undefined)) ?? "";
    if (!remote) return;
    if (!upload) {
        const basename = path.posix.basename(remote).replace(/[\\:*?"<>|]/g,"_");
        const chosen = await vscode.window.showSaveDialog({title:"下载到 " + s.runtime.install.host.title,
            defaultUri:s.root && vscode.Uri.joinPath(s.root.uri,basename)});
        if (!chosen) return;
        client = s.file(chosen);
    }
    const [here,there] = await vscode.window.withProgress({location:vscode.ProgressLocation.Notification,
        title:"核对源文件与目标文件 · " + name},() => Promise.all([local(client),inspect(s,target,remote)]));
    const source = upload ? here : there, destination = upload ? there : here;
    if (!source.exists) throw new Failure("not_found","源文件不存在。");
    const from = (upload ? s.runtime.install.host.title : login) + "\n" + (upload ? client : remote);
    const to = (upload ? login : s.runtime.install.host.title) + "\n" + (upload ? remote : client);
    const digest = required(source.sha256,"源文件摘要");
    if (destination.exists && destination.sha256 === digest) {
        await vscode.window.showInformationMessage("目标文件已存在，SHA-256 完全相同。未传输。",{modal:true,detail:to + "\n" + digest});
        return;
    }
    const replace = !!destination.exists;
    const action = replace ? (upload ? "覆盖远端文件" : "覆盖本地文件") : upload ? "上传文件" : "下载文件";
    if (!await confirm(action + "？",from + "\n↓\n" + to + "\n\n" + bytes(source.bytes) + " · SHA-256\n" + digest +
        (replace ? "\n\n原文件 " + bytes(destination.bytes) + "\n" + destination.sha256 + "\n原内容将被替换，无法自动恢复。" :
            "\n同名文件出现时会停止。") + "\n只传文件，不部署。",action)) return;
    const args = ["file",direction,name,...(upload ? [client,remote] : [remote,client]),...binding(target),"--source-sha256",digest];
    if (replace) args.push("--overwrite","--destination-sha256",required(destination.sha256,"旧文件摘要"));
    const result = await s.write("transfer",action + " · " + name,args,name);
    await s.nav.open("operation",result);
}

export async function relay(s: Scope, data: Doc): Promise<void> {
    const from = await s.checked(data,"选择源设备");
    if (!from) return;
    const first = await endpoint(s,from);
    const remote = str(data.remote) || await ask("源设备上的文件",first,"/",v =>
        remotePath(v) || (v.endsWith("/") ? "请填写完整文件名。" : undefined));
    if (!remote) return;
    const to = await s.target(undefined,"选择接收设备");
    if (!to) return;
    if (from.name === to.name) throw new Failure("same_target","请选择不同的接收设备。");
    const second = await endpoint(s,to);
    const basename = path.posix.basename(remote);
    const folder = await ask("接收目录",second + " · 保留源文件名 " + basename,"/",remotePath);
    if (!folder) return;
    const dest = path.posix.join(folder,basename);
    if (from.revision !== to.revision) throw new Failure("config_conflict","设备配置已变化。");
    if (!await confirm("通过 " + s.runtime.install.host.title + " 中转文件？",
        first + "\n" + remote + "\n↓\n" + second + "\n" + dest +
        "\n管理器将暂存传输时读取的文件并核对摘要。同名冲突需要单独决定。","开始设备中转")) return;
    const result = await s.write("relay",str(from.name) + " → " + str(to.name),[
        "file","relay",str(from.name),remote,str(to.name),dest,"--revision",required(to.revision,"修订"),
        "--source-generation",required(from.target_generation,"源设备代次"),
        "--source-fingerprint",required(from.target_config_fingerprint,"源设备配置指纹"),
        "--target-generation",required(to.target_generation,"目标设备代次"),
        "--target-fingerprint",required(to.target_config_fingerprint,"目标设备配置指纹")],str(to.name));
    fileReport(s,result);
}

export function fileReport(s: Scope, ref: Doc): void {
    const id = identifier(ref.operation_id ?? ref.id);
    s.pages.show("file:" + id,"传输 · " + id.slice(0,7),async () => {
        const f = await s.runtime.get(["file","status",id]);
        if (f.operation_id !== id) throw new Failure("wrong_receipt","文件记录不符。");
        await settle(s,f);
        const result = doc(f.result), conflict = doc(f.conflict);
        const actions: Action[] = [];
        if (f.state === "waiting" && conflict.id) {
            for (const decision of ["keep","overwrite"]) {
                const title = decision === "overwrite" ? "覆盖目标文件" : "保留两份";
                actions.push(act(title,async () => {
                    if (await confirm(title + "？",str(f.target) + "\n" + str(f.remote_path) + "\n原摘要 " +
                        str(conflict.destination_sha256) + (decision === "overwrite" ?
                            "\n原文件被替换后不能自动恢复。" : "\n将使用新的文件名。"),title))
                        await s.runtime.submit(["file","resolve",id,decision,"--conflict-id",identifier(conflict.id)]);
                },decision === "overwrite" ? "danger" : "primary"));
            }
        }
        if (f.direction === "relay" && (["running","waiting"].includes(str(f.state)) || f.retryable)) actions.push(act("取消传输",async () => {
            if (await confirm("取消此传输？",id + "\n已经完成的写入不会撤回。","取消传输"))
                await s.runtime.submit(["file","cancel",id]);
        },"danger"));
        if (doc(f.retryable).attempt && f.state === "failed") actions.push(act("重新传输",async () => {
            if (await confirm("按原尝试编号重试？",id + "\n请先核对两端文件和上次错误。","重试此次传输"))
                await s.runtime.submit(["file","retry",id,"--attempt",str(doc(f.retryable).attempt)]);
        }));
        if (f.can_download) actions.push(act("保存暂存副本",async () => {
            const uri = await vscode.window.showSaveDialog({title:"保存到 " + s.runtime.install.host.title});
            if (!uri) return;
            const file = s.file(uri);
            if (await confirm("保存已校验的暂存文件？",str(f.remote_path) + "\n" + file,"保存文件"))
                await s.runtime.submit(["file","save",id,file]);
        }));
        actions.push(act("查询原回执",() => s.pages.refresh()));
        return {title:label(f.direction) + " · " + str(f.target),status:label(f.state),kicker:s.title,
            summary:str(doc(f.error).message) || "仅记录文件传输。部署和业务验证须单独核对。",
            facts:[["操作编号",id],["源设备",f.source_target],["源文件",f.source_remote_path],
                ["接收文件",f.remote_path],["传输量",bytes(result.bytes ?? doc(f.progress).bytes)],
                ["SHA-256",result.sha256],["校验方式",result.verification ?? "待核实"]],
            actions,sections:[evidence(f)],autoRefresh:f.state === "running" ? 1800 : undefined};
    });
}

export function fileHistory(s: Scope): void {
    s.pages.show("files","文件传输",async () => {
        const [cached,direct] = await Promise.all([s.runtime.get(["file","history","--limit","40"]),
            s.runtime.get(["activity","list","--kind","transfer","--limit","40"])]);
        const seen = new Set<string>();
        const list: Row[] = [];
        for (const f of [...rows(cached.transfers),...rows(direct.items)]) {
            const id = str(f.operation_id ?? f.id);
            if (!id || seen.has(id)) continue;
            seen.add(id);
            list.push({title:label(f.direction) + " · " + str(f.target),sub:str(f.remote_path ?? f.label),
                status:label(f.state),meta:time(f.created_at),actions:[act("查看传输",() => f.operation_id ?
                    fileReport(s,f) : s.nav.open("operation",f))]});
        }
        return {title:"文件传输",kicker:s.title,actions:[act("上传文件",() => s.nav.open("upload"),"primary"),
            act("下载文件",() => s.nav.open("download")),act("设备间传送",() => relay(s,{})),
            act("浏览目录",() => browse(s,{}))],
            sections:[{title:"近期传输",note:list.length ? "" : "此环境暂无传输记录。",rows:list}]};
    });
}
