"""«Мастерская» Объёма: 3D-модель для печати по картинке поэтапно, каждый этап ждёт «ок» человека.

Этапы (o["forge"]["stages"][имя]):
  cutout  — предмет без фона (BiRefNet; по просьбе — правка картинки Qwen-Image-Edit и снова вырезка)
  views   — ракурсы спереди, справа, сзади, слева (Qwen-Image-Edit-2511 + LoRA ракурсов), каждый можно перегенерить
  shape   — форма Hunyuan3D-2mv по ракурсам, несколько вариантов, у каждого — совпадение силуэтов с ракурсами
  refine  — доводка: Claude смотрит на снимки против ракурсов и правит поле расстояний кодом, круг за кругом
После «ок» доводки выбранный шаг становится версией объекта — дальше обычные распил и печать.

Этап: {"status": ""|"working"|"review"|"ok"|"error", "step", "error", "items": [...], "pick": ...}.
Задание этапа идёт тем же планировщиком, что генерация (pending, юнит m3d-<порт>-gen-<id>), — run_job зовёт run().
Тяжёлое — в контейнерах без сети: neural/forge/run.sh (views / gpu / cpu).
"""
import json
import math
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUN = ROOT / "neural" / "forge" / "run.sh"
BLENDER = os.environ.get("M3D_BLENDER", "blender")
MODEL = os.environ.get("M3D_FORGE_MODEL", "claude-opus-5-5")
STAGES = ["cutout", "views", "shape", "refine"]
STAGE_NAMES = {"cutout": "Предмет", "views": "Ракурсы", "shape": "Форма", "refine": "Доводка"}
# вид → азимут камеры (как в forge_render.py: 90 — камера на +X), фраза LoRA ракурсов, имя вида у Hunyuan3D-2mv
VIEWS = {"front": (0, "front view", "front"), "right": (90, "right side view", "left"),
         "back": (180, "back view", "back"), "left": (270, "left side view", "right")}
VIEW_NAMES = {"front": "Спереди", "right": "Справа", "back": "Сзади", "left": "Слева"}
SHAPE_SEEDS = 3
REFINE_ITERS = int(os.environ.get("M3D_FORGE_ITERS", "6"))  # кругов «осмотр → правки по местам»
SDF_RES = int(os.environ.get("M3D_FORGE_RES", "200"))  # 256 не влезает в 12 ГБ контейнера при заливке


class ForgeError(Exception):
    pass


CACHE = ROOT / "neural" / "cache"
WEIGHTS = {  # что нужно этапу; fetch.sh ставит <файл>.done, когда файл докачан
    "qwen": [CACHE / "comfy/models" / f for f in (
        "unet/qwen-image-edit-2511-Q4_K_S.gguf", "text_encoders/Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf",
        "text_encoders/Qwen2.5-VL-7B-Instruct-mmproj-F16.gguf", "vae/qwen_image_vae.safetensors",
        "loras/qwen-edit-angles.safetensors", "loras/qwen-edit-lightning-4.safetensors")],
    "mv": [CACHE / "hy3dgen/tencent/Hunyuan3D-2mv/hunyuan3d-dit-v2-mv/model.fp16.safetensors"],
}


def need(kind: str):
    missing = [p for p in WEIGHTS[kind] if not Path(f"{p}.done").exists()]
    if missing:
        raise ForgeError("веса нейросети ещё докачиваются (канал узкий), «Попробовать ещё раз» — когда докачаются")


# --- общее ---------------------------------------------------------------------------------

