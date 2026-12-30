"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs/promises");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");
const deviceCommand = require("./browser/device-command.cjs");

// Use the paint color at the element, including transparency in its ancestors.
function contrast(element, foreground) {
  const channels = css => css.match(/[\d.]+/g).map(Number);
  const paint = (base, [r, g, b, a = 1]) => [r, g, b].map((c, i) => c * a + base[i] * (1 - a));
  const luminance = values => values.map(c => c / 255).map(c => c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4)
    .reduce((sum, c, i) => sum + c * [.2126, .7152, .0722][i], 0);
  const behind = [];
  for (let p = foreground === "outlineColor" ? element.parentElement : element; p; p = p.parentElement) {
    behind.unshift(channels(getComputedStyle(p).backgroundColor));
  }
  const background = behind.reduce(paint, [255, 255, 255]);
  const fg = luminance(paint(background, channels(getComputedStyle(element)[foreground])));
  const bg = luminance(background);
  return (Math.max(fg, bg) + .05) / (Math.min(fg, bg) + .05);
}

async function openView(page, view) {
  await page.locator(`[data-view="${view}"]`).evaluate(button => button.click());
  await page.locator(`[data-page="${view}"]:visible`).waitFor();
}

async function openTestContext(page, parent, tab) {
  await openView(page, parent);
  await page.locator(`[data-workspace-switch="${parent}"] [data-open-testing="${tab}"]`).click();
  await page.locator(`[data-test-page="${tab}"]:visible`).waitFor();
}

async function verifyWorkspaceLayout(page) {
  const stage = page.locator("#workspace-stage");
  const frame = async () => {
    const bounds = {};
    for (const selector of [".topbar", ".intro", "#workspace-stage"]) {
      const rect = await page.locator(selector).boundingBox();
      bounds[selector] = Object.values(rect).map(Math.round);
    }
    assert.ok(await page.evaluate(() => document.documentElement.scrollHeight <= innerHeight + 1));
    return bounds;
  };
  for (const [width, height] of [[1440, 900], [1024, 768]]) {
    await page.setViewportSize({width, height});
    await openView(page, "sessions");
    const initial = await frame();
    assert.equal(await stage.evaluate(element => getComputedStyle(element).overflowY), "auto");
    for (const view of ["devices", "operations", "tasks", "settings"]) {
      await openView(page, view);
      assert.deepEqual(await frame(), initial, view + " workbench frame at " + width);
    }
    await page.locator("[data-setting=execution]").click();
    await page.locator("#settings-log-limit").waitFor();
    const defaults = page.locator("#local-log-cleanup");
    await defaults.locator(".detail-view-trigger").click();
    await defaults.locator("dialog[open]").waitFor();
    assert.deepEqual(await frame(), initial, "A settings detail leaves the background frame in place");
    await defaults.locator(".detail-view-back").click();
    await defaults.locator("dialog[open]").waitFor({state: "detached"});
    await defaults.locator(".detail-view-trigger").click();
    await defaults.evaluate(element => { element.hidden = true; });
    await defaults.locator("dialog[open]").waitFor({state: "detached"});
    await defaults.evaluate(element => { element.hidden = false; });
    assert.equal(await page.locator("details, summary").count(), 0);
    await page.locator("[data-setting=agent-integrations]").click();
    const project=page.locator("#agent-project-skill");
    await project.locator(".detail-view-trigger").click();
    await project.locator("dialog[open]").getByText("rmg skill install --project .",{exact:true}).waitFor();
    await page.keyboard.press("Escape");
    await project.locator("dialog[open]").waitFor({state:"detached"});
    await stage.evaluate(element => { element.scrollTop = element.scrollHeight; });
    assert.ok(await stage.evaluate(element => element.scrollHeight <= element.clientHeight + 1 || element.scrollTop > 0),
      "When settings needs scrolling, it uses the workbench scrollport");
    assert.deepEqual(await frame(), initial, "Scrolling settings preserves the topbar and title");
    await openView(page, "operations");
    assert.equal(await page.getByRole("button", {name: "测试定义", exact: true}).count(), 0);
    assert.equal(await page.locator('[data-test-page="catalog"]').count(), 0);
    await openTestContext(page, "tasks", "run");
    assert.deepEqual(await frame(), initial, "Test records share the workbench frame");
    assert.equal(await stage.evaluate(element => element.scrollTop), 0);
  }
  await page.setViewportSize({width: 1024, height: 530});
  await openView(page, "settings");
  assert.equal(await stage.evaluate(element => getComputedStyle(element).overflowY), "visible");
  await page.setViewportSize({width: 1440, height: 900});
}

