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
      let errors = 0, opens = 0, saves = 0, enrolments = 0;
      page.on("pageerror", () => errors++);
      await page.route("**/*", route => {
        const request = route.request(), address = new URL(request.url());
        if (address.origin !== url.origin) return route.abort();
        if (request.method() === "POST") {
          if (address.pathname === "/ui/api/sessions/open") {
            const body = request.postDataJSON();
            if (body.target !== alias || !body.shared || body.command || body.profile) return route.abort();
            opens++;
          } else if (address.pathname === "/ui/api/admin/target.enroll") {
            assert([alias, "ssh tester@" + alias].includes(request.postDataJSON().connection));
            enrolments++;
          } else if (address.pathname === "/ui/api/admin/target.rename") {
            const data = request.postDataJSON();
            assert.equal(data.name, alias);
            assert(data.expected_target_generation);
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
      if (!first) {
        await page.locator("#add-device").click();
        assert.equal(await page.locator("#device-form input:visible").count(), 1);
        await page.locator("#device-options-toggle").click();
      }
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
      assert.equal(saves + enrolments, 1);
      assert.equal(opens, 0);
      stage = "non-address input is never retained by the quick undo " + width;
      await page.locator("#add-device").click();
      await page.locator("#device-host").fill("demo:example@127.0.0.1");
      await page.locator("#close-device-editor").click();
      await page.getByRole("button", {name:"放弃修改", exact:true}).click();
      assert.equal(await page.locator("#restore-device-address").count(), 0);
      assert.equal(await page.locator("#device-host").inputValue(), "");
      stage = "repeated paste selects the original device " + width;
      await page.locator("#add-device").click();
      assert.equal(await page.locator("#device-form input:visible").count(), 1);
      assert.equal(await page.getByRole("button",{name:"添加设备",exact:true}).count(),1,
        "Only the submit button should be active while adding a device");
      const top = () => page.locator(".device-directory").evaluate(panel =>
        Math.round(panel.getBoundingClientRect().top + document.querySelector("#workspace-stage").scrollTop + scrollY));
      const initialPanel = await top();
      await page.locator("#device-host").fill(alias);
      await page.locator("#device-host").press("Escape");
      assert(await page.locator("#device-editor-panel").isHidden(), "A single alias should be reversible without confirmation");
      const restore = page.getByRole("button", {name:"恢复填写", exact:true});
      await restore.waitFor();
      assert.equal(await top(), initialPanel,"Cancelling shifted the device workspace");
      await restore.click();
      assert.equal(await page.locator("#device-host").inputValue(), alias);
      assert.equal(saves + enrolments, 1);
      await page.locator("#device-host").press("Enter");
      await page.locator("#device-editor-panel").waitFor({state:"hidden"});
      assert.equal(await page.locator('[data-device-name="' + alias + '"]').count(),1);
      assert.equal(opens,0);
      assert.equal(saves + enrolments,2);
      const row = page.locator('[data-device-name="' + alias + '"] .device-summary');
      if (await row.isVisible()) await row.click();
      stage = "rename without changing the connection " + width;
      const title = page.locator("#device-workspace-detail h2").first();
      const rename = title.getByRole("button", {name:"重命名设备"});
      assert(await rename.locator("svg").isVisible(), "The editable name needs a visible cue");
      await rename.click({timeout:1600});
      const editor = page.getByRole("textbox",{name:"设备显示名称"});
      await editor.fill("1 号开发板");
      await editor.press("Enter");
      await title.getByText("1 号开发板").waitFor();
      await page.locator("#device-workspace-detail").getByRole("button",{name:"本设备记录",exact:true}).click();
      const history=page.getByRole("dialog",{name:"1 号开发板 · 执行记录",exact:true});
      await history.waitFor();
      await history.getByRole("button",{name:"返回",exact:true}).click();
      await history.waitFor({state:"hidden"});
      assert.equal(await page.locator("#notice.good:visible").count(),0,"No stale success beside rename feedback");
      assert.equal(await top(),initialPanel,"Renaming shifted the device workspace");
      const undo = page.getByRole("button",{name:"撤销改名"});
      assert(await undo.evaluate(el => el.getBoundingClientRect().right <= innerWidth &&
        el.getBoundingClientRect().left >= 0 && document.documentElement.scrollWidth <= innerWidth + 1));
      await undo.click();
      await title.getByText(alias).waitFor();
      if (width===1380) {
        stage = "cross-client rename during typing";
        const otherEdit = label => page.evaluate(async ({alias,label}) => {
          const ui = window.rmgDashboard, item = (await ui.api("admin")).targets.find(t=>t.name===alias);
          await ui.api("admin/target.rename","POST",{name:alias,display_name:label,
            expected_target_generation:item.target_generation,expected_display_name:item.display_name||alias});
          await ui.refreshOverview();
        },{alias,label});
        await rename.click();
        await editor.fill("保留我的输入");
        await otherEdit("其他窗口");
        assert.equal(await editor.inputValue(),"保留我的输入");
        assert(await editor.evaluate(e=>e===document.activeElement));
        await editor.press("Enter");
        await title.getByText(/其他窗口/).waitFor();
        assert.equal(await editor.inputValue(),"保留我的输入");
        await editor.press("Tab");
        await editor.focus();
        await editor.press("Enter");
        await title.getByText("保留我的输入").waitFor();
        await undo.click();
        await title.getByText("其他窗口",{exact:true}).waitFor();
        stage = "expire a stale rename receipt";
        await rename.click();
        await editor.fill("另一个名字");
        await editor.press("Enter");
        await undo.waitFor();
        await otherEdit(alias);
        await title.getByText(alias).waitFor();
        assert(!await undo.isVisible(),"Offered to undo a name already replaced elsewhere");
      }
      assert.equal(await page.locator("dialog[open]").count(), 0);
      await page.locator("#device-workspace-detail").getByRole("button",{name:"打开终端",exact:true}).click();
      stage = "session title " + width;
      await page.waitForFunction(name => document.getElementById("session-title").textContent.includes(name), alias);
      stage = "session output " + width;
      await page.waitForFunction(() => document.querySelector("#session-terminal .xterm-rows")?.textContent.includes("alias-ready>"));
      assert.equal(opens, 1);
      assert.equal(saves + enrolments, 2);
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
