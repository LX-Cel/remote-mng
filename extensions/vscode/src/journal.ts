import {randomUUID} from "node:crypto";
import {mkdir, open, readFile, readdir, rename} from "node:fs/promises";
import * as path from "node:path";
import {Doc, doc, Failure, identifier, str} from "./model";
import {hash, Installation} from "./runtime";

export const kinds = ["board","batch","workflow","session","transfer","relay","test","draft","exec","inspect","agent","job"] as const;
export type Kind = typeof kinds[number];
export interface Entry {
    id: string; kind: Kind; label: string; created: number; key: string;
    state?: string; resource?: string; target?: string;
}

export function lookup(e: Pick<Entry,"kind"|"id"|"target">): string[] {
    const id = identifier(e.id);
    switch (e.kind) {
        case "batch": case "board": return ["verify","resume","--request-id",id,"--wait","0"];
        case "workflow": return ["workflow","request-get",identifier(e.target),"--request-id",id];
        case "test": return ["test","request-get","--target",e.target ?? "","--request-id",id];
        case "relay": return ["file","request-get",id];
        case "inspect": return ["target","inspect-request",e.target ?? "",id];
        case "agent": return ["agent","run","lookup","--request-id-stdin"];
        case "draft": return ["workflow","change-get","--request-id",id,"--scope",e.target || "library"];
        default: return ["operation","request-get",id];
    }
}

export function outstanding(result: Doc): boolean {
    const state = str(result.state);
    return result.wait_timed_out === true || result.verdict === "unknown" ||
        ["unknown","starting","running","pending","queued","waiting","preparing","needs_attention","dispatching","cancel_requested"].includes(state);
}

function valid(x: Doc): boolean {
    return typeof x.id === "string" && /^vs-[0-9a-f-]{36}$/.test(x.id) &&
        typeof x.created === "number" && typeof x.label === "string" && kinds.some(k => k === x.kind) &&
        typeof x.key === "string" && /^[0-9a-f]{64}$/.test(x.key);
}

/** One immutable locator per submission. Never persist arguments, output, text, or credentials. */
export class Journal {
    readonly directory: string;
    constructor(storage: string, install: Installation, project: string | undefined) {
        const scope = hash(JSON.stringify([install.host,install.root,install.home,project ?? ""]));
        this.directory = path.join(storage,"receipts-v1",scope);
    }
    private async write(file: string, e: Entry): Promise<void> {
        const handle = await open(path.join(this.directory,file),"wx",0o600);
        try {
            await handle.writeFile(JSON.stringify(e),"utf8");
            await handle.sync();
        } finally { await handle.close(); }
    }
    private async read(file: string): Promise<Entry | undefined> {
        try {
            const data = doc(JSON.parse(await readFile(path.join(this.directory,file),"utf8")));
            if (valid(data)) return data as unknown as Entry;
        } catch { /* A corrupt record is never an instruction to retry. */ }
        return undefined;
    }
    async begin(kind: Kind, label: string, intent: string[], target?: string): Promise<Entry> {
        const key = hash(JSON.stringify([kind,...intent]));
        const entry = {id:"vs-" + randomUUID(), kind, label, created:Date.now()/1000, key, target};
        try {
            await mkdir(this.directory,{recursive:true,mode:0o700});
            await this.write(key + ".pending", entry);
        } catch {
            const prior = await this.read(key + ".pending");
            throw new Failure("unresolved", prior ? "该操作尚待核实。请按原请求号找回 " + prior.id :
                "无法安全保存请求号，未提交。请检查扩展存储目录。", {request_id:prior?.id});
        }
        return entry;
    }
    async settle(entry: Entry, result: Doc): Promise<void> {
        if (outstanding(result)) return;
        const lock = entry.key + ".pending";
        const prior = await this.read(lock);
        if (!prior || prior.id !== entry.id) return;
        // The exclusive final receipt makes the transition single-writer.
        const receipt = {...prior, resource:str(result.id ?? result.run_id ?? result.operation_id),
            state:str(result.state, "recorded")};
        try { await this.write(entry.id + ".json", receipt); }
        catch (error) {
            if ((error as NodeJS.ErrnoException).code === "EEXIST") return;
            throw error;
        }
        await rename(path.join(this.directory,lock),path.join(this.directory,entry.id + ".submitted"));
    }
    async list(pendingOnly = false): Promise<Entry[]> {
        let files: string[];
        try { files = await readdir(this.directory); } catch { return []; }
        const found: Entry[] = [];
        for (const f of files) {
            if (pendingOnly && !f.endsWith(".pending")) continue;
            if (!/^([a-f0-9]{64}\.pending|vs-[0-9a-f-]{36}\.json)$/.test(f)) continue;
            const entry = await this.read(f);
            if (entry) found.push(entry);
        }
        return found.sort((a,b) => b.created - a.created);
    }
}
