"use strict";

const chooseActivityKind = require("./browser/activity-kind.cjs");

const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs/promises");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");

async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert.ok(["127.0.0.1", "localhost", "[::1]"].includes(url.hostname));
  const sessions = JSON.parse(process.env.RMG_SMOKE_SESSIONS);
  const browser = await chromium.launch({executablePath: process.env.RMG_CHROME_PATH});
  let failure;
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    page.setDefaultTimeout(12000);
    await page.context().route("**/*", route => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
    await page.goto(url.toString());
    await page.waitForFunction(() => window.rmgDashboard?.hasToken());
    const admin = await page.evaluate(() => window.rmgDashboard.api("admin"));
    assert.equal(path.resolve(admin.paths.home), path.resolve(process.env.RMG_SMOKE_HOME));
    failure = observeFailure(page, "sessions");
    await page.locator('[data-view="sessions"]').click();
    await page.waitForFunction(() => document.querySelector("#session-count").textContent === "2 个当前连接");
    const rows = page.locator("#session-list button");
    assert.equal(await rows.count(), 2);
    assert.match(await rows.allTextContents().then(parts => parts.join(" ")), /控制 · Build Agent/);
    assert.match(await rows.allTextContents().then(parts => parts.join(" ")), /控制 · Debug Agent/);
    let takeovers = 0;
    page.on("request", request => { if (request.method() === "POST" && new URL(request.url()).pathname.endsWith("/claim")) takeovers++; });
    await page.locator(`[data-session-id="${sessions[0]}"]`).click();
    await page.waitForFunction(() => document.querySelector("#session-source").textContent.includes("Build Agent"));
    await page.locator("#refresh-workspace").click();
    await page.waitForFunction(id => document.querySelector('#session-list [aria-pressed="true"]')?.dataset.sessionId === id, sessions[0]);
    assert.equal(takeovers, 0);
    await page.reload();
    await page.waitForFunction(() => document.querySelector("#session-source").textContent.includes("Build Agent"));
    assert.equal(takeovers, 0);
    await page.locator("#term-list-toggle").click();
    await page.locator("#session-search").fill("agent-debug");
    await page.waitForFunction(() => document.querySelector("#session-count").textContent === "1 个当前连接");
    assert.equal(await rows.count(), 1);
    assert.match(await rows.first().innerText(), /Debug Agent/);
    await page.locator("#session-search").fill("");
    await page.locator('[data-session-scope="disconnected"]').click();
    assert.equal(await page.locator('[data-session-scope="disconnected"]').getAttribute("aria-pressed"), "true");
    await page.waitForFunction(() => document.querySelector("#session-count").textContent === "151 条历史");
    assert.equal(await rows.count(), 25);
    assert.match(await rows.first().innerText(), /创建 · 历史验证/);
    assert.match(await rows.first().innerText(), /因版本更新关闭/);
    await page.locator("#session-history-next").click();
    await page.waitForFunction(() => document.querySelector("#session-history-page").textContent === "2 / 7");
    await page.locator("#session-search").fill("archived-session-000");
    await page.waitForFunction(() => document.querySelector("#session-count").textContent === "1 条历史");
    await rows.first().click();
    await page.waitForFunction(() => document.querySelector("#session-disconnect").textContent.includes("history-update") &&
      document.querySelector("#session-source").textContent.includes("历史验证"));
    assert.equal(takeovers, 0);

    await page.locator('[data-view="devices"]').click();
    const device = page.locator("#device-workspace-detail");
    await page.locator('[data-device-name="sessions-loopback"]').getByRole("button", {name: /^sessions-loopback.*(?:SSH|Telnet)/i}).click();
    const terminals = device.locator('[data-activity-kind="session"]');
    await terminals.getByText("可接管终端 2").waitFor();
    const commands = device.locator('[data-activity-kind="command"]');
    await commands.getByText("执行中命令 1").waitFor();
    await commands.click();
    const command = page.locator(`#activity-list [data-activity-id="${process.env.RMG_SMOKE_COMMAND_ID}"]`);
    await command.waitFor();
    assert.match(await command.innerText(), /Build Agent/);
    await command.getByRole("button", {name: "查看输出"}).click();
    await page.locator("#log-description", {hasText: process.env.RMG_SMOKE_COMMAND_ID}).waitFor();
    await fs.writeFile(process.env.RMG_SMOKE_RELEASE_COMMAND, "finish");
    await page.locator('[data-view="devices"]').click();
    await commands.waitFor({state: "hidden"});
    await page.locator("#open-device-activities").click();
    await chooseActivityKind(page, "command");
    await page.locator("#activity-more-filters").click();
    await page.locator("#activity-state").selectOption("finished");
    assert.equal(await page.locator("dialog[open]").count(), 1);
    if (process.env.RMG_BROWSER_EVIDENCE) {
      await fs.mkdir(process.env.RMG_BROWSER_EVIDENCE, {recursive: true});
      await page.locator("#activity-context-dialog").screenshot({
        path: path.join(process.env.RMG_BROWSER_EVIDENCE, "activity-filters.png"), animations: "disabled"
      });
    }
    await page.keyboard.press("Escape");
    await page.locator('#activity-more-filters[aria-expanded="false"]:focus').waitFor();
    assert.ok(await page.locator("#activity-context-dialog").isVisible());
    await command.waitFor();
    await command.getByRole("button", {name: "查看输出"}).click();
    const output = page.locator("#log-output", {hasText: "received activity marker"});
    await output.waitFor();
    await page.locator("#refresh-workspace").click();
    await page.locator("#refresh-workspace:not([aria-busy])").waitFor();
    for (const width of [390, 1360]) {
      await page.setViewportSize({width, height: 844});
      assert.ok(await output.isVisible(), "A command log is independent of the task archive");
      assert.ok(await page.locator("#task-search").isHidden());
      assert.ok(await page.locator("#log-return").isVisible());
    }
    await page.locator("#log-return").click();
    await page.locator("#device-activities").waitFor();
    await page.locator('[data-pane="archive"]').click();
    await page.getByRole("heading",{name:"还没有归档任务"}).waitFor();
    assert.ok(await output.isHidden());
    assert.equal(takeovers, 0);
    await page.locator('[data-view="devices"]').click();
    assert.equal(await device.locator('[data-activity-kind="job"]').isVisible(), false);
    await terminals.click();
    await page.waitForFunction(() => document.querySelector("#activity-count").textContent === "共 2 条操作");
    const activity = page.locator("#activity-list article");
    assert.deepEqual((await activity.evaluateAll(rows => rows.map(row => row.dataset.activityId))).sort(), [...sessions].sort());
    await page.locator("#activity-more-filters").click();
    await page.locator("#activity-source").fill("agent-debug");
    await page.waitForFunction(() => document.querySelector("#activity-count").textContent === "共 1 条操作");
    await page.locator('#activity-more-filters[aria-expanded="true"]').click();
    assert.ok(await page.locator("#activity-advanced-filters").isHidden());
    assert.equal(await activity.getAttribute("data-activity-id"), sessions[1]);
    await activity.getByRole("button", {name: "记录编号"}).click();
    const identity = page.getByRole("dialog", {name: "记录编号", exact: true});
    await identity.getByText("agent-debug", {exact: true}).waitFor();
    await identity.getByRole("button", {name: "返回", exact: true}).click();
    await activity.getByRole("button", {name: "查看终端"}).click();
    await page.waitForFunction(id => document.querySelector("#session-source").textContent.includes(id), sessions[1]);
    assert.equal(takeovers, 0);

    // Open device operations without leaving the selected terminal.
    await page.locator("#term-more").click();
    await page.getByRole("button", {name:"查看设备执行记录",exact:true}).click();
    await page.locator("#activity-heading").waitFor();
    assert.ok(await page.locator("#activity-context-dialog[open]").isVisible());
    const binding = JSON.parse(await page.locator("#activity-target").inputValue());
    assert.equal(binding[0], "sessions-loopback");
    assert.ok(binding[1]);
    assert.equal(await page.locator("#activity-kind").inputValue(), "");
    assert.ok(await page.locator('[data-page="sessions"] #device-activities').isVisible());
    assert.ok(await page.locator("#session-terminal").isVisible());
    assert.equal(takeovers, 0);

    // The task page reuses the same catalog, including time filtering over old pages.
    await page.locator("#close-device-activities").click();
    await page.locator('[data-view="tasks"]').click();
    await page.locator("#task-activities").click();
    await page.locator("#activity-more-filters").click();
    await page.locator('#activity-period').selectOption("86400");
    await page.locator("#activity-source").fill("earlier-agent");
    await page.waitForFunction(() => document.querySelector("#activity-count").textContent === "没有匹配的操作记录");
    await page.locator('#activity-period').selectOption("");
    await page.locator("#activity-state").selectOption("finished");
    await page.locator("#activity-source").fill("earlier-agent");
    await page.waitForFunction(() => document.querySelector("#activity-count").textContent === "共 151 条操作");
    assert.equal(await page.locator("dialog[open]").count(), 0);
    await page.locator('#activity-more-filters[aria-expanded="true"]').click();
    await page.locator("#activity-next").click();
    await page.waitForFunction(() => document.querySelector("#activity-page").textContent === "2 / 7");
    await page.locator("#activity-query").fill("archived-session-000");
    await page.waitForFunction(() => document.querySelector("#activity-count").textContent === "共 1 条操作");
    assert.equal(await activity.getAttribute("data-activity-id"), "archived-session-000");
    // Manual refresh uses the same overview path as the automatic refresh.
    const isArchiveRead = request => request.method() === "GET" &&
      new URL(request.url()).pathname === "/ui/api/tasks";
    const loaded = page.waitForResponse(response => isArchiveRead(response.request()) && response.ok());
    await page.locator('[data-workspace-switch="tasks"] [data-pane="archive"]').click();
    await loaded;
    for (const pane of ["activity", "pending"]) {
      await page.locator('[data-workspace-switch="tasks"] [data-pane="' + pane + '"]').click();
      const archiveReads = await page.evaluate(async () => {
        const fetch = window.fetch;
        let count = 0;
        window.fetch = (resource, options) => {
          if (new URL(resource, location.href).pathname === "/ui/api/tasks" && options?.method === "GET") count++;
          return fetch(resource, options);
        };
        try { await window.rmgDashboard.refreshOverview(); }
        finally { window.fetch = fetch; }
        return count;
      });
      assert.equal(archiveReads, 0, "Overview refresh must leave the hidden task archive alone");
    }
    console.log("Chromium passed: device activity counts, source-scoped lookup, read-only drill-down, complete history search and stable selection");
  } catch (error) {
    await failure?.();
    throw error;
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(String(error.stack || error).replace(/https?:\/\/[^\s)"']+/g, "[local URL]"));
  process.exitCode = 1;
});
