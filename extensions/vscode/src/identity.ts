import {Entry, lookup, passwordFinal, passwordUncertain} from "./journal";
import {Doc, doc, Failure, identifier, required, rows, str, strs} from "./model";
import {binding, Scope} from "./scope";
import {ask, choice, confirm, pick} from "./ui";
import * as vscode from "vscode";

/** Mirror the transport defaults for display. Only the manager establishes a route. */
export function fileRoute(cfg: Doc): Doc {
    const separate = cfg.protocol === "telnet" || cfg.login_flow || (Array.isArray(cfg.login_steps) && cfg.login_steps.length);
    const base = separate ? {username:cfg.username} : {host:cfg.host,username:cfg.username,port:cfg.port,jump:cfg.jump};
    return {...base,...doc(cfg.transfer),protocol:"ssh"};
}

/** A plain, rejected SSH handshake or an explicit inspection can ask for a key.
 * Never use this path on an ambiguous outcome, a write or an unrelated channel. */
export function rejectedRoute(error: unknown, target: Doc, file = false): string | undefined {
    if (!(error instanceof Failure) || !["host_key_untrusted","host_key_changed","host_key_mismatch"].includes(error.code)) return;
    const diagnostic = doc(error.details.diagnostic);
    if (!file && error.details.open_outcome !== "not_started") return;
    const route = str(diagnostic.route,str(error.details.route,"target"));
    const cfg = doc(target.config);
    if (file && cfg.transfer) {
        if (["jump","transfer.jump"].includes(route) && fileRoute(cfg).jump) return "transfer.jump";
        if (["target","transfer"].includes(route)) return "transfer";
        return;
    }
    if (cfg.protocol !== "telnet" && (route === "target" || (route === "jump" && cfg.jump))) return route;
    return;
}

export async function verifyKey(s: Scope, t: Doc, requested?: string, repaired = new Set<string>()): Promise<Doc | undefined> {
    const cfg = doc(t.config), transfer = fileRoute(cfg);
    const choices = [];
    if (cfg.protocol !== "telnet") choices.push(choice("终端主机","target",str(cfg.host)));
    if (cfg.protocol !== "telnet" && cfg.jump) choices.push(choice("终端跳板机","jump",str(doc(cfg.jump).host)));
    if (cfg.transfer) choices.push(choice("文件通道","transfer",str(transfer.host,str(cfg.host))));
    if (cfg.transfer && transfer.jump) choices.push(choice("文件跳板机","transfer.jump",str(doc(transfer.jump).host)));
    const route = requested ?? (choices.length === 1 ? choices[0]!.value : await pick("核对 SSH 指纹",choices));
    if (!route || !choices.some(c => c.value === route)) return;
    const name = required(t.name,"设备");
    let probe: Doc;
    try {
        probe = await s.runtime.get(["target","hostkey","probe",name,"--route",route,...binding(t)]);
    } catch (error) {
        // A missing known-hosts file is detected before the first connection.
        // Probe only a configured hop rejected by this particular read.
        const hop = route === "target" ? "jump" : route === "transfer" ? "transfer.jump" : "";
        if (!hop || repaired.has(hop) || !choices.some(c => c.value === hop) ||
            !(error instanceof Failure) || error.code !== "host_key_untrusted" ||
            doc(error.details.diagnostic).route !== "jump") throw error;
        const next = await verifyKey(s,t,hop,repaired);
        if (requested || !next) return next;
        return verifyKey(s,next,route,repaired);
    }
    if (probe.name !== name || probe.route !== route || probe.revision !== t.revision ||
        probe.target_generation !== t.target_generation || probe.target_config_fingerprint !== t.target_config_fingerprint)
        throw new Failure("target_binding_changed","连接已变化，停止核验。");
    repaired.add(route);
    const host = required(probe.host,"地址")+":"+str(probe.port);
    if (probe.identity_state === "revoked") throw new Failure("host_key_revoked","此端点的公钥已撤销，连接已停止。");
    if (probe.identity_state === "verified" && probe.trusted === true) {
        if (requested) return t;
        void vscode.window.showInformationMessage(host+" 的主机身份已验证。");
        return;
    }
    const mark = required(probe.fingerprint,"主机指纹");
    const old = strs(probe.previous_fingerprints);
    const changed = probe.identity_state === "changed" || old.length > 0;
    const endpoint = choices.find(c => c.value === route)!.label;
    const fingerprint = await ask((changed ? "密钥已变化 · " : "首次连接 · ")+endpoint+" · "+host+" · "+mark,
        "输入从管理员或设备控制台核对的 SHA256 指纹。"+(changed ? "接下来确认替换。" : "按回车信任此端点并继续。"),
        "",v => v.trim() !== mark ? "与设备提供的指纹不一致。" : undefined);
    if (!fingerprint) return;
    if (mark !== fingerprint.trim()) throw new Failure("fingerprint_mismatch","指纹不一致，未建立信任。");
    if (changed && !await confirm("替换 "+host+" 的已信任密钥？",
        [endpoint,mark,...old.map(o => "原指纹 "+o),"仅替换此通道的身份记录。"].join("\n"),"替换指纹并继续")) return;
    const args = ["target","hostkey","trust",identifier(probe.probe_id),"--fingerprint",mark,
        "--revision",required(probe.revision,"配置修订"),"--confirm",...(changed ? ["--replace"] : [])];
    s.active();
    const plan = await s.runtime.get(args);
    if (plan.dry_run !== true || plan.revision !== probe.revision || plan.fingerprint !== mark || plan.name !== name)
        throw new Failure("wrong_receipt","核验结果不一致，未保存身份。");
    s.active();
    const saved = await s.runtime.submit([...args,"--apply"]);
    s.nav.refresh();
    if (!saved.trusted || saved.name !== name || saved.fingerprint !== mark || saved.target_generation !== t.target_generation ||
        !saved.target_config_fingerprint) throw new Failure("wrong_receipt","回执与核验设备不一致，已停止。");
    const latest = await s.checked({name,reviewed:saved});
    if (latest && latest.revision === saved.revision) return latest;
    throw new Failure("target_binding_changed","连接配置已变化，已停止。");
}

