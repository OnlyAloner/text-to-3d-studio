// node demo/record.mjs <base-url> <ready-id> <build-id> <out-prefix> [photo.jpg] — пишет кадры и concat-список для ffmpeg
// Записывает видео-инструкцию на телефонном экране.
import fs from 'node:fs';
import path from 'node:path';
const PW = '/home/onlyalonery/.local/lib/node-v22.20.0-linux-x64/lib/node_modules/@playwright/cli/node_modules/playwright-core/index.mjs';
const { chromium } = await import(PW);
const [BASE, READY, BUILD, OUT, PHOTO] = process.argv.slice(2);
const here = path.dirname(new URL(import.meta.url).pathname);
const W = 390, H = 844;
// Тексты ролика — под адресата: M3D_DEMO_LOGIN, M3D_DEMO_TEXT, M3D_DEMO_COMMENT, M3D_DEMO_REFINE.
const E = process.env;
const LOGIN = E.M3D_DEMO_LOGIN || 'demo';
const TEXT = E.M3D_DEMO_TEXT || 'Селезёнка взрослого человека, 12×7×4 см, тёмно-вишнёвая, с вырезками на верхнем крае; в воротах артерия и вена.';
const COMMENT = E.M3D_DEMO_COMMENT || 'Здесь край должен быть тоньше';
const REFINE = E.M3D_DEMO_REFINE || 'Сделать края тоньше';

const browser = await chromium.launch({ channel: 'chromium', args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] });
const ctx = await browser.newContext({
  viewport: { width: W, height: H }, deviceScaleFactor: 2, isMobile: true, hasTouch: false,
  locale: 'ru-RU',
});
await ctx.addInitScript({ path: path.join(here, 'overlay.js') });
const page = await ctx.newPage();
// Свой скринкаст: recordVideo кладёт кадр DPR 2 в угол, CDP отдаёт полные пиксели.
const FR = OUT.replace(/\.[^.]+$/, '') + '-frames';
fs.rmSync(FR, { recursive: true, force: true }); fs.mkdirSync(FR, { recursive: true });
const frames = [];
const cdp = await ctx.newCDPSession(page);
cdp.on('Page.screencastFrame', async ({ data, metadata, sessionId }) => {
  const f = path.join(FR, `${String(frames.length).padStart(5, '0')}.jpg`);
  fs.writeFileSync(f, Buffer.from(data, 'base64'));
  frames.push({ f, t: metadata.timestamp });
  await cdp.send('Page.screencastFrameAck', { sessionId }).catch(() => {});
});
await cdp.send('Page.startScreencast', { format: 'jpeg', quality: 88, maxWidth: W * 2, maxHeight: H * 2, everyNthFrame: 1 });
const wait = ms => page.waitForTimeout(ms);
const D = (fn, ...a) => page.evaluate(([f, a]) => window.__demo[f](...a), [fn, a]);

// мутации, которые запускали бы настоящую генерацию, подменяем
await page.route('**/api/objects', r => r.request().method() === 'POST' ? r.fulfill({ json: { id: BUILD } }) : r.continue());
await page.route(`**/api/objects/${READY}/refine`, r => r.fulfill({ json: { ok: true } }));

let fx = W / 2, fy = H * 0.75;
async function point(x, y) { fx = x; fy = y; await D('finger', x, y, true); await wait(650); }
async function center(sel) {
  const el = page.locator(sel).first();
  await el.scrollIntoViewIfNeeded(); await wait(250);
  const b = await el.boundingBox();
  return [b.x + b.width / 2, b.y + b.height / 2];
}
async function tap(sel) {
  const [x, y] = await center(sel);
  await point(x, y); await D('ripple', x, y); await page.mouse.click(x, y); await wait(500);
}
async function type(sel, text, delay = 38) { await tap(sel); await page.keyboard.type(text, { delay }); await wait(400); }
async function drag(dx, dy, steps = 40) {
  const sx = fx, sy = fy;
  await page.mouse.move(sx, sy); await page.mouse.down();
  for (let i = 1; i <= steps; i++) {
    const x = sx + dx * i / steps, y = sy + dy * i / steps;
    await page.mouse.move(x, y);
    await page.evaluate(([x, y]) => { const f = document.getElementById('demo-finger'); f.style.transition = 'opacity .3s'; f.style.transform = `translate(${x}px,${y}px)`; }, [x, y]);
    await wait(28);
  }
  await page.mouse.up();
  await page.evaluate(() => { document.getElementById('demo-finger').style.transition = ''; });
  fx += dx; fy += dy;
}
const TOTAL = 8;
const cap = async (n, t, s = '') => { await D('caption', n, t, s); await D('progress', n / TOTAL); await wait(900); };

