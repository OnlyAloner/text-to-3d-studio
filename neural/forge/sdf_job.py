#!/usr/bin/env python3
"""Доводка формы в «Мастерской»: поле расстояний (SDF) и правки кодом. Образ m3d-neural:local, сеть none.

python sdf_job.py prep <in.glb> <out.npz> [res=200]      — сетка → SDF в сетке вокселей
python sdf_job.py edit <in.npz> <code.py> <out.npz> <out.glb> [refs_dir] [region=cx,cy,cz,r]
    code.py определяет edit(sdf, G) -> sdf; G — поля и помощники ниже. refs_dir — вырезанные ракурсы
    <вид>.png (front/right/back/left) для G.hull(). region — правка действует только в шаре: снаружи поле
    возвращается как было (мягкий край), так что одна правка не может испортить остальную модель.
python sdf_job.py merge <in.npz> <merge.json> <out.npz> <out.glb>
    merge.json — [{"npz": правка, "region": [cx, cy, cz, r]}, ...]: правки, сделанные порознь от одного поля,
    накладываются по своим шарам по очереди (где шары перекрылись — побеждает поздняя).
python sdf_job.py mesh <in.npz> <out.glb>                — только сетка из SDF
stdout последней строкой — JSON.

Система координат модели (glTF): Y вверх, перед предмета смотрит на +Z, X — вправо от зрителя,
стоящего перед предметом. Модель вписана в куб ±1 (наибольший размер 2). SDF < 0 внутри.
"""
import json
import math
import sys
import time
import traceback
import types

import numpy as np
from scipy import ndimage

OUT = sys.stdout
sys.stdout = sys.stderr
FACES = 250000  # потолок треугольников на выходе
VIEW_AZ = {"front": 0, "right": 90, "back": 180, "left": 270}  # азимут камеры, как в forge_render.py


def emit(o):
    OUT.write(json.dumps(o, ensure_ascii=False) + "\n")
    OUT.flush()


def load_mesh(path):
    import trimesh
    m = trimesh.load(path, force="mesh", process=True)
    lo, hi = m.bounds
    m.apply_translation(-(lo + hi) / 2)
    m.apply_scale(2.0 / float((hi - lo).max()))
    return m


def signed(inside, p):
    """Знаковое расстояние по маске вокселей, с поправкой на полвокселя."""
    return ((np.where(inside, -(ndimage.distance_transform_edt(inside) - 0.5),
                      ndimage.distance_transform_edt(~inside) - 0.5)) * p).astype(np.float32)