async function verifyTestEntryPoints(page) {
  await page.setViewportSize({width: 1440, height: 900});
  const formerDefinitions = new URL(page.url());
  formerDefinitions.search = "?view=operations&pane=tests";
  await page.goto(formerDefinitions.href);
  await page.locator('[data-page="operations"]:visible').waitFor();
  assert.equal(new URL(page.url()).searchParams.get("pane"), null);

  await openView(page, "devices");
  const detail = page.locator("#device-workspace-detail");
  const launch = detail.getByRole("button", {name: "运行交互测试", exact: true});
  const checkRemovedActions = async () => {
    for (const name of ["配置设备测试", "查看测试记录"]) {
      assert.equal(await detail.getByRole("button", {name, exact: true, includeHidden: true}).count(), 0);
    }
  };
  await page.locator('[data-device-name="sessions-loopback"] button.device-summary').click();
  await detail.waitFor();
  await checkRemovedActions();
  assert.equal(await launch.count(), 0);

  await page.locator('[data-device-name="sim-ssh"] button.device-summary').click();
  await launch.waitFor();
  await checkRemovedActions();
  await launch.click();
  await page.locator('#test-run-target option[value="sim-ssh"]:checked').waitFor({state: "attached"});
  await page.locator('#test-run-name option[value="sim-prbs"]:checked').waitFor({state: "attached"});
  await page.locator("#test-submit").waitFor();
  assert.equal(await page.locator("#test-preflight").isVisible(),false);
  let submissions=0, lookups=0;
  await page.route("**/ui/api/testing/run",async route=>{
    submissions++;assert.ok((await route.fetch()).ok());await route.abort("failed");
  });
  page.on("request",request=>{if(request.url().includes("/ui/api/testing/requests?"))lookups++;});
  await page.locator("#test-submit").click();
  const verdict = page.locator("#test-detail-verdict");
  await verdict.filter({hasText: "通过"}).waitFor();
  assert.equal(submissions,1);
  assert.ok(lookups>0);
  const record = page.locator('[data-run-id]').first();
  const run = await record.getAttribute("data-run-id");
  assert.match(run, /^[a-f0-9]{32}$/);

  await openTestContext(page, "tasks", "run");
  await page.locator(`[data-run-id="${run}"]`).click();
  await verdict.filter({hasText: "通过"}).waitFor();
  await page.locator("#test-log-output").filter({hasText: `RESULT ${run} PASS`}).waitFor();
}

async function verifyMotionAndThemes(page) {
  const views = ["devices", "tasks", "sessions", "operations", "settings"];
  const join = view => openView(page, view);
  const requested = page.locator("#page-heading");
  const evidence = process.env.RMG_MOTION_SCREENSHOTS;
  if (evidence) await fs.mkdir(evidence, {recursive: true});
  await page.emulateMedia({colorScheme: "dark", reducedMotion: "no-preference"});
  for (const width of [1440, 820, 390, 320]) {
    await page.setViewportSize({width, height: 900});
    for (const view of views) {
      await join(view);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), view + " must fit at " + width);
      assert.ok(await requested.evaluate(contrast, "color") >= 4.5, view + " dark heading contrast");
      if (evidence && [1440, 390].includes(width)) {
        await page.screenshot({path: path.join(evidence, view + "-dark-" + width + ".png"), animations: "disabled"});
      }
    }
    await openTestContext(page, "tasks", "run");
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Test records fit at " + width);
    await join("settings");
  }
  const settings = page.locator('[data-page="settings"]');
  await settings.locator("[data-setting=execution]").click();
  assert.ok(await settings.locator("#settings-log-limit").evaluate(contrast, "color") >= 4.5);
  await settings.locator("#settings-log-limit").fill("63");
  assert.ok(await settings.locator("#settings-save").evaluate(contrast, "color") >= 4.5);
  await page.locator("#settings-back").click();
  await page.locator("[data-setting=execution]:focus").waitFor();
  await page.locator("[data-setting=execution]").click();
  assert.equal(await settings.locator("#settings-log-limit").inputValue(), "63");
  await page.keyboard.press("Escape");
  await page.locator("[data-setting=execution]:focus").waitFor();

  // On a phone every destination stays reachable without a menu, even after
  // an interrupted switch or a round trip through the browser history.
  const navigation = page.locator("#workspace-navigation");
  assert.equal(await navigation.locator("[data-view]:visible").count(), 5);
  for (const view of views) {
    await navigation.locator("[data-view=" + view + "]").click();
    await page.locator("[data-page=" + view + "]:visible").waitFor();
    assert.equal(await navigation.locator("[aria-current=page]").getAttribute("data-view"), view);
    assert.ok(await navigation.evaluate(el => !el.inert && el.getBoundingClientRect().bottom <= innerHeight));
  }

  await page.setViewportSize({width: 1440, height: 900});
  const motionTarget = await page.evaluate(async () => {
    document.querySelector('[data-view="devices"]').click();
    await new Promise(requestAnimationFrame);
    document.querySelector('[data-view="settings"]').click();
    await new Promise(requestAnimationFrame);
    const heading = document.getElementById("page-heading");
    return {
      title: heading.textContent,
      focus: document.activeElement === heading,
      frames: heading.getAnimations().flatMap(animation => animation.effect.getKeyframes()),
    };
  });
  assert.equal(motionTarget.title, "设置");
  assert.equal(motionTarget.focus, true);
  assert.ok(motionTarget.frames.length > 0);
  for (const frame of motionTarget.frames) {
    assert.ok(Object.keys(frame).every(key => ["opacity", "translate", "offset", "computedOffset", "easing", "composite"].includes(key)));
  }
  await page.evaluate(() => { window.rmgDashboard.confirm("本机回环确认测试"); });
  assert.ok(await page.locator("#action-dialog").evaluate(contrast, "color") >= 4.5);
  await page.keyboard.press("Escape");
  assert.equal(await page.locator("#action-dialog").evaluate(element => element.open), false);

  // Switch preferences while the heading is in flight. A locator wait can
  // yield to the next frame and hide a stale animation from the previous view.
  const active = await page.evaluate(async () => {
    await new Promise(requestAnimationFrame);
    document.querySelector('[data-view="tasks"]').click();
    return document.getElementById("page-heading").getAnimations().length;
  });
  assert.ok(active > 0, "The previous view must still be animating before the preference change");
  await page.emulateMedia({reducedMotion: "reduce"});
  const immediate = await page.evaluate(() => {
    document.querySelector('[data-view="devices"]').click();
    return document.getElementById("page-heading").getAnimations().length;
  });
  assert.equal(immediate, 0, "Reduced motion must cancel the old heading before the next frame");
  await page.locator('[data-page="devices"]:visible').waitFor();
  assert.equal(await requested.evaluate(element => element.getAnimations().length), 0);
  assert.equal(await page.locator('[data-view="devices"]').evaluate(element => getComputedStyle(element).transitionDuration), "0s");
  assert.equal(await page.locator("#action-dialog").evaluate(element => getComputedStyle(element).transitionDuration), "0s");
  await page.emulateMedia({colorScheme: "light", reducedMotion: "no-preference"});
  await page.setViewportSize({width: 390, height: 844});
}

