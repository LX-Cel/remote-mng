import * as vscode from "vscode";
import type {Action, DeviceBar, Facts, FileReview, FileSide, Job, Page, Row, Section, StepEditor} from "./ui";
import {inputs} from "./fields";
import {bytes, readable, str} from "./model";
import {badge, chip, escape as e, icon, tile, tone} from "./visual";

export const clipboardJobs = new WeakSet<Job>();
const traceField = /^(?:.*(?:编号|请求号|指纹|代次|SHA-256|摘要)|任务修订|规则哈希|ID)$/i;
const present = (pairs?: Facts) => (pairs ?? []).filter(([,v]) => str(v).length);
export function field(pairs: Facts | undefined, key: string): string {
    return str(pairs?.find(([name]) => key === name)?.[1]);
}

export function versionDiff(expected: string, actual: string): string {
    if (!expected || expected === actual || !actual) return e(actual);
    const a = Array.from(expected), b = Array.from(actual);
    let start = 0, end = b.length;
    while (start < end && a[start] === b[start]) start++;
    while (end > start && a.length - (b.length-end) > start && a[a.length-1-(b.length-end)] === b[end-1]) end--;
    if (start === end) return '<mark>'+e(actual)+'</mark>';
    return e(b.slice(0,start).join("")) + '<mark>' + e(b.slice(start,end).join("")) +
        '</mark>' + e(b.slice(end).join(""));
}

export function comparison(pairs?: Facts): string {
    const expected = field(pairs,"预期版本"), actual = field(pairs,"实际回读");
    if (!expected && !actual) return "";
    return '<dl class="compare"><div><dt>预期版本</dt><dd>'+e(expected || "待确认")+
        '</dd></div>'+icon("next")+'<div><dt>实际回读</dt><dd>'+
        (actual ? versionDiff(expected,actual) : "待回读")+'</dd></div></dl>';
}

export function codeBlock(code?: string, highlight?: string, numbered = false): string {
    if (!code) return "";
    if (numbered) {
        const lines = code.split("\n").map((line,index)=>{
            const match = highlight && line.includes(highlight);
            return '<span class="log-line'+(match ? ' difference' : '')+'"><i aria-hidden="true">'+(index+1)+
                '</i><span>'+e(line)+'</span></span>';
        });
        return '<pre class="log-lines" tabindex="0" aria-label="本步证据">'+lines.join("")+'</pre>';
    }
    const text = highlight ? code.split("\n").map(line =>
        line.includes(highlight) ? '<mark>'+e(line)+'</mark>' : e(line)).join("\n") : e(code);
    return '<pre tabindex="0">'+text+'</pre>';
}

export class Markup {
    constructor(readonly jobs: Job[], readonly editor?: StepEditor, private readonly reorder = false) {}

    button(item: Action, compact = false, classes = ""): string {
        const name = e(item.label), graphic = item.icon;
        const glyph = graphic ? icon(graphic) : "";
        return '<button type="button" class="'+(item.style ?? "")+" "+classes+
            (compact && glyph ? ' icon-only" aria-label="'+name+'" title="'+name : "")+
            '" data-action="'+(this.jobs.push(item.run)-1)+'">'+glyph+(compact && glyph ? "" : name)+'</button>';
    }

    copy(label: string, value: string): string {
        const run = () => vscode.env.clipboard.writeText(readable(value));
        clipboardJobs.add(run);
        return this.button({label,icon:"copy",style:"quiet",run},true);
    }

    actions(items?: Action[], limit = 3, title = "更多操作"): string {
        if (!items?.length) return "";
        const primary = items.filter(x => x.style === "primary");
        const others = items.filter(x => x.style !== "primary");
        const all = primary.concat(others);
        const front = all.slice(0,limit);
        const extra = all.slice(limit);
        return '<div class="actions">'+front.map(a => this.button(a,a.style !== "primary" && a.icon === "refresh")).join("")+
            (extra.length ? '<details class="more"><summary title="'+e(title)+'" aria-label="'+e(title)+'">'+icon("menu")+
                '</summary><div class="menu">'+extra.map(a => this.button(a)).join("")+'</div></details>' : "")+'</div>';
    }