def jrun(args: list, timeout: int, on_line=None) -> dict:
    """Запуск run.sh; строки JSON из stdout — прогресс (on_line), последняя — итог."""
    p = subprocess.Popen([str(RUN), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    last = {"ok": False, "error": "задание ничего не ответило"}
    t0 = time.time()
    try:
        for line in p.stdout:
            if time.time() - t0 > timeout:
                p.kill()
                raise ForgeError("задание не уложилось по времени")
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                j = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "ok" in j:
                last = j
            elif on_line:
                on_line(j)
        p.wait(60)
    finally:
        if p.poll() is None:
            p.kill()
    return last


def ask(content: list, schema: dict, system: str, effort: str = "high", timeout: int = 1200) -> dict:
    """Один вызов claude -p с картинками, ответ по JSON-схеме (как gen.ask, но своя роль)."""
    msg = {"type": "user", "message": {"role": "user", "content": content}}
    cmd = ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
           "--strict-mcp-config", "--setting-sources", "", "--tools", "", "--no-session-persistence",
           "--model", MODEL, "--effort", effort, "--system-prompt", system, "--json-schema", json.dumps(schema)]
    with tempfile.TemporaryDirectory(prefix="m3d-forge-") as cwd:
        env = {**os.environ, "CLAUDE_CONFIG_DIR": os.path.join(cwd, ".claude")}  # без почты и CLAUDE.md хозяина
        try:
            p = subprocess.run(cmd, input=json.dumps(msg) + "\n", capture_output=True, text=True,
                               timeout=timeout, cwd=cwd, env=env)
        except subprocess.TimeoutExpired as e:
            raise ForgeError("модель думала слишком долго") from e
    result = None
    for line in p.stdout.splitlines():
        try:
            j = json.loads(line)
        except json.JSONDecodeError:
            continue
        if j.get("type") == "result":
            result = j
    if not result or result.get("is_error") or not result.get("structured_output"):
        detail = (result or {}).get("result") or p.stderr.strip()[-300:] or "нет ответа"
        raise ForgeError(f"модель не ответила: {str(detail)[:300]}")
    return result["structured_output"]


def img(path: Path) -> dict:
    import base64
    mt = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    return {"type": "image", "source": {"type": "base64", "media_type": mt,
                                        "data": base64.b64encode(path.read_bytes()).decode()}}


def small_jpg(src: Path, dst: Path, side: int = 768):
    """Картинку — в JPEG поменьше на белом (для модели и превью)."""
    from PIL import Image
    im = Image.open(src)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        bg.alpha_composite(im)
        im = bg
    im = im.convert("RGB")
    im.thumbnail((side, side))
    im.save(dst, quality=88)


TRANSLATE = ("You turn short Russian requests about editing an image into one clear English instruction for an "
             "image-editing model (Qwen-Image-Edit). Keep every concrete detail (colours, parts, sizes). "
             "No preamble.")


def to_english(text: str, about: str) -> str:
    r = ask([{"type": "text", "text": f"{about}\nRequest (Russian): {text}"}],
            {"type": "object", "properties": {"en": {"type": "string"}}, "required": ["en"]},
            TRANSLATE, effort="low", timeout=300)
    return r["en"].strip()


# --- снимки и сравнение силуэтов ----------------------------------------------------------------

def render(glb: Path, out: Path, size: int = 512, extra: bool = True, frame: Path | None = None) -> None:
    out.mkdir(parents=True, exist_ok=True)
    views = [f"{v}:{az}:0" for v, (az, _, _) in VIEWS.items()]
    if frame:
        views.insert(0, f"frame={frame}")
    if extra:
        views.append("persp:35:20")  # три четверти сверху — для глаза
    p = subprocess.run([BLENDER, "-b", "--factory-startup", "-P", str(ROOT / "forge_render.py"), "--",
                        str(glb), str(out), str(size), *views], capture_output=True, text=True, timeout=300)
    if not (out / "front.png").exists():
        raise ForgeError(f"снимки не получились: {p.stderr[-300:] or p.stdout[-300:]}")


def fit_place(ref, b, box):
    """Первая постановка ракурса: от габарита модели подбираем масштаб и сдвиг с лучшим IoU
    (на уменьшенных масках, ±8 % по масштабу, ±4 % по сдвигу)."""
    import numpy as np
    from PIL import Image
    k = 4
    S = (b.shape[1] // k, b.shape[0] // k)
    bs = np.array(Image.fromarray(b.astype(np.uint8) * 255).resize(S, Image.BILINEAR)) > 127
    x0, y0, x1, y1 = [c / k for c in box]
    h0, cx0 = y1 - y0, (x0 + x1) / 2
    best = (-1, box)
    for sc in np.arange(0.92, 1.081, 0.02):
        h = max(1, round(h0 * sc))
        w = max(1, round(ref.width * h / ref.height))
        m = np.array(ref.getchannel("A").resize((w, h), Image.BILINEAR)) > 127
        for dx in np.arange(-0.04, 0.041, 0.01):
            for dy in np.arange(-0.04, 0.041, 0.01):
                px, py = round(cx0 - w / 2 + dx * h0), round(y1 - h + dy * h0)
                a = np.zeros_like(bs)
                xa, ya, xb, yb = max(px, 0), max(py, 0), min(px + w, S[0]), min(py + h, S[1])
                if xb <= xa or yb <= ya:
                    continue
                a[ya:yb, xa:xb] = m[ya - py:yb - py, xa - px:xb - px]
                u = (a | bs).sum()
                iou = (a & bs).sum() / u if u else 0
                if iou > best[0]:
                    best = (iou, [round((px + w / 2) * k - (h * k * ref.width / ref.height) / 2), round(py * k),
                                  round((px + w / 2) * k + (h * k * ref.width / ref.height) / 2), round((py + h) * k)])
    return best[1]


def compare(refs: dict, shots: Path, sheet: Path | None = None, frame: Path | None = None) -> dict:
    """Совпадение силуэтов (IoU) снимков модели с ракурсами и лист «ракурс / модель / разница».

    Ракурс ставится в кадр по габариту модели первого снимка (frame["place"]): его высота — высота модели
    на том снимке, низ к низу, середина к середине. Дальше кадр не меняется — если доводка срежет голову,
    это видно как нехватка, а не как «всё остальное стало больше»."""
    import numpy as np
    from PIL import Image
    fr = json.loads(frame.read_text()) if frame and frame.exists() else {}
    place = fr.get("place", {})
    iou, cols = {}, []
    H = 256
    for v in VIEWS:
        shot = Image.open(shots / f"{v}.png").convert("RGBA")
        S = shot.size
        b = np.array(shot)[:, :, 3] > 127
        ref = Image.open(refs[v]).convert("RGBA")
        bb = ref.getchannel("A").point(lambda x: 255 if x > 127 else 0).getbbox() or (0, 0, *ref.size)
        ref = ref.crop(bb)
        if v not in place:
            ys, xs = np.where(b)
            box = [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1] if len(xs) else [0, 0, *S]
            place[v] = fit_place(ref, b, box)
        x0, y0, x1, y1 = place[v]
        h = max(1, y1 - y0)
        w = max(1, round(ref.width * h / ref.height))
        ref = ref.resize((w, h), Image.LANCZOS)
        canvas = Image.new("RGBA", S, (0, 0, 0, 0))
        canvas.paste(ref, (round((x0 + x1) / 2 - w / 2), y0), ref)
        a = np.array(canvas)[:, :, 3] > 127
        inter, union = (a & b).sum(), (a | b).sum()
        iou[v] = round(float(inter / union) if union else 0.0, 3)
        if sheet:
            ys, xs = np.where(a | b)
            pad = 6
            box = (max(0, xs.min() - pad), max(0, ys.min() - pad), min(S[0], xs.max() + pad), min(S[1], ys.max() + pad))
            diff = np.full((S[1], S[0], 3), 255, np.uint8)
            diff[a & b] = (200, 200, 200)
            diff[a & ~b] = (230, 60, 60)    # есть на ракурсе, нет у модели — добавить
            diff[~a & b] = (60, 110, 230)   # есть у модели, нет на ракурсе — убрать

            def tile(im):
                bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
                bg.alpha_composite(im)
                t = bg.crop(box).convert("RGB")
                return t.resize((max(1, round(t.width * H / t.height)), H))
            tiles = [tile(canvas), tile(shot), tile(Image.fromarray(diff).convert("RGBA"))]
            col = Image.new("RGB", (tiles[0].width, H * 3 + 8), "white")
            for k, t in enumerate(tiles):
                col.paste(t, (0, k * (H + 4)))
            cols.append(col)
    if frame:
        frame.write_text(json.dumps({**fr, "place": place}))
    if sheet:
        W = sum(c.width for c in cols) + 16 * (len(cols) - 1)
        out = Image.new("RGB", (W, cols[0].height), "white")
        x = 0
        for c in cols:
            out.paste(c, (x, 0))
            x += c.width + 16
        out.save(sheet, quality=88)
    iou["mean"] = round(sum(iou[v] for v in VIEWS) / len(VIEWS), 3)
    return iou


# --- этапы ------------------------------------------------------------------------------------

class Ctx:
    """Связь с сервером: замок и чтение/запись объекта (переданы из server.py)."""

    def __init__(self, oid, lock, load_obj, save_obj, obj_path):
        self.oid, self.lock, self.load_obj, self.save_obj = oid, lock, load_obj, save_obj
        self.dir = obj_path(oid)
        self.fdir = self.dir / "forge"
        self.fdir.mkdir(exist_ok=True)

    def update(self, stage: str, fn):
        """fn(st, o) под замком: правка состояния этапа."""
        with self.lock:
            o = self.load_obj(self.oid)
            st = o["forge"]["stages"].setdefault(stage, {})
            fn(st, o)
            o["updated"] = int(time.time())
            self.save_obj(o)
            return st

    def step(self, stage: str, text: str):
        self.update(stage, lambda st, o: st.update(step=text))
        with self.lock:
            o = self.load_obj(self.oid)
            o["step"] = f"{STAGE_NAMES[stage]}: {text}"
            self.save_obj(o)

    def stage(self, stage: str) -> dict:
        return self.load_obj(self.oid)["forge"]["stages"].get(stage, {})

    def rel(self, p: Path) -> str:
        return str(p.relative_to(self.dir))


def picked(st: dict):
    items = st.get("items") or []
    n = st.get("pick")
    return next((it for it in items if it["n"] == n), items[-1] if items else None)


def add_item(ctx: Ctx, stage: str, item: dict, pick=True):
    def f(st, o):
        st.setdefault("items", []).append(item)
        if pick:
            st["pick"] = item["n"]
    ctx.update(stage, f)


def next_n(st: dict) -> int:
    return max([it["n"] for it in st.get("items", [])] or [0]) + 1


def run_cutout(ctx: Ctx, job: dict):
    o = ctx.load_obj(ctx.oid)
    photo = ctx.dir / (o.get("photos") or [o["photo"]])[0]
    st = ctx.stage("cutout")
    n = next_n(st)
    w = Path(tempfile.mkdtemp(prefix="forge-cut-", dir=ctx.fdir))
    try:
        text = (job.get("text") or "").strip()
        src = "photo.png"
        small = w / "photo.png"
        from PIL import Image
        Image.open(photo).convert("RGB").save(small)
        note = "вырезан фон"
        if text:
            need("qwen")
            ctx.step("cutout", "Перевожу просьбу")
            en = to_english(text, "Edit a reference photo of an object that will be turned into a 3D model.")
            prompt = (f"{en}. Show the whole object, centred, on a plain pure white background, "
                      "no shadows, no other objects.")
            (w / "in").mkdir()
            shutil.copy(small, w / "in" / "photo.png")
            (w / "job.json").write_text(json.dumps({"items": [{"name": "edit", "image": "photo.png", "prompt": prompt,
                                                               "seed": 100 + n, "angles": 0}]}))
            ctx.step("cutout", "Правлю картинку нейросетью")
            r = jrun(["views", str(w)], 2400)
            if not r.get("ok"):
                raise ForgeError(r.get("error") or "правка картинки не получилась")
            shutil.copy(w / "out" / "edit.png", w / "edit.png")
            src = "edit.png"
            note = f"по просьбе: {text}"
        ctx.step("cutout", "Вырезаю предмет")
        r = jrun(["gpu", str(w), "cutout", src, "cut.png"], 900)
        if not r.get("ok"):
            raise ForgeError(r.get("error") or "вырезка не получилась")
        dst = ctx.fdir / f"cutout-{n}.png"
        shutil.copy(w / "cut.png", dst)
        add_item(ctx, "cutout", {"n": n, "file": ctx.rel(dst), "note": note, "text": text, "at": int(time.time())})
    finally:
        shutil.rmtree(w, ignore_errors=True)


def view_prompt(view: str, extra: str = "") -> str:
    p = f"<sks> {VIEWS[view][1]} eye-level shot medium shot"
    return p + (f". {extra}" if extra else "")


def run_views(ctx: Ctx, job: dict):
    """Все четыре ракурса или один (job["view"]); просьба — к одному ракурсу или ко всем."""
    cut = picked(ctx.stage("cutout"))
    if not cut:
        raise ForgeError("нет вырезанного предмета")
    need("qwen")
    targets = [job["view"]] if job.get("view") in VIEWS else list(VIEWS)
    text = (job.get("text") or "").strip()
    extra = ""
    if text:
        ctx.step("views", "Перевожу просьбу")
        extra = to_english(text, "A note to an image model that redraws the same object from another camera angle. "
                                 "Phrase it as what the object must look like from this side.")
    w = Path(tempfile.mkdtemp(prefix="forge-views-", dir=ctx.fdir))
    try:
        (w / "in").mkdir()
        shutil.copy(ctx.dir / cut["file"], w / "in" / "cut.png")
        st = ctx.stage("views")
        items = []
        for v in targets:
            n = 1 + max([it["n"] for it in st.get("items", {}).get(v, [])] or [0])
            items.append({"name": f"{v}-{n}", "image": "cut.png", "prompt": view_prompt(v, extra),
                          "seed": 1000 * n + list(VIEWS).index(v), "angles": 0.9, "_view": v, "_n": n})
        (w / "job.json").write_text(json.dumps({"items": [{k: x for k, x in it.items() if not k.startswith("_")}
                                                          for it in items]}))
        ctx.step("views", "Рисую ракурсы" if len(items) > 1 else f"Рисую ракурс «{VIEW_NAMES[targets[0]]}»")
        done = []

        def progress(j):
            done.append(j["progress"])
            ctx.step("views", f"Нарисовано {len(done)} из {len(items)}")
        r = jrun(["views", str(w)], 3000, progress)
        if not r.get("ok") and not done:
            raise ForgeError(r.get("error") or "ракурсы не получились")
        ctx.step("views", "Вырезаю фон у ракурсов")
        for it in items:
            if it["name"] not in done:
                continue
            src = w / "out" / f"{it['name']}.png"
            shutil.copy(src, w / f"{it['name']}.png")
            rr = jrun(["gpu", str(w), "cutout", f"{it['name']}.png", f"{it['name']}-cut.png"], 900)
            if not rr.get("ok"):
                continue
            dst = ctx.fdir / f"view-{it['name']}.png"
            shutil.copy(w / f"{it['name']}-cut.png", dst)
            raw = ctx.fdir / f"view-{it['name']}-raw.jpg"
            small_jpg(src, raw, 1024)

            def f(st, o, it=it, dst=dst, raw=raw):
                st.setdefault("items", {}).setdefault(it["_view"], []).append(
                    {"n": it["_n"], "file": ctx.rel(dst), "raw": ctx.rel(raw), "seed": it["seed"],
                     "text": text, "at": int(time.time())})
                st.setdefault("pick", {})[it["_view"]] = it["_n"]
            ctx.update("views", f)
        if not r.get("ok"):
            raise ForgeError(f"нарисованы не все ракурсы: {r.get('error', '')[:200]}")
    finally:
        shutil.rmtree(w, ignore_errors=True)


def view_refs(ctx: Ctx) -> dict:
    st = ctx.stage("views")
    refs = {}
    for v in VIEWS:
        items = st.get("items", {}).get(v, [])
        n = st.get("pick", {}).get(v)
        it = next((x for x in items if x["n"] == n), items[-1] if items else None)
        if not it:
            raise ForgeError(f"нет ракурса «{VIEW_NAMES[v]}»")
        refs[v] = ctx.dir / it["file"]
    return refs


def score_item(ctx: Ctx, glb: Path, base: str, refs: dict, frame: Path | None = None) -> dict:
    """Снимки и сравнение; frame — общий кадр (доводка), без него — свой у каждого варианта формы."""
    shots = ctx.fdir / base
    render(glb, shots, frame=frame or shots / "frame.json")
    iou = compare(refs, shots, shots / "sheet.jpg", frame or shots / "frame.json")
    small_jpg(shots / "persp.png", shots / "persp.jpg", 512)
    return {"shots": ctx.rel(shots), "iou": iou}


def run_shape(ctx: Ctx, job: dict):
    need("mv")
    refs = view_refs(ctx)
    st = ctx.stage("shape")
    n0 = next_n(st)
    seeds = [7 + 101 * (n0 + k) for k in range(int(job.get("count") or SHAPE_SEEDS))]
    w = Path(tempfile.mkdtemp(prefix="forge-shape-", dir=ctx.fdir))
    try:
        args = []
        for v, path in refs.items():
            shutil.copy(path, w / f"{v}.png")
            args.append(f"{VIEWS[v][2]}={v}.png")
        ctx.step("shape", f"Строю форму по ракурсам: {len(seeds)} варианта")
        got = []
        r = jrun(["gpu", str(w), "shape", ".", ",".join(map(str, seeds)), *args], 2400,
                 lambda j: (got.append(j["progress"]), ctx.step("shape", f"Построено {len(got)} из {len(seeds)}")))
        if not r.get("ok"):
            raise ForgeError(r.get("error") or "форма не построилась")
        best = None
        for k, seed in enumerate(seeds):
            src = w / f"shape-{seed}.glb"
            if not src.exists():
                continue
            n = n0 + k
            ctx.step("shape", f"Сравниваю вариант {n} с ракурсами")
            dst = ctx.fdir / f"shape-{n}.glb"
            shutil.copy(src, dst)
            sc = score_item(ctx, dst, f"shape-{n}", refs)
            item = {"n": n, "file": ctx.rel(dst), "seed": seed, **sc, "at": int(time.time())}
            add_item(ctx, "shape", item, pick=False)
            if not best or sc["iou"]["mean"] > best[1]:
                best = (n, sc["iou"]["mean"])
        if not best:
            raise ForgeError("ни один вариант формы не получился")
        ctx.update("shape", lambda st, o: st.update(pick=best[0]))
    finally:
        shutil.rmtree(w, ignore_errors=True)


# --- доводка: осмотр → список ошибок → агент на каждую ошибку в своей зоне → сборка → снова осмотр ----------

REFINE_SIZE = 1024  # снимки доводки крупнее: агенты смотрят на места вблизи
REFINE_ISSUES = int(os.environ.get("M3D_FORGE_ISSUES", "4"))  # мест за круг
FIX_TRIES = 3  # попыток кода у агента на одно место

COORDS = """Coordinate system (glTF): Y is up, the object's front faces +Z, X points to the viewer's right when the
viewer stands in front of the object. The model fits in a cube of ±1 (largest dimension = 2 units).
Views: front = camera on +Z; right = camera on +X (image left = object front +Z); back = camera on -Z;
left = camera on -X (image right = object front +Z). All views are orthographic with one shared scale.
A faint grid with labels (X/Y/Z values) is drawn over every view: read coordinates from it. A point seen at
(X, Y) in the front view and at (Z, Y) in a side view is the 3D point (X, Y, Z)."""

INSPECT_SYSTEM = f"""You are the lead sculptor checking a 3D model meant for FDM 3D printing against its goal.
You do not edit anything yourself: you look carefully, say what is wrong and where, and other sculptors fix
each place separately, one sculptor per place.

{COORDS}

The goal is the original picture. The reference views were drawn from it by an image model: use them to
understand the sides the picture does not show, but they may contradict each other and the picture in
details — the picture wins. Never chase small outline differences between the model and a reference view:
the model is printed in one colour, so colours, paint, labels and patterns of the picture (black eye
patches, a printed label) are not shape — ignore them unless they are raised or sunken. Look for real
defects a person would notice:
- missing or broken parts (an ear, a bottle neck, a hand), wrong proportions or placement of a part;
- shape damage: flat cut walls, stair steps, slabs, smeared or melted detail, lumps, spikes, holes;
- detail that the picture clearly shows but the model lost (a face, folds, fingers);
- printability: pieces thinner than ~0.012, floating bits, an unstable base.

Each issue must be local: one part or one area, with a sphere (center, radius) in model coordinates that
covers the whole place to change plus a small margin (radius usually 0.08–0.4). Spheres of different issues
should not overlap much. Order issues by importance; give at most {{n}} of them — only real ones.
Learn from the history: if an approach failed or made a place worse, describe the place differently or skip it.

If the last round's result is shown next to the state before it, judge it first: compared to the picture,
is the model after the round better, worse or the same? Look at the whole model, not only the edited places —
"worse" rolls the round back.

If nothing important is left, set done = true and give no issues. Text fields — in Russian."""

INSPECT_SCHEMA = {
    "type": "object",
    "properties": {
        "last_round": {"type": "string", "enum": ["first", "better", "same", "worse"],
                       "description": "итог прошлого круга по сравнению с состоянием до него; first — круга ещё не было"},
        "assessment": {"type": "string", "description": "что сейчас главное не так, 1–3 предложения"},
        "done": {"type": "boolean"},
        "issues": {"type": "array", "maxItems": 6, "items": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "коротко, 2–5 слов: «нет ушей», «горлышко короткое»"},
                "part": {"type": "string", "description": "часть предмета: голова, правая лапа, бутылка…"},
                "problem": {"type": "string", "description": "что не так и как должно быть по картинке, подробно"},
                "center": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3},
                "radius": {"type": "number"},
            },
            "required": ["title", "part", "problem", "center", "radius"]}},
    },
    "required": ["last_round", "assessment", "done", "issues"],
}