def prep(src, dst, res=200, ss=2):
    """SDF по сетке: заливка вокселей в ss раз мельче, знаковое расстояние, усреднение блоков ss³;
    у поверхности — точное расстояние до сетки (exact_band)."""
    m = load_mesh(src)
    p = 2.0 / res
    pad = max(12, int(res * 0.12))  # запас вокруг тела: правкам есть куда расти
    vox = m.voxelized(pitch=p / ss)
    # Заливка изнутри: оболочку из вокселей поверхности сначала раздуваем (щели незамкнутой сетки
    # до нескольких вокселей), заливаем полость и сжимаем обратно — закрытие, тонкие части не пропадают.
    surf = np.pad(vox.matrix, pad * ss)
    for k in (2, 4, 7):
        occ = ndimage.binary_fill_holes(ndimage.binary_dilation(surf, iterations=k))
        occ = ndimage.binary_erosion(occ, iterations=k, border_value=0) | surf
        if occ.sum() >= surf.sum() * 2.5:
            break
    else:
        raise ValueError("сетка с большими дырами: не получилось залить тело изнутри")
    crop = [n - n % ss for n in occ.shape]
    occ = occ[:crop[0], :crop[1], :crop[2]]
    fine = signed(occ, p / ss)
    sdf = fine.reshape(crop[0] // ss, ss, crop[1] // ss, ss, crop[2] // ss, ss).mean(axis=(1, 3, 5))
    sdf = ndimage.gaussian_filter(sdf, 0.7).astype(np.float32)  # рябь от усреднения блоков
    # центр мелкого вокселя k: origin + (k - pad*ss) * p/ss; центр блока — среднее его ss центров
    origin = vox.transform[:3, 3]
    ax = [origin[i] + (np.arange(sdf.shape[i]) * ss + (ss - 1) / 2 - pad * ss) * p / ss for i in range(3)]
    agree = exact_band(sdf, ax, p, m)
    np.savez_compressed(dst, sdf=sdf, ax0=ax[0], ax1=ax[1], ax2=ax[2], p=p)
    return {"shape": list(sdf.shape), "pitch": p, "watertight_in": bool(m.is_watertight), "sign_agree": agree}


def exact_band(sdf, ax, p, m, band=4, samples=6_000_000):
    """У поверхности (|sdf| < band·p) поле из заливки заменяется точным расстоянием до сетки: знаковое расстояние
    до касательных плоскостей 8 ближайших точек плотной выборки. Поле из двоичных вокселей даёт уступы
    («годичные кольца» на бутылке, рябь на голове), сглаживание их не убирает. Знак — по нормалям сетки;
    где нормали спорят с заливкой вдали от поверхности (внутренние оболочки) — верим заливке. Правит sdf на месте."""
    import trimesh
    from scipy.spatial import cKDTree
    pts, fi = trimesh.sample.sample_surface(m, samples)
    nrm = m.face_normals[fi]
    near = np.abs(sdf) < band * p
    idx = np.argwhere(near)
    q = np.stack([ax[i][idx[:, i]] for i in range(3)], 1)
    d, j = cKDTree(pts).query(q, k=8, workers=-1)
    w = 1.0 / (d + 1e-6)
    w /= w.sum(1, keepdims=True)
    plane = (np.einsum("nkc,nkc->nk", q[:, None, :] - pts[j], nrm[j]) * w).sum(1)
    old = sdf[near]
    agree = float(np.mean(np.sign(plane) == np.sign(old)))
    if agree < 0.5:  # нормали смотрят внутрь
        plane, agree = -plane, 1 - agree
    new = np.sign(plane) * np.minimum(np.abs(plane), d[:, 0])
    bad = (np.sign(plane) != np.sign(old)) & (np.abs(old) > 1.5 * p)
    new[bad] = old[bad]
    mix = np.clip((np.abs(old) - (band - 1) * p) / p, 0, 1)  # мягкий стык с полем из заливки
    sdf[near] = (new * (1 - mix) + old * mix).astype(np.float32)
    return round(agree, 4)


def load(src):
    z = np.load(src)
    return z["sdf"].astype(np.float32), [z["ax0"], z["ax1"], z["ax2"]], float(z["p"])


def save(dst, sdf, ax, p):
    np.savez_compressed(dst, sdf=sdf.astype(np.float32), ax0=ax[0], ax1=ax[1], ax2=ax[2], p=p)


def to_glb(sdf, ax, p, dst, up=2):
    import trimesh
    from skimage import measure
    s = ndimage.zoom(sdf, up, order=3, prefilter=True).astype(np.float32) if up > 1 else sdf
    q = p / up
    s = np.pad(s, 1, constant_values=q)  # тело, упёршееся в край сетки, всё равно замкнуто
    if s.min() >= 0:
        raise ValueError("после правки не осталось тела (SDF везде > 0)")
    v, f, _, _ = measure.marching_cubes(s, 0.0, spacing=(q, q, q), allow_degenerate=False)
    v += np.array([a[0] for a in ax]) - q  # -q: рамка из np.pad
    m = trimesh.Trimesh(v, f, process=True)
    trimesh.smoothing.filter_taubin(m, iterations=10)
    parts = m.split(only_watertight=False)
    big = max(parts, key=lambda r: len(r.faces))
    keep = [r for r in parts if len(r.faces) >= len(big.faces) * 0.02]  # мелкие обрывки — прочь
    m = trimesh.util.concatenate(keep)
    if len(m.faces) > FACES:
        import pymeshlab
        ms = pymeshlab.MeshSet()
        ms.add_mesh(pymeshlab.Mesh(m.vertices, m.faces))
        ms.meshing_decimation_quadric_edge_collapse(targetfacenum=FACES, preservetopology=True, qualitythr=0.5)
        r = ms.current_mesh()
        m = trimesh.Trimesh(r.vertex_matrix(), r.face_matrix(), process=True)
    m.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(  # серый пластик
        baseColorFactor=[200, 198, 192, 255], roughnessFactor=0.7, metallicFactor=0.0))
    m.export(dst)
    lo, hi = m.bounds
    return {"faces": int(len(m.faces)), "parts": len(keep), "watertight": bool(m.is_watertight),
            "size": [round(float(x), 3) for x in hi - lo], "bounds": [lo.round(4).tolist(), hi.round(4).tolist()]}


