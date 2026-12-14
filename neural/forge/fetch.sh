#!/usr/bin/env bash
# Веса «Мастерской»: Hunyuan3D-2mv полная (форма по нескольким видам) и Qwen-Image-Edit-2511 (ракурсы)
# в раскладке ComfyUI: cache/comfy/models/<вид>/<файл>. Докачивает (curl -C -), повторяет при обрыве. ~25 ГБ; текстовый энкодер — GGUF Q4 + mmproj (имя mmproj должно содержать имя энкодера).
set -u
C="$(cd "$(dirname "$0")/.." && pwd)/cache"
HF=https://huggingface.co
FILES=(
  "$C/hy3dgen/tencent/Hunyuan3D-2mv/hunyuan3d-dit-v2-mv/config.yaml tencent/Hunyuan3D-2mv hunyuan3d-dit-v2-mv/config.yaml"
  "$C/hy3dgen/tencent/Hunyuan3D-2mv/hunyuan3d-dit-v2-mv/model.fp16.safetensors tencent/Hunyuan3D-2mv hunyuan3d-dit-v2-mv/model.fp16.safetensors"
  "$C/comfy/models/loras/qwen-edit-angles.safetensors fal/Qwen-Image-Edit-2511-Multiple-Angles-LoRA qwen-image-edit-2511-multiple-angles-lora.safetensors"
  "$C/comfy/models/loras/qwen-edit-lightning-4.safetensors lightx2v/Qwen-Image-Edit-2511-Lightning Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors"
  "$C/comfy/models/vae/qwen_image_vae.safetensors Comfy-Org/Qwen-Image_ComfyUI split_files/vae/qwen_image_vae.safetensors"
  "$C/comfy/models/text_encoders/Qwen2.5-VL-7B-Instruct-mmproj-F16.gguf unsloth/Qwen2.5-VL-7B-Instruct-GGUF mmproj-F16.gguf"
  "$C/comfy/models/text_encoders/Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf unsloth/Qwen2.5-VL-7B-Instruct-GGUF Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf"
  "$C/comfy/models/unet/qwen-image-edit-2511-Q4_K_S.gguf unsloth/Qwen-Image-Edit-2511-GGUF qwen-image-edit-2511-Q4_K_S.gguf"
)
for item in "${FILES[@]}"; do
  read -r out repo path <<<"$item"
  mkdir -p "$(dirname "$out")"
  [ -f "$out.done" ] && continue
  for try in $(seq 1 50); do
    curl -fL -C - --retry 5 --retry-delay 5 -sS -o "$out" "$HF/$repo/resolve/main/$path" && { touch "$out.done"; echo "ok $out"; break; }
    echo "retry $try $out"; sleep 10
  done
done
echo ALL DONE
