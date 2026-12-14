"""3d.onlyalonery.uz — кабинет 3D-объектов: вход по логину, генерация, комментарии точками.

python3 server.py                     — сервер (порт M3D_PORT, 8811)
python3 server.py adduser LOGIN "Имя" — завести/сменить пароль (пароль со stdin)
python3 server.py job ID / cut ID N   — генерация / распил одного объекта (сервер зовёт их через systemd-run)
Каждый видит только свои объекты (поле by); "admin": true в users.json — видит все.
"""
import base64
import fcntl
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import shutil
import statistics
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import forge
import gen

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("M3D_DATA") or ROOT / "data")
OBJ = DATA / "objects"
USERS = DATA / "users.json"
SESSIONS = DATA / "sessions.json"
STATIC = ROOT / "static"
VENDOR = ROOT / "node_modules" / "three"
PORT = int(os.environ.get("M3D_PORT", "8811"))
COOKIE = "m3d"
SESSION_DAYS = 60
MAX_BODY = 20 * 1024 * 1024
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
         ".jpg": "image/jpeg", ".glb": "model/gltf-binary", ".json": "application/json",
         ".mp4": "video/mp4", ".webmanifest": "application/manifest+json", ".zip": "application/zip",
         ".stl": "model/stl"}
CUT_PY = ROOT / ".venv" / "bin" / "python"  # распил для печати: trimesh, manifold3d, scipy, scikit-image
PRINTERS = {"bambu": [256, 256, 256], "bambu-mini": [180, 180, 180], "ender3": [220, 220, 250],
            "prusa": [250, 210, 220], "neptune": [225, 225, 265]}
A1 = os.environ.get("M3D_A1", "http://127.0.0.1:8814")  # интегратор с Bambu A1 хозяина (~/a1)
JOB_KEYS = ("status", "step", "error", "note", "percent", "remaining_min", "paused", "minutes", "grams", "warning")



