"""Распил для 3D-печати: модель → сплошное тело → части под стол принтера, штифты, STL.

.venv/bin/python cut.py MODEL.glb OUTDIR '{"size": 150, "bed": [256, 256, 256], "goal": "support"}'

size — наибольший размер готовой модели, мм; bed — стол принтера Ш×Г×В, мм;
goal — "support" (резать и ради печати почти без поддержек) или "fit" (только чтобы влезло).
Пишет в OUTDIR: print.json (status/step, потом части), parts.glb (собранный вид, Y вверх, мм),
plate.glb (раскладка на столе), part-N.stl и pins.stl (уже лёжа как печатать), raspil.zip.
"""
import json
import sys
import time
import zipfile
from pathlib import Path

import manifold3d as mf
import numpy as np
import trimesh
from scipy import ndimage
from skimage import measure

OVERHANG = np.cos(np.radians(45))  # круче 45° от вертикали — нужна поддержка
MAX_VOXELS = 60e6
MIN_PITCH = 0.25  # мм
WALL = 1.6  # мм стенки вокруг отверстия под штифт (у тонких штифтов до 0.8 — две линии сопла)
FIT = 0.1  # мм зазор отверстия по диаметру: штифт входит туго и держит без клея
FLAT = 0.38  # штифт печатается лёжа: лыски сверху и снизу на ±FLAT·d от оси
MOUTH = 0.4  # мм фаска на входе отверстия — срез лежит на столе, «слоновья нога» сужает вход
GAP = 0.3  # мм запаса на дне каждого отверстия, чтобы стык сходился вплотную
PIN_D = (8, 6, 5, 4, 3, 2.5, 2)
MAX_PARTS = 16
SMOOTH = 0.007  # «сгладить поверхность»: размытие на 0.7 % размера модели (у 150 мм — 1 мм), рябь сетки уходит
PIN_RGBA, BED_RGBA = [110, 105, 98, 255], [180, 175, 165, 255]  # уже линейные
COLORS = ["#d1495b", "#2e86ab", "#3c9d5d", "#e9a23b", "#7b4fa6", "#00a6a6", "#c75d2c", "#5c6bc0",
          "#8a9a2b", "#b5446e", "#3f7cac", "#a0522d", "#2a9d8f", "#9c6644", "#6d597a", "#e76f51"]

out: Path = Path(".")
state: dict = {}


def put(**kw):
    state.update(kw, updated=int(time.time()))
    tmp = out / "print.json.tmp"
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1))
    tmp.replace(out / "print.json")


# --- модель → сплошное тело ------------------------------------------------------------------

def load_triangles(glb: Path) -> list[np.ndarray]:
    """Все треугольники сцены в мировых координатах, по мешу. Почти прозрачные оболочки — мимо."""
    sc = trimesh.load(glb, force="scene")
    solid, ghost = [], []
    for node in sc.graph.nodes_geometry:
        T, name = sc.graph[node]
        g = sc.geometry[name]
        if not isinstance(g, trimesh.Trimesh) or not len(g.faces):
            continue
        tri = trimesh.transform_points(g.vertices, T)[g.faces]
        mat = getattr(g.visual, "material", None)
        rgba = getattr(mat, "baseColorFactor", None)
        alpha = rgba[3] / 255 if rgba is not None and getattr(mat, "alphaMode", None) == "BLEND" else 1
        (solid if alpha >= 0.35 else ghost).append(tri)
    return solid or ghost


def solidify(tris: list[np.ndarray], size: float, smooth: bool = False):
    """Вокселями: поверхность → закрасить внутренность → гладкая замкнутая оболочка.

    Так сходятся куски с дырами, вложенные и пересекающиеся меши: на выходе одно целое тело.
    Тонкие листы становятся стенкой не тоньше ~1 мм."""
    allv = np.concatenate([t.reshape(-1, 3) for t in tris])
    lo, hi = allv.min(0), allv.max(0)
    k = size / float((hi - lo).max())
    tris = [(t - lo) * k for t in tris]
    ext = (hi - lo) * k
    pitch = max(MIN_PITCH, (float(np.prod(ext + 2)) / MAX_VOXELS) ** (1 / 3))
    pad = 3 + int(np.ceil(1.0 / pitch))
    dims = np.ceil(ext / pitch).astype(int) + 2 * pad + 1
    grid = np.zeros(dims, bool)
    for t in tris:
        rasterize(grid, t, pitch, pad)
    wall = max(1, int(round(0.5 / pitch)))  # тонкие листы и щели — в стенку от 1 мм
    grid = ndimage.binary_dilation(grid, iterations=wall)
    grid = ndimage.binary_fill_holes(grid)
    field = ndimage.gaussian_filter(grid.astype(np.float32), 0.8)
    if smooth:
        field = smoothed(grid, field, SMOOTH * size / pitch)
    v, f, _, _ = measure.marching_cubes(field, 0.5, allow_degenerate=False)
    v = (v - pad) * pitch
    tm = trimesh.Trimesh(v, f[:, ::-1], process=True)
    tm.remove_unreferenced_vertices()
    trimesh.smoothing.filter_taubin(tm, iterations=8)  # без «горизонталей» от вокселей, объём держит
    m = to_manifold(tm)
    m = m.simplify(pitch * 0.15)
    # центр по X/Z, низ модели на нуле по Y — как стоит в кабинете
    b = np.array(m.bounding_box())
    shift = np.array([-(b[0] + b[3]) / 2, -b[1], -(b[2] + b[5]) / 2])
    m = m.translate(shift.tolist())
    return m, pitch, lambda pt: (np.asarray(pt, float) - lo) * k + shift  # точка модели → мм тела


def smoothed(grid: np.ndarray, field: np.ndarray, s: float) -> np.ndarray:
    """Размыть поверхность на s вокселей: волны и ступеньки сгенерированной сетки уходят, форма остаётся.

    Лист тоньше ~1.4·s от такого размытия исчез бы, поэтому по толщине: где тело тонкое (полутолщина < s) —
    прежняя поверхность, от 2·s — размытая целиком, между ними плавно."""
    soft = ndimage.gaussian_filter(grid.astype(np.float32), s)
    depth = ndimage.distance_transform_edt(grid).astype(np.float32)
    depth = ndimage.maximum_filter(depth, size=int(4 * s) | 1)  # у поверхности — полутолщина тела рядом
    w = np.clip(depth / s - 1, 0, 1)
    return field + w * (soft - field)


