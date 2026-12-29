import {prefix} from "./release";
import * as vscode from "vscode";
import {Failure} from "./model";
import {choice, confirm, pick} from "./ui";
import {Host, identify} from "./runtime";
import {listWsl, wslChoice, WslChoice} from "./wsl";

export interface Selection { wsl?: WslChoice; }
export const connectionKey = prefix + "wslConnection.v1";

// This is a window/workspace preference. Source-controlled settings cannot choose a distro or an account.
export function remembered(state: vscode.Memento, host: Host): WslChoice | undefined {
    const saved = host.kind === "windows" ? state.get<unknown>(connectionKey) : undefined;
    return saved === undefined ? undefined : wslChoice(saved);
}

export async function remember(state: vscode.Memento, host: Host, value?: WslChoice): Promise<void> {
    if (host.kind === "windows") await state.update(connectionKey,value ? wslChoice(value) : undefined);
}

export async function confirmDistribution(name: string, interactive: boolean): Promise<boolean> {
    if (!(await listWsl()).includes(name))
        throw new Failure("wsl_missing","找不到已选的 WSL 发行版 "+name+"，请重新选择管理器。");
    if ((await listWsl(true)).includes(name)) return true;
    if (!interactive) throw new Failure("wsl_stopped",name+" 尚未运行。请先启动此发行版，再核对管理器。");
    return confirm("启动 WSL · "+name+"？","将在此发行版中读取安装和账户信息。不会启动管理器或连接设备。","启动发行版");
}

async function openSsh(): Promise<void> {
    const id = "opensshremotes.openEmptyWindow";
    if (!vscode.extensions.getExtension("ms-vscode-remote.remote-ssh") ||
        !(await vscode.commands.getCommands(true)).includes(id)) {
        await vscode.window.showInformationMessage("请使用 Microsoft Remote - SSH 打开开发机的 Linux 工作区，在该窗口的远程端启用 remote-mng。");
        return;
    }
    await vscode.commands.executeCommand(id);
}

export async function customWsl(distribution: string, previous?: WslChoice): Promise<Selection|undefined> {
    const preset = previous?.distribution === distribution ? previous : undefined;
    const field = (title: string, value: string | undefined, placeHolder: string) =>
        vscode.window.showInputBox({title:distribution+" · "+title,value:value ?? "",placeHolder,
            prompt:"留空使用默认值。只在这个工作区记住选择。",ignoreFocusOut:true});
    const user = await field("Linux 账户",preset?.user,"发行版默认账户");
    if (user === undefined) return;
    const installRoot = await field("WSL 安装根目录",preset?.installRoot,"默认使用 Linux 主目录下的 .local/share/remote-mng");
    if (installRoot === undefined) return;
    const stateHome = await field("WSL 状态目录",preset?.stateHome,"沿用安装记录，与网页控制台共用");
    if (stateHome === undefined) return;
    return {wsl:wslChoice({distribution,user:user.trim() || undefined,installRoot:installRoot || undefined,
        stateHome:stateHome || undefined})};
}

export async function chooseManager(state: vscode.Memento): Promise<Selection|undefined> {
    const local = identify(vscode.env.remoteName,"");
    const windows = local.kind === "windows";
    let previous: WslChoice|undefined;
    try { previous = remembered(state,local); } catch { /* A new explicit choice repairs a stale preference. */ }
    const names = windows ? await listWsl().catch(()=>[]) : [];
    const active = previous?.distribution;
    const selected = await pick("选择管理器 · 当前工作区",[
        choice(windows ? "Windows 本机" : local.title,"local",local.account,"使用工程所在环境的受管安装"),
        ...names.map((name,index)=>choice("WSL · "+name,"wsl-"+index,active === name ? previous?.user : "默认账户",
            active === name ? previous?.installRoot || "已选发行版" : "保留 Windows 工程，共用此发行版的管理器与网页数据")),
        ...(windows ? [names.length ? choice("指定 WSL 账户与目录…","custom","自定义安装") :
            choice("检查 WSL 发行版…","check","未发现可用的发行版")] : []),
        choice("Remote SSH · 选择开发机…","ssh","新窗口","使用开发机上的工程、插件和管理器")
    ],"仅切换当前工作区的管理器");
    if (!selected) return;
    if (selected === "local") return {};
    if (selected === "ssh") { await openSsh(); return; }
    if (selected === "check") {
        await listWsl();
        throw new Failure("wsl_missing","未发现可用的 WSL 发行版。请在 Windows 终端核对 wsl --list --verbose。");
    }
    if (selected === "custom") {
        const name = await pick("选择 WSL 发行版",names.map(name=>choice(name,name)));
        return name ? customWsl(name,previous) : undefined;
    }
    const distribution = names[Number(selected.slice(4))];
    if (!distribution) throw new Failure("wsl_choice","请重新选择发行版。");
    return {wsl:previous && active === distribution ? previous : {distribution}};
}
