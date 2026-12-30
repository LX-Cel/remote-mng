/** JSON crosses this boundary as unknown. Keep command-specific projections here. */
export type Doc = Record<string, unknown>;
export const isDoc = (value: unknown): value is Doc =>
    typeof value === "object" && value !== null && !Array.isArray(value);
export const doc = (value: unknown): Doc => isDoc(value) ? value : {};
export const rows = (value: unknown): Doc[] => Array.isArray(value) ? value.filter(isDoc) : [];
export const strs = (value: unknown): string[] => Array.isArray(value)
    ? value.filter((e): e is string => typeof e === "string") : [];
export const runnableTargets = (rule: Doc): string[] => rule.enabled === false || rule.risk === "high" ||
    rule.validation === "unverified" ? [] : strs(rule.runnable_targets ?? rule.allowed_targets);
export const str = (value: unknown, fallback = ""): string => typeof value === "string" ? value :
    typeof value === "number" || typeof value === "boolean" ? String(value) : fallback;
export const integer = (value: unknown, fallback = 0): number =>
    typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : fallback;

export class Failure extends Error {
    // Display sanitization can turn a literal directory into a different path.
    // Only the display-safe version belongs in serializable error details.
    readonly #directory: string | null | undefined;
    constructor(readonly code: string, message: string, readonly details: Doc = {}, directory:unknown=details.requested_directory) {
        super(message);
        this.#directory = typeof directory === "string" || directory === undefined ? directory : null;
    }
    get requestedDirectory():string | null | undefined { return this.#directory; }
}

export function required(value: unknown, name: string): string {
    const text = str(value);
    if (!text || /[\0\r\n]/.test(text)) throw new Failure("invalid_response", "缺少有效的" + name + "，请刷新。");
    return text;
}

export function identifier(value: unknown): string {
    const id = required(value, "记录编号");
    if (!/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(id)) throw new Failure("invalid_id", "请核对原记录编号。");
    return id;
}

export function readable(value: unknown, fallback = ""): string {
    return str(value, fallback)
        .replace(/https?:\/\/[^\s"']*(?:#|\?)[^\s"']+/gi, "[已隐藏访问链接]")
        .replace(/\b(bearer|token|authorization|password|secret|passphrase|api[-_]?key)[=:\s]+(?:bearer\s+)?[^\s,;]+/gi, "$1 [已隐藏]")
        .replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/g, "�");
}

/** Tree labels, quick picks and status items parse codicons. Code and dialogs must keep literal commands. */
export function display(value: unknown, fallback = ""): string {
    return readable(value,fallback).replace(/\$\(/g, "＄(");
}

export function publicData(value: unknown, depth = 0): unknown {
    if (depth > 32) return "…";
    if (Array.isArray(value)) return value.map(entry => publicData(entry, depth + 1));
    if (isDoc(value)) return Object.fromEntries(Object.entries(value)
        .filter(([k]) => !/token|password|secret|passphrase|private_key|client_keys|api_key|authorization|credential|_url$|^env$|^send$|data_base64/i.test(k))
        .map(([k,v]) => [k, publicData(v, depth + 1)]));
    return typeof value === "string" ? readable(value) : value;
}

export function wire(output: string, exit: number | null): unknown {
    let data: unknown;
    try { data = JSON.parse(output.replace(/^\uFEFF/, "")); }
    catch { throw new Failure("invalid_response", "没有收到完整的 JSON 回执。请按原编号查询，勿重复执行。"); }
    if (isDoc(data) && isDoc(data.error) && !data.state && !data.id) {
        const e = data.error;
        throw new Failure(str(e.code, "cli_error"), display(e.message, "管理器拒绝了请求。").slice(0, 500),
            doc(publicData(e.details)),doc(e.details).requested_directory);
    }
    if (exit === null || ![0, 1, 2, 124].includes(exit) || (!Array.isArray(data) && !isDoc(data)) ||
        (exit !== 0 && (!isDoc(data) || !("state" in data || "verdict" in data || "wait_timed_out" in data ||
            "browser_opened" in data || "status" in data)))) {
        throw new Failure("invalid_response", "程序已退出，未能核对结果。请先查原记录。");
    }
    return data;
}

export function bytes(value: unknown): string {
    if (typeof value !== "number" || value < 0) return "大小待确认";
    const order = Math.min(4, Math.floor(Math.log(Math.max(1, value)) / Math.log(1024)));
    return (value / 1024 ** order).toFixed(order ? 1 : 0) + " " + ["B", "KiB", "MiB", "GiB", "TiB"][order];
}

export function time(value: unknown): string {
    const stamp = typeof value === "number" ? new Date(value * 1000) : new Date(str(value));
    if (Number.isNaN(stamp.getTime())) return "时间未知";
    return stamp.toLocaleString("zh-CN", {hour12: false});
}

export function taskLocation(task: Doc): string {
    const choice = task.default_environment_id
        ? rows(task.environments).find(env => env.id === task.default_environment_id) : task;
    if (!choice) return "待选择";
    const titles = doc(choice.target_display_names);
    return strs(choice.devices).map(alias => str(titles[alias]) || alias).join(" → ");
}

export function activityTitle(item: Doc): string {
    const targets = rows(item.targets).map(t => str(t.target_display_name) || str(t.target)).join("、") ||
        str(item.target_display_name) || str(item.target) || str(item.id).slice(0,8);
    const started = item.kind === "session" && item.created_at ? " · " + time(item.created_at) : "";
    return str(item.label) || label(item.kind) + " · " + targets + started;
}

const words: Record<string, string> = {
    open:"已连接", closed:"已关闭", disconnected:"已断开", failed:"执行失败", succeeded:"执行完成",
    not_evaluated:"尚未判定",starting:"启动中",dispatching:"派发中",
    pending:"待执行", partial:"部分完成", cancelled:"已取消", queued:"排队中", waiting:"等待处理", skipped:"已跳过",
    stopped:"已停止", running:"执行中", preparing:"准备中", interrupted:"已中断", unavailable:"暂不可用",
    failed_to_start:"未能启动", completed:"已结束", rejected:"已拒绝", cancel_requested:"已请求取消", unknown:"结果未知", inconclusive:"证据不足", not_run:"未运行",
    pass:"通过", fail:"未通过", needs_attention:"待核实", deployed:"部署完成", ready:"就绪", blocked:"被阻止",
    attention:"需处理", approved:"已批准", command:"命令", job:"后台作业", session:"终端", workflow:"常用任务",
    test:"交互测试", transfer:"文件传输", upload:"上传", download:"下载", relay:"设备中转", remote:"远程命令",
    local:"本地命令", approval:"人工确认", resolved:"已处理", complete:"完成", finished:"结束", expired:"已过期",
    locked:"已锁定",unlocked:"已解锁",unconfigured:"未配置",not_connected:"未接入",connected:"已连接",
    revision:"任务修订",recorded:"已登记",submitted:"已提交",terminal:"独立终端连接",duplicate:"已存在",new:"新增",conflict:"同名冲突",
    confirm:"人工确认",report:"记录结果",exec:"独立命令",job_reference:"受管作业",session_exec:"终端命令",workflow_local:"本机步骤",
    matched:"已匹配", unclaimed:"空闲", developer_hold:"人工保护", agent:"Agent", owned:"已接管",
    succeeded_with_warnings:"完成，有提示", version_mismatch:"运行版本不一致", deploy:"只部署", verify:"上板验证"
};
export function label(value: unknown): string {
    const raw = str(value);
    return Object.hasOwn(words,raw) ? words[raw]! : display(raw || "待核实");
}
export const owner = (s: Doc): string => s.owned_by_requester ? "你正在输入" :
    s.control_state === "developer_hold" ? "人工保护" :
    str(s.controller).startsWith("developer:") ? "开发者" :
    s.controller === "agent" ? display(doc(s.controller_source).name) || "Agent" : "未接管";

export function verdict(result: Doc): string {
    const timeline = rows(result.timeline).concat(rows(result.evidence));
    if (timeline.some(n => n.version_matched === false)) return "版本不一致";
    if (result.verdict === "unknown" || result.state === "unknown") return "结果未知";
    if (result.verdict === "inconclusive" || result.test_verdict === "inconclusive") return "证据不足";
    if (result.verdict === "fail" || result.test_verdict === "fail") return "验证未通过";
    if (doc(result.verification).mode === "deploy" || result.verdict === "deployed") {
        return result.state === "succeeded" ? "部署完成 · 未运行 TI" : label(result.state);
    }
    if (result.verdict === "pass" && result.state === "succeeded") return "验证通过";
    if (result.test_verdict === "pass" && result.state === "succeeded") return "执行完成 · TI 通过";
    return label(result.state ?? result.verdict);
}

function managerUnavailable(details: Doc): string {
    if (details.outcome !== "unknown") {
        if (details.business_input === "not_sent") {
            const state = details.stage === "health_check" ? "暂时未响应" : "尚未就绪";
            return "管理器" + state + "，本次操作未发送。请稍后查看管理器状态。";
        }
        if (details.stage === "health_check") return "管理器暂时未响应。请稍后刷新当前记录。";
        if (details.stage === "startup") return "管理器尚未就绪。请稍后查看管理器状态。";
    }
    return "未收到管理器的回执。请按原编号查询，避免重复提交。";
}

export function errorMessage(err: unknown): string {
    if (!(err instanceof Failure)) return "操作未完成。请检查当前环境和原记录。";
    const guidance: Record<string, string> = {
        daemon_not_running: err.details.business_input === "not_sent" ?
            "管理器未运行，本次操作未发送。请在设备视图选择启动。" :
            "此环境的管理器未运行。请在设备视图选择启动。",
        daemon_unreachable: managerUnavailable(err.details),
        workflow_review_changed: "预览内容已变化，请重新预览后决定是否执行。",
        target_binding_changed: "设备配置或身份已变。请重新核对终端和文件通道。",
        config_conflict: "设置已被另一窗口修改。请刷新并核对差异。",
        request_conflict: "此编号已有另一份回执，请查看原记录。",
        source_changed: "源文件在预览后发生变化，已停止传输。",
        control_required: "当前窗口没有输入权。请先核对终端并接管。",
        control_changed: "输入方已经变化。请核对原终端，之前的输入不会重发。",
        foreground_changed: "终端有新输出或前台变化，请核对后重新输入。",
        editor_unpaired: "请在原控制台核对窗口和终端。",
        editor_unavailable: "人工通道已断开。请核对最后一条输入后重新连接。",
        board_busy: "此板已有运行，请先查询占用记录。",
        test_resource_busy: "测试资源正在使用，请先核对原测试。",
        developer_control: "开发者正在操作原终端，请等待归还。",
        permission_denied: "此账号没有所需权限。请核对通道、账号和目录。",
        test_interface_required: "此设备只允许指定的交互测试，请使用独立测试入口。"
    };
    return (Object.hasOwn(guidance,err.code) ? guidance[err.code] : display(err.message)) + "  [" + display(err.code) + "]";
}