def rasterize(grid: np.ndarray, tri: np.ndarray, pitch: float, pad: int):
    """Отметить воксели поверхности: точки по треугольнику барицентрической сеткой с шагом ≤ полвокселя."""
    edge = np.linalg.norm(tri - np.roll(tri, 1, axis=1), axis=2).max(1)
    steps = np.maximum(1, np.ceil(edge / (pitch * 0.5)).astype(int))
    for k in np.unique(steps):
        T = tri[steps == k]
        i, j = np.meshgrid(np.arange(k + 1), np.arange(k + 1), indexing="ij")
        keep = i + j <= k
        a, b = (i[keep] / k)[None, :, None], (j[keep] / k)[None, :, None]
        chunk = max(1, int(2e7 // (a.size * 3)))
        for s in range(0, len(T), chunk):
            t = T[s:s + chunk]
            pts = t[:, None, 0] * (1 - a - b) + t[:, None, 1] * a + t[:, None, 2] * b
            idx = np.round(pts.reshape(-1, 3) / pitch).astype(int) + pad
            grid[idx[:, 0], idx[:, 1], idx[:, 2]] = True


def to_manifold(tm: trimesh.Trimesh) -> mf.Manifold:
    mesh = mf.Mesh(vert_properties=np.ascontiguousarray(tm.vertices, np.float32),
                   tri_verts=np.ascontiguousarray(tm.faces, np.uint32))
    mesh.merge()
    m = mf.Manifold(mesh)
    if m.status() != mf.Error.NoError:
        raise RuntimeError(f"тело не замкнулось: {m.status()}")
    if m.volume() < 0:
        raise RuntimeError("тело вывернуто")
    return m


def arrays(m: mf.Manifold) -> tuple[np.ndarray, np.ndarray]:
    mesh = m.to_mesh()
    return np.asarray(mesh.vert_properties)[:, :3].astype(np.float64), np.asarray(mesh.tri_verts)


# --- как печатать часть ---------------------------------------------------------------------

DIRS = np.array([[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]], float)


def rot_up(up: np.ndarray) -> np.ndarray:
    """Поворот модели (Y вверх) в стол принтера (Z вверх): направление up модели → +Z стола."""
    up = np.asarray(up, float)
    if np.abs(up).max() < 0.9999:  # косой срез шарнира: кратчайший поворот up → Z
        z = np.array([0, 0, 1.0])
        v, c = np.cross(up, z), float(up @ z)
        if np.linalg.norm(v) < 1e-9:
            return np.eye(3) if c > 0 else np.diag([1.0, -1, -1])
        K = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
        return np.eye(3) + K + K @ K / (1 + c)
    a = int(np.argmax(np.abs(up)))
    s = np.sign(up[a])
    if a == 1:   # Y → Z
        R = np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]], float) if s > 0 else np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]], float)
    elif a == 0:  # X → Z
        R = np.array([[0, 0, -1], [0, 1, 0], [1, 0, 0]], float) if s > 0 else np.array([[0, 0, 1], [0, 1, 0], [-1, 0, 0]], float)
    else:        # Z → Z
        R = np.eye(3) if s > 0 else np.array([[1, 0, 0], [0, -1, 0], [0, 0, -1]], float)
    return R


class Part:
    def __init__(self, m: mf.Manifold, ups: list | None = None):
        self.m = m
        self.ups = ups or []  # ещё положения кроме шести осей: срез шарнира вниз
        v, f = arrays(m)
        self.v = v
        tri = v[f]
        n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        area2 = np.linalg.norm(n, axis=1)
        self.area = area2 / 2
        self.n = n / np.maximum(area2, 1e-12)[:, None]
        self.c = tri.mean(1)
        self.lo, self.hi = v.min(0), v.max(0)
        self.vol = m.volume()
        self.surf = float(self.area.sum())
        self.best = None

    def plan(self, bed: np.ndarray) -> dict:
        """Лучшее положение на столе из шести: влезает ли, сколько поддержек, как стоит."""
        if self.best:
            return self.best
        ext = self.hi - self.lo
        opts = []
        for up in [*DIRS, *self.ups]:
            down = -up
            if np.abs(up).max() > 0.9999:
                h = self.c @ up - (self.lo @ np.maximum(up, 0) + self.hi @ np.minimum(up, 0))  # высота над столом
                a = int(np.argmax(np.abs(up)))
                height = ext[a]
                foot = np.delete(ext, a)
            else:
                vv = self.v @ rot_up(up).T
                h = self.c @ up - vv[:, 2].min()
                e3 = vv.max(0) - vv.min(0)
                height, foot = e3[2], e3[:2]
            facing = self.n @ down
            on_bed = h < 0.3
            hang = (facing > OVERHANG) & ~on_bed
            support = float((self.area[hang] * facing[hang] * h[hang]).sum())
            contact = float(self.area[on_bed & (facing > 0.95)].sum())
            # насколько вылезает за стол (0 — влезает): по высоте и по лучшему из двух поворотов основания
            over = max(0, height / bed[2] - 1) + min(max(0, foot[0] / bed[0] - 1) + max(0, foot[1] / bed[1] - 1),
                                                     max(0, foot[1] / bed[0] - 1) + max(0, foot[0] / bed[1] - 1))
            fits = over == 0
            tall = height / max(np.sqrt(contact), 1)
            opts.append({"up": up, "fits": bool(fits), "over": over, "support": support, "contact": contact,
                         "score": support + (0 if fits else 1e12 * (1 + over)) + (self.vol * 0.02 if contact < 25 and tall > 4 else 0)})
        self.best = min(opts, key=lambda o: o["score"])
        return self.best


def cost(parts: list[Part], bed: np.ndarray, total: float, per_part: float) -> float:
    c = 0.0
    for p in parts:
        b = p.plan(bed)
        c += (0 if b["fits"] else 50 + 200 * b["over"]) + 10 * b["support"] / total
    return c + per_part * len(parts)


def split(p: Part, axis: int, at: float) -> tuple[Part, Part] | None:
    n = [0.0, 0.0, 0.0]
    n[axis] = 1.0
    a, b = p.m.split_by_plane(n, at)
    if a.is_empty() or b.is_empty():
        return None
    if min(a.volume(), b.volume()) < 0.03 * p.vol:
        return None
    return Part(a, p.ups), Part(b, p.ups)


def components(m: mf.Manifold, total: float) -> list[Part]:
    parts = [x for x in m.decompose() if x.volume() > total * 0.002]
    return [Part(x) for x in sorted(parts, key=lambda x: -x.volume())]


def search(parts: list[Part], total: float, bed: np.ndarray, goal: str,
           keep: list[tuple[np.ndarray, float]] = ()) -> tuple[list[Part], list[dict]]:
    """Жадно режем плоскостями по осям, пока цена (не влезает, поддержки, число частей) падает.

    keep — шары (центр, радиус) вокруг шарниров: через них не режем."""
    per_part = 5 if goal == "fit" else 0.5  # поддержки дают до ~10, «не влезает» — от 100
    cuts: list[dict] = []
    while len(parts) < MAX_PARTS:
        best = None
        for i, p in enumerate(parts):
            base = cost([p], bed, total, 0)
            if goal == "fit" and p.plan(bed)["fits"]:
                continue
            for axis in range(3):
                ext = p.hi[axis] - p.lo[axis]
                if ext < 6:
                    continue
                for t in np.linspace(0.12, 0.88, 20):
                    at = float(p.lo[axis] + ext * t)
                    if any(abs(c[axis] - at) < r and np.all(p.lo - r < c) and np.all(c < p.hi + r) for c, r in keep):
                        continue
                    kids = split(p, axis, at)
                    if not kids:
                        continue
                    gain = base - cost(list(kids), bed, total, 0) - per_part
                    # не влезающее режем почти пополам: меньше шансов на третий распил
                    gain -= 0.05 * abs(t - 0.5)
                    if not best or gain > best[0]:
                        best = (gain, i, axis, at, kids)
        if not best or best[0] <= 1e-6:
            break
        gain, i, axis, at, kids = best
        cuts.append({"axis": axis, "at": at})
        parts[i:i + 1] = list(kids)
    parts.sort(key=lambda p: (-(p.lo[1] + p.hi[1]), p.lo[0] + p.hi[0]))  # сверху вниз, слева направо
    return parts, cuts


# --- штифты -------------------------------------------------------------------------------------

AXIS_TO_Z = [np.array([[0, 0, -1, 0], [0, 1, 0, 0], [1, 0, 0, 0]], float),   # X → Z
             np.array([[1, 0, 0, 0], [0, 0, -1, 0], [0, 1, 0, 0]], float),   # Y → Z
             np.array([[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]], float)]    # Z → Z


def section(m: mf.Manifold, axis: int, at: float) -> mf.CrossSection:
    return m.transform(AXIS_TO_Z[axis]).slice(at)


