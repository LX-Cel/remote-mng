"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const evidence = process.env.RMG_BROWSER_EVIDENCE;
const measureDirectory = require("./browser/measure-directory.cjs");

// Opt-in: report timings, never fail CI on the host's refresh rate.
async function measure(page) {
  const results = [];
  await page.setViewportSize({width: 1440, height: 900});
  for (const colorScheme of ["light", "dark"]) {
    await page.emulateMedia({colorScheme});
    await page.locator("[data-view=settings]").click();
    const sample = await page.evaluate(async () => {
      const frame = () => new Promise(requestAnimationFrame);
      const panel = document.createElement("section");
      panel.className = "panel glass-surface";
      const count = document.createElement("span");
      count.className = "badge";
      const log = document.createElement("pre");
      log.textContent = Array.from({length:10000}, (_, i) => i + "  编译输出  [build]  compiler output").join("\n");
      log.style.maxHeight = "450px";
      log.style.overflow = "auto";
      panel.append(count, log);
      const stage = document.querySelector("#workspace-stage");
      stage.prepend(panel);
      stage.scrollTop = 0;
      assertScroll();
      function assertScroll() {
        if (log.scrollHeight < 10000 || log.getBoundingClientRect().top >= innerHeight) throw Error("Long log is not visible");
      }
      const timings = [];
      let previous, longTasks = 0, shifts = 0;
      const shifted = new Set();
      const observer = new PerformanceObserver(list => {
        for (const entry of list.getEntries()) {
          if (entry.entryType === "longtask") longTasks++;
          if (entry.entryType === "layout-shift") {
            shifts += entry.value;
            for (const source of entry.sources) shifted.add(source.node === count ? "counter" : source.node?.tagName);
          }
        }
      });
      for (let i = 0; i < 24; i++) await frame();
      observer.observe({entryTypes:["longtask","layout-shift"]});
      for (let i = 0; i <= 180; i++) {
        const time = await frame();
        if (i) timings.push(time - previous);
        previous = time;
        log.scrollTop += 22;
        if (i % 12 === 0) window.rmgMotion.text(count, String(100 + i));
      }
      observer.disconnect();
      assertScroll();
      const scrolled = log.scrollTop;
      panel.remove();
      timings.sort((a,b) => a-b);
      return {frames:timings.length, scrolled, fps:+(180000 / timings.reduce((a,b) => a+b)).toFixed(1),
        p95:+timings[170].toFixed(2), above25ms:timings.filter(ms=>ms>25).length, longTasks, shifts, shifted:[...shifted]};
    });
    assert.ok(sample.scrolled > 3000);
    const navigation = await page.evaluate(async () => {
      const views = ["sessions", "devices", "operations", "tasks", "settings"];
      const frame = () => new Promise(requestAnimationFrame);
      const frames = [];
      let previous = await frame();
      for (let i = 0; i < 180; i++) {
        if (i % 18 === 0) document.querySelector("[data-view=" + views[i / 18 % views.length] + "]").click();
        const time = await frame();
        frames.push(time - previous);
        previous = time;
      }
      frames.sort((a,b) => a-b);
      return {switches:10, fps:+(180000 / frames.reduce((a,b) => a+b)).toFixed(1),
        p95:+frames[170].toFixed(2), above25ms:frames.filter(ms=>ms>25).length};
    });
    results.push({colorScheme, ...sample, navigation});
  }
  console.log("Long log + live feedback", JSON.stringify(results));
  if (evidence) await fs.writeFile(path.join(evidence,"frames.json"), JSON.stringify(results, null, 2));
}

