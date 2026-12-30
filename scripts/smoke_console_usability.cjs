"use strict";

const observeFailure = require("./browser/failure-evidence.cjs");
const deviceCommand = require("./browser/device-command.cjs");
let writeFailure;

/**
 * Real-browser regression for the developer console, against a fresh daemon.
 *
 * Start the daemon separately with an empty, disposable --home. Then provide:
 *   RMG_UI_URL                rmg ui URL, including its access fragment
 *   RMG_SMOKE_HOME            exact disposable home returned by /ui/api/admin
 *   RMG_PLAYWRIGHT_MODULE     optional installed Playwright module path
 *   RMG_CHROME_PATH           optional Chromium/Chrome executable path
 *
 * No package download or daemon startup happens here. The script accepts only
 * a loopback UI and refuses a nonempty home. Remote action routes are blocked
 * except one owned loopback Telnet simulator; no real device is contacted.
 * Tokens and synthetic passwords remain in memory and are never printed.
 * Pass --headers-only to run just the responsive header regression.
 * Pass --passphrase-vault to exercise explicit password protection and unlock.
 */

const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs/promises");
const net = require("node:net");
const path = require("node:path");

const completed = [];
let stage = "validate environment";
let browser;
let page;
let homeVerified = false;
const devices = [];
const templates = [];
const failures = [];
const blocked = [];
const passwords = [];
let telnetSimulator, simulatorTarget;
const simulatorSessions = new Set(), simulatorSockets = new Set(), simulatorInput = [];

function check(condition, message) {
  assert.ok(condition, message);
}

function containsPassword(text) {
  // The unique ASCII portion still matches if JSON escapes quotes or Unicode.
  return passwords.some(value => text.includes(value.slice(0, 40)));
}