def pole(cs: mf.CrossSection) -> tuple[np.ndarray, float] | None:
    """Самая «глубокая» точка области (полюс недоступности) и как глубоко она сидит."""
    if cs.is_empty():
        return None
    d, step = 0.0, 0.4
    last = cs
    while True:
        nxt = cs.offset(-(d + step), mf.JoinType.Round)
        if nxt.is_empty() or nxt.area() < 1e-3:
            break
        last, d = nxt, d + step
    pts = np.concatenate([np.asarray(p) for p in last.to_polygons()])
    return pts.mean(0), d


def inside(cs: mf.CrossSection, pt: np.ndarray) -> bool:
    """Точка внутри области: тонкий квадратик вокруг неё целиком в пересечении."""
    sq = mf.CrossSection.square([0.2, 0.2], True).translate(tuple(pt))
    return abs(mf.CrossSection.batch_boolean([cs, sq], mf.OpType.Intersect).area() - 0.04) < 1e-3


def pins_for(a: Part, b: Part, cut: dict) -> list[dict]:
    """Штифты на стыке двух частей: только там, где отверстие с обеих сторон не выйдет наружу.

    Один штифт — ось, на которой части проворачиваются: два потоньше (не тоньше половины) лучше одного толстого."""
    axis, at = cut["axis"], cut["at"]
    single: list[dict] = []
    # длина штифта: 2.5·d, а в тонком стыке короче — до 1.7·d (в каждую часть ≥ 0.85·d)
    sizes = [(d, round(float(L), 1)) for d in PIN_D for L in sorted({np.clip(d * 2.5, 5, 20), max(3.4, d * 2), max(3.4, d * 1.7)}, reverse=True)]
    for d, length in sizes:
        depth = length / 2 + GAP
        r = (d + FIT) / 2 + min(WALL, max(0.8, 0.4 * d))
        # контакт: что есть у a по одну сторону и у b по другую, на всю глубину отверстий
        sa = [section(a.m, axis, z) for z in (at - 0.05, at - depth, at + 0.05, at + depth)]
        sb = [section(b.m, axis, z) for z in (at - 0.05, at - depth, at + 0.05, at + depth)]
        side_a = sa[0] if not sa[0].is_empty() else sa[2]
        a_deep = sa[1] if not sa[0].is_empty() else sa[3]
        side_b = sb[2] if not sb[2].is_empty() else sb[0]
        b_deep = sb[3] if not sb[2].is_empty() else sb[1]
        region = mf.CrossSection.batch_boolean([side_a, a_deep, side_b, b_deep], mf.OpType.Intersect)
        safe = region.offset(-r, mf.JoinType.Round)
        if safe.is_empty() or safe.area() < 0.05:
            continue
        pts = []
        comps = sorted(safe.decompose(), key=lambda c: -c.area())
        if len(comps) >= 2:
            pts = [pole(c)[0] for c in comps[:2]]
        else:
            poly = np.concatenate([np.asarray(p) for p in safe.to_polygons()])
            span = poly.max(0) - poly.min(0)
            if span.max() > 3 * d + 2 * r:
                # два штифта вдоль длинной стороны — чтобы части не проворачивались
                ax = int(np.argmax(span))
                mid = float((poly[:, ax].min() + poly[:, ax].max()) / 2)
                big = 1e4
                halves = []
                for lo_, hi_ in ((-big, mid - d), (mid + d, big)):
                    size = [big * 2, big * 2]
                    size[ax] = hi_ - lo_
                    off = [-big, -big]
                    off[ax] = lo_
                    box = mf.CrossSection.square(size).translate(off)
                    halves.append(mf.CrossSection.batch_boolean([safe, box], mf.OpType.Intersect))
                if all(not h.is_empty() for h in halves):
                    pts = [pole(h)[0] for h in halves]
            if not pts:
                pts = [pole(safe)[0]]
        out_ = []
        for p in pts:
            # обратно из «оси в Z» в модель: решаем M @ x = (p.x, p.y, at)
            M = AXIS_TO_Z[axis][:, :3]
            q = np.linalg.solve(M, np.array([p[0], p[1], at]))
            out_.append({"at": q.tolist(), "axis": axis, "d": d, "len": length, "depth": depth})
        if len(out_) >= 2:
            return out_
        if not single:
            single = out_
        elif d < single[0]["d"] / 2:
            break
    return single


def orient(c: mf.Manifold, axis: int, center) -> mf.Manifold:
    """Тело вдоль Z с центром в нуле → вдоль оси axis с центром в center."""
    if axis == 0:
        c = c.rotate([0, 90, 0])
    elif axis == 1:
        c = c.rotate([-90, 0, 0])
    return c.translate(list(center))


def revolve(profile: list[tuple[float, float]]) -> mf.Manifold:
    """Тело вращения вокруг Z по профилю (радиус, z) — одним куском, без стыков между цилиндрами."""
    return mf.Manifold.revolve(mf.CrossSection([profile]), 32)


def pin_body(d: float, length: float) -> mf.Manifold:
    """Штифт вдоль Z, центр в нуле: фаски на концах (заходит в отверстие) и лыски по Y (печать лёжа без поддержек)."""
    r, ch, h = d / 2, min(0.5, d * 0.15), length / 2
    c = revolve([(0, -h), (r - ch, -h), (r, ch - h), (r, h - ch), (r - ch, h), (0, h)])
    return c ^ mf.Manifold.cube([d + 2, 2 * FLAT * d, length + 2], True)


def hole_body(d: float, depth: float) -> mf.Manifold:
    """Отверстие вдоль Z на depth в обе стороны от стыка, с фаской MOUTH на входе с каждой стороны."""
    r = d / 2
    return revolve([(0, -depth), (r, -depth), (r, -MOUTH), (r + MOUTH, 0), (r, MOUTH), (r, depth), (0, depth)])


def touching(a: Part, b: Part, cut: dict) -> bool:
    ax, at = cut["axis"], cut["at"]
    if not (abs(a.hi[ax] - at) < 0.05 and abs(b.lo[ax] - at) < 0.05 or abs(b.hi[ax] - at) < 0.05 and abs(a.lo[ax] - at) < 0.05):
        return False
    o = [i for i in range(3) if i != ax]
    return all(a.lo[i] < b.hi[i] and b.lo[i] < a.hi[i] for i in o)


def add_pins(parts: list[Part], cuts: list[dict]) -> tuple[list[mf.Manifold], list[dict]]:
    holes: list[list[mf.Manifold]] = [[] for _ in parts]
    pins: list[dict] = []
    for cut in cuts:
        for i, a in enumerate(parts):
            for j in range(i + 1, len(parts)):
                b = parts[j]
                if not touching(a, b, cut):
                    continue
                for pin in pins_for(a, b, cut):
                    hole = orient(hole_body(pin["d"] + FIT, pin["depth"]), pin["axis"], pin["at"])
                    holes[i].append(hole)
                    holes[j].append(hole)
                    pins.append(pin | {"parts": [i + 1, j + 1]})
    res = []
    for p, hs in zip(parts, holes):
        res.append(mf.Manifold.batch_boolean([p.m, *hs], mf.OpType.Subtract) if hs else p.m)
    return res, pins


# --- подвижные соединения ------------------------------------------------------------------------
#
# Шарнир ставят точкой на модели. Срез — самое узкое сечение через неё поперёк поверхности (шея, рука,
# хвост); режется только это сечение, остальная модель целая. Большая часть — A, меньшая — B, ось n от A к B.
# «Поворот»: B крутится вокруг n на штифте-защёлке (лысками туго в A, расщеплённым концом с усиками в B).
# «Сгиб»: B гнётся в сторону точки до 90° на оси поперёк; пластина туго в пазу A, ось сквозь B и пластину,
# на внутренней стороне сгиба обе части скошены на BEND — скос 45° печатается срезом вниз без поддержек.

