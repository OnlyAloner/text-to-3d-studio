"""Генерация 3D-модели: Claude пишет код three.js, render.mjs его собирает и снимает.

Шаги одной версии: придумать код → собрать (при ошибке Claude чинит) →
посмотреть на рендеры и поправить → собрать финал. Если правка не собралась,
остаётся первая удачная сборка.
"""
import base64
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODEL = os.environ.get("M3D_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("M3D_EFFORT", "high")
REVIEW = os.environ.get("M3D_REVIEW", "1") == "1"
ROUNDS = int(os.environ.get("M3D_ROUNDS", "3"))  # сколько раз смотреть на снимки и править
VIEWS = [[0.7, 0.35], [0.0, 0.1], [2.4, 0.25], [4.0, 0.3], [0.0, 1.35]]  # азимут, высота; первый — обложка
VIEW_NAMES = "front-right, front, back-left, right-back, top"

SYSTEM = """You are a careful 3D modeller who builds models procedurally with three.js (r186).
The user describes an object in Russian, sometimes with a photo. You write the BODY of a JavaScript
function `(THREE, ctx) => Object3D` that builds the model and ends with `return group;`.
The code runs in a browser page without network; the result is exported to GLB and viewed in an
orbit viewer where people click on surfaces and leave comments pinned to named parts.

Rules for the code:
- Use only THREE core and ctx helpers. No imports, no fetch, no external textures, no DOM except
  ctx.canvasTexture. Deterministic: use ctx.rng(seed) instead of Math.random.
- Y is up. Centre the model near the origin; the largest dimension about 2 units (the viewer
  frames it automatically, but keep proportions true to the real object).
- Build from meaningful parts. Every mesh gets a clear Russian name of the part
  (ctx.mesh('Верхний край', geo, mat)) — people comment on these names. Group repeated details.
- Aim for a faithful, recognisable, good-looking model: correct silhouette and proportions first,
  then characteristic details, then materials (realistic colours, roughness, subtle clearcoat for
  wet/glossy surfaces, opacity for capsules or glass). Avoid visible gaps between parts that should
  touch; avoid z-fighting.
- Organic and anatomical shapes (organs, cells, bones, animals, soft objects): SCULPT them with
  signed distance fields — ctx.sdf primitives combined with smooth blends, carved with subtract/cut,
  then meshed by ctx.sculpt. This gives smooth natural junctions (lobes, poles, borders, notches,
  vessel roots growing out of an organ) instead of lumpy displaced spheres. Build each named part
  as its own sculpt. Use ctx.lathe / ctx.tube / plain geometries for man-made, turned or very thin
  things; many tiny repeated items (granules, cilia) may be cheap instanced spheres/cylinders.
- Materials: MeshStandardMaterial / MeshPhysicalMaterial (ctx.mat). Keep under 300k triangles.
- If something in the description is a section or cut, model the cut surface explicitly.

ctx helpers:
  ctx.mat(color, {roughness, metalness, opacity, clearcoat, clearcoatRoughness, sheen, transmission,
          side, flat, emissive, emissiveIntensity}) -> MeshPhysicalMaterial
  ctx.mesh(name, geometry, material) -> Mesh with name
  ctx.blob(radius=1, detail=6) -> welded icosphere (good base for organic shapes)
  ctx.displace(geometry, (pos: Vector3, normal: Vector3, i) => number | Vector3) -> geometry
          number = offset along the normal, Vector3 = new position; normals recomputed
  ctx.lathe([[radius, y], ...], segments=64) -> LatheGeometry (profile bottom to top)
  ctx.tube(points [[x,y,z]|Vector3...], radius number | (t 0..1) => number, tubular=128, radial=16, closed=false)
  ctx.noise3(x,y,z) simplex noise -1..1;  ctx.fbm(x,y,z, octaves=4);  ctx.rng(seed) -> () => 0..1
  ctx.weld(geometry) -> indexed geometry with merged vertices
  ctx.canvasTexture((ctx2d, size) => {...}, size=512) -> CanvasTexture (sRGB, repeat wrap)
  ctx.BufferGeometryUtils (mergeGeometries, mergeVertices, ...)

SDF sculpting (const S = ctx.sdf; points/sizes are [x,y,z] arrays; a shape is {f(x,y,z), b: bounds}):
  primitives: S.sphere(r, c)  S.ellipsoid([rx,ry,rz], c)  S.box([sx,sy,sz], c, round)
    S.capsule(a, b, r | [ra, rb])  S.cylinder(r, h, c, round) (along Y)  S.torus(R, r, c) (in XZ)
    S.tube(points, r | (t 0..1) => r) — smooth curved vessel/duct/nerve through points
  combine: S.union(a, b, ...)  S.blend(k, a, b, ...) smooth union, k = width of the fillet (0.05–0.3)
    S.subtract(a, b, k=0) carve b out of a  S.intersect(a, b, k=0)
    S.cut(s, normal, offset) keep the side where dot(p, normal) <= offset (a section through an organ)
  transform: S.move(s, offset)  S.rotate(s, [rx,ry,rz], pivot)  S.scale(s, k | [sx,sy,sz])
    S.mirror(s, 'x') symmetric copy of the +x half  S.shell(s, thickness) hollow wall/membrane
    S.inflate(s, r)  S.displace(s, (x,y,z) => offset, maxAmp)  S.noise(s, amp=0.02, freq=4, octaves=3, seed)
  mesh: ctx.sculpt(shape, {res=128, color, bounds}) -> smooth BufferGeometry with normals.
    res = grid cells along the longest side (40–220); raise it for small features, keep total
    triangles under the budget (a sculpt at res 128 is ~50–150k triangles). Features thinner than
    ~2 cells vanish — model tiny details separately.
    color(x, y, z, nx, ny, nz) -> hex | '#rrggbb' | [r,g,b] 0..1 paints vertex colours (mottling,
    gradients, zones; you may call other shapes' .f(x,y,z) to colour regions); then use
    ctx.mat(0xffffff, {vertexColors: true, ...}).
  Example: const S = ctx.sdf;
    const body = S.noise(S.blend(0.2, S.ellipsoid([0.9,0.5,0.4]), S.ellipsoid([0.4,0.35,0.3], [0.6,0.25,0])), 0.01, 5);
    const organ = S.subtract(body, S.ellipsoid([0.15,0.1,0.3], [0,0,0.4]), 0.05);  // notch
    group.add(ctx.mesh('Тело органа', ctx.sculpt(organ, {res: 150}), ctx.mat(0x8b2e3c, {roughness: 0.45, clearcoat: 0.3})));

Texts for people (title, summary, changes) are in Russian, plain and short, addressed to a
non-technical person; no code words in them."""

GEN_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "короткое название объекта, 1-4 слова"},
        "summary": {"type": "string", "description": "1-2 предложения: что построено и из каких частей"},
        "code": {"type": "string", "description": "тело функции (THREE, ctx), заканчивается return"},
    },
    "required": ["title", "summary", "code"],
}
FIX_SCHEMA = {
    "type": "object",
    "properties": {"code": {"type": "string"}},
    "required": ["code"],
}
REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "changes": {"type": "string", "description": "что изменено в модели, одно короткое предложение о самой модели (не о себе и не о снимках); пусто, если ничего"},
        "code": {"type": "string"},
    },
    "required": ["changes", "code"],
}


