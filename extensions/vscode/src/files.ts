import * as path from "node:path";
import {randomUUID} from "node:crypto";
import {lstat} from "node:fs/promises";
import * as vscode from "vscode";
import {bytes, doc, Doc, Failure, identifier, label, required, rows, str, strs, time} from "./model";
import {binding, Scope} from "./scope";
import {act, Action, ask, choice, confirm, evidence, FileReview, pick, Row} from "./ui";
import {fileHash} from "./verification";
import {deviceBar} from "./navigation";
import {editTarget} from "./devices";
import {settle} from "./reports";
import {recoverLogin} from "./identity";

function remotePath(value: string): string | undefined {
    if (!value.startsWith("/") || /[\0-\x1f\x7f]/.test(value) || value.split("/").some(p => p === ".." || p === ".")) {
        return "请填写以 / 开头的完整路径，不能含相对目录或控制字符。";
    }
    return undefined;
}

const keyLabels: Record<string,string> = {login:"终端与文件通道",transfer:"文件账号",jump:"跳板机","transfer.jump":"文件跳板机"};

function fileKeyIssue(t:Doc,error:Failure,dir?:string|null) {
    const diagnostic=doc(error.details.diagnostic);
    if(error.code!=="credential_missing" || !strs(diagnostic.recovery_actions).includes("inspect_client_keys_path"))return;
    const route=str(diagnostic.route,str(error.details.route,"target"));
    const slot=["jump","transfer.jump"].includes(route)?"jump":(["target","transfer"].includes(route)?"target":"");
    const source=str(doc(t.file_key_endpoints)[slot]), index=error.details.client_key_index;
    if(!Object.hasOwn(keyLabels,source) || typeof index!=="number" || !Number.isSafeInteger(index))return;
    const path=source==="login"?[]:source.split(".");
    const keys=strs(path.reduce((cfg,field)=>doc(cfg[field]),doc(t.config)).client_keys);
    if(!keys[index])return;
    return {title:keyLabels[source],keys,index,path,dir,revision:t.revision};
}