JCLR = 0.2  # мм радиальный зазор там, где крутится
JGAP = 0.3  # мм щель между частями на стыке шарнира
JWALL = 1.2  # мм стенки вокруг гнёзд шарнира
BEND = 45.0  # градусов скоса у сгиба на каждой части: гнётся до 2·BEND
JOINT_RGBA = [70, 72, 78, 255]
KINDS = {"swivel": "Поворот", "bend": "Сгиб"}


class JointError(Exception):
    pass


def basis(n) -> np.ndarray:
    """Правая тройка столбцами (u, v, n), n — третья ось."""
    n = np.asarray(n, float) / np.linalg.norm(n)
    a = np.array([1.0, 0, 0]) if abs(n[0]) < 0.9 else np.array([0, 1.0, 0])
    u = np.cross(a, n)
    u /= np.linalg.norm(u)
    return np.stack([u, np.cross(n, u), n], 1)


def mats(R: np.ndarray, o) -> tuple[np.ndarray, np.ndarray]:
    """Система шарнира (столбцы R, начало o): в модель и из модели, 3×4 для manifold."""
    o = np.asarray(o, float)
    return np.hstack([R, o[:, None]]), np.hstack([R.T, (-R.T @ o)[:, None]])


def has(m: mf.Manifold, x, s: float = 0.6) -> float:
    """Сколько тела m в кубике со стороной s вокруг точки x."""
    return (m ^ mf.Manifold.cube([s, s, s], True).translate([float(c) for c in x])).volume()


def dist0(cs: mf.CrossSection) -> float:
    """Расстояние от начала координат до области (0 — внутри)."""
    if inside(cs, np.zeros(2)):
        return 0.0
    best = np.inf
    for poly in cs.to_polygons():
        P = np.asarray(poly, float)
        d = np.roll(P, -1, 0) - P
        t = np.clip(-(P * d).sum(1) / np.maximum((d * d).sum(1), 1e-12), 0, 1)
        best = min(best, float(np.linalg.norm(P + t[:, None] * d, axis=1).min()))
    return best


def near0(cs: mf.CrossSection) -> tuple[float, mf.CrossSection | None]:
    """Кусок сечения, ближайший к началу координат, и расстояние до него."""
    if cs.is_empty():
        return np.inf, None
    return min(((dist0(c), c) for c in cs.decompose()), key=lambda x: x[0])


def section_at(m: mf.Manifold, R: np.ndarray, o, z: float = 0.0) -> mf.CrossSection:
    return m.transform(mats(R, o)[1]).slice(z)


def holds(cs: mf.CrossSection, shape: mf.CrossSection) -> bool:
    """Фигура целиком внутри сечения (с допуском 3% площади)."""
    return not cs.is_empty() and (shape - cs).area() <= 0.03 * shape.area()


def rect(x0: float, x1: float, y0: float, y1: float) -> mf.CrossSection:
    return mf.CrossSection.square([x1 - x0, y1 - y0]).translate([x0, y0])


def hemisphere(k: int) -> np.ndarray:
    """k направлений, равномерно по полусфере (плоскость с n и −n — одна)."""
    i = np.arange(k) + 0.5
    z = 1 - i / k
    a = np.pi * (1 + 5 ** 0.5) * i
    r = np.sqrt(1 - z * z)
    return np.stack([r * np.cos(a), r * np.sin(a), z], 1)


def necks(m: mf.Manifold, p: np.ndarray, want: int = 8) -> list[tuple[float, np.ndarray, np.ndarray]]:
    """Сечения части m у точки p, узкие первыми: (площадь, R, точка плоскости).

    Перебираю направления, а плоскость с каждым сдвигаю вдоль n до ±0.6 радиуса сечения — к самому узкому
    месту рядом с точкой: ткнули в голову у шеи — срез ляжет по шее, а не наискось через точку.
    Берутся только «шеи» — сечение, сдвинутое дальше в обе стороны, не меньше этого: так срез идёт
    поперёк шеи, руки, хвоста, а не срезает горбик (там сечение к краю сходит на нет)."""
    out = []
    for n in hemisphere(160):
        R = basis(n)
        loc = m.transform(mats(R, p)[1])
        d, c = near0(loc.slice(0))
        if c is None or d > 2.0:
            continue
        r0 = np.sqrt(c.area() / np.pi)
        best = (c.area(), 0.0)
        for z in np.linspace(-0.6 * r0, 0.6 * r0, 7):
            d, c = near0(loc.slice(float(z)))
            if c is not None and d <= 2.0 + abs(z) and c.area() < best[0]:
                best = (c.area(), float(z))
        out.append((best[0], R, p + best[1] * R[:, 2]))
    out.sort(key=lambda x: x[0])
    res = []
    for area, R, q in out:
        _, c = near0(section_at(m, R, q))
        c2, _ = pole(c)
        o = q + R @ np.array([c2[0], c2[1], 0.0])
        dz = max(1.5, 0.35 * np.sqrt(area / np.pi))
        if all((lambda w: w[1] is not None and w[0] < 0.5 and w[1].area() >= 0.85 * area)(near0(section_at(m, R, o, z)))
               for z in (-dz, dz)):
            res.append((area, R, q))
            if len(res) >= want:
                break
    return res


def prism(cs: mf.CrossSection, R: np.ndarray, o, z0: float, z1: float) -> mf.Manifold:
    """Область сечения, вытянутая вдоль оси шарнира от z0 до z1, — в координатах модели."""
    return mf.Manifold.extrude(cs, z1 - z0).translate([0, 0, z0]).transform(mats(R, o)[0])


def apart(m: mf.Manifold, gap: mf.Manifold, total: float) -> list[mf.Manifold] | None:
    """Вынуть щель; ровно две заметные части (крошки — мимо) или None."""
    pieces = sorted((x for x in (m - gap).decompose() if x.volume() > total * 0.002), key=lambda x: -x.volume())
    return pieces if len(pieces) == 2 else None


def joint_cut(parts: list[Part], j: dict, total: float, num: int) -> dict:
    """Разрезать часть под шарнир j ({kind, p, t} в мм тела) и нарисовать железо. parts меняется на месте."""
    kind, p = j["kind"], np.asarray(j["p"], float)
    got = [has(x.m, p, 3.0) for x in parts]
    i = int(np.argmax(got))
    if got[i] <= 0:
        raise JointError("точка мимо модели")
    m = parts[i].m
    err = None
    for _, R, q in necks(m, p):
        _, cs = near0(section_at(m, R, q))
        rmax = float(np.sqrt(cs.area() / np.pi))
        pieces = apart(m, prism(cs.offset(1.5 + 0.15 * rmax, mf.JoinType.Round), R, q, -JGAP / 2, JGAP / 2), total)
        if not pieces or min(x.volume() for x in pieces) < max(50.0, total * 0.005):
            continue
        A, B = pieces
        c2, _ = pole(cs)
        o = q + R @ np.array([c2[0], c2[1], 0.0])  # середина сечения
        if has(A, o + 1.5 * R[:, 2], 1.0) > has(A, o - 1.5 * R[:, 2], 1.0):
            R = R @ np.diag([1.0, -1, -1])  # ось n — от A к B
        cs = near0(section_at(m, R, o))[1]
        try:
            hw = (swivel if kind == "swivel" else bend)(m, A, B, R, o, cs, p, total)
            break
        except JointError as e:
            err = err or e  # срез поуже не подошёл по месту — пробую следующий
    else:
        raise err or JointError("не нашёл, где тут отделить часть: ткните в место потоньше — шею, руку, хвост")
    A, B = hw.pop("pieces", (A, B))
    n = R[:, 2]
    parts[i:i + 1] = [Part(A, [n, -n, *parts[i].ups]), Part(B, [n, -n, *parts[i].ups])]
    return hw | {"n": num, "kind": kind, "name": f"Шарнир {num}"}


