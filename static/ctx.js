// Помощники, которые получает код модели вторым аргументом (ctx).
export function makeCtx(THREE, BGU) {
  // Simplex-шум 3D (Stefan Gustavson, public domain), с сидом.
  function makeNoise(seed = 1) {
    const rnd = rng(seed), p = new Uint8Array(256);
    for (let i = 0; i < 256; i++) p[i] = i;
    for (let i = 255; i > 0; i--) { const j = Math.floor(rnd() * (i + 1)); [p[i], p[j]] = [p[j], p[i]]; }
    const perm = new Uint8Array(512); for (let i = 0; i < 512; i++) perm[i] = p[i & 255];
    const g = [[1,1,0],[-1,1,0],[1,-1,0],[-1,-1,0],[1,0,1],[-1,0,1],[1,0,-1],[-1,0,-1],[0,1,1],[0,-1,1],[0,1,-1],[0,-1,-1]];
    const F3 = 1 / 3, G3 = 1 / 6;
    return (x, y, z) => {
      const s = (x + y + z) * F3, i = Math.floor(x + s), j = Math.floor(y + s), k = Math.floor(z + s);
      const t = (i + j + k) * G3, x0 = x - i + t, y0 = y - j + t, z0 = z - k + t;
      let i1, j1, k1, i2, j2, k2;
      if (x0 >= y0) { if (y0 >= z0) { i1=1;j1=0;k1=0;i2=1;j2=1;k2=0; } else if (x0 >= z0) { i1=1;j1=0;k1=0;i2=1;j2=0;k2=1; } else { i1=0;j1=0;k1=1;i2=1;j2=0;k2=1; } }
      else { if (y0 < z0) { i1=0;j1=0;k1=1;i2=0;j2=1;k2=1; } else if (x0 < z0) { i1=0;j1=1;k1=0;i2=0;j2=1;k2=1; } else { i1=0;j1=1;k1=0;i2=1;j2=1;k2=0; } }
      const pts = [[x0,y0,z0,0,0,0],[x0-i1+G3,y0-j1+G3,z0-k1+G3,i1,j1,k1],[x0-i2+2*G3,y0-j2+2*G3,z0-k2+2*G3,i2,j2,k2],[x0-1+3*G3,y0-1+3*G3,z0-1+3*G3,1,1,1]];
      let n = 0; const ii = i & 255, jj = j & 255, kk = k & 255;
      for (const [a, b, c, di, dj, dk] of pts) {
        let tt = 0.6 - a*a - b*b - c*c;
        if (tt < 0) continue;
        const gi = perm[ii + di + perm[jj + dj + perm[kk + dk]]] % 12;
        tt *= tt; n += tt * tt * (g[gi][0]*a + g[gi][1]*b + g[gi][2]*c);
      }
      return 32 * n;
    };
  }
  function rng(seed = 1) {
    let s = seed >>> 0 || 1;
    return () => { s ^= s << 13; s ^= s >>> 17; s ^= s << 5; return ((s >>> 0) % 1e9) / 1e9; };
  }
  const noise3 = makeNoise(7);
  const fbm = (x, y, z, oct = 4) => { let a = 0.5, f = 1, s = 0; for (let i = 0; i < oct; i++) { s += a * noise3(x*f, y*f, z*f); a *= 0.5; f *= 2; } return s; };

  // Слить вершины, чтобы смещение не рвало швы.
  const weld = (geo) => { const g = geo.clone(); g.deleteAttribute('normal'); g.deleteAttribute('uv'); const m = BGU.mergeVertices(g, 1e-5); m.computeVertexNormals(); return m; };

  // Сместить каждую вершину по нормали на fn(pos, normal) или заменить позицию,
  // если fn вернула Vector3.
  function displace(geo, fn) {
    const g = geo.index ? geo : weld(geo);
    if (!g.attributes.normal) g.computeVertexNormals();
    const P = g.attributes.position, N = g.attributes.normal, v = new THREE.Vector3(), n = new THREE.Vector3();
    for (let i = 0; i < P.count; i++) {
      v.fromBufferAttribute(P, i); n.fromBufferAttribute(N, i);
      const r = fn(v.clone(), n.clone(), i);
      if (r && r.isVector3) P.setXYZ(i, r.x, r.y, r.z);
      else if (typeof r === 'number') P.setXYZ(i, v.x + n.x * r, v.y + n.y * r, v.z + n.z * r);
    }
    P.needsUpdate = true; g.computeVertexNormals(); g.computeBoundingSphere();
    return g;
  }
  // Гладкая «капля»: сфера высокой детализации, уже сваренная.
  const blob = (radius = 1, detail = 6) => weld(new THREE.IcosahedronGeometry(radius, detail));
  // Тело вращения: профиль [[радиус, высота], …] снизу вверх.
  const lathe = (profile, segments = 64) => new THREE.LatheGeometry(profile.map(([r, y]) => new THREE.Vector2(Math.max(r, 1e-4), y)), segments);
  // Трубка по точкам; radius — число или функция t→радиус (0..1).
  function tube(points, radius = 0.05, tubular = 128, radial = 16, closed = false) {
    const curve = new THREE.CatmullRomCurve3(points.map(p => p.isVector3 ? p : new THREE.Vector3(...p)), closed);
    const geo = new THREE.TubeGeometry(curve, tubular, typeof radius === 'number' ? radius : 1, radial, closed);
    if (typeof radius === 'function') {
      const P = geo.attributes.position, v = new THREE.Vector3();
      for (let i = 0; i <= tubular; i++) {
        const t = i / tubular, c = curve.getPointAt(t), r = radius(t);
        for (let j = 0; j <= radial; j++) {
          const k = i * (radial + 1) + j;
          v.fromBufferAttribute(P, k).sub(c).multiplyScalar(r).add(c);
          P.setXYZ(k, v.x, v.y, v.z);
        }
      }
      geo.computeVertexNormals();
    }
    return geo;
  }
  // Материал: цвет + {roughness, metalness, opacity, clearcoat, transmission, sheen, side, flat, vertexColors}.
  function mat(color = 0xcccccc, o = {}) {
    const m = new THREE.MeshPhysicalMaterial({
      color, roughness: o.roughness ?? 0.55, metalness: o.metalness ?? 0,
      clearcoat: o.clearcoat ?? 0, clearcoatRoughness: o.clearcoatRoughness ?? 0.3,
      sheen: o.sheen ?? 0, transmission: o.transmission ?? 0,
      side: o.side ?? THREE.FrontSide, flatShading: !!o.flat, vertexColors: !!o.vertexColors,
    });
    if (o.opacity != null && o.opacity < 1) { m.transparent = true; m.opacity = o.opacity; m.depthWrite = false; }
    if (o.emissive) { m.emissive = new THREE.Color(o.emissive); m.emissiveIntensity = o.emissiveIntensity ?? 1; }
    return m;
  }
  // Готовый меш с именем (имя видно в комментариях).
  const mesh = (name, geo, material) => { const m = new THREE.Mesh(geo, material); m.name = name; return m; };
  // Текстура, нарисованная на canvas: draw(ctx2d, size).
  function canvasTexture(draw, size = 512) {
    const c = document.createElement('canvas'); c.width = c.height = size;
    draw(c.getContext('2d'), size);
    const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; t.wrapS = t.wrapT = THREE.RepeatWrapping;
    return t;
  }
  const sdf = makeSdf(fbm);
  return { noise3, fbm, rng, makeNoise, weld, displace, blob, lathe, tube, mat, mesh, canvasTexture, sdf,
           sculpt: (shape, o) => sculpt(THREE, shape, o), BufferGeometryUtils: BGU };
}

