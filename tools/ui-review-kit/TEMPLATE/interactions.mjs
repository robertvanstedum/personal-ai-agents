// interactions.mjs - executable interaction checks for this package.
// Default export: array of {name, widths?: [..] (default [390, 1440]), state?, alts?, run: async (page, ctx) => {}}.
// The page is already loaded (alt/state/bare=1). ctx = {assert, alt, state, width, goto(stateId), url(stateId), config}. Throw to fail.
export default [
  {
    name: 'adding an item appends it to the list',
    async run(page, ctx) {
      const before = await page.locator('[data-item]').count();
      await page.getByLabel('New item').fill('Check me');
      await page.getByRole('button', { name: 'Add item' }).click();
      ctx.assert.equal(await page.locator('[data-item]').count(), before + 1, 'item count should grow by one');
    },
  },
  {
    name: 'a typed draft survives opening the details panel',
    widths: [390],
    async run(page, ctx) {
      await page.getByLabel('New item').fill('half-typed thought');
      await page.getByRole('button', { name: 'Show details' }).click();
      ctx.assert.equal(await page.getByLabel('New item').inputValue(), 'half-typed thought', 'draft was lost');
    },
  },
];
