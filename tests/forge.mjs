// node tests/forge.mjs <base> <login> <password> <object-id> <shotdir> [stage] — снимки экрана «Мастерской» (MOBILE=1 — телефон).
const PW = '/home/onlyalonery/.local/lib/node-v22.20.0-linux-x64/lib/node_modules/@playwright/cli/node_modules/playwright-core/index.mjs';
const { chromium } = await import(PW);
const [BASE, LOGIN, PASS, OID, SHOTS, STAGE] = process.argv.slice(2);
const mobile = process.env.MOBILE === '1';
const browser = await chromium.launch({ channel: 'chromium', args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
const page = await browser.newPage(mobile ? { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true } : { viewport: { width: 1280, height: 800 } });
const errs = []; page.on('pageerror', e => errs.push(String(e))); page.on('console', m => m.type() === 'error' && errs.push(m.text()));
await page.goto(BASE + '/');
await page.fill('input[name=login]', LOGIN); await page.fill('input[name=password]', PASS);
await page.click('#login-form button');
await page.waitForSelector('.grid, .empty');
await page.goto(`${BASE}/o/${OID}`);
await page.waitForSelector('.forge:not([hidden]) .f-step', { timeout: 30000 });
if (STAGE) { await page.click(`.f-step[data-stage=${STAGE}]`); }
await page.waitForTimeout(2500);
const tag = mobile ? 'm' : 'd';
await page.screenshot({ path: `${SHOTS}/forge-${STAGE || 'cur'}-${tag}.png`, fullPage: mobile });
console.log(JSON.stringify({ errs }));
await browser.close();