function safeErrorMessage(error) {
  let message = String(error?.message || "Unknown error");
  const sensitive = [...passwords];
  const suppliedUrl = process.env.RMG_UI_URL || "";
  if (suppliedUrl) {
    sensitive.push(suppliedUrl);
    try {
      const url = new URL(suppliedUrl);
      const fragment = url.hash.slice(1);
      sensitive.push(url.hash, fragment);
      if (fragment) sensitive.push(fragment.startsWith("token=") ? new URLSearchParams(fragment).get("token") : decodeURIComponent(fragment));
    } catch { /* Invalid URL diagnostics must still avoid echoing input. */ }
  }
  for (const value of sensitive.filter(Boolean).sort((a, b) => b.length - a.length)) {
    for (const form of new Set([value, encodeURIComponent(value), JSON.stringify(value).slice(1, -1)])) message = message.split(form).join("[redacted]");
  }
  // Retain useful locator/assertion diagnostics, while bounding output and
  // suppressing access fragments that a browser might have reformatted.
  return message.replace(/([#?&]token=)[^\s"']+/g, "$1[redacted]").slice(0, 3000);
}

async function unusedPort() {
  const server = net.createServer();
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  const port = server.address().port;
  await new Promise((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
  return port;
}

async function api(action, method = "GET", body = {}) {
  return page.evaluate(({action, method, body}) => window.rmgDashboard.api(action, method, body), {action, method, body});
}

function card(name) {
  return page.locator("#device-list article").filter({has: page.getByRole("heading", {name, exact: true})});
}

async function deviceTools(name) {
  await (await deviceDetails(name)).getByRole("button", {name:"更多操作", exact:true}).click();
  return page.locator("#device-tools-layer");
}

async function deviceDetails(name) {
  const pane = page.locator("#device-workspace-detail");
  const heading = pane.getByRole("heading", {name, exact: true});
  if (!await heading.isVisible()) {
    const back = page.locator("#device-workspace-back");
    if (await back.isVisible()) await back.click();
    await card(name).getByRole("button", {name}).click();
  }
  await heading.waitFor({state: "visible"});
  return pane;
}

async function assertDevicePackages(ssh, telnet, suffix) {
  const groupName = "迁移验证-" + suffix;
  const renamed = "导入副本-" + suffix;
  const before = await api("admin");
  const original = before.targets.find(item => item.name === ssh);
  const group = await api("admin/device_group.create", "POST", {
    name: groupName, expected_revision: before.device_groups.revision,
    targets: before.targets.filter(item => [ssh, telnet].includes(item.name))
      .map(item => ({name: item.name, generation: item.target_generation})),
  });
  await page.locator("#refresh-workspace").click();
  await page.locator("#open-device-management").click();
  await page.locator("#export-devices").click();
  const exporting = page.locator("#device-export-dialog");
  await exporting.getByRole("button", {name: "选择整组 " + groupName, exact: true}).click();
  check(await exporting.getByRole("checkbox", {name: ssh, exact: true}).isChecked(), "Group export did not select the SSH device");
  check(await exporting.getByRole("checkbox", {name: telnet, exact: true}).isChecked(), "Group export did not select the Telnet device");
  await exporting.getByRole("button", {name: "预览导出", exact: true}).click();
  const downloadButton = exporting.getByRole("button", {name: "下载 JSON", exact: true});
  const exportError = exporting.locator("#device-export-feedback[role='alert']");
  await downloadButton.or(exportError).waitFor();
  if (await exportError.isVisible()) throw new Error("Export preview failed: " + (await exportError.textContent()));
  check((await page.locator("#device-export-reviewed").textContent()).includes(groupName), "The reviewed devices lost their group");
  const download = page.waitForEvent("download");
  await downloadButton.click();
  const json = await fs.readFile(await (await download).path(), "utf8");
  check(!containsPassword(json) && !json.includes(original.config.password_ref), "The device package leaked credentials");
  const bundle = JSON.parse(json);
  check(bundle.devices.length === 2 && bundle.devices.every(item => item.group === groupName), "The device package did not include exactly the selected group");
  const incoming = bundle.devices.find(item => item.name === ssh);
  incoming.config.host = "imported.fixture.invalid";
  incoming.requirements.push({route: "target", kind: "host_key"});
  const fixture = {name: "device-package.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(bundle))};
  const desktop = page.viewportSize();
  await page.setViewportSize({width: 320, height: 800});
  await page.locator("#import-devices").click();
  const importing = page.locator("#device-import-dialog");
  await page.locator("#device-import-file").setInputFiles(fixture);
  await importing.getByText("名称冲突", {exact: true}).waitFor();
  await importing.getByText("重复", {exact: true}).waitFor();
  check(await importing.getByRole("button", {name: "确认导入", exact: true}).isDisabled(), "An unresolved-only import could be committed");
  await importing.getByRole("textbox", {name: "改名导入 " + ssh}).fill(renamed);
  await importing.getByRole("button", {name: "更新预览", exact: true}).click();
  await importing.getByText(renamed, {exact: true}).waitFor();
  check(await importing.evaluate(dialog => dialog.scrollWidth <= dialog.clientWidth + 1), "Import review overflows at 320px");
  const beforeApply = await api("admin");
  check(!beforeApply.targets.some(item => item.name === renamed), "The import preview wrote a device");
  devices.push(renamed);
  await importing.getByRole("button", {name: "确认导入", exact: true}).click();
  await importing.getByText("已导入 1 台", {exact: false}).waitFor();
  await importing.getByRole("button", {name: "完成", exact: true}).click();
  await page.locator("#open-device-management").click();
  const after = await api("admin");
  const copy = after.targets.find(item => item.name === renamed);
  check(copy?.config.host === "imported.fixture.invalid" && copy.target_generation !== original.target_generation, "The import did not create an independent device");
  check(after.targets.find(item => item.name === ssh).config.password_ref === original.config.password_ref, "The import modified the existing device");
  check(after.device_groups.members[renamed] === group.group_id, "The import did not use the reviewed existing group");
  const details = await deviceDetails(renamed);
  await details.getByRole("heading", {name: "需补配置", exact: true}).waitFor();
  await details.getByRole("button", {name: "核对 SSH 指纹", exact: true}).waitFor();
  await page.locator("#device-workspace-back").click();
  await page.setViewportSize(desktop);
  await page.locator("#open-device-management").click();
  await page.locator("#import-devices").click();
  await page.locator("#device-import-file").setInputFiles(fixture);
  await importing.getByRole("textbox", {name: "改名导入 " + ssh}).fill(renamed);
  await importing.getByRole("button", {name: "更新预览", exact: true}).click();
  await importing.getByText("当前没有可新增的设备。", {exact: true}).waitFor();
  check(await importing.getByRole("button", {name: "确认导入", exact: true}).isDisabled(), "Repeated import would create another device");
  await page.keyboard.press("Escape");
  await importing.waitFor({state: "hidden"});
  await page.locator("#open-device-management").click();
}

function templateCard(name) {
  return page.locator("#template-list article").filter({has: page.getByRole("heading", {name, exact: true})});
}

async function navigate(view) {
  const tab = page.locator(`[data-view="${view === "testing" ? "tasks" : view}"]`);
  await tab.click();
  if (view === "testing") await page.locator('[data-workspace-switch="tasks"] [data-open-testing="run"]').click();
  await page.locator(`[data-page="${view}"]`).waitFor({state: "visible"});
}

async function assertAgentIntegrations(ui, expectedHome) {
  const sharedDirectory = "/home/demo/.agents/skills/remote-mng";
  const customId = "custom-12345678901234567890";
  const customDirectory = "/home/demo/Other Agent 的 Skills";
  const enteredDirectory = customDirectory + "/";
  const customFile = customDirectory + "/remote-mng/SKILL.md";
  const hosts = [
    {id: "claude-code", state: "needs_attention", manageable: false, reason: "another_binding", bound_home: expectedHome + "-other"},
    {id: "codex", state: "not_connected", manageable: true, detected: false, shared_with: ["opencode"], skill_dir: sharedDirectory,
      location_id: "codex", location_label: "Codex、OpenCode"},
    {id: "opencode", state: "not_connected", manageable: true, detected: false, shared_with: ["codex"], skill_dir: sharedDirectory,
      location_id: "codex", location_label: "Codex、OpenCode"},
    {id: "hermes", state: "not_connected", manageable: true, detected: false},
  ];
  const guide = "Use remote-mng to list devices.";
  const mcp = JSON.stringify({mcpServers: {"remote-mng": {command: "rmg", args: ["mcp"]}}});
  const compactMcp = JSON.stringify({mcpServers: {"remote-mng": {command: "rmg", args: ["mcp","--compact"]}}});
  const changed = [];
  let dropReply = false, reportKnown = false;
  const match = /^.+\/ui\/api\/agent-integrations(?:\/.*)?$/;
  const mock = async route => {
    const request = route.request();
    if (request.method() === "POST") {
      const action = new URL(request.url()).pathname.split("/").at(-1);
      const data = request.postDataJSON();
      if (action === "preview") {
        assert.deepEqual(data, {host: "custom", skill_dir: enteredDirectory});
        await route.fulfill({json: {ok: true, result: {skills_dir: customDirectory, skill_file: customFile}}});
        return;
      }
      check(["connect", "disconnect"].includes(action), "Unexpected Agent mutation");
      if (data.host === "custom") {
        assert.deepEqual(data, {host: "custom", skill_dir: customDirectory});
        assert.equal(action, "connect");
        changed.push("add custom");
        hosts.push({id: customId, kind: "custom", label: "自定义目录", state: "configured",
          manageable: true, skills_dir: customDirectory, skill_dir: customDirectory + "/remote-mng"});
      } else if (data.host === customId) {
        assert.deepEqual(data, {host: customId});
        changed.push(action + " custom");
        if (action === "disconnect") hosts.splice(hosts.findIndex(item => item.id === customId), 1);
      } else {
        assert.deepEqual(data, {host: "codex"});
        changed.push(action);
        for (const host of [hosts[1], hosts[2]]) {
          host.state = action === "connect" ? "configured" : "not_connected";
          host.version = action === "connect" ? "0.26.10" : null;
        }
      }
      if (dropReply) { await route.abort("failed"); return; }
    }
    await route.fulfill({json: {ok: true, result: {
      home: expectedHome, environment: "WSL", agents: reportKnown ? hosts : [], instructions: guide, mcp_config: mcp,
      compact_mcp_config: compactMcp,
    }}});
  };
  await page.route(match, mock);
  try {
    const link = new URL(ui);
    link.searchParams.set("view", "settings");
    link.searchParams.set("section", "agent-integrations");
    await page.goto(link.href);
    const panel = page.locator("#agent-integrations");
    await panel.locator("#agent-integrations-other > .detail-view-trigger").waitFor();
    check(await panel.locator("#agent-integrations-title").evaluate(el => document.activeElement === el), "Agent deep link did not focus the panel heading");
    check(!await panel.locator("#agent-integrations-home").isVisible(), "Technical paths should remain closed by default");
    const customOpen = panel.getByRole("button", {name: "自定义 Skill 安装目录", exact: true});
    check(await customOpen.isEnabled(), "A custom Skill directory cannot be added without detected clients");
    reportKnown = true;
    await panel.getByRole("button", {name: "刷新状态", exact: true}).click();
    const claude = panel.locator('[data-agent-host="claude-code"]');
    await claude.getByText(/已绑定其他管理器/).waitFor();
    assert.equal(await claude.getByRole("button").count(), 0);
    const hermes = panel.locator('[data-agent-host="hermes"]');
    await hermes.getByText(/未检测到客户端/).waitFor();
    check(await hermes.getByRole("button", {name: "接入 Hermes", exact: true}).isEnabled(), "A known Agent needs a manual installation option when detection fails");
    assert.deepEqual(changed, []);
    const customInput = panel.getByRole("textbox", {name: "Agent 的 Skill 目录", exact: true});
    await customOpen.click();
    check(await customInput.evaluate(el => document.activeElement === el), "Opening custom installation did not focus its path");
    await customInput.fill(enteredDirectory);
    await panel.getByRole("button", {name: "预览安装", exact: true}).click();
    const customDialog = page.getByRole("dialog", {name: "安装 remote-mng Skill"});
    await customDialog.getByText("将安装到 " + customFile + "。").waitFor();
    await customDialog.getByRole("button", {name: "取消", exact: true}).click();
    assert.deepEqual(changed, []);
    assert.equal(await customInput.inputValue(), enteredDirectory);
    await panel.getByRole("button", {name: "预览安装", exact: true}).click();
    await customDialog.getByRole("button", {name: "安装 Skill", exact: true}).click();
    const customRow = panel.locator('[data-agent-host="' + customId + '"]');
    await customRow.getByText("Skill 目录 " + customDirectory + "/remote-mng", {exact: true}).waitFor();
    await customInput.waitFor({state: "hidden"});
    assert.equal(await customRow.getByRole("button").count(), 1);
    await customRow.getByRole("button", {name: "取消 自定义目录 接入", exact: true}).click();
    await page.getByRole("dialog", {name: "取消 自定义目录 接入？"}).getByRole("button", {name: "取消接入", exact: true}).click();
    await customRow.waitFor({state: "detached"});
    assert.deepEqual(changed.splice(0), ["add custom", "disconnect custom"]);

    const codex = panel.locator('[data-agent-host="codex"]');
    await codex.getByRole("button", {name: "接入 Codex、OpenCode", exact: true}).click();
    await codex.getByText(/Skill 已安装 · 待客户端验证/).waitFor();
    await panel.getByText(/新开 Agent 会话/).waitFor();
    const opencode = panel.locator('[data-agent-host="opencode"]');
    assert.equal(await opencode.count(), 0);
    assert.equal(await codex.getByRole("button").count(),1);
    assert.deepEqual(changed, ["connect"]);
    const detach = codex.getByRole("button", {name: "取消 Codex、OpenCode 接入", exact: true});
    await detach.click();
    const sharedDialog = page.getByRole("dialog", {name: "取消 Codex、OpenCode 接入？"});
    await sharedDialog.getByText(/此 Skill 由 Codex、OpenCode 共用/).waitFor();
    await page.getByRole("button", {name: "保留接入", exact: true}).click();
    assert.deepEqual(changed, ["connect"]);
    await detach.click();
    await sharedDialog.getByRole("button", {name: "取消共用接入", exact: true}).click();
    await codex.getByText("未接入", {exact: true}).waitFor();
    assert.deepEqual(changed, ["connect", "disconnect"]);

    dropReply = true;
    await codex.getByRole("button", {name: "接入 Codex、OpenCode", exact: true}).click();
    await codex.getByText(/Skill 已安装 · 待客户端验证/).waitFor();
    await codex.getByRole("button", {name:"取消 Codex、OpenCode 接入"}).waitFor();
    assert.deepEqual(changed, ["connect", "disconnect", "connect"]);
    await page.evaluate(() => Object.defineProperty(navigator, "clipboard", {
      configurable: true, value: {writeText: async () => { throw Error("Clipboard unavailable"); }},
    }));
    const viewport = page.viewportSize();
    await page.setViewportSize({width: 320, height: 900});
    await customOpen.click();
    await customInput.fill(enteredDirectory);
    await customInput.press("Enter");
    await customDialog.getByText("将安装到 " + customFile + "。").waitFor();
    const modalFits = await customDialog.evaluate(dialog =>
      dialog.getBoundingClientRect().width <= innerWidth && dialog.scrollWidth <= dialog.clientWidth + 1);
    check(modalFits, "The custom Skill path preview overflows the mobile dialog");
    await customDialog.press("Escape");
    await customInput.waitFor();
    await panel.locator("#agent-custom-view .detail-view-back").click();
    check(await customOpen.evaluate(el => document.activeElement === el), "Closing custom installation did not return focus");
    await panel.locator("#agent-integrations-other > .detail-view-trigger").click();
    check(await panel.getByText("WSL", {exact: true}).isVisible(), "Connection information should be available on demand");
    check(await panel.locator("#agent-integrations-home").textContent() === expectedHome, "Agent settings did not identify the selected manager");
    await panel.locator("#agent-copy-guide").click();
    const text = panel.locator("#agent-copy-text");
    await text.waitFor();
    assert.equal(await text.inputValue(), guide);
    await panel.locator("#agent-copy-mcp").click();
    assert.equal(await text.inputValue(), mcp);
    await panel.locator("#agent-copy-compact").click();
    assert.equal(await text.inputValue(), compactMcp);
    check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), "Agent settings overflow the mobile viewport");
    await panel.locator("#agent-integrations-other .detail-view-back").click();
    await page.setViewportSize(viewport);
    await navigate("sessions");
  } finally {
    await page.unroute(match, mock);
  }
}

async function assertStableHeaders() {
  const views = ["sessions", "devices", "operations", "tasks", "testing", "settings"];
  const viewports = [{width: 2300, height: 1319}, {width: 1920, height: 1080},
    ...[1440, 768, 390, 320].map(width => ({width, height: 1000}))];
  for (const viewport of viewports) {
    const {width, height} = viewport;
    await page.setViewportSize(viewport);
    let baseline;
    async function inspectHeader(view, journey) {
      const sizes = await page.evaluate(async () => {
        await document.fonts.ready;
        // Measure the navigation result itself. Resetting scroll here would
        // conceal a header clipped by page-heading.scrollIntoView().
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        const rect = selector => document.querySelector(selector).getBoundingClientRect();
        const topbar = rect(".topbar"), intro = rect(".intro"), copy = rect(".page-intro-copy");
        const heading = document.querySelector("#page-heading"), title = heading.getBoundingClientRect();
        return {scrollY, stageScroll: document.getElementById("workspace-stage").scrollTop,
          topbarTop: topbar.top, topbarHeight: topbar.height, topbarBottom: topbar.bottom,
          topbarVisibleHeight: Math.max(0, Math.min(innerHeight, topbar.bottom) - Math.max(0, topbar.top)), introHeight: intro.height,
          introBottom: intro.bottom, copyWidth: copy.width,
          textFits: title.top >= intro.top && title.bottom <= intro.bottom && title.right <= intro.right,
          noClipping: !["hidden", "clip"].includes(getComputedStyle(heading).overflowY) &&
            heading.scrollHeight <= heading.clientHeight + 1};
      });
      const context = `${width}x${height} ${journey} on ${view}`;
      check(Math.abs(sizes.scrollY) <= 1 && Math.abs(sizes.stageScroll) <= 1 && Math.abs(sizes.topbarTop) <= 1 &&
        Math.abs(sizes.topbarVisibleHeight - sizes.topbarHeight) <= 1,
        `Topbar is not fully visible after ${context}: ${JSON.stringify(sizes)}`);
      check(sizes.textFits && sizes.noClipping, `Header text is clipped after ${context}`);
      if (!baseline) baseline = sizes;
      for (const dimension of ["topbarTop", "topbarHeight", "topbarBottom", "topbarVisibleHeight", "introHeight", "introBottom", "copyWidth"]) {
        check(Math.abs(sizes[dimension] - baseline[dimension]) <= 1,
          `Header ${dimension} changes after ${context}: ${baseline[dimension]} to ${sizes[dimension]}`);
      }
    }
    for (const view of views) {
      await navigate(view);
      await inspectHeader(view, "sidebar navigation");
    }
    for (let round = 0; round < 2; round++) {
      for (const view of ["operations", "sessions", "devices", "sessions"]) {
        await navigate(view);
        await inspectHeader(view, `short/long round trip ${round + 1}`);
      }
      // This scroll simulates reading the long terminal page BEFORE the next
      // sidebar action. Never correct the page after that action.
      // Shorter pages may fit a large display. Exercise actual scrolling at a shorter height.
      const scrollWorkspace = () => page.evaluate(async () => {
        const stage = document.getElementById("workspace-stage");
        stage.scrollTop = stage.scrollHeight;
        window.scrollTo({top: document.documentElement.scrollHeight, behavior: "instant"});
        await new Promise(resolve => requestAnimationFrame(resolve));
        return Math.max(scrollY, stage.scrollTop);
      });
      let scrolled = await scrollWorkspace();
      const needsShortWindow = scrolled <= 10;
      if (needsShortWindow) {
        await page.setViewportSize({width, height: 500});
        await navigate("settings");
        await page.locator("[data-setting=agent-integrations]").click();
        await page.locator("#agent-integrations-other > .detail-view-trigger").waitFor();
        scrolled = await scrollWorkspace();
      }
      check(scrolled > 10, `No workspace scroll to exercise at ${width}x${height}`);
      await navigate("tasks");
      if (needsShortWindow) {
        check(await page.evaluate(() => scrollY <= 1 && document.getElementById("workspace-stage").scrollTop <= 1), "Navigation left the workbench scrolled");
        await page.setViewportSize(viewport);
      }
      await inspectHeader("tasks", `sidebar navigation after scrolling ${scrolled}px`);
      await navigate("devices");
      await inspectHeader("devices", "return to a short page");
    }
  }
  await page.setViewportSize({width: 1440, height: 1000});
  completed.push("all page headers stay fully visible at 2300, 1920, 1440, 768, 390 and 320px, including short/long round trips and navigation from a scrolled terminal page");
}

async function submitDevice(reviewRoute) {
  await page.locator('#device-save').click();
  await page.locator('#change-dialog[open], #vault-dialog[open], #device-editor-panel[hidden]').waitFor({state:"attached"});
  if (await page.locator('#vault-dialog').isVisible()) await finishVaultDialog();
  await page.locator('#change-dialog[open], #device-editor-panel[hidden]').waitFor({state:"attached"});
  check(await page.locator("#change-dialog").isVisible() === reviewRoute, "Only redirected connections require a second review");
  check(await page.locator("#device-password").inputValue() === "", "Password input was not cleared after submission");
  const preview = await page.locator("#change-dialog").textContent();
  check(!containsPassword(preview), "A password appeared in the change preview");
  if (reviewRoute) await applyChange();
}

async function finishVaultDialog() {
  await page.locator('#vault-dialog[open]').waitFor();
  if (await page.locator('#vault-passphrase').isVisible()) await page.locator('#vault-passphrase').fill(passwords[3]);
  if (await page.locator('#vault-confirm').isVisible()) await page.locator('#vault-confirm').fill(passwords[3]);
  await page.locator('#vault-submit').click();
  await page.locator('#vault-dialog').waitFor({state:'hidden'});
}

async function applyChange() {
  await page.locator("#change-apply").click();
  await page.locator("#change-dialog").waitFor({state: "hidden"});
}

async function saveDevice(name, reviewRoute = false) {
  const sent = page.waitForRequest(request => {
    if (request.method() !== "POST" || new URL(request.url()).pathname !== "/ui/api/admin/target.save") return false;
    return request.postDataJSON().dry_run === false;
  });
  await submitDevice(reviewRoute);
  const request = await sent;
  await card(name).waitFor({state: "visible"});
  return request.postDataJSON();
}

async function assertNoSecretsOnDisk(home) {
  let count = 0;
  async function walk(directory) {
    for (const entry of await fs.readdir(directory, {withFileTypes: true})) {
      const file = path.join(directory, entry.name);
      if (entry.isSymbolicLink()) continue;
      if (entry.isDirectory()) await walk(file);
      else if (entry.isFile()) {
        check(++count <= 500, "Disposable smoke home unexpectedly contains too many files");
        // Windows keeps the zero-byte daemon lock exclusively open. There is
        // no content to scan in an empty file, and reading that lock is EBUSY.
        if ((await fs.stat(file)).size === 0) continue;
        let content;
        try { content = await fs.readFile(file); }
        catch (error) { throw new Error("Cannot inspect disposable file " + path.relative(home, file) + ": " + error.code); }
        check(!containsPassword(content.toString("utf8")), "A password was written to the disposable home");
      }
    }
  }
  await walk(home);
}

async function assertSafeState(home) {
  const exported = JSON.stringify(await api("admin/config.export", "POST"));
  const storage = await page.evaluate(() => JSON.stringify({local: {...localStorage}, session: {...sessionStorage}}));
  check(!containsPassword(exported), "A password appeared in a configuration export");
  check(!containsPassword(storage), "A password appeared in browser storage");
  await assertNoSecretsOnDisk(home);
}

async function removeCreatedResources() {
  if (!homeVerified || !page || page.isClosed()) return;
  for (const [action, names, field] of [["template.delete", templates, "operation_templates"], ["target.delete", devices, "targets"]]) {
    for (const name of names) {
      const state = await api("admin");
      if (state[field].some(item => item.name === name)) {
        const preview = await api("admin/" + action, "POST", {name, expected_revision:state.revision, dry_run:true});
        check(!preview.blockers?.length && (preview.closeable_sessions || []).every(item=>simulatorSessions.has(item.id)), "Disposable device unexpectedly has unrelated active work");
        await api("admin/" + action, "POST", {name, expected_revision: preview.revision, ...(preview.plan_id ? {plan_id:preview.plan_id} : {}), ...(preview.closeable_sessions?.length ? {close_sessions:true} : {}), dry_run: false});
      }
    }
  }
  // The home was verified empty before mutation, so these are test credentials.
  // Each removal changes the revision reviewed by the next delete.
  for (const item of (await api("admin")).credentials) {
    const snapshot = await api("admin");
    if (snapshot.credentials.some(entry => entry.reference === item.reference)) {
      await api("admin/credential.delete", "POST", {name: item.reference, expected_revision: snapshot.credential_revision, confirmed: true});
    }
  }
}

async function main() {
  const ui = new URL(process.env.RMG_UI_URL || "");
  check(ui.protocol === "http:" && ["127.0.0.1", "[::1]", "localhost"].includes(ui.hostname), "RMG_UI_URL must be an HTTP loopback URL");
  check(!ui.username && !ui.password && ui.hash, "RMG_UI_URL must contain the local access fragment");
  const expectedHome = process.env.RMG_SMOKE_HOME;
  check(expectedHome && path.isAbsolute(expectedHome), "RMG_SMOKE_HOME must name an absolute disposable home");
  const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
  browser = await chromium.launch({headless: true, ...(process.env.RMG_CHROME_PATH ? {executablePath: process.env.RMG_CHROME_PATH} : {})});
  const context = await browser.newContext({viewport: {width: 1440, height: 1000}});
  page = await context.newPage();
  page.setDefaultTimeout(15000);
  page.on("pageerror", () => failures.push("pageerror"));
  await context.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === ui.origin && request.method() === "POST" && url.pathname === "/ui/api/sessions/view") {
      const view = request.postDataJSON();
      if ((view.id === null || simulatorSessions.has(view.id)) && Number.isSafeInteger(view.revision) &&
          view.revision > 0 && Object.keys(view).length === 2) {
        await route.continue();
        return;
      }
    }
    if (url.origin === ui.origin && request.method() === 'POST' && url.pathname === '/ui/api/sessions/open') {
      const body=request.postDataJSON();
      if (simulatorTarget && body.target===simulatorTarget && !body.command && !body.profile) {
        const response=await route.fetch();
        const value=await response.json();
        if (value.result?.id) simulatorSessions.add(value.result.id);
        await route.fulfill({response});return;
      }
    }
    const sessionAction=url.pathname.match(/^\/ui\/api\/sessions\/([^/]+)\/(heartbeat|release|close|live)$/);
    if (url.origin === ui.origin && request.method()==='POST' && sessionAction && simulatorSessions.has(sessionAction[1])) {await route.continue();return;}
    // The empty-home case may report missing trust before the TCP connection.
    // An explicit directory read may inspect that exact offline SSH endpoint.
    if (stage === "device transfer drawer" && url.origin === ui.origin && request.method() === "POST" &&
        url.pathname === "/ui/api/admin/hostkey.probe") {
      const probe=request.postDataJSON();
      if (probe.name===ssh && probe.route==="target" && probe.expected_target_generation &&
          probe.expected_target_config_fingerprint) {await route.continue();return;}
    }
    const remoteAction = request.method() === "POST" && (
      /^\/ui\/api\/targets\//.test(url.pathname) ||
      /^\/ui\/api\/sessions\//.test(url.pathname) ||
      /^\/ui\/api\/profiles\//.test(url.pathname) ||
      /^\/ui\/api\/agent-integrations\//.test(url.pathname) ||
      /^\/ui\/api\/admin\/(hostkey\.|template\.run)/.test(url.pathname) ||
      /^\/ui\/api\/update\//.test(url.pathname)
    );
    if (url.origin !== ui.origin || remoteAction) {
      blocked.push("unexpected network or remote action");
      await route.abort("blockedbyclient");
    } else await route.continue();
  });

  stage = "empty state";
  await page.goto(ui.href);
  await page.locator('[data-view="sessions"][aria-current="page"]').waitFor();
  await page.getByRole("heading", {name: "共享终端", level: 1, exact: true}).waitFor();
  await page.locator("#session-onboarding").getByRole("button", {name: "添加设备",exact:true}).waitFor();
  check(await page.locator('[data-view="overview"], [data-view="testing"]').count() === 0, "Redundant primary navigation buttons remain");
  let state = await api("admin");
  check(path.resolve(state.paths.home) === path.resolve(expectedHome), "The daemon home does not match RMG_SMOKE_HOME");
  check(state.targets.length === 0 && state.operation_templates.length === 0 && state.credentials.length === 0, "The smoke home must have no devices, operations, or credentials");
  homeVerified = true;
  writeFailure = observeFailure(page, "usability");
  const overview = await api("overview");
  check(!overview.tasks?.length && !overview.sessions?.length && !overview.operations?.length, "The smoke home must have no previous activity");
  stage = "stable workspace headers";
  await assertStableHeaders();
  if (process.argv.includes("--headers-only")) {
    check(!failures.length && !blocked.length, "The header check reported a browser or network error");
    return;
  }
  stage = "Agent connection settings";
  await assertAgentIntegrations(ui, expectedHome);
  completed.push("Agent settings deep link, reviewed mutations, and copy fallback");
  stage = "empty state";
  await navigate("devices");
  await page.locator("#device-list-empty").waitFor({state: "visible"});
  check(await page.locator('[data-view="files"]').count() === 0, "File transfer still has a standalone navigation entry");
  check(!await page.locator("#files-dialog").isVisible(), "Transfer drawer visible without a device");
  completed.push("devices empty state and contextual transfer entry");

  const suffix = Date.now().toString(36) + "-" + crypto.randomBytes(4).toString("hex");
  const ssh = "ux-ssh-" + suffix;
  const telnet = "ux-telnet-" + suffix;
  const operation = "ux-operation-" + suffix;
  passwords.push("ui-smoke-first-" + crypto.randomBytes(16).toString("hex") + '-"中文', "ui-smoke-replace-" + crypto.randomBytes(16).toString("hex"), "ui-smoke-telnet-" + crypto.randomBytes(16).toString("hex"), "ui-smoke-vault-" + crypto.randomBytes(16).toString("hex"));

  if (process.argv.includes('--passphrase-vault')) {
    stage='explicit passphrase vault setup';
    await navigate('settings');
    await page.locator('[data-setting=credentials]').click();
    await page.locator('#vault-use-passphrase').click();
    await finishVaultDialog();
    state=await api('admin');
    check(state.vault.backend==='passphrase' && state.vault.state==='ready','Explicit passphrase setup did not select password protection');
    await navigate('devices');
    completed.push('explicit passphrase protection set up through settings');
  }

  stage = "cancel unsaved password";
  await page.locator("#add-device").click();
  await page.locator("#device-options-toggle").click();
  await page.locator("#device-name").fill(ssh);
  await page.locator("#device-host").fill("127.0.0.1");
  await page.locator("#device-port").fill(String(await unusedPort()));
  await page.locator("#device-username").fill("smoke-user");
  await page.locator("#device-auth").selectOption("password");
  await page.locator("#device-password").fill(passwords[0]);
  await page.locator("#close-device-editor").click();
  await page.getByRole("button",{name:"放弃修改",exact:true}).click();
  await page.locator("#device-editor-panel").waitFor({state:"hidden"});
  check(await page.locator("#device-password").inputValue() === "", "Cancelled draft retained a password");
  state = await api("admin");
  check(state.targets.length === 0 && state.credentials.length === 0, "Cancelled preview changed devices or credentials");
  await assertSafeState(expectedHome);
  completed.push("cancelled draft stores no password");

  stage = "save SSH password device";
  devices.push(ssh);
  await page.locator("#add-device").click();
  await page.locator("#device-options-toggle").click();
  await page.locator("#device-name").fill(ssh);
  await page.locator("#device-host").fill("127.0.0.1");
  await page.locator("#device-port").fill(String(await unusedPort()));
  await page.locator("#device-username").fill("smoke-user");
  await page.locator("#device-auth").selectOption("password");
  await page.locator("#device-password").fill(passwords[0]);
  let sent = await saveDevice(ssh);
  check(sent.password === passwords[0], "The password save did not use the supplied password");
  state = await api("admin");
  const firstRef = state.targets.find(item => item.name === ssh).config.password_ref;
  check(firstRef?.startsWith('vault:') && state.targets.find(item => item.name === ssh).authentication.state === "ready", "Saved device credentials are not persistent and ready");
  await (await deviceDetails(ssh)).getByRole("button", {name: "打开终端", exact: true}).waitFor();
  await (await deviceDetails(ssh)).getByRole("button", {name: "打开终端", exact: true}).waitFor();
  await card(ssh).getByText("待首次连接", {exact: true}).waitFor();
  completed.push("direct SSH password save");

  stage = "device connection action row";
  const desktop = page.viewportSize();
  for (const width of [desktop.width, 320]) {
    await page.setViewportSize({width, height: desktop.height});
    const detail = await deviceDetails(ssh);
    const actions = await Promise.all(["打开终端", "传文件", "更多操作"].map(name =>
      detail.getByRole("button", {name, exact: true}).boundingBox()));
    check(actions.every(box => box && Math.abs(box.y - actions[0].y) < 1 && box.x >= 0 && box.x + box.width <= width),
      "Connection actions should share one row and fit the viewport at " + width + "px");
  }
  await page.locator("#device-workspace-back").click();
  await page.setViewportSize(desktop);
  completed.push("connection actions share one row at desktop and 320px");

  stage = "device transfer drawer";
  const transfer = (await deviceDetails(ssh)).getByRole("button", {name: "传文件", exact: true});
  // The manager resolves the last directory or /tmp. This fixture uses an
  // unused loopback port, so wait for its failure instead of sampling loading UI.
  const [listing] = await Promise.all([
    page.waitForResponse(response => response.request().method() === "POST" &&
      new URL(response.url()).pathname === "/ui/api/files/list"),
    transfer.click(),
  ]);
  const requested = listing.request().postDataJSON();
  check(requested.target === ssh && requested.remember === true && !Object.hasOwn(requested,"path") &&
    requested.expected_target_generation && requested.expected_target_config_fingerprint,
    "Initial listing must resume only the reviewed device and connection");
  check(!listing.ok(), "Unexpected directory listing from an offline device");
  await page.locator("#files-dialog[open]").waitFor();
  check(await page.locator('[data-page="devices"]').isVisible(), "The drawer navigated away from Devices");
  check((await page.locator("#files-device-name").textContent()).includes(ssh), "Selected device missing from the drawer");
  await page.locator('#files-notice[role="alert"]').waitFor();
  await page.locator("#files-browse-form").waitFor();
  check(!await page.locator("#files-table-wrap").isVisible(), "Failed listing exposed a stale directory");
  await page.locator('[data-files-direction="upload"]').click();
  await page.locator("#files-upload-panel").waitFor();
  check(!await page.locator("#files-browser-content").isVisible(), "Directory picker remained open after switching to upload");
  await page.locator("#files-input").setInputFiles({name:"demo.log", mimeType:"text/plain", buffer:Buffer.from("smoke")});
  check(await page.locator("#files-destination").inputValue() === "/tmp", "Unexpected default destination directory");
  check((await page.locator("#files-upload-destination").textContent()).includes("/tmp/demo.log"), "Destination preview did not follow the file selection");
  if (process.env.RMG_SMOKE_SCREENSHOT) await page.screenshot({path:process.env.RMG_SMOKE_SCREENSHOT, fullPage:true});
  await page.locator("#files-clear").click();
  await page.locator("#files-close").click();
  await page.locator("#files-dialog").waitFor({state: "hidden"});
  await transfer.and(page.locator(":focus")).waitFor();
  completed.push("direct device file action, path preview and focus restoration");
  stage = "device search";
  await page.locator("#device-search").fill("does-not-exist-" + suffix);
  check(await card(ssh).count() === 0, "Device search did not filter the list");
  await page.locator("#device-search").fill("SMOKE-USER");
  await card(ssh).waitFor({state: "visible"});
  await page.locator("#device-search").fill("");
  completed.push("device search");

  stage = "edit with blank password";
  await (await deviceTools(ssh)).getByRole("button", {name: "编辑连接", exact: true}).click();
  check(await page.locator("#device-password").inputValue() === "", "Editing exposed the saved password");
  check((await page.locator("#device-password-status").textContent()).includes("已加密保存"), "Saved password availability was not explained");
  sent = await saveDevice(ssh);
  check(!Object.hasOwn(sent, "password"), "Blank password editing sent a replacement password");
  state = await api("admin");
  check(state.targets.find(item => item.name === ssh).config.password_ref === firstRef, "Blank editing replaced the password reference");
  completed.push("blank edit preserves password");

  stage = "replace password";
  await (await deviceTools(ssh)).getByRole("button", {name: "编辑连接", exact: true}).click();
  await page.locator("#device-password").fill(passwords[1]);
  sent = await saveDevice(ssh);
  check(sent.password === passwords[1], "The replacement password was not submitted");
  state = await api("admin");
  check(state.targets.find(item => item.name === ssh).config.password_ref !== firstRef && state.credentials.some(item=>item.reference === firstRef && item.retained), "Password replacement did not preserve the immutable previous credential for config recovery");
  await assertSafeState(expectedHome);
  completed.push("password replacement without exposure");

  stage = "direct Telnet terminal without login";
  simulatorTarget='ux-direct-telnet-'+suffix;
  telnetSimulator=net.createServer(socket=>{
    simulatorSockets.add(socket);socket.on('data',data=>simulatorInput.push(data));
    socket.on('error',()=>{});socket.on('close',()=>simulatorSockets.delete(socket));
    socket.write('SIMULATED_DIRECT_ROOT\r\nroot@simulator:~# ');
  });
  await new Promise((resolve,reject)=>{telnetSimulator.once('error',reject);telnetSimulator.listen(0,'127.0.0.1',resolve);});
  devices.push(simulatorTarget);
  await page.locator('#add-device').click();await page.locator("#device-options-toggle").click();await page.locator('#device-name').fill(simulatorTarget);
  await page.locator('#device-protocol').selectOption('telnet');
  check(await page.locator('#telnet-login-mode').inputValue()==='none','New Telnet did not default to direct login');
  check(!await page.locator('#device-password').isVisible() && await page.locator('#device-password').isDisabled(),'Direct Telnet still asks for a password');
  check(!await page.locator('#device-username').isVisible() && await page.locator('#device-username').isDisabled(),'Direct Telnet still asks for a username');
  await page.locator('#device-host').fill('127.0.0.1');await page.locator('#device-port').fill(String(telnetSimulator.address().port));
  let directSent=await saveDevice(simulatorTarget);
  check(!directSent.password && !directSent.config.username && !directSent.config.password_ref && directSent.config.login_steps.length===0,'Direct Telnet submitted unwanted login fields');
  await (await deviceTools(simulatorTarget)).getByRole('button', {name: '编辑连接',exact:true}).click();
  check(await page.locator('#telnet-login-mode').inputValue()==='none','Saved direct Telnet did not reopen in direct mode');
  await page.locator('#device-auth-advanced > .detail-view-trigger').click();
  await page.locator('#device-transfer-options-tab').click();
  await page.locator('#device-transfer-mode').selectOption('custom');
  await page.locator('#device-transfer-host').fill('127.0.0.1');await page.locator('#device-transfer-port').fill(String(await unusedPort()));
  await page.locator('#device-transfer-user').fill('file-user');await page.locator('#device-transfer-auth').selectOption('password');
  await page.locator('#device-transfer-password').fill(passwords[2]);
  check(await page.locator('#device-transfer-remember-password').isVisible(),'Direct terminal hid independent transfer password saving');
  await page.locator('#device-auth-advanced > .detail-view-dialog').getByRole('button',{name:'返回',exact:true}).click();
  directSent=await saveDevice(simulatorTarget, true);
  check(!directSent.password && directSent.connection_passwords?.transfer===passwords[2] && !directSent.config.username,'Transfer credentials leaked into Telnet login');
  await page.evaluate(() => {
    window.pickerTransitions = 0;
    const picker = document.querySelector("#session-opening");
    new MutationObserver(records => { window.pickerTransitions += records.length; })
      .observe(picker, {attributeFilter: ["open"]});
  });
  await (await deviceDetails(simulatorTarget)).getByRole('button', {name: '打开终端',exact:true}).click();
  await page.locator('#session-terminal .xterm-rows').getByText('SIMULATED_DIRECT_ROOT', {exact:false}).waitFor();
  await page.waitForFunction(() => document.getElementById('session-open-submit').getAttribute('aria-busy') !== 'true');
  check(await page.evaluate(() => window.pickerTransitions === 0), "Opening a known target flashed a redundant device picker");
  check(simulatorSessions.size===1 && Buffer.concat(simulatorInput).length===0,'Direct Telnet sent unexpected login or command bytes');
  stage = "reuse direct Telnet terminal";
  await navigate('devices');
  const connectedDevice = await deviceDetails(simulatorTarget);
  await connectedDevice.locator('button.device-primary:visible')
    .and(connectedDevice.getByRole('button', {name: '打开终端',exact:true})).click();
  await page.locator('#session-terminal .xterm-rows').getByText('SIMULATED_DIRECT_ROOT', {exact:false}).waitFor();
  await page.locator('#session-open-submit').waitFor({state:'hidden'});
  check(simulatorSessions.size===1,'The same device created a duplicate terminal');
  await navigate('devices');
  const simulatedDevice = await deviceDetails(simulatorTarget);
  await simulatedDevice.getByRole('button',{name:'更多操作',exact:true}).click();
  await page.locator('.device-details-dialog[open]').getByRole('button',{name:'删除设备',exact:true}).click();
  await page.locator('#change-dialog[open]').waitFor();
  check(await page.locator('dialog[open]').count() === 1, 'The deletion review must replace the action menu');
  check((await page.locator('#change-apply').textContent()).includes('关闭 1 个终端'),'Deleting direct Telnet did not review its open connection');
  const cleanupSummary=await page.locator('#change-summary').textContent();
  check(cleanupSummary.includes('1 个本地连接') && cleanupSummary.includes('专属的临时文件') && cleanupSummary.includes('主机指纹') && cleanupSummary.includes('远端业务'),'Deletion did not explain automatic local cleanup and preserved shared resources');
  await applyChange();await card(simulatorTarget).waitFor({state:'detached'});
  await page.locator('#device-feedback').filter({hasText:'本地连接和临时资源已清理'}).waitFor();
  check(Buffer.concat(simulatorInput).length===0,'Deletion sent an unexpected command to the direct terminal');
  completed.push('direct Telnet preserves separate SSH transfer credentials, opens and reuses a terminal with one click and zero automatic input, and closes on deletion');

  stage = "Telnet simple login";
  devices.push(telnet);
  await page.locator("#add-device").click();
  await page.locator("#device-options-toggle").click();
  await page.locator("#device-name").fill(telnet);
  await page.locator("#device-protocol").selectOption("telnet");
  await page.locator("#device-host").fill("127.0.0.1");
  await page.locator("#device-port").fill(String(await unusedPort()));
  await page.locator("#telnet-login-mode").selectOption("user-password");
  await page.locator("#device-username").fill("telnet-user");
  await page.locator("#device-auth").selectOption("password");
  await page.locator("#device-password").fill(passwords[2]);
  await saveDevice(telnet);
  state = await api("admin");
  const telnetConfig = state.targets.find(item => item.name === telnet).config;
  check(telnetConfig.login_steps.length === 2, "Telnet login did not save the two simple steps");
  check(telnetConfig.login_steps[0].send === "telnet-user" && telnetConfig.login_steps[1].send_ref === telnetConfig.password_ref && !Object.hasOwn(telnetConfig.login_steps[1], "send"), "Telnet password was not represented by its saved reference");
  await (await deviceTools(telnet)).getByRole("button", {name: "编辑连接", exact: true}).click();
  check(await page.locator("#telnet-login-mode").inputValue() === "user-password", "Telnet simple login did not reopen in the simple form");
  await page.locator("#close-device-editor").click();
  completed.push("Telnet simple login configuration");

  stage = "quick password update and vault unlock";
  await deviceDetails(ssh);
  await deviceCommand(page,"更新密码");
  let submitted = 0, passwordID, checks = 0, allowReceipt = false;
  const updatePath = "**/ui/api/admin/target.password.set", statusPath = "**/ui/api/admin/target.password.status";
  await page.route(updatePath, async route => {
    submitted++;
    passwordID = route.request().postDataJSON().request_id;
    check((await route.fetch()).ok(), "Fixture password update failed");
    await route.abort();
  });
  await page.route(statusPath, async route => {
    const request = route.request().postDataJSON();
    check(request.request_id === passwordID && request.name === ssh && !("password" in request),
      "Recovery did not query the original password receipt");
    checks++;
    if (allowReceipt) return route.continue();
    if (checks === 1) return route.abort();
    await route.fulfill({json:{ok:true,result:{...request,state:"not_found",remote_checked:false}}});
  });
  await page.locator('#device-password-new').fill(passwords[0]);
  const savePassword = page.locator('#device-password-save');
  await savePassword.click();
  await page.locator('#device-password-save:enabled').waitFor();
  check(await savePassword.innerText()==="查询保存结果" && await page.locator('#device-password-new').inputValue()==="",
    "Lost password response reopened the write instead of checking its receipt");
  check(await page.evaluate(secret=>!JSON.stringify(sessionStorage).includes(secret),passwords[0]),
    "Password journal leaked the submitted password");
  await savePassword.click();
  await page.locator('#device-password-save:enabled').waitFor();
  check(submitted===1 && checks>=2 && await savePassword.innerText()==="查询保存结果",
    "Missing password receipt allowed a second submission");
  const reviewPassword = page.getByRole('button',{name:'已核对，另行填写',exact:true});
  await reviewPassword.click();
  await page.locator('#device-password-save:enabled').waitFor();
  if (await page.locator('#device-password-new').isHidden()) {
    check((await page.locator('#device-password-error').innerText()).includes('配置已变化'),
      'An out-of-date revision did not block a replacement');
    await page.locator('#device-password-close').click();
    await deviceDetails(ssh);
    await deviceCommand(page,"更新密码");
    await reviewPassword.click();
  }
  await page.locator('#device-password-new').waitFor();
  check(submitted===1 && await page.locator('#device-password-new').isVisible() &&
    await page.locator('#device-password-new').inputValue()==="", "Review must not resubmit or prefill a password");
  await page.locator('#device-password-close').click();
  allowReceipt=true;
  await deviceDetails(ssh);
  await deviceCommand(page,"更新密码");
  await page.locator('#device-password-dialog').waitFor({state:'hidden'});
  check(submitted===1 && checks>=3,"Reopening the editor lost the recoverable password request");
  await page.unroute(updatePath);
  await page.unroute(statusPath);
  completed.push("lost password update and status recovered once without replay");
  state = await api('admin');
  check(state.targets.find(item=>item.name===ssh).config.password_ref.startsWith('vault:'), 'Quick password update did not retain persistent storage');
  await navigate('settings');
  await page.locator('[data-setting=credentials]').click();
  await page.locator('#vault-lock').click();
  await page.getByText('已保存的密码需要解锁',{exact:true}).waitFor();
  state = await api('admin');
  check(state.targets.every(item=>item.authentication.state==='locked'), 'Lock did not show all saved device passwords as locked');
  await navigate('devices');
  await (await deviceDetails(ssh)).getByRole('button', {name: '解锁密码',exact:true}).click();
  await finishVaultDialog();
  state = await api('admin');
  check(state.targets.every(item=>item.authentication.state==='ready'), 'One vault unlock did not restore every device');
  completed.push('small password editor and a single vault unlock restore all saved device credentials');

  stage = "remember available legacy password without re-entry";
  const legacy='ux-memory-'+suffix;
  devices.push(legacy);
  state = await api('admin');
  await api('admin/target.save','POST',{name:legacy,mode:'create',config:{protocol:'ssh',host:'127.0.0.1',port:await unusedPort(),username:'smoke-user'},password:passwords[1],remember_password:false,dry_run:false,expected_revision:state.revision});
  await page.locator('#refresh-workspace').click();
  await deviceDetails(legacy);
  await deviceCommand(page,"记住 / 更新密码");
  check(await page.locator('#device-password-new').inputValue()==='', 'Memory migration exposed its secret');
  await page.locator('#device-password-save').click();
  await page.locator('#device-password-dialog').waitFor({state:'hidden'});
  state=await api('admin');
  check(state.targets.find(item=>item.name===legacy).config.password_ref.startsWith('vault:'),'Available legacy password was not remembered');
  completed.push('legacy in-memory password migrated with no password re-entry');

  stage = "device deletion preview and single confirmation";
  const legacyDevice = await deviceDetails(legacy);
  await legacyDevice.getByRole('button',{name:'更多操作',exact:true}).click();
  await page.locator('.device-details-dialog[open]').getByRole('button',{name:'删除设备',exact:true}).click();
  await page.locator('#change-dialog[open]').waitFor();
  check((await page.locator('#change-summary').textContent()).includes('历史'), 'Deletion did not explain history retention');
  await applyChange();
  await card(legacy).waitFor({state:'detached'});
  completed.push('device deletion uses a previewed plan and keeps credential recovery versions');

  stage = "device package export, import, and duplicate review";
  await assertDevicePackages(ssh, telnet, suffix);
  completed.push("device package group export, credential filtering, local-only preview, rename, repeat detection and 320px review");

  stage = "legacy shortcut command compatibility";
  await navigate("operations");
  check(await page.locator("#page-heading").textContent() === "常用任务", "The workflow page title changed");
  check(await page.locator("#single-command-panel").isHidden(), "Shortcut commands opened by default");
  check(await page.locator("#toggle-shortcut-commands").isHidden(), "Empty shortcut list is still offered");
  state = await api("admin");
  const legacyTemplate = {kind:"exec", description:"Browser smoke configuration only",
    command:"printf 'not executed by usability smoke\\n'", timeout:12};
  templates.push(operation);
  await api("admin/template.create", "POST", {name:operation, config:legacyTemplate,
    expected_revision:state.revision, dry_run:false});
  await page.locator("#refresh-workspace").click();
  await page.getByRole("button", {name:"旧快捷命令", exact:true}).click();
  check(await page.locator("#add-template").count() === 0, "A second command creation path is still offered");
  await templateCard(operation).waitFor({state: "visible"});
  check(await page.locator("#change-dialog").isHidden(), "Saving local command text opened an unnecessary confirmation");
  await templateCard(operation).getByRole("button", {name: "编辑命令", exact: true}).click();
  await page.locator("#template-description").fill("Updated configuration only");
  await page.locator('#template-form button[type="submit"]').click();
  await templateCard(operation).getByText("Updated configuration only", {exact: true}).waitFor();
  state = await api("admin");
  check(state.operation_templates.find(item => item.name === operation).config.timeout === 12, "Operation editing lost the timeout");
  await templateCard(operation).getByRole("button", {name: "管理命令", exact: true}).click();
  await templateCard(operation).getByRole("button", {name: "删除命令", exact: true}).click();
  await page.locator("#change-dialog[open]").waitFor();
  await applyChange();
  await templateCard(operation).waitFor({state: "detached"});
  await page.locator("#close-shortcut-commands").click();
  await page.locator("#single-command-panel").waitFor({state: "hidden"});
  check(await page.locator("#toggle-shortcut-commands").isHidden(), "The last deleted shortcut still leaves the shortcut entry visible");
  completed.push("workflow entry and existing shortcut editing, deletion and timeout compatibility");

  stage = "mobile layouts";
  await page.setViewportSize({width: 390, height: 844});
  for (const view of ["sessions", "devices", "operations", "tasks", "testing", "settings"]) {
    await navigate(view);
    check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), "A console page overflows the mobile viewport");
  }
  await navigate("devices");
  await (await deviceTools(ssh)).getByRole("button", {name: "编辑连接", exact: true}).click();
  check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), "The device editor overflows the mobile viewport");
  await page.locator("#close-device-editor").click();
  completed.push("mobile pages and device editor fit");

  stage = "final safety checks";
  await assertSafeState(expectedHome);
  check(!failures.length, "The browser reported a page error");
  check(!blocked.length, "The console attempted an unexpected network or remote action");
  completed.push("no page errors, real-device actions, or plaintext secrets in storage or exports");
}

(async () => {
  let error;
  try { await main(); }
  catch (caught) { error = caught; await writeFailure?.(); }
  try {
    await removeCreatedResources();
    if (homeVerified) {
      const state = await api("admin");
      check(state.targets.length === 0 && state.operation_templates.length === 0 && state.credentials.length === 0, "Disposable smoke resources were not removed");
    }
  } catch (cleanupError) {
    if (!error) { error = cleanupError; stage = "cleanup"; }
  } finally {
    if (browser) await browser.close();
    for (const socket of simulatorSockets) socket.destroy();
    if (telnetSimulator) await new Promise(resolve=>telnetSimulator.close(resolve));
  }
  // Playwright call logs may include input values or navigation URLs. Redact
  // both before exposing enough detail to diagnose a repeatable regression.
  console.log(JSON.stringify({ok: !error, completed, ...(error ? {failedAt: stage, errorType: error.name, message: safeErrorMessage(error), ...(String(error.message).includes('ERR_UNSAFE_PORT') ? {uiPort:new URL(process.env.RMG_UI_URL).port} : {})} : {})}));
  process.exitCode = error ? 1 : 0;
})();
