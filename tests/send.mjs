// node tests/send.mjs <base> <login> <password> <object-id> <shotdir> — распил под A1 и «Напечатать на A1» (через ~/a1).
const PW = '/home/onlyalonery/.local/lib/node-v22.20.0-linux-x64/lib/node_modules/@playwright/cli/node_modules/playwright-core/index.mjs';
const { chromium } = await import(PW);
const [BASE, LOGIN, PASS, OID, SHOTS] = process.argv.slice(2);
const browser = await chromium.launch({ channel: 'chromium', args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
const page = await browser.newPage({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true });
const errs = []; page.on('pageerror', e => errs.push(String(e))); page.on('console', m => m.type() === 'error' && errs.push(m.text()));
page.on('dialog', d => d.dismiss());  // живой принтер в проверке не запускаем
await page.goto(BASE + '/');
await page.fill('input[name=login]', LOGIN); await page.fill('input[name=password]', PASS);
await page.click('#login-form button');
await page.waitForSelector('.grid, .empty');
await page.goto(`${BASE}/o/${OID}`);
await page.waitForSelector('.stage[data-ready="1"]', { timeout: 60000 });
if (process.env.SIZE) {
  await page.locator('.print-form [name=size]').fill(process.env.SIZE);
  await page.locator('.print-form [name=printer]').selectOption('bambu');
  await page.locator('.print-form button.primary').click();
  await page.waitForSelector('.print-busy:not([hidden])', { timeout: 10000 });
}
await page.waitForSelector('.send-form:not([hidden])', { timeout: 600000 });
const form = page.locator('.print'); await form.scrollIntoViewIfNeeded();
await form.screenshot({ path: `${SHOTS}/send-before.png` });
await page.click('.send-form button.primary');
await page.waitForFunction(() => /Нарезано|Отправлено|Печата|Не получилось/.test(document.querySelector('.send-state')?.textContent || ''), null, { timeout: 600000 });
await form.screenshot({ path: `${SHOTS}/send-after.png` });
console.log(JSON.stringify({ printer: await page.locator('.send-printer').textContent(), state: await page.locator('.send-state').textContent(),
  button: await page.locator('.send-form button.primary').textContent(), errs }));
await browser.close();