FIX_SYSTEM = f"""You are a careful 3D sculptor. You fix ONE defect of a solid meant for FDM 3D printing by editing
its signed distance field (SDF) with numpy code. The lead sculptor found the defect and marked a sphere
around it; your edit only acts inside that sphere: outside it the field is restored automatically with a soft
edge, so you cannot damage the rest of the model — and you cannot change anything outside the sphere either.

{COORDS}

You write a Python function `edit(sdf, G)` that returns the new SDF array (same shape, float32; negative inside).
G gives you: G.X, G.Y, G.Z (broadcastable coordinate grids), G.p (voxel size ~0.01), G.np, G.ndimage, G.math,
  G.sstep(e0, e1, x) smoothstep; G.smin(a, b, k) smooth union; G.smax(a, b, k) smooth intersection
  (subtract b: G.smax(sdf, -b, k)); G.blend(a, b, w) per-voxel mix (w 0..1);
  primitives returning SDF arrays: G.sphere(c, r), G.ellipsoid(c, (rx, ry, rz)), G.capsule(a, b, r, r2=None),
  G.box(c, half, r=0), G.cylinder(a, b, r), G.plane(n, d0) (outside where n·x > d0);
  G.smooth(s, sigma_vox=1.5, mask=None); G.warp(s, mask, dx, dy, dz) move a softly-masked region;
  G.scale_region(s, mask, center, k) grow/shrink a region; G.redistance(s) restore a proper distance field
  after warps/scales; G.bounds(s=None) -> [[xmin,ymin,zmin],[xmax,ymax,zmax]] of the solid.

How to work:
- Read positions and sizes off the gridded close-ups in all views before writing code; place parts in 3D
  from two views (front gives X and Y, a side gives Z and Y).
- Build missing parts from primitives joined with smooth unions (k 0.01–0.04), so junctions look moulded.
  Remove material with G.smax(sdf, -primitive, k). Reshape with warp/scale_region under a soft mask.
- Keep what is already right inside the sphere; never blur large areas; no hard np.where switches.
- For printing: nothing thinner than 0.012 units, every new part attached to the body (pieces smaller than
  ~2% of the model are deleted when meshing).
- Code must be fast (whole-grid numpy, no Python loops over voxels) and must not read or write files.

After your code is applied you will see the place before and after next to the reference and decide:
accept it, try again with new code (applied to the original field, not on top of the previous try), or give up
if you cannot make it better — giving up is better than leaving the place worse. Text fields — in Russian."""