    facts(pairs?: Facts): string {
        const visible = present(pairs);
        return !visible.length ? "" : '<dl class="facts">'+visible.map(([key,val]) => {
            const raw = str(val);
            const technical = traceField.test(key) || /^[a-f0-9-]{22,}$/i.test(raw);
            const copy = technical || raw.length >= 60;
            return '<div class="'+(raw.length > 42 ? "wide " : "")+(technical ? "technical" : "")+'"><dt>'+e(key)+
                '</dt><dd><span>'+e(val)+'</span>'+(copy ? this.copy("复制"+key,raw) : "")+'</dd></div>';
        }).join("")+'</dl>';
    }

    details(pairs?: Facts, title = "运行详情"): string {
        const content = this.facts(pairs);
        return content ? '<details class="fold"><summary>'+icon("right")+e(title)+'</summary>'+content+'</details>' : "";
    }

    bar(bar: DeviceBar, actions?: Action[]): string {
        const tabs = bar.tabs.map(item => item.label === bar.active ?
            '<span aria-current="page">'+e(item.label)+'</span>' : this.button(item)).join("");
        const title = '<strong>'+e(bar.name)+'</strong>';
        const change = bar.switch;
        const name = change ? '<button class="flat switch" data-action="'+(this.jobs.push(change.run)-1)+
            '" title="'+e(change.label)+'" aria-label="'+e(change.label)+' · '+e(bar.name)+'">'+title+icon("down")+'</button>' : title;
        return '<div class="device-bar"><div class="device-name">'+chip(bar.name)+name+(bar.rename ? this.button(bar.rename,true) : "")+'</div>'+
            '<nav class="segments" aria-label="当前设备">'+tabs+'</nav>'+
            this.actions(actions,bar.rename ? 0 : 1,"其他设备操作")+'</div>';
    }

    private fileSide(source: FileSide, label: string): string {
        const name = source.path.split(/[\\/]/).pop() || source.path;
        const sha = source.digest;
        const pack = '<svg class="parcel" aria-hidden="true" viewBox="0 0 60 62">'+
            '<path fill="#e7b675" d="M3 15 30 2l27 13-27 14z"/><path fill="#bf8648" d="m3 15 27 14v30L3 44z"/>'+
            '<path fill="#dca059" d="M30 29 57 15v29L30 59z"/><path fill="#ffe3b4" d="m15 21 27-13 6 3-27 13z"/>'+
            '<path fill="#ebc18e" d="M15 21l6 3v11l-6-3z"/><path stroke="#7e5025" stroke-width="2" fill="none" '+
            'd="M45 46v-8m-2 4 2-4 2 2m4 3v-8m-2 4 2-4 2 2"/></svg>';
        return '<div class="file-side"><h3>'+e(label)+' · '+e(source.host)+'</h3>'+
            '<div class="file-name">'+pack+'<div><strong>'+e(name)+'</strong><p>'+e(bytes(source.size))+'</p></div></div>'+
            '<div class="file-path">'+icon("folder")+'<code>'+e(source.path)+'</code></div>'+
            (sha ? '<div class="digest"><details><summary>SHA-256 <code>'+e(sha.slice(0,8))+'…'+e(sha.slice(-8))+
                '</code>'+icon("down")+'</summary><code>'+e(sha)+'</code></details>'+this.copy("复制"+label+" SHA-256",sha)+'</div>' : "")+'</div>';
    }

