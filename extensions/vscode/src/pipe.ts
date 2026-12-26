import {ChildProcessWithoutNullStreams} from "node:child_process";
import {Doc, doc, display, Failure, integer, isDoc, str} from "./model";

interface Pending {
    accept: (value: Doc) => void;
    reject: (err: Failure) => void;
    timer: NodeJS.Timeout;
}

/** Exactly one manager connection per panel. No automatic retry or replay. */
export class EditorPipe {
    private pending = new Map<number, Pending>();
    private seq = 0;
    private buffer = "";
    private stopped = false;
    private pairedAt = 0;
    pairing: Doc = {};
    readonly ready: Promise<Doc>;
    constructor(private readonly child: ChildProcessWithoutNullStreams, private readonly lost: (error: Failure) => void) {
        this.ready = this.expect(0,15000);
        child.stdout.setEncoding("utf8");
        child.stdout.on("data",(chunk: string) => this.receive(chunk));
        child.stdin.on("error",() => this.close());
        child.once("error",() => this.close());
        child.once("close",() => this.close());
        if (child.exitCode !== null) this.close();
    }

    private expect(seq: number, ms: number): Promise<Doc> {
        return new Promise((accept,reject) => {
            const timer = setTimeout(() => this.close(),ms);
            this.pending.set(seq,{accept,reject,timer});
        });
    }

    private receive(chunk: string): void {
        this.buffer += chunk;
        if (this.buffer.length > 5*1024*1024) { this.close(); return; }
        while (!this.stopped) {
            const end = this.buffer.indexOf("\n");
            if (end < 0) break;
            const line = this.buffer.slice(0,end);
            this.buffer = this.buffer.slice(end+1);
            let m: Doc;
            try { m = doc(JSON.parse(line)); } catch { this.close(); return; }
            const seq = m.ready === 1 ? 0 : integer(m.seq,-1);
            const task = this.pending.get(seq);
            if (!task) { this.close(); return; }
            this.pending.delete(seq);
            clearTimeout(task.timer);
            if (seq >= this.pairedAt && isDoc(m.pairing)) {
                this.pairedAt = seq;
                this.pairing = m.pairing;
            }
            if (isDoc(m.error)) task.reject(new Failure(str(m.error.code,"editor_error"),
                display(m.error.message,"请核对原终端。"),doc(m.error.details)));
            else if (seq === 0 || isDoc(m.result)) task.accept(seq === 0 ? m : doc(m.result));
            else { task.reject(new Failure("invalid_response","人工通道回执格式无效。")); this.close(); }
        }
    }
    async call(action: string, params: Doc = {}): Promise<Doc> {
        await this.ready;
        if (this.stopped) throw new Failure("editor_unavailable","通道已关闭。");
        const seq = ++this.seq;
        const response = this.expect(seq,30000);
        this.child.stdin.write(JSON.stringify({seq,action,params}) + "\n");
        return response;
    }
    close(notify = true): void {
        if (this.stopped) return;
        this.stopped = true;
        this.buffer = "";
        this.child.stdin.end();
        const timer = setTimeout(() => { if (this.child.exitCode === null) this.child.kill(); },1500);
        timer.unref();
        this.child.once("close",() => clearTimeout(timer));
        const failure = new Failure("editor_unavailable","通道已关闭。");
        for (const item of this.pending.values()) { clearTimeout(item.timer); item.reject(failure); }
        this.pending.clear();
        if (notify) this.lost(failure);
    }
}
