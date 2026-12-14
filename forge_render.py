"""Снимки модели для «Мастерской»: blender -b --factory-startup -P forge_render.py -- <in.glb> <out_dir> <size> [frame=<json>] name:az:el ...

Ортографическая камера, один масштаб на все виды (модель в кубе ±1, ось Y glTF вверх), фон прозрачный.
az — азимут камеры в градусах: 0 — спереди (со стороны +Z glTF), 90 — камера на +X glTF (справа от
зрителя, видна левая сторона предмета, который смотрит на нас), 180 — сзади. el — высота камеры в градусах.
Пишет <name>.png (серый пластик, Workbench). Маска — альфа того же снимка.
"""
import math
import sys

import bpy
from mathutils import Vector

argv = sys.argv[sys.argv.index("--") + 1:]
src, out, size = argv[0], argv[1], int(argv[2])
frame = next((a[6:] for a in argv[3:] if a.startswith("frame=")), None)  # общий кадр между шагами доводки
views = [(n, float(a), float(e)) for n, a, e in (v.split(":") for v in argv[3:] if not v.startswith("frame="))]

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=src)
objs = [o for o in bpy.context.scene.objects if o.type == "MESH"]
lo = Vector((min(min((o.matrix_world @ Vector(c)).x for c in o.bound_box) for o in objs),
             min(min((o.matrix_world @ Vector(c)).y for c in o.bound_box) for o in objs),
             min(min((o.matrix_world @ Vector(c)).z for c in o.bound_box) for o in objs)))
hi = Vector((max(max((o.matrix_world @ Vector(c)).x for c in o.bound_box) for o in objs),
             max(max((o.matrix_world @ Vector(c)).y for c in o.bound_box) for o in objs),
             max(max((o.matrix_world @ Vector(c)).z for c in o.bound_box) for o in objs)))
center = (lo + hi) / 2
radius = max((hi - lo).length / 2, 1e-3)

sc = bpy.context.scene
sc.render.engine = "BLENDER_WORKBENCH"
sc.display.shading.light = "STUDIO"
sc.display.shading.color_type = "SINGLE"
sc.display.shading.single_color = (0.78, 0.77, 0.74)
sc.display.shading.show_cavity = True
sc.display.shading.cavity_type = "WORLD"
sc.render.film_transparent = True
sc.render.resolution_x = sc.render.resolution_y = size
sc.render.image_settings.file_format = "PNG"
sc.render.image_settings.color_mode = "RGBA"

cam_data = bpy.data.cameras.new("cam")
cam_data.type = "ORTHO"
cam = bpy.data.objects.new("cam", cam_data)
sc.collection.objects.link(cam)
sc.camera = cam

def direction(az, el):
    a, e = math.radians(az), math.radians(el)
    # glTF +Z (перед) в Blender — это -Y; +X тот же
    return Vector((math.sin(a) * math.cos(e), -math.cos(a) * math.cos(e), math.sin(e)))


# один масштаб на все виды: самый широкий охват габаритного ящика среди них, плюс поле
corners = [Vector((x, y, z)) for x in (lo.x, hi.x) for y in (lo.y, hi.y) for z in (lo.z, hi.z)]
span = 0.0
for _, az, el in views:
    d = direction(az, el)
    right = d.cross(Vector((0, 0, 1)))
    right = right.normalized() if right.length > 1e-6 else Vector((1, 0, 0))
    up = right.cross(d).normalized()
    for axis in (right, up):
        ps = [c.dot(axis) for c in corners]
        span = max(span, max(ps) - min(ps))
cam_data.ortho_scale = span * 1.08
# кадр: если задан файл и он есть — масштаб и центр из него (одинаковые снимки у всех шагов), иначе записать
import json, os  # noqa: E401,E402
if frame and os.path.exists(frame):
    fr = json.load(open(frame))
    cam_data.ortho_scale, center, radius = fr["ortho"], Vector(fr["center"]), fr["radius"]
elif frame:
    cam_data.ortho_scale = span * 1.25  # запас: доводка может нарастить тело
    json.dump({"ortho": cam_data.ortho_scale, "center": list(center), "radius": radius}, open(frame, "w"))

for name, az, el in views:
    d = direction(az, el)
    cam.location = center + d * radius * 4
    cam.rotation_euler = (center - cam.location).to_track_quat("-Z", "Y").to_euler()
    cam_data.clip_end = radius * 10
    sc.render.filepath = f"{out}/{name}.png"
    bpy.ops.render.render(write_still=True)