FIX_SCHEMA = {
    "type": "object",
    "properties": {
        "look": {"type": "string", "description": "что видно в этом месте сейчас (после попытки — стало ли лучше и чем)"},
        "accept": {"type": "boolean", "description": "попытка удалась, оставить её (в первом ответе — false)"},
        "give_up": {"type": "boolean", "description": "лучше не сделать — оставить место как было"},
        "radius": {"type": "number", "description": "радиус шара правки; можно чуть больше предложенного, не больше 0.6"},
        "notes": {"type": "string", "description": "одна короткая фраза для человека: что сделал с моделью"},
        "code": {"type": "string", "description": "def edit(sdf, G): ...  (пусто, если accept или give_up)"},
    },
    "required": ["look", "accept", "give_up", "radius", "notes", "code"],
}

# горизонтальная ось снимка: какая координата и с каким знаком растёт вправо
VIEW_AXIS = {"front": ("X", 1), "right": ("Z", -1), "back": ("X", -1), "left": ("Z", 1)}


def load_frame(frame: Path) -> dict:
    return json.loads(frame.read_text()) if frame.exists() else {}


def to_px(fr: dict, v: str, P, S: int):
    """Точка модели (x, y, z) → пиксель на снимке вида v размером S (кадр из frame.json доводки)."""
    a = math.radians(VIEWS[v][0])
    cx, cy, cz = fr["center"]  # координаты Blender: X, -Z glTF, Y glTF
    k = S / fr["ortho"]
    u = P[0] * math.cos(a) - P[2] * math.sin(a)
    uc = cx * math.cos(a) + cy * math.sin(a)
    return S / 2 + (u - uc) * k, S / 2 - (P[1] - cz) * k


