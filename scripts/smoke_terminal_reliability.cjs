"use strict";

// Only run against the isolated one-device SSH proxy in smoke_browser_ci.py.
const assert = require("node:assert/strict");
const path = require("node:path");
const {chromium} = require(process.env.RMG_PLAYWRIGHT_MODULE || "playwright");

let stage = "loopback";
async function main() {
  const url = new URL(process.env.RMG_UI_URL);
  assert.equal(url.hostname, "127.0.0.1");
  assert(path.isAbsolute(process.env.RMG_SMOKE_HOME));
  url.searchParams.set("view", "sessions");
  const browser = await chromium.launch({headless: true,
    ...(process.env.RMG_CHROME_PATH ? {executablePath: process.env.RMG_CHROME_PATH} : {})});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 900}});
    page.setDefaultTimeout(7000);
    let errors = 0, receiptQueries = 0, openQueries = 0, httpWrites = 0, outage = false;
    const opens = [];
    let delayedResize, stalledHTTP;
    page.on("pageerror", () => errors++);
    await page.route("**/*", async route => {
      const request = route.request(), address = new URL(request.url());
      if (address.origin !== url.origin) return route.abort();
      if (stage === "type ahead of the first resize" && address.pathname.endsWith("/resize") && !delayedResize) {
        delayedResize = route;
        return;
      }
      if (address.pathname === "/ui/api/sessions/open") {
        if (stage === "refusal stays inline") {
          return route.fulfill({status:400, json:{ok:false, error:{code:"host_key_untrusted",
            details:{open_outcome:"not_started", diagnostic:{route:"target"}}}}});
        }
        opens.push(stage);
        const {target, command, profile} = request.postDataJSON();
        if (!["reliability-pty", "spare-board"].includes(target) || command || profile) return route.abort();
        if (stage === "new shell on same device" || stage === "drop opening response") {
          // The real manager opens it. Drop or stall just this response.
          const reply = await route.fetch({maxRedirects:0});
          assert(reply.ok());
          await reply.dispose();
          if (stage === "drop opening response") return route.abort();
          return;
        }
      }
      if (address.pathname.includes("/open/requests/")) openQueries++;
      if (outage && /\/(observe|heartbeat|live)$/.test(address.pathname)) return route.abort();
      if (address.pathname.endsWith("/input")) {
        httpWrites++;
        if (stage === "a stalled HTTP response must not block the following keys" && !stalledHTTP) {
          stalledHTTP = route;
          const reply = await route.fetch({maxRedirects:0});
          assert(reply.ok());
          await reply.dispose();
          return;
        }
        if (stage === "recover a missing HTTP acknowledgement") {
          const reply = await route.fetch({maxRedirects:0});
          assert(reply.ok());
          await reply.dispose();
          return route.abort();
        }
      }
      if (address.pathname.includes("/inputs/")) {
        assert.equal(request.method(), "GET");
        receiptQueries++;
        if (stage === "an in-flight write guards navigation on narrow screens" ||
            stage === "lost acknowledgement and unavailable receipt, no automatic write retry" ||
            stage === "switch shells while only the original receipt is pending") return route.abort();
      }
      return route.continue();
    });
    // Lose a single acknowledgement after the real manager has written it.
    // Never copy terminal contents, credentials or grant tickets into logs.
    await page.addInitScript(() => {
      const send = WebSocket.prototype.send;
      window.liveInputs = 0;
      WebSocket.prototype.send = function(data) {
        const frame = JSON.parse(data);
        if (frame.kind === "input") {
          window.liveInputs++;
          if (frame.params.data === " " || frame.params.data === "A") {
            window.printableKeys ??= [];
            window.printableKeys.push(frame.params.request_id.startsWith("key-"));
          }
          if (window.holdAck || window.loseAck) {
            const delay = window.holdAck;
            window.holdAck = false;
            window.loseAck = false;
            const receive = this.onmessage;
            this.onmessage = event => {
              if (JSON.parse(event.data).seq === frame.seq) {
                this.onmessage = receive;
                if (delay) {
                  window.finishInput = () => { window.finishInput = null; receive.call(this, event); };
                  return;
                }
                window.ackDropped = true;
                this.close();
              } else receive.call(this, event);
            };
          }
        }
        return send.call(this, data);
      };
    });
    const field = id => page.locator("#" + id);
    const terminal = page.locator("#session-terminal .xterm-screen");
    const selected = () => page.locator("#term-tabs [aria-selected=true]").getAttribute("data-tab-id");
    const displayed = word => page.waitForFunction(value =>
      document.querySelector("#session-terminal .xterm-rows")?.textContent.includes(value), word);
    const ready = () => page.waitForFunction(() =>
      document.activeElement?.classList.contains("xterm-helper-textarea") &&
      !document.getElementById("session-release").disabled);
    async function type(word) {
      await ready();
      await page.keyboard.type(word, {delay: 44});
      await displayed(word);
      await ready();
    }

    stage = "open and type";
    await page.goto(url.href);
    await field("session-open-picker").click();
    await field("session-open-submit").click();
    await displayed("READY 1>");
    const colors = await page.locator("#session-terminal .xterm-rows").evaluate(element => {
      const cell = [...element.querySelectorAll("span")].find(s => s.textContent.includes("READY"));
      return [cell?.style.color, cell?.style.backgroundColor];
    });
    assert.deepEqual(colors, ["rgb(25, 218, 177)", "rgb(14, 27, 44)"]);
    await terminal.click({position:{x:100, y:60}});
    // Count the actual SSH echo in xterm's DOM, not a local write response.
    // Publish timings without imposing a machine-specific frame budget on CI.
    await page.evaluate(() => {
      const rows = document.querySelector("#session-terminal .xterm-rows");
      const keys = [], timings = [];
      const key = event => { if (/^[a-z]$/.test(event.key)) keys.push(performance.now()); };
      const observer = new MutationObserver(() => {
        const count = rows.textContent.replace(/[^a-z]/g, "").length;
        const now = performance.now();
        while (timings.length < Math.min(keys.length, count)) timings.push(now - keys[timings.length]);
      });
      window.addEventListener("keydown", key, true);
      observer.observe(rows, {subtree:true, childList:true, characterData:true});
      window.endSample = () => {
        observer.disconnect();
        window.removeEventListener("keydown", key, true);
        return timings.sort((a,b) => a-b);
      };
    });
    await type("hello");
    const sample = "abcdefghijklmnopqrstuvwxyz";
    await type(sample);
    const delays = await page.evaluate(() => window.endSample());
    assert.equal(delays.length, sample.length + 5);
    const percentile = p => Math.round(delays[Math.ceil(delays.length * p) - 1] * 10) / 10;
    console.log("SSH keydown to xterm DOM (ms)", {count:delays.length, p50:percentile(.5), p95:percentile(.95)});
    assert(await page.evaluate(() => window.liveInputs > 0));
    stage = "space and shifted letters use the ordinary typing path";
    await page.keyboard.press("Space");
    await ready();
    await page.keyboard.press("Shift+A");
    await displayed("xyz A");
    await ready();
    assert.deepEqual(await page.evaluate(() => window.printableKeys), [true, true]);

    stage = "silent SSH failure while local manager remains online";
    await page.keyboard.press("!");
    await displayed("PAUSED>");
    const start = Date.now();
    await page.keyboard.type("pending", {delay: 45});
    await field("term-reconnect").waitFor({timeout: 11000});
    const elapsed = Date.now() - start;
    assert(elapsed < 10000);
    assert(await field("session-release").isHidden());
    assert.match(await field("term-connection-note").innerText(), /核对结果/);
    assert(await field("session-disconnect").isHidden(), "Do not show the same warning twice");
    const before = await page.evaluate(() => window.liveInputs);
    await terminal.click({position:{x:100, y:60}});
    await page.keyboard.type("ignored");
    assert.equal(await page.evaluate(() => window.liveInputs), before);
    stage = "type ahead of the first resize";
    const resizing = page.waitForRequest(req => new URL(req.url()).pathname.endsWith("/resize"));
    await field("term-reconnect").click();
    await displayed("READY 2>");
    await resizing;
    await type("renewe");
    await delayedResize.continue();
    const original = await selected();

    stage = "refusal stays inline";
    const beforeRefusal = await field("session-terminal").boundingBox();
    await field("session-open-picker").click();
    const repair = page.getByRole("button", {name:"核对 SSH 指纹",exact:true});
    await repair.waitFor();
    assert.deepEqual(await field("session-terminal").boundingBox(), beforeRefusal,
      "An action for a rejected extra tab must not resize the working PTY");
    assert(await repair.evaluate(button => !!button.closest("#term-strip")));
    const originalViewport = page.viewportSize();
    for (const width of [320,390,760,900]) {
      await page.setViewportSize({width,height:810});
      assert(await repair.evaluate(button => {
        const box = button.getBoundingClientRect();
        const bar = button.closest("#term-strip").getBoundingClientRect();
        const tab = document.querySelector("#term-tabs [aria-selected=true]").getBoundingClientRect();
        return box.left >= bar.left && box.right <= bar.right + 1 && box.width >= 32 &&
          document.elementFromPoint(box.left+box.width/2,box.top+box.height/2)?.closest("button") === button &&
          tab.left + 32 < box.left && document.documentElement.scrollWidth <= innerWidth + 1;
      }), "The recovery action must stay reachable at width "+width);
    }
    await page.setViewportSize(originalViewport);
    assert.equal(await selected(), original);
    assert.equal(await page.locator("dialog[open]").count(), 0);
    assert.equal(openQueries, 0);
    stage = "cancel a tab request while the last key is still in flight";
    await terminal.click({position:{x:100, y:60}});
    await page.evaluate(() => { window.holdAck = true; });
    await page.keyboard.press("d");
    await page.waitForFunction(() => Boolean(window.finishInput));
    await field("session-open-picker").click();
    assert.equal(await field("session-open-picker").getAttribute("aria-busy"), "true");
    await field("session-open-picker").click();
    assert.equal(await field("session-open-picker").getAttribute("aria-busy"), "false");
    assert.equal(opens.length, 2);
    stage = "new shell on same device";
    const openAfterAck = page.waitForRequest(request => new URL(request.url()).pathname === "/ui/api/sessions/open",
                                               {timeout:3500});
    await field("session-open-picker").click();
    // The socket is still alive. Its reply never arrives until after the
    // new shell starts. Recover the key exclusively by its original ID.
    await openAfterAck;
    assert.equal(receiptQueries, 1);
    await page.evaluate(() => window.finishInput());
    await displayed("READY 3>");
    assert(await repair.isHidden(),"The old repair action must leave with the rejected opening");
    assert.equal(openQueries, 1, "Recover the original opening by ID, without a second POST");
    const second = await selected();
    assert.notEqual(original, second);
    assert.equal(new Set(await page.locator("#term-tabs [role=tab]").allInnerTexts()).size, 2);
    await type("secon");

    stage = "an in-flight write guards navigation on narrow screens";
    for (const width of [320, 390]) {
      await page.setViewportSize({width, height:844});
      await page.waitForFunction(() => {
        const strip = document.querySelector("#term-tabs").getBoundingClientRect();
        const outer = document.querySelector("#term-strip").getBoundingClientRect();
        const add = document.querySelector("#session-open-picker").getBoundingClientRect();
        const active = document.querySelector('#term-tabs [aria-selected="true"]');
        const tab = active.getBoundingClientRect(), number = active.querySelector(".term-tab-number");
        return add.width >= 32 && add.left >= strip.right && add.right <= outer.right + 1 &&
          number?.clientWidth && number.scrollWidth <= number.clientWidth + 1 &&
          tab.left >= strip.left - 1 && tab.right <= strip.right + 1;
      });
    }
    await terminal.click({position:{x:100, y:60}});
    await page.evaluate(() => { window.holdAck = true; });
    await page.keyboard.press("d");
    await page.waitForFunction(() => Boolean(window.finishInput));
    await field("session-list-back").click();
    const sibling = page.locator('#session-list [data-session-id="' + original + '"]');
    await sibling.click();
    await page.getByRole("status").filter({hasText:"当前会话的输入回执尚未确认。"}).waitFor();
    await page.getByRole("button", {name:"返回当前会话"}).and(page.locator(":focus")).waitFor();
    assert.equal(await sibling.getAttribute("aria-pressed"), "false");
    await page.keyboard.press("Enter");
    await page.locator("#session-title:focus").waitFor();
    assert.equal(await selected(), second);

    stage = "receipt arrives while hidden";
    await page.evaluate(() => {
      Object.defineProperty(document, "hidden", {value:true, configurable:true});
      document.dispatchEvent(new Event("visibilitychange"));
      window.finishInput();
      delete document.hidden;
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await displayed("second");
    await page.setViewportSize({width:1440, height:900});
    await terminal.click({position:{x:100, y:60}});
    await ready();
    assert(await field("session-input-recovery").isHidden());

    stage = "lost acknowledgement and unavailable receipt, no automatic write retry";
    const writesBeforeLoss = httpWrites;
    const queriesBeforeLoss = receiptQueries;
    await page.evaluate(() => { window.loseAck = true; });
    await page.keyboard.press("x");
    await page.waitForFunction(() => window.ackDropped);
    await field("session-owner").filter({hasText:"输入待核实"}).waitFor();
    await displayed("secondx");
    await terminal.click({position:{x:100, y:60}});
    await page.keyboard.type("blocked");
    assert.equal(httpWrites, writesBeforeLoss);

    stage = "switch shells while only the original receipt is pending";
    const uncertain = page.locator('[data-tab-id="' + second + '"]');
    await field("session-open-picker").click();
    await displayed("READY 4>");
    await type("independent");
    assert.match(await uncertain.innerText(), /待核实/);
    await page.locator('[data-tab-id="' + original + '"]').click();
    await displayed("renewed");
    assert.match(await uncertain.innerText(), /待核实/);
    await type("back");
    assert(receiptQueries > queriesBeforeLoss && receiptQueries <= queriesBeforeLoss + 3);
    const beforeQuery = httpWrites, failedLookups = receiptQueries;
    stage = "automatically recover when the original terminal is visible again";
    await uncertain.click();
    await displayed("secondx");
    await field("session-input-recovery").waitFor({state:"hidden"});
    assert.equal(receiptQueries, failedLookups + 1);
    assert.equal(httpWrites, beforeQuery);
    await terminal.click({position:{x:100, y:60}});
    stage = "recover a missing HTTP acknowledgement";
    await type("a");
    assert.equal(receiptQueries, failedLookups + 2);
    assert.equal(httpWrites, beforeQuery + 1);
    assert(await field("session-input-recovery").isHidden());
    stage = "a stalled HTTP response must not block the following keys";
    await type("gain");
    await displayed("secondxagain");
    assert(stalledHTTP);
    assert.equal(receiptQueries, failedLookups + 3);
    assert(httpWrites > writesBeforeLoss, "New inputs should still work over HTTP after a lost socket");

    stage = "local connection lost and restored";
    outage = true;
    await field("term-connection").waitFor({timeout: 11000});
    assert.match(await field("term-connection-note").innerText(), /管理器/);
    assert.doesNotMatch(await field("session-status").textContent(), /已连接/);
    assert(await field("session-release").isHidden());
    const blockedAt = httpWrites;
    await terminal.click({position:{x:100, y:60}});
    await page.keyboard.type("blocked");
    outage = false;
    await field("term-connection").waitFor({state:"hidden"});
    assert.equal(httpWrites, blockedAt);
    assert.equal(await selected(), second);
    assert.deepEqual(opens, ["open and type", "type ahead of the first resize",
      "new shell on same device", "switch shells while only the original receipt is pending"]);

    stage = "save a second device and explicitly switch without a confirmation";
    const devices = page.locator('button[data-view="devices"]');
    const open = field("device-workspace-detail").getByRole("button", {name:"打开终端", exact:true});
    await devices.click();
    await field("add-device").click();
    await field("device-host").fill("spare-board");
    await field("device-host").press("Enter");
    await open.waitFor();
    assert(await field("change-dialog").isHidden());
    assert.equal(opens.length, 4);
    stage = "drop opening response";
    await open.click();
    await displayed("READY 5>");
    assert.equal(openQueries, 2);
    await type("other");
    stage = "return to most recent terminal on the previous device";
    await devices.click();
    await page.locator('[data-device-name="reliability-pty"] .device-summary').click();
    await open.click();
    await displayed("secondxagain");
    await ready();
    assert.equal(await selected(), second);
    assert.equal(opens.length, 5, "The same page must return to its most recent matching shell");

    stage = "a cancelled picker must not retarget the next plus";
    await field("term-more").click();
    await page.getByText("选择设备新建终端…", {exact:true}).click();
    const picker = field("session-opening");
    await picker.getByRole("radio", {name:/spare-board/}).check();
    await field("session-open-close").click();
    await ready();
    await field("session-open-picker").click({modifiers:["Shift"]});
    assert.equal(await field("session-target").evaluate(element => element.value), "reliability-pty");
    await field("session-open-close").click();
    await ready();
    assert.equal(opens.length, 5);

    stage = "another page has no previous choice among the three open shells";
    const observer = await browser.newPage({viewport:{width:1280, height:800}});
    observer.setDefaultTimeout(7000);
    observer.on("pageerror", () => errors++);
    url.searchParams.set("view", "devices");
    await observer.goto(url.href);
    await observer.locator('[data-device-name="reliability-pty"] .device-summary').click();
    await observer.locator("#device-workspace-detail").getByRole("button", {name:"打开终端", exact:true}).click();
    await observer.waitForFunction(() => document.querySelector("#session-search").value === "reliability-pty" &&
      document.querySelectorAll("#session-list [data-session-id]").length === 3);
    assert(await observer.locator("#session-search").isVisible());
    assert(await observer.locator("#session-opening").isHidden());
    assert(await observer.locator("#session-release").isHidden());
    await observer.close();

    stage = "a background connection ends without taking focus or losing its tab";
    await page.bringToFront();
    const names = () => page.locator("#term-tabs [role=tab]").filter({hasText:"reliability-pty"}).allInnerTexts();
    const beforeLoss = await names();
    assert.equal(beforeLoss.length, 3);
    await terminal.click({position:{x:100, y:60}});
    await type("~");
    const lostTab = page.locator('[data-tab-id="' + original + '"]').filter({hasText:"已断开"});
    await lostTab.waitFor();
    assert.equal(await selected(), second);
    await type("safe");
    await lostTab.click();
    await displayed("renewedback");
    await field("term-reconnect").click();
    await displayed("READY 6>");
    await type("recovered");
    assert.equal(opens.length, 6);
    assert(![original, second].includes(await selected()));
    const afterRecovery = await names();
    const number = name => Number(name.split(" · ").at(-1));
    assert.deepEqual(afterRecovery.slice(0, 2), beforeLoss.slice(1), "A sibling must keep its previous number");
    assert.equal(afterRecovery.length, 3);
    assert.equal(number(afterRecovery.at(-1)), Math.max(...beforeLoss.map(number)) + 1);
    assert.equal(await page.locator("#term-tabs [aria-selected=true]").innerText(), afterRecovery.at(-1));
    stage = "plus always opens the selected device even in a large roster";
    await field("session-open-picker").click();
    await displayed("READY 7>");
    await type("rightboard");
    assert.equal(opens.length, 7);
    assert.equal(await page.locator("dialog[open]").count(), 0);
    stage = "reload after reconnect preserves each tab number and never claims its input";
    const labels = () => page.locator("#term-tabs [role=tab]").evaluateAll(tabs =>
      tabs.map(tab => [tab.dataset.tabId,tab.getAttribute("aria-label")]));
    const existing = await labels(), last = await selected();
    await page.reload();
    await displayed("rightboard");
    await field("session-claim").waitFor();
    assert.equal(await selected(),last);
    assert.deepEqual(await labels(),existing);
    stage = "an explicit tab reorder survives another reload";
    await page.locator('[data-tab-id="' + last + '"]').press("Alt+ArrowLeft");
    const reordered = await labels();
    assert.notDeepEqual(reordered,existing);
    await page.reload();
    await displayed("rightboard");
    await field("session-claim").waitFor();
    assert.equal(await selected(),last);
    assert.deepEqual(await labels(),reordered);
    stage = "stale saved numbers cannot make two live siblings indistinguishable";
    await page.evaluate(() => {
      const key = "rmg.terminal.numbers";
      const saved = JSON.parse(sessionStorage.getItem(key));
      sessionStorage.setItem(key, JSON.stringify(saved.map(([id]) => [id, 2])));
    });
    await page.reload();
    await displayed("rightboard");
    await field("session-claim").waitFor();
    assert.equal(await selected(), last);
    const repaired = await names();
    assert.equal(repaired.length, 4);
    assert.equal(new Set(repaired.map(number)).size, 4);
    assert.equal(opens.length,7);
    await field("session-claim").click();
    await type("resumed");
    await displayed("rightboardresumed");
    stage = "switch back to long output, read only the suffix after a fresh authority check";
    const rowCount = () => page.locator("#session-terminal .xterm-rows > div").count();
    const resize = async (width, previous, grow) => {
      await page.setViewportSize({width, height:850});
      await page.waitForFunction(([rows, taller]) => {
        const count = document.querySelectorAll("#session-terminal .xterm-rows > div").length;
        return count > 0 && (taller ? count > rows : count < rows);
      }, [previous, grow]);
    };
    await resize(390, await rowCount(), false);
    await page.keyboard.press("@");
    await displayed("日志 11999 终端回显");
    const small = await rowCount();
    await resize(1440, small, true);
    await displayed("日志 11999 终端回显");
    await ready();
    await page.locator('[data-tab-id="' + second + '"]').click();
    await displayed("secondxagain~safe");
    await field("session-claim").click();
    await ready();
    await page.keyboard.type("+");
    await displayed("sent");
    assert(!/日志 11999|后台新增内容/.test(await terminal.innerText()));
    await resize(645, await rowCount(), false);
    const firstRead = page.waitForRequest(req => new URL(req.url()).pathname.endsWith("/" + last + "/observe"));
    await page.locator('[data-tab-id="' + last + '"]').click();
    await displayed("后台新增内容");
    await displayed("日志 11999 终端回显");
    assert(Number(new URL((await firstRead).url()).searchParams.get("offset")) > 65536);
    assert(!(await terminal.innerText()).includes("secondxagain"));
    await type("live");
    assert(await field("session-follow-output").isHidden());
    await page.setViewportSize({width:1440, height:850});
    stage = "an expired lease or a log gap invalidates the previous screen";
    const observeLast = url => url.pathname.endsWith("/" + last + "/observe");
    for (const change of ["lease", "target", "gap"]) {
      await page.locator('[data-tab-id="' + second + '"]').click();
      await displayed("secondxagain~safesent");
      const offsets = [];
      const invalidate = async route => {
        offsets.push(Number(new URL(route.request().url()).searchParams.get("offset")));
        if (offsets.length > 1) return route.continue();
        const response = await route.fetch({maxRedirects:0});
        const json = await response.json();
        if (change === "lease") json.result.session.control_changed_at += 1;
        else if (change === "target") json.result.session.target_generation += "-replaced";
        else json.result.output.gap = true;
        await route.fulfill({response,json});
        await response.dispose();
      };
      await page.route(observeLast, invalidate);
      await page.locator('[data-tab-id="' + last + '"]').click();
      await displayed("后台新增内容");
      await displayed("live");
      await ready();
      await page.unroute(observeLast, invalidate);
      assert(offsets[0] > 65536 && offsets[1] === 0, "Discard a stale renderer before full replay");
    }
    assert.equal(opens.length,7);
    assert.equal(errors, 0);
    console.log("Verified SSH timeout, recovery, same-device tabs and lost reply", {elapsed, receiptQueries});
  } finally {
    await browser.close();
  }
}
main().catch(error => {
  console.error("Terminal reliability failure", stage, error.name, error.stack?.split("\n").find(line => line.includes(".cjs:")));
  process.exitCode = 1;
});
