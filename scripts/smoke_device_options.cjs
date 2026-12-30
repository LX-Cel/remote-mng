"use strict";

const observeFailure = require("./browser/failure-evidence.cjs");
let writeFailure;

// Actual browser coverage for the connection form. Uses the same disposable
// loopback daemon contract as smoke_console_usability.cjs; never connects a device.
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const crypto = require("node:crypto");
const completed = [], errors = [], forbidden = [];
const passwords = Array.from({length: 3}, () => crypto.randomBytes(24).toString("hex"));
let browser, page, stage = "environment";
const check = (value, message) => assert.ok(value, message);
const secretsAbsent = text => check(!passwords.some(value => text.includes(value)), "A temporary password escaped its input/request");
const api = (route, method = "GET", params = {}) => page.evaluate(({route, method, params}) => window.rmgDashboard.api(route, method, params), {route, method, params});
const card = name => page.locator("#device-list article").filter({has: page.getByRole("heading", {name, exact: true})});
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


const advanced = () => page.locator("#device-auth-advanced > .detail-view-dialog");
async function openAdvanced() {
  if (!await advanced().evaluate(dialog => dialog.open))
    await page.locator("#device-auth-advanced > .detail-view-trigger").click();
  await advanced().and(page.locator("dialog[open]")).waitFor();
}
async function openGroup(id) {
  await openAdvanced();
  await page.locator("#" + id + "-tab").click();
}
async function save(name, reviewRoute = false) {
  if (await advanced().evaluate(dialog => dialog.open)) {
    await advanced().getByRole("button", {name: "返回", exact: true}).click();
  }
  await page.locator('#device-save').click();
  await page.locator("#change-dialog[open], #vault-dialog[open], #device-editor-panel[hidden]").waitFor({state:"attached"});
  if (await page.locator("#vault-dialog").isVisible()) {
    // Hosts without a keyring ask the user to protect the disposable vault first.
    await page.locator("#vault-passphrase").fill(passwords[2]);
    await page.locator("#vault-confirm").fill(passwords[2]);
    await page.locator("#vault-submit").click();
  }
  await page.locator("#change-dialog[open], #device-editor-panel[hidden]").waitFor({state:"attached"});
  check(await page.locator("#change-dialog").isVisible() === reviewRoute, "Unexpected connection review state");
  for (const id of ["device-password", "device-jump-password", "device-transfer-password"]) check(await page.locator("#" + id).inputValue() === "", "Password input was not cleared after preview");
  secretsAbsent(await page.locator("#change-dialog").textContent());
  if (reviewRoute) await page.locator("#change-apply").click();
  await page.locator("#change-dialog").waitFor({state: "hidden"});
  await card(name).waitFor();
  return (await api("admin")).targets.find(item => item.name === name).config;
}
async function fill(id, value) { await page.locator("#" + id).fill(String(value)); }
async function select(id, value) { await page.locator("#" + id).selectOption(value); }

