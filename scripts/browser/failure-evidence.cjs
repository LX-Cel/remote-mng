"use strict";

const fs = require("node:fs/promises");
const path = require("node:path");

// Call only after the suite has verified ownership of its synthetic manager.
module.exports = function observe(page, suite) {
  const directory = process.env.RMG_BROWSER_EVIDENCE;
  if (!directory) return async () => {};
  const recent = [];
  const categories = new Set(["admin", "files", "operations", "overview", "sessions", "targets", "tasks", "testing", "update", "workflows"]);
  const started = Date.now();
  function append(request, status) {
    const url = new URL(request.url());
    const category = url.pathname.split("/")[3];
    recent.push({ms: Date.now() - started, section: categories.has(category) ? category : "other",
      method: request.method(), status});
    if (recent.length > 80) recent.shift();
  }
  page.on("response", response => append(response.request(), response.status()));
  page.on("requestfailed", request => append(request, "failed"));
  return async () => {
    try {
      await fs.mkdir(directory, {recursive: true});
      await fs.writeFile(path.join(directory, suite + ".json"), JSON.stringify(recent, null, 2));
      await page.screenshot({path: path.join(directory, suite + ".png"), timeout: 4000,
        mask: [page.locator("input, textarea, pre, code, [contenteditable=true], [data-sensitive]")]});
    } catch { console.error("Browser failure evidence was partially unavailable"); }
  };
};
