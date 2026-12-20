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
  url.searchParams.set("view", "devices");
  const browser = await chromium.launch({headless: true,
    ...(process.env.RMG_CHROME_PATH ? {executablePath: process.env.RMG_CHROME_PATH} : {})});
  try {
    for (const width of [1380, 390]) {
      stage = "open devices " + width;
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
      await page.locator("#add-device").waitFor();
      const admin = await page.evaluate(() => window.rmgDashboard.api("admin"));
      assert.equal(path.resolve(admin.paths.home), path.resolve(process.env.RMG_SMOKE_HOME));
      assert(!admin.targets.some(item => item.name === alias));
      await page.locator("#add-device").click();
      stage = "preview " + width;
      await page.locator("#device-ssh-aliases option[value=" + alias + "]").waitFor({state: "attached"});
      await page.locator("#device-ssh-connection").fill(width === 390 ? alias : "ssh tester@" + alias);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 2));
      await page.locator("#device-ssh-connection").press("Enter");
      await page.locator("#change-dialog[open]").waitFor();
      assert((await page.locator("#change-summary").innerText()).includes("127.0.0.1:" + port));
      assert.equal(opens, 0);
      assert.equal(await page.locator("#change-apply").textContent(), "保存并打开终端");
      if (width === 1380) {
        stage = "cancel review " + width;
        await page.locator("#change-cancel").click();
        assert.equal(await page.locator("#device-name").inputValue(), alias);
        assert.equal(saves, 0);
        assert.equal(opens, 0);
        await page.locator("#device-open-saved").click();
        await page.locator("#change-dialog[open]").waitFor();
      }
      stage = "open checked alias " + width;
      await page.locator("#change-apply").click();
      stage = "session title " + width;
      await page.waitForFunction(name => document.getElementById("session-title").textContent.includes(name), alias);
      stage = "session output " + width;
      await page.waitForFunction(() => document.getElementById("session-output").textContent.includes("alias-ready>"));
      assert.equal(opens, 1);
      assert.equal(saves, 1);
      assert.equal(errors, 0);
      await page.close();
    }
    console.log("SSH onboarding passed: reviewed alias and SSH command, one shared terminal each at 1380 and 390.");
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error("SSH onboarding failed at", stage, error.name);
  process.exitCode = 1;
});