FLIP = np.diag([1.0, -1, -1])


def swivel(m, A, B, R, o, cs, p, total) -> dict:
    """Поворот: штифт-защёлка вдоль n. Один конец с лысками сидит туго (не крутится), другой расщеплён,
    с усиками; его гнездо круглое с проточкой — часть защёлкивается и крутится."""
    za, zb = -JGAP / 2, JGAP / 2

    def fits(K, S, Rs, d, La):
        r, h = d / 2, 0.1 * d
        zt = zb + 2.2 * d
        rg = r + h + JCLR
        da = mf.CrossSection.circle(r + FIT / 2 + JWALL, 48)
        db = mf.CrossSection.circle(rg + JWALL, 48)
        return all(holds(section_at(K, Rs, o, z), da) for z in (za - 1, za - La / 2, za - La - GAP)) and \
            all(holds(section_at(S, Rs, o, z), db) for z in (zb + 1, zt - 0.45 * d, zt + GAP + rg / 2))

    # конец с лысками — туда, где глубже: шарниру всё равно, какая часть крутится
    got = next(((d, La, Rs) for d in (8, 6, 5, 4) for K, S, Rs in ((A, B, R), (B, A, R @ FLIP))
                for La in (1.5 * d, 1.1 * d) if fits(K, S, Rs, d, La)), None)
    if not got:
        raise JointError("слишком тонко для поворота: нужно хотя бы 8 мм в поперечнике и по 5 мм вглубь")
    d, La, R = got
    r, h = d / 2, 0.1 * d
    Lb = 2.2 * d
    z0, zt = za - La, zb + Lb
    zn = zt - 0.45 * d
    rg = r + h + JCLR  # проточка в гнезде защёлки
    ch = min(0.5, 0.15 * d)
    pin = revolve([(0, z0), (r - ch, z0), (r, z0 + ch), (r, zn), (r + h, zn + 0.6 * h),
                   (r + h, zn + 0.6 * h + 0.12 * d), (r - 0.5 * h, zt), (0, zt)])
    pin = pin ^ mf.Manifold.cube([d + 2, 2 * FLAT * d, zt - z0 + 2], True).translate([0, 0, (z0 + zt) / 2])
    s = 2 * h + 0.4
    pin = pin - mf.Manifold.cube([s, d + 2, zt - zb]).translate([-s / 2, -d / 2 - 1, zb + 0.6])
    # гнездо в A: профиль штифта с лысками, туго, с фаской на входе
    key = (mf.CrossSection.circle((d + FIT) / 2, 48) ^ rect(-d, d, -(FLAT * d + FIT / 2), FLAT * d + FIT / 2))
    cut_a = mf.Manifold.extrude(key, za + 1 - (z0 - GAP)).translate([0, 0, z0 - GAP]) + \
        revolve([(0, za - r - MOUTH), (r + MOUTH, za), (r + MOUTH, za + 1), (0, za + 1)])
    # гнездо в B: круглое с зазором, проточка под усики, крыша конусом 45° (печать срезом вниз)
    top = zt + GAP
    cut_b = revolve([(0, zb - 1), (r + JCLR + MOUTH, zb - 1), (r + JCLR + MOUTH, zb), (r + JCLR, zb + MOUTH),
                     (r + JCLR, zn - 0.15), (rg, zn - 0.15 + 0.6 * h), (rg, top), (0, top + rg)])
    W = mats(R, o)[0]
    return {"cut_a": cut_a.transform(W), "cut_b": cut_b.transform(W),
            "pa": o - (JGAP / 2 + 1) * R[:, 2], "pb": o + (JGAP / 2 + 1) * R[:, 2],
            "keep": (o, float(max(La, Lb + rg) + 3)),
            "hw": [("штифт-защёлка", pin.transform(W), pin.rotate([90, 0, 0]))],
            "size": f"штифт Ø{d:g}×{zt - z0:.0f} мм"}


def bend(m, A, B, R, o, cs, p, total) -> dict:
    """Сгиб: B гнётся к точке p до 2·BEND. Ось поперёк в B на глубине e от среза; пластина сидит туго в пазу A,
    в B ходит по пропилу-сектору; обе части с внутренней стороны скошены, с внешней — упор (дальше прямого не гнётся)."""
    x = p - o
    x = x - (x @ R[:, 2]) * R[:, 2]
    if np.linalg.norm(x) < 1e-6:
        x = R[:, 0]
    x /= np.linalg.norm(x)
    n = R[:, 2]
    Rj = np.stack([x, np.cross(n, x), n], 1)
    csj = section_at(m, Rj, o)
    csj = near0(csj)[1] or cs
    strip = mf.CrossSection.batch_boolean([csj, rect(-0.05, 0.05, -1e4, 1e4)], mf.OpType.Intersect)
    yb = [c.bounds() for c in strip.decompose()] or [csj.bounds()]
    ww = max(b[3] - b[1] for b in yb)
    pts = np.concatenate([np.asarray(q) for q in csj.to_polygons()])
    xin = float(max(pts[:, 0].max(), 1.0))
    g, b = JGAP, np.radians(BEND)
    for da in (3, 2.5, 2):
        rho = da / 2 + JCLR + 1.4
        e = rho + 0.6
        th = float(np.clip(0.3 * ww, 2.4, 4))
        La = float(np.clip(2.2 * rho, 6, 12))
        ax = o + (g / 2 + e) * n  # ось
        zA = -(e + g)
        okB = holds(section_at(B, Rj, ax), rect(-rho - JWALL, rho + JWALL, -th / 2 - 1.6, th / 2 + 1.6))
        la = rect(-rho - FIT / 2 - JWALL, rho + FIT / 2 + JWALL, -(th + FIT) / 2 - JWALL, (th + FIT) / 2 + JWALL)
        okA = all(holds(section_at(A, Rj, ax, z), la) for z in (zA - 1, zA - La / 2, zA - La - GAP))
        seg = near0(mf.CrossSection.batch_boolean([section_at(B, Rj, ax), rect(-0.05, 0.05, -1e4, 1e4)], mf.OpType.Intersect))[1]
        if okA and okB and seg is not None and (seg.bounds()[3] - seg.bounds()[1]) >= th + 4:
            break
    else:
        raise JointError("слишком тонко для сгиба: нужно хотя бы 10 мм в поперечнике")
    y1, y2 = seg.bounds()[1], seg.bounds()[3]
    W = mats(Rj, ax)[0]
    # щель: всё, что не A и не B, внутри призмы сечения у оси
    H = 4 * (e + g + xin) + 4
    big = mf.Manifold.cube([2 * H, 2 * H, 2 * H], True)
    zone_b = big.trim_by_plane([0, 0, 1], -e).trim_by_plane([-np.sin(b), 0, np.cos(b)], -e)
    zone_a = big.trim_by_plane([0, 0, -1], e + g).trim_by_plane([-np.sin(b), 0, -np.cos(b)], e + g)
    hA = (e + g + xin * np.sin(b)) / np.cos(b) + 2
    hB = max(0.0, (xin * np.sin(b) - e) / np.cos(b)) + 2
    rmax = float(np.abs(pts).max())
    pieces = None
    for k in (0.15, 0.3, 0.5):
        reg = csj.offset(1.5 + k * rmax, mf.JoinType.Round)
        gap = (big - zone_a - zone_b) ^ mf.Manifold.extrude(reg, hA + hB).translate([0, 0, -hA])
        pieces = apart(m, gap.transform(W), total)
        if pieces:
            break
    if not pieces:
        raise JointError("не смог отделить часть скосом: ткните в место потоньше")
    A, B = pieces
    if has(A, ax + (zA - La / 2) * n, 1.0) < has(B, ax + (zA - La / 2) * n, 1.0):
        A, B = B, A
    # пластина: в A от среза на La, в B — кругляш вокруг оси; лежит в плоскости x–z, толщина по y
    L = e + g + La
    plate = (mf.CrossSection.circle(rho, 48) + rect(-rho, rho, -L, 0)) - mf.CrossSection.circle(da / 2 + JCLR, 32)
    plate = plate - mf.CrossSection([[(-rho - 1, -L - 1), (-rho + 0.5, -L - 1), (-rho - 1, -L + 0.5)]]) \
        - mf.CrossSection([[(rho + 1, -L - 1), (rho + 1, -L + 0.5), (rho - 0.5, -L - 1)]])  # фаски на входе в паз
    flat_plate = mf.Manifold.extrude(plate, th)
    at_axis = lambda q: q.rotate([90, 0, 0]).translate([0, th / 2, 0])  # (X, Y, Z) → (X, Z−th/2, Y)
    # пропил в B: пластина с зазором во всех положениях сгиба (в системе B она поворачивается на −φ)
    slot = mf.Manifold.extrude(mf.CrossSection.circle(rho + JCLR, 48) + rect(-rho - JCLR, rho + JCLR, -L - 2, 0), th + 2 * JCLR)
    slot = slot.rotate([90, 0, 0]).translate([0, th / 2 + JCLR, 0])
    steps = [slot.rotate([0, -float(a), 0]) for a in np.linspace(0, 2 * BEND, 7)]
    sweep = mf.Manifold.batch_boolean([mf.Manifold.batch_hull([u, v]) for u, v in zip(steps, steps[1:])], mf.OpType.Add)
    hole = mf.Manifold.cylinder(y2 - y1 + 4, (da + FIT) / 2, -1, 32).rotate([-90, 0, 0]).translate([0, y1 - 2, 0])
    cut_b = sweep + hole
    cut_a = mf.Manifold.cube([2 * rho + FIT, th + FIT, La + GAP + 1]).translate([-rho - FIT / 2, -(th + FIT) / 2, zA - La - GAP]) + \
        mf.Manifold.cube([2 * rho + FIT + 2 * MOUTH, th + FIT + 2 * MOUTH, 0.5 + MOUTH]).translate([-rho - FIT / 2 - MOUTH, -(th + FIT) / 2 - MOUTH, zA - MOUTH])
    axle_len = y2 - y1 - 0.4
    axle = pin_body(da, axle_len)
    return {"pieces": (A, B), "cut_a": cut_a.transform(W), "cut_b": cut_b.transform(W),
            "pa": ax + (zA - La / 2) * n, "pb": ax,
            "keep": (ax, float(max(L, y2 - y1, hB + e) + 3)),
            "hw": [("пластина", at_axis(flat_plate).transform(W), flat_plate),
                   ("ось", axle.rotate([-90, 0, 0]).translate([0, (y1 + y2) / 2, 0]).transform(W), axle.rotate([90, 0, 0]))],
            "size": f"ось Ø{da:g}×{axle_len:.0f} мм, пластина {th:.1f} мм, гнётся до {2 * BEND:.0f}°"}