await page.goto(BASE + '/');
await D('card', `<div class="logo"></div><h1>Объём</h1><p>Ваш 3D-кабинет:<br>опишите предмет словами — получите объёмную модель</p><div class="big">3d.onlyalonery.uz</div>`);
await wait(4200);
await D('card', '');
await wait(600);

await cap(1, 'Войдите: логин и пароль — в сообщении');
await type('input[name=login]', LOGIN, 90);
await type('input[name=password]', 'xxxxxxxxxxxx', 50);
await tap('#login-form button');
await wait(1800);

await cap(2, 'Нажмите «Новый объект»', 'здесь же — все ваши модели');
await wait(1200);
await tap('a[href="/new"]');
await wait(900);

await cap(3, 'Опишите предмет словами', 'форма, размер, из каких частей, цвет');
await type('textarea[name=text]', TEXT, 22);
await wait(500);
if (PHOTO) {
  await cap(3, 'Можно приложить фото', 'по фото модель получится точнее');
  const [x, y] = await center('label.file'); await point(x, y); await D('ripple', x, y);
  await page.setInputFiles('#new-form input[type=file]', PHOTO);
  await wait(1400);
}
await tap('#new-form button.primary');
await wait(1500);

await cap(4, 'Модель строится несколько минут', 'страницу можно закрыть — она достроится сама');
await D('finger', fx, fy, false);
await wait(5200);

await page.goto(`${BASE}/o/${READY}`);
await wait(2600);
await cap(5, 'Крутите модель пальцем', 'двумя пальцами — приблизить');
const st = await page.locator('.stage').boundingBox();
await point(st.x + st.width * 0.3, st.y + st.height * 0.55);
await drag(190, -20, 45);
await wait(500);
await drag(-120, 40, 35);
await wait(900);

await cap(6, 'Нажмите «📍 Точка» и место на модели', 'и напишите комментарий');
await tap('[data-act=point]');
await wait(500);
await point(st.x + st.width * 0.5, st.y + st.height * 0.5);
await D('ripple', fx, fy); await page.mouse.click(fx, fy);
await wait(1200);
const popOk = await page.locator('.comment-pop').isVisible();
if (popOk) {
  await page.keyboard.type(COMMENT, { delay: 45 });
  await wait(400);
  await tap('.comment-pop button.primary');
  await wait(1800);
}

await cap(7, 'Нажмите на комментарий — камера подлетит к точке');
await tap('.comments li');
await wait(2600);

await cap(8, 'Напишите, что поменять, — будет новая версия', 'отмеченные комментарии тоже учтутся');
await type('.refine textarea', REFINE, 45);
await tap('.refine button.primary');
await wait(1600);
const hasV1 = await page.locator('.stage-versions [data-v="1"]').count();
if (hasV1) {
  await cap(8, 'Все версии сохраняются — их можно сравнить');
  await page.evaluate(() => document.querySelector('.stage').scrollIntoView({ behavior: 'smooth', block: 'start' }));
  await wait(1200);
  await tap('.stage-versions [data-v="1"]'); await wait(2600);
  await tap('.stage-versions [data-v]:last-child'); await wait(2600);
}
await D('caption', 0, '');
await D('finger', fx, fy, false);
await D('progress', 1);
await D('card', `<div class="logo"></div><h1>Готово!</h1><p>Модели можно скачать файлом .glb<br>и открыть в любой 3D-программе</p><div class="big">3d.onlyalonery.uz</div>`);
await wait(4500);

await cdp.send('Page.stopScreencast');
await ctx.close();
await browser.close();
// concat-список с настоящими длительностями кадров
const lines = ['ffconcat version 1.0'];
frames.forEach((fr, i) => {
  const next = frames[i + 1] ? frames[i + 1].t : fr.t + 0.5;
  lines.push(`file '${fr.f}'`, `duration ${Math.max(0.001, next - fr.t).toFixed(3)}`);
});
lines.push(`file '${frames[frames.length - 1].f}'`);
fs.writeFileSync(FR + '/list.txt', lines.join('\n') + '\n');
console.log('frames', frames.length, FR + '/list.txt');
