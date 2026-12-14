#!/usr/bin/env bash
# run.sh views <каталог>        — ракурсы/правки картинок: <каталог>/job.json, вход <каталог>/in, выход <каталог>/out
# run.sh gpu <каталог> <аргументы gpu_job.py>  — вырезка и форма Hunyuan3D-2mv; пути в аргументах — внутри /w (= <каталог>)
# run.sh cpu <каталог> <аргументы sdf_job.py>  — доводка SDF, без видеокарты и без очереди к ней
# Контейнер без сети, на видеокарте по одному (flock общий с режимом «по фото»). stdout — строки JSON из контейнера.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
CACHE="$(cd "$HERE/../cache" && pwd)"
KIND="$1"; W="$(realpath "$2")"; shift 2
WAIT="${M3D_WAIT:-1800}"
LIMIT="${FORGE_LIMIT:-2400}"

if [ "$KIND" = cpu ]; then
  exec timeout -k 10 "${FORGE_CPU_LIMIT:-600}" docker run --rm --name "m3d-forge-cpu-$$" --network none \
    --user "$(id -u):$(id -g)" --cpus 12 --memory 12g --log-driver json-file --log-opt max-size=10m --log-opt max-file=2 \
    --entrypoint python -e HOME=/tmp -v "$HERE:/forge:ro" -v "$W:/w" -w /w m3d-neural:local -u /forge/sdf_job.py "$@" 2>>"$W/sdf.log"
fi

exec 9>"$CACHE/.gpu.lock"
flock -w "$WAIT" 9 || { echo '{"ok": false, "error": "Видеокарта занята дольше получаса", "code": "gpu_busy"}'; exit 1; }

NAME="m3d-forge-$KIND-$$"
COMMON=(--rm --name "$NAME" --device nvidia.com/gpu=all --network none --user "$(id -u):$(id -g)"
        --cpus 16 --memory 24g --shm-size 4g --log-driver json-file --log-opt max-size=10m --log-opt max-file=2)
if [ "$KIND" = views ]; then
  mkdir -p "$W/out"
  timeout -k 30 "$LIMIT" docker run "${COMMON[@]}" -e HOME=/tmp -e HF_HUB_OFFLINE=1 \
    -v "$HERE/comfy:/comfy:ro" -v "$CACHE/comfy/models:/comfy/models:ro" -v "$HERE:/forge:ro" \
    -v "$W:/job:ro" -v "$W/in:/in:ro" -v "$W/out:/out" \
    m3d-forge:local python -u /forge/views_job.py 2>>"$W/views.log"
else
  timeout -k 30 "$LIMIT" docker run "${COMMON[@]}" --entrypoint python \
    -v "$CACHE:/cache:ro" -v "$HERE:/forge:ro" -v "$W:/w" -w /w \
    m3d-neural:local -u /forge/gpu_job.py "$@" 2>>"$W/gpu.log"
fi
RC=$?
[ $RC -eq 124 ] || [ $RC -eq 137 ] && { docker kill "$NAME" >/dev/null 2>&1; echo '{"ok": false, "error": "Задание не уложилось по времени", "code": "timeout"}'; }
exit $RC