class GenError(Exception):
    pass


def _img_block(path: Path) -> dict:
    mt = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    return {"type": "image", "source": {"type": "base64", "media_type": mt,
                                        "data": base64.b64encode(path.read_bytes()).decode()}}


def ask(content: list, schema: dict, timeout: int = 900, effort: str = EFFORT) -> dict:
    """Один вызов claude -p с картинками; ответ — по JSON-схеме."""
    msg = {"type": "user", "message": {"role": "user", "content": content}}
    cmd = ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
           "--strict-mcp-config", "--setting-sources", "", "--tools", "", "--no-session-persistence",
           "--model", MODEL, "--effort", effort, "--system-prompt", SYSTEM,
           "--json-schema", json.dumps(schema)]
    # Свой пустой CLAUDE_CONFIG_DIR: иначе CLI подложит модели почту и CLAUDE.md хозяина.
    with tempfile.TemporaryDirectory(prefix="m3d-") as cwd:
        env = {**os.environ, "CLAUDE_CONFIG_DIR": os.path.join(cwd, ".claude")}
        try:
            p = subprocess.run(cmd, input=json.dumps(msg) + "\n", capture_output=True, text=True,
                               timeout=timeout, cwd=cwd, env=env)
        except subprocess.TimeoutExpired as e:
            raise GenError("модель думала слишком долго") from e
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
        raise GenError(f"модель не ответила: {str(detail)[:300]}")
    return result["structured_output"]


def render(code: str, out: Path) -> dict:
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(code)
    try:
        return render_file(Path(f.name), out)
    finally:
        os.unlink(f.name)


def render_file(src: Path, out: Path) -> dict:
    """Код (.js) — собрать в GLB и снять; готовый .glb — только снять ракурсы."""
    try:
        p = subprocess.run(["node", str(ROOT / "render" / "render.mjs"), str(src), str(out), json.dumps(VIEWS)],
                           capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "сборка зависла дольше 3 минут"}
    lines = [l for l in p.stdout.splitlines() if l.startswith("{")]
    if not lines:
        return {"ok": False, "error": (p.stderr or "рендер упал без вывода")[-800:]}
    return json.loads(lines[-1])


def _build(code: str, out: Path, request: list, step) -> tuple[str, dict]:
    """Собрать код; при ошибке дать модели две попытки починить."""
    for attempt in range(3):
        if out.exists():
            shutil.rmtree(out)
        res = render(code, out)
        if res.get("ok"):
            return code, res
        if attempt == 2:
            raise GenError(f"модель не собралась: {res.get('error', '')[:300]}")
        step(f"Чиню сборку (попытка {attempt + 1})")
        fix = ask(request + [{"type": "text", "text":
            f"Your code:\n```js\n{code}\n```\nfailed with:\n{res.get('error')}\n"
            "Fix it and return the full corrected function body."}], FIX_SCHEMA)
        code = fix["code"]
    raise AssertionError


