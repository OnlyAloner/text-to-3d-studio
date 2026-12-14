#!/usr/bin/env python3
"""Ракурсы и правки картинок на Qwen-Image-Edit-2511 (GGUF Q4) внутри контейнера m3d-forge:local.

Поднимает ComfyUI на 127.0.0.1 внутри контейнера (сеть none — снаружи его не видно), гонит
задания из /job/job.json и пишет картинки в /out/<name>.png. stdout последней строкой — JSON.

job.json: {"items": [{"name": "front", "image": "cutout.png", "prompt": "...", "seed": 1,
                      "angles": 0.9}]}
  image — файл в /in; angles — сила LoRA ракурсов (0 — обычная правка картинки по тексту).
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

REAL_STDOUT = sys.stdout
sys.stdout = sys.stderr
COMFY = "/comfy"
PORT = 8188
URL = f"http://127.0.0.1:{PORT}"
UNET = os.environ.get("FORGE_UNET", "qwen-image-edit-2511-Q4_K_S.gguf")
TE = "Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf"  # mmproj рядом: Qwen2.5-VL-7B-Instruct-mmproj-F16.gguf
VAE = "qwen_image_vae.safetensors"
ANGLES = "qwen-edit-angles.safetensors"
LIGHTNING = "qwen-edit-lightning-4.safetensors"


def emit(obj):
    REAL_STDOUT.write(json.dumps(obj, ensure_ascii=False) + "\n")
    REAL_STDOUT.flush()


def log(msg):
    print(f"[views {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def call(path, body=None, timeout=30):
    req = urllib.request.Request(URL + path, None if body is None else json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def graph(item, image_name):
    """Граф API ComfyUI: как в comfyui-workflow-multiple-angles.json от fal, но UNet из GGUF."""
    model = ["1", 0]
    g = {"1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": UNET}}}
    if item.get("angles", 0) > 0:
        g["2"] = {"class_type": "LoraLoaderModelOnly",
                  "inputs": {"model": model, "lora_name": ANGLES, "strength_model": float(item["angles"])}}
        model = ["2", 0]
    g.update({
        "3": {"class_type": "LoraLoaderModelOnly",
              "inputs": {"model": model, "lora_name": LIGHTNING, "strength_model": 1.0}},
        "4": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["3", 0], "shift": 3.1}},
        "5": {"class_type": "CFGNorm", "inputs": {"model": ["4", 0], "strength": 1.0}},
        "6": {"class_type": "CLIPLoaderGGUF", "inputs": {"clip_name": TE, "type": "qwen_image"}},
        "7": {"class_type": "VAELoader", "inputs": {"vae_name": VAE}},
        "8": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "9": {"class_type": "FluxKontextImageScale", "inputs": {"image": ["8", 0]}},
        "10": {"class_type": "TextEncodeQwenImageEditPlus",
               "inputs": {"clip": ["6", 0], "vae": ["7", 0], "image1": ["9", 0], "prompt": item["prompt"]}},
        "11": {"class_type": "TextEncodeQwenImageEditPlus",
               "inputs": {"clip": ["6", 0], "vae": ["7", 0], "image1": ["9", 0], "prompt": ""}},
        "12": {"class_type": "FluxKontextMultiReferenceLatentMethod",
               "inputs": {"conditioning": ["10", 0], "reference_latents_method": "index_timestep_zero"}},
        "13": {"class_type": "FluxKontextMultiReferenceLatentMethod",
               "inputs": {"conditioning": ["11", 0], "reference_latents_method": "index_timestep_zero"}},
        "14": {"class_type": "VAEEncode", "inputs": {"pixels": ["9", 0], "vae": ["7", 0]}},
        "15": {"class_type": "KSampler",
               "inputs": {"model": ["5", 0], "seed": int(item.get("seed", 1)), "steps": int(item.get("steps", 4)),
                          "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple",
                          "positive": ["12", 0], "negative": ["13", 0], "latent_image": ["14", 0], "denoise": 1.0}},
        "16": {"class_type": "VAEDecode", "inputs": {"samples": ["15", 0], "vae": ["7", 0]}},
        "17": {"class_type": "SaveImage", "inputs": {"images": ["16", 0], "filename_prefix": item["name"]}},
    })
    return g


def flatten(src, dst):
    """RGBA → RGB на белом: LoadImage ComfyUI альфу выбрасывает, под ней бывает мусор."""
    from PIL import Image
    im = Image.open(src)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        bg.alpha_composite(im)
        im = bg
    im.convert("RGB").save(dst)


def main():
    job = json.load(open("/job/job.json"))
    for d in ("/tmp/cin", "/tmp/cout", "/tmp/ctmp", "/tmp/cuser"):
        os.makedirs(d, exist_ok=True)
    proc = subprocess.Popen(
        [sys.executable, "main.py", "--listen", "127.0.0.1", "--port", str(PORT), "--disable-auto-launch",
         "--input-directory", "/tmp/cin", "--output-directory", "/tmp/cout", "--temp-directory", "/tmp/ctmp",
         "--user-directory", "/tmp/cuser", "--reserve-vram", "0.4", "--dont-print-server"],
        cwd=COMFY, stdout=sys.stderr, stderr=sys.stderr)
    done = []
    try:
        for _ in range(300):
            if proc.poll() is not None:
                raise RuntimeError("ComfyUI не поднялся")
            try:
                call("/system_stats", timeout=3)
                break
            except OSError:
                time.sleep(1)
        else:
            raise RuntimeError("ComfyUI не ответил за 5 минут")
        log("ComfyUI готов")
        for item in job["items"]:
            t = time.time()
            src = os.path.join("/in", item["image"])
            iname = f"{item['name']}-src.png"
            flatten(src, os.path.join("/tmp/cin", iname))
            pid = call("/prompt", {"prompt": graph(item, iname), "client_id": "forge"})["prompt_id"]
            while True:
                if proc.poll() is not None:
                    raise RuntimeError("ComfyUI упал посреди задания")
                h = call(f"/history/{pid}")
                if pid in h:
                    st = h[pid].get("status", {})
                    if st.get("status_str") == "error":
                        msgs = [m for m in st.get("messages", []) if m[0] == "execution_error"]
                        raise RuntimeError(f"ошибка ComfyUI: {json.dumps(msgs)[:600]}")
                    imgs = [im for o in h[pid]["outputs"].values() for im in o.get("images", [])]
                    if imgs:
                        im = imgs[0]
                        shutil.copy(os.path.join("/tmp/cout", im.get("subfolder", ""), im["filename"]),
                                    os.path.join("/out", f"{item['name']}.png"))
                        break
                time.sleep(1)
            sec = round(time.time() - t, 1)
            done.append({"name": item["name"], "sec": sec})
            log(f"{item['name']}: {sec} с")
            emit({"progress": item["name"], "sec": sec})
        emit({"ok": True, "done": done})
    except Exception as e:  # noqa: BLE001
        emit({"ok": False, "error": str(e)[:800], "done": done})
        return 1
    finally:
        proc.terminate()
        try:
            proc.wait(20)
        except subprocess.TimeoutExpired:
            proc.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