async function verifyControlGeometry(page, width) {
  const controls = page.locator("#session-control");
  await controls.locator("button:visible").first().waitFor();
  const {ready, waiting, touchHeight} = await controls.evaluate(group => {
    const bounds = () => {
      const {x, y, width, height} = document.getElementById("session-terminal").getBoundingClientRect();
      return [x, y, width, height];
    };
    // Model the interval before the first ownership report in a single frame.
    const shown = Array.from(group.children).filter(node => !node.hidden);
    const ready = bounds();
    const touchHeight = Math.max(...shown.filter(node => node.matches("button")).map(node => node.offsetHeight));
    try {
      for (const node of shown) node.hidden = true;
      return {ready, waiting:bounds(), touchHeight};
    } finally {
      for (const node of shown) node.hidden = false;
    }
  });
  assert.ok(touchHeight >= 44, "Control must remain a touch target at " + width);
  assert.deepEqual(waiting, ready, "The first control update must not move or resize the terminal at " + width);
}

async function verifyTerminalNavigation(page) {
  // Selecting a live session used to replace the navigation after the page loaded.
  const frame = () => page.evaluate(() => {
    const selectors = "#workspace-navigation, .sidebar .brand-name, .workspace-nav button, " +
      ".workspace-nav .nav-icon, .workspace > .topbar, .topbar .intro, #term-palette-open";
    return [...document.querySelectorAll(selectors)].map(node => {
      const {x, y, width, height} = node.getBoundingClientRect();
      return [x, y, width, height];
    });
  });
  for (const width of [390, 820, 1024, 2560, 1440]) {
    await page.setViewportSize({width, height: 900});
    await openView(page, "devices");
    const initial = await frame();
    await openView(page, "sessions");
    const session = page.locator("#session-list [data-session-id]").first();
    if (await session.isVisible()) await session.click();
    await page.locator("body.term-active #session-terminal .xterm-rows").waitFor();
    assert.deepEqual(await frame(), initial, "Opening a terminal must preserve navigation at " + width);
    await verifyControlGeometry(page, width);
  }
  const normal = await frame();
  await page.locator("#term-focus").click();
  await page.locator("#workspace-navigation").waitFor({state: "hidden"});
  await page.locator("#term-focus").click();
  await page.locator("#workspace-navigation").waitFor();
  assert.deepEqual(await frame(), normal, "Leaving focus mode restores navigation");
}