class Lock:
    """Замок на данные: между потоками сервера и с процессами генерации и распила (flock на data/.lock)."""

    def __init__(self):
        self.rl, self.depth, self.fd = threading.RLock(), 0, None

    def __enter__(self):
        self.rl.acquire()
        if not self.depth:
            DATA.mkdir(parents=True, exist_ok=True)
            self.fd = os.open(DATA / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(self.fd, fcntl.LOCK_EX)
        self.depth += 1

    def __exit__(self, *exc):
        self.depth -= 1
        if not self.depth:
            os.close(self.fd)  # закрытие снимает flock
        self.rl.release()


lock = Lock()
kick = threading.Event()  # будит планировщик: новое задание в очереди
queued_now = 0  # для /healthz


# --- хранилище ---------------------------------------------------------------

def jload(p: Path, default):
    try:
        return json.loads(p.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def jsave(p: Path, data):
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    tmp.replace(p)


def now() -> int:
    return int(time.time())


def obj_path(oid: str) -> Path:
    if not re.fullmatch(r"[a-z0-9]{10}", oid or ""):
        raise KeyError(oid)
    return OBJ / oid


def load_obj(oid: str) -> dict:
    d = jload(obj_path(oid) / "obj.json", None)
    if d is None:
        raise KeyError(oid)
    return d


def save_obj(o: dict):
    jsave(obj_path(o["id"]) / "obj.json", o)


def visible(u: dict, o: dict) -> bool:
    """Объект видит его автор; админ (флаг admin в users.json) видит все."""
    return bool(u.get("admin")) or o.get("by") == u["login"]


def load_own(oid: str, u: dict) -> dict:
    o = load_obj(oid)
    if not visible(u, o):
        raise KeyError(oid)
    return o


def public(o: dict) -> dict:
    out = {k: v for k, v in o.items() if k not in ("requests", "marks")}
    out["versions"] = [{k: v for k, v in ver.items() if k != "code"} for ver in o["versions"]]
    if o.get("status") == "working":
        out["eta"] = eta(o)
    return out


# --- сколько ещё ждать ------------------------------------------------------------

# Этап по тексту шага gen.py; от первого входа в этап до конца версии обычно проходит одно и то же время.
PHASES = (("wait", "Жду"), ("shoot", "Снимаю"), ("photo", "по фото"), ("rebuild", "поправленную"),
          ("review", "Смотрю"), ("build", "Собираю"), ("build", "Чиню"), ("think", "Придумываю"))
# Пока своей истории мало: сколько секунд остаётся от входа в этап.
REST_DEFAULT = {"code": {"start": 600, "think": 590, "build": 420, "review": 330, "rebuild": 150},
                "photo": {"start": 300, "photo": 290, "wait": 400, "shoot": 40}}
_rest_cache: dict = {"t": 0, "rest": {}}


def phase_of(step: str) -> str:
    return next((k for k, w in PHASES if w in step), "start")


def rest_table() -> dict:
    """Медиана «сколько оставалось от входа в этап» по последним версиям с засечками, по режимам."""
    if time.time() - _rest_cache["t"] < 120:
        return _rest_cache["rest"]
    runs: dict[str, list] = {}
    for f in OBJ.glob("*/obj.json"):
        o = jload(f, {})
        for v in o.get("versions", []):
            if (tm := v.get("timing")) and tm.get("sec"):
                runs.setdefault("photo" if o.get("mode") == "photo" else "code", []).append((v["created"], tm))
    rest = {}
    for mode, rs in runs.items():
        rs = [tm for _, tm in sorted(rs, key=lambda r: r[0])[-30:]]
        if len(rs) < 3:
            continue
        acc: dict[str, list] = {"start": [tm["sec"] for tm in rs]}
        for tm in rs:
            seen = set()
            for name, at in tm.get("steps", []):
                if (ph := phase_of(name)) not in seen:
                    seen.add(ph)
                    acc.setdefault(ph, []).append(tm["sec"] - at)
        rest[mode] = {ph: statistics.median(xs) for ph, xs in acc.items() if len(xs) >= 3}
    _rest_cache.update(t=time.time(), rest=rest)
    return rest


def eta(o: dict) -> int:
    """Примерно сколько секунд осталось генерации, которая идёт сейчас; 0 — уже дольше обычного."""
    mode = "photo" if o.get("mode") == "photo" else "code"
    marks = o.get("marks") or []
    ph = phase_of(marks[-1][0]) if marks else "start"
    since = next((at for name, at in marks if phase_of(name) == ph), 0)
    rest = rest_table().get(mode, {}).get(ph) or REST_DEFAULT[mode].get(ph) or REST_DEFAULT[mode]["start"]
    started = o.get("marks_t0") or o.get("started") or time.time()
    left = rest - (time.time() - started - since)
    return int(left) if left > 30 else 0


# --- пароли и сессии ------------------------------------------------------------

def hash_pw(pw: str, salt: bytes) -> str:
    return hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1).hex()


def check_pw(login: str, pw: str) -> dict | None:
    u = jload(USERS, {}).get(login)
    if not u:
        hash_pw(pw, b"x" * 16)  # одинаковое время на несуществующего
        return None
    return u if hmac.compare_digest(hash_pw(pw, bytes.fromhex(u["salt"])), u["hash"]) else None


fails: dict[str, list[float]] = {}


def too_many(ip: str) -> bool:
    t = time.time()
    fails[ip] = [x for x in fails.get(ip, []) if t - x < 600]
    return len(fails[ip]) >= 8


# --- очередь генерации ------------------------------------------------------------

def set_status(oid: str, **kw):
    with lock:
        o = load_obj(oid)
        o.update(kw)
        save_obj(o)


def request_blocks(o: dict, job: dict) -> list:
    """Запрос к модели: исходное описание, фото и (для переделки) прошлый код и комментарии."""
    d = obj_path(o["id"])
    blocks = []
    first = o["requests"][0]
    first_photos = photos_of(first)
    blocks += [gen._img_block(d / fn) for fn in first_photos]
    text = f"Object description from the person (Russian):\n<description>\n{first['text']}\n</description>"
    if len(first_photos) == 1:
        text += "\nThe photo above is the person's reference for this object."
    elif first_photos:
        text += (f"\nThe {len(first_photos)} photos above are the person's references for this object: "
                 "the same object from different sides or details of it. Combine them into one model.")
    job_photos = photos_of(job) if job["kind"] == "refine" else []
    if job["kind"] == "refine":
        prev = o["versions"][-1]
        code = (d / f"v{prev['n']}" / "code.js").read_text()
        blocks += [gen._img_block(d / fn) for fn in job_photos]
        text += f"\n\nCurrent version {prev['n']} of the model, code:\n```js\n{code}\n```\n"
        text += "Rework the model according to the person's new request below. Keep what they did not ask to change."
        if job.get("text"):
            text += f"\n<request>\n{job['text']}\n</request>"
        if job_photos:
            text += ("\nThe last photo above is attached to this request." if len(job_photos) == 1 else
                     f"\nThe last {len(job_photos)} photos above are attached to this request.")
            text += (" They are the main reference now: compare the current model with them part by part "
                     "(proportions, faces, hair, clothes, poses, colours, surroundings) and change everything "
                     "that differs, even if the request text repeats the original description.")
        if job.get("comments"):
            text += "\nComments pinned to points on the model (coordinates in model space, part = mesh name):"
            for c in job["comments"]:
                p = ", ".join(f"{x:.3f}" for x in c["point"])
                text += f"\n- #{c['num']} at ({p}), part «{c.get('part') or '?'}»: {c['text']}"
    blocks.append({"type": "text", "text": text})
    return blocks


def job_main(oid: str):
    """Одна генерация в своём юните systemd: рестарт сервера её не обрывает."""
    try:
        run_job(oid, load_obj(oid)["pending"])
    except Exception as e:  # noqa: BLE001 — ошибка уходит в карточку объекта
        traceback.print_exc()
        msg = str(e) if isinstance(e, gen.GenError) else "внутренняя ошибка, попробуйте ещё раз"
        set_status(oid, status="error", step="", error=msg)


def run_job(oid: str, job: dict):
    o = load_obj(oid)
    if o.get("mode") == "forge":
        return run_forge(oid, job)
    d = obj_path(oid)
    work = d / "work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    t0, marks = time.time(), []
    set_status(oid, marks=marks, marks_t0=t0)

    def step(s: str):
        marks.append([s, round(time.time() - t0)])
        set_status(oid, step=s, marks=marks)

    if o.get("mode") == "photo":
        photo = next(photos_of(r)[0] for r in [job, *reversed(o["requests"])] if photos_of(r))
        res = gen.make_photo_version(work, d / photo, len(o["versions"]) + 1, step)
    else:
        res = gen.make_version(work, request_blocks(o, job), step)
    with lock:
        o = load_obj(oid)
        n = len(o["versions"]) + 1
        vd = d / f"v{n}"
        shutil.rmtree(vd, ignore_errors=True)
        shutil.move(str(res["dir"]), vd)
        (vd / "code.js").write_text(res["code"])
        o["versions"].append({
            "n": n, "created": now(), "by": job["by"], "kind": job["kind"],
            "request": job.get("text", ""), "photo": job.get("photo", ""), "photos": photos_of(job),
            "summary": res["summary"], "changes": res["changes"], "stats": res["stats"],
            "comments_used": [c["id"] for c in job.get("comments", [])],
            "timing": {"sec": round(time.time() - t0), "steps": marks},
        })
        if not o.get("title_set"):
            o["title"] = res["title"]
        for c in o["comments"]:
            if c["id"] in {x["id"] for x in job.get("comments", [])}:
                c["done_in"] = n
        for k in ("pending", "marks", "marks_t0"):
            o.pop(k, None)
        o.update(status="ready", step="", error="", updated=now())
        save_obj(o)
    shutil.rmtree(work, ignore_errors=True)


def run_forge(oid: str, job: dict):
    """Задание этапа «Мастерской»; по итогу объект ждёт «ок» этапа (status ready)."""
    ctx = forge.Ctx(oid, lock, load_obj, save_obj, obj_path)
    if job["stage"] == "final":
        forge_final(ctx, job)
    else:
        forge.run(ctx, job)
    with lock:
        o = load_obj(oid)
        o.pop("pending", None)
        st = o["forge"]["stages"].get(job["stage"], {})
        o.update(status="error" if st.get("status") == "error" else "ready", step="",
                 error=st.get("error", "") if st.get("status") == "error" else "", updated=now())
        save_obj(o)


def forge_final(ctx, job: dict):
    """«Ок» доводки: выбранный шаг — новая версия объекта (дальше распил и печать как обычно)."""
    o = load_obj(ctx.oid)
    st = o["forge"]["stages"]["refine"]
    it = forge.picked(st)
    work = ctx.dir / "work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    shutil.copy(ctx.dir / it["file"], work / "model.glb")
    shot = gen.render_file(work / "model.glb", work)
    if not shot.get("ok"):
        raise RuntimeError(shot.get("error", "снимки не получились"))
    with lock:
        o = load_obj(ctx.oid)
        n = len(o["versions"]) + 1
        vd = ctx.dir / f"v{n}"
        shutil.rmtree(vd, ignore_errors=True)
        shutil.move(str(work), vd)
        (vd / "code.js").write_text("")
        iou = it.get("iou", {}).get("mean")
        o["versions"].append({
            "n": n, "created": now(), "by": job["by"], "kind": "forge", "request": "", "photo": "", "photos": [],
            "summary": "Построено в «Мастерской»: ракурсы по картинке, форма Hunyuan3D-2mv, доводка по силуэтам.",
            "changes": f"Доводка, шаг {it['n']}" + (f", совпадение силуэтов {round(iou * 100)}%" if iou else ""),
            "stats": shot.get("stats", {}), "comments_used": [], "forge_step": it["n"]})
        o["forge"]["stage"] = "done"
        o["forge"]["stages"]["refine"]["status"] = "ok"
        save_obj(o)


FORGE_OPS = ("ok", "redo", "pick", "stop")


def forge_op(o: dict, data: dict, u: dict):
    """Кнопки этапов «Мастерской»: ок (дальше), переделать с просьбой, выбрать вариант, остановить доводку."""
    op, stage = data.get("op"), data.get("stage")
    if op not in FORGE_OPS or stage not in forge.STAGES:
        raise ValueError("нет такого действия")
    F = o["forge"]
    st = F["stages"].get(stage, {})
    busy = o["status"] in ("queued", "working")
    if op == "stop":
        if stage == "refine" and busy:
            st["stop"] = True
            save_obj(o)
        return
    if busy:
        raise ValueError("Этап ещё считается, подождите")
    if F.get("stage") != "done" and forge.STAGES.index(stage) > forge.STAGES.index(F.get("stage", "cutout")):
        raise ValueError("До этого этапа ещё не дошли")
    text = str(data.get("text", "")).strip()[:2000]
    if op == "pick":
        n = data.get("n")
        if stage == "views":
            view = data.get("view")
            if view not in forge.VIEWS or not any(x["n"] == n for x in st.get("items", {}).get(view, [])):
                raise ValueError("Нет такого ракурса")
            st.setdefault("pick", {})[view] = n
        else:
            if not any(x["n"] == n and not x.get("failed") for x in st.get("items", [])):
                raise ValueError("Нет такого варианта")
            st["pick"] = n
        forge.reset_after(o, stage)
        st["status"] = "review"
        F["stage"] = stage
        save_obj(o)
        return
    if op == "ok":
        if st.get("status") not in ("review", "ok"):
            raise ValueError("Этап ещё не готов")
        st["status"] = "ok"
        forge.reset_after(o, stage)
        i = forge.STAGES.index(stage)
        if i + 1 < len(forge.STAGES):
            F["stage"] = forge.STAGES[i + 1]
            job = {"kind": "forge", "stage": F["stage"], "by": u["login"], "text": ""}
        else:
            F["stage"] = "refine"
            job = {"kind": "forge", "stage": "final", "by": u["login"]}
        enqueue(o, job)
        return
    # redo: этот этап заново (или ещё шаги доводки) с просьбой; всё после него сбрасывается
    view = data.get("view") if stage == "views" and data.get("view") in forge.VIEWS else None
    forge.reset_after(o, stage)
    F["stage"] = stage
    st["status"] = "working"
    o["forge"]["stages"][stage] = st
    job = {"kind": "forge", "stage": stage, "by": u["login"], "text": text, "view": view}
    if stage == "refine":
        job["iters"] = max(1, min(int(data.get("iters") or forge.REFINE_ITERS), 30))
    enqueue(o, job)


# --- распил для печати ------------------------------------------------------------------

def print_dir(oid: str, n: int) -> Path:
    return obj_path(oid) / f"v{n}" / "print"


def load_print(oid: str, n: int) -> dict:
    return jload(print_dir(oid, n) / "print.json", {"status": "none"})


def can_print(u: dict) -> bool:
    """Отправить на живой принтер: админ или флаг print в users.json."""
    return bool(u.get("admin") or u.get("print"))


def a1(path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(A1 + path, None if body is None else json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise ValueError(jload_bytes(e.read()).get("error") or "принтер не принял задание") from None
    except OSError:
        raise ValueError("Сервис принтера не отвечает") from None


def jload_bytes(b: bytes) -> dict:
    try:
        return json.loads(b)
    except json.JSONDecodeError:
        return {}


def print_state(oid: str, n: int, u: dict) -> dict:
    st = load_print(oid, n)
    job = st.get("job")
    if job and can_print(u):
        try:
            j = a1(f"/jobs/{job['id']}")
            st["job_state"] = {k: j.get(k) for k in JOB_KEYS} | {"plate": job.get("plate", 1)}
        except ValueError as e:
            st["job_state"] = {"status": "error", "error": str(e), "plate": job.get("plate", 1)}
    return st


def cut_main(oid: str, n: int):
    """Один распил в своём юните systemd."""
    d = print_dir(oid, n)
    try:
        cfg = load_print(oid, n).get("settings")
        p = subprocess.run(["nice", "-n", "10", str(CUT_PY), str(ROOT / "cut.py"), str(d.parent / "model.glb"),
                            str(d), json.dumps(cfg)], capture_output=True, text=True, timeout=1200)
        if p.returncode and load_print(oid, n).get("status") != "error":
            raise RuntimeError(p.stderr[-500:])
    except Exception:  # noqa: BLE001 — в карточку распила
        traceback.print_exc()
        if d.exists():
            with lock:
                st = load_print(oid, n)
                st.update(status="error", step="", error="распил не получился, попробуйте другой размер")
                jsave(d / "print.json", st)


# --- планировщик: генерации параллельно (по фото — по одной), распил по одному, каждый своим юнитом
# Юнит systemd-run живёт отдельно от model3d.service, поэтому сервер можно катить посреди
# генерации: новый сервер видит живой юнит и ждёт его, а код генерации подхватит следующая.

MAX_RESTARTS = 2  # сколько раз поднимать задание, чей процесс умер сам (OOM, перезагрузка)
GEN_PARALLEL = int(os.environ.get("M3D_GEN_PARALLEL", "10"))  # генераций разом; каждая ест окно подписки


def unit_name(kind: str, oid: str, n: int = 0) -> str:
    return f"m3d-{PORT}-{kind}-{oid}" + (f"-v{n}" if n else "")


def unit_alive(name: str) -> bool:
    p = subprocess.run(["systemctl", "--user", "show", "-p", "ActiveState", "--value", name],
                       capture_output=True, text=True, timeout=20)
    return p.stdout.strip() in ("active", "activating", "deactivating", "reloading")


def launch(name: str, *args: str):
    env = [f"--setenv={k}" for k in os.environ if k == "PATH" or k.startswith("M3D_")]
    p = subprocess.run(["systemd-run", "--user", "--collect", "--quiet", "--unit", name,
                        f"--working-directory={ROOT}", *env, sys.executable, "-u", str(ROOT / "server.py"), *args],
                       capture_output=True, text=True, timeout=30)
    if p.returncode:
        raise RuntimeError(p.stderr.strip()[-300:] or "systemd-run не запустил задание")


def stop_units(oid: str):
    """Удалили объект — гасим его генерацию и распилы."""
    subprocess.run(["systemctl", "--user", "stop", f"m3d-{PORT}-*-{oid}*"], capture_output=True, timeout=60)


def tick():
    global queued_now
    gens = [o for f in OBJ.glob("*/obj.json") if (o := jload(f, None))
            and o.get("status") in ("queued", "working") and o.get("pending")]
    cutl = [(f.parts[-4], int(f.parts[-3][1:]), st) for f in OBJ.glob("*/v*/print/print.json")
            if (st := jload(f, {})).get("status") in ("queued", "working")]
    queued_now = sum(o["status"] == "queued" for o in gens)

    running, photo_busy = 0, False
    for o in [o for o in gens if o["status"] == "working"]:
        name = unit_name("gen", o["id"])
        with lock:  # под замком: закончившее задание успело записать итог до выхода процесса
            try:
                o = load_obj(o["id"])
            except KeyError:
                continue
            if o.get("status") != "working":
                continue
            if unit_alive(name):
                running += 1
                photo_busy |= o.get("mode") == "photo"
                continue
            r = o.get("restarts", 0) + 1  # процесс умер, не записав итог
            if r > MAX_RESTARTS:
                o.update(status="error", step="", error="генерация оборвалась, попробуйте ещё раз")
            else:
                o.update(status="queued", step="В очереди", restarts=r)
                kick.set()
            save_obj(o)
        print(f"gen {o['id']}: процесс пропал, {o['status']}", flush=True)
    # Свободные места — по очереди; по фото на видеокарте одна за раз, за ней обгоняют генерации кодом.
    for o in sorted((o for o in gens if o["status"] == "queued"), key=lambda o: o.get("queued_at") or 0):
        if running >= GEN_PARALLEL:
            break
        if o.get("mode") == "photo" and photo_busy:
            continue
        with lock:
            try:
                o = load_obj(o["id"])
            except KeyError:
                continue
            if o.get("status") != "queued" or not o.get("pending"):
                continue
            o.update(status="working", step="Начинаю", error="", started=now(), marks=[], marks_t0=0)
            save_obj(o)
            try:
                launch(unit_name("gen", o["id"]), "job", o["id"])
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                o.update(status="error", step="", error="не удалось начать, попробуйте ещё раз")
                save_obj(o)
                print(f"gen {o['id']}: {e}", flush=True)
                continue
        running += 1
        photo_busy |= o.get("mode") == "photo"

    busy = False
    for oid, n, st in [c for c in cutl if c[2]["status"] == "working"]:
        with lock:
            st = load_print(oid, n)
            if st.get("status") != "working":
                continue
            if unit_alive(unit_name("cut", oid, n)):
                busy = True
                continue
            r = st.get("restarts", 0) + 1
            if r > MAX_RESTARTS:
                st.update(status="error", step="", error="распил оборвался, попробуйте ещё раз")
            else:
                st.update(status="queued", step="В очереди", restarts=r)
                kick.set()
            if print_dir(oid, n).exists():
                jsave(print_dir(oid, n) / "print.json", st)
    if not busy:
        for oid, n, st in sorted((c for c in cutl if c[2]["status"] == "queued"), key=lambda c: c[2].get("created") or 0):
            with lock:
                st = load_print(oid, n)
                d = print_dir(oid, n)
                if st.get("status") != "queued" or not d.exists():
                    continue
                st.update(status="working", step="Начинаю")
                jsave(d / "print.json", st)
                try:
                    launch(unit_name("cut", oid, n), "cut", oid, str(n))
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
                    st.update(status="error", step="", error="не удалось начать распил, попробуйте ещё раз")
                    jsave(d / "print.json", st)
                    continue
            break


def scheduler():
    while True:
        try:
            tick()
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        kick.wait(3)
        kick.clear()


def enqueue(o: dict, job: dict):
    o.update(status="queued", step="В очереди", error="", pending=job, queued_at=time.time(), restarts=0)
    save_obj(o)
    kick.set()


def save_photo(d: Path, data_url: str, name: str) -> str:
    m = re.fullmatch(r"data:image/(jpeg|png|webp);base64,(.+)", data_url or "", re.S)
    if not m:
        raise ValueError("фото не прочиталось")
    raw = base64.b64decode(m.group(2))
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError("фото слишком большое")
    ext = ".png" if m.group(1) == "png" else ".jpg"
    if m.group(1) == "webp":
        raise ValueError("фото в формате webp не подходит")
    fn = name + ext
    (d / fn).write_bytes(raw)
    return fn


MAX_PHOTOS = 8  # фото к одному запросу


def save_photos(d: Path, data: dict, name: str) -> list:
    """Фото запроса: список `photos` (или одно `photo` от старой страницы) → имена файлов name, name-2, …"""
    urls = data.get("photos") or ([data["photo"]] if data.get("photo") else [])
    if not isinstance(urls, list):
        raise ValueError("фото не прочиталось")
    if len(urls) > MAX_PHOTOS:
        raise ValueError(f"не больше {MAX_PHOTOS} фото за раз")
    return [save_photo(d, u, name if not i else f"{name}-{i + 1}") for i, u in enumerate(urls)]


def photos_of(r: dict) -> list:
    """Фото запроса или задания; у старых — одно поле `photo`."""
    return r.get("photos") or ([r["photo"]] if r.get("photo") else [])


# --- HTTP ------------------------------------------------------------------------------

def asset_version() -> str:
    h = hashlib.sha1()
    for p in sorted(STATIC.glob("*")):
        if p.is_file():
            h.update(p.name.encode() + str(p.stat().st_mtime_ns).encode())
    return h.hexdigest()[:10]


class H(BaseHTTPRequestHandler):
    server_version = "m3d"

    def log_message(self, fmt, *args):
        if not self.path.startswith(("/vendor/", "/static/")):
            sys.stderr.write(f"{self.command} {self.path.split('?')[0]} {args[1] if len(args) > 1 else ''}\n")

    # ответы
    def send(self, code: int, body: bytes, ctype: str, headers: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, data, code=200, headers=None):
        self.send(code, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8",
                  {"Cache-Control": "no-store", **(headers or {})})

    def err(self, code, msg):
        self.json({"error": msg}, code)

    def file(self, p: Path, cache: str):
        if not p.is_file():
            return self.err(404, "нет такого файла")
        self.send(200, p.read_bytes(), TYPES.get(p.suffix, "application/octet-stream"), {"Cache-Control": cache})

    def body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("слишком большой запрос")
        return json.loads(self.rfile.read(n) or b"{}")

    def ip(self) -> str:
        return (self.headers.get("CF-Connecting-IP") or self.headers.get("X-Forwarded-For", "").split(",")[0]
                or self.client_address[0]).strip()

    def user(self) -> dict | None:
        c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        tok = c[COOKIE].value if COOKIE in c else ""
        if not tok:
            return None
        with lock:
            s = jload(SESSIONS, {}).get(hashlib.sha256(tok.encode()).hexdigest())
        if not s or s["exp"] < now():
            return None
        u = jload(USERS, {}).get(s["login"])
        return {"login": s["login"], "name": u["name"], "admin": bool(u.get("admin")),
                "print": bool(u.get("print"))} if u else None

    # маршруты
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html") or path.startswith("/o/") or path == "/new":
            html = (STATIC / "index.html").read_text().replace("{{V}}", asset_version())
            return self.send(200, html.encode(), TYPES[".html"], {"Cache-Control": "no-cache"})
        if path.startswith("/static/"):
            p = (STATIC / path[8:]).resolve()
            if STATIC not in p.parents:
                return self.err(404, "нет")
            return self.file(p, "public, max-age=31536000, immutable" if "v=" in self.path else "no-cache")
        if path.startswith("/vendor/three/"):
            rel = path[len("/vendor/three/"):]
            if not rel.startswith(("build/", "examples/jsm/")):
                return self.err(404, "нет")
            p = (VENDOR / rel).resolve()
            if VENDOR.resolve() not in p.parents:
                return self.err(404, "нет")
            return self.file(p, "public, max-age=604800")
        if path == "/healthz":
            return self.json({"ok": True, "queue": queued_now})
        u = self.user()
        if path == "/api/me":
            return self.json({"user": u, "photo_mode": gen.photo_ready(), "printers": PRINTERS})
        if not u:
            return self.err(401, "нужно войти")
        if path == "/api/objects":
            items = []
            for f in OBJ.glob("*/obj.json"):
                o = jload(f, None)
                if o and visible(u, o):
                    items.append({k: o.get(k) for k in ("id", "title", "status", "step", "error", "created",
                                                        "updated", "by_name")}
                                 | {"versions": len(o["versions"]), "comments": len(o["comments"])})
            items.sort(key=lambda x: x.get("updated") or x.get("created") or 0, reverse=True)
            return self.json({"objects": items})
        m = re.fullmatch(r"/api/objects/([a-z0-9]{10})", path)
        if m:
            try:
                return self.json(public(load_own(m.group(1), u)))
            except KeyError:
                return self.err(404, "объект не найден")
        m = re.fullmatch(r"/api/objects/([a-z0-9]{10})/print/(\d+)", path)
        if m:
            try:
                load_own(m.group(1), u)
            except KeyError:
                return self.err(404, "объект не найден")
            return self.json(print_state(m.group(1), int(m.group(2)), u))
        if path == "/api/printer":
            if not can_print(u):
                return self.err(403, "нет доступа к принтеру")
            try:
                return self.json(a1("/status"))
            except ValueError as e:
                return self.err(502, str(e))
        m = re.fullmatch(r"/files/([a-z0-9]{10})/((?:v\d+/(?:print/)?|forge/(?:[\w-]+/){0,2})?[\w.-]+\.(?:glb|jpg|png|zip|stl))", path)
        if m:
            try:
                load_own(m.group(1), u)
            except KeyError:
                return self.err(404, "нет такого файла")
            return self.file(obj_path(m.group(1)) / m.group(2), "private, max-age=86400")
        return self.err(404, "нет такой страницы")

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            data = self.body()
        except (ValueError, json.JSONDecodeError) as e:
            return self.err(400, str(e) if isinstance(e, ValueError) and "запрос" in str(e) else "плохой запрос")
        if path == "/api/login":
            ip = self.ip()
            if too_many(ip):
                return self.err(429, "Слишком много попыток. Подождите 10 минут.")
            login = str(data.get("login", "")).strip().lower()
            if not check_pw(login, str(data.get("password", ""))):
                fails.setdefault(ip, []).append(time.time())
                return self.err(403, "Неверный логин или пароль")
            tok = secrets.token_urlsafe(32)
            with lock:
                ss = {k: v for k, v in jload(SESSIONS, {}).items() if v["exp"] > now()}
                ss[hashlib.sha256(tok.encode()).hexdigest()] = {"login": login, "exp": now() + SESSION_DAYS * 86400}
                jsave(SESSIONS, ss)
            ck = f"{COOKIE}={tok}; Path=/; Max-Age={SESSION_DAYS * 86400}; HttpOnly; Secure; SameSite=Lax"
            return self.json({"ok": True}, headers={"Set-Cookie": ck})
        if path == "/api/logout":
            c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
            if COOKIE in c:
                with lock:
                    ss = jload(SESSIONS, {})
                    ss.pop(hashlib.sha256(c[COOKIE].value.encode()).hexdigest(), None)
                    jsave(SESSIONS, ss)
            return self.json({"ok": True}, headers={"Set-Cookie": f"{COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure"})
        u = self.user()
        if not u:
            return self.err(401, "нужно войти")
        try:
            return self.route_post(path, data, u)
        except KeyError:
            return self.err(404, "объект не найден")
        except ValueError as e:
            return self.err(400, str(e))

    def route_post(self, path: str, data: dict, u: dict):
        if path == "/api/objects":
            text = str(data.get("text", "")).strip()
            mode = "photo" if data.get("mode") == "photo" and gen.photo_ready() else "code"
            if data.get("mode") == "forge":
                if not can_print(u):
                    raise ValueError("«Мастерская» пока только у хозяина принтера")
                mode = "forge"
            has_photo = bool(data.get("photos") or data.get("photo"))
            if mode == "photo" and not has_photo:
                raise ValueError("Для режима «по фото» приложите фото объекта")
            if mode == "forge" and not has_photo:
                raise ValueError("Для «Мастерской» нужна картинка объекта")
            if len(text) < 3 and not has_photo:
                raise ValueError("Опишите объект словами или приложите фото")
            oid = secrets.token_hex(5)
            d = OBJ / oid
            d.mkdir(parents=True)
            title = str(data.get("title", "")).strip()[:80]
            req = {"text": text[:6000], "by": u["login"], "created": now()}
            try:
                photos = save_photos(d, data, "photo-1")
            except ValueError:
                shutil.rmtree(d)
                raise
            if photos:
                req.update(photo=photos[0], photos=photos)
            o = {"id": oid, "title": title or "Новый объект", "title_set": bool(title), "mode": mode, "by": u["login"],
                 "by_name": u["name"], "created": now(), "updated": now(), "status": "queued", "step": "",
                 "error": "", "requests": [req], "versions": [], "comments": [],
                 "prompt": req["text"], "photo": req.get("photo", ""), "photos": photos}
            if mode == "forge":
                o["forge"] = forge.new_forge()
                o["forge"]["stages"]["cutout"] = {"status": "working"}
            with lock:
                enqueue(o, {"kind": "forge", "stage": "cutout", "by": u["login"], "text": ""} if mode == "forge"
                        else {"kind": "create", "by": u["login"], "text": req["text"]})
            return self.json({"id": oid})

        m = re.fullmatch(r"/api/objects/([a-z0-9]{10})/(\w+)", path)
        if not m:
            return self.err(404, "нет такого действия")
        oid, action = m.groups()
        with lock:
            o = load_own(oid, u)
            if action == "comment":
                text = str(data.get("text", "")).strip()[:2000]
                point = data.get("point")
                if not text or not (isinstance(point, list) and len(point) == 3):
                    raise ValueError("нужны точка и текст")
                c = {"id": secrets.token_hex(4), "num": max([x["num"] for x in o["comments"]] or [0]) + 1,
                     "point": [float(x) for x in point],
                     "normal": [float(x) for x in (data.get("normal") or [0, 1, 0])][:3],
                     "part": str(data.get("part", ""))[:80], "text": text, "by": u["login"], "by_name": u["name"],
                     "version": int(data.get("version") or len(o["versions"])), "created": now()}
                o["comments"].append(c)
                save_obj(o)
                return self.json(c)
            if action == "uncomment":
                o["comments"] = [c for c in o["comments"] if c["id"] != data.get("id")]
                save_obj(o)
                return self.json({"ok": True})
            if action == "forge":
                if o.get("mode") != "forge":
                    raise ValueError("Это не объект «Мастерской»")
                forge_op(o, data, u)
                return self.json({"ok": True})
            if action == "rename":
                o["title"] = str(data.get("title", "")).strip()[:80] or o["title"]
                o["title_set"] = True
                save_obj(o)
                return self.json({"ok": True})
            if action == "print":
                if not can_print(u):
                    raise ValueError("Распил для печати доступен только хозяину принтера")
                n = int(data.get("version") or len(o["versions"]))
                if not 1 <= n <= len(o["versions"]):
                    raise ValueError("Нет такой версии")
                if load_print(oid, n).get("status") in ("queued", "working"):
                    raise ValueError("Распил уже считается, подождите")
                size = float(data.get("size") or 0)
                if not 20 <= size <= 2000:
                    raise ValueError("Размер модели — от 20 до 2000 мм")
                bed = PRINTERS.get(data.get("printer"))
                if not bed:
                    bed = [float(x) for x in (data.get("bed") or [])][:3]
                    if len(bed) != 3 or not all(50 <= x <= 1000 for x in bed):
                        raise ValueError("Стол принтера — три размера от 50 до 1000 мм")
                joints = []
                for j in (data.get("joints") or [])[:8]:
                    pt, nm = [float(x) for x in j.get("point") or []], [float(x) for x in j.get("normal") or [0, 1, 0]]
                    if j.get("kind") not in ("swivel", "bend") or len(pt) != 3 or len(nm) != 3 \
                            or not all(math.isfinite(x) for x in pt + nm):
                        raise ValueError("Шарнир: точка на модели не распознана")
                    joints.append({"kind": j["kind"], "point": pt, "normal": nm})
                cfg = {"size": size, "bed": bed, "printer": str(data.get("printer") or "own"),
                       "goal": data.get("goal") if data.get("goal") in ("fit", "inplace") else "support",
                       "joints": [] if data.get("goal") == "inplace" else joints,
                       "smooth": data.get("goal") != "inplace" and bool(data.get("smooth"))}
                d = print_dir(oid, n)
                d.mkdir(parents=True, exist_ok=True)
                jsave(d / "print.json", {"status": "queued", "step": "В очереди", "error": "", "settings": cfg,
                                         "by": u["login"], "created": now()})
                kick.set()
                return self.json({"ok": True})
            if action == "send":
                if not can_print(u):
                    raise ValueError("Отправить на принтер может только его хозяин")
                n = int(data.get("version") or len(o["versions"]))
                st = load_print(oid, n)
                if st.get("status") != "ready":
                    raise ValueError("Сначала нарисуйте распил")
                if (st.get("settings") or {}).get("printer") != "bambu":
                    raise ValueError("Распил нарисован под другой стол: нарисуйте его под Bambu Lab A1")
                plate = int(data.get("plate") or 1)
                parts = [p for p in st.get("parts", []) if p.get("plate", 1) == plate]
                if not parts:
                    raise ValueError("Нет такого стола")
                if not all(p.get("fits") for p in parts):
                    raise ValueError("Часть не влезает в стол, уменьшите размер")
                job = st.get("job") or {}
                if data.get("again") and job.get("id"):
                    a1(f"/jobs/{job['id']}/send", {})
                    return self.json({"ok": True})
                d = print_dir(oid, n)
                name = f"{o['title']} v{n}" + (f" стол {plate}" if st.get("plates", 1) > 1 else "")
                files = [str(d / f"part-{p['n']}.stl") for p in parts]
                for extra in ("pins.stl", "joints.stl"):  # штифты и шарниры печатаются с первым столом
                    if plate == 1 and (d / extra).exists():
                        files.append(str(d / extra))
                r = a1("/jobs", {"name": name, "files": files,
                                 "slot": data.get("slot"), "material": data.get("material"),
                                 "support": "plate" if st.get("inplace") else any(p.get("support") != "нет" for p in parts),
                                 "send": True,
                                 "by": u["login"], "source": {"obj": oid, "v": n, "plate": plate}})
                st["job"] = {"id": r["id"], "plate": plate, "by": u["login"], "created": now()}
                jsave(d / "print.json", st)
                return self.json({"ok": True})
            if action == "delete":
                stop_units(oid)
                shutil.rmtree(obj_path(oid), ignore_errors=True)
                return self.json({"ok": True})
            if action in ("refine", "retry"):
                if o["status"] in ("queued", "working"):
                    raise ValueError("Модель ещё строится, подождите")
                if action == "refine" and o.get("mode") == "forge":
                    raise ValueError("В «Мастерской» правки — в этапе «Доводка»")
                if action == "refine" and not o["versions"]:
                    raise ValueError("Сначала должна получиться первая версия")
                if action == "retry" and o.get("mode") == "forge":
                    job = o.get("pending") or {"kind": "forge", "stage": o["forge"].get("stage", "cutout"), "by": u["login"], "text": ""}
                    if job["stage"] in o["forge"]["stages"]:
                        o["forge"]["stages"][job["stage"]].update(status="working", error="")
                elif action == "retry":
                    job = o.get("pending") or {"kind": "create", "by": u["login"], "text": o["requests"][0]["text"]}
                else:
                    text = str(data.get("text", "")).strip()[:6000]
                    ids = set(data.get("comments") or [])
                    used = [c for c in o["comments"] if c["id"] in ids]
                    if o.get("mode") == "photo":
                        text, used = "", []  # нейросеть слов не понимает: новое фото или ещё вариант по старому
                    elif not text and not used and not (data.get("photos") or data.get("photo")):
                        raise ValueError("Напишите, что поменять, или отметьте комментарии")
                    job = {"kind": "refine", "by": u["login"], "text": text, "comments": used}
                    photos = save_photos(obj_path(oid), data, f"photo-{len(o['requests']) + 1}")
                    if photos:
                        job.update(photo=photos[0], photos=photos)
                    o["requests"].append({"text": text, "photo": job.get("photo", ""), "photos": photos,
                                          "by": u["login"], "created": now()})
                o["updated"] = now()
                enqueue(o, job)
                return self.json({"ok": True})
        return self.err(404, "нет такого действия")


def adduser(login: str, name: str):
    pw = sys.stdin.readline().strip()
    if len(pw) < 8:
        sys.exit("пароль короче 8 символов")
    users = jload(USERS, {})
    salt = secrets.token_bytes(16)
    users[login.lower()] = users.get(login.lower(), {}) | {"name": name, "salt": salt.hex(), "hash": hash_pw(pw, salt)}
    DATA.mkdir(exist_ok=True)
    jsave(USERS, users)
    os.chmod(USERS, 0o600)
    print(f"ok: {login.lower()} ({name})")


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "adduser":
        return adduser(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else sys.argv[2])
    if len(sys.argv) >= 3 and sys.argv[1] == "job":
        return job_main(sys.argv[2])
    if len(sys.argv) >= 4 and sys.argv[1] == "cut":
        return cut_main(sys.argv[2], int(sys.argv[3]))
    OBJ.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=scheduler, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    srv.daemon_threads = True
    print(f"m3d on 127.0.0.1:{PORT}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