// --- Лепка расстояниями (SDF): формы сливаются плавно, без швов и комков.
// Фигура — {f(x,y,z) → расстояние до поверхности (<0 внутри), b: [x0,y0,z0,x1,y1,z1] — рамка}.
const V3 = p => p ? (p.isVector3 ? [p.x, p.y, p.z] : p) : [0, 0, 0];
const boxDist = (b, x, y, z) => {
  const dx = Math.max(b[0] - x, 0, x - b[3]), dy = Math.max(b[1] - y, 0, y - b[4]), dz = Math.max(b[2] - z, 0, z - b[5]);
  return Math.sqrt(dx * dx + dy * dy + dz * dz);
};
const grow = (b, k) => [b[0] - k, b[1] - k, b[2] - k, b[3] + k, b[4] + k, b[5] + k];
const smin = (a, b, k) => { if (k <= 0) return Math.min(a, b); const h = Math.max(k - Math.abs(a - b), 0) / k; return Math.min(a, b) - h * h * k * 0.25; };
const smax = (a, b, k) => -smin(-a, -b, k);

function makeSdf(fbm) {
  const S = {};
  const shape = (f, b) => ({ f, b, isShape: true });
  S.sphere = (r, c) => { const [cx, cy, cz] = V3(c); return shape((x, y, z) => Math.hypot(x - cx, y - cy, z - cz) - r, [cx - r, cy - r, cz - r, cx + r, cy + r, cz + r]); };
  // Эллипсоид: приближённое расстояние (Íñigo Quílez), хорошо работает в слияниях.
  S.ellipsoid = (radii, c) => {
    const [a, bb, cc] = V3(radii), [cx, cy, cz] = V3(c);
    return shape((x, y, z) => {
      x -= cx; y -= cy; z -= cz;
      const k0 = Math.hypot(x / a, y / bb, z / cc), k1 = Math.hypot(x / (a * a), y / (bb * bb), z / (cc * cc));
      return k1 === 0 ? -Math.min(a, bb, cc) : k0 * (k0 - 1) / k1;
    }, [cx - a, cy - bb, cz - cc, cx + a, cy + bb, cz + cc]);
  };
  // Коробка: size — полные размеры, round — скругление рёбер.
  S.box = (size, c, round = 0) => {
    const [sx, sy, sz] = V3(size), [cx, cy, cz] = V3(c), hx = sx / 2 - round, hy = sy / 2 - round, hz = sz / 2 - round;
    return shape((x, y, z) => {
      const qx = Math.abs(x - cx) - hx, qy = Math.abs(y - cy) - hy, qz = Math.abs(z - cz) - hz;
      return Math.hypot(Math.max(qx, 0), Math.max(qy, 0), Math.max(qz, 0)) + Math.min(Math.max(qx, qy, qz), 0) - round;
    }, [cx - sx / 2, cy - sy / 2, cz - sz / 2, cx + sx / 2, cy + sy / 2, cz + sz / 2]);
  };
  // Капсула/усечённый конус от a до b: r — число или [ra, rb].
  S.capsule = (a, b, r) => {
    const [ax, ay, az] = V3(a), [bx, by, bz] = V3(b), [ra, rb] = Array.isArray(r) ? r : [r, r];
    const ex = bx - ax, ey = by - ay, ez = bz - az, ll = ex * ex + ey * ey + ez * ez || 1e-12, m = Math.max(ra, rb);
    // Точное расстояние до «скруглённого конуса» (Íñigo Quílez): звенья трубки стыкуются без складок.
    const rr = ra - rb, a2 = ll - rr * rr, il2 = 1 / ll;
    return shape((x, y, z) => {
      const px = x - ax, py = y - ay, pz = z - az;
      if (a2 <= 0) return Math.min(Math.hypot(px, py, pz) - ra, Math.hypot(x - bx, y - by, z - bz) - rb);
      const yy = px * ex + py * ey + pz * ez, zz = yy - ll;
      const qx = px * ll - ex * yy, qy = py * ll - ey * yy, qz = pz * ll - ez * yy;
      const x2 = qx * qx + qy * qy + qz * qz, y2 = yy * yy * ll, z2 = zz * zz * ll, k = Math.sign(rr) * rr * rr * x2;
      if (Math.sign(zz) * a2 * z2 > k) return Math.sqrt(x2 + z2) * il2 - rb;
      if (Math.sign(yy) * a2 * y2 < k) return Math.sqrt(x2 + y2) * il2 - ra;
      return (Math.sqrt(x2 * a2 * il2) + yy * rr) * il2 - ra;
    }, [Math.min(ax, bx) - m, Math.min(ay, by) - m, Math.min(az, bz) - m, Math.max(ax, bx) + m, Math.max(ay, by) + m, Math.max(az, bz) + m]);
  };
  // Цилиндр вдоль Y: радиус, высота, центр, скругление краёв.
  S.cylinder = (r, h, c, round = 0) => {
    const [cx, cy, cz] = V3(c);
    return shape((x, y, z) => {
      const dx = Math.hypot(x - cx, z - cz) - r + round, dy = Math.abs(y - cy) - h / 2 + round;
      return Math.min(Math.max(dx, dy), 0) + Math.hypot(Math.max(dx, 0), Math.max(dy, 0)) - round;
    }, [cx - r, cy - h / 2, cz - r, cx + r, cy + h / 2, cz + r]);
  };
  // Тор в плоскости XZ: R — радиус кольца, r — толщина.
  S.torus = (R, r, c) => {
    const [cx, cy, cz] = V3(c);
    return shape((x, y, z) => Math.hypot(Math.hypot(x - cx, z - cz) - R, y - cy) - r, [cx - R - r, cy - r, cz - R - r, cx + R + r, cy + r, cz + R + r]);
  };
  // Трубка (сосуд, нерв, проток) по точкам через плавную кривую; r — число или t(0..1) → радиус.
  S.tube = (points, r = 0.05, samples = 0) => {
    const P = points.map(V3), rad = typeof r === 'function' ? r : () => r;
    // Звеньев столько, чтобы излом на стыке был незаметен: короче радиуса.
    let len = 0, rs = 0;
    for (let i = 1; i < P.length; i++) len += Math.hypot(P[i][0] - P[i - 1][0], P[i][1] - P[i - 1][1], P[i][2] - P[i - 1][2]);
    for (let i = 0; i <= 8; i++) rs += Math.max(rad(i / 8), 1e-3) / 9;
    const n = samples || Math.min(600, Math.max(16, Math.ceil(len * 1.15 / (rs * 0.5))));
    const cr = (p0, p1, p2, p3, t) => { const t2 = t * t, t3 = t2 * t; return 0.5 * (2 * p1 + (-p0 + p2) * t + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t2 + (-p0 + 3 * p1 - 3 * p2 + p3) * t3); };
    const pts = [];
    for (let i = 0; i <= n; i++) {
      const u = i / n * (P.length - 1), s = Math.min(Math.floor(u), P.length - 2), t = u - s;
      const p0 = P[Math.max(s - 1, 0)], p1 = P[s], p2 = P[s + 1], p3 = P[Math.min(s + 2, P.length - 1)];
      pts.push([0, 1, 2].map(k => cr(p0[k], p1[k], p2[k], p3[k], t)));
    }
    const segs = [];
    for (let i = 0; i < n; i++) segs.push(S.capsule(pts[i], pts[i + 1], [rad(i / n), rad((i + 1) / n)]));
    return S.union(...segs);
  };
  // Слияние: S.union(a, b, …) — жёсткое; S.blend(k, a, b, …) — плавное, k — ширина перехода.
  const merge = (k, list) => {
    const b = list.reduce((m, s) => [Math.min(m[0], s.b[0]), Math.min(m[1], s.b[1]), Math.min(m[2], s.b[2]), Math.max(m[3], s.b[3]), Math.max(m[4], s.b[4]), Math.max(m[5], s.b[5])], [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity]);
    return shape((x, y, z) => {
      let d = Infinity;
      for (const s of list) {
        const bd = boxDist(s.b, x, y, z);
        if (bd > 0 && bd > d + k) continue;  // вне рамки и дальше найденного — на результат не влияет
        d = smin(d, s.f(x, y, z), k);
      }
      return d;
    }, grow(b, k * 0.25));
  };
  S.union = (...list) => merge(0, list.flat());
  S.blend = (k, ...list) => merge(k, list.flat());
  // Вычесть b из a (полость, вырез); k — скругление кромки.
  S.subtract = (a, b, k = 0) => shape((x, y, z) => smax(a.f(x, y, z), -b.f(x, y, z), k), a.b);
  S.intersect = (a, b, k = 0) => shape((x, y, z) => smax(a.f(x, y, z), b.f(x, y, z), k), [Math.max(a.b[0], b.b[0]), Math.max(a.b[1], b.b[1]), Math.max(a.b[2], b.b[2]), Math.min(a.b[3], b.b[3]), Math.min(a.b[4], b.b[4]), Math.min(a.b[5], b.b[5])]);
  // Разрез плоскостью: оставить то, что по эту сторону (dot(p, normal) <= offset) — срез органа.
  S.cut = (s, normal, offset = 0) => {
    const [nx, ny, nz] = V3(normal), l = Math.hypot(nx, ny, nz) || 1;
    return shape((x, y, z) => Math.max(s.f(x, y, z), (x * nx + y * ny + z * nz) / l - offset), s.b);
  };
  S.move = (s, offset) => { const [ox, oy, oz] = V3(offset); return shape((x, y, z) => s.f(x - ox, y - oy, z - oz), [s.b[0] + ox, s.b[1] + oy, s.b[2] + oz, s.b[3] + ox, s.b[4] + oy, s.b[5] + oz]); };
  // Повернуть на углы Эйлера [rx, ry, rz] (радианы, порядок XYZ) вокруг точки pivot.
  S.rotate = (s, angles, pivot) => {
    const [rx, ry, rz] = V3(angles), [px, py, pz] = V3(pivot);
    const [a, b, c, d, e, f] = [Math.cos(rx), Math.sin(rx), Math.cos(ry), Math.sin(ry), Math.cos(rz), Math.sin(rz)];
    // R = Rx·Ry·Rz (как Euler 'XYZ' в three.js); для точки берём обратное — транспонированную.
    const m = [c * e, -c * f, d, a * f + b * d * e, a * e - b * d * f, -b * c, b * f - a * d * e, b * e + a * d * f, a * c];
    const corners = [];
    for (const X of [s.b[0], s.b[3]]) for (const Y of [s.b[1], s.b[4]]) for (const Z of [s.b[2], s.b[5]]) {
      const x = X - px, y = Y - py, z = Z - pz;
      corners.push([m[0] * x + m[1] * y + m[2] * z + px, m[3] * x + m[4] * y + m[5] * z + py, m[6] * x + m[7] * y + m[8] * z + pz]);
    }
    const nb = [0, 1, 2].map(k => Math.min(...corners.map(q => q[k]))).concat([0, 1, 2].map(k => Math.max(...corners.map(q => q[k]))));
    return shape((x, y, z) => {
      x -= px; y -= py; z -= pz;
      return s.f(m[0] * x + m[3] * y + m[6] * z + px, m[1] * x + m[4] * y + m[7] * z + py, m[2] * x + m[5] * y + m[8] * z + pz);
    }, nb);
  };
  // Масштаб: число или [sx, sy, sz] (неравномерный — приближённо) относительно начала координат.
  S.scale = (s, k) => {
    const [sx, sy, sz] = typeof k === 'number' ? [k, k, k] : V3(k), m = Math.min(sx, sy, sz);
    const xs = [s.b[0] * sx, s.b[3] * sx], ys = [s.b[1] * sy, s.b[4] * sy], zs = [s.b[2] * sz, s.b[5] * sz];
    return shape((x, y, z) => s.f(x / sx, y / sy, z / sz) * m, [Math.min(...xs), Math.min(...ys), Math.min(...zs), Math.max(...xs), Math.max(...ys), Math.max(...zs)]);
  };
  // Зеркальная симметрия по оси 'x' | 'y' | 'z': достаточно вылепить одну половину (с положительной стороны).
  S.mirror = (s, axis = 'x') => {
    const i = 'xyz'.indexOf(axis), b = s.b.slice(), m = Math.max(Math.abs(b[i]), Math.abs(b[i + 3]));
    b[i] = -m; b[i + 3] = m;
    return shape((x, y, z) => i === 0 ? s.f(Math.abs(x), y, z) : i === 1 ? s.f(x, Math.abs(y), z) : s.f(x, y, Math.abs(z)), b);
  };
  // Оболочка толщиной t (полый орган, стенка, мембрана).
  S.shell = (s, t) => shape((x, y, z) => Math.abs(s.f(x, y, z)) - t / 2, grow(s.b, t / 2));
  // Раздуть (r > 0) или сжать поверхность.
  S.inflate = (s, r) => shape((x, y, z) => s.f(x, y, z) - r, grow(s.b, Math.max(r, 0)));
  // Сместить поверхность: fn(x, y, z) → смещение наружу; amp — наибольший модуль смещения.
  S.displace = (s, fn, amp = 0.1) => shape((x, y, z) => s.f(x, y, z) - fn(x, y, z), grow(s.b, amp));
  // Естественная неровность: шум амплитуды amp и частоты freq.
  S.noise = (s, amp = 0.02, freq = 4, octaves = 3, seed = 0) => S.displace(s, (x, y, z) => amp * fbm(x * freq + seed, y * freq, z * freq, octaves), amp);
  return S;
}