def joint_holes(parts: list[Part], joints: list[dict]) -> list[list[mf.Manifold]]:
    """Гнёзда шарниров — в те части, где после всех распилов оказались их стороны."""
    holes: list[list[mf.Manifold]] = [[] for _ in parts]
    for j in joints:
        sides = []
        for key in ("pa", "pb"):
            got = [has(p.m, j[key], 1.0) for p in parts]
            k = int(np.argmax(got))
            holes[k].append(j["cut_a" if key == "pa" else "cut_b"])
            sides.append(k + 1)
        j["parts"] = sides
    return holes


# --- выход -------------------------------------------------------------------------------------------

def tm_of(m: mf.Manifold) -> trimesh.Trimesh:
    v, f = arrays(m)
    return trimesh.Trimesh(v, f, process=False)


def color(i: int) -> list[int]:
    """Цвет части для glTF: baseColorFactor линейный, а палитра в sRGB — иначе во вьюере всё бледное."""
    h = COLORS[i % len(COLORS)]
    lin = [((int(h[k:k + 2], 16) / 255 + 0.055) / 1.055) ** 2.4 for k in (1, 3, 5)]
    return [round(x * 255) for x in lin] + [255]


def colored(tm: trimesh.Trimesh, rgba: list[int], name: str) -> trimesh.Trimesh:
    tm = tm.copy()
    tm.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(
        name=name, baseColorFactor=rgba, metallicFactor=0.0, roughnessFactor=0.6))
    tm.metadata["name"] = name
    return tm


def lay_flat(m: mf.Manifold, up: np.ndarray, bed: np.ndarray) -> tuple[trimesh.Trimesh, np.ndarray]:
    """Часть в координатах стола: up → +Z, низ на нуле, центр в начале, длинная сторона по X."""
    tm = tm_of(m)
    R = np.eye(4)
    R[:3, :3] = rot_up(up)
    tm.apply_transform(R)
    ext = tm.extents
    if ext[1] > ext[0] and ext[1] <= bed[0] and ext[0] <= bed[1] or ext[0] > bed[0]:
        Rz = trimesh.transformations.rotation_matrix(np.pi / 2, [0, 0, 1])
        tm.apply_transform(Rz)
    lo, hi = tm.bounds
    tm.apply_translation([-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, -lo[2]])
    return tm, tm.extents


def pack(sizes: list[np.ndarray], bed: np.ndarray, gap: float = 6) -> list[tuple[int, float, float]]:
    """Раскладка по полкам: (номер стола, x, y) левого-нижнего угла каждой детали."""
    order = sorted(range(len(sizes)), key=lambda i: -sizes[i][1])
    res: list = [None] * len(sizes)
    plates = [[]]  # полки: [y, высота, x занято]
    for i in order:
        w, d = sizes[i][0], sizes[i][1]
        placed = False
        for pi, shelves in enumerate(plates):
            for sh in shelves:
                if sh[2] + w <= bed[0] and d <= sh[1]:
                    res[i] = (pi, sh[2], sh[0])
                    sh[2] += w + gap
                    placed = True
                    break
            if placed:
                break
            y = shelves[-1][0] + shelves[-1][1] + gap if shelves else 0
            if y + d <= bed[1] and w <= bed[0]:
                shelves.append([y, d, w + gap])
                res[i] = (pi, 0, y)
                placed = True
                break
        if not placed:
            plates.append([[0, d, w + gap]])
            res[i] = (len(plates) - 1, 0, 0)
    return res


def grams(tm: trimesh.Trimesh) -> float:
    """PLA, стенки 1.2 мм и 15% заполнения внутри."""
    shell = min(tm.area * 1.2, tm.volume)
    return (shell + 0.15 * (tm.volume - shell)) / 1000 * 1.24


