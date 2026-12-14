// node tests/print.mjs <base> <login> <password> <object-id> <shotdir> — распил для печати: форма, ожидание, три вида.
const PW = '/home/onlyalonery/.local/lib/node-v22.20.0-linux-x64/lib/node_modules/@playwright/cli/node_modules/playwright-core/index.mjs';
const { chromium } = await import(PW);
const [BASE, LOGIN, PASS, OID, SHOTS] = process.argv.slice(2);
const mobile = process.env.MOBILE === '1';
const browser = await chromium.launch({ channel: 'chromium', args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
const page = await browser.newPage(mobile ? { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true } : { viewport: { width: 1280, height: 800 } });
const errs = []; page.on('pageerror', e => errs.push(String(e))); page.on('console', m => m.type() === 'error' && errs.push(m.text()));
await page.goto(BASE + '/');
await page.fill('input[name=login]', LOGIN); await page.fill('input[name=password]', PASS);
await page.click('#login-form button');
await page.waitForSelector('.grid, .empty');
await page.goto(`${BASE}/o/${OID}`);
await page.waitForSelector('.stage[data-ready="1"]', { timeout: 60000 });
await page.waitForTimeout(800);
const shot = async name => page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: mobile });
if (process.env.SUBMIT !== '0') {
  await page.locator('.print-form [name=size]').fill(process.env.SIZE || '150');
  await page.locator('.print-form button.primary').click();
  await page.waitForSelector('.print-busy:not([hidden])', { timeout: 10000 });
  await page.locator('.print').scrollIntoViewIfNeeded();
  await shot('p-busy');
}
await page.waitForSelector('.print-result:not([hidden])', { timeout: 600000 });
await page.waitForTimeout(2500);
await shot('p-apart');
await page.click('.print-views [data-pv=plate]'); await page.waitForTimeout(2500); await shot('p-plate');
await page.click('.print-views [data-pv=together]'); await page.waitForTimeout(1500); await shot('p-together');
await page.click('.print-views [data-act=print-off]'); await page.waitForTimeout(2000);
const pins = await page.locator('.pin').count();
await shot('p-back');
const zip = await page.locator('.print-zip').getAttribute('href');
const r = await page.request.get(BASE + zip);
console.log(JSON.stringify({ sum: await page.locator('.print-sum').textContent(), zip: r.status(), zipBytes: (await r.body()).length,
  pinsBack: pins, errs }));
await browser.close();