async function verifySessionDialogs(page) {
  const geometry = () => page.evaluate(() => {
    const terminal = document.getElementById("session-terminal").getBoundingClientRect();
    const area = document.querySelector(".session-layout").getBoundingClientRect();
    const stage = document.getElementById("workspace-stage");
    return {terminal: [terminal.x, terminal.y, terminal.width, terminal.height], workspaceHeight: area.height,
      stageScroll: stage.scrollTop, stageContent: stage.scrollHeight, pageScroll: window.scrollY};
  });

  for (const [triggerId, dialogId] of [["session-open-picker", "session-opening"],
    ["session-options-open", "session-options"]]) {
    const trigger = page.locator("#" + triggerId);
    const dialog = page.locator("#" + dialogId);
    await trigger.scrollIntoViewIfNeeded();
    const before = await geometry();
    const options = triggerId === "session-open-picker" ? {modifiers:["Shift"]} : {};
    await trigger.click(options);
    await dialog.waitFor();
    assert.ok(await dialog.evaluate(element => element.matches(":modal") && element.contains(document.activeElement)));
    if (dialogId === "session-options") {
      await dialog.locator("#session-live-activity").waitFor();
      await dialog.locator("#session-draft-mode").click();
      await dialog.locator("#session-output").waitFor();
    }
    assert.deepEqual(await geometry(), before, dialogId + " must not move or resize the terminal");
    await page.keyboard.press("Escape");
    await dialog.waitFor({state: "hidden"});
    assert.ok(await trigger.evaluate(element => element === document.activeElement));
    assert.deepEqual(await geometry(), before, dialogId + " must preserve layout on close");
    await trigger.click(options);
    await dialog.waitFor();
    const box = await dialog.boundingBox();
    assert.ok(box.x > 0);
    await page.mouse.click(box.x / 2, box.y + 8);
    await dialog.waitFor({state: "hidden"});
    assert.ok(await trigger.evaluate(element => element === document.activeElement));
    assert.deepEqual(await geometry(), before, dialogId + " backdrop dismissal must also preserve layout");
  }
  const find = page.locator("#term-search"), finder = page.locator("#term-inspector");
  await find.scrollIntoViewIfNeeded();
  const before = await geometry();
  await find.click();
  await finder.waitFor();
  assert.equal(await find.getAttribute("aria-expanded"), "true");
  // Search docks to the right on desktop. Only the width is allowed to change.
  const open = await geometry();
  const dock = await finder.boundingBox();
  assert.ok(dock.width > 0 && open.terminal[2] > 0 && Math.abs(open.terminal[2] + dock.width - before.terminal[2]) < 2);
  assert.deepEqual(open, {...before, terminal:before.terminal.map((v,i) => i === 2 ? open.terminal[2] : v)},
    "Docking search must preserve terminal origin, height, and both scroll positions");
  await find.click();
  await finder.waitFor({state: "hidden"});
  await find.click();
  await finder.waitFor();
  await page.keyboard.press("Escape");
  await finder.waitFor({state: "hidden"});
  assert.ok(await find.evaluate(element => element === document.activeElement));
  assert.deepEqual(await geometry(), before, "Closing command search must keep the terminal in place");
}

async function sampleMotion(page) {
  await page.evaluate(() => document.querySelector('[data-view="sessions"]').click());
  const transcript = page.locator("#session-output");
  if (!await page.locator("#session-options").evaluate(details => details.open)) {
    await page.locator("#session-options-open").click();
  }
  await page.locator("#session-draft-mode").click();
  await transcript.waitFor();
  await transcript.evaluate(element => {
    const recorded = document.createElement("div");
    recorded.dataset.motionFixture = "";
    for (let line = 0; line < 2500; line++) {
      const row = document.createElement("div");
      row.textContent = String(line).padStart(4, "0") + " [回环] 已读取终端输出 · workspace/firmware/checks";
      recorded.append(row);
    }
    element.append(recorded);
    element.scrollTop = element.scrollHeight;
  });
  await transcript.scrollIntoViewIfNeeded();
  const results = {};
  for (const reducedMotion of ["reduce", "no-preference"]) {
    await page.emulateMedia({colorScheme: "dark", reducedMotion});
    results[reducedMotion] = await page.evaluate(async () => {
      const next = () => new Promise(requestAnimationFrame);
      for (let n = 0; n < 6; n++) await next();
      const spans = [];
      const start = await next();
      let last = start, nextInput = start + 100, inputs = 0;
      const shifts = [];
      const observer = new PerformanceObserver(list => {
        shifts.push(...list.getEntries().filter(entry => !entry.hadRecentInput));
      });
      observer.observe({type: "layout-shift"});
      while (last - start < 2400) {
        const now = await next();
        if (now >= nextInput && inputs < 16) {
          document.getElementById("session-output").scrollTop -= 48;
          inputs++;
          nextInput += 128;
        }
        spans.push(now - last);
        last = now;
      }
      observer.disconnect();
      spans.sort((a, b) => a - b);
      const rounded = value => Number(value.toFixed(2));
      return {
        viewport: [innerWidth, innerHeight], rows: document.querySelector("[data-motion-fixture]")?.childElementCount,
        scrolls: inputs, frames: spans.length,
        fps: rounded(1000 * spans.length / (last - start)), medianMs: rounded(spans[Math.floor(spans.length / 2)]),
        p95Ms: rounded(spans[Math.ceil(spans.length * .95) - 1]), over25ms: spans.filter(value => value > 25).length,
        layoutShift: rounded(shifts.reduce((sum, shift) => sum + shift.value, 0)),
      };
    });
    assert.equal(results[reducedMotion].rows, 2500, "The long text view stays mounted while sampling");
  }
  await page.emulateMedia({colorScheme: "light", reducedMotion: "no-preference"});
  await page.keyboard.press("Escape");
  console.log("Motion frame sample", JSON.stringify(results));
}

