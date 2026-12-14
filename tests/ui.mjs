// node tests/ui.mjs <base> <login> <password> <object-id> <shotdir> — сквозная проверка вьюера и комментариев.
const PW = '/home/onlyalonery/.local/lib/node-v22.20.0-linux-x64/lib/node_modules/@playwright/cli/node_modules/playwright-core/index.mjs';
const { chromium } = await import(PW);
const [BASE, LOGIN, PASS, OID, SHOTS] = process.argv.slice(2);
const mobile = process.env.MOBILE === '1';
const browser = await chromium.launch({ channel: 'chromium', args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
const page = await browser.newPage(mobile ? { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true } : { viewport: { width: 1280, height: 760 } });
const errs = []; page.on('pageerror', e => errs.push(String(e))); page.on('console', m => m.type() === 'error' && errs.push(m.text()));
await page.goto(BASE + '/');
await page.fill('input[name=login]', LOGIN); await page.fill('input[name=password]', PASS);
await page.click('#login-form button');
await page.waitForSelector('.grid, .empty');
await page.goto(`${BASE}/o/${OID}`);
await page.waitForSelector('.stage[data-ready="1"]', { timeout: 60000 });
await page.waitForTimeout(1500);
await page.click('.stage-tools [data-act=point]');
const st = await page.locator('.stage').boundingBox();
const hint = await page.locator('.pick-hint').isVisible();
await page.mouse.click(st.x + st.width * 0.5, st.y + st.height * 0.45);
await page.waitForTimeout(700);
const pop = await page.locator('.comment-pop').isVisible();
const part = pop ? await page.locator('.pop-part').textContent() : '';
await page.screenshot({ path: `${SHOTS}/t-pop.png` });
if (pop) {
  await page.fill('.comment-pop textarea', 'Тестовый комментарий: край тоньше');
  await page.click('.comment-pop button.primary');
  await page.waitForTimeout(1200);
}
const n = await page.locator('.comments li').count();
if (n) { await page.locator('.comments li').last().click(); await page.waitForTimeout(1200); }
await page.screenshot({ path: `${SHOTS}/t-after.png`, fullPage: mobile });
console.log(JSON.stringify({ hint, pop, part, comments: n, pins: await page.locator('.pin').count(), errs }));
await browser.close();
