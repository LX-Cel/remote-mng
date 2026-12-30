"use strict";

// Real manager, SSH/SFTP loopback devices and the managed test simulator from smoke_browser_ci.py.
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs/promises");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");

let stage = "启动";
async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert.equal(url.hostname, "127.0.0.1");
  const root = process.env.RMG_SMOKE_PROJECT;
  assert(path.isAbsolute(root));
  const filename = "template.tgz";
  await fs.writeFile(path.join(root, filename), "fixture", {flag:"wx"});
  const browser = await chromium.launch({headless:true,
    ...(process.env.RMG_CHROME_PATH ? {executablePath:process.env.RMG_CHROME_PATH} : {})});
  try {
    const page = await browser.newPage({viewport:{width:1280, height:900}});
    page.setDefaultTimeout(12000);
    const panel = page.locator("#workflow-space");
    const form = panel.locator("form.wf-template");
    const button = name => panel.getByRole("button", {name, exact:true});
    const control = name => form.locator('[data-wf-template-field="' + name + '"]');
    const pathNote = form.locator(".wf-template-path-note");
    const refresh = () => page.evaluate(()=>window.rmgDashboard.refreshWorkflows());
    const fill = (key, value) => control(key).fill(value);
    const choose = (key, value) => control(key).selectOption(value);
    const preview = panel.locator(".wf-run-preview");
    const dialog = page.locator("dialog.wf-run-picker[open]");
    const parameter = name => dialog.locator('[data-wf-test-param="' + name + '"]');
    const applyParameters = dialog.getByRole("button", {name:"应用参数", exact:true});
    const errors = [], writes = [];
    let runs = 0, reviewed, checked;
    page.on("pageerror", e => errors.push(e.name));
    await page.route("**/*", route => {
      const request = route.request(), address = new URL(request.url());
      if (address.origin !== url.origin) return route.abort();
      if (request.method() === "POST") {
        if (address.pathname === "/ui/api/workflows/save") writes.push(request.postDataJSON().definition);
        if (address.pathname === "/ui/api/workflows/run") runs++;
        if (address.pathname === "/ui/api/workflows/preflight") reviewed = request.postDataJSON().run_settings;
        if (address.pathname === "/ui/api/testing/preflight") checked = request.postDataJSON();
      }
      return route.continue();
    });
    async function layout() {
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    }
    async function capture(name) {
      if (!process.env.RMG_WORKFLOW_SCREENSHOTS) return;
      const directory = process.env.RMG_WORKFLOW_SCREENSHOTS;
      await fs.mkdir(directory, {recursive:true});
      const viewport = page.viewportSize();
      const height = Math.ceil((await form.boundingBox()).height) + 340;
      if (height > viewport.height) await page.setViewportSize({...viewport, height});
      await form.screenshot({path:path.join(directory, name + ".png"), animations:"disabled"});
      await page.setViewportSize(viewport);
    }
    async function create(label) {
      stage = label + " · 打开表单";
      if (page.viewportSize().width <= 700 && await button("全部任务").isVisible()) {
        await button("全部任务").click();
      }
      await button("添加任务").click();
      await panel.locator('[data-wf-template="command"] textarea:focus').waitFor();
      assert.equal(await panel.locator(".task-template:visible").count(),0);
      assert.deepEqual(await form.locator(".wf-template-actions button:visible").allTextContents(),["保存任务"]);
      assert.equal(await panel.locator("dialog[open]").count(),0);
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
      if(label!=="常用命令")await panel.getByLabel("任务类型").selectOption({label});
      await form.waitFor();
      const simple = ["常用命令", "后台作业"].includes(label);
      assert(await control(simple ? "action" : "name").evaluate(node => node === document.activeElement));
      if (label !== "后台作业") await fill("name", "示例 " + label);
    }
    async function review(expected) {
      stage += " · 预检";
      const before = runs;
      await layout();
      if (expected.length === 1 && expected[0] === "run" && await control("action").isVisible())
        await control("action").press("Control+Enter");
      else await button("保存任务").click();
      await button("确认并运行").waitFor();
      assert.equal(runs, before);
      const doc = writes.at(-1);
      assert.deepEqual(doc.steps.map(s => s.id), expected);
      doc.steps.forEach((step, i) => {
        assert.equal(step.when, "success");
        assert.deepEqual(step.needs, i ? [expected[i-1]] : []);
      });
      await layout();
      return doc;
    }
    async function run() {
      stage += " · 提交一次";
      const before = runs;
      await button("确认并运行").click();
      await panel.locator(".wf-run-status").filter({hasText:"已完成"}).waitFor();
      assert.equal(runs, before + 1);
    }
    async function selectTest(override = true) {
      await choose("board", "sim-ssh");
      await form.locator('[data-wf-field="test"]').selectOption("sim-prbs");
      if (override) await form.locator('[data-wf-test-param="duration"]').fill("0.08");
    }
    stage = "打开控制台";
    await page.goto(url.href);
    stage = "进入工作流";
    await page.locator('[data-view="operations"]').click();
    await create("编译并部署");
    stage = "编译、传包、解压、版本、测试及自动关联";
    await choose("dev", "compiler");
    await fill("buildDir", "/work/app");
    await fill("buildCmd", "./build.sh");
    await control("relativeOutput").check();
    await fill("output", "out/app-*.tgz");
    await choose("dest", "receiver");
    await fill("receive", "/drop");
    assert(await control("unpackDir").isHidden());
    await fill("loadDir", "app");
    await fill("loadCmd", "./load.sh");
    await control("verify").check();
    await fill("expected", "cat build-id");
    await fill("actual", "./version.sh");
    await control("test").check();
    await selectTest();
    assert(await pathNote.isVisible());
    assert.match(await pathNote.innerText(), /解压命令使用文件通道返回的实际包路径.*工作目录不会转换包路径.*Shell.*请勿直接运行.*编辑完整步骤/);
    stage = "设备和测试目录刷新保留原选择及参数";
    await refresh();
    assert.equal(await button("重新读取设备").count(),0);
    assert.equal(await control("dev").locator('option[value="compiler"]').count(), 1);
    assert.equal(await control("board").locator('option[value="sim-ssh"]').count(), 1);
    assert.equal(await control("dev").inputValue(), "compiler");
    assert.equal(await control("dest").inputValue(), "receiver");
    assert.equal(await control("board").inputValue(), "sim-ssh");
    assert.equal(await form.locator('[data-wf-test-param="duration"]').inputValue(), "0.08");
    await capture("template-build-deploy");
    const full = await review(["build","expected","ship","unpack","load","actual","test"]);
    const [build, expected, ship, unpack, load, actual, test] = full.steps;
    assert.equal(build.produces, "/work/app/out/app-*.tgz");
    assert.equal(ship.source, "{{steps.build.output}}");
    assert.equal(unpack.action, "tar -xf {{steps.ship.output}}");
    assert.equal(load.cwd, "/drop/app");
    assert.equal(actual.verify_version_from, expected.id);
    assert.equal(test.test, "sim-prbs");
    assert.equal(test.parameters.duration, 0.08);
    assert((await preview.innerText()).includes("TI RUN"));
    assert.deepEqual(full.path_links.find(l => l.target === "unpack.cwd"),
      {source:"ship.destination_dir", target:"unpack.cwd", suffix:""});
    assert.deepEqual(full.path_links.find(l => l.target === "load.cwd"),
      {source:"ship.destination_dir", target:"load.cwd", suffix:"app"});
    await button("取消运行").click();
    assert.equal(runs, 0);
    stage = "保留显式参数和未修改的目录默认值";
    await button("本次参数").click();
    assert.equal(await parameter("duration").inputValue(), "0.08");
    assert.equal(await parameter("outcome").inputValue(), JSON.stringify("pass"));
    await applyParameters.click();
    await dialog.waitFor({state:"hidden"});
    assert.equal(checked, undefined);
    assert.equal(await button("恢复默认").count(), 0);

    await create("远程编译");
    stage = "编译产物使用开发机绝对路径";
    await choose("dev", "compiler");
    await fill("buildDir", "/work/app");
    await fill("buildCmd", "./compile.sh");
    await fill("output", "/opt/app-*.tar.gz");
    await control("relativeOutput").check();
    await button("保存任务").click();
    assert.equal(await control("output").getAttribute("aria-invalid"), "true");
    assert.equal(writes.length, 1);
    await control("relativeOutput").uncheck();
    const compiled = await review(["build"]);
    assert.equal(compiled.steps[0].produces, "/opt/app-*.tar.gz");
    assert(!compiled.path_links?.length);
    await button("取消运行").click();

    await create("部署已有包");
    stage = "切换为独立解压目录并在完整编辑器中保留部署配置";
    await choose("origin", "compiler");
    await fill("file", "/opt/app.zip");
    await choose("dest", "receiver");
    await fill("receive", "/drop");
    await control("sameDir").uncheck();
    await fill("unpackDir", "/srv/installed");
    await fill("unpackCmd", "unzip");
    await fill("loadDir", "v1");
    await fill("loadCmd", "./start.sh");
    await button("编辑完整步骤").click();
    await panel.locator("form.wf-checklist").waitFor();
    assert.equal(writes.length, 2);
    await button("保存工作流").click();
    await button("核对运行").click();
    await button("确认并运行").waitFor();
    const separate = writes.at(-1);
    assert.equal(separate.steps[1].cwd, "/srv/installed");
    assert.equal(separate.steps[2].cwd, "/srv/installed/v1");
    assert.deepEqual(separate.path_links, [{source:"unpack.cwd",target:"load.cwd",suffix:"v1"}]);
    assert((await preview.innerText()).includes("receiver"));
    await button("取消运行").click();

    await page.setViewportSize({width:390,height:844});
    await create("传输文件");
    stage = "窄屏指定本机文件并纠正错误的匹配式";
    await fill("originRoot", root);
    await fill("file", "*.tgz");
    await choose("dest", "receiver");
    await fill("receive", "/drop");
    stage = "同名设备身份变更须重新选择，保留本机目录和文件";
    await page.route("**/ui/api/admin", async route => {
      const response = await route.fetch();
      const json = await response.json();
      json.result.targets.find(t => t.name === "receiver").target_generation = "replacement";
      await route.fulfill({response, json});
    });
    await refresh();
    await form.getByText(/设备身份或可用测试已变化/).waitFor();
    await page.unroute("**/ui/api/admin");
    assert.equal(await control("dest").inputValue(), "");
    assert.equal(await control("origin").inputValue(), "@local");
    assert.equal(await control("originRoot").inputValue(), root);
    assert.equal(await control("file").inputValue(), "*.tgz");
    await refresh();
    assert.equal(await button("重新读取设备").count(),0);
    await choose("dest", "receiver");
    await button("保存任务").click();
    assert.equal(await control("file").getAttribute("aria-invalid"), "true");
    assert.equal(writes.length, 3);
    await fill("file", filename);
    await review(["ship"]);
    await run();
    assert.equal(await fs.readFile(path.join(path.dirname(process.env.RMG_WORKFLOW_RECEIVED), filename), "utf8"), "fixture");

    await create("常用命令");
    stage = "窄屏设备命令";
    assert.equal(await control("target").locator('option[value="sim-ssh"]').count(), 0);
    await choose("target", "receiver");
    await fill("action", "load-ctp");
    await capture("template-command");
    await review(["run"]);
    await run();

    await create("交互测试");
    stage = "唯一可用设备和测试已预填，仍可核对";
    await form.locator('[data-wf-test-param="duration"]').waitFor();
    assert.equal(await control("board").inputValue(), "sim-ssh");
    assert.equal(await form.locator('[data-wf-field="test"]').inputValue(), "sim-prbs");
    stage = "刷新后不可用的测试需重新选择";
    await selectTest();
    await page.route("**/ui/api/testing/catalog", async route => {
      const response = await route.fetch();
      const json = await response.json();
      json.result.tests = [];
      await route.fulfill({response, json});
    });
    await refresh();
    await form.getByText(/设备身份或可用测试已变化/).waitFor();
    await page.unroute("**/ui/api/testing/catalog");
    assert.equal(await control("board").inputValue(), "");
    assert.equal(await form.locator("[data-wf-test-param]").count(), 0);
    await refresh();
    assert.equal(await button("重新读取设备").count(),0);
    stage = "窄屏交互测试 · 未设置覆盖值的工作流";
    await selectTest(false);
    const defaults = await review(["test"]);
    assert.deepEqual(defaults.steps[0].parameters, {});
    await button("取消运行").click();
    stage = "换设备只列出允许本项测试的目标";
    const extraTestDevice = async route => {
      const response = await route.fetch(), json = await response.json();
      const available = json.result.targets.find(t=>t.name==="sim-ssh");
      assert(available.runnable_tests.includes("sim-prbs"));
      json.result.targets.push({...available,name:"only-other-test",target_generation:"different",runnable_tests:["other"]});
      await route.fulfill({response,json});
    };
    await page.route("**/ui/api/admin",extraTestDevice);
    await panel.locator('[data-wf-run-input="role:board"]').click();
    await dialog.locator(".wf-run-option").filter({hasText:"sim-ssh"}).waitFor();
    assert.equal(await dialog.getByText("only-other-test").count(),0);
    await page.keyboard.press("Escape");
    await dialog.waitFor({state:"hidden"});
    await page.unroute("**/ui/api/admin",extraTestDevice);
    await button("本次参数").click();
    await dialog.waitFor();
    assert.equal(await dialog.locator('[data-wf-field="test"]').count(), 0);
    assert.equal(await dialog.locator("[data-wf-test-param]").count(), 3);
    assert.equal(await parameter("duration").inputValue(), "0.2");
    assert.equal(await parameter("mode").inputValue(), JSON.stringify("async"));
    assert.equal(await parameter("outcome").inputValue(), JSON.stringify("pass"));
    await parameter("duration").fill("0");
    assert(await parameter("duration").evaluate(input => input.validity.rangeUnderflow));
    await applyParameters.click();
    assert(await dialog.isVisible());
    await dialog.getByRole("button", {name:"恢复此步参数"}).click();
    assert.equal(await parameter("duration").inputValue(), "0.2");
    await parameter("duration").fill("0.08");
    await parameter("mode").selectOption({label:"sync"});
    await applyParameters.click();
    await dialog.waitFor({state:"hidden"});
    assert.deepEqual(checked, {target:"sim-ssh", test:"sim-prbs", parameters:{duration:0.08,mode:"sync"}});
    await button("本次参数").click();
    assert.equal(await parameter("duration").inputValue(), "0.08");
    await parameter("mode").selectOption({label:"async"});
    await applyParameters.click();
    await dialog.waitFor({state:"hidden"});
    await button("核对运行").click();
    await button("确认并运行").waitFor();
    assert.deepEqual(reviewed.test_parameters, {test:{duration:0.08}});
    assert((await preview.innerText()).includes("0.08 async pass"));
    stage = "在运行核对时从另一入口改名，保留参数、步骤和焦点";
    const renameTester = name => page.evaluate(async title => {
      const ui = window.rmgDashboard, item = await ui.api("admin/target.get","POST",{name:"sim-ssh"});
      await ui.api("admin/target.rename","POST",{name:item.name,expected_target_generation:item.target_generation,
        expected_display_name:item.display_name||item.name,display_name:title});
    },name);
    const approve = button("确认并运行");
    await approve.focus();
    await renameTester("测试板 · 27");
    await preview.filter({hasText:"测试板 · 27"}).waitFor();
    assert((await preview.innerText()).includes("测试板 · 27"));
    assert((await preview.innerText()).includes("0.08 async pass"));
    assert(await approve.evaluate(node => node === document.activeElement));
    await button("取消运行").click();
    const mapped = panel.locator('[data-wf-run-input="role:board"]');
    assert((await mapped.getAttribute("aria-label")).includes("测试板 · 27"));
    assert((await panel.locator(".wf-config-steps").innerText()).includes("测试板 · 27"));
    assert((await panel.locator(".wf-step-details").innerText()).includes("测试板 · 27"));
    await renameTester("sim-ssh");
    await panel.locator(".wf-config-steps").filter({hasText:"测试板 · 27"}).waitFor({state:"hidden"});
    assert(!(await panel.locator(".wf-config-steps").innerText()).includes("测试板 · 27"));
    await button("核对运行").click();
    await approve.waitFor();
    assert.deepEqual(reviewed.test_parameters,{test:{duration:0.08}});
    assert((await preview.innerText()).includes("0.08 async pass"));
    assert.equal(runs, 2);
    await run();
    await layout();
    assert.equal(writes.length, 6);
    await create("部署已有包");
    stage = "直接安装并保留独立目录";
    await fill("name", "直接安装");
    await fill("originRoot", root);
    await fill("file", filename);
    await choose("dest", "receiver");
    await fill("receive", "/drop");
    await control("unpack").uncheck();
    assert(await control("unpackCmd").isHidden());
    assert(await pathNote.isVisible());
    assert.match(await pathNote.innerText(), /安装命令使用文件通道返回的实际包路径.*请勿直接运行/);
    await control("relativeLoad").uncheck();
    await fill("loadDir", "/srv/install");
    await fill("loadCmd", "./install.sh");
    const direct = await review(["ship","load"]);
    assert.equal(direct.steps[1].action, "./install.sh {{steps.ship.output}}");
    assert.equal(direct.steps[1].cwd, "/srv/install");
    await button("取消运行").click();

    await create("常用命令");
    stage = "常用命令运行参数";
    await fill("name", "选择构建参数");
    await choose("target", "compiler");
    await fill("action", "./build.sh");
    await form.locator(".wf-command-toggle").click();
    await form.getByLabel("运行时选择一个命令参数").check();
    await form.getByLabel("参数名称").fill("构建类型");
    await form.getByLabel(/可选值/).fill("debug, release");
    const parametric = await review(["run"]);
    assert.deepEqual(parametric.steps[0].argument, {label:"构建类型", options:["debug","release"], default_option:"debug"});
    assert((await preview.innerText()).includes("./build.sh debug"));
    await button("取消运行").click();
    await create("后台作业");
    stage = "后台作业预选唯一可用设备并自动命名，保存后等待确认";
    assert.equal(await control("target").inputValue(), "receiver");
    assert.equal(await control("target").locator("option[data-generation]").count(), 1);
    await fill("action", "uptime");
    const job = await review(["run"]);
    assert(!Object.hasOwn(job,"name"));
    assert.equal(await page.locator("#wf-current-title").textContent(),"uptime");
    assert.equal(job.steps[0].kind, "job");
    assert.equal(job.steps[0].action, "uptime");
    await button("取消运行").click();

    await create("常用命令");
    for (const [i, cmd] of ["uname -a","uname -r"].entries()) {
      stage = "同名命令连续保存，无需手动改名";
      await fill("name","");
      await choose("target","receiver");
      await fill("action",cmd);
      await review(["run"]);
      assert.equal(await page.locator("#wf-current-title").textContent(),i ? "uname · 2" : "uname");
      await button("取消运行").click();
      await create("常用命令");
    }
    stage = "切换到完整步骤保留已填命令，不放弃草稿";
    await choose("target","receiver");
    await fill("action","uname -a\npwd");
    await panel.getByLabel("任务类型").selectOption("manual");
    await panel.locator("form.wf-checklist").waitFor();
    assert.equal(await panel.getByLabel("命令",{exact:true}).inputValue(),"uname -a\npwd");
    assert.equal(writes.length, 11);
    assert.equal(runs, 3);
    assert.deepEqual(errors, []);
    console.log("All seven workflow templates passed, including linked paths, editor handoff and three loopback runs");
  } finally {
    await browser.close();
  }
}
main().catch(error => {
  // The browser error and stack may contain a private control URL.
  const line = error.stack?.match(/smoke_workflow_templates\.cjs:(\d+)/)?.[1];
  console.error("Workflow templates failed", stage, error.name, line);
  process.exitCode = 1;
});
