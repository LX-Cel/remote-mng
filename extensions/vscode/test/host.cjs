"use strict";
// A minimal workbench surface for boundary tests. Always run real-host checks separately.
const Module = require("node:module");
const path = require("node:path");

const origin = "http://127.0.0.1:42117";
class Uri {
  constructor(file,scheme="file",authority="") {
    this.fsPath = file;
    this.scheme = scheme;
    this.authority = authority;
  }
  static file(file) { return new Uri(file); }
  static joinPath(root,...items) { return new Uri(path.join(root.fsPath,...items),root.scheme,root.authority); }
  toString() { return this.scheme + "://" + this.authority + "/" + this.fsPath; }
}
const extension = Uri.file(path.resolve(__dirname,".."));
const panels = [];
function createWebviewPanel(viewType,title,position,options) {
  const closing = [],changing = [],outbox = [];
  const webview = {
    cspSource:origin, html:"",
    asWebviewUri(file) { return origin + "/" + path.relative(extension.fsPath,file.fsPath).replaceAll("\\","/"); },
    onDidReceiveMessage(handler) { this.receive = handler; return {dispose:()=>{ if(this.receive===handler)this.receive=undefined; }}; },
    async postMessage(m) { outbox.push(m); return true; }
  };
  const panel = {
    title,viewType,options,webview,outbox,active:true,visible:true,
    onDidDispose(handler) { closing.push(handler); },
    onDidChangeViewState(handler) { changing.push(handler); },
    onDidChangeVisibility(handler) { changing.push(handler); return {dispose:()=>{const i=changing.indexOf(handler); if(i>=0)changing.splice(i,1);}}; },
    show() { this.reveal(); },
    hide() { this.active = this.visible = false; changing.forEach(f => f()); },
    reveal() { this.active = this.visible = true; changing.forEach(f => f()); },
    dispose() { this.active = this.visible = false; closing.splice(0).forEach(f => f()); }
  };
  panels.push(panel);
  return panel;
}
const vscode = {
  env:{clipboard:{writeText:async()=>{}}},commands:{executeCommand:async()=>{}},
  TreeItem:class {constructor(label){this.label=label;}},
  TreeItemCollapsibleState:{Expanded:2,None:0},ThemeIcon:class {},
  extensions:{getExtension:()=>({packageJSON:require("../package.json")})},
  Uri,ProgressLocation:{Notification:1},ViewColumn:{Active:1},workspace:{isTrusted:true},
  window:{
    registerWebviewViewProvider:()=>({dispose(){}}),createWebviewPanel,withProgress:async(_opts,work)=>work({report(){}}),showWarningMessage:async()=>undefined,showQuickPick:async()=>undefined,
    showErrorMessage:async message=>{ throw new Error(message); }
  }
};
const original = Module._load;
Module._load = function(id,...args) {
  if (id === "vscode") return vscode;
  return original.call(this,id,...args);
};
function fixture() {
  return {extension,disposables:[],title:"回环 / 工程 A",active(){},
    journal:{directory:path.resolve(__dirname,"../../../.test-state/vscode/browser")},
    workflowPath:require("../dist/scope").Scope.prototype.workflowPath,
    runtime:{install:{host:{title:"回环"}},get:async()=>({id:"lab",target:"模拟终端",state:"open"})}};
}
module.exports = {panels,fixture,extension,origin,vscode};
