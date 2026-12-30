import {Doc, doc, Failure, rows, str, strs} from "./model";
import {Scope} from "./scope";
import {act, choice, DeviceBar, pick} from "./ui";
import {checkBoardDevice, contextArgs, deployment, deviceNames} from "./verification";

/** Project targets are roles, not aliases. Never route a tab by matching the displayed name alone. */
export async function boardsFor(s: Scope, data: Doc): Promise<void> {
    const target = data.name ? await s.checked(data) : undefined;
    if (!s.root) {
        await s.nav.open("environment");
        return;
    }
    const suites = rows((await s.runtime.get(contextArgs(s.project()))).suites);
    const origin = target ? {fromDevice:{name:target.name,target_generation:target.target_generation,
        target_config_fingerprint:target.target_config_fingerprint}} : {};
    const setup = () => s.nav.open(suites.length ? "bindings" : "createSuite",origin);
    const options = suites.flatMap(suite => rows(suite.targets).filter(board =>
        !target || Object.values(doc(board.devices)).includes(target.name)).map(board => {
        checkBoardDevice(board,origin.fromDevice);
        const ref = {...origin,suite:suite.suite,target:board.target,workflow_id:board.workflow_id,binding_id:board.binding_id};
        const busy = board.reason === "board_busy";
        return choice(str(board.target)+" · "+str(suite.suite),() => busy ?
            (board.run_id ? s.nav.open("boardReport",{id:board.run_id}) : s.nav.open("history")) :
            s.nav.open(board.ready ? "boardHome" : "bindings",ref),
            busy ? "查看占用记录" : !board.ready ? "需要核对绑定" : deployment(suite) ? "仅部署" : "上板验证",
            deviceNames(board,suite));
    }));
    if (!options.length) return setup();
    if (options.length === 1) { await options[0]!.value(); return; }
    const next = await pick(target ? str(target.display_name,str(target.name))+" · 选择板卡" : "项目验证",
        [...options, choice(suites.length ? "核对项目与设备绑定" : "创建项目验证方案",setup)]);
    if (next) await next();
}

export function deviceBar(s: Scope, device: Doc, active: DeviceBar["active"], sessions?: Doc[]): DeviceBar {
    const safe = {name:device.name,target_generation:device.target_generation,
        target_config_fingerprint:device.target_config_fingerprint};
    const go = async (route: string) => {
        if (!safe.name || !safe.target_generation || !safe.target_config_fingerprint)
            throw new Failure("target_binding_changed","原记录缺少通道身份。请从设备列表重新选择。");
        if (route === "boards") return boardsFor(s,safe);
        await s.nav.open(route,safe);
    };
    const change = act("切换设备",async()=>{
        const target = await s.target(undefined,"切换设备");
        if (target) await s.nav.open(active==="文件" ? "filesHome" : "device",{name:target.name,reviewed:target});
    });
    const cfg = doc(device.config);
    const allowed = (action:string) => !cfg.allowed_actions || strs(cfg.allowed_actions).includes(action);
    const available = doc(device.file_endpoint).available;
    const fileChannel = typeof available==="boolean" ? available : cfg.protocol !== "telnet" || !!cfg.transfer;
    const terminal = sessions?.length===0 ? act("打开终端",() => go("connect")) :
        act(sessions ? "终端" : "打开终端",() => sessions?.length===1 ? s.nav.open("terminal",{id:sessions[0]!.id}) :
            s.nav.open("terminal",{...safe,activeOnly:true,openIfEmpty:!sessions}));
    return {name:str(device.display_name,str(device.name)),active,switch:s.deviceCount===1 ? undefined : change,tabs:[
        act("概览",() => go("device")), ...(s.root ? [act("验证",() => go("boards"))] : []),
        ...(allowed("session") ? [terminal] : []),
        ...(allowed("transfer") && fileChannel ? [act("文件",() => go("filesHome"))] : [])
    ]};
}

/** Reports can involve several different devices. Recheck the exact reviewed role before opening its files. */
export function reportBar(s: Scope, title: string, nodes: Doc[], session?: string): DeviceBar | undefined {
    const available = nodes.filter(n => n.target && n.target_generation && n.target_config_fingerprint);
    if (!available.length) return undefined;
    const route = async (dest: string) => {
        const node = available.length === 1 ? available[0] : await pick("选择本次运行中的设备",
            available.map(n => choice(str(n.target),n,str(n.label,n.key as string))));
        if (node) await s.nav.open(dest,{name:node.target,target_generation:node.target_generation,
            target_config_fingerprint:node.target_config_fingerprint});
    };
    return {name:title,active:"验证",switch:act("查看运行设备",()=>route("device")),tabs:[act("概览",()=>route("device")),act("验证",()=>undefined),
        act("终端",()=>session ? s.nav.open("terminal",{id:session}) : route("terminal")),
        act("文件",()=>route("filesHome"))]};
}
