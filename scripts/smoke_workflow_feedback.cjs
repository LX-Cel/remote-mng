"use strict";

const assert = require("node:assert/strict");
const {randomUUID} = require("node:crypto");
const fs = require("node:fs/promises");
const path = require("node:path");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");

let browser, captureFailure, stage = "启动";

async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert(["localhost", "127.0.0.1", "[::1]"].includes(url.hostname));
  browser = await chromium.launch({headless:true, ...(process.env.RMG_CHROME_PATH ? {executablePath:process.env.RMG_CHROME_PATH} : {})});
  const page = await browser.newPage();
  page.setDefaultTimeout(12000);
  await page.route("**/*", route => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
  await page.goto(url.href);
  captureFailure = observeFailure(page, "workflow-feedback");
  const errors = [];
  page.on("pageerror", e => errors.push(e.name));
  const panel = page.locator("#workflow-space");
  const button = name => panel.getByRole("button", {name, exact:true});
  const call = (action, body) => page.evaluate(({action, body}) =>
    window.rmgDashboard.api("workflows/" + action, "POST", body), {action, body});

  async function openFlow(id) {
    await page.goto(url.href);
    await page.locator('[data-view="operations"]').click();
    await panel.locator('[data-wf-use="' + id + '"]').click();
  }
  async function launch(id) {
    await openFlow(id);
    await button("运行工作流").click();
    await button("确认并运行").click();
  }
  async function save(name, roles, steps, bindings) {
    const definition = {format:"remote-mng.workflow", version:2, name, roles, steps, requires:[], description:""};
    const saved = await call("save", {definition, request_id:randomUUID()});
    return call("bind", {id:saved.id, revision:saved.revision, bindings});
  }
  const latest = async id => {
    const {runs} = await call("runs", {id});
    return call("status", {run_id:runs[0].id});
  };
  const received = process.env.RMG_WORKFLOW_RECEIVED;
  const counts = async () => JSON.parse(await fs.readFile(process.env.RMG_WORKFLOW_LEDGER, "utf8"));
  const step = (id, kind, role, needs, other) => ({id, kind, role, label:id, needs, when:"success", ...other});
  const deploy = await save("双机恢复", [
    {key:"dev", kind:"device", label:"开发机"}, {key:"lab", kind:"device", label:"测试机"},
  ], [
    step("build", "remote", "dev", [], {label:"编译安装包", action:"build-ctp", produces:"/opt/ctp.tgz"}),
    step("send", "transfer", "lab", ["build"], {label:"传包到测试机", from_role:"dev", source:"{{steps.build.output}}", destination_dir:"/drop"}),
    step("unpack", "remote", "lab", ["send"], {label:"解压安装包", action:"unpack-ctp"}),
    step("load", "remote", "lab", ["unpack"], {label:"启动 CTP", action:"load-ctp"}),
  ], {dev:"compiler", lab:"receiver"});
  stage = "传输同名冲突，核对目标内容及停步位置";
  await launch(deploy.id);
  const conflict = panel.locator('[data-wf-diagnostic="send"]');
  await conflict.waitFor();
  const message = await conflict.innerText();
  for (const text of ["compiler", "receiver", "/drop/ctp.tgz"]) assert(message.includes(text), message);
  assert.equal(await fs.readFile(received,"utf8"), "previous package");
  const original = await latest(deploy.id);
  assert.equal(original.steps[1].state, "failed");
  assert.deepEqual(await counts(), [["compiler", "build-ctp"]]);

  stage = "处理冲突后重试，解压失败禁止启动";
  await fs.unlink(received);
  await panel.locator('[data-wf-retry="send"]').click();
  await page.locator("#action-confirm").click();
  const unpack = panel.locator('[data-wf-diagnostic="unpack"]');
  await unpack.waitFor();
  assert((await unpack.innerText()).includes("archive header is invalid"));
  if (process.env.RMG_WORKFLOW_SCREENSHOTS) {
    await fs.mkdir(process.env.RMG_WORKFLOW_SCREENSHOTS,{recursive:true});
    await panel.screenshot({path:path.join(process.env.RMG_WORKFLOW_SCREENSHOTS,"unpack-failed.png")});
  }
  assert((await latest(deploy.id)).steps[3].state === "skipped");
  assert.deepEqual(await counts(), [["compiler","build-ctp"], ["receiver","publish /drop/ctp.tgz"], ["receiver","unpack-ctp"]]);

  stage = "从失败处编辑命令，新修订不能套用旧重试";
  await panel.locator('[data-wf-edit-step="unpack"]').click();
  await panel.getByRole("textbox", {name:"命令", exact:true}).fill("unpack-fixed");
  await button("保存工作流").click();
  await button("运行工作流").waitFor();
  await button("查看运行记录").click();
  await button("查看").click();
  await panel.locator("[data-wf-restart]").waitFor();
  assert.equal(await panel.locator("[data-wf-retry]").count(), 0);
  const past = await call("status", {run_id:original.id});
  assert(past.revision_changed && !past.retryable_step);
  assert.equal(past.definition.steps[2].action, "unpack-ctp");
  await panel.locator("[data-wf-restart]").click();
  await button("确认并运行").waitFor();
  assert((await panel.locator(".wf-run-preview").innerText()).includes("unpack-fixed"));
  assert.equal((await call("runs", {id:deploy.id})).total, 1);
  await fs.unlink(received);
  await button("确认并运行").click();
  await panel.locator(".wf-run > p").filter({hasText:"已完成"}).waitFor();
  assert.equal((await latest(deploy.id)).state, "succeeded");

  stage = "目标已写入但 SFTP 回执丢失，只核对原请求";
  await fs.unlink(received);
  await fs.writeFile(process.env.RMG_WORKFLOW_DROP_ACK, "drop once");
  await launch(deploy.id);
  await panel.locator('[data-wf-inspect="send"]').waitFor();
  const uncertain = await latest(deploy.id);
  assert.equal(uncertain.state, "unknown");
  assert.equal(await panel.locator("[data-wf-retry]").count(), 0);
  await panel.locator('[data-wf-inspect="send"]').click();
  await page.getByText("已核对原请求，工作流的最终结果仍待核实。",{exact:true}).waitFor();
  await button("查看上传记录").click();
  await panel.locator('[data-wf-diagnostic="send"]').getByText("传输编号与校验记录",{exact:true}).waitFor();
  const found = await call("request-get", {id:deploy.id, request_id:uncertain.request_id});
  assert.equal(found.id, uncertain.id);
  assert(/^build-/.test(await fs.readFile(received,"utf8")));
  const commands = await counts();
  assert.equal(commands.filter(([,c]) => c === "build-ctp").length, 3);
  assert.equal(commands.filter(([,c]) => c === "publish /drop/ctp.tgz").length, 3);
  assert.equal(commands.filter(([,c]) => c === "load-ctp").length, 1);

  stage = "长编译错误不打开详情即可定位，并能跨页搜索原日志";
  const project = path.join(process.env.RMG_SMOKE_HOME, "compile-project");
  await fs.mkdir(project);
  await fs.writeFile(path.join(project, "compile.cjs"), [
    "const err='fatal: sdk.ready missing\\n';",
    "const pad=65533-Buffer.byteLength(err);",
    "process.stderr.write(err + 'warn\\n'.repeat(Math.floor(pad/5)) + ' '.repeat(pad%5) + '包校验 retained-diagnostic-in-middle\\n' + 'more\\n'.repeat(16000) + 'final-build-line\\n');",
    "process.exitCode=23;",
  ].join("\n"));
  const build = await save("长编译日志", [{key:"p", kind:"workspace", label:"构建项目"}], [
    step("compile", "local", "p", [], {action:"echo start\nnode compile.cjs", command_mode:"checked"}),
    step("after", "local", "p", ["compile"], {action:"echo later"}),
  ], {p:project});
  await launch(build.id);
  const diagnostic = panel.locator('[data-wf-diagnostic="compile"]');
  await diagnostic.waitFor();
  const visible = await diagnostic.innerText();
  for (const value of ["sdk.ready missing", "node compile.cjs", "23", project]) assert(visible.includes(value), visible);
  await panel.locator('[data-wf-log="compile"]').click();
  const streams = panel.getByLabel("日志来源");
  await streams.selectOption("stderr");
  await panel.locator("[data-wf-log-first]").click();
  await panel.locator("[data-wf-log-output]").filter({hasText:"sdk.ready missing"}).waitFor();
  await panel.locator("[data-wf-log-last]").click();
  await panel.locator("[data-wf-log-output]").filter({hasText:"final-build-line"}).waitFor();
  const query = panel.locator("[data-wf-log-query]");
  await query.fill("包校验 retained-diagnostic-in-middle"); await query.press("Enter");
  await panel.locator("[data-wf-log-output] mark").filter({hasText:"包校验 retained-diagnostic-in-middle"}).waitFor();

  stage = "第一步工作目录填错，运行前直接回到具体输入框修正";
  const typo = await save("目录检查", [{key:"p", kind:"workspace", label:"开发项目"}], [
    step("here", "local", "p", [], {action:"echo here", cwd:"misspelled-dir"}),
  ], {p:project});
  await openFlow(typo.id);
  await button("运行工作流").click();
  await panel.locator('[data-wf-edit-step="here"]').click();
  const badCwd = panel.locator('[data-wf-field="cwd"][aria-invalid="true"]');
  await badCwd.waitFor();
  assert.equal(await badCwd.inputValue(), "misspelled-dir");
  assert(await badCwd.evaluate(node=>node===document.activeElement));
  assert.equal((await call("runs",{id:typo.id})).total,0);
  assert.deepEqual(errors, []);
  console.log("Workflow failure, logs, original receipts, rerun and device command counts verified.");
}

main().catch(async error => {
  if (captureFailure) await captureFailure();
  console.error(stage + ": " + String(error.message).replace(/token=[^&\s"']+/g,"token=<redacted>"));
  process.exitCode = 1;
}).finally(async () => { if (browser) await browser.close(); });