    review(item: FileReview): string {
        const options = item.options.map((option,i) =>
            '<label><input type="radio" name="resolution" value="'+i+'"'+(i ? "" : " checked")+'><strong>'+
            e(option.title)+'</strong><span>'+e(option.note)+'</span></label>').join("");
        const buttons = item.options.map((v,i) => '<span data-resolution="'+i+'"'+(i ? " hidden" : "")+'>'+
            this.button(v.action)+'</span>').join("");
        return '<div class="file-review"><div class="file-pair">'+this.fileSide(item.from,"来源")+icon("next")+
            this.fileSide(item.to,"目标")+'</div><fieldset aria-label="同名处理">'+options+
            '</fieldset><div class="review-footer"><p>'+icon("info")+e(item.hint)+'</p>'+this.button(item.cancel)+buttons+'</div></div>';
    }

    heading(page: Page): string {
        const report = page.layout === "report";
        const visible = present(page.facts);
        const trace = visible.filter(([k]) => traceField.test(k));
        const quick = visible.filter(([k]) => !traceField.test(k));
        const label = '<div class="context">'+e(page.kicker)+'</div>';
        const caption = field(page.facts,"运行时间");
        const bar = page.bar ? this.bar(page.bar,page.actions) : "";
        const status = badge(page.status,page.tone);
        const ti = field(page.facts,"本轮 TI");
        const hidden = this.details(trace,report ? "运行详情" : "编号与校验信息");
        if (report) {
            return '<header>'+bar+'<div class="outcome"><div class="outcome-text">'+label+
                '<h1>' + status + '</h1>'+(page.summary ? '<p>'+e(page.summary)+'</p>' : "")+
                '<div class="round-info">'+e(page.title)+(caption ? '<span>'+e(caption)+'</span>' : "")+(ti ? '<span>本轮 TI · '+e(ti)+'</span>' : "")+
                '</div></div>'+comparison(page.facts)+'</div>'+
                (!page.bar ? this.actions(page.actions,2) : "")+hidden+'</header>';
        }
        if (page.layout === "device" && page.bar) {
            return '<header>'+bar+'<div class="scope-line">'+label+'<span>'+e(page.summary)+'</span>'+
                status+'</div>'+this.details(visible,"连接详情")+'</header>';
        }
        return '<header>'+bar+'<div class="page-heading">'+(page.icon ? tile(page.icon) : "")+
            '<div class="page-name">'+label+'<div class="line"><h1>'+e(page.title)+'</h1>'+status+'</div></div>'+
            (page.bar ? "" : this.actions(page.actions,page.layout === "author" ? 3 : 2))+'</div>'+
            (page.summary ? '<p class="lead">'+e(page.summary)+'</p>' : "")+this.facts(quick)+hidden+'</header>';
    }

    row(row: Row, index: number, section: Section): string {
        const name = row.icon ? tile(row.icon) : section.sequence ? '<span class="step">'+(index+1)+'</span>' : "";
        const actions = this.actions(row.actions,section.view === "services" && (row.actions?.length ?? 0)>2 ? 1 : 2,"更多 · "+row.title);
        const digest = present(row.facts).filter(([k]) => traceField.test(k));
        const simple = present(row.facts).filter(([k]) => !traceField.test(k));
        const main = '<div class="line"><h3>'+e(row.title)+'</h3>'+badge(row.status,row.tone)+
            (row.meta ? '<small>'+e(row.meta)+'</small>' : "")+'</div>'+(row.sub ? '<p>'+e(row.sub)+'</p>' : "");
        return '<article'+(row.key ? ' data-key="'+e(row.key)+'"' : "")+'>'+name+
            '<div class="body"><div class="row-head"><div class="row-title">'+main+'</div>'+actions+'</div>'+
            this.facts(simple)+codeBlock(row.code,row.highlight)+this.details(digest,"详细信息")+
            (row.detail ? '<details class="fold"><summary>'+icon("right")+'记录详情</summary>'+codeBlock(row.detail)+'</details>' : "")+
            '</div></article>';
    }

