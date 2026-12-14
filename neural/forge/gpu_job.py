#!/usr/bin/env python3
"""Задания «Мастерской» на образе m3d-neural:local (код m3d.py — рядом, в /app).

python gpu_job.py cutout <in.png|jpg> <out.png>
    вырезать предмет (BiRefNet), RGBA.
python gpu_job.py shape <out_dir> <seeds через запятую> front=<png> [left=<png>] [back=<png>] [right=<png>]
    форма Hunyuan3D-2mv (полная, 50 шагов; turbo давала меньше деталей) по нескольким видам → <out_dir>/shape-<seed>.glb (без текстуры).
    Вид Hunyuan: left — спереди повернуть по часовой на 90° (смотрим сверху), right — на 270°.
stdout последней строкой — JSON {"ok": ...}.
"""
import json
import os
import sys
import time

sys.path.insert(0, "/app")
import m3d  # noqa: E402

REAL = m3d.REAL_STDOUT


def emit(obj):
    REAL.write(json.dumps(obj, ensure_ascii=False) + "\n")
    REAL.flush()


def do_cutout(src, dst):
    stats = {"time_s": {}}
    im = m3d.load_image(src)
    m3d.cutout(im, stats).save(dst)
    return stats


def do_shape(out, seeds, views):
    import torch
    from accelerate import cpu_offload_with_hook
    from hy3dgen.shapegen import (DegenerateFaceRemover, FaceReducer, FloaterRemover,
                                  Hunyuan3DDiTFlowMatchingPipeline)
    import trimesh
    from PIL import Image
    stats = {"time_s": {}, "seeds": {}}
    images = {}
    for tag, path in views.items():
        im = Image.open(path)
        # вид уже вырезан (RGBA с прозрачным фоном) — уважаем альфу; иначе режем фон сами
        images[tag] = im.convert("RGBA") if im.mode == "RGBA" else m3d.cutout(m3d.load_image(path), {"time_s": {}})
    t = time.time()
    pipe = Hunyuan3DDiTFlowMatchingPipeline.from_pretrained(
        "tencent/Hunyuan3D-2mv", subfolder="hunyuan3d-dit-v2-mv", use_safetensors=True,
        variant="fp16", device="cpu", dtype=torch.float16)
    pipe.enable_flashvdm(topk_mode="merge")
    free = torch.cuda.mem_get_info()[0] // 2**20
    if free < 9000:  # рядом с poker-tts: на карте только активный модуль
        hook = None
        for m in (pipe.conditioner, pipe.model, pipe.vae):
            _, hook = cpu_offload_with_hook(m, "cuda", prev_module_hook=hook)
        pipe.device = torch.device("cuda")
    else:
        pipe.to("cuda")
    stats["time_s"]["load"] = round(time.time() - t, 1)
    stats["vram_free_mb"] = int(free)
    for seed in seeds:
        t = time.time()
        mesh = pipe(image=images, num_inference_steps=50, octree_resolution=380, num_chunks=20000,
                    generator=torch.manual_seed(seed), output_type="trimesh")[0]
        if mesh is None or not len(mesh.faces):
            stats["seeds"][seed] = {"error": "пусто"}
            continue
        mesh = FloaterRemover()(mesh)
        mesh = DegenerateFaceRemover()(mesh)
        mesh = FaceReducer()(mesh, max_facenum=200000)
        lo, hi = mesh.bounds
        mesh.apply_translation(-(lo + hi) / 2)
        mesh.apply_scale(2.0 / float((hi - lo).max()))
        mesh.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(  # серый пластик
            baseColorFactor=[200, 198, 192, 255], roughnessFactor=0.7, metallicFactor=0.0))
        mesh.export(os.path.join(out, f"shape-{seed}.glb"))
        stats["seeds"][seed] = {"faces": int(len(mesh.faces)), "sec": round(time.time() - t, 1),
                                "watertight": bool(mesh.is_watertight)}
        emit({"progress": seed})
    m3d.stage_peak(torch, stats, "shape")
    return stats


def main():
    try:
        if sys.argv[1] == "cutout":
            st = do_cutout(sys.argv[2], sys.argv[3])
        elif sys.argv[1] == "shape":
            views = dict(a.split("=", 1) for a in sys.argv[4:])
            st = do_shape(sys.argv[2], [int(s) for s in sys.argv[3].split(",")], views)
        else:
            raise m3d.UserError("неизвестное задание", "usage")
        emit({"ok": True, "stats": st})
        return 0
    except m3d.UserError as e:
        emit({"ok": False, "error": str(e), "code": e.code})
    except BaseException as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        emit({"ok": False, "error": m3d.BUSY if m3d.is_oom(e) else f"{type(e).__name__}: {str(e)[:300]}",
              "code": "gpu_busy" if m3d.is_oom(e) else "internal"})
    return 1


if __name__ == "__main__":
    sys.exit(main())