def ref_canvas(ref_path: Path, S: int, fr: dict, v: str):
    """Ракурс, поставленный в кадр модели так же, как при сравнении (frame["place"])."""
    from PIL import Image
    ref = Image.open(ref_path).convert("RGBA")
    bb = ref.getchannel("A").point(lambda x: 255 if x > 127 else 0).getbbox() or (0, 0, *ref.size)
    ref = ref.crop(bb)
    q = S / fr.get("place_size", 512)
    x0, y0, x1, y1 = [c * q for c in fr["place"][v]]
    h = max(1, round(y1 - y0))
    w = max(1, round(ref.width * h / ref.height))
    ref = ref.resize((w, h), Image.LANCZOS)
    canvas = Image.new("RGBA", (S, S), (255, 255, 255, 255))
    canvas.alpha_composite(ref, (round((x0 + x1) / 2 - w / 2), round(y0)))
    return canvas.convert("RGB")


def on_white(path: Path):
    from PIL import Image
    im = Image.open(path).convert("RGBA")
    bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
    bg.alpha_composite(im)
    return bg.convert("RGB")


def font(size: int):
    from PIL import ImageFont
    try:
        return ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default()


def draw_grid(im, v: str, fr: dict, box=None, issues=()):
    """Сетка координат с подписями по краю box (весь кадр — линии через 0.25, подписи через 0.5;
    вблизи — через 0.1) и кружки мест правки с номерами."""
    from PIL import ImageDraw
    S = im.width
    d = ImageDraw.Draw(im)
    x0, y0, x1, y1 = box or (0, 0, S, S)
    k = S / fr["ortho"]
    w = (x1 - x0) / k
    step, every = (0.25, 2) if w > 0.8 else (0.1, 2) if w > 0.45 else (0.1, 1)
    fs = max(11, round((x1 - x0) / 40))
    fnt = font(fs)
    name, sg = VIEW_AXIS[v]
    for i in range(-30, 31):
        t = round(i * step, 2)
        P = {"X": (t, 0, 0), "Z": (0, 0, t)}[name]
        px = to_px(fr, v, P, S)[0]
        if x0 <= px <= x1:
            d.line([(px, y0), (px, y1)], fill=(170, 200, 235) if t else (110, 150, 220), width=1)
            if i % every == 0:
                d.text((px + 2, y0 + 1), f"{name}{t:+g}", fill=(60, 90, 170), font=fnt)
        py = to_px(fr, v, (0, t, 0), S)[1]
        if y0 <= py <= y1:
            d.line([(x0, py), (x1, py)], fill=(170, 200, 235) if t else (110, 150, 220), width=1)
            if i % every == 0:
                d.text((x0 + 2, py + 1), f"Y{t:+g}", fill=(60, 90, 170), font=fnt)
    for j, it in enumerate(issues, 1):
        cx, cy = to_px(fr, v, it["center"], S)
        r = it["radius"] * k
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(220, 50, 50), width=max(2, S // 400))
        if len(issues) > 1:
            d.text((cx + r * 0.72, cy - r * 0.72 - fs), str(j), fill=(220, 50, 50), font=fnt)
    return im


def view_pairs(ctx: Ctx, refs: dict, cols: list, frame: Path, out: Path, issues=()) -> list:
    """По картинке на вид: ракурс | снимки моделей (cols — [(подпись, каталог снимков)]), с сеткой.
    Пишет out/<вид>.jpg и общий out/sheet.jpg (для экрана «Сравнить»)."""
    from PIL import Image, ImageDraw
    fr = load_frame(frame)
    out.mkdir(parents=True, exist_ok=True)
    T = 640
    files, rows = [], []
    for v in VIEWS:
        tiles = [("ракурс", ref_canvas(refs[v], REFINE_SIZE, fr, v))]
        tiles += [(cap, on_white(ctx.dir / sh / f"{v}.png")) for cap, sh in cols]
        row = Image.new("RGB", (T * len(tiles), T + 26), "white")
        d = ImageDraw.Draw(row)
        for i, (cap, im) in enumerate(tiles):
            im = draw_grid(im, v, fr, issues=issues if i else ())
            row.paste(im.resize((T, T), Image.LANCZOS), (i * T, 26))
            d.text((i * T + 8, 3), f"{VIEW_NAMES[v]} — {cap}", fill=(0, 0, 0), font=font(16))
        dst = out / f"{v}.jpg"
        row.save(dst, quality=85)
        files.append(dst)
        rows.append(row)
    sheet = Image.new("RGB", (rows[0].width, sum(r.height for r in rows)), "white")
    y = 0
    for r in rows:
        sheet.paste(r, (0, y))
        y += r.height
    sheet.thumbnail((1600, 3200))
    sheet.save(out / "sheet.jpg", quality=85)
    return files


def crops(ctx: Ctx, refs: dict, cols: list, frame: Path, issue: dict, dst: Path) -> Path:
    """Место правки вблизи: строка на вид, колонки — ракурс и снимки моделей, сетка и кружок места."""
    from PIL import Image, ImageDraw
    fr = load_frame(frame)
    S, T = REFINE_SIZE, 380
    half = max(issue["radius"] * 1.7, 0.18) * S / fr["ortho"]
    rows = []
    for v in VIEWS:
        cx, cy = to_px(fr, v, issue["center"], S)
        box = (max(0, round(cx - half)), max(0, round(cy - half)), min(S, round(cx + half)), min(S, round(cy + half)))
        tiles = [ref_canvas(refs[v], S, fr, v)] + [on_white(ctx.dir / sh / f"{v}.png") for _, sh in cols]
        row = Image.new("RGB", (T * len(tiles), T + 20), "white")
        d = ImageDraw.Draw(row)
        for i, im in enumerate(tiles):
            im = draw_grid(im, v, fr, box, [issue]).crop(box)
            q = T / max(im.size)
            im = im.resize((max(1, round(im.width * q)), max(1, round(im.height * q))), Image.LANCZOS)
            row.paste(im, (i * T, 20))
            d.text((i * T + 6, 2), f"{VIEW_NAMES[v]} — {(['ракурс'] + [c for c, _ in cols])[i]}", fill=(0, 0, 0), font=font(14))
        rows.append(row)
    sheet = Image.new("RGB", (rows[0].width, sum(r.height for r in rows)), "white")
    y = 0
    for r in rows:
        sheet.paste(r, (0, y))
        y += r.height
    sheet.save(dst, quality=88)
    return dst


def shoot(ctx: Ctx, glb: Path, shots: Path, frame: Path):
    """Снимки доводки в общем кадре + persp.jpg для списка шагов."""
    render(glb, shots, REFINE_SIZE, frame=frame)
    small_jpg(shots / "persp.png", shots / "persp.jpg", 768)


class Status:
    """Строка шага из нескольких агентов сразу: «Шаг 3: уши — пробую 2-й раз; горлышко — готово»."""

    def __init__(self, ctx: Ctx, n: int):
        import threading
        self.ctx, self.n, self.parts, self.mx = ctx, n, {}, threading.Lock()

    def set(self, key: str, text: str):
        with self.mx:
            self.parts[key] = text
            line = "; ".join(f"{k} — {t}" for k, t in self.parts.items())
        self.ctx.step("refine", f"Шаг {self.n}: {line}")


def fix_issue(ctx: Ctx, rdir: Path, wdir: Path, base: dict, refs: dict, photo: Path, frame: Path,
              issue: dict, i: int, status: Status, desc: str) -> dict:
    """Один агент — одно место: код → применить в шаре → посмотреть рядом с прежним → принять/ещё раз/сдаться."""
    title = issue["title"]
    res = {**issue, "status": "rejected", "tries": 0, "notes": ""}
    radius = float(issue["radius"])
    before = crops(ctx, refs, [("сейчас", base["shots"])], frame, issue, wdir / f"i{i}-before.jpg")
    intro = [img(photo), {"type": "text", "text": "The original picture (the goal)."},
             img(ctx.dir / base["shots"] / "persp.jpg"), {"type": "text", "text": "The whole model now, from the front-right above."},
             img(before), {"type": "text", "text": "The place to fix, close up. Rows: front, right, back, left views; columns: "
                           "reference view, the model now. Red circle — the sphere where your edit acts."}]
    text = (f"Object: {desc or '—'}\nThe place to fix: {issue['part']} — {title}.\n{issue['problem']}\n"
            f"Sphere of the edit: center {[round(c, 3) for c in issue['center']]}, radius {radius:.3f} "
            f"(you may enlarge it a little, up to 0.6).\n")
    hist, last = "", None
    for t in range(FIX_TRIES + 1):
        if ctx.stage("refine").get("stop"):
            res["notes"] = "остановлено"
            break
        content = list(intro)
        if last:
            content += [img(last["crops"]), {"type": "text", "text": "Your last try, close up. Columns: reference, before, after."},
                        img(last["persp"]), {"type": "text", "text": "The whole model after your last try."}]
        msg = text + hist + ("\nJudge your last try: accept it, write new code (applied to the original field), or give up."
                             if last else "\nWrite the edit.")
        if t == FIX_TRIES and not last:
            break
        if t == FIX_TRIES:
            msg += "\nThis was your last try: accept it or give up (no more code)."
        status.set(title, "смотрю" if not last else "проверяю результат")
        try:
            ans = ask(content + [{"type": "text", "text": msg}], FIX_SCHEMA, FIX_SYSTEM)
        except ForgeError as e:
            res["notes"] = str(e)[:200]
            break
        if last and ans.get("accept"):
            res.update(status="fixed", notes=last["notes"], npz=last["npz"], region=last["region"], look=ans.get("look", ""))
            status.set(title, "готово")
            return res
        if ans.get("give_up") or t == FIX_TRIES or not ans.get("code", "").strip():
            res["notes"] = ans.get("look", "") or "не вышло"
            break
        radius = min(max(float(ans.get("radius") or radius), 0.03), 0.6)
        region = [*map(float, issue["center"]), radius]
        k = t + 1
        res["tries"] = k
        code = wdir / f"i{i}-t{k}.py"
        code.write_text(ans["code"])
        status.set(title, f"правлю, попытка {k}")
        r = jrun(["cpu", str(rdir), "edit", f"s{base['n']}.npz", str(code.relative_to(rdir)),
                  str((wdir / f"i{i}-t{k}.npz").relative_to(rdir)), str((wdir / f"i{i}-t{k}.glb").relative_to(rdir)),
                  "region=" + ",".join(f"{x:.4f}" for x in region)], 900)
        if not r.get("ok"):
            hist += f"\nTry {k} code:\n```python\n{ans['code'][:4000]}\n```\nfailed: {r.get('error')}\n{r.get('trace', '')[-600:]}\n"
            last = None
            continue
        status.set(title, f"снимаю попытку {k}")
        shots = wdir / f"i{i}-t{k}"
        try:
            shoot(ctx, wdir / f"i{i}-t{k}.glb", shots, frame)
        except ForgeError as e:
            hist += f"\nTry {k}: the result could not be rendered ({e}).\n"
            last = None
            continue
        cr = crops(ctx, refs, [("до", base["shots"]), (f"попытка {k}", ctx.rel(shots))], frame,
                   {**issue, "radius": radius}, wdir / f"i{i}-t{k}.jpg")
        hist += (f"\nTry {k} ({ans.get('notes', '')}), code:\n```python\n{ans['code'][:4000]}\n```\n"
                 f"Your view before it: {ans.get('look', '')}\n")
        last = {"crops": cr, "persp": shots / "persp.jpg", "notes": ans.get("notes", ""),
                "npz": str((wdir / f"i{i}-t{k}.npz").relative_to(rdir)), "region": region}
    status.set(title, "оставил как было")
    return res


def run_refine(ctx: Ctx, job: dict):
    from concurrent.futures import ThreadPoolExecutor
    refs = view_refs(ctx)
    o = ctx.load_obj(ctx.oid)
    st = ctx.stage("refine")
    rdir = ctx.fdir / "refine"
    rdir.mkdir(exist_ok=True)
    frame = rdir / "frame.json"
    if not st.get("items"):  # шаг 0 — выбранная форма; SDF считаем один раз
        shape = picked(ctx.stage("shape"))
        if not shape:
            raise ForgeError("нет выбранной формы")
        ctx.step("refine", "Перевожу форму в поле расстояний")
        shutil.copy(ctx.dir / shape["file"], rdir / "s0.glb")
        r = jrun(["cpu", str(rdir), "prep", "s0.glb", "s0.npz", str(SDF_RES)], 900)
        if not r.get("ok"):
            raise ForgeError(r.get("error") or "форма не перевелась в поле")
        r = jrun(["cpu", str(rdir), "mesh", "s0.npz", "s0.glb"], 600)
        if not r.get("ok"):
            raise ForgeError(r.get("error") or "сетка не собралась")
        frame.unlink(missing_ok=True)
        add_item(ctx, "refine", {"n": 0, "file": ctx.rel(rdir / "s0.glb"), "shots": ctx.rel(rdir / "s0"),
                                 "notes": f"исходная форма (вариант {shape['n']})", "at": int(time.time())})
    # кадр и постановка ракурсов — один раз на доводку, по шагу 0
    fr = load_frame(frame)
    if fr.get("place_size") != REFINE_SIZE:
        ctx.step("refine", "Снимаю исходную форму")
        frame.unlink(missing_ok=True)
        shoot(ctx, rdir / "s0.glb", rdir / "s0", frame)
        compare(refs, rdir / "s0", None, frame)
        frame.write_text(json.dumps({**load_frame(frame), "place_size": REFINE_SIZE}))
        view_pairs(ctx, refs, [("модель", ctx.rel(rdir / "s0"))], frame, rdir / "s0")
        for it in ctx.stage("refine").get("items", []):  # старые шаги — в новом кадре, чтобы сравнивать одинаково
            if it.get("file") and it["n"] and (ctx.dir / it["file"]).exists():
                shoot(ctx, ctx.dir / it["file"], rdir / f"s{it['n']}", frame)
    iters = int(job.get("iters") or REFINE_ITERS)
    owner = (job.get("text") or "").strip()
    ctx.update("refine", lambda st, o: (st.update(stop=False, verdict=""),
                                        owner and st.setdefault("asks", []).append({"text": owner, "at": next_n(st)})))
    photo = rdir / "photo.jpg"
    small_jpg(ctx.dir / (o.get("photos") or [o["photo"]])[0], photo, 1024)
    desc = f"{o.get('title', '')}. {(o.get('prompt') or '').strip()}".strip(". ")
    cur = picked(ctx.stage("refine"))  # с чего начинаем: шаг, выбранный человеком
    if cur.get("failed") or not cur.get("file"):
        cur = next(it for it in reversed(ctx.stage("refine")["items"]) if it.get("file") and not it.get("failed"))
    judge = None  # шаг, который ещё никто не оценил (сделан в этом задании)
    empty = 0
    for rnd in range(iters + 1):
        st = ctx.stage("refine")
        if (st.get("stop") or rnd == iters) and not judge:
            break
        n = next_n(st)
        items = st["items"]
        ctx.step("refine", f"Шаг {n}: смотрю, что не так" if not judge else f"Оцениваю шаг {judge['n']} и смотрю дальше")
        # осмотр: если есть свежий шаг — «до | после», иначе одна модель
        if judge:
            prev = next(it for it in items if it["n"] == judge["base"])
            cols = [(f"до (шаг {prev['n']})", prev["shots"]), (f"после (шаг {judge['n']})", judge["shots"])]
        else:
            cols = [(f"модель (шаг {cur['n']})", cur["shots"])]
        tmp = rdir / f"look-{n}"
        pairs = view_pairs(ctx, refs, cols, frame, tmp)
        content = [img(photo), {"type": "text", "text": "The original picture — the goal."}]
        for v, f in zip(VIEWS, pairs):
            content += [img(f)]
        content += [{"type": "text", "text": "Per view: reference view | " + " | ".join(c for c, _ in cols) + " (with grid)."}]
        for cap, sh in cols:
            content += [img(ctx.dir / sh / "persp.jpg"), {"type": "text", "text": f"{cap}: from the front-right above."}]
        lines = []
        for it in items[-10:]:
            if it["n"] == 0:
                continue
            s = f"- step {it['n']} (from step {it.get('base')})" + (" — rolled back as worse" if it.get("rejected") else "")
            for x in it.get("issues", []):
                s += f"\n    · {x.get('part')}: {x.get('title')} — {x.get('status')}" + (f" ({x.get('notes')})" if x.get("notes") else "")
            lines.append(s)
        text = f"Object: {desc or '—'}\n"
        if lines:
            text += "History of rounds (what was found and what happened):\n" + "\n".join(lines) + "\n"
        older = [a["text"] for a in st.get("asks", []) if a["text"] != owner]
        if older:
            text += "\nEarlier requests from the person (keep them satisfied):\n" + "\n".join(f"- {a}" for a in older) + "\n"
        if owner:
            text += f"\nThe person asked for this (Russian, most important — turn it into issues):\n<request>\n{owner}\n</request>\n"
        text += (f"\nJudge step {judge['n']} against step {judge['base']} first." if judge else "\nThere is no round to judge (last_round = first).")
        if rnd == iters or st.get("stop"):
            text += "\nThis is the final check: only judge, give no issues."
        else:
            text += f"\nThen list at most {REFINE_ISSUES} issues of the model {'after the round' if judge else ''} to fix next."
        try:
            ans = ask(content + [{"type": "text", "text": text}], INSPECT_SCHEMA,
                      INSPECT_SYSTEM.replace("{n}", str(REFINE_ISSUES)))
        except ForgeError:
            ans = ask(content + [{"type": "text", "text": text}], INSPECT_SCHEMA, INSPECT_SYSTEM.replace("{n}", str(REFINE_ISSUES)))
        shutil.rmtree(tmp, ignore_errors=True)
        if judge:
            verdict = ans.get("last_round")
            if verdict == "worse":  # откат: дальше от того, что было до круга
                cur = next(it for it in items if it["n"] == judge["base"])
                ctx.update("refine", lambda st, o, j=judge, c=cur: (
                    next(x for x in st["items"] if x["n"] == j["n"]).update(rejected=True, judged="worse"),
                    st.update(pick=c["n"])))
            else:
                ctx.update("refine", lambda st, o, j=judge, v=verdict: next(
                    x for x in st["items"] if x["n"] == j["n"]).update(judged=v))
                cur = judge
            judge = None
        if ans.get("done") or rnd == iters or ctx.stage("refine").get("stop"):
            if ans.get("done"):
                ctx.update("refine", lambda st, o, a=ans: st.update(verdict=a.get("assessment", "")))
            break
        issues = [x for x in ans.get("issues", []) if len(x.get("center", [])) == 3][:REFINE_ISSUES]
        for x in issues:
            x["radius"] = min(max(float(x.get("radius") or 0.15), 0.03), 0.6)
        if not issues:
            break
        owner = ""
        wdir = rdir / f"r{n}"
        wdir.mkdir(exist_ok=True)
        status = Status(ctx, n)
        with ThreadPoolExecutor(len(issues)) as ex:
            done = list(ex.map(lambda a: fix_issue(ctx, rdir, wdir, cur, refs, photo, frame, a[1], a[0], status, desc),
                               enumerate(issues, 1)))
        fixed = [x for x in done if x["status"] == "fixed"]
        summary = [{k: x.get(k) for k in ("title", "part", "problem", "center", "radius", "status", "notes", "tries")}
                   for x in done]
        if not fixed:
            empty += 1
            add_item(ctx, "refine", {"n": n, "failed": True, "file": "", "shots": cur["shots"], "base": cur["n"],
                                     "notes": "ни одно место не удалось поправить", "error": "",
                                     "assessment": ans.get("assessment", ""), "issues": summary,
                                     "at": int(time.time())}, pick=False)
            if empty >= 2:
                break
            continue
        empty = 0
        ctx.step("refine", f"Шаг {n}: собираю {len(fixed)} правк{'у' if len(fixed) == 1 else 'и'}")
        (wdir / "merge.json").write_text(json.dumps([{"npz": x["npz"], "region": x["region"]} for x in fixed]))
        r = jrun(["cpu", str(rdir), "merge", f"s{cur['n']}.npz", str((wdir / "merge.json").relative_to(rdir)),
                  f"s{n}.npz", f"s{n}.glb"], 900)
        if not r.get("ok"):
            raise ForgeError(r.get("error") or "правки не собрались")
        ctx.step("refine", f"Шаг {n}: снимаю")
        shoot(ctx, rdir / f"s{n}.glb", rdir / f"s{n}", frame)
        view_pairs(ctx, refs, [("модель", ctx.rel(rdir / f"s{n}"))], frame, rdir / f"s{n}", fixed)
        item = {"n": n, "file": ctx.rel(rdir / f"s{n}.glb"), "shots": ctx.rel(rdir / f"s{n}"), "base": cur["n"],
                "notes": "; ".join(x["notes"] for x in fixed if x.get("notes")), "assessment": ans.get("assessment", ""),
                "issues": summary, "stats": r.get("stats", {}), "at": int(time.time())}
        add_item(ctx, "refine", item)
        for f in wdir.glob("*.npz"):
            if f.name not in {Path(x["npz"]).name for x in fixed}:
                f.unlink()
        for f in wdir.glob("*.glb"):
            f.unlink()
        judge = item
    for f in rdir.glob("r*/*.npz"):  # правки уже в шагах — поля попыток не нужны
        f.unlink()


RUNNERS = {"cutout": run_cutout, "views": run_views, "shape": run_shape, "refine": run_refine}


def run(ctx: Ctx, job: dict):
    """Задание этапа: этап → working, после — review (или error)."""
    stage = job["stage"]
    ctx.update(stage, lambda st, o: st.update(status="working", step="Начинаю", error=""))
    try:
        RUNNERS[stage](ctx, job)
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        msg = str(e) if isinstance(e, ForgeError) else f"внутренняя ошибка ({type(e).__name__})"
        ctx.update(stage, lambda st, o: st.update(status="error", step="", error=msg[:400]))
        return
    ctx.update(stage, lambda st, o: st.update(status="review", step=""))


def reset_after(o: dict, stage: str):
    """Этап переделывается — всё после него уже не про то: сбрасываем."""
    for s in STAGES[STAGES.index(stage) + 1:]:
        o["forge"]["stages"].pop(s, None)


def new_forge() -> dict:
    return {"stage": "cutout", "stages": {}}
