/** Installed action data can populate fields, never a command line, URI or HTML fragment. */
import {Doc, doc, Failure, identifier, label, required, rows, str, strs} from "./model";
import {act, Action, choice, evidence, pick, Section} from "./ui";
import {Field, form, Values} from "./form";
import {Scope} from "./scope";
import {settle} from "./reports";

const cache = new WeakMap<Scope,{revision:string; actions:Promise<Doc[]>}>();

export async function contributions(s:Scope, place:string):Promise<Doc[]> {
    const revision = s.runtime.extensionRevision;
    if (!revision || !s.runtime.editor || !s.runtime.online) return [];
    let entry = cache.get(s);
    if (entry?.revision !== revision) {
        entry = {revision,actions:s.runtime.get(["extension","list"]).then(data => rows(data.actions)).catch(()=>{
            cache.delete(s);
            return [];
        })};
        cache.set(s,entry);
    }
    return (await entry.actions).filter(item => strs(item.contributions).includes(place));
}

export function actionFields(action:Doc):Field[] {
    const schema = doc(action.input);
    return Object.entries(doc(schema.properties)).map(([name,value]):Field => {
        const spec = doc(value);
        const field:Field = {name, label:str(spec.title,name), required:strs(schema.required).includes(name),
            help:str(spec.description), initial:spec.default};
        if (Array.isArray(spec.enum)) {
            field.options = spec.enum.map(value => [str(value),str(value)]);
            if (spec.default === undefined) field.options.unshift(["","请选择"]);
        } else if (spec.type === "boolean") {
            field.options = [["false","否"],["true","是"]];
        } else if (spec.type === "number" || spec.type === "integer") {
            field.type = "number";
            field.decimal = spec.type === "number";
            if (typeof spec.minimum === "number") field.min = spec.minimum;
            if (typeof spec.maximum === "number") field.max = spec.maximum;
        }
        return field;
    });
}

export function actionInput(action:Doc, values:Values):Doc {
    const result:Doc = {};
    for (const [name, schema] of Object.entries(doc(doc(action.input).properties))) {
        const value = values[name], kind = doc(schema).type;
        if (value === "" || value === undefined) continue;
        result[name] = kind === "boolean" ? value === "true" :
            kind === "number" || kind === "integer" ? Number(value) : value;
    }
    return result;
}

export function actionArgs(action:Doc, context:Doc):string[] {
    const id = required(action.action,"扩展操作"), sha = required(action.sha256,"校验值");
    if (!/^[a-z][a-z0-9-]*\.[a-z][a-z0-9-]*$/.test(id) || !/^[a-f0-9]{64}$/.test(sha)) {
        throw new Failure("invalid_extension","扩展声明无效，请刷新可用操作。");
    }
    const args = ["extension","run",id,"--sha256",sha,"--no-wait","--input","-"];
    for (const [key, option] of [["session_id","--session"],["task_id","--task-id"],["target","--target"],
        ["operation_id","--operation-id"],["target_generation","--expected-generation"],
        ["target_config_fingerprint","--expected-fingerprint"]] as const) {
        if (context[key]) args.push(option,required(context[key],"操作对象"));
    }
    return args;
}

export function resultSections(action:Doc, output:Doc):Section[] {
    return rows(action.view).map((part):Section => {
        const value = output[str(part.field)], title = str(part.title);
        if (part.kind === "table") {
            const [key,...rest] = strs(part.columns);
            const values = rows(value);
            return {title,rows:values.slice(0,100).map(row=>({
                title:str(row[key ?? ""],"—"),facts:rest.map(k=>[k,row[k]])})),
                note:values.length > 100 ? "前 100 行，完整数据见原回执。" : undefined};
        }
        return part.kind === "code" ? {title,code:str(value)} : {title,facts:[[title,str(value)]]};
    });
}

