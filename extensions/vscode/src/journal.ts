import {randomUUID} from "node:crypto";
import {mkdir, open, readFile, readdir, rename, rmdir, unlink} from "node:fs/promises";
import * as path from "node:path";
import {Doc, doc, Failure, identifier, str} from "./model";
import {hash, Installation} from "./runtime";

export const kinds = ["board","batch","workflow","session","transfer","relay","test","draft","exec","inspect","agent","job","extension","password"] as const;
export type Kind = typeof kinds[number];
export interface Entry {
    id: string; kind: Kind; label: string; created: number; key: string;
    state?: string; resource?: string; target?: string;
    account?: {endpoint:string; reviewedRevision:string};
}

export function lookup(e: Pick<Entry,"kind"|"id"|"target">): string[] {
    const id = identifier(e.id);
    switch (e.kind) {
        case "batch": case "board": return ["verify","resume","--request-id",id,"--wait","0"];
        case "workflow": return ["workflow","request-get",identifier(e.target),"--request-id",id];
        case "test": return ["test","request-get","--target",e.target ?? "","--request-id",id];
        case "password": return ["target","password","status",e.target ?? "","--request-id",id];
        case "relay": return ["file","request-get",id];
        case "inspect": return ["target","inspect-request",e.target ?? "",id];
        case "extension": return ["extension","get",id];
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

function intentKey(kind: Kind, intent: string[]): string {
    return hash(JSON.stringify([kind,...intent]));
}

function samePasswordRequest(entry: Entry, result: Doc): boolean {
    const account = entry.account;
    return entry.kind === "password" && !!account && !!entry.target && !!account.reviewedRevision &&
        result.request_id === entry.id && result.name === entry.target && result.endpoint === account.endpoint &&
        result.reviewed_revision === account.reviewedRevision;
}

export function passwordFinal(entry: Entry, result: Doc): boolean {
    return samePasswordRequest(entry,result) &&
        (result.state === "not_applied" || (result.state === "succeeded" && typeof result.revision === "string" && result.revision.length > 0));
}

export function passwordUncertain(entry: Entry, result: Doc): boolean {
    if (result.state === "not_found") return entry.kind === "password" && !!entry.account &&
        result.request_id === entry.id && result.name === entry.target && !result.endpoint && !result.reviewed_revision;
    return result.state === "unknown" && samePasswordRequest(entry,result);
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
    private async pending(lock: string): Promise<{entry:Entry; file:string} | undefined> {
        let file = lock;
        try {
            const names = await readdir(path.join(this.directory,lock));
            if (names.length!==1 || !/^vs-[0-9a-f-]{36}\.json$/.test(names[0]!)) return;
            file = path.join(lock,names[0]!);
        } catch (error) {
            // Development versions stored a single flat locator.
            if ((error as NodeJS.ErrnoException).code!=="ENOTDIR") return;
        }
        const entry = await this.read(file);
        if (entry && lock===entry.key+".pending" && (file===lock || file===path.join(lock,entry.id+".json")))
            return {entry,file};
        return;
    }
    async pendingPassword(name: string, generation: string, endpoint: string): Promise<Entry | undefined> {
        const lock = intentKey("password",[name,generation,endpoint])+".pending";
        const entry = (await this.pending(lock))?.entry;
        if (entry && (entry.kind !== "password" || entry.target !== name || entry.account?.endpoint !== endpoint))
            throw new Failure("wrong_receipt","本机待核对的密码记录与设备不符。");
        return entry;
    }
    async begin(kind: Kind, label: string, intent: string[], target?: string, account?: Entry["account"]): Promise<Entry> {
        const key = intentKey(kind,intent);
        const entry = {id:"vs-" + randomUUID(), kind, label, created:Date.now()/1000, key, target, ...(account ? {account} : {})};
        const lock = key+".pending", destination = path.join(this.directory,lock);
        const staging = entry.id+".preparing", source = path.join(this.directory,staging);
        const file = path.join(staging,entry.id+".json");
        let created = false;
        try {
            await mkdir(this.directory,{recursive:true,mode:0o700});
            await mkdir(source,{mode:0o700});
            created = true;
            await this.write(file,entry);
            // Publish an already populated directory. Rename cannot replace
            // another non-empty directory. An empty one is an interrupted
            // cleanup after a final receipt, never a new submission.
            await rmdir(destination).catch(()=>{});
            await rename(source,destination);
        } catch {
            if (created) {
                await unlink(path.join(this.directory,file)).catch(()=>{});
                await rmdir(source).catch(()=>{});
            }
            const prior = (await this.pending(lock))?.entry;
            throw new Failure("unresolved", prior ? "该操作尚待核实。请按原请求号找回 " + prior.id :
                "无法安全保存请求号，未提交。请检查扩展存储目录。", {request_id:prior?.id});
        }
        return entry;
    }
    async settle(entry: Entry, result: Doc): Promise<void> {
        if (entry.kind === "password" && !passwordFinal(entry,result))
            throw new Failure("unknown","密码更新仍待核实，未重新提交。原请求号 "+entry.id,{request_id:entry.id});
        if (!outstanding(result)) await this.record(entry,result);
    }
    async rejectPassword(entry: Entry): Promise<void> {
        if (entry.kind === "password") await this.record(entry,{state:"rejected"});
    }
    async preserveUnknownPassword(entry: Entry, result: Doc): Promise<void> {
        if (!passwordUncertain(entry,result)) throw new Failure("wrong_receipt","无法核对原密码请求。");
        await this.record(entry,{state:"unknown"});
    }
    // Only the extension review page can acknowledge a final unknown outcome.
    // Preserve the real state, never release an unrelated task or a replacement request.
    async preserveUnknownExtension(entry: Entry, result: Doc): Promise<void> {
        if (entry.kind !== "extension" || result.state !== "unknown" || result.request_id !== entry.id) {
            throw new Failure("wrong_receipt","无法核对扩展的原请求。");
        }
        await this.record(entry,result);
    }
    private async record(entry: Entry, result: Doc): Promise<void> {
        const lock = entry.key + ".pending";
        const prior = await this.pending(lock);
        if (!prior || prior.entry.id !== entry.id || prior.entry.kind !== entry.kind) return;
        const final = entry.id + ".json";
        const existing = await this.read(final);
        if (existing && (existing.id!==entry.id || existing.key!==entry.key || !existing.state))
            throw new Failure("wrong_receipt","本机记录与原请求号不符。");
        if (!existing) {
            const receipt = {...prior.entry, resource:str(result.id ?? result.run_id ?? result.operation_id),
                state:str(result.state) || "recorded"};
            const temporary = entry.id+"."+randomUUID()+".partial";
            await this.write(temporary,receipt);
            try { await rename(path.join(this.directory,temporary),path.join(this.directory,final)); }
            catch (error) {
                const other = await this.read(final);
                if (other?.id!==entry.id || other.key!==entry.key || !other.state) throw error;
                await unlink(path.join(this.directory,temporary));
            }
        }
        // Also finish an interrupted settlement. The filename contains the
        // request ID, so a late second window cannot erase a newer request.
        try { await unlink(path.join(this.directory,prior.file)); }
        catch (error) {
            if ((error as NodeJS.ErrnoException).code!=="ENOENT" &&
                (await this.pending(lock))?.entry.id===entry.id) throw error;
        }
        if (prior.file!==lock) await rmdir(path.join(this.directory,lock)).catch(()=>{});
    }
    async list(pendingOnly = false): Promise<Entry[]> {
        let files: string[];
        try { files = await readdir(this.directory); } catch { return []; }
        const found = new Map<string,Entry>();
        const names = files.filter(f=>/^[a-f0-9]{64}\.pending$/.test(f) ||
            (!pendingOnly && /^vs-[0-9a-f-]{36}\.json$/.test(f)));
        for (let i=0;i<names.length;i+=16) {
            const rows = await Promise.all(names.slice(i,i+16).map(async f=>f.endsWith(".pending") ?
                (await this.pending(f))?.entry : this.read(f)));
            for (const entry of rows) if (entry && (!found.has(entry.id) || !entry.state)) found.set(entry.id,entry);
        }
        return [...found.values()].sort((a,b) => b.created - a.created);
    }
}
