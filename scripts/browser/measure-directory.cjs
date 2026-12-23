"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");

// Use the disposable loopback manager. Only substitute reads in the browser.
// No fake device is persisted or contacted, even if an action fires by mistake.
module.exports = async function measureDirectory(page, evidence) {
  await page.setViewportSize({width: 1360, height: 860});
  await page.locator("[data-view=devices]").click();
  const prototype = await page.evaluate(async () => (await window.rmgDashboard.api("admin")).targets[0]);
  assert.equal(prototype.name, "motion-loopback");
  assert.equal(prototype.config.host, "127.0.0.1");
  const devices = Array.from({length:1000}, (_, index) => ({
    ...prototype, name: "lab-" + String(index).padStart(4, "0"),
    target_generation: "fixture-" + index,
    config: {...prototype.config, protocol:index % 2 ? "ssh" : "telnet"},
  }));
  let writes = 0;
  const readings = devices.map(({name, target_generation, target_config_fingerprint}) =>
    ({name, target_generation, target_config_fingerprint}));
  const origin = new URL(page.url()).origin;
  const routeSamples = async route => {
    const address = new URL(route.request().url());
    if (address.origin !== origin || route.request().method() !== "GET") {
      writes++;
      return route.abort();
    }
    const admin = address.pathname === "/ui/api/admin";
    if (!admin && address.pathname !== "/ui/api/overview") return route.fallback();
    const response = await route.fetch(), json = await response.json();
    json.result.targets = admin ? devices : readings;
    await route.fulfill({response, json});
  };
  await page.route("**/ui/api/**", routeSamples);
  try {
    await page.evaluate(() => window.rmgDashboard.refreshAdmin());
    const list = page.locator("#device-list");
    await list.locator('[data-device-name="lab-0000"]').waitFor();
    assert.equal(await list.locator(".device-row").count(), devices.length);

    const measurements = [];
    for (const colorScheme of ["light", "dark"]) {
      await page.emulateMedia({colorScheme});
      const sample = await page.evaluate(async () => {
        const list = document.querySelector("#device-list"), search = document.querySelector("#device-search");
        const frame = () => new Promise(requestAnimationFrame);
        const round = number => Number(number.toFixed(2));
        const searchMs = [], filterMs = [], selectMs = [], frames = [], longTasks = [];
        let shifts = 0;
        const collect = entries => {
          for (const entry of entries) {
            if (entry.entryType === "longtask") longTasks.push(round(entry.duration));
            if (entry.entryType === "layout-shift" && !entry.hadRecentInput) shifts += entry.value;
          }
        };
        const observer = new PerformanceObserver(entries => collect(entries.getEntries()));
        list.scrollTop = 0;
        for (let i = 0; i < 20; i++) await frame();
        const sample = async (values, perform, expectedRows) => {
          await frame();
          const start = performance.now();
          perform();
          // Include synchronous style and layout work, not just the JS handler.
          const height = list.scrollHeight;
          values.push(round(performance.now() - start));
          if (!height || list.querySelectorAll(".device-row").length !== expectedRows) throw Error("Missing rows");
          await frame();
        };
        observer.observe({entryTypes:["longtask","layout-shift"]});
        for (const [query, rows] of [["l",1000], ["lab",1000], ["lab-",1000], ["lab-0",1000],
          ["lab-09",100], ["lab-099",10], ["lab-0999",1], ["lab-099",10], ["lab-09",100], ["",1000]]) {
          await sample(searchMs, () => {
            search.value = query;
            search.dispatchEvent(new Event("input", {bubbles:true}));
          }, rows);
        }
        for (const protocol of ["ssh","telnet","all","ssh","all"]) {
          await sample(filterMs, () => document.querySelector("#device-filter-" + protocol).click(), protocol === "all" ? 1000 : 500);
        }
        for (const index of [1,2,3,4,5,0]) {
          await sample(selectMs, () => list.querySelectorAll(".device-name")[index].click(), 1000);
        }
        collect(observer.takeRecords());
        observer.disconnect();
        const duringChanges = {searchMs, filterMs, selectMs, longTasks:[...longTasks]};
        shifts = 0;
        longTasks.length = 0;
        for (let i = 0; i < 18; i++) await frame();
        observer.observe({entryTypes:["longtask","layout-shift"]});
        const height = list.scrollHeight;
        let previous = await frame();
        for (let i = 0; i < 180; i++) {
          list.scrollTop += 44;
          const time = await frame();
          frames.push(time - previous);
          previous = time;
        }
        collect(observer.takeRecords());
        observer.disconnect();
        frames.sort((a,b) => a-b);
        return {duringChanges, frames:frames.length, fps:round(180000 / frames.reduce((a,b) => a+b)),
          p95:round(frames[170]), above25ms:frames.filter(ms => ms > 25).length, longTasks, shifts,
          scrollTop:list.scrollTop, heightChange:list.scrollHeight - height};
      });
      assert.equal(sample.heightChange, 0);
      assert.equal(sample.scrollTop, 7920);
      measurements.push({colorScheme, ...sample});
    }

    // Offscreen ranges remain in the tab order. Moving focus never changes
    // the selected device. Only an explicit selection changes the actions.
    const search = page.locator("#device-search");
    await search.focus();
    await search.press("ArrowDown");
    await page.keyboard.press("End");
    await page.locator('[data-device-name="lab-0999"] .device-summary:focus').waitFor();
    await page.locator('[data-device-name="lab-0000"] [aria-current=true]').waitFor({state:"attached"});
    await page.keyboard.press("Escape");
    await page.locator("#device-search:focus").waitFor();
    await search.fill("lab-0999");
    assert.ok(await page.locator("#device-workspace-detail").isHidden());
    await search.press("Enter");
    await page.locator("#device-workspace-detail h2", {hasText:"lab-0999"}).first().waitFor();
    assert.equal(writes, 0);
    console.log("1,000 device directory", JSON.stringify(measurements));
    if (evidence) await fs.writeFile(path.join(evidence,"directory.json"), JSON.stringify(measurements, null, 2));
  } finally {
    await page.unroute("**/ui/api/**", routeSamples);
  }
};