BRIEF = ("Do not over-plan: decide the main changes briefly (a short list), then write the full code. "
         "Do the most important fixes now; the person can refine further in the next version.")


def make_version(work: Path, request: list, step) -> dict:
    """request — блоки запроса (текст и фото). Возвращает данные версии; файлы — в work/."""
    step("Придумываю форму")
    try:
        first = ask(request, GEN_SCHEMA)
    except GenError as e:
        # Большая переделка (много правок сразу) на high уходит в раздумья до лимита вывода и
        # не доходит до кода. Тогда коротко: low и просьба взять главное, остальное — следующей версией.
        if "долго" not in str(e):
            raise
        step("Запрос большой — беру главное")
        first = ask(request + [{"type": "text", "text": BRIEF}], GEN_SCHEMA, effort="low")
    step("Собираю модель")
    code, res = _build(first["code"], work / "a", request, step)
    final, changes = work / "a", []
    has_photo = any(b.get("type") == "image" for b in request)
    for r in range(ROUNDS if REVIEW else 0):
        step("Смотрю со всех сторон и поправляю" + (f" (круг {r + 1})" if r else ""))
        views = [_img_block(final / f"view-{i}.jpg") for i in range(len(VIEWS))]
        st = res.get("stats", {})
        try:
            rv = ask(request + [{"type": "text", "text":
                f"Your code:\n```js\n{code}\n```\nIt built {st.get('meshes')} meshes, {st.get('tris')} triangles, "
                f"size {st.get('size')}. Here are renders of the result ({VIEW_NAMES}). "
                + ("Compare them carefully with the reference photo(s) at the top and with the request. "
                   if has_photo else "Compare them carefully with the request and with how the real object looks. ")
                + "Be a strict expert (an anatomy professor for anatomical objects). List to yourself the "
                "biggest differences first: overall shape and proportions, silhouette from each side, missing "
                "or misplaced characteristic parts, lumpy or unnatural surfaces (re-sculpt them with ctx.sdf "
                "blends), gaps, colours and materials. Fix the most important ones in the code. Keep part names "
                "unless a part was wrong. If the model is already faithful, return the same code with empty "
                "changes."}] + views, REVIEW_SCHEMA)
        except GenError:
            break  # правка не удалась — остаётся последняя сборка
        if rv["code"].strip() == code.strip():
            break
        step("Собираю поправленную модель")
        try:
            code2, res2 = _build(rv["code"], work / f"r{r}", request, step)
        except GenError:
            break
        code, res, final = code2, res2, work / f"r{r}"
        if rv.get("changes"):
            changes.append(rv["changes"].strip())
    # Человеку — главная правка первого круга, остальные круги — шлифовка.
    return {"title": first["title"], "summary": first["summary"], "changes": changes[0] if changes else "",
            "code": code, "stats": res.get("stats", {}), "dir": final}


NEURAL = ROOT / "neural" / "run.sh"
GPU_TRIES, GPU_WAIT = 6, 100  # попыток при занятой видеокарте и пауза между ними, с


def photo_ready() -> bool:
    """Режим «по фото» включён, когда образ собран и проверен (метка neural/.ready)."""
    return NEURAL.exists() and (ROOT / "neural" / ".ready").exists()


def make_photo_version(work: Path, photo: Path, seed: int, step) -> dict:
    """Режим «по фото»: нейросеть на видеокарте строит модель с текстурой, потом снимаем ракурсы."""
    out = work / "a"
    out.mkdir(parents=True, exist_ok=True)
    # Видеокарту делит голос покера: если памяти не хватило, ждём и пробуем снова (до ~10 мин).
    for attempt in range(GPU_TRIES):
        step("Строю модель по фото" if not attempt else "Жду, пока освободится видеокарта")
        try:
            p = subprocess.run([str(NEURAL), str(photo), str(out), str(seed)], capture_output=True, text=True,
                               timeout=1800)
        except subprocess.TimeoutExpired as e:
            raise GenError("нейросеть думала дольше получаса") from e
        lines = [l for l in p.stdout.splitlines() if l.startswith("{")]
        res = json.loads(lines[-1]) if lines else {"ok": False}
        if res.get("code") != "gpu_busy" or attempt == GPU_TRIES - 1:
            break
        time.sleep(GPU_WAIT)
    if not res.get("ok") or not (out / "model.glb").exists():
        raise GenError(res.get("error") or "нейросеть не справилась с этим фото")
    step("Снимаю со всех сторон")
    shot = render_file(out / "model.glb", out)
    if not shot.get("ok"):
        raise GenError(f"модель не открылась: {shot.get('error', '')[:300]}")
    return {"title": "Объект по фото", "summary": "Построено нейросетью Hunyuan3D по фото: форма и окраска взяты с фотографии, обратная сторона дорисована.",
            "changes": "", "code": "", "stats": shot.get("stats", {}), "dir": out}