Y_UP = np.array([[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [0, 0, 0, 1]], float)  # стол (Z вверх) → glTF


# --- целиком, с суставами модели ------------------------------------------------------------------
#
# Модель, где кости — отдельные тела с зазорами (шарик в чашечке), печатается как есть одним куском:
# тела не сплавляются, суставы двигаются сразу после печати. Касающиеся тела срастаются в одну жёсткую кость.

JOINT_MIN = 0.3  # мм зазор сустава, меньше — спечётся
JOINT_MAX = 1.5  # мм дальше — это не сустав, просто соседние кости
TOUCH = 0.15  # мм ближе — тела срастутся при печати


def bodies_of(glb: Path, size: float) -> list[mf.Manifold]:
    """Каждый меш сцены — своё тело, в мм; как стоит в кабинете: центр по X/Z, низ на нуле."""
    tris = load_triangles(glb)
    allv = np.concatenate([t.reshape(-1, 3) for t in tris])
    lo, hi = allv.min(0), allv.max(0)
    k = size / float((hi - lo).max())
    res = []
    for t in tris:
        tm = trimesh.Trimesh(((t - lo) * k).reshape(-1, 3), np.arange(len(t) * 3).reshape(-1, 3))
        tm.merge_vertices()
        mesh = mf.Mesh(vert_properties=np.ascontiguousarray(tm.vertices, np.float32),
                       tri_verts=np.ascontiguousarray(tm.faces, np.uint32))
        mesh.merge()
        m = mf.Manifold(mesh)
        if m.status() != mf.Error.NoError or m.volume() <= 0:
            raise RuntimeError("в модели есть незамкнутые детали — целиком с суставами не напечатать, нужен обычный распил")
        res.append(m)
    b = np.array(mf.Manifold.compose(res).bounding_box())
    shift = [-(b[0] + b[3]) / 2, -b[1], -(b[2] + b[5]) / 2]
    return [m.translate(shift) for m in res]


def inplace(glb: Path, size: float, bed: np.ndarray, usable: np.ndarray):
    put(step="Разбираю кости и суставы")
    bodies = bodies_of(glb, size)
    n = len(bodies)
    boxes = [np.array(m.bounding_box()) for m in bodies]
    root = list(range(n))

    def find(i):
        while root[i] != i:
            root[i] = root[root[i]]
            i = root[i]
        return i

    gaps = []
    for i in range(n):
        for j in range(i + 1, n):
            if np.any(boxes[i][:3] > boxes[j][3:] + JOINT_MAX) or np.any(boxes[j][:3] > boxes[i][3:] + JOINT_MAX):
                continue
            g = 0.0 if (bodies[i] ^ bodies[j]).volume() > 1e-3 else bodies[i].min_gap(bodies[j], JOINT_MAX)
            if g < TOUCH:
                root[find(i)] = find(j)
            elif g < JOINT_MAX:
                gaps.append((g, i, j))
    joints = [(g, i, j) for g, i, j in gaps if find(i) != find(j)]
    groups = len({find(i) for i in range(n)})
    if not joints:
        raise RuntimeError("у модели нет готовых суставов с зазором: целиком подвижной её не напечатать, "
                           "нужен обычный распил (можно с шарнирами)")
    gmin = min(g for g, _, _ in joints)
    if gmin < JOINT_MIN:
        raise RuntimeError(f"при {size:.0f} мм зазор в суставах {gmin:.2f} мм — спечётся; "
                           f"возьмите размер от {np.ceil(size * JOINT_MIN / gmin):.0f} мм")
    whole = mf.Manifold.compose(bodies)
    part = Part(whole)
    up = np.array([0, 1.0, 0])
    b = part.plan(usable)  # прикинуть влезание
    tm, ext = lay_flat(whole, up, usable)
    fits = bool(ext[0] <= usable[0] and ext[1] <= usable[1] and ext[2] <= usable[2])
    if not fits:
        raise RuntimeError("целиком не влезает в стол — уменьшите размер")
    put(step="Собираю файлы")
    name = "Часть 1"
    assembled = trimesh.Scene()
    assembled.add_geometry(colored(tm_of(whole), color(0), name), node_name=name, geom_name=name)
    assembled.export(out / "parts.glb")
    plate = trimesh.Scene()
    slab = trimesh.creation.box([bed[0], bed[1], 1.5])
    slab.apply_translation([bed[0] / 2, bed[1] / 2, -0.75])
    plate.add_geometry(colored(slab, BED_RGBA, "Стол 1"), node_name="Стол 1")
    t = tm.copy()
    t.apply_translation([bed[0] / 2, bed[1] / 2, 0])
    plate.add_geometry(colored(t, color(0), name), node_name=name)
    plate.apply_transform(Y_UP)
    plate.export(out / "plate.glb")
    # поддержки: что висит над столом без опоры (суставы стоят на соседних костях — поддержки только от стола)
    support = "нет" if b["support"] < max(30, part.vol * 0.003) else "немного" if b["support"] < part.vol * 0.05 else "нужны"
    info = [{"n": 1, "name": name, "color": COLORS[0], "size": [round(float(x)) for x in ext], "fits": fits,
             "support": support, "grams": round(grams(tm), 1), "plate": 1}]
    data = tm.export(file_type="stl")
    (out / "part-1.stl").write_bytes(data)
    with zipfile.ZipFile(out / "raspil.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("part-1.stl", data)
        z.writestr("README.txt", "\n".join([
            f"Модель целиком, с подвижными суставами. Наибольший размер — {size:.0f} мм.",
            f"Костей (жёстких деталей): {groups}, суставов: {len(joints)}, зазор в суставах от {gmin:.2f} мм.", "",
            f"part-1.stl — {info[0]['size'][0]}×{info[0]['size'][1]}×{info[0]['size'][2]} мм, ~{info[0]['grams']} г PLA. "
            "Печатать как лежит, одним куском, ничего не собирать.",
            "Поддержки — только от стола (support on build plate only): иначе они залезут в суставы и спекут их.",
            "После печати каждый сустав аккуратно разработать пальцами: первый раз туговато, это нормально.",
            "Перед большой печатью стоит напечатать маленькую пробу — проверить, не спекаются ли суставы.", ""]))
    put(status="ready", step="", parts=info, pins=[], joints=[], cuts=0, plates=1, inplace=True,
        bones=groups, moving=len(joints), gap=round(gmin, 2), voxel=0, seconds=round(time.time() - state["started"]),
        grams=round(info[0]["grams"]))


def main():
    global out
    glb, out, cfg = Path(sys.argv[1]), Path(sys.argv[2]), json.loads(sys.argv[3])
    out.mkdir(parents=True, exist_ok=True)
    for f in out.glob("*"):
        if f.name != "print.json":
            f.unlink()
    size, bed, goal = float(cfg["size"]), np.array(cfg["bed"], float), cfg.get("goal", "support")
    state.update(json.loads((out / "print.json").read_text()) if (out / "print.json").exists() else {})
    state.update(status="working", error="", settings=cfg, started=int(time.time()))
    for k in ("inplace", "bones", "moving", "gap"):
        state.pop(k, None)
    if goal == "inplace":
        return inplace(glb, size, bed, bed - 4)
    put(step="Делаю модель сплошной")
    t0 = time.time()
    solid, pitch, to_mm = solidify(load_triangles(glb), size, bool(cfg.get("smooth")))
    total = solid.volume()
    parts = components(solid, total)
    joints, jerr = [], []
    for k, j in enumerate(cfg.get("joints") or [], 1):
        put(step=f"Режу под шарнир {k}")
        try:
            joints.append(joint_cut(parts, {"kind": j["kind"], "p": to_mm(j["point"])}, total, k))
        except JointError as e:
            jerr.append({"n": k, "kind": j["kind"], "error": str(e)})
    put(step="Ищу, где резать")
    usable = bed - 4  # поля у края стола
    parts, cuts = search(parts, total, usable, goal, [j["keep"] for j in joints])
    put(step="Сверлю под штифты")
    bodies, pins = add_pins(parts, cuts)
    bodies = [mf.Manifold.batch_boolean([b, *hs], mf.OpType.Subtract) if hs else b
              for b, hs in zip(bodies, joint_holes(parts, joints))]

    put(step="Раскладываю на столе")
    assembled = trimesh.Scene()
    flat, info = [], []
    for i, (p, m) in enumerate(zip(parts, bodies)):
        name = f"Часть {i + 1}"
        assembled.add_geometry(colored(tm_of(m), color(i), name), node_name=name, geom_name=name)
        tm, ext = lay_flat(m, p.plan(usable)["up"], usable)
        flat.append(tm)
        b = p.plan(usable)
        info.append({"n": i + 1, "name": name, "color": COLORS[i % len(COLORS)],
                     "size": [round(float(x)) for x in ext], "fits": b["fits"],
                     "support": "нет" if b["support"] < max(30, p.vol * 0.003) else "немного" if b["support"] < p.vol * 0.05 else "нужны",
                     "grams": round(grams(tm), 1)})
    pin_flat = []
    for k, pin in enumerate(pins):
        body = pin_body(pin["d"], pin["len"])
        nm = f"Штифт {k + 1}"
        assembled.add_geometry(colored(tm_of(orient(body, pin["axis"], pin["at"])), PIN_RGBA, nm), node_name=nm, geom_name=nm)
        pt = tm_of(body.rotate([90, 0, 0]))  # лёжа: ось вдоль стола, лыска внизу
        pt.apply_translation([0, 0, -pt.bounds[0][2]])
        pin_flat.append(pt)
    joint_flat, joint_names = [], []
    for j in joints:
        for label, world, lying in j["hw"]:
            nm = f"{j['name']} · {label}"
            assembled.add_geometry(colored(tm_of(world), JOINT_RGBA, nm), node_name=nm, geom_name=nm)
            jt = tm_of(lying)
            jt.apply_translation(-jt.bounds[0])
            joint_flat.append(jt)
            joint_names.append(nm)
    assembled.export(out / "parts.glb")

    # раскладка: детали, штифты и шарниры по столам, столы рядом по X
    items = flat + pin_flat + joint_flat
    sizes = [t.extents for t in items]
    spots = pack(sizes, usable)
    nplates = max(s[0] for s in spots) + 1
    plate = trimesh.Scene()
    for pi in range(nplates):
        slab = trimesh.creation.box([bed[0], bed[1], 1.5])
        slab.apply_translation([pi * (bed[0] + 40) + bed[0] / 2, bed[1] / 2, -0.75])
        plate.add_geometry(colored(slab, BED_RGBA, f"Стол {pi + 1}"), node_name=f"Стол {pi + 1}")
    used = np.zeros((nplates, 2))  # занятый угол каждого стола — чтобы раскладку поставить по центру
    for (pi, x, y), sz in zip(spots, sizes):
        used[pi] = np.maximum(used[pi], [x + sz[0], y + sz[1]])
    for k, (t, (pi, x, y)) in enumerate(zip(items, spots)):
        t = t.copy()
        lo = t.bounds[0]
        shift = (bed[:2] - used[pi]) / 2
        t.apply_translation([pi * (bed[0] + 40) + shift[0] + x - lo[0], shift[1] + y - lo[1], -lo[2]])
        part, pin = k < len(flat), k < len(flat) + len(pin_flat)
        nm = f"Часть {k + 1}" if part else f"Штифт {k - len(flat) + 1}" if pin else joint_names[k - len(flat) - len(pin_flat)]
        plate.add_geometry(colored(t, color(k) if part else PIN_RGBA if pin else JOINT_RGBA, nm), node_name=nm)
        if part:
            info[k]["plate"] = pi + 1
    plate.apply_transform(Y_UP)
    plate.export(out / "plate.glb")

    put(step="Собираю файлы")
    with zipfile.ZipFile(out / "raspil.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for i, t in enumerate(flat):
            data = t.export(file_type="stl")
            (out / f"part-{i + 1}.stl").write_bytes(data)
            z.writestr(f"part-{i + 1}.stl", data)
        if pin_flat:
            row, x = [], 0.0  # рядком по X, иначе в одном STL штифты лежат друг в друге
            for t in pin_flat:
                t = t.copy()
                t.apply_translation([x - t.bounds[0][0], 0, 0])
                x += t.extents[0] + 3
                row.append(t)
            data = trimesh.util.concatenate(row).export(file_type="stl")
            (out / "pins.stl").write_bytes(data)
            z.writestr(f"pins-{len(pin_flat)}.stl", data)
        if joint_flat:
            row, x = [], 0.0
            for t in joint_flat:
                t = t.copy()
                t.apply_translation([x - t.bounds[0][0], -t.bounds[0][1], 0])
                x += t.extents[0] + 4
                row.append(t)
            data = trimesh.util.concatenate(row).export(file_type="stl")
            (out / "joints.stl").write_bytes(data)
            z.writestr("joints.stl", data)
        jinfo = [{"n": j["n"], "kind": j["kind"], "parts": j["parts"], "size": j["size"]} for j in joints]
        z.writestr("README.txt", readme(info, pins, size, bed, nplates, jinfo, jerr, len(cuts)))
    put(status="ready", step="", parts=info,
        pins=[{"d": p["d"], "len": p["len"], "parts": p["parts"]} for p in pins],
        joints=sorted(jinfo + jerr, key=lambda j: j["n"]), cuts=len(cuts),
        plates=nplates, voxel=round(pitch, 2), seconds=round(time.time() - t0),
        grams=round(sum(i["grams"] for i in info) + sum(grams(t) for t in pin_flat + joint_flat)))


def readme(info, pins, size, bed, nplates, joints=(), jerr=(), cuts=1) -> str:
    lines = [f"Распил модели для 3D-печати. Наибольший размер собранной модели — {size:.0f} мм.",
             f"Стол принтера {bed[0]:.0f}×{bed[1]:.0f}×{bed[2]:.0f} мм. Столов печати: {nplates}.", "",
             "Каждая часть уже лежит так, как её печатать: плоский срез внизу. Слайсер поставит её на стол сам.", ""]
    for i in info:
        lines.append(f"part-{i['n']}.stl — {i['size'][0]}×{i['size'][1]}×{i['size'][2]} мм, поддержки: {i['support']}, ~{i['grams']} г PLA")
    if pins:
        d = sorted({p["d"] for p in pins})
        lines += ["", f"pins-{len(pins)}.stl — штифты ({len(pins)} шт., Ø {', '.join(f'{x:g}' for x in d)} мм), печатать лёжа, лыской вниз.",
                  f"Отверстия под них уже сделаны в частях, зазор {FIT} мм — посадка тугая, клей не нужен:",
                  "штифт до половины вдавить в одну часть, на него надеть вторую и сжать стык (пальцами или тисками через ткань).",
                  "Если штифт не лезет — пройти отверстие сверлом его диаметра; если болтается — капля клея."]
    elif cuts:
        lines += ["", "Стыки узкие, штифты не поместились: части склеить по срезу."]
    if joints:
        lines += ["", "joints.stl — детали шарниров, печатать как лежат. Зазоры под A1 с соплом 0.4: туго — пройти сверлом, болтается — капля клея."]
        for j in joints:
            a, b = j["parts"]
            if j["kind"] == "swivel":
                lines.append(f"Шарнир {j['n']}, поворот ({j['size']}): конец с лысками вдавить в часть {a} до упора, "
                             f"на расщеплённый конец надеть часть {b} до щелчка. Часть {b} крутится.")
            else:
                lines.append(f"Шарнир {j['n']}, сгиб ({j['size']}): пластину вдавить в паз части {a} (можно каплю клея), "
                             f"надеть часть {b}, совместить отверстия и вставить ось сбоку до утопления. Часть {b} гнётся в одну сторону.")
    for j in jerr:
        lines.append(f"Шарнир {j['n']} не встал: {j['error']}.")
    lines += ["", "Заполнение 15%, стенки 3 линии (1.2 мм) — так считались граммы."]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001 — ошибка уходит в карточку
        import traceback
        traceback.print_exc()
        put(status="error", step="", error=str(e)[:300] or "не получилось")
        sys.exit(1)
