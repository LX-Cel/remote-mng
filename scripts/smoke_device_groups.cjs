"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs/promises");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");
const observeFailure = require("./browser/failure-evidence.cjs");

async function checkDeviceRows(list, longAlias, ipv6, width) {
  const measurements = await list.locator(".device-summary").evaluateAll(async rows => {
    await document.fonts.ready;
    return rows.map(row => {
      const name = row.querySelector(".device-row-name");
      const address = row.querySelector(".device-row-address");
      const state = row.querySelector(".device-state");
      const rect = row.getBoundingClientRect();
      const nameRect = name.getBoundingClientRect();
      const stateRect = state.getBoundingClientRect();
      return {
        alias: row.closest("[data-device-name]").dataset.deviceName,
        rowHeight: row.offsetHeight,
        right: rect.right,
        stateFits: stateRect.right <= rect.right && stateRect.left >= rect.left &&
          state.scrollWidth <= state.clientWidth + 1 && Boolean(state.textContent.trim()),
        twoLines: Math.max(nameRect.bottom, stateRect.bottom) <= address.getBoundingClientRect().top &&
          nameRect.right <= stateRect.left && nameRect.left === row.querySelector(".device-endpoint").getBoundingClientRect().left,
        nameWidth: name.clientWidth,
        addressWidth: address.clientWidth,
        clippedName: name.scrollWidth > name.clientWidth && getComputedStyle(name).textOverflow === "ellipsis",
        clippedAddress: address.scrollWidth > address.clientWidth && getComputedStyle(address).textOverflow === "ellipsis",
        fullAddress: address.textContent,
      };
    });
  });
  assert.equal(new Set(measurements.map(row => row.rowHeight)).size, 1, "Rows have equal height at " + width + " pixels");
  const issues = measurements.filter(row => !row.twoLines || !row.stateFits || row.right > width ||
    row.nameWidth <= 0 || row.addressWidth <= 0);
  assert.deepEqual(issues, [], "Names and full state labels share the first line above addresses at " + width + " pixels");
  const longRow = measurements.find(row => row.alias === longAlias);
  assert.ok(longRow?.clippedName);
  assert.ok(longRow.clippedAddress);
  assert.equal(longRow.fullAddress, "[" + ipv6 + "]:65535");
  assert.ok(measurements.find(row => row.alias === "边缘采集备用节点".repeat(10))?.clippedName);
}

