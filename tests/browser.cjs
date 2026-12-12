// Optional browser regression check. No connection to the owner's working database.
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { mkdtemp, rm } = require('node:fs/promises');
const { tmpdir } = require('node:os');
const path = require('node:path');
const { chromium } = require('playwright-core');

async function testBrowser(browser, url) {
  const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
  page.setDefaultTimeout(6000);
  const errors = [];
  page.on('pageerror', (e) => errors.push(e));
  const click = (selector) => page.click(selector);
  const fill = (id, value) => page.fill('#' + id, value);
  const choose = (id, value) => page.selectOption('#' + id, value);
  const text = async (selector, value) =>
    assert.ok((await page.innerText(selector)).includes(value), selector + ' should show ' + value);
  async function submit(form) {
    await click('#' + form + '-form button[type=submit]');
    await page.waitForSelector('#app:not([inert])');
  }
  async function entry(kind, amount, fields) {
    await click('[data-view=record]');
    await choose('event-kind', kind);
    await fill('event-amount', amount);
    for (const [field, value] of Object.entries(fields)) {
      const name = 'event-' + field;
      if (['account', 'agreement', 'related'].includes(field)) await choose(name, { index: 1 });
      else await fill(name, value);
    }
    await submit('event');
    await page.waitForSelector('#view-activity');
  }

  await page.goto(url);
  await page.waitForSelector('#auth-screen');
  const password = 'fictional-test-password';
  await fill('password', password);
  await fill('confirm-password', 'wrong');
  await click('#auth-submit');
  await text('#notice', 'do not match');
  await fill('confirm-password', password);
  await click('#auth-submit');
  await click('#empty-onboarding button');
  await fill('new-workspace-name', 'Greenfield Fixture');
  await fill('new-workspace-date', '2025-01-01');
  await submit('workspace');
  await fill('new-account-name', 'Fixture Bank');
  await fill('new-account-opening', '1,00,000');
  await click('#new-account-verified');
  await submit('account');
  await fill('new-project-name', 'Palm Grove');
  await submit('project');
  await entry('agreement', '3,00,000', { party: 'Fixture Homes' });
  await entry('customer_advance', '90000', { account: true, agreement: true });
  await entry('vendor_bill', '60000', {
    party: 'Fixture Nursery',
    reference: 'VN-124',
    date: '2025-02-01',
    due: '2025-02-15',
  });
  await entry('vendor_payment', '25000', { account: true, related: true });

  await click('[data-view=overview]');
  await text('#metric-net', '₹65,000.00');
  await text('#metric-uncollected', '₹2,10,000.00');
  assert.ok(await page.isHidden('#balance-panel'));
  await choose('project-select', '');
  await text('#balances', '₹1,65,000.00');
  await click('#overdue');
  await click('.open-row >> text=Pay');
  await page.waitForSelector('#event-form');
  assert.ok(await page.inputValue('#project-select'));
  await text('#available', '₹35,000.00');
  await click('#use-amount');
  assert.equal(await page.inputValue('#event-amount'), '35000.00');
  await choose('event-account', { index: 1 });
  await fill('event-amount', '35000.01');
  await submit('event');
  await text('#notice', 'exceeds');
  await fill('event-amount', '100.75');
  await submit('event');
  await click('#items-tab');
  await text('#activity-list', '₹34,899.25');
  await click('#transactions-tab');
  await fill('search', 'VN-124');
  assert.equal(await page.locator('details').count(), 1);
  await click('#clear-search');
  await click('summary');
  await click('text=Reverse entry');
  assert.equal(await page.inputValue('#event-amount'), '100.75');
  await fill('event-note', 'Fixture correction');
  page.once('dialog', (d) => d.accept());
  await submit('event');
  await click('#items-tab');
  await text('#activity-list', '₹35,000.00');
  await entry('customer_bill', '300000', { agreement: true });
  await click('#items-tab');
  await click('text=Apply advance');
  await click('#use-amount');
  assert.equal(await page.inputValue('#event-amount'), '90000.00');
  await submit('event');
  await click('#items-tab');
  await text('#activity-list', '₹2,10,000.00');

  await click('[data-view=reports]');
  await fill('start-date', '2025-02-02');
  assert.ok(await page.isDisabled('#export-button'));
  await click('#apply-filters');
  await page.waitForSelector('#export-button:enabled');
  page.once('dialog', (d) => d.accept());
  const [download] = await Promise.all([page.waitForEvent('download'), click('#export-button')]);
  assert.match(download.suggestedFilename(), /^project-report-.*\.xlsx$/);
  assert.equal(await download.failure(), null);
  await page.setViewportSize({ width: 375, height: 800 });
  for (const name of ['overview', 'record', 'accounts', 'reports', 'activity']) {
    await click('[data-view=' + name + ']');
    assert.ok(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      name + ' overflows',
    );
  }
  await click('[data-view=record]');
  await choose('event-kind', 'opening_vendor_bill');
  assert.equal(await page.inputValue('#event-date'), '2025-01-01');
  await click('[data-view=accounts]');
  await fill('new-workspace-name', 'Private Fixture');
  await choose('new-workspace-kind', 'personal');
  await submit('workspace');
  await click('[data-view=reports]');
  assert.ok(await page.isDisabled('#export-button'));
  await click('#logout-button');
  await page.waitForSelector('#auth-screen');
  assert.ok(await page.isHidden('#confirm-wrap'));
  assert.deepEqual(errors, []);
}

async function main() {
  const folder = await mkdtemp(path.join(tmpdir(), 'ledgerly-browser-'));
  const server = spawn(
    'python',
    ['-m', 'estate_tracker', '--no-browser', '--port', '0', '--db', path.join(folder, 'test.sqlite3')],
    { cwd: path.resolve(__dirname, '..'), windowsHide: true },
  );
  server.stderr.pipe(process.stderr);
  const closed = once(server, 'close');
  let browser;
  try {
    const result = await Promise.race([once(server.stdout, 'data'), closed]);
    const url = result[0]?.toString().match(/http:\/\/127\.0\.0\.1:\d+/)?.[0];
    assert.ok(url, 'Test server did not start');
    browser = await chromium.launch({ channel: 'chrome', headless: true });
    await testBrowser(browser, url);
    console.log('Chrome workflow passed.');
  } finally {
    if (browser) await browser.close();
    server.kill();
    await closed;
    await rm(folder, { recursive: true, force: true });
  }
}
main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