async function verify() {
  const browser = await chromium.launch({executablePath: process.env.RMG_CHROME_PATH});
  try {
    const page = await browser.newPage({viewport: {width: 1366, height: 850}});
    page.setDefaultTimeout(7000);
    const origin = new URL(process.env.RMG_UI_URL).origin;
    const errors = [];
    page.on("pageerror", error => errors.push(error.name));
    await page.route("**/*", route => new URL(route.request().url()).origin === origin ?
      route.continue() : route.abort());
    const find = selector => page.locator(selector);
    const click = selector => find(selector).click();
    const shot = async name => {
      if (!evidence) return;
      await fs.mkdir(evidence, {recursive: true});
      await page.screenshot({path: path.join(evidence, name + ".png"), animations: "disabled"});
    };
    await page.goto(process.env.RMG_UI_URL);
    await find(".session-layout[data-first-connection]").waitFor();
    assert.ok(await find("#session-search").isHidden());
    const centered = await find("#session-onboarding [data-add-device]").evaluate(button => {
      const center = node => {const r = node.getBoundingClientRect(); return r.x + r.width / 2;};
      return Math.abs(center(button) - center(button.closest(".session-layout"))) < 2;
    });
    assert.ok(centered, "First action must use the whole empty workbench");
    const row = await find('[data-view="sessions"]').boundingBox();
    assert.ok(row.height >= 32 && row.height <= 40, "Desktop mouse navigation stays compact");
    await shot("first");
    await click("#refresh-workspace");
    await find("#refresh-result").getByText("会话已刷新").waitFor({state:"attached"});
    await click("#session-onboarding [data-add-device]");
    await find("#device-host").waitFor();
    assert.ok(await find("#device-search").isHidden());
    await find("#device-protocol").selectOption("telnet");
    assert.equal(await find("#device-host").getAttribute("list"), null);
    await find("#device-host").fill("[2001:db8::10]:8022");
    assert.equal(await find("#device-port").getAttribute("placeholder"), "沿用 8022");
    await find("#device-host").fill("127.0.0.1:2323");
    assert.equal(await find("#device-port").getAttribute("placeholder"), "沿用 2323");
    assert.equal(await find("#device-name").inputValue(), "127.0.0.1");
    await find("#device-name").fill("my-board");
    await find("#device-host").fill("127.0.0.1");
    assert.equal(await find("#device-name").inputValue(), "my-board");
    assert.equal(await find("#device-port").getAttribute("placeholder"), "23");
    await page.keyboard.press("Escape");
    await find("#action-cancel:focus").waitFor();
    await page.keyboard.press("Enter");
    assert.equal(await find("#device-host").inputValue(), "127.0.0.1");
    await click("#close-device-editor");
    await click("#action-confirm");
    await find("#device-list-empty").waitFor();
    assert.ok(await find("#device-search").isHidden());
    assert.equal(await page.getByRole("button", {name:"添加设备", exact:true}).count(), 1);
    await shot("devices");

    // Interrupt two in-flight selection changes, including a change to reduced motion.
    const moving = await page.evaluate(async () => {
      for (const name of ["operations", "devices", "operations"]) {
        document.querySelector("[data-view=" + name + "]").click();
        await new Promise(requestAnimationFrame);
      }
      const marker = document.querySelector(".nav-selection");
      return [marker.parentElement.dataset.view, marker.getAnimations().length,
        document.querySelectorAll(".nav-selection").length];
    });
    assert.deepEqual(moving, ["operations", 1, 1]);
    await page.emulateMedia({reducedMotion: "reduce"});
    await page.waitForFunction(() => document.getAnimations().length === 0);
    await click("[data-view=settings]");
    await click("[data-setting=execution]");
    await click("#local-log-cleanup .detail-view-trigger");
    assert.equal(await page.evaluate(() => document.getAnimations().length), 0);
    await page.keyboard.press("Escape");
    await find("#local-log-cleanup .detail-view-trigger:focus").waitFor();
    await page.emulateMedia({reducedMotion: "no-preference"});
    for (const [width, height, colorScheme] of [
      [320, 690, "dark"], [390, 844, "light"], [820, 740, "dark"],
      [1440, 880, "dark"], [1920, 930, "light"],
    ]) {
      await page.setViewportSize({width, height});
      await page.emulateMedia({colorScheme});
      for (const view of ["sessions", "devices", "operations", "tasks", "settings"]) {
        assert.equal(await find("#workspace-navigation [data-view]:visible").count(), 5);
        await click("[data-view=" + view + "]");
        await find("[data-page=" + view + "]:visible").waitFor();
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1),
          false, view + " overflow at " + width);
        if (view === "settings") {
          if (width <= 930) await click("[data-setting=agent-cli]");
          await find("#agent-cli-refresh:enabled").waitFor();
        }
        if (view === "tasks") {
          await find("#activity-count").getByText("还没有执行记录").waitFor();
          await find("#activity-header.sr-only").waitFor({state:"attached"});
        }
        if (width === 390 || width === 1440) await shot(view + "-" + width);
      }
    }
    if (process.env.RMG_MEASURE_MOTION === "1") await measure(page);
    const port = process.env.RMG_MOTION_LOOPBACK_PORT;
    assert.match(port, /^\d+$/);
    await click("[data-view=devices]");
    await click("#add-device");
    await click("#device-options-toggle");
    await find("#device-name").fill("motion-loopback");
    await find("#device-protocol").selectOption("telnet");
    await find("#device-host").fill("127.0.0.1");
    await find("#device-port").fill(port);
    await click("#device-save");
    await find("#device-editor-panel").waitFor({state:"hidden"});
    assert(await find("#change-dialog").isHidden());
    if (process.env.RMG_MEASURE_MOTION === "1") {
      // Keep synthetic identities out of the page that will open the real
      // loopback session. Changing a target invalidates its quick connect.
      const benchmark = await browser.newPage({viewport:{width:1360,height:860}});
      try {
        benchmark.on("pageerror", error => errors.push(error.name));
        await benchmark.route("**/*", route => new URL(route.request().url()).origin === origin ?
          route.continue() : route.abort());
        await benchmark.goto(process.env.RMG_UI_URL);
        await benchmark.locator("#session-quick-connect").waitFor();
        await measureDirectory(benchmark, evidence);
      } finally { await benchmark.close(); }
    }
    await click("[data-view=sessions]");
    const quick = find("#session-quick-connect");
    await quick.waitFor();
    await page.setViewportSize({width:390,height:844});
    await shot("one-device");
    const opens = [];
    page.on("request", request => {
      if (new URL(request.url()).pathname === "/ui/api/sessions/open") opens.push(request.postDataJSON());
    });
    await quick.click();
    await find("#session-terminal").waitFor();
    assert.equal(opens.length, 1);
    assert.equal(opens[0].target, "motion-loopback");
    assert.equal(opens[0].shared, true);
    assert.ok(!opens[0].command && !opens[0].profile);
    assert.ok(await find("#session-opening").isHidden());
    await page.waitForFunction(() => document.querySelector("#session-terminal .xterm-rows")?.textContent.includes("开发板已就绪 · 中文终端"));
    await page.waitForFunction(() => document.activeElement?.classList.contains("xterm-helper-textarea"));
    await find("#session-terminal .xterm-rows").filter({hasText:"中文终端"}).waitFor();
    assert.ok(!await find("#session-terminal").innerText().then(text => text.includes("\uFFFD")));
    await shot("connected");
    await page.setViewportSize({width:1360,height:860});
    // Reversing an in-flight selection must resume at its painted position.
    // Labels, focus and click targets stay still even as the highlight moves.
    await click("#term-list-toggle");
    await find("[data-session-scope=open]").waitFor();
    const transition = await page.evaluate(async () => {
      const current = document.querySelector("[data-session-scope=open]");
      const history = document.querySelector("[data-session-scope=disconnected]");
      const group = current.parentElement;
      const rect = node => {
        const {left, top, width, height} = node.getBoundingClientRect();
        return [left, top, width, height];
      };
      const targets = [rect(current), rect(history)];
      const marker = group.querySelector(".segment-selection");
      history.focus();
      history.click();
      await new Promise(requestAnimationFrame);
      await new Promise(requestAnimationFrame);
      const before = rect(marker);
      current.click();
      const after = rect(marker);
      return {
        jump: Math.max(...before.map((value, i) => Math.abs(value - after[i]))),
        still: JSON.stringify(targets) === JSON.stringify([rect(current), rect(history)]),
        unique: group.querySelectorAll(".segment-selection").length,
        active: marker.parentElement.dataset.sessionScope,
        animations: marker.getAnimations().length,
        keptFocus: document.activeElement === history,
      };
    });
    assert.ok(transition.jump < 1, "Interrupted highlight jumped " + transition.jump + "px");
    assert.ok(transition.still && transition.keptFocus, JSON.stringify(transition));
    assert.equal(transition.unique, 1);
    assert.equal(transition.active, "open");
    assert.equal(transition.animations, 1);
    await page.emulateMedia({reducedMotion: "reduce"});
    await click("[data-session-scope=disconnected]");
    await click("[data-session-scope=open]");
    await page.waitForFunction(() => !document.getAnimations().length);
    await find("[data-session-scope=open] > .segment-selection").waitFor();
    await page.emulateMedia({forcedColors: "active", reducedMotion: "reduce"});
    for (const selector of [".workspace-nav [aria-current=page] .nav-selection",
      "[data-session-scope=open] > .segment-selection"]) {
      const stroke = await find(selector).evaluate(marker => getComputedStyle(marker).borderTopWidth);
      assert.ok(parseFloat(stroke) >= 2, selector + " needs a visible selection when fills disappear");
    }
    await page.emulateMedia({forcedColors: "none", reducedMotion: "no-preference"});
    await click("#term-list-toggle");
    for (const [width, height] of [[320,670], [700,384], [390,844], [820,1040], [1360,860]]) {
      await page.setViewportSize({width,height});
      await page.waitForFunction(() => {
        const terminal = document.querySelector("#session-terminal").getBoundingClientRect();
        const footer = document.querySelector("#session-terminal-hint").getBoundingClientRect();
        const nav = document.querySelector(".sidebar").getBoundingClientRect();
        const bottom = nav.top > 0 ? nav.top : innerHeight;
        return terminal.height > 120 && terminal.bottom <= footer.top && footer.bottom <= bottom &&
          document.documentElement.scrollWidth <= innerWidth + 1;
      }).catch(async error => {
        await shot("terminal-layout-" + width);
        const metrics = await page.evaluate(() => {
          const rect = id => document.querySelector(id).getBoundingClientRect().toJSON();
          return {terminal:rect("#session-terminal"), footer:rect("#session-terminal-hint"), nav:rect(".sidebar"),
            pageWidth:document.documentElement.scrollWidth};
        });
        throw new Error(width + "×" + height + " terminal layout " + JSON.stringify(metrics), {cause:error});
      });
    }
    assert.deepEqual(errors, []);
    console.log("First connection, draft cancellation, interrupted navigation, reduced motion and viewport checks passed");
  } finally {
    await browser.close();
  }
}

verify().catch(error => {
  console.error(String(error.stack || error).replace(/https?:\/\/[^\s)"']+/g, "[local URL]"));
  process.exitCode = 1;
});
