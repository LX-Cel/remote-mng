"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");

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
    await page.route("**/ui/api/overview", async route => {
      const response = await route.fetch();
      const payload = await response.json();
      const device = payload.result.targets.find(item => item.name === "sessions-loopback");
      device.activity.jobs = null;
      await route.fulfill({response, json: payload});
    });
    await page.goto(ui.href);
    const admin = await page.evaluate(() => window.rmgDashboard.api("admin"));
    assert.equal(path.resolve(admin.paths.home), path.resolve(process.env.RMG_SMOKE_HOME));
    onFailure = observeFailure(page, "console-layout");
    await page.getByRole("button", {name: "设备 1", exact: true}).waitFor();
    for (const box of await page.locator(".metrics > button").evaluateAll(nodes => nodes.map(n => n.getBoundingClientRect().height))) {
      assert.ok(box > 0 && box <= 74, "The desktop overview count strip should stay below 75px");
    }
    const overview = page.locator('[data-view="overview"]');
    const devices = page.locator('[data-view="devices"]');
    await overview.focus();
    await page.keyboard.press("Tab");
    assert.ok(await devices.evaluate(n => n === document.activeElement && n.matches(":focus-visible")));
    assert.ok(await devices.evaluate(n => getComputedStyle(n).outlineStyle !== "none" && parseFloat(getComputedStyle(n).outlineWidth) > 0));
    const railContrast = await devices.evaluate(contrast, "outlineColor");
    assert.ok(railContrast >= 3, "Navigation focus must be visible on the rail");
    for (const h of await page.locator(".workspace-nav button").evaluateAll(nodes => nodes.map(n => n.getBoundingClientRect().height))) {
      assert.ok(h >= 32 && h <= 40, "Desktop navigation rows should stay between 32 and 40px");
    }
    await page.keyboard.press("Enter");
    const row = page.locator('[data-device-name="sessions-loopback"] .device-summary');
    await row.waitFor();
    const deviceName = row.getByRole("button", {name: "sessions-loopback", exact: true});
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
    const values = {command: "0", job: "—", session: "1"};
    for (const [kind, value] of Object.entries(values)) {
      const count = deviceDetail.locator('[data-activity-kind="' + kind + '"]');
      assert.ok(await count.isVisible());
      assert.ok((await count.innerText()).includes(value), "Preserve " + kind + " count " + value);
    }
    assert.ok(await deviceDetail.getByText("系统登录记录", {exact: true}).isVisible());
    await page.locator("#device-workspace-back").tap();
    assert.equal(await deviceDetail.isVisible(), false);
    assert.equal(await deviceSearch.inputValue(), "sessions-loopback");
    assert.equal(await deviceName.getAttribute("aria-current"), "true");
    assert.ok(await deviceName.evaluate(n => n === document.activeElement));
    await page.locator("#navigation-toggle").click();
    await page.locator('[data-view="sessions"]').click();
    const first = page.locator("#session-list [data-session-id]").first();
    await first.waitFor();
    const sessionTop = (await first.boundingBox()).y;
    assert.ok(sessionTop < 760, `First session starts at ${sessionTop}px and should be visible before 760px`);
    await first.click();
    await page.locator("#session-claim").click();
    const confirmation = page.locator("#action-confirm");
    if (await confirmation.isVisible()) await confirmation.click();
    await page.waitForFunction(() => !document.querySelector("#session-send").disabled);
    await page.locator("#session-draft-mode").click();
    await page.locator("#session-opening > summary").click();
    for (const id of ["session-open-submit", "session-input", "session-send"]) {
      const control = page.locator("#" + id);
      await control.scrollIntoViewIfNeeded();
      const bounds = await control.boundingBox();
      assert.ok(await control.isEnabled() && bounds && bounds.width > 0 && bounds.height > 0 &&
        bounds.x >= 0 && bounds.x + bounds.width <= 390 && bounds.y >= 0 && bounds.y + bounds.height <= 844,
      "Reachable phone control: " + id);
    }
    await page.locator("#session-close").click();
    const dialog = page.getByRole("dialog");
    await dialog.waitFor();
    assert.match(await dialog.innerText(), /远端程序|远端进程/);
    await page.locator("#action-cancel").click();
    assert.ok(await page.locator("#session-send").isEnabled(), "Cancelling retains the connected session");

    await page.locator("#navigation-toggle").click();
    await page.getByRole("button", {name: "设置", exact: true}).click();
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
    assert.equal(await tooltip.isVisible(), false);
    assert.ok(await hint.evaluate(n => n === document.activeElement));
    await logLimit.focus();
    await hint.hover();
    await tooltip.waitFor();
    await tooltip.hover();
    assert.ok(await tooltip.isVisible());
    const tipBox = await tooltip.boundingBox();
    assert.ok(tipBox.x >= 0 && tipBox.y >= 0 && tipBox.x + tipBox.width <= 390 && tipBox.y + tipBox.height <= 844);
    await logLimit.click();
    assert.equal(await tooltip.isVisible(), false);
    await hint.tap();
    assert.ok(await tooltip.isVisible());
    await hint.tap();
    assert.equal(await tooltip.isVisible(), false);
    assert.ok(await page.getByRole("button", {name: "预览设置变更"}).isVisible());

    // Programmatic navigation can leave a hovered element without firing pointerout.
    await logLimit.focus();
    await hint.hover();
    await tooltip.waitFor();
    await page.evaluate(() => document.querySelector('[data-view="tasks"]').click());
    await page.locator('[data-page="tasks"]:visible').waitFor();
    assert.equal(await tooltip.evaluate(node => node.previousElementSibling.getAttribute("aria-expanded")), "false");
    assert.equal(await tooltip.isVisible(), false);

    await page.goto(monitor.href);
    await page.locator("#monitor-title").filter({hasText: "更新"}).waitFor();
    const brandContrast = [];
    for (const selector of [".brand h1", ".brand p"]) {
      const ratio = await page.locator(selector).evaluate(contrast, "color");
      assert.ok(ratio >= 4.5, "Updater brand contrast: " + selector);
      brandContrast.push(Number(ratio.toFixed(2)));
    }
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