async function main() {
  const url = new URL(process.env.RMG_UI_URL || "");
  check(url.protocol === "http:" && ["127.0.0.1", "localhost", "[::1]"].includes(url.hostname) && url.hash, "An authenticated loopback UI is required");
  const home = process.env.RMG_SMOKE_HOME;
  check(home && path.isAbsolute(home), "A disposable home is required");
  const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
  browser = await chromium.launch({headless: true, ...(process.env.RMG_CHROME_PATH ? {executablePath: process.env.RMG_CHROME_PATH} : {})});
  const context = await browser.newContext({viewport: {width: 1440, height: 1000}});
  await context.route("**/*", route => {
    const request = route.request(), target = new URL(request.url());
    if (target.origin !== url.origin || request.method() === "POST" && !/^\/ui\/api\/admin\/(target\.save|target\.ssh-preview|config\.export|vault\.setup)$/.test(target.pathname)) {
      forbidden.push(target.pathname); return route.abort("blockedbyclient");
    }
    return route.continue();
  });
  page = await context.newPage();
  page.setDefaultTimeout(12000);
  page.on("pageerror", () => errors.push("pageerror"));
  url.searchParams.set("view", "devices");
  await page.goto(url.href);
  await page.locator("#device-list-empty").waitFor();
  const original = await api("admin");
  check(path.resolve(original.paths.home) === path.resolve(home) && original.targets.length === 0 && original.credentials.length === 0, "Refuse nonempty or unowned home");
  writeFailure = observeFailure(page, "devices");

  stage = "structured SSH, jump and independent transfer";
  const name = "options-browser";
  await page.locator("#add-device").click();
  await page.locator("#device-options-toggle").click();
  check(await page.locator("#device-advanced").count() === 0, "The old JSON configuration box remains");
  await fill("device-name", name); await fill("device-host", "127.0.0.1:9");
  await select("device-auth", "agent");
  check(!await page.locator("#device-remember-password-field").isVisible(), "Unused password controls are visible");
  await openAdvanced();
  check(await page.locator("#device-editor-panel details, #device-editor-panel summary").count() === 0,
    "Device settings should use buttons and a dialog");
  await advanced().getByRole("button", {name: "返回", exact: true}).click();
  check(await page.locator("#device-auth-advanced > .detail-view-trigger").evaluate(element => document.activeElement === element),
    "Returning from the detail button did not restore focus to it");
  await openAdvanced();
  await fill("device-cols", 1001);
  await advanced().getByRole("button", {name: "返回", exact: true}).click();
  await page.locator("#device-save").click();
  await advanced().and(page.locator("dialog[open]")).waitFor();
  check(await page.locator("#device-cols").evaluate(element => document.activeElement === element),
    "An invalid advanced field was not focused in its settings group");
  await fill("device-cols", 132); await fill("device-rows", 42); await fill("device-timeout", 25); await fill("device-transfer-timeout", 900);
  await openGroup("device-ssh-options");
  await fill("device-known-hosts", "/fixture/known_hosts"); await select("device-ssh-config-mode", "none");
  await openGroup("device-route-options"); await select("device-route", "jump");
  await fill("device-jump-host", "127.0.0.1"); await fill("device-jump-port", 9); await fill("device-jump-user", "jump-user");
  await select("device-jump-auth", "password"); await fill("device-jump-password", passwords[0]);
  await openGroup("device-transfer-options"); await select("device-transfer-mode", "custom");
  await fill("device-transfer-host", "127.0.0.1"); await fill("device-transfer-port", 9); await fill("device-transfer-user", "file-user");
  await select("device-transfer-auth", "password"); await fill("device-transfer-password", passwords[1]);
  await advanced().getByRole("button", {name:"返回", exact:true}).click();
  check((await api("admin")).credentials.length === 0, "The draft stored credentials before submission");
  const first = await save(name);
  check(first.host === "127.0.0.1" && first.port === 9, "A pasted endpoint must supply the host and port");
  check(first.cols === 132 && first.rows === 42 && first.connect_timeout === 25 && first.transfer_timeout === 900 && first.ssh_config.length === 0, "Structured terminal/SSH values were not saved");
  check(first.jump.username === "jump-user" && first.transfer.username === "file-user" && first.jump.password_ref && first.transfer.password_ref, "Nested endpoints/password references were not saved");
  secretsAbsent(JSON.stringify(first));
  completed.push("one submit configures SSH, jump and transfer; draft stores no secrets");

  stage = "round trip and temporary credential preservation";
  await (await deviceTools(name)).getByRole("button", {name: "编辑连接", exact: true}).click();
  await openAdvanced();
  const repeated = await save(name);
  assert.deepEqual(repeated, first, "Opening and saving the form changed existing settings");
  check((await api("admin")).credentials.length === 2, "Editing created extra passwords");
  completed.push("unchanged edit preserves endpoints and password references");

  stage = "switch route to proxy";
  await (await deviceTools(name)).getByRole("button", {name: "编辑连接", exact: true}).click();
  await openGroup("device-route-options");
  await select("device-route", "socks5"); await fill("device-proxy-host", "127.0.0.1"); await fill("device-proxy-port", 1080);
  const proxied = await save(name, true);
  check(!proxied.jump && proxied.proxy.type === "socks5" && proxied.proxy.port === 1080 && proxied.transfer.password_ref === first.transfer.password_ref, "Proxy switch retained a stale jump or lost transfer authentication");
  completed.push("route selector replaces jump with SOCKS5 without losing transfer settings");

  stage = "Independent file login uses its effective port, not the SSH menu port";
  const menu = "menu-board";
  const config = {protocol:"ssh", host:"127.0.0.1", port:2222, username:"shell-user",
    login_steps:[{expect:"menu:", send:"1"}], transfer:{host:"127.0.0.1", username:"file-user"}};
  await api("admin/target.save", "POST", {name:menu, mode:"create", config, dry_run:false,
    expected_revision:(await api("admin")).revision});
  await page.evaluate(() => window.rmgDashboard.refreshAdmin());
  await page.route("**/ui/api/files/list", route => {
    assert.equal(route.request().postDataJSON().target, menu);
    return route.fulfill({status:400, json:{ok:false, error:{code:"authentication_failed", message:"login required"}}});
  }, {times:1});
  await (await deviceDetails(menu)).getByRole("button",{name:"传文件",exact:true}).click();
  await page.locator("#device-password-dialog").waitFor();
  assert.equal(await page.locator("#device-password-address").innerText(), "file-user@127.0.0.1:22");
  await page.keyboard.press("Escape");
  completed.push("resolved file account and destination in password prompt");

  stage = "Keep a pasted Telnet connection when expanding settings";
  await page.locator("#add-device").click();
  await fill("device-host", "telnet 127.0.0.1 9");
  await page.locator("#device-options-toggle").click();
  await page.waitForFunction(() => document.querySelector("#device-protocol").value === "telnet");
  assert.equal(await page.locator("#device-host").inputValue(), "127.0.0.1");
  assert.equal(await page.locator("#device-port").inputValue(), "9");
  assert.equal(await page.locator("#telnet-login-mode").inputValue(), "none");
  stage = "Cancel and restore only the pasted address without a discard prompt";
  await page.locator("#close-device-editor").click();
  assert(await page.locator("#device-editor-panel").isHidden(), "Cancelling a parsed address asked to discard");
  await page.getByRole("button", {name:"恢复填写", exact:true}).click();
  assert.equal(await page.locator("#device-host").inputValue(), "telnet 127.0.0.1 9");
  await page.locator("#device-options-toggle").click();
  await page.waitForFunction(() => document.querySelector("#device-protocol").value === "telnet");
  assert.equal(await page.locator("#device-port").inputValue(), "9");
  await fill("device-name", "telnet-options");
  stage = "Telnet independent transfer and responsive form";
  await openAdvanced();
  check(await page.locator("#device-route-options-tab").isHidden(), "SSH route controls remained visible for Telnet");
  await openGroup("device-transfer-options"); await select("device-transfer-mode", "custom");
  await fill("device-transfer-host", "127.0.0.1"); await fill("device-transfer-port", 9); await fill("device-transfer-user", "telnet-files"); await select("device-transfer-auth", "agent");
  const telnet = await save("telnet-options");
  check(telnet.protocol === "telnet" && telnet.transfer.username === "telnet-files", "Telnet file endpoint was not saved");
  await (await deviceTools("telnet-options")).getByRole("button", {name: "编辑连接", exact: true}).click();
  await openGroup("device-transfer-options");
  for (const width of [390, 768, 1440]) {
    await page.setViewportSize({width, height: 1000});
    check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), "Advanced form overflows a viewport");
  }
  await advanced().scrollIntoViewIfNeeded();
  if (process.env.RMG_SMOKE_SCREENSHOT) await page.screenshot({path: process.env.RMG_SMOKE_SCREENSHOT});
  completed.push("Telnet file endpoint and responsive advanced form");

  stage = "no remote actions or persisted secrets";
  secretsAbsent(JSON.stringify(await api("admin/config.export", "POST")));
  secretsAbsent(await page.evaluate(() => JSON.stringify({local: {...localStorage}, session: {...sessionStorage}})));
  async function scan(directory) {
    for (const entry of await fs.readdir(directory, {withFileTypes: true})) {
      const file = path.join(directory, entry.name);
      if (entry.isSymbolicLink()) continue;
      if (entry.isDirectory()) await scan(file);
      else if (entry.isFile() && (await fs.stat(file)).size) secretsAbsent((await fs.readFile(file)).toString("utf8"));
    }
  }
  await scan(home);
  check(!errors.length && !forbidden.length, "Browser error or unexpected remote action occurred");
  completed.push("no remote connections, browser errors or password persistence");
}

(async () => {
  let failure;
  try { await main(); } catch (error) {
    await writeFailure?.();
    let message = String(error.message || error);
    for (const value of [...passwords, process.env.RMG_UI_URL].filter(Boolean)) message = message.split(value).join("[redacted]");
    failure = {stage, message: message.replace(/([#?&]token=)[^\s"']+/g, "$1[redacted]").slice(0, 2200)};
  } finally { if (browser) await browser.close(); }
  console.log(JSON.stringify({ok: !failure, completed, ...(failure ? {failure} : {})}));
  process.exitCode = failure ? 1 : 0;
})();