async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert.equal(url.hostname, "127.0.0.1");
  const longAlias = process.env.RMG_SMOKE_LONG_TARGET;
  const ipv6 = process.env.RMG_SMOKE_IPV6;
  assert.equal(longAlias?.length, 80);
  assert.ok(ipv6);
  const browser = await chromium.launch({executablePath: process.env.RMG_CHROME_PATH});
  const page = await browser.newPage({viewport: {width: 1440, height: 900}, hasTouch: true});
  page.setDefaultTimeout(12000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const failure = observeFailure(page, "device-groups");
  try {
    await page.goto(url.href);
    await page.locator('[data-view="devices"]').click();
    const list = page.locator("#device-list");
    const group = name => list.locator(".device-group")
      .filter({has: page.getByRole("heading", {name, exact: true})});
    const row = alias => page.locator('[data-device-name="' + alias + '"]');
    const bmc = row("sample-bmc"), mainNode = row("sample-main");
    const longNode = row(longAlias);
    const search = page.locator("#device-search");
    const back = page.locator("#device-workspace-back");
    const manage = page.locator("#manage-device-groups");
    const dialog = page.locator("#device-group-dialog");
    const management = dialog.getByRole("heading", {name: "管理分组", exact: true});
    const newGroup = dialog.getByRole("button", {name: "新建分组", exact: true});
    const choice = name => dialog.locator(".group-choice")
      .filter({has: page.getByText(name, {exact: true})}).getByRole("radio");
    const nameField = dialog.locator("#group-name");
    const submit = dialog.locator("#group-submit");
    const openManagement = async () => {
      await page.locator("#open-device-management").click();
      assert.equal(await page.locator("#open-device-management").getAttribute("aria-expanded"), "true");
      assert.equal(await page.locator("dialog[open]").count(), 0);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      if (process.env.RMG_BROWSER_EVIDENCE) {
        await fs.mkdir(process.env.RMG_BROWSER_EVIDENCE, {recursive: true});
        await page.screenshot({
          path: path.join(process.env.RMG_BROWSER_EVIDENCE, "device-management-" + page.viewportSize().width + ".png"),
          animations: "disabled"
        });
      }
      await manage.click();
      assert.equal(await page.locator("dialog[open]").count(), 1);
      await management.waitFor();
    };

    await bmc.waitFor();
    assert.equal(await page.locator("#device-list .device-group").count(), 0);
    await checkDeviceRows(list, longAlias, ipv6, 1440);
    await openManagement();
    await newGroup.click();
    assert.ok(await nameField.evaluate(element => document.activeElement === element));
    await nameField.fill("样机 A");
    await dialog.getByRole("checkbox", {name: /sample-bmc/}).check();
    await dialog.getByRole("checkbox", {name: /sample-main/}).check();
    await submit.click();
    await management.waitFor();
    assert.ok(await choice("样机 A").isChecked());
    await newGroup.click();
    await nameField.fill("样机 B");
    await submit.click();
    await management.waitFor();
    assert.ok(await choice("样机 B").isChecked());
    assert.equal(await dialog.locator("select, details, [role=combobox], [role=menu]").count(), 0);
    await page.keyboard.press("Escape");
    await dialog.waitFor({state: "hidden"});
    assert.ok(await manage.evaluate(element => document.activeElement === element));
    await page.keyboard.press("Escape");
    await page.locator('#open-device-management[aria-expanded="false"]:focus').waitFor();
    assert.ok(await page.locator("#device-management").isHidden());
    await group("样机 A").locator('[data-device-name="sample-main"]').waitFor();
    assert.match(await group("样机 A").locator(".group-count").innerText(), /2 台/);
    await bmc.waitFor();
    assert.equal(await list.locator("select, details, [role=combobox], [role=menu]").count(), 0);
    const fold = group("样机 A").getByRole("button", {name:"样机 A", exact:true});
    const viewWrites = [];
    const groupView = message => new URL(message.url()).pathname.endsWith("/device-groups/view");
    page.on("request", request => { if (groupView(request)) viewWrites.push(request.postDataJSON()); });
    const savedView = page.waitForResponse(groupView);
    await fold.click();
    assert.equal(await fold.getAttribute("aria-expanded"), "false");
    await bmc.waitFor({state:"hidden"});
    assert.ok((await savedView).ok());
    assert.equal(viewWrites.length,1);
    assert.equal(viewWrites[0].folded,true);
    assert.deepEqual(await page.evaluate(() => JSON.parse(localStorage.getItem("rmg.devices.folded"))), viewWrites[0].groups);
    // A new port has no existing browser preference. The local manager
    // supplies the display choice, independent of the device config.
    await page.evaluate(() => localStorage.removeItem("rmg.devices.folded"));
    await page.reload();
    await fold.waitFor();
    assert.equal(await fold.getAttribute("aria-expanded"), "false");
    await mainNode.waitFor({state:"hidden"});

    await search.fill("127.0.0.2");
    await mainNode.waitFor();
    await bmc.waitFor({state: "hidden"});
    await search.fill("样机 A");
    await bmc.waitFor();
    await mainNode.waitFor();
    await page.locator("#device-filter-ssh").click();
    await mainNode.waitFor();
    await bmc.waitFor({state: "hidden"});
    await page.locator("#device-filter-telnet").click();
    await bmc.waitFor();
    await mainNode.waitFor({state: "hidden"});
    await page.locator("#device-filter-all").click();
    await search.fill(longAlias.slice(-6));
    await longNode.waitFor();
    await bmc.waitFor({state: "hidden"});
    await search.fill("[" + ipv6 + "]:65535");
    await longNode.waitFor();
    await search.clear();
    await fold.waitFor();
    assert.equal(await fold.getAttribute("aria-expanded"), "false");
    await bmc.waitFor({state:"hidden"});
    assert.equal(viewWrites.length,1,"Searching or changing protocol must not overwrite the saved choices");
    await fold.press("ArrowRight");
    assert.equal(await fold.getAttribute("aria-expanded"), "true");
    const collapse = page.locator("#device-fold-groups");
    await collapse.click();
    assert.equal(await collapse.innerText(), "全部展开");
    await mainNode.waitFor({state:"hidden"});
    await longNode.waitFor({state:"hidden"});
    await fold.press("End");
    const headings = list.locator(".group-toggle:enabled");
    assert(await headings.last().evaluate(button => button === document.activeElement));
    await page.keyboard.press("Home");
    assert(await headings.first().evaluate(button => button === document.activeElement));
    await page.keyboard.press("ArrowDown");
    assert(await headings.nth(1).evaluate(button => button === document.activeElement));
    await page.keyboard.press("Escape");
    assert(await search.evaluate(input => input === document.activeElement));
    await collapse.click();
    await mainNode.waitFor();
    await bmc.waitFor();

    await page.setViewportSize({width: 320, height: 844});
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    await checkDeviceRows(list, longAlias, ipv6, 320);
    await fold.tap();
    await bmc.waitFor({state:"hidden"});
    await fold.tap();
    await bmc.waitFor();
    await search.fill(longAlias.slice(-6));
    const longButton = longNode.getByRole("button", {name: longAlias});
    assert.ok((await longButton.ariaSnapshot()).includes("[" + ipv6 + "]:65535"));
    await longButton.focus();
    await page.keyboard.press("Enter");
    const detail = page.locator("#device-workspace-detail");
    await detail.getByRole("heading", {name: longAlias, exact: true}).waitFor();
    assert.ok((await detail.innerText()).includes("[" + ipv6 + "]:65535"));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    await back.tap();
    assert.equal(await search.inputValue(), longAlias.slice(-6));
    assert.ok(await longButton.evaluate(element => document.activeElement === element));
    await search.clear();

    await bmc.getByRole("button", {name: /^sample-bmc.*(?:SSH|Telnet)/i}).tap();
    const more = detail.getByRole("button", {name: "更多操作", exact: true});
    await more.tap();
    const move = page.locator("#device-tools-layer").getByRole("button", {name: "移动到分组", exact: true});
    await move.tap();
    assert.equal(await dialog.locator("select, details, [role=combobox], [role=menu]").count(), 0);
    const confirmMove = dialog.getByRole("button", {name: "确认移动", exact: true});
    assert.ok(await confirmMove.isDisabled());
    await choice("样机 B").check();
    await confirmMove.tap();
    await dialog.waitFor({state: "hidden"});
    assert.ok(await more.evaluate(element => document.activeElement === element));
    await back.tap();
    await group("样机 B").locator('[data-device-name="sample-bmc"]').waitFor();

    await openManagement();
    await choice("样机 A").check();
    await dialog.getByRole("button", {name: "移入已有连接", exact: true}).tap();
    await dialog.getByRole("checkbox", {name: /sample-bmc/}).check();
    await submit.tap();
    await management.waitFor();
    await dialog.getByRole("button", {name: "重命名", exact: true}).tap();
    await nameField.fill("联调样机");
    await submit.tap();
    await management.waitFor();
    assert.ok(await choice("联调样机").isChecked());
    const dissolve = dialog.getByRole("button", {name: "解散分组", exact: true});
    await dissolve.tap();
    assert.match(await dialog.locator("#group-description").innerText(), /2 台设备将移至「未分组」/);
    await dialog.locator("#group-cancel").tap();
    await management.waitFor();
    await group("联调样机").waitFor();
    await dissolve.tap();
    await submit.tap();
    await management.waitFor();
    await dialog.getByRole("button", {name: "关闭", exact: true}).tap();
    await page.locator("#open-device-management").tap();
    assert.ok(await page.locator("#device-management").isHidden());
    await group("联调样机").waitFor({state: "detached"});
    await group("未分组").locator('[data-device-name="sample-bmc"]').waitFor();
    await group("未分组").locator('[data-device-name="sample-main"]').waitFor();
    assert.deepEqual(errors, []);
    console.log("Verified remembered group disclosure, temporary search expansion, long names/IPv6 at desktop and 320px, filters, keyboard, touch and group management.");
  } catch (error) {
    await failure();
    throw error;
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(String(error.stack || error).replace(/https?:\/\/[^\s)"']+/g, "[local URL]"));
  process.exitCode = 1;
});
