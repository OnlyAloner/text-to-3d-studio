// Слой видео-инструкции: подписи, палец с касанием, титры. Вставляется только при записи.
(() => {
  const css = `
  #demo-layer{position:fixed;inset:0;pointer-events:none;z-index:9999;font-family:system-ui,-apple-system,sans-serif}
  #demo-finger{position:absolute;left:0;top:0;width:34px;height:34px;margin:-17px 0 0 -17px;border-radius:50%;
    background:rgba(31,36,32,.18);border:2.5px solid rgba(255,255,255,.95);box-shadow:0 4px 14px rgba(0,0,0,.25);
    transition:transform .6s cubic-bezier(.2,.8,.2,1),opacity .3s;opacity:0}
  .demo-ripple{position:absolute;width:34px;height:34px;margin:-17px 0 0 -17px;border-radius:50%;border:3px solid #c8643b;
    animation:demo-rip .6s cubic-bezier(.2,.8,.2,1) forwards}
  @keyframes demo-rip{from{transform:scale(.6);opacity:1}to{transform:scale(2.6);opacity:0}}
  #demo-cap{position:absolute;left:14px;right:14px;bottom:22px;display:flex;gap:12px;align-items:center;background:rgba(31,36,32,.94);
    color:#fff;border-radius:18px;padding:14px 16px;box-shadow:0 12px 30px rgba(0,0,0,.3);transform:translateY(140%);transition:transform .5s cubic-bezier(.34,1.4,.64,1)}
  #demo-cap.on{transform:none}
  #demo-cap .n{flex:none;width:34px;height:34px;border-radius:50%;background:#c8643b;display:grid;place-items:center;font-weight:700;font-size:15px}
  #demo-cap .t{font-size:16px;line-height:1.3;font-weight:550}
  #demo-cap .t small{display:block;font-weight:400;opacity:.75;font-size:13.5px;margin-top:2px}
  #demo-cap .t span{display:inline-block;opacity:0;transform:translateY(6px);animation:demo-w .4s cubic-bezier(.2,.8,.2,1) forwards}
  @keyframes demo-w{to{opacity:1;transform:none}}
  #demo-card{position:absolute;inset:0;background:#f3f1ec;display:grid;place-content:center;text-align:center;gap:14px;padding:30px;opacity:0;transition:opacity .5s}
  #demo-card.on{opacity:1}
  #demo-card .logo{width:84px;height:84px;margin:0 auto;border-radius:26px;background:conic-gradient(from 200deg,#2f5d50,#6c9a83,#c8643b,#2f5d50);
    animation:demo-spin 4s linear infinite, demo-in .9s cubic-bezier(.34,1.56,.64,1) both}
  @keyframes demo-spin{to{filter:hue-rotate(360deg)}}
  @keyframes demo-in{from{transform:scale(.4) rotate(-40deg);opacity:0}}
  #demo-card h1{font-size:34px;margin:6px 0 0;color:#1f2420;animation:demo-in2 .7s .15s cubic-bezier(.2,.8,.2,1) both}
  #demo-card p{font-size:18px;color:#5c6058;margin:0;line-height:1.4;animation:demo-in2 .7s .3s cubic-bezier(.2,.8,.2,1) both}
  #demo-card .big{font-size:22px;color:#2f5d50;font-weight:700;animation:demo-in2 .7s .45s cubic-bezier(.2,.8,.2,1) both}
  @keyframes demo-in2{from{opacity:0;transform:translateY(16px)}}
  #demo-progress{position:absolute;left:0;top:0;height:4px;background:#c8643b;transition:width .6s cubic-bezier(.2,.8,.2,1);width:0}`;
  const boot = () => {
    if (document.getElementById('demo-layer')) return;
    const st = document.createElement('style'); st.textContent = css; document.head.appendChild(st);
    const L = document.createElement('div'); L.id = 'demo-layer';
    L.innerHTML = '<div id="demo-progress"></div><div id="demo-card"></div><div id="demo-cap"><div class="n"></div><div class="t"></div></div><div id="demo-finger"></div>';
    document.body.appendChild(L);
  };
  window.__demo = {
    boot,
    finger(x, y, show = true) { boot(); const f = document.getElementById('demo-finger'); f.style.transform = `translate(${x}px,${y}px)`; f.style.opacity = show ? 1 : 0; },
    ripple(x, y) { const r = document.createElement('div'); r.className = 'demo-ripple'; r.style.left = x + 'px'; r.style.top = y + 'px';
      document.getElementById('demo-layer').appendChild(r); setTimeout(() => r.remove(), 700); },
    caption(n, text, sub = '') {
      boot(); const c = document.getElementById('demo-cap');
      if (!text) { c.classList.remove('on'); return; }
      c.classList.remove('on');
      setTimeout(() => {
        c.querySelector('.n').textContent = n;
        c.querySelector('.t').innerHTML = text.split(' ').map((w, i) => `<span style="animation-delay:${i * 45}ms">${w}</span>`).join(' ') + (sub ? `<small>${sub}</small>` : '');
        c.classList.add('on');
      }, 180);
    },
    progress(p) { boot(); document.getElementById('demo-progress').style.width = (p * 100) + '%'; },
    card(html) { boot(); const c = document.getElementById('demo-card'); if (html) { c.innerHTML = html; c.classList.add('on'); } else c.classList.remove('on'); },
  };
  document.readyState === 'loading' ? addEventListener('DOMContentLoaded', boot) : boot();
})();