// Сетка из фигуры: Surface Nets по сетке res точек на длинную сторону, вершины доводятся до
// поверхности, нормали — по градиенту. color(x, y, z, nx, ny, nz) → цвет вершины (hex, '#…', [r, g, b] 0..1).
function sculpt(THREE, s, o = {}) {
  if (!s || !s.isShape) throw new Error('ctx.sculpt ждёт фигуру из ctx.sdf');
  const res = Math.min(Math.max(o.res ?? 128, 24), 220);
  const b = o.bounds ? o.bounds.flat() : s.b;
  if (!b.every(Number.isFinite)) throw new Error('у фигуры бесконечная рамка — задайте bounds: [[x0,y0,z0],[x1,y1,z1]]');
  const span = Math.max(b[3] - b[0], b[4] - b[1], b[5] - b[2]), h = span / res, pad = 2 * h;
  const x0 = b[0] - pad, y0 = b[1] - pad, z0 = b[2] - pad;
  const nx = Math.ceil((b[3] - b[0] + 2 * pad) / h) + 1, ny = Math.ceil((b[4] - b[1] + 2 * pad) / h) + 1, nz = Math.ceil((b[5] - b[2] + 2 * pad) / h) + 1;
  if (nx * ny * nz > 12e6) throw new Error('слишком подробная лепка — уменьшите res');
  const f = s.f, F = new Float32Array(nx * ny * nz), at = (i, j, k) => (k * ny + j) * nx + i;
  for (let k = 0; k < nz; k++) for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) F[at(i, j, k)] = f(x0 + i * h, y0 + j * h, z0 + k * h);

  const cx = nx - 1, cy = ny - 1, cz = nz - 1, cell = new Int32Array(cx * cy * cz).fill(-1), ci = (i, j, k) => (k * cy + j) * cx + i;
  const pos = [];
  const E = [[0, 1], [2, 3], [4, 5], [6, 7], [0, 2], [1, 3], [4, 6], [5, 7], [0, 4], [1, 5], [2, 6], [3, 7]];
  const C = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0], [0, 0, 1], [1, 0, 1], [0, 1, 1], [1, 1, 1]];
  const v = new Float32Array(8);
  for (let k = 0; k < cz; k++) for (let j = 0; j < cy; j++) for (let i = 0; i < cx; i++) {
    let neg = 0;
    for (let q = 0; q < 8; q++) { v[q] = F[at(i + C[q][0], j + C[q][1], k + C[q][2])]; if (v[q] < 0) neg++; }
    if (neg === 0 || neg === 8) continue;
    let sx = 0, sy = 0, sz = 0, n = 0;
    for (const [a, c] of E) {
      if ((v[a] < 0) === (v[c] < 0)) continue;
      const t = v[a] / (v[a] - v[c]);
      sx += C[a][0] + (C[c][0] - C[a][0]) * t; sy += C[a][1] + (C[c][1] - C[a][1]) * t; sz += C[a][2] + (C[c][2] - C[a][2]) * t; n++;
    }
    cell[ci(i, j, k)] = pos.length / 3;
    pos.push(x0 + (i + sx / n) * h, y0 + (j + sy / n) * h, z0 + (k + sz / n) * h);
  }
  // Грань на каждое ребро сетки, где знак меняется: четыре клетки вокруг ребра.
  const idx = [];
  const quad = (a, b2, c, d, flip) => {
    if (a < 0 || b2 < 0 || c < 0 || d < 0) return;
    if (flip) idx.push(a, b2, c, a, c, d); else idx.push(a, d, c, a, c, b2);
  };
  for (let k = 1; k < cz; k++) for (let j = 1; j < cy; j++) for (let i = 0; i < cx; i++) {
    const a = F[at(i, j, k)], c = F[at(i + 1, j, k)]; if ((a < 0) === (c < 0)) continue;
    quad(cell[ci(i, j - 1, k - 1)], cell[ci(i, j, k - 1)], cell[ci(i, j, k)], cell[ci(i, j - 1, k)], a < 0);
  }
  for (let k = 1; k < cz; k++) for (let j = 0; j < cy; j++) for (let i = 1; i < cx; i++) {
    const a = F[at(i, j, k)], c = F[at(i, j + 1, k)]; if ((a < 0) === (c < 0)) continue;
    quad(cell[ci(i - 1, j, k - 1)], cell[ci(i - 1, j, k)], cell[ci(i, j, k)], cell[ci(i, j, k - 1)], a < 0);
  }
  for (let k = 0; k < cz; k++) for (let j = 1; j < cy; j++) for (let i = 1; i < cx; i++) {
    const a = F[at(i, j, k)], c = F[at(i, j, k + 1)]; if ((a < 0) === (c < 0)) continue;
    quad(cell[ci(i - 1, j - 1, k)], cell[ci(i, j - 1, k)], cell[ci(i, j, k)], cell[ci(i - 1, j, k)], a < 0);
  }
  // Довести вершины до поверхности и взять нормали из градиента.
  const P = new Float32Array(pos), N = new Float32Array(P.length), e = h * 0.25;
  for (let q = 0; q < P.length; q += 3) {
    let x = P[q], y = P[q + 1], z = P[q + 2], gx = 0, gy = 0, gz = 0;
    for (let it = 0; it < 3; it++) {
      const d = f(x, y, z);
      gx = f(x + e, y, z) - f(x - e, y, z); gy = f(x, y + e, z) - f(x, y - e, z); gz = f(x, y, z + e) - f(x, y, z - e);
      const g2 = (gx * gx + gy * gy + gz * gz) / (4 * e * e);
      if (it === 2 || g2 < 1e-8) break;
      const st = d / g2 / (2 * e), mx = h * 0.6;
      const dx = Math.max(-mx, Math.min(mx, st * gx)), dy = Math.max(-mx, Math.min(mx, st * gy)), dz = Math.max(-mx, Math.min(mx, st * gz));
      if (Math.hypot(P[q] - (x - dx), P[q + 1] - (y - dy), P[q + 2] - (z - dz)) > h) break;  // не уводить из клетки
      x -= dx; y -= dy; z -= dz;
    }
    P[q] = x; P[q + 1] = y; P[q + 2] = z;
    const l = Math.hypot(gx, gy, gz) || 1;
    N[q] = gx / l; N[q + 1] = gy / l; N[q + 2] = gz / l;
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(P, 3));
  geo.setAttribute('normal', new THREE.BufferAttribute(N, 3));
  geo.setIndex(P.length / 3 > 65535 ? new THREE.Uint32BufferAttribute(idx, 1) : new THREE.Uint16BufferAttribute(idx, 1));
  if (o.color) {
    const col = new Float32Array(P.length), c = new THREE.Color();
    for (let q = 0; q < P.length; q += 3) {
      const r = o.color(P[q], P[q + 1], P[q + 2], N[q], N[q + 1], N[q + 2]);
      if (Array.isArray(r)) c.setRGB(r[0], r[1], r[2], THREE.SRGBColorSpace); else c.set(r);
      col[q] = c.r; col[q + 1] = c.g; col[q + 2] = c.b;
    }
    geo.setAttribute('color', new THREE.BufferAttribute(col, 3));
  }
  geo.computeBoundingSphere();
  return geo;
}
