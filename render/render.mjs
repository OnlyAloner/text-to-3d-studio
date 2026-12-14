// node render.mjs <code.js|model.glb> <outdir> [views.json] — рендер модели в headless Chromium.
// Код: пишет outdir/model.glb и outdir/view-N.jpg. Готовый GLB: только снимки view-N.jpg.
// Печатает JSON {ok, stats|error}.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
const PW = '/home/onlyalonery/.local/lib/node-v22.20.0-linux-x64/lib/node_modules/@playwright/cli/node_modules/playwright-core/index.mjs';
const { chromium } = await import(PW);

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.dirname(here);
const [codeFile, outDir, viewsArg] = process.argv.slice(2);
const views = viewsArg ? JSON.parse(viewsArg) : [[0.6, 0.35]];
const isGlb = codeFile.endsWith('.glb');
const MAP = {
  '/render/': path.join(root, 'render/'),
  '/static/': path.join(root, 'static/'),
  '/vendor/three/': path.join(root, 'node_modules/three/'),
};
const TYPES = { '.js': 'text/javascript', '.mjs': 'text/javascript', '.html': 'text/html' };

const out = (o) => { process.stdout.write(JSON.stringify(o) + '\n'); };
const browser = await chromium.launch({ channel: 'chromium', args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] });
const killer = setTimeout(() => { out({ ok: false, error: 'рендер не уложился в 120 с' }); process.exit(2); }, 120000);
try {
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  await page.route('**/*', async (route) => {
    const u = new URL(route.request().url());
    if (u.host !== 'render.local') return route.abort();
    if (isGlb && u.pathname === '/input.glb') return route.fulfill({ body: fs.readFileSync(codeFile), contentType: 'model/gltf-binary' });
    for (const [pre, dir] of Object.entries(MAP)) {
      if (u.pathname.startsWith(pre)) {
        const f = path.normalize(path.join(dir, u.pathname.slice(pre.length)));
        if (!f.startsWith(dir) || !fs.existsSync(f)) break;
        return route.fulfill({ body: fs.readFileSync(f), contentType: TYPES[path.extname(f)] || 'application/octet-stream' });
      }
    }
    return route.fulfill({ status: 404, body: '' });
  });
  await page.goto('http://render.local/render/page.html');
  await page.waitForFunction('window.ready === true', null, { timeout: 30000 }).catch(() => {
    throw new Error('страница рендера не поднялась: ' + errors.join('; '));
  });
  const code = isGlb ? null : fs.readFileSync(codeFile, 'utf8');
  const res = await page.evaluate(async ([code, views]) => {
    try { return { ok: true, ...(await (code === null ? window.runGlb(views) : window.runBuild(code, views))) }; }
    catch (e) { return { ok: false, error: String(e && e.stack || e).slice(0, 1500) }; }
  }, [code, views]);
  if (!res.ok) { out(res); process.exitCode = 1; }
  else {
    fs.mkdirSync(outDir, { recursive: true });
    if (res.glb) fs.writeFileSync(path.join(outDir, 'model.glb'), Buffer.from(res.glb, 'base64'));
    res.images.forEach((d, i) => fs.writeFileSync(path.join(outDir, `view-${i}.jpg`), Buffer.from(d.split(',')[1], 'base64')));
    out({ ok: true, stats: res.stats, views: res.images.length });
  }
} catch (e) {
  out({ ok: false, error: String(e && e.message || e).slice(0, 1500) });
  process.exitCode = 1;
} finally {
  clearTimeout(killer);
  await browser.close();
}