    private inspect(row: Row, batch: boolean): string {
        const lead = '<div class="inspector-heading"><h3>'+(batch ? chip(row.title) : row.icon ? tile(row.icon) : "")+
            e(row.title)+'</h3>'+badge(row.status,row.tone)+(row.code ? this.copy("复制当前步骤输出",row.code) : "")+'</div>';
        if (this.editor && row.key === this.editor.key) return lead+
            '<form class="inline-form" autocomplete="off">'+inputs(this.editor.groups)+
            '<footer><div role="alert"></div><div class="actions"><button type="button" data-discard>取消</button>'+
            '<button type="submit" class="primary">更新草稿</button></div></footer></form>';
        const progress = row.progress?.length ? '<ol class="progress">'+row.progress.map(p=>
            '<li title="'+e(p.status)+'">'+badge(p.title,tone(p.status))+'<span class="sr">'+e(p.status)+'</span></li>').join("")+'</ol>' : "";
        const visible = present(row.facts).filter(([key]) => !batch || !["预期版本","回读版本","本轮 TI"].includes(key));
        const auxiliary = visible.filter(([key]) => traceField.test(key));
        const facts = visible.filter(([key]) => !traceField.test(key));
        return lead+(row.meta ? '<small>'+e(row.meta)+'</small>' : "")+
            (row.sub ? '<p>'+e(row.sub)+'</p>' : "")+progress+codeBlock(row.code,row.highlight,!!row.evidence)+
            this.actions(row.actions,3)+this.facts(facts)+this.details(auxiliary,"步骤详情")+
            (row.detail ? '<details class="fold"><summary>'+icon("right")+'详细输出</summary>'+codeBlock(row.detail)+'</details>' : "");
    }

    private deck(section: Section, index: number): string {
        const items = section.rows ?? [];
        const batch = section.view === "batch";
        const editor = section.view === "editor", sortable = editor && this.reorder;
        const timed = items.some(r=>r.duration);
        const current = Math.max(0,items.findIndex(r => section.selected ? r.key === section.selected :
            ["bad","warn","active"].includes(r.tone ?? tone(r.status))));
        const prefix = 'deck-'+index+'-';
        const ids = (r: Row, i: number) => e(r.key ?? r.title+'-'+i);
        const tabs = items.map((r,i) => {
            const active = i === current;
            const key = prefix+i;
            const props = ' type="button" id="'+key+'-tab" data-key="'+ids(r,i)+'" role="tab" aria-selected="'+active+
                '" aria-controls="'+key+'" tabindex="'+(active ? 0 : -1)+'"';
            if (batch) {
                const expected = field(r.facts,"预期版本"), actual = field(r.facts,"回读版本"), ti = field(r.facts,"本轮 TI");
                return '<button class="batch-row"'+props+'><span>'+icon("chip")+e(r.title)+'</span>'+
                    '<span>'+badge(r.status,r.tone)+'</span><span data-label="预期版本">'+e(expected || "—")+
                    '</span><span data-label="实际回读">'+(actual ? versionDiff(expected,actual) : "—")+
                    '</span><span data-label="本轮 TI">'+(ti ? badge(ti) : "—")+
                    '</span>'+(timed ? '<span data-label="耗时">'+e(r.duration || "—")+'</span>' : "")+'</button>';
            }
            const state = r.tone ?? tone(r.status);
            const visual = editor ? tile(r.icon || "terminal") : state === "info" ? '<span class="step">'+(i+1)+'</span>' : icon(state);
            const drag = sortable ? ' draggable="true" aria-keyshortcuts="Alt+ArrowUp Alt+ArrowDown" title="拖动排序，或按 Alt + ↑ / ↓ 调整顺序"' : "";
            return '<button class="step-tab '+state+'"'+props+drag+'>'+(sortable ? '<i class="grip" aria-hidden="true"></i>' : "")+
                visual+'<span>'+e(r.title)+'</span>'+
                '<small>'+e(r.duration || r.short || (editor ? "" : r.status))+'</small>'+
                (!editor && (r.duration || r.short) ? '<em class="sr">'+e(r.status)+'</em>' : "")+'</button>';
        }).join("");
        const contents = items.map((r,i) => '<article class="inspector" tabindex="0" role="tabpanel" id="'+prefix+i+
            '" aria-labelledby="'+prefix+i+'-tab" data-key="'+ids(r,i)+'"'+(i === current ? "" : " hidden")+'>'+
            this.inspect(r,batch)+'</article>').join("");
        const heads = section.view==="steps" ? '<h2>'+e(section.title)+'</h2>' : batch ? '<div class="batch-row columns" aria-hidden="true">'+
            ["设备","验证结果","预期版本","实际回读","本轮 TI",...(timed ? ["耗时"] : [])].map(k=>'<span>'+k+'</span>').join("")+'</div>' : "";
        return '<div class="deck '+(batch ? timed ? "batch timed" : "batch" : editor ? "editor" : "steps")+'" data-deck="'+e(section.title)+
            '"><div class="deck-list">'+heads+'<div role="tablist" aria-orientation="vertical" aria-label="'+e(section.title)+'">'+tabs+
            '</div>'+(section.action ? this.button(section.action) : "")+'</div><div class="deck-detail"><button type="button" class="quiet deck-back">'+
            icon("back")+(batch ? "返回板卡列表" : "返回步骤列表")+'</button>'+contents+'</div></div>';
    }

