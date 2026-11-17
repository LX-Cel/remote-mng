"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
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
    await page.locator("#refresh-sessions").click();
    await page.waitForFunction(id => document.querySelector('#session-list [aria-pressed="true"]')?.dataset.sessionId === id, sessions[0]);
    assert.equal(takeovers, 0);
    await page.reload();
    await page.waitForFunction(() => document.querySelector("#session-source").textContent.includes("Build Agent"));
    assert.equal(takeovers, 0);
    await page.locator("#session-search").fill("agent-debug");
    await page.waitForFunction(() => document.querySelector("#session-count").textContent === "1 个当前连接");
    assert.equal(await rows.count(), 1);
    assert.match(await rows.first().innerText(), /Debug Agent/);
    await page.locator("#session-search").fill("");
    await page.locator("#session-state").selectOption("disconnected");
    await page.waitForFunction(() => document.querySelector("#session-count").textContent === "151 条历史");
    assert.equal(await rows.count(), 25);
    assert.match(await rows.first().innerText(), /创建 · 历史验证/);
    assert.match(await rows.first().innerText(), /因版本更新关闭/);
    await page.locator("#session-history-next").click();
    await page.waitForFunction(() => document.querySelector("#session-history-page").textContent === "2 / 7");
    await page.locator("#session-search").fill("archived-session-000");
    await page.waitForFunction(() => document.querySelector("#session-count").textContent === "1 条历史");
    await rows.first().click();
    await page.waitForFunction(() => document.querySelector("#session-disconnect").textContent.includes("history-update"));
    assert.match(await page.locator("#session-source").innerText(), /历史验证/);
    assert.equal(takeovers, 0);
    console.log("Chromium passed: independent Agent sources, complete active sessions, history pagination/search, disconnect reason and stable selection");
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
