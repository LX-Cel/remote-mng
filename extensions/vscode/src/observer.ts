import {prefix} from "./release";
import * as vscode from "vscode";
import {randomBytes} from "node:crypto";
import {doc, Doc, errorMessage, Failure, identifier, integer, owner, str} from "./model";
import {EditorPipe} from "./pipe";
import {Scope} from "./scope";
import {localTerminalResources, terminalHtml} from "./terminalView";
import {guard, nonce} from "./ui";

interface Source { scope:Scope; session:Doc; id:string }

/** A separate unpaired reader. Never share a writer token, pair, claim or dispatch an input from the panel. */
export class Observer implements vscode.WebviewViewProvider, vscode.Disposable {
    private view?:vscode.WebviewView;
    private source?:Source;
    private reader?:vscode.Disposable;
    private generation = 0;

    async open(scope:Scope, sessionId:string):Promise<void> {
        const id = identifier(sessionId), generation = ++this.generation;
        const session = await scope.runtime.get(["session","get",id]);
        scope.active();
        if (generation!==this.generation) return;
        if (session.id!==id || !session.target) throw new Failure("wrong_session","终端记录已变化。");
        const source = this.source = {scope,session,id};
        scope.disposables.push({dispose:()=>{ if (this.source===source) this.stop(); }});
        await vscode.commands.executeCommand("setContext",prefix + "observing",true);
        if (source!==this.source) return;
        if (this.view) { this.render(this.view,source); this.view.show(true); }
        else await vscode.commands.executeCommand(prefix + "observer.focus");
    }
    dispose():void { this.stop(); }
    private stop():void {
        this.generation++;
        this.source = undefined;
        this.reader?.dispose();
        this.reader = undefined;
        if (this.view) this.view.webview.html = "";
        void vscode.commands.executeCommand("setContext",prefix + "observing",false);
    }
    resolveWebviewView(view:vscode.WebviewView):void {
        this.view = view;
        view.onDidDispose(()=>{
            if (view!==this.view) return;
            this.view = undefined;
            this.reader?.dispose();
            this.reader = undefined;
        });
        if (this.source) this.render(view,this.source);
    }
    private render(view:vscode.WebviewView,source:Source):void {
        this.reader?.dispose();
        const {scope:s,session,id} = source, w = view.webview, key = nonce();
        w.options = {enableScripts:true,enableCommandUris:false,localResourceRoots:localTerminalResources(s)};
        let pipe:EditorPipe | undefined, ready = false, reading = false, done = false;
        let cursor = 0, after = 0, stopped = false, epoch = 0, caughtUp = false;
        let pending:{frame:string; cursor:number; after:number; done:boolean; eof:boolean} | undefined;
        const pause = () => {
            epoch++;
            pipe?.close(false);
            pipe = undefined;
            reading = false;
        };
        const lost = (error:unknown) => {
            pause();
            done = true;
            if (!stopped) void w.postMessage({type:"lost",message:errorMessage(error)});
        };
        const follow = async () => {
            if (!view.visible || !ready || reading || pending || done || stopped || this.source!==source) return;
            const current = epoch;
            reading = true;
            try {
                s.active();
                if (s.runtime.editor && session.state==="open" && !pipe) {
                    const child = await s.runtime.pipe(id,randomBytes(8).toString("hex"));
                    if (current!==epoch) { child.stdin.end(); return; }
                    pipe = new EditorPipe(child,error=>{ if (epoch===current) lost(error); });
                }
                const result = pipe ? await pipe.call("observe",{offset:cursor,after_event:after,wait:caughtUp ? 2 : 0}) :
                    await s.runtime.get(["session","observe",id,"--offset",str(cursor),"--after-event",str(after),"--wait",caughtUp ? "3" : "0"]);
                if (epoch!==current) return;
                const actual = doc(result.session), page = doc(result.output);
                const next = integer(page.next_offset,-1), event = integer(result.next_event,-1);
                if (actual.id!==id || actual.target!==session.target || next<cursor || event<after ||
                    (page.offset!==cursor && !page.gap)) throw new Failure("cursor_changed","终端记录不连续，已停止观察。");
                const live = actual.state==="open" && !actual.disconnect;
                pending = {frame:nonce(),cursor:next,after:event,done:!live && !!page.eof,eof:!!page.eof};
                void w.postMessage({type:"output",frame:pending.frame,page,live,writer:owner(actual),
                    framed:doc(actual.shell).protocol==="posix-framed-v1"});
            } catch (error) { if (epoch===current) lost(error); }
            finally { if (epoch===current) reading = false; }
        };
        const listener = w.onDidReceiveMessage(raw=>{
            const m = doc(raw);
            if (this.source!==source || stopped || m.key!==key) return;
            if (m.type==="ready") { ready = true; void follow(); return; }
            if (m.type==="drawn" && pending && pending.frame===m.frame) {
                cursor = pending.cursor; after = pending.after; caughtUp = pending.eof;
                done ||= pending.done;
                pending = undefined;
                if (done) pause(); else void follow();
                return;
            }
            if (!view.visible) return;
            if (m.type==="stop") {
                // Hiding the active container first avoids activating an unrelated integrated shell.
                void guard(async()=>{
                    await vscode.commands.executeCommand("workbench.action.closePanel");
                    if (source===this.source) this.stop();
                });
            }
            else if (m.type==="open") void guard(()=>{ s.active(); return s.nav.open("terminal",{id}); });
        });
        const visibility = view.onDidChangeVisibility(()=>{ if (view.visible) void follow(); else pause(); });
        this.reader = {dispose:()=>{ stopped = true; pause(); listener.dispose(); visibility.dispose(); }};
        w.html = terminalHtml(w,s,session,true,key);
    }
}