    private directions(section: Section, index: number): string {
        const items = section.rows ?? [], prefix = "transfer-"+index+"-";
        const tabs = items.map((r,i)=>'<button id="'+prefix+i+'-tab" role="tab" aria-selected="'+(i===0)+
            '" aria-controls="'+prefix+i+'" tabindex="'+(i ? -1 : 0)+'" data-key="'+e(r.key)+'">'+e(r.title)+'</button>').join("");
        const panels = items.map((r,i)=>'<article class="row-head" id="'+prefix+i+'" data-key="'+e(r.key)+
            '" role="tabpanel" aria-labelledby="'+prefix+i+'-tab"'+(i ? " hidden" : "")+'>'+
            (r.icon ? tile(r.icon) : "")+'<div class="row-title"><h3>'+e(r.sub)+'</h3><p>'+e(r.meta)+'</p></div>'+
            this.actions(r.actions)+'</article>').join("");
        return '<div class="directions" data-deck="'+e(section.title)+'"><div class="segments" role="tablist" aria-label="传输方向">'+
            tabs+'</div><div class="group">'+panels+'</div></div>';
    }

    section(s: Section, i: number): string {
        if (!s.note && !s.code && !present(s.facts).length && !s.rows?.length && !s.action) return "";
        const deck = s.rows?.length && ["steps","batch","editor"].includes(s.view ?? "");
        const body = (s.note ? '<p class="section-note">'+e(s.note)+'</p>' : "")+this.facts(s.facts)+
            (s.view === "directions" ? this.directions(s,i) : deck ? this.deck(s,i) : (s.rows?.length ? '<div class="group '+(s.view ?? "")+'">'+
                s.rows.map((r,j) => this.row(r,j,s)).join("")+'</div>' : ""))+
            (s.code ? '<div class="snippet">'+this.copy("复制"+s.title,s.code)+codeBlock(s.code)+'</div>' : "");
        if (deck && s.view==="steps" && !s.collapsed) return '<section>'+body+'</section>';
        return s.collapsed ? '<details class="fold section"><summary>'+icon("right")+e(s.title)+'</summary>'+body+'</details>' :
            '<section><div class="section-heading"><h2>'+e(s.title)+'</h2>'+
            (s.action && !deck ? this.button(s.action) : "")+'</div>'+body+'</section>';
    }
}

export function render(page: Page, jobs: Job[]): string {
    const html = new Markup(jobs,page.editor,!!page.reorder);
    return '<div class="page '+(page.layout ?? "record")+'">'+html.heading(page)+(page.review ? html.review(page.review) : "")+
        page.sections.map((section,i) => html.section(section,i)).join("")+'</div>';
}