def helpers(sdf, ax, p, refs):
    X, Y, Z = np.meshgrid(*ax, indexing="ij", sparse=True)

    def sstep(e0, e1, x):
        t = np.clip((x - e0) / (e1 - e0), 0, 1)
        return t * t * (3 - 2 * t)

    def smin(a, b, k):  # гладкое объединение
        h = np.clip(0.5 + 0.5 * (b - a) / k, 0, 1)
        return b * (1 - h) + a * h - k * h * (1 - h)

    def smax(a, b, k):  # гладкое пересечение; вычитание — smax(a, -b, k)
        return -smin(-a, -b, k)

    def blend(a, b, w):
        return (a * (1 - w) + b * w).astype(np.float32)

    def ellipsoid(c, r):
        q = np.sqrt(((X - c[0]) / r[0]) ** 2 + ((Y - c[1]) / r[1]) ** 2 + ((Z - c[2]) / r[2]) ** 2)
        return ((q - 1) * min(r)).astype(np.float32)

    def sphere(c, r):
        return (np.sqrt((X - c[0]) ** 2 + (Y - c[1]) ** 2 + (Z - c[2]) ** 2) - r).astype(np.float32)

    def capsule(a, b, r, r2=None):
        """Капсула/конус от точки a до b, радиус r (на конце b — r2)."""
        a, b = np.asarray(a, float), np.asarray(b, float)
        ba = b - a
        L2 = float(ba @ ba) or 1e-9
        h = np.clip(((X - a[0]) * ba[0] + (Y - a[1]) * ba[1] + (Z - a[2]) * ba[2]) / L2, 0, 1)
        d = np.sqrt((X - a[0] - ba[0] * h) ** 2 + (Y - a[1] - ba[1] * h) ** 2 + (Z - a[2] - ba[2] * h) ** 2)
        rr = r if r2 is None else r + (r2 - r) * h
        return (d - rr).astype(np.float32)

    def box(c, half, r=0.0):
        """Прямоугольный брусок с центром c, полуразмерами half, скруглением r (по осям мира)."""
        qx, qy, qz = (np.abs(X - c[0]) - half[0] + r, np.abs(Y - c[1]) - half[1] + r, np.abs(Z - c[2]) - half[2] + r)
        out = np.sqrt(np.maximum(qx, 0) ** 2 + np.maximum(qy, 0) ** 2 + np.maximum(qz, 0) ** 2)
        return (out + np.minimum(np.maximum(qx, np.maximum(qy, qz)), 0) - r).astype(np.float32)

    def cylinder(a, b, r):
        """Цилиндр с плоскими торцами от a до b."""
        a, b = np.asarray(a, float), np.asarray(b, float)
        ba = b - a
        L = math.sqrt(float(ba @ ba)) or 1e-9
        u = ba / L
        t = (X - a[0]) * u[0] + (Y - a[1]) * u[1] + (Z - a[2]) * u[2]
        d = np.sqrt(np.maximum((X - a[0]) ** 2 + (Y - a[1]) ** 2 + (Z - a[2]) ** 2 - t ** 2, 0))
        dx, dy = d - r, np.abs(t - L / 2) - L / 2
        return (np.minimum(np.maximum(dx, dy), 0) + np.sqrt(np.maximum(dx, 0) ** 2 + np.maximum(dy, 0) ** 2)).astype(np.float32)

    def plane(n, d0):
        """Полупространство n·x > d0 — снаружи (срезать: smax(sdf, plane(...)))."""
        n = np.asarray(n, float) / np.linalg.norm(n)
        return (X * n[0] + Y * n[1] + Z * n[2] - d0).astype(np.float32)

    def redistance(s, sig=0.6):
        """Вернуть |grad| = 1 после грубых правок: знаковое расстояние на сетке вдвое мельче,
        усреднение блоков и лёгкое размытие — без «лесенки» вокселей."""
        fine = ndimage.zoom(s, 2, order=1) < 0
        d = signed(fine, p / 2)
        n = [x - x % 2 for x in d.shape]
        d = d[:n[0], :n[1], :n[2]].reshape(n[0] // 2, 2, n[1] // 2, 2, n[2] // 2, 2).mean(axis=(1, 3, 5))
        out = np.full(s.shape, float(np.abs(s).max()), np.float32)
        out[:d.shape[0], :d.shape[1], :d.shape[2]] = d
        out = np.where(np.abs(s) > 6 * p, s, out)  # далеко от поверхности — как было
        return ndimage.gaussian_filter(out, sig).astype(np.float32) if sig else out

    def smooth(s, sigma_vox=1.5, mask=None):
        """Сгладить (размыть поле) везде или по маске 0..1."""
        b = ndimage.gaussian_filter(s, sigma_vox).astype(np.float32)
        return b if mask is None else blend(s, b, mask)

    def warp(s, mask, dx=0.0, dy=0.0, dz=0.0):
        """Сдвинуть часть, выделенную плавной маской 0..1, на (dx, dy, dz) в единицах модели."""
        m = np.broadcast_to(mask, s.shape)
        coords = np.indices(s.shape, dtype=np.float32)
        coords[0] -= m * dx / p
        coords[1] -= m * dy / p
        coords[2] -= m * dz / p
        return ndimage.map_coordinates(s, coords, order=1, mode="nearest").astype(np.float32)

    def scale_region(s, mask, center, k):
        """Раздуть (k > 1) или ужать (k < 1) часть вокруг center, маска 0..1 плавная."""
        m = np.broadcast_to(mask, s.shape)
        coords = np.indices(s.shape, dtype=np.float32)
        for i in range(3):
            ci = (center[i] - ax[i][0]) / p
            f = 1 + m * (1 / k - 1)
            coords[i] = ci + (coords[i] - ci) * f
        out = ndimage.map_coordinates(s, coords, order=1, mode="nearest")
        return (out * (1 + m * (k - 1))).astype(np.float32)

    def bounds(s=None):
        """Габарит тела [lo, hi] по осям X, Y, Z."""
        ins = (sdf if s is None else s) < 0
        idx = [np.where(ins.any(axis=tuple(j for j in range(3) if j != i)))[0] for i in range(3)]
        return [[float(ax[i][idx[i][0]]) for i in range(3)], [float(ax[i][idx[i][-1]]) for i in range(3)]]

    def hull(view, s=None, pad=0.0):
        """SDF «силуэтной трубы» ракурса view (front/right/back/left): снаружи силуэта > 0.
        Ракурс ставится по габариту исходной формы (refs/bounds.json), иначе — текущего тела.
        Срезать лишнее: smax(sdf, hull('front'), 0.01)."""
        import os
        from PIL import Image
        az = math.radians(VIEW_AZ[view])
        r = (math.cos(az), -math.sin(az))  # ось «вправо» на снимке: u = X*r0 + Z*r1
        im = np.array(Image.open(f"{refs}/{view}.png").convert("RGBA"))[:, :, 3] > 127
        rows, cols = np.where(im.any(1))[0], np.where(im.any(0))[0]
        im = im[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
        bj = f"{refs}/bounds.json"
        lo, hi = json.load(open(bj)) if s is None and os.path.exists(bj) else bounds(s)
        corners = [(x, z) for x in (lo[0], hi[0]) for z in (lo[2], hi[2])]
        us = [x * r[0] + z * r[1] for x, z in corners]
        u0, u1, v0, v1 = min(us), max(us), lo[1], hi[1]
        h, w = im.shape
        # расстояние в пикселях маски → в единицах модели (масштаб по высоте: высота у ракурсов общая)
        k = (v1 - v0) / h
        d2 = (np.where(im, -ndimage.distance_transform_edt(im), ndimage.distance_transform_edt(~im)) * k)
        # растянуть по ширине под габарит тела, если ракурс с другой пропорцией
        ku = (u1 - u0) / w
        U = X * r[0] + Z * r[1]
        cu = np.clip((U - u0) / ku, 0, w - 1)
        cv = np.clip((v1 - Y) / k, 0, h - 1)
        cu, cv = np.broadcast_arrays(cu, cv)
        vals = ndimage.map_coordinates(d2.astype(np.float32), [cv.ravel(), cu.ravel()], order=1, mode="nearest")
        return (vals.reshape(cu.shape) - pad).astype(np.float32)

    return types.SimpleNamespace(
        X=X, Y=Y, Z=Z, ax=ax, p=p, np=np, ndimage=ndimage, math=math,
        sstep=sstep, smin=smin, smax=smax, blend=blend, ellipsoid=ellipsoid, sphere=sphere, capsule=capsule,
        box=box, cylinder=cylinder, plane=plane, redistance=redistance, smooth=smooth, warp=warp,
        scale_region=scale_region, bounds=bounds, hull=hull)


def region_mask(ax, p, region):
    """Шар правки: 1 внутри радиуса r, плавно к 0 на краю (ещё 30 % радиуса, не меньше трёх вокселей)."""
    cx, cy, cz, r = region
    X, Y, Z = np.meshgrid(*ax, indexing="ij", sparse=True)
    d = np.sqrt((X - cx) ** 2 + (Y - cy) ** 2 + (Z - cz) ** 2)
    e = max(0.3 * r, 3 * p)
    t = np.clip((d - r) / e, 0, 1)
    return (1 - t * t * (3 - 2 * t)).astype(np.float32)


def merge(src, spec, dst, glb):
    sdf, ax, p = load(src)
    out = sdf.copy()
    for e in json.load(open(spec)):
        f, _, _ = load(e["npz"])
        m = region_mask(ax, p, e["region"])
        out = out * (1 - m) + f * m
    save(dst, out, ax, p)
    st = to_glb(out, ax, p, glb)
    st["changed_voxels"] = int(((out < 0) != (sdf < 0)).sum())
    return st


def edit(src, code_path, dst, glb, refs=None, region=None):
    sdf, ax, p = load(src)
    G = helpers(sdf, ax, p, refs)
    ns = {"np": np, "math": math, "ndimage": ndimage}
    exec(compile(open(code_path).read(), "edit.py", "exec"), ns)  # noqa: S102 — контейнер без сети, только /w
    out = ns["edit"](sdf.copy(), G)
    out = np.asarray(out, dtype=np.float32)
    if out.shape != sdf.shape:
        raise ValueError(f"edit вернул поле другого размера {out.shape}, нужно {sdf.shape}")
    if not np.isfinite(out).all():
        raise ValueError("в поле после правки есть NaN/inf")
    if region:
        m = region_mask(ax, p, region)
        out = (sdf * (1 - m) + out * m).astype(np.float32)
    save(dst, out, ax, p)
    st = to_glb(out, ax, p, glb)
    st["changed_voxels"] = int(((out < 0) != (sdf < 0)).sum())
    return st


def main():
    t = time.time()
    try:
        cmd = sys.argv[1]
        if cmd == "prep":
            st = prep(sys.argv[2], sys.argv[3], int(sys.argv[4]) if len(sys.argv) > 4 else 200)
        elif cmd == "edit":
            rest = sys.argv[6:]
            region = next(([float(x) for x in a[7:].split(",")] for a in rest if a.startswith("region=")), None)
            refs = next((a for a in rest if not a.startswith("region=")), None)
            st = edit(*sys.argv[2:6], refs, region)
        elif cmd == "merge":
            st = merge(*sys.argv[2:6])
        elif cmd == "mesh":
            sdf, ax, p = load(sys.argv[2])
            st = to_glb(sdf, ax, p, sys.argv[3])
        else:
            raise ValueError("неизвестная команда")
        st["sec"] = round(time.time() - t, 1)
        emit({"ok": True, "stats": st})
        return 0
    except Exception as e:  # noqa: BLE001
        tb = traceback.format_exc()
        print(tb, file=sys.stderr)
        emit({"ok": False, "error": f"{type(e).__name__}: {e}"[:600], "trace": tb[-1500:]})
        return 1


if __name__ == "__main__":
    sys.exit(main())