async function readyVault(s:Scope, state:Doc):Promise<boolean> {
    if (state.state==="ready" || state.state==="unconfigured" && state.automatic_unlock) return true;
    if (state.state!=="locked" && state.state!=="unconfigured")
        throw new Failure("credential_store_unavailable","本机密码保护暂不可用，已保留原配置。");
    const setup=state.state==="unconfigured";
    const args=["vault",setup?"setup":"unlock"];
    let input;
    if (state.requires_passphrase) {
        const options={password:true,ignoreFocusOut:true,
            validateInput:(v:string)=>v.length<8 || v.length>1024 || /[\r\n\0]/.test(v) ? "请输入 8 到 1024 个字符。" : undefined};
        const phrase=await vscode.window.showInputBox({...options,title:setup?"设置本机凭据库密码":"解锁已保存的密码",
            prompt:s.title+(setup?" · 用于保护此账户的设备密码，请妥善保管。":" · 解锁后继续刚才的操作。")});
        if (!phrase) return false;
        if (setup && (await vscode.window.showInputBox({...options,title:"再次输入凭据库密码",
            validateInput:v=>v===phrase?undefined:"两次输入不同。"}))!==phrase) return false;
        input=phrase+"\n";
        args.push("--stdin");
    }
    s.active();
    const result=await s.runtime.submit(args,{input});
    return result.state==="ready" || doc(result.vault).state==="ready";
}

function passwordAccount(cfg:Doc,endpoint:string):Doc {
    if (endpoint==="login") return cfg;
    if (endpoint==="transfer") return fileRoute(cfg);
    return endpoint==="transfer.jump" ? doc(doc(cfg.transfer).jump) : doc(cfg[endpoint]);
}

async function checkPassword(s:Scope,t:Doc,entry:Entry,response?:Doc):Promise<Doc|undefined> {
    s.active();
    const result=response && passwordFinal(entry,response) ? response :
        await s.runtime.get(lookup(entry)).catch(():Doc=>({}));
    if (passwordUncertain(entry,result)) {
        await s.nav.entry(entry,result);
        return;
    }
    await s.journal.settle(entry,result);
    s.active();
    s.nav.refresh();
    if (result.state==="not_applied") throw new Failure("not_applied","上次更新未生效，请重新填写密码。");
    const current=await s.target(entry.target);
    if (!current || current.target_generation!==t.target_generation || current.revision!==result.revision)
        throw new Failure("target_binding_changed","密码已保存，连接配置已变化，未继续连接。");
    return current;
}

export function temporaryLogin(t:Doc):boolean {
    const ref=str(doc(t.config).password_ref);
    return ref.startsWith("memory:") && rows(doc(t.authentication).references)
        .some(item=>item.reference===ref && item.storage==="memory" && item.available===true);
}

