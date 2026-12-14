# «Мастерская» Объёма: ComfyUI v0.8.0 + ComfyUI-GGUF для ракурсов на Qwen-Image-Edit-2511 (GGUF Q4).
# Torch 2.6 cu124 — из m3d-neural:local (качать заново 5 ГБ по узкому каналу незачем).
# Код ComfyUI и веса — томами (comfy/, cache/comfy/models), образ только с зависимостями.
FROM m3d-neural:local
ENV PIP_DEFAULT_TIMEOUT=120 PIP_RETRIES=20
RUN pip install "transformers==4.51.3" "tokenizers>=0.21,<0.22" torchsde sentencepiece "safetensors>=0.4.2" \
      "aiohttp>=3.11.8" "yarl>=1.18.0" alembic "SQLAlchemy>=2.0" "av>=14.2.0" "comfy-kitchen>=0.2.3" \
      "pydantic~=2.0" "pydantic-settings~=2.0" "gguf>=0.13.0" protobuf psutil comfyui-frontend-package==1.35.9 \
      comfyui-embedded-docs==0.3.1
ENTRYPOINT []
# comfy-kitchen новее января 2026 регистрирует custom_op с list[int] — torch 2.6 так не умеет
RUN pip install "comfy-kitchen==0.2.5"