async function main() {
  const ui = new URL(process.env.RMG_UI_URL);
  const monitor = new URL(process.env.RMG_LAYOUT_MONITOR);
  for (const url of [ui, monitor]) assert.ok(["127.0.0.1", "[::1]", "localhost"].includes(url.hostname));
  const browser = await chromium.launch({headless: true, executablePath: process.env.RMG_CHROME_PATH});
  let onFailure;
  try {
    const page = await browser.newPage({hasTouch: true, viewport: {width: 1440, height: 900}});
    await page.route("**/*", route => [ui.origin, monitor.origin].includes(new URL(route.request().url()).origin)
      ? route.continue() : route.abort());
    // One fixture row includes a real open terminal and a zero count. Model an
    // unobserved remote-job count independently; zero must not replace unknown.
    await page.route(/\/ui\/api\/overview\?scope=workspace$/, async route => {
      const response = await route.fetch();
      const payload = await response.json();
      const device = payload.result.targets.find(item => item.name === "sessions-loopback");
      device.activity.jobs = null;
      await route.fulfill({response, json: payload});
    });
    ui.searchParams.set("view", "sessions");
    await page.goto(ui.href);
    const admin = await page.evaluate(() => window.rmgDashboard.api("admin"));
    assert.equal(path.resolve(admin.paths.home), path.resolve(process.env.RMG_SMOKE_HOME));
    onFailure = observeFailure(page, "console-layout");
    await page.locator("#session-list [data-session-id]").first().waitFor();
    assert.ok(await page.locator("#page-heading").evaluate(n => n !== document.activeElement));
    await verifyWorkspaceLayout(page);
    await verifyTerminalNavigation(page);
    await verifySessionDialogs(page);
    const sessions = page.locator('[data-view="sessions"]');
    const devices = page.locator('[data-view="devices"]');
    await sessions.focus();
    await page.keyboard.press("Tab");
    assert.ok(await devices.evaluate(n => n === document.activeElement && n.matches(":focus-visible")));
    assert.ok(await devices.evaluate(n => getComputedStyle(n).outlineStyle !== "none" && parseFloat(getComputedStyle(n).outlineWidth) > 0));
    const railContrast = await devices.evaluate(contrast, "outlineColor");
    assert.ok(railContrast >= 3, "Navigation focus must be visible on the rail");
    for (const h of await page.locator(".workspace-nav button").evaluateAll(nodes => nodes.map(n => n.getBoundingClientRect().height))) {
      assert.ok(h >= 44 && h <= 48, "A wide touchscreen still needs a full-size tap target");
    }
    await page.keyboard.press("Enter");
    const article = page.locator('[data-device-name="sessions-loopback"]');
    const row = article.locator(".device-summary");
    await row.waitFor();
    const deviceName = article.getByRole("button", {name: /^sessions-loopback.*(?:SSH|Telnet)/i});
    await deviceName.focus();
    assert.ok(await deviceName.evaluate(n => n.matches(":focus-visible")));
    assert.ok(await row.evaluate(n => getComputedStyle(n).outlineStyle !== "none"));
    const deviceContrast = await row.evaluate(contrast, "outlineColor");
    assert.ok(deviceContrast >= 3, "Device focus must be visible on a light surface");
    await page.setViewportSize({width: 390, height: 844});
    const deviceSearch = page.locator("#device-search");
    await deviceSearch.fill("sessions-loopback");
    const rowHeight = (await row.boundingBox()).height;
    assert.ok(rowHeight < 100, `Mobile device is ${rowHeight}px tall; it should occupy less than 100px`);
    await deviceName.tap();
    const deviceDetail = page.locator("#device-workspace-detail");
    await deviceDetail.waitFor({state: "visible"});
    assert.equal(await row.isVisible(), false);
    const sessionCount = deviceDetail.locator('[data-activity-kind="session"]');
    assert.ok(await sessionCount.isVisible() && (await sessionCount.innerText()).includes("1"));
    for (const kind of ["command", "job"]) {
      assert.equal(await deviceDetail.locator('[data-activity-kind="' + kind + '"]').isVisible(), false);
    }
    assert.equal(await deviceDetail.getByRole("heading", {name: "设备环境", exact: true}).isVisible(), false);
    const deviceTools = deviceDetail.getByRole("button", {name: "更多操作", exact: true});
    await deviceTools.tap();
    const diagnostics = page.getByRole("dialog", {name: /设备操作/});
    assert.equal(await diagnostics.getByRole("button",{name:/测试连接|完整诊断|清理任务日志|检查状态|监测记录|指纹/}).count(),0);
    assert.ok(await diagnostics.getByRole("button",{name:"编辑连接",exact:true}).isVisible());
    assert.ok(await diagnostics.getByRole("button", {name: "删除设备", exact: true}).isVisible());
    if (process.env.RMG_BROWSER_EVIDENCE) {
      await fs.mkdir(process.env.RMG_BROWSER_EVIDENCE, {recursive: true});
      await diagnostics.screenshot({path: path.join(process.env.RMG_BROWSER_EVIDENCE, "maintenance.png"), animations: "disabled"});
    }
    await page.keyboard.press("Escape");
    await diagnostics.waitFor({state: "hidden"});
    await deviceCommand(page,"查看设备环境");
    const environmentPanel = page.getByRole("dialog",{name:/设备环境 ·/});
    await environmentPanel.getByRole("button", {name:"查看探测来源", exact:true}).tap();
    const environment = page.locator(".device-environment-dialog[open]");
    await environment.waitFor();
    const changedDevice = async route => {
      const response = await route.fetch();
      const payload = await response.json();
      const entry = payload.result.targets.find(target => target.name === "sessions-loopback");
      entry.target_generation += "-changed";
      await route.fulfill({response, json: payload});
    };
    await page.route("**/ui/api/admin", changedDevice);
    try {
      await page.evaluate(() => document.dispatchEvent(new CustomEvent("rmg:navigate", {detail: "devices"})));
      await environmentPanel.waitFor({state: "hidden"});
      assert.equal(await page.locator(".device-environment-dialog[open]").count(), 0);
      await page.locator("#device-feedback").getByText("设备配置已变更，请核对后重新打开更多操作。").waitFor();
    } finally {
      await page.unroute("**/ui/api/admin", changedDevice);
    }
    await page.locator("#device-workspace-back").tap();
    assert.equal(await deviceDetail.isVisible(), false);
    assert.equal(await deviceSearch.inputValue(), "sessions-loopback");
    assert.equal(await deviceName.getAttribute("aria-current"), "true");
    assert.ok(await deviceName.evaluate(n => n === document.activeElement));
    await page.locator('[data-view="sessions"]').click();
    const sessionBack = page.locator("#session-list-back");
    if (await sessionBack.isVisible()) await sessionBack.click();
    const first = page.locator("#session-list [data-session-id]").first();
    await first.waitFor();
    const openTerminal = page.locator("#session-open-picker");
    await openTerminal.click();
    const picker = page.locator("#session-opening");
    await picker.waitFor();
    await picker.locator('[data-session-device="sessions-loopback"]').getByRole("radio").check();
    const openSubmit = picker.locator("#session-open-submit");
    await openSubmit.scrollIntoViewIfNeeded();
    const pickerBox = await picker.boundingBox();
    assert.ok(await openSubmit.isEnabled() && pickerBox && pickerBox.x >= 0 &&
      pickerBox.x + pickerBox.width <= 390 && pickerBox.y >= 0 && pickerBox.y + pickerBox.height <= 844);
    await picker.locator("#session-open-settings").tap();
    const ordinary = picker.getByRole("radio", {name:"普通终端", exact:true});
    assert.ok(await ordinary.isChecked());
    await picker.getByRole("radio", {name:"sim-ctp", exact:true}).check();
    assert.equal(await openSubmit.textContent(), "打开并启动模板");
    await ordinary.check();
    assert.equal(await openSubmit.textContent(), "打开终端");
    await picker.locator("#session-open-settings-back").tap();
    await page.keyboard.press("Escape");
    await picker.waitFor({state: "hidden"});
    assert.ok(await openTerminal.evaluate(element => element === document.activeElement));
    const sessionTop = (await first.boundingBox()).y;
    assert.ok(sessionTop < 760, `First session starts at ${sessionTop}px and should be visible before 760px`);
    await first.click();
    await sessionBack.waitFor();
    assert.ok(!await first.isVisible());
    for (const [width, height] of [[768, 900], [390, 844]]) {
      await page.setViewportSize({width, height});
      const findButton = page.locator("#term-search");
      await findButton.waitFor();
      const y = (await findButton.boundingBox()).y;
      await findButton.tap();
      await page.locator("#term-query:focus").waitFor();
      assert.equal(await page.locator(".term-inspector-sheet:modal").count(), width <= 760 ? 1 : 0);
      assert.ok(await page.evaluate(() => document.documentElement.scrollHeight <= innerHeight + 1),
        "The fitted terminal must not leave a scrollable band behind the tab bar");
      assert.equal((await findButton.boundingBox()).y, y);
      await page.keyboard.press("Escape");
      await page.locator("#term-inspector").waitFor({state: "hidden"});
      assert.ok(await findButton.evaluate(node => node === document.activeElement));
    }
    await sessionBack.click();
    assert.ok(await first.evaluate(element => element === document.activeElement));
    // A slow read from the first visit must not lock the row after Back.
    let delayedRead;
    const observeNow = /\/sessions\/[^/]+\/observe\?.*\bwait=0(?:&|$)/;
    await page.route(observeNow, route => { delayedRead = route; }, {times: 1});
    try {
      await Promise.all([page.waitForRequest(observeNow, {timeout: 5000}), first.click()]);
      await sessionBack.waitFor();
      await sessionBack.click();
      assert.ok(delayedRead, "The first visit should still be waiting for its terminal data");
      await first.tap();
      assert.ok(await sessionBack.isVisible(), "A pending terminal read must not swallow a second visit");
    } finally {
      await delayedRead?.abort().catch(() => {});
    }
    await page.locator("#session-claim").click();
    const confirmation = page.locator("#action-confirm");
    if (await confirmation.isVisible()) await confirmation.click();
    await page.waitForFunction(() => !document.querySelector("#session-send").disabled);
    if (!await page.locator("#session-options").evaluate(details => details.open)) {
      await page.locator("#session-options-open").click();
    }
    const draftMode = page.locator("#session-draft-mode");
    // The remembered pane can already be the draft after the desktop visit.
    await page.locator("#session-direct-mode").click();
    // Measure the mode switch after the dialog's own six-pixel entrance.
    // A fast click can land before the first transition frame.
    await page.locator("#session-options").evaluate(dialog =>
      Promise.all(dialog.getAnimations().map(animation => animation.finished)));
    const beforeModeChange = await draftMode.boundingBox();
    const identifier = page.locator("#session-identifier");
    assert.ok(await identifier.isHidden());
    await page.locator("#session-id-toggle").click();
    assert.ok(await identifier.isVisible());
    await page.locator("#session-id-toggle").click();
    assert.ok(await identifier.isHidden());
    await draftMode.click();
    assert.ok(await page.locator("#session-close").isHidden());
    assert.ok(await page.locator("#session-options-device").innerText());
    assert.equal((await draftMode.boundingBox()).y, beforeModeChange.y);
    for (const id of ["session-input", "session-send"]) {
      const control = page.locator("#" + id);
      assert.ok(await control.isVisible(), "Visible phone control: " + id);
      const bounds = await control.boundingBox();
      const viewport = await page.locator("#session-options-body").boundingBox();
      assert.ok(bounds.y >= viewport.y && bounds.y + bounds.height <= viewport.y + viewport.height + 1,
        "Draft controls must be visible without scrolling through terminal output");
      assert.ok(await control.isEnabled() && bounds && bounds.width > 0 && bounds.height > 0 &&
        bounds.x >= 0 && bounds.x + bounds.width <= 390 && bounds.y >= 0 && bounds.y + bounds.height <= 844,
      "Reachable phone control: " + id);
    }
    const draft = page.locator("#session-input");
    await draft.fill("留在本地的草稿");
    await page.locator("#session-direct-mode").click();
    assert.ok(await draft.isHidden());
    await page.locator("#session-close").click();
    const dialog = page.locator("#action-dialog:modal");
    await dialog.waitFor();
    assert.match(await dialog.innerText(), /远端程序|远端进程/);
    await page.locator("#action-cancel").click();
    await draftMode.click();
    assert.equal(await draft.inputValue(), "留在本地的草稿");
    await draft.fill("");
    assert.ok(await page.locator("#session-send").isEnabled(), "Cancelling retains the connected session");
    await page.keyboard.press("Escape");
    await page.locator("#session-options").waitFor({state: "hidden"});

    await page.getByRole("button", {name: "设置", exact: true}).click();
    await page.locator("[data-setting=execution]").click();
    const logLimit = page.getByRole("spinbutton", {name: "单条本机日志上限（MiB）", exact: true});
    const hint = page.getByRole("button", {name: "日志上限的适用范围", exact: true});
    const tooltip = page.locator("#" + await hint.getAttribute("aria-describedby"));
    assert.equal(await tooltip.isVisible(), false);
    await logLimit.focus();
    await page.keyboard.press("Shift+Tab");
    await tooltip.waitFor();
    assert.ok(await hint.evaluate(n => n === document.activeElement));
    assert.match(await tooltip.textContent(), /后续本机输出/);
    await hint.hover();
    await page.mouse.move(0, 0);
    // A pointer leaving must not dismiss help while the keyboard focus remains.
    await page.waitForTimeout(250);
    assert.ok(await tooltip.isVisible());
    await page.keyboard.press("Escape");
    assert.equal(await hint.getAttribute("aria-expanded"), "false");
    await tooltip.waitFor({state: "hidden"});
    assert.ok(await hint.evaluate(n => n === document.activeElement));
    await logLimit.focus();
    await hint.hover();
    await tooltip.waitFor();
    await tooltip.hover();
    assert.ok(await tooltip.isVisible());
    const tipBox = await tooltip.boundingBox();
    assert.ok(tipBox.x >= 0 && tipBox.y >= 0 && tipBox.x + tipBox.width <= 390 && tipBox.y + tipBox.height <= 844);
    await logLimit.click();
    await tooltip.waitFor({state: "hidden"});
    await hint.tap();
    assert.ok(await tooltip.isVisible());
    await hint.tap();
    assert.equal(await hint.getAttribute("aria-expanded"), "false");
    await tooltip.waitFor({state: "hidden"});
    assert.ok(await page.getByRole("button", {name: "保存设置"}).isVisible());

    // Programmatic navigation can leave a hovered element without firing pointerout.
    await logLimit.focus();
    await hint.hover();
    await tooltip.waitFor();
    await page.evaluate(() => document.querySelector('[data-view="tasks"]').click());
    await page.locator('[data-page="tasks"]:visible').waitFor();
    assert.equal(await tooltip.evaluate(node => node.previousElementSibling.getAttribute("aria-expanded")), "false");
    await tooltip.waitFor({state: "hidden"});

    await verifyMotionAndThemes(page);
    if (process.env.RMG_MOTION_SAMPLE === "1") await sampleMotion(page);
    await verifyTestEntryPoints(page);
    await page.goto(monitor.href);
    await page.locator("#monitor-title").filter({hasText: "更新"}).waitFor();
    const brandContrast = [];
    for (const selector of [".brand h1", ".brand p"]) {
      const ratio = await page.locator(selector).evaluate(contrast, "color");
      assert.ok(ratio >= 4.5, "Updater brand contrast: " + selector);
      brandContrast.push(Number(ratio.toFixed(2)));
    }
    await page.emulateMedia({colorScheme: "dark", reducedMotion: "reduce"});
    assert.ok(await page.locator("#monitor-title").evaluate(contrast, "color") >= 4.5);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    let stalled;
    await page.route("**/update/api/status", route => { stalled = route; }, {times: 1});
    await page.locator("#monitor-refresh").click();
    await page.locator("#monitor-notice").filter({hasText: "读取更新进度超时"}).waitFor();
    assert.ok(await page.locator("#monitor-refresh").isEnabled());
    await stalled.abort().catch(() => {});
    await page.locator("#monitor-refresh").click();
    await page.locator("#monitor-dot.online").waitFor();
    // A failure can follow many install steps. Recovery and copying the
    // original reference stay in reach without scrolling through old logs.
    await page.setViewportSize({width: 320, height: 670});
    const record = {id: "b".repeat(32), state: "preparing", plan: {current_version: "1", target_version: "2"},
      events: Array.from({length: 99}, (_, i) => ({state: "preparing", at: 1720000000 + i}))};
    await page.route("**/update/api/status", route => route.fulfill({json:{ok:true, result:record}}));
    await page.locator("#monitor-refresh").click();
    const events = page.locator("#monitor-events li");
    await events.nth(98).waitFor();
    const firstEvent = await events.first().elementHandle();
    record.state = "failed";
    record.can_recover = true;
    record.events.push({state:"failed", at:1720000099});
    await page.locator("#monitor-refresh").click();
    const copy = page.locator("#monitor-copy-recovery");
    await copy.waitFor();
    assert.equal(await events.count(), 100);
    assert.ok(await firstEvent.evaluate(node => node === document.querySelector("#monitor-events li")));
    assert.ok(await copy.evaluate(node => node.getBoundingClientRect().bottom <= innerHeight));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.evaluate(() => Object.defineProperty(navigator, "clipboard", {value:{
      writeText: async value => { window.copied = value; },
    }}));
    await copy.click();
    assert.ok((await page.evaluate(() => window.copied)).includes("rmg update recover --id " + record.id));
    await page.locator("#monitor-copy-id").click();
    await page.locator("#monitor-copy-id[data-copied]").waitFor();
    assert.equal(await page.evaluate(() => window.copied), record.id);
    await page.evaluate(() => sessionStorage.removeItem("remote-mng.update-token"));
    await page.reload();
    await page.locator("#monitor-title").filter({hasText:"无法读取更新记录"}).waitFor();
    assert.ok(await page.locator("#monitor-history").isHidden());
    assert.ok(await page.locator("#monitor-refresh").isHidden());
    assert.equal(await page.evaluate(() => document.getAnimations().length), 0);
    console.log("Verified console layout", {rowHeight, sessionTop, railContrast: railContrast.toFixed(2),
      deviceContrast: deviceContrast.toFixed(2), brandContrast});
  } catch (error) {
    await onFailure?.();
    throw error;
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(String(error.stack || error).replace(/https?:\/\/[^\s)"']+/g, "[local URL]"));
  process.exitCode = 1;
});
