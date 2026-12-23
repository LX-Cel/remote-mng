"use strict";

// The compact picker and desktop filter group control the same query.
module.exports = async function chooseActivityKind(page, kind) {
  const picker = page.locator("#activity-kind");
  await page.locator("#activity-kinds:visible, #activity-kind:visible").first().waitFor();
  if (await picker.isVisible()) await picker.selectOption(kind);
  else await page.locator('#activity-kinds [data-activity-filter-kind="' + kind + '"]').click();
};