/** Recover before requesting a secret. No secret or secret-derived value goes to the journal. */
export async function updatePassword(s:Scope,t:Doc,endpoint:string,repair=false):Promise<Doc|undefined> {
    const cfg=doc(t.config), route=passwordAccount(cfg,endpoint);
    const name=required(t.name,"设备"), generation=required(t.target_generation,"设备代次");
    const prior=await s.journal.pendingPassword(name,generation,endpoint);
    if (prior) return checkPassword(s,t,prior);
    const reviewedRevision=required(t.revision,"配置修订"), reviewed=binding(t);
    const address=[str(route.username),route.host||cfg.host].filter(Boolean).join("@");
    const port=route.port || (route.protocol==="telnet"?23:22);
    const kind=endpoint==="login"?"登录":endpoint==="transfer"?"文件账号":endpoint==="transfer.jump"?"文件跳板机":"跳板机";
    const state=await s.runtime.get(["vault","status"]);
    if (!await readyVault(s,state)) return;
    const credentialRevision=str(t.credential_revision);
    const canRemember=!repair && endpoint==="login" && temporaryLogin(t) && Boolean(credentialRevision);
    const prompt=canRemember ? "留空按 Enter 记住当前密码，输入新密码将替换它。在 "+s.title+" 加密保存。" :
        "按 Enter 在 "+s.title+" 加密保存并替换此账号原密码。";
    const secret=await vscode.window.showInputBox({title:kind+"密码 · "+address+":"+port,password:true,
        ignoreFocusOut:true,prompt});
    if (secret===undefined || (!secret && !canRemember)) return;
    if (/[\r\n\0]/.test(secret)) throw new Failure("invalid_secret","仅支持单行口令。");
    s.active();
    const entry=await s.journal.begin("password","更新"+kind+"密码 · "+name,
        [name,generation,endpoint],name,{endpoint,reviewedRevision});
    let result:Doc|undefined, submitted=false;
    try {
        s.active();
        submitted=true;
        const receipt=[...reviewed,"--revision",reviewedRevision,"--request-id",entry.id];
        result=secret ? await s.runtime.submit(["target","password","set",name,"--endpoint",endpoint,"--stdin",...receipt],
            {input:secret+"\n"}) : await s.runtime.submit(["target","password","remember",name,"--apply",
                "--credential-revision",credentialRevision,...receipt]);
    } catch(error) {
        const receipt=error instanceof Failure ? doc(error.details.receipt) : {};
        if (passwordFinal(entry,receipt)) result=receipt;
        else if (!submitted || error instanceof Failure && (error.details.business_input==="not_sent" ||
            !error.details.receipt && ["config_conflict","target_not_found","target_binding_changed","invalid_argument",
                "invalid_params","endpoint_not_configured","invalid_credential","credential_missing",
                "credential_store_unavailable","credential_locked",
                "vault_locked","vault_unavailable","vault_corrupt"].includes(error.code))) {
            await s.journal.rejectPassword(entry);
            throw error;
        }
    }
    return checkPassword(s,t,entry,result);
}

export async function recoverLogin(s:Scope,t:Doc,error:unknown,repaired:Set<string>,file=false):Promise<Doc|undefined> {
    if (!(error instanceof Failure) || (!file && error.details.open_outcome!=="not_started")) throw error;
    const route = rejectedRoute(error,t,file);
    if (route && !repaired.has(route)) return verifyKey(s,t,route,repaired);
    const cfg = doc(t.config);
    const hop = str(doc(error.details.diagnostic).route) || str(error.details.route) || "target";
    if (!["jump","target","transfer","transfer.jump"].includes(hop)) throw error;
    const jump=hop==="jump" || hop==="transfer.jump";
    if (file && jump && !fileRoute(cfg).jump) throw error;
    const endpoint=jump?(file && doc(cfg.transfer).jump ? "transfer.jump":"jump"):file && cfg.transfer?"transfer":"login";
    const account=endpoint==="transfer" ? {...cfg,...fileRoute(cfg),login_flow:null,login_steps:null} : passwordAccount(cfg,endpoint);
    if (account.protocol==="telnet" || jump && !account.host) throw error;
    const locked=["credential_locked","vault_locked"].includes(error.code);
    const key=locked ? "unlock" : "auth."+endpoint;
    if (repaired.has(key)) throw error;
    repaired.add(key);
    if (locked) {
        if (!await readyVault(s,await s.runtime.get(["vault","status"]))) return;
        return s.checked({name:t.name,reviewed:t});
    }
    if (t.password_endpoints!==undefined && !strs(t.password_endpoints).includes(endpoint)) throw error;
    if (!["authentication_failed","credential_missing","login_required"].includes(error.code) || account.password_env ||
        account.passphrase_ref || account.passphrase_env || strs(account.client_keys).length || account.login_flow ||
        Array.isArray(account.login_steps) && account.login_steps.length) throw error;
    return updatePassword(s,t,endpoint,true);
}