export function extensionReport(s:Scope, initial:Doc, spec?:Doc):void {
    const id = identifier(initial.request_id);
    const title = str(spec?.title,str(initial.action));
    let reviewing = false;
    s.pages.show("extension:" + id,title,async () => {
        const result = await s.runtime.get(["extension","get",id]);
        if (result.request_id !== id || (spec && (result.action !== spec.action || result.sha256 !== spec.sha256))) {
            throw new Failure("wrong_receipt","扩展回执与本次请求不符。");
        }
        await settle(s,result);
        const running = result.state === "running";
        const sections = result.state === "succeeded" && spec ? resultSections(spec,doc(result.output)) : [];
        const actions:Action[] = [];
        let summary = running ? str(result.message) + " " + str(result.progress) + "%" : str(doc(result.error).message);
        if (result.state === "unknown") {
            const pending = (await s.journal.list(true)).find(e => e.kind === "extension" && e.id === id);
            summary = "上次操作可能已生效。请先核实，原记录会保留，不会自动重发。";
            if (pending && !reviewing) actions.push(act("另开请求",() => { reviewing = true; }));
            if (pending && reviewing) {
                actions.push(act("返回原记录",() => { reviewing = false; }));
                actions.push(act("保留原记录，允许新请求",async () => {
                    s.active();
                    await s.journal.preserveUnknownExtension(pending,result);
                    reviewing = false;
                    s.nav.refresh();
                }));
            }
        }
        if (running) actions.push(act("停止",async () => {
            await s.runtime.submit(["extension","cancel",id]);
        }));
        if (result.state === "succeeded" && spec && strs(spec.contributions).includes("device.adapters")) {
            actions.push(act("填入新增设备",()=>s.nav.open("addTarget",{proposal:doc(result.output)}),"primary"));
        }
        return {title,kicker:s.title + "  /  " + str(result.action),status:label(result.state),actions,
            summary,
            autoRefresh:running ? 1500 : undefined, facts:[["版本",result.version],["请求编号",id]],
            sections:[...sections,evidence(result)]};
    });
}

export function actionTitles(rows:Doc[]) {
    const counts = new Map<string,number>();
    for (const row of rows) {
        const name = str(row.title);
        counts.set(name,(counts.get(name) ?? 0)+1);
    }
    return (row:Doc) => (counts.get(str(row.title)) ?? 0) > 1 ?
        str(row.title) + " · " + str(row.action) : str(row.title);
}

export async function contributedActions(s:Scope, place:string, context:Doc):Promise<Action[]> {
    const rows = await contributions(s,place);
    const titleOf = actionTitles(rows);
    const items = rows.map(action => act(titleOf(action),async () => {
        const title = titleOf(action);
        const fields = actionFields(action);
        const propose = strs(action.contributions).includes("device.adapters");
        const run = async (values:Values) => {
            s.active();
            const result = await s.write("extension",title,actionArgs(action,context),str(context.target),
                {input:JSON.stringify(actionInput(action,values))});
            if (propose) {
                const id = identifier(result.request_id);
                // Use the original ID even if the initial response was only an acknowledgement.
                const receipt = result.state === "running" ?
                    await s.runtime.get(["extension","get",id,"--wait","2"]).catch(() => result) : result;
                s.active();
                if (receipt.request_id === id && receipt.sha256 === action.sha256 &&
                    receipt.action === action.action && receipt.state === "succeeded") {
                    await settle(s,receipt);
                    await s.nav.open("addTarget",{proposal:doc(receipt.output)});
                    return true;
                }
            }
            extensionReport(s,result,action);
            return true;
        };
        if (fields.length) form(s,title,str(action.description,str(action.extension)),[{title,fields}],
            propose ? "填入新增设备" : title,run);
        else await run({});
    },"quiet"));
    const limit = place === "device.adapters" ? 1 : 3;
    if (items.length <= limit) return items;
    const more:Record<string,string> = {"device.actions":"更多设备操作","device.adapters":"选择模板",
        "terminal.actions":"更多终端操作","task.actions":"更多任务操作","workspace.actions":"更多工作区操作"};
    const label = more[place] || "更多扩展操作";
    return [...items.slice(0,limit-1),act(label,async () => {
        const chosen = await pick(label, rows.map((row,i) =>
            choice(str(row.title),items[i],str(row.action),str(row.description))),"搜索名称或操作编号");
        if (chosen) await chosen.run();
    },"quiet")];
}