async function fixKeyPath(s:Scope,t:Doc,issue:NonNullable<ReturnType<typeof fileKeyIssue>>,active:()=>boolean):Promise<Doc|undefined> {
    const {keys,index,path,revision}=issue, name=required(t.name,"设备");
    if(t.revision!==revision)throw new Failure("config_conflict","设备设置已变化，请重新打开文件通道。");
    const validate=(value:string)=>/PRIVATE KEY/i.test(value)?"只填写文件路径，勿粘贴密钥内容。":undefined;
    const value=await ask(issue.title+" · 私钥文件路径",s.title+" · 按 Enter 保存路径并重新读取目录。",
        keys[index],validate);
    if(!value?.trim() || validate(value) || !active())return;
    if(value.trim()===keys[index])return t;
    const updated=[...keys];
    updated[index]=value.trim();
    const patch=path.reduceRight<Doc>((item,field)=>({[field]:item}),{client_keys:updated});
    const input=JSON.stringify(patch);
    const args=["target","patch","--file","-","--revision",required(revision,"配置修订"),
        "--expected-generation",required(t.target_generation,"设备代次")];
    const plan=await s.runtime.get([...args,"--",name],{input});
    if(plan.dry_run!==true || plan.revision!==revision)throw new Failure("config_conflict","设备设置已变化，请重新读取。");
    s.active();
    if(!active())return;
    const saved=await s.runtime.submit([...args,"--apply","--",name],{input});
    s.nav.refresh();
    if(saved.name!==name || saved.target_generation!==t.target_generation || !saved.target_config_fingerprint)
        throw new Failure("target_binding_changed","请核对更改后的文件通道。");
    return saved;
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

/** Listing a directory contacts the device. Never reissue it on a panel refresh, focus change or theme change. */
export async function filesHome(s: Scope, data: Doc, verified = new Set<string>()): Promise<void> {
    const target = await s.checked(data);
    if (!target) return;
    const name = required(target.name,"设备"), ref = {name,reviewed:target};
    let snapshot: {directory:string; entries:Doc[]; truncated:boolean; at:string} | undefined;
    let filter = "", start = 0;
    const size = 48;
    const key = "browser:"+name+":"+target.target_generation+":"+target.target_config_fingerprint;
    let notice = "", declined = false, checkMainKey = false, chooseDirectory = false;
    let keyIssue:ReturnType<typeof fileKeyIssue>;
    async function directory(dir?:string|null):Promise<void> {
        chooseDirectory = dir === null;
        if (dir === null) {
            keyIssue=undefined; declined=false; snapshot=undefined;
            notice="请选择要打开的目录。";
            return;
        }
        const seen = await s.checked(ref);
        if (!seen || (dir !== undefined && remotePath(dir))) throw new Failure("unsafe_path","请选择可访问的绝对目录。");
        let result: Doc;
        checkMainKey = false;
        keyIssue=undefined;
        try {
            result = await s.runtime.get(["file","list",name,...(dir ? [dir] : []),"--remember",...binding(seen)],{timeout:45000});
        } catch (error) {
            if (!(error instanceof Failure)) throw error;
            if (["host_key_untrusted","host_key_changed","host_key_mismatch","credential_missing","credential_locked",
                "vault_locked","authentication_failed","login_required"].includes(error.code)) {
                notice = "请先核对文件通道的登录信息。";
                if (!s.pages.isActive(key)) return;
                const hint = error.requestedDirectory;
                const resume = hint === undefined ? dir :
                    hint && !remotePath(hint) && (dir === undefined || dir === hint) ? hint : null;
                let next:Doc|undefined;
                try {
                    next = await recoverLogin(s,seen,error,verified,true);
                } catch (failure) {
                    if (failure !== error || !["authentication_failed","credential_missing","login_required"].includes(error.code))
                        throw failure;
                    declined = true;
                    const reason=doc(error.details.diagnostic), cfg=doc(seen.config);
                    const missing=error.code==="credential_missing" && strs(reason.recovery_actions).includes("inspect_client_keys_path");
                    keyIssue=fileKeyIssue(seen,error,resume);
                    checkMainKey=missing && !keyIssue && !["jump","transfer.jump"].includes(str(reason.route,str(error.details.route))) &&
                        !strs(doc(cfg.transfer).client_keys).length && !!strs(cfg.client_keys).length && cfg.protocol!=="telnet";
                    notice = missing ? "找不到文件通道使用的 SSH 密钥文件，请检查本机路径。" :
                        "请核对文件通道的密钥、环境变量或其他登录设置。";
                    return;
                }
                if (!next || !s.pages.isActive(key)) return;
                if (next.target_config_fingerprint === seen.target_config_fingerprint &&
                    next.target_generation === seen.target_generation) return directory(resume);
                s.pages.close(key);
                return filesHome(s,{name,reviewed:next,directory:resume},verified);
            }
            if (["not_found","permission_denied","sftp_not_found","unsafe_path"].includes(error.code)) {
                notice = "此目录无法打开。请选择可访问的目录。";
            } else if (error.code==="unsupported") {
                declined = true;
                notice = "设备未接受 SFTP 请求。可指定独立的文件通道。";
            } else if (["transport_error","timeout","connection_refused","dns_failed"].includes(error.code)) {
                notice = "暂时无法连接文件通道。";
            } else throw error;
            return;
        }
        const path = str(result.path);
        const expected = dir && (dir.replace(/\/+$/,"").replace(/\/+/g,"/") || "/");
        if (!Array.isArray(result.entries) || remotePath(path) || (expected && expected !== path) ||
            result.target_generation !== seen.target_generation || result.target_config_fingerprint !== seen.target_config_fingerprint)
            throw new Failure("target_binding_changed","无法核实目录所属的设备，请重新核对。");
        snapshot = {directory:path,entries:rows(result.entries),truncated:!!result.truncated,at:new Date().toLocaleTimeString("zh-CN",{hour12:false})};
        start = 0; filter = ""; declined = false;
        notice = result.previous_directory_unavailable ? "上次目录已不存在，当前显示根目录。" : "";
    }
    // The panel owns a single initial read. Reopening a tab reuses its closure,
    // so no hidden requests, duplicate prompts or stale discarded results.
    let initial: Promise<void> | undefined;
    s.pages.show(key,name+" · 文件",async () => {
        const [connection, latest] = await Promise.all([s.runtime.get(["file","endpoint",name]),s.checked(ref)]);
        const bar = deviceBar(s,latest || target,"文件");
        const configure = act("配置文件通道",async()=>{
            const device = await s.checked(ref);
            if (device) await editTarget(s,device,undefined,"",checkMainKey ? "key" : "files");
        },"primary");
        if (!connection.available) return {layout:"files",bar,title:"文件通道未配置",kicker:s.title,
            summary:"浏览和传送文件需要 SSH 文件通道。",actions:[configure],sections:[]};
        if (!initial) initial = directory(data.directory === null ? null : str(data.directory) || undefined);
        await initial;
        const login = [connection.username,connection.host].filter(Boolean).join("@")+":"+str(connection.port,"22");
        const current = snapshot, dir = current?.directory || "/";
        const route = (cmd:string,remote?:unknown) => () => s.nav.open(cmd,{...ref,directory:dir,remote});
        const jump = act("转到目录",async () => {
            const path = await ask("远端目录",login,dir,remotePath);
            if (path) await directory(path);
        },undefined,"folder");
        const refresh = act("重新读取目录",()=>directory(dir),undefined,"refresh");
        const upload = act("上传至此目录",()=>s.nav.open("upload",{...ref,directory:dir,listed:true}),"primary","upload");
        const content = (current?.entries ?? []).filter(f=>str(f.name).toLocaleLowerCase().includes(filter.toLocaleLowerCase()));
        const list: Row[] = [];
        if (current && dir !== "/") list.push({title:"上一级",sub:path.posix.dirname(dir),icon:"back",
            actions:[act("返回上级",()=>directory(path.posix.dirname(dir)),"quiet")]});
        for (const item of content.slice(start,start+size)) {
            const file = required(item.path,"路径");
            const folder = item.kind === "directory", ordinary = item.kind === "file";
            list.push({key:file,title:str(item.name),icon:folder ? "folder" : "file",
                meta:ordinary ? bytes(item.size) : folder ? "目录" : "仅展示 · "+str(item.kind),
                sub:item.modified ? time(item.modified) : "",actions:folder ?
                    [act("打开目录",()=>directory(file),"quiet","right")] : !ordinary ? [] :
                    [act("下载",route("download",file),"quiet","save"),act("设备间传送",route("transfer",file),"quiet","transfer"),
                        act("核对 SHA-256",async () => {
                            const checked = await inspect(s,target,file);
                            await vscode.window.showInformationMessage(str(checked.sha256,"文件已不存在"),{modal:true,detail:file});
                        })]});
        }
        const search = act(filter ? "筛选 · "+filter : "筛选文件",async () => {
            const value = await ask("筛选已读取的文件和目录","清空关键词可显示全部。",filter,undefined,true);
            if (value !== undefined) { filter = value; start = 0; }
        },"quiet","search");
        const history = act("传输记录",()=>fileHistory(s),undefined,"history");
        const issue=keyIssue;
        const repair=issue ? act("修改密钥路径",async()=>{
            const device=await s.checked(ref);
            const active=()=>s.pages.isActive(key)&&issue===keyIssue;
            if(!device || !active())return;
            const next=await fixKeyPath(s,device,issue,active);
            if(!next || !active())return;
            if(next.target_config_fingerprint===device.target_config_fingerprint)return directory(issue.dir);
            s.pages.close(key);
            await s.nav.open("filesHome",{name,reviewed:next,directory:issue.dir});
        },"primary") : configure;
        if (declined) return {layout:"files",bar,kicker:s.title+"  /  "+login,title:"文件传输",summary:notice,
            actions:[repair,history],
            sections:[{title:"SFTP 暂不可用",rows:[{title:login,actions:[act("重新连接",()=>directory())]}]}]};
        const next = [];
        if (start) next.push(act("上一页",()=>{start -= size;}));
        if (start+size<content.length) next.push(act("下一页",()=>{start += size;}));
        return {layout:"files",bar,kicker:s.title+"  /  "+login,title:current ? dir : "文件传输",summary:notice || "文件传输",
            actions:current ? [upload,jump,refresh,history] : [history],
            sections:[current ? {title:"目录 · "+current.at+" 读取 · "+content.length+" 项",view:"list",action:search,
                note:current.truncated ? "仅显示前 500 项。可指定文件的完整路径下载。" :
                    !content.length ? filter ? "没有符合条件的文件。" : "目录为空。" : "",rows:list} :
                {title:"远端目录",view:"list",rows:[{title:"浏览设备文件",icon:"folder",sub:login,
                    actions:chooseDirectory ? [jump] : [act("重新读取",()=>directory(),"primary"),jump]}]},
                ...(next.length ? [{title:"目录分页",rows:[{title:(start+1)+" – "+Math.min(start+size,content.length)+" / "+content.length,
                    actions:next}]}] : []),
                {title:"按路径传输",collapsed:true,view:"services",rows:[
                    ...(!current ? [{title:"上传文件",icon:"upload" as const,sub:s.fileHost+" → "+name,
                        actions:[act("选择源文件",route("upload"),"quiet")]}] : []),
                    {title:"下载文件",icon:"save",sub:name+" → "+s.fileHost,actions:[act("指定文件",route("download"),"quiet")]},
                    {title:"设备间传送",icon:"transfer",sub:"从 "+name+" 经管理器中转",actions:[act("指定源文件",route("transfer"),"quiet")]}]}]};
    });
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
            await pick(str(item.name),[choice("下载到 " + s.fileHost,"download"),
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
    if (upload && !remote && data.listed === true && data.reviewed && !remotePath(str(data.directory)))
        remote = path.posix.join(str(data.directory),path.basename(client));
    remote ||= await ask(upload ? "远端写入路径（含文件名）" : "要下载的远端文件",login,
        path.posix.join(str(data.directory,"/"),upload ? path.basename(client) : ""),v =>
            remotePath(v) || (v.endsWith("/") ? "请填写完整文件名。" : undefined)) ?? "";
    if (!remote) return;
    if (!upload) {
        const basename = path.posix.basename(remote).replace(/[\\:*?"<>|]/g,"_");
        const chosen = await vscode.window.showSaveDialog({title:"下载到 " + s.fileHost,
            defaultUri:s.root && vscode.Uri.joinPath(s.root.uri,basename)});
        if (!chosen) return;
        client = s.file(chosen);
    }
    const mapped = await s.runtime.managerPath(client,upload ? "input" : "output");
    const [here,there] = await vscode.window.withProgress({location:vscode.ProgressLocation.Notification,
        title:"核对源文件与目标文件 · " + name},() => Promise.all([local(client),inspect(s,target,remote)]));
    const source = upload ? here : there, destination = upload ? there : here;
    if (!source.exists) throw new Failure("not_found","源文件不存在。");
    const from = (upload ? s.fileHost : login) + "\n" + (upload ? client : remote);
    const digest = required(source.sha256,"源文件摘要");
    if (destination.exists && destination.sha256 === digest) {
        void vscode.window.showInformationMessage("目标文件已是相同内容，已跳过传输。");
        return;
    }
    const key = "direct:"+randomUUID();
    const submit = async (clientPath:string, remotePath:string, replace:boolean) => {
        const action = replace ? (upload ? "覆盖远端文件" : "覆盖本地文件") : upload ? "上传文件" : "下载文件";
        const managerPath = clientPath === client ? mapped : await s.runtime.managerPath(clientPath,"output");
        const via = s.runtime.install.bridge ? "\n经 "+s.runtime.install.bridge.choice.distribution+" · "+managerPath : "";
        const dest = (upload ? login : s.fileHost)+"\n"+(upload ? remotePath : clientPath);
        if (replace && !await confirm(action + "？",from + "\n↓\n" + dest + via + "\n\n" + bytes(source.bytes) + " · SHA-256\n" + digest +
            "\n\n原文件 " + bytes(destination.bytes) + "\n" + destination.sha256 + "\n原内容将被替换，无法自动恢复。",action)) return;
        const args = ["file",direction,name,...(upload ? [managerPath,remotePath] : [remotePath,managerPath]),
            ...binding(target),"--source-sha256",digest];
        if (replace) args.push("--overwrite","--destination-sha256",required(destination.sha256,"旧文件摘要"));
        // Retire this review even if the response is lost. Recovery goes through the request journal.
        s.pages.close(key);
        const result = await s.write("transfer",action + " · " + name,args,name);
        await s.nav.open("operation",result);
    };
    if (!destination.exists) return submit(client,remote,false);
    const copy = async () => {
        let next: string;
        if (upload) {
            const choice = await ask("另存到远端",login,remote,value=>remotePath(value) ||
                (value.endsWith("/") || value === remote ? "请输入新的文件名。" : undefined));
            if (!choice) return;
            next = choice;
        } else {
            const file = await vscode.window.showSaveDialog({title:"选择新的副本路径",defaultUri:vscode.Uri.file(client)});
            if (!file) return;
            next = s.file(file);
        }
        const dest = upload ? await inspect(s,target,next) : await local(next);
        if (dest.exists) throw new Failure("already_exists","副本位置已有文件，请另选名称。");
        await submit(upload ? client : next,upload ? next : remote,false);
    };
    const host = s.fileHost;
    s.pages.show(key,"同名文件 · "+path.posix.basename(remote),async () => ({
        layout:"files",title:"目标已有同名文件",kicker:s.title+"  /  "+(upload ? "上传文件" : "下载文件"),
        status:"内容不同",tone:"warn",actions:[act("传输记录",()=>fileHistory(s),"flat","history")],sections:[],
        review:{from:{host:upload ? host : login,path:upload ? client : remote,size:source.bytes,digest},
            to:{host:upload ? login : host,path:upload ? remote : client,size:destination.bytes,digest:str(destination.sha256)},
            cancel:act("取消",()=>s.pages.close(key)),hint:"只传输文件，不执行部署。",
            options:[{title:"保留两份",note:"选择一个新的文件名，保留目标原件。",action:act("选择副本路径",copy,"primary")},
                {title:"覆盖原文件",note:(upload ? name : host)+" 上的原文件将被替换，无法撤销。",
                    action:act(upload ? "覆盖远端文件" : "覆盖本地文件",()=>submit(client,remote,true),"danger")}]}
    }));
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
        let review: FileReview | undefined;
        if (f.state === "waiting" && f.direction === "relay" && conflict.id) {
            const original = required(conflict.destination_path,"目标路径");
            const candidate = str(conflict.copy_candidate);
            const consequence = str(f.target)+" 上的 "+path.posix.basename(original)+" 将被替换，无法撤销。";
            const copy = candidate ? "优先使用 "+candidate+"，如已占用则顺延编号。" : "管理器将为副本选择可用的新文件名。";
            const decide = (overwrite:boolean) => {
                const title = overwrite ? "覆盖目标文件" : "发送副本到 "+str(f.target);
                return act(title,async () => {
                    if (await confirm(title + "？",str(f.source_target)+" · "+str(f.source_remote_path)+
                        "\n"+str(conflict.source_sha256)+"\n↓\n"+str(f.target)+" · "+original+"\n原摘要 "+
                        str(conflict.destination_sha256)+"\n"+(overwrite ? consequence : copy),title))
                        await s.runtime.submit(["file","resolve",id,overwrite ? "overwrite" : "keep",
                            "--conflict-id",identifier(conflict.id)]);
                },overwrite ? "danger" : "primary");
            };
            review = {from:{host:str(f.source_target),path:str(f.source_remote_path),size:conflict.source_bytes ?? f.size,
                    digest:str(conflict.source_sha256)},
                to:{host:str(f.target),path:original,size:conflict.destination_bytes,digest:str(conflict.destination_sha256)},
                hint:"只传输文件，不执行部署。",cancel:act("稍后处理",()=>s.pages.close("file:"+id)),
                options:[{title:"保留两份",note:copy,action:decide(false)},
                    {title:"覆盖原文件",note:consequence,action:decide(true)}]};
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
            const uri = await vscode.window.showSaveDialog({title:"保存到 " + s.fileHost});
            if (!uri) return;
            const file = s.file(uri);
            if (await confirm("保存已校验的暂存文件？",str(f.remote_path) + "\n" + file,"保存文件"))
                await s.runtime.submit(["file","save",id,await s.runtime.managerPath(file,"output")]);
        }));
        actions.unshift(act("传输记录",()=>fileHistory(s),"flat","history"),act("查询原回执",() => s.pages.refresh(),undefined,"refresh"));
        const progress = doc(f.progress);
        const phase = new Map([["reading","读取源文件"],["sending","发送文件"],["verifying","核对摘要"]]).get(str(progress.phase));
        const filename = path.posix.basename(str(f.remote_path));
        if (review) return {layout:"files",title:"目标已有同名文件",caption:"同名文件 · "+filename,
            status:"需要决定",tone:"warn",kicker:s.title+"  /  设备间传送",actions,review,sections:[evidence(f)]};
        return {layout:"files",icon:"transfer",caption:"传输 · "+filename,title:filename || label(f.direction),
            status:label(f.state),kicker:s.title+"  /  "+label(f.direction),
            summary:str(doc(f.error).message) || (f.state === "running" ? phase : "只传输文件，不执行部署。"),
            facts:[["操作编号",id],["源设备",f.source_target],["源文件",f.source_remote_path],["接收设备",f.target],
                ["远端文件",f.remote_path],["传输量",bytes(result.bytes ?? progress.bytes_transferred)+
                    (f.state==="running" && progress.total_bytes ? " / "+bytes(progress.total_bytes) : "")],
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
            list.push({key:id,icon:f.direction==="relay" ? "transfer" : f.direction==="download" ? "save" : "upload",title:label(f.direction) + " · " + str(f.target),sub:str(f.remote_path ?? f.label),
                status:label(f.state),meta:time(f.created_at),actions:[act("查看传输",() => f.operation_id ?
                    fileReport(s,f) : s.nav.open("operation",f))]});
        }
        return {layout:"files",icon:"transfer",title:"文件传输",kicker:s.title,
            actions:[act("浏览目录",() => filesHome(s,{}),"primary","folder"),act("快速浏览",() => browse(s,{}),"quiet","search")],
            sections:[{title:"新建传输",view:"directions",rows:[
                {key:"upload",title:"上传",icon:"upload",sub:s.fileHost+" → 设备",meta:"核对本端文件、接收设备与远端路径。",
                    actions:[act("上传文件",()=>s.nav.open("upload"),"primary")]},
                {key:"download",title:"下载",icon:"save",sub:"设备 → "+s.fileHost,meta:"核对设备上的文件与本端保存位置。",
                    actions:[act("下载文件",()=>s.nav.open("download"),"primary")]},
                {key:"relay",title:"设备互传",icon:"transfer",sub:"源设备 → 接收设备",meta:"经 "+s.runtime.install.host.title+" 中转，同名文件按内容比较。",
                    actions:[act("选择源设备",()=>relay(s,{}),"primary")]}]},
                {title:"近期传输",note:list.length ? "" : "此环境暂无传输记录。",rows:list}]};
    });
}
