"use strict";

// Exercise the same contextual commands a keyboard user sees for the selected device.
module.exports = async function deviceCommand(page, label) {
  await page.locator("#term-palette-open").click();
  await page.locator(".term-palette [role=combobox]").fill(label);
  const options = page.locator("#term-palette-results [role=option]").filter({hasText:label});
  await options.first().click();
};
