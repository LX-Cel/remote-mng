import {readable, str} from "./model";

export type Tone = "good" | "bad" | "warn" | "info" | "skip" | "active";

export function tone(state: unknown): Tone {
    const name = str(state);
    if (/fail|mismatch|失败|不一致|未通过|不符|拒绝|无效|错误/.test(name)) return "bad";
    if (/unknown|inconclusive|waiting|pending|attention|expired|未知|未确认|待核|部分|不足|等待|中断|保护|冲突|过期|不可用|无法|阻止|未就绪/.test(name)) return "warn";
    if (/running|preparing|queued|执行中|启动中|排队中|派发中|准备中|运行中/.test(name)) return "active";
    if (/^(未启动|未运行|已跳过|跳过|未配置|已关闭|已断开|已取消|已停止|尚未判定|未连接|未接入|已禁用)/.test(name)) return "skip";
    if (/pass|succeeded|ready|^open$|通过|完成|就绪|已连接|已保存|已匹配|已校验/.test(name)) return "good";
    return "info";
}

export function escape(value: unknown): string {
    return readable(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;")
        .replaceAll('"',"&quot;").replaceAll("'","&#39;");
}

// Local, single-stroke icons. Never substitute text from a receipt into SVG markup.
const paths = {
    chip:"M7 4h10a3 3 0 0 1 3 3v10a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3V7a3 3 0 0 1 3-3ZM8 2v2m4-2v2m4-2v2M8 20v2m4-2v2m4-2v2M2 8h2m-2 4h2m-2 4h2M20 8h2m-2 4h2m-2 4h2",
    terminal:"m4 5 7 7-7 7m9-1h8",
    folder:"M4 5h5l2 2h9a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2Zm-2 5h20",
    box:"m12 2 9 5v10l-9 5-9-5V7l9-5ZM3 7l9 5 9-5m-9 5v10M7.5 4.5l9 5",
    flask:"M9 3h6m-5 0v7L4 19q-1 2 2 2h12q3 0 2-2l-6-9V3M8 14h8",
    tasks:"M4 6h1M4 12h1M4 18h1M9 6h11M9 12h11M9 18h11",
    transfer:"M3 7h17l-4-4m5 14H4l4 4",
    history:"M3 12a9 9 0 1 1 2 5M3 6v6h5m4-5v5l4 2",
    monitor:"M2 12h5l3-9 4 18 3-9h5",
    search:"M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Zm-2 6 5 5",
    add:"M5 12h14M12 5v14", menu:"M5 12h.5m6.3 0h.5m6.3 0h.5", up:"m6 14 6-6 6 6", down:"m6 10 6 6 6-6",
    right:"m9 5 7 7-7 7", back:"m15 5-7 7 7 7", next:"M4 12h16m-6-6 6 6-6 6",
    expand:"M6 18 18 6M8 6h10v10", close:"M6 6l12 12M6 18 18 6",
    refresh:"M20 10A8.5 8.5 0 1 0 19 17m1-13v6h-6",
    copy:"M9 8h10a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H9a2 2 0 0 1-2-2v-9a2 2 0 0 1 2-2ZM3 16V5q0-2 2-2h11",
    edit:"m4 16 12-12q1.5-1.5 3 0l1 1q1.5 1.5 0 3L8 20l-5 1 1-5ZM14 6l4 4",
    settings:"M4 6h7m4 0h5M4 12h2m4 0h10M4 18h9m4 0h3M11 4h4v4h-4zM6 10h4v4H6zM13 16h4v4h-4z",
    run:"M6 4.5Q6 3 8 4l12 7q1.5 1 0 2L8 20q-2 1-2-.5z",
    layers:"m12 3 10 5-10 5L2 8l10-5ZM2 12l10 5 10-5M2 16l10 5 10-5",
    lock:"M7 10V7a5 5 0 1 1 10 0v3M6 10h12q2 0 2 2v7q0 2-2 2H6q-2 0-2-2v-7q0-2 2-2Zm6 4v3",
    link:"m9 15 6-6m-4-2 3-3a4.25 4.25 0 0 1 6 6l-3 3m-4 4-3 3a4.25 4.25 0 0 1-6-6l3-3",
    file:"M6 3h8l5 5v13H5V3Zm8 0v6h5M9 13h6m-6 4h6",
    save:"M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
    upload:"M12 15V3M7 8l5-5 5 5M4 15v5h16v-5",
    network:"M5 3h14v6H5zM12 9v4M5 16v-3h14v3M2 16h6v5H2zm14 0h6v5h-6z",
    agent:"M12 3v4M8 12v2m8-2v2M2 13h2m16 0h2M7 7h10a3 3 0 0 1 3 3v7a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3v-7a3 3 0 0 1 3-3Z",
    job:"M5 6h14q2 0 2 2v10q0 2-2 2H5q-2 0-2-2V8q0-2 2-2Zm3 0V3h8v3M3 12h18m-9-1v3",
    tool:"M14 3a6 6 0 0 0-6 8L3 16a3 3 0 0 0 5 4l5-5a6 6 0 0 0 8-7l-4 4-5-5 4-4Z",
    info:"M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 11v5m0-9v.3",
    grip:"M9 6h.1m-.1 6h.1M9 18h.1M15 6h.1m-.1 6h.1m-.1 6h.1",
    good:"m7 12 3.3 3.5L17 8.7", bad:"M8.4 8.4l7.2 7.2m0-7.2-7.2 7.2", skip:"M7.5 12h9",
    warn:"M12 8v5m0 3.3v.2", active:"M21 12a9 9 0 0 0-9-9"
} as const;
export type Glyph = keyof typeof paths;
export function icon(name: Glyph): string {
    const disc = name === "warn" ? '<path class="disc" d="M10.2 3.9q1.8-3 3.6 0l8.4 15Q23.3 21 21 21H3q-2.3 0-1.2-2.1Z"/>' :
        ["good","bad","skip","active"].includes(name) ? '<circle class="disc" cx="12" cy="12" r="10"/>' : "";
    return '<svg aria-hidden="true" focusable="false" class="glyph glyph-'+name+
        '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8">'+
        disc+'<path d="'+paths[name]+'"/></svg>';
}

export function chip(name: string): string {
    const mark = /(?:^|[\s_-])([a-z0-9]{1,2})$/i.exec(name)?.[1]?.toUpperCase();
    return '<span class="chip" aria-hidden="true"><b>' + (mark ? escape(mark) : icon("terminal")) + '</b></span>';
}

export function tile(glyph: Glyph): string {
    return '<span class="tile tile-' + glyph + '">' + icon(glyph) + '</span>';
}

export function badge(status?: string, appearance?: Tone): string {
    if (!status) return "";
    const type = appearance ?? tone(status);
    return '<span class="badge ' + type + '">' + (type === "info" ? "" : icon(type)) + escape(status) + '</span>';
}
