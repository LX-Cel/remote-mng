"use strict";

// Only the two loopback aliases prepared by smoke_browser_ci.py may be opened.
const assert = require("node:assert/strict");
const path = require("node:path");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");

let stage = "launch";
async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  const port = Number(process.env.RMG_SSH_ONBOARD_PORT);
  assert.equal(url.hostname, "127.0.0.1");
  assert(port > 0 && port <= 65535 && path.isAbsolute(process.env.RMG_SMOKE_HOME));
  const browser = await chromium.launch({headless: true,
    ...(process.env.RMG_CHROME_PATH ? {executablePath: process.env.RMG_CHROME_PATH} : {})});
  try {
    for (const width of [1380, 390]) {
      const first = width === 1380;
      url.searchParams.set("view", first ? "sessions" : "devices");
      stage = "open " + (first ? "onboarding " : "devices ") + width;
      const alias = "lab-" + width;
      const page = await browser.newPage({viewport: {width, height: 920}});
      page.setDefaultTimeout(10000);
      let errors = 0, opens = 0, saves = 0;
      page.on("pageerror", () => errors++);
      await page.route("**/*", route => {
        const request = route.request(), address = new URL(request.url());
        if (address.origin !== url.origin) return route.abort();
        if (request.method() === "POST") {
          if (address.pathname === "/ui/api/sessions/open") {
            const body = request.postDataJSON();
            if (body.target !== alias || !body.shared || body.command || body.profile) return route.abort();
            opens++;
          } else if (address.pathname === "/ui/api/admin/target.save") {
            const {name, config, mode, dry_run} = request.postDataJSON();
            if (name !== alias || mode !== "create" || config.host !== "127.0.0.1" ||
                config.port !== port || config.ssh_config?.length !== 0 || config.jump || config.proxy) return route.abort();
            if (!dry_run) saves++;
          } else if (!/^\/ui\/api\/(admin\/target\.ssh-preview|sessions\/[^/]+\/(heartbeat|release))$/.test(address.pathname)) {
            return route.abort();
          }
        }
        return route.continue();
      });
      await page.goto(url.href);
      await page.locator(first ? "#first-ssh-input" : "#add-device").waitFor();
      const admin = await page.evaluate(() => window.rmgDashboard.api("admin"));
      assert.equal(path.resolve(admin.paths.home), path.resolve(process.env.RMG_SMOKE_HOME));
      assert(!admin.targets.some(item => item.name === alias));
      if (!first) await page.locator("#add-device").click();
      const field = page.locator(first ? "#first-ssh-input" : "#device-host");
      await field.focus();
      stage = "preview " + width;
      await page.locator("#device-ssh-aliases option[value=" + alias + "]").waitFor({state: "attached"});
      if (first) {
        stage = "cancel slow read-only preview";
        const endpoint = "**/ui/api/admin/target.ssh-preview";
        let release;
        const wait = new Promise(resolve => { release = resolve; });
        await page.route(endpoint, async route => {
          const response = await route.fetch();
          await wait;
          await route.fulfill({response});
        }, {times: 1});
        await field.fill(alias);
        const sent = page.waitForRequest(endpoint);
        await field.press("Enter");
        await sent;
        await page.locator("#first-ssh-preview[aria-busy=true]").click();
        const done = page.waitForResponse(endpoint);
        release();
        await done;
        await page.waitForLoadState("networkidle");
        await field.waitFor();
        assert.equal(await page.locator("#change-dialog").isVisible(), false);
        assert.equal(await field.inputValue(), alias);
        assert.equal(saves + opens, 0);
        stage = "invalid command leaves the connection editable";
        const inputPosition = await field.boundingBox();
        await field.fill("ssh -o ProxyCommand=no tester@" + alias);
        await field.press("Enter");
        await page.locator("#first-ssh-error").waitFor();
        assert.deepEqual(await field.boundingBox(), inputPosition);
        assert.ok(await field.evaluate(node => node === document.activeElement));
        assert.equal(saves + opens, 0);
      } else {
        stage = "discard a stale address resolution";
        const endpoint = "**/ui/api/admin/target.ssh-preview";
        let finish;
        const gate = new Promise(resolve => { finish = resolve; });
        await page.route(endpoint, async route => {
          const response = await route.fetch();
          await gate;
          await route.fulfill({response});
        }, {times:1});
        const pending = page.waitForRequest(endpoint);
        await field.fill("ssh tester@" + alias);
        await field.press("Tab");
        await pending;
        await field.fill("127.0.0.2");
        const received = page.waitForResponse(endpoint);
        finish();
        await received;
        await page.waitForLoadState("networkidle");
        assert.equal(await field.inputValue(), "127.0.0.2");
        assert.equal(await page.locator("#device-username").inputValue(), "");
        stage = "cancel replacing a manual login";
        const password = page.locator("#device-password");
        await password.fill("fixture-only");
        await field.fill(alias);
        await field.press("Enter");
        await page.getByRole("button", {name:"保留填写内容"}).click();
        assert.equal((await password.inputValue()).length, 12);
        assert.equal(await field.inputValue(), alias);
        assert.equal(saves + opens, 0);
      }
      const initialTop = (await page.locator("#device-host").boundingBox())?.y;
      await field.fill(first ? "ssh tester@" + alias : alias);
      if (!first) assert.equal((await page.locator("#device-host").boundingBox()).y, initialTop);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 2));
      await field.press("Enter");
      if (!first) await page.getByRole("button", {name:"替换连接设置"}).click();
      stage = "save without connecting " + width;
      await page.locator('[data-device-name="' + alias + '"]').waitFor();
      await page.locator("#device-editor-panel").waitFor({state: "hidden"});
      assert(await page.locator("#change-dialog").isHidden());
      assert.equal(await page.locator("#device-password").inputValue(), "");
      assert((await page.locator('[data-device-name="' + alias + '"]').innerText()).includes("127.0.0.1:" + port));
      await page.locator('[data-page="devices"]:visible').waitFor();
      assert.equal(saves, 1);
      assert.equal(opens, 0);
      const row = page.locator('[data-device-name="' + alias + '"] .device-summary');
      if (await row.isVisible()) await row.click();
      await page.locator("#device-workspace-detail").getByRole("button",{name:"打开终端",exact:true}).click();
      stage = "session title " + width;
      await page.waitForFunction(name => document.getElementById("session-title").textContent.includes(name), alias);
      stage = "session output " + width;
      await page.waitForFunction(() => document.querySelector("#session-terminal .xterm-rows")?.textContent.includes("alias-ready>"));
      assert.equal(opens, 1);
      assert.equal(saves, 1);
      assert.equal(errors, 0);
      await page.close();
    }
    console.log("SSH onboarding passed: cancelled late reply, invalid command, reviewed alias and SSH command, one shared terminal each at 1380 and 390.");
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error("SSH onboarding failed at", stage, error.name, error.stack?.match(/smoke_ssh_onboarding\.cjs:\d+:\d+/)?.[0]);
  process.exitCode = 1;
});
