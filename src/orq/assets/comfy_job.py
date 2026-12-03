"""One asset job, run by orq with ComfyUI's own Python (it has numpy, Pillow and scipy).

Usage: python comfy_job.py <job.json>

The job file says what to make; the job writes its files and ``resultado.json`` into ``out_dir`` and
prints one line per step starting with ``PASO`` (orq shows them), then ``RESULTADO <json>``.

Kinds, each with the workflow that gave the best result in a comparison of workflows (times are orientative,
for a 24 GB card):

- ``concept``: images with Z-Image Turbo (Apache 2.0). ~3 s each.
- ``texture``: tileable materials with SDXL base 1.0 (OpenRAIL++) and circular padding, so they are born
  seamless; then base colour, normal and MS maps derived from them. ~7 s each. ``--upscale`` doubles the
  size with Real-ESRGAN (BSD-3) without breaking the tiling.
- ``trim``: a strip (skirting, cornice) that repeats only along its length, the same way.
- ``prop``: a 3D object from an image (or from a concept generated first) with TRELLIS.2 (MIT), reduced
  to the requested triangle count with normals and occlusion baked from the dense mesh; then an FBX and
  pictures with Blender if it is installed. ~80 s.

MS maps follow Unity's URP Lit: metallic in R, ambient occlusion in G (assign the same texture as the
Occlusion Map, which reads G), smoothness in A.

Nothing here decides when the graphics card may be used: orq does that before starting the job.
"""

from __future__ import annotations

import io
import json
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import numpy as np
from PIL import Image

PRIMITIVES = {"INT", "FLOAT", "STRING", "BOOLEAN", "COMBO", "LOAD_3D", "COLOR", "COMFY_DYNAMICCOMBO_V3"}

#: files each kind needs under ComfyUI/models, with where to get them
MODELS = {
    "concept": {
        "diffusion_models/z_image_turbo_int8_convrot.safetensors": "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/diffusion_models/z_image_turbo_int8_convrot.safetensors",
        "text_encoders/qwen_3_4b_fp8_mixed.safetensors": "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/text_encoders/qwen_3_4b_fp8_mixed.safetensors",
        "vae/ae.safetensors": "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/vae/ae.safetensors",
    },
    "texture": {
        "checkpoints/sd_xl_base_1.0.safetensors": "https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0/resolve/main/sd_xl_base_1.0.safetensors",
    },
    "trim": {
        "checkpoints/sd_xl_base_1.0.safetensors": "https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0/resolve/main/sd_xl_base_1.0.safetensors",
    },
    "decal": {
        "checkpoints/sd_xl_base_1.0.safetensors": "https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0/resolve/main/sd_xl_base_1.0.safetensors",
    },
    "upscale": {
        "upscale_models/RealESRGAN_x4plus.safetensors": "https://huggingface.co/Comfy-Org/Real-ESRGAN_repackaged/resolve/main/RealESRGAN_x4plus.safetensors",
    },
    "prop": {
        "diffusion_models/trellis_2_int8_convrot.safetensors": "https://huggingface.co/Comfy-Org/TRELLIS.2/resolve/main/diffusion_models/trellis_2_int8_convrot.safetensors",
        "vae/trellis_2_shape_vae_bf16.safetensors": "https://huggingface.co/Comfy-Org/Pixal3D/resolve/main/vae/trellis_2_shape_vae_bf16.safetensors",
        "vae/trellis_2_texture_vae_bf16.safetensors": "https://huggingface.co/Comfy-Org/Pixal3D/resolve/main/vae/trellis_2_texture_vae_bf16.safetensors",
        "clip_vision/dino_v3_L_naf_fp32.safetensors": "https://huggingface.co/Comfy-Org/Pixal3D/resolve/main/clip_vision/dino_v3_L_naf_fp32.safetensors",
        "geometry_estimation/moge_2_vitl_normal_fp16.safetensors": "https://huggingface.co/Comfy-Org/MoGe/resolve/main/geometry_estimation/moge_2_vitl_normal_fp16.safetensors",
        "background_removal/birefnet.safetensors": "https://huggingface.co/Comfy-Org/BiRefNet/resolve/main/background_removal/birefnet.safetensors",
        "diffusion_models/pixal3d_int8_convrot.safetensors": "https://huggingface.co/Comfy-Org/Pixal3D/resolve/main/diffusion_models/pixal3d_int8_convrot.safetensors",
    },
}

#: who trained the model that makes each kind; the reviewer must come from another lab
GENERATOR = {"concept": "z-image-turbo", "texture": "sdxl-base-1.0", "trim": "sdxl-base-1.0", "decal": "sdxl-base-1.0",
             "prop": "trellis-2"}

TEXTURE_NEGATIVE = ("text, watermark, logo, signature, frame, border, vignette, perspective, horizon, cast shadow, "
                    "blurry, low detail, jpeg artifacts")
CONCEPT_FRAMING = (" Game asset concept render of this single object only, nothing else in the image: no debris, no "
                   "rubble, no fallen pieces, no ground, no props around it. The whole object visible, three-quarter "
                   "view from slightly above, centered, isolated on a plain flat light grey background. Flat even "
                   "diffuse lighting from all sides, no specular highlights, no bright spots, no cast shadows: its "
                   "true surface colour. Sharp, highly detailed.")


def say(text: str) -> None:
    print("PASO " + text, flush=True)


# -- the ComfyUI server ----------------------------------------------------------

class Comfy:
    def __init__(self, url: str) -> None:
        self.url = url.rstrip("/")
        self.client = str(uuid.uuid4())

    def get(self, path: str, timeout: float = 60):
        with urllib.request.urlopen(self.url + path, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def post(self, path: str, payload: dict, timeout: float = 60):
        req = urllib.request.Request(self.url + path, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"ComfyUI rechazó {path}: {exc.read().decode('utf-8', 'replace')[:2000]}") from exc

    def upload(self, path: Path) -> str:
        boundary = uuid.uuid4().hex
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{path.name}\"\r\n"
                f"Content-Type: image/png\r\n\r\n").encode() + path.read_bytes() + \
            f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(self.url + "/upload/image", data=body, method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))["name"]

    def fetch(self, item: dict) -> bytes:
        q = urllib.parse.urlencode({"filename": item["filename"], "subfolder": item.get("subfolder", ""),
                                    "type": item.get("type", "output")})
        with urllib.request.urlopen(f"{self.url}/view?{q}", timeout=300) as r:
            return r.read()

    def run(self, workflow: dict, timeout: float = 3600) -> tuple[list[tuple[str, bytes]], float]:
        """Queue, wait and bring back what the output nodes made: [(node id + file name, bytes)]."""
        started = time.time()
        queued = self.post("/prompt", {"prompt": workflow, "client_id": self.client})
        if queued.get("node_errors"):
            raise RuntimeError("el flujo no valida: " + json.dumps(queued["node_errors"], ensure_ascii=False)[:2000])
        pid = queued["prompt_id"]
        while True:
            history = self.get(f"/history/{pid}")
            if pid in history:
                break
            if time.time() - started > timeout:
                raise RuntimeError(f"ComfyUI no terminó en {timeout:.0f} s")
            time.sleep(1.0)
        entry = history[pid]
        status = entry.get("status", {})
        if status.get("status_str") != "success":
            errors = [m for m in status.get("messages", []) if m[0] in ("execution_error", "execution_interrupted")]
            raise RuntimeError("ComfyUI falló: " + json.dumps(errors, ensure_ascii=False)[:2000])
        files = []
        for node_id, outputs in (entry.get("outputs") or {}).items():
            for items in outputs.values():
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict) and item.get("filename"):
                            files.append((f"{node_id}:{item['filename']}", self.fetch(item)))
        return files, time.time() - started


class VramPeak:
    def __init__(self) -> None:
        self.peak = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        exe = shutil.which("nvidia-smi")
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        while exe and not self._stop.is_set():
            try:
                out = subprocess.run([exe, "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                     capture_output=True, text=True, timeout=5, creationflags=flags).stdout
                self.peak = max(self.peak, int(out.splitlines()[0]))
            except Exception:
                pass
            self._stop.wait(0.5)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=5)


# -- graphs ---------------------------------------------------------------------------

def z_image(prompt: str, width: int, height: int, seed: int, prefix: str) -> dict:
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "z_image_turbo_int8_convrot.safetensors", "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen_3_4b_fp8_mixed.safetensors", "type": "lumina2", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "ae.safetensors"}},
        "4": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 3}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "6": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["5", 0]}},
        "7": {"class_type": "EmptySD3LatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
        "8": {"class_type": "KSampler", "inputs": {"model": ["4", 0], "positive": ["5", 0], "negative": ["6", 0],
                                                   "latent_image": ["7", 0], "seed": seed, "steps": 8, "cfg": 1,
                                                   "sampler_name": "res_multistep", "scheduler": "simple", "denoise": 1}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveImage", "inputs": {"images": ["9", 0], "filename_prefix": prefix}},
    }


def sdxl_seamless(prompt: str, negative: str, size: int, seed: int, prefix: str, *, height: int | None = None,
                  axis: str = "both") -> dict:
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "sd_xl_base_1.0.safetensors"}},
        "2": {"class_type": "OrqSeamlessModel", "inputs": {"model": ["1", 0], "axis": axis}},
        "3": {"class_type": "OrqSeamlessVAE", "inputs": {"vae": ["1", 2], "axis": axis}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["1", 1], "text": prompt}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["1", 1], "text": negative}},
        "6": {"class_type": "EmptyLatentImage", "inputs": {"width": size, "height": height or size, "batch_size": 1}},
        "7": {"class_type": "KSampler", "inputs": {"model": ["2", 0], "positive": ["4", 0], "negative": ["5", 0],
                                                   "latent_image": ["6", 0], "seed": seed, "steps": 30, "cfg": 6.5,
                                                   "sampler_name": "dpmpp_2m", "scheduler": "karras", "denoise": 1}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": prefix}},
    }


def upscaler(image: str, prefix: str) -> dict:
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": image}},
        "2": {"class_type": "UpscaleModelLoader", "inputs": {"model_name": "RealESRGAN_x4plus.safetensors"}},
        "3": {"class_type": "ImageUpscaleWithModel", "inputs": {"upscale_model": ["2", 0], "image": ["1", 0]}},
        "4": {"class_type": "SaveImage", "inputs": {"images": ["3", 0], "filename_prefix": prefix}},
    }


def _is_widget(spec) -> bool:
    kind = spec[0] if isinstance(spec, list) and spec else None
    options = spec[1] if isinstance(spec, list) and len(spec) > 1 and isinstance(spec[1], dict) else {}
    return isinstance(kind, list) or kind in PRIMITIVES or bool(options.get("socketless"))


def _assign_widgets(inputs: dict, values: list, specs: dict, sockets: set, prefix: str = "") -> int:
    used = 0
    for name, spec in specs.items():
        if name in sockets or not _is_widget(spec):
            continue
        if used >= len(values):
            break
        full = f"{prefix}{name}"
        value = values[used]
        inputs[full] = value
        used += 1
        options = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
        if options.get("control_after_generate"):
            used += 1
        if spec[0] == "COMFY_DYNAMICCOMBO_V3":
            chosen = next((o for o in options.get("options", []) if o.get("key") == value), None)
            if chosen:
                nested = {**(chosen["inputs"].get("required") or {}), **(chosen["inputs"].get("optional") or {})}
                used += _assign_widgets(inputs, values[used:], nested, set(), prefix=f"{full}.")
    return used


def template_to_api(template: dict, info: dict, overrides: dict) -> dict:
    """An editor template (interface format) as an API prompt, naming each value from the node definitions."""
    links = {}
    for link in template.get("links", []):
        if isinstance(link, dict):
            links[link["id"]] = (link["origin_id"], link["origin_slot"])
        else:
            links[link[0]] = (link[1], link[2])
    skip = {"Note", "MarkdownNote"}
    kinds = {n["id"]: n.get("type") for n in template["nodes"]}
    api = {}
    for node in template["nodes"]:
        kind = node.get("type")
        if kind in skip or node.get("mode") in (2, 4):
            continue
        definition = info.get(kind)
        if definition is None:
            raise RuntimeError(f"la plantilla usa un nodo que este ComfyUI no tiene: {kind}")
        inputs: dict = {}
        values = node.get("widgets_values") if isinstance(node.get("widgets_values"), list) else []
        sockets = {i["name"] for i in node.get("inputs") or [] if "widget" not in i}
        specs = {**(definition.get("input", {}).get("required") or {}), **(definition.get("input", {}).get("optional") or {})}
        _assign_widgets(inputs, list(values), specs, sockets)
        for socket in node.get("inputs") or []:
            if socket.get("link") is not None and socket["link"] in links:
                origin, slot = links[socket["link"]]
                if kinds.get(origin) not in skip:
                    inputs[socket["name"]] = [str(origin), slot]
        inputs.update(overrides.get(node["id"], {}))
        api[str(node["id"])] = {"class_type": kind, "inputs": inputs}
    return api


def trellis(info: dict, image: str, faces: int, tex: int, prefix: str, seed: int, segmenter: str = "pec") -> dict:
    import comfyui_workflow_templates_json as templates
    path = Path(templates.__file__).parent / "templates" / "3d_pixal3d_trellis2_image_to_model.json"
    template = json.loads(path.read_text(encoding="utf-8"))
    return template_to_api(template, info, {
        122: {"image": image}, 316: {"value": True}, 186: {"target_face_count": faces}, 288: {"value": tex},
        224: {"resolution": tex}, 233: {"resolution": max(512, tex // 2)}, 196: {"segmenter": segmenter},
        18: {"seed": seed}, 23: {"seed": seed}, 3: {"seed": seed + 14}, 12: {"seed": seed + 1},
        322: {"filename_prefix": prefix},
    })


# -- images -------------------------------------------------------------------------

def seam_score(img: np.ndarray) -> dict:
    """How much the colour jumps across the edge when the image repeats, against any two neighbouring columns (1 = invisible)."""
    a = img.astype(np.float32)
    inner_x = max(1e-6, float(np.abs(np.diff(a, axis=1)).mean()))
    inner_y = max(1e-6, float(np.abs(np.diff(a, axis=0)).mean()))
    return {"x": round(float(np.abs(a[:, 0] - a[:, -1]).mean()) / inner_x, 2),
            "y": round(float(np.abs(a[0] - a[-1]).mean()) / inner_y, 2)}


def to_linear(c: np.ndarray) -> np.ndarray:
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def to_srgb(c: np.ndarray) -> np.ndarray:
    c = np.clip(c, 0, 1)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


def luminance_linear(img: Image.Image) -> np.ndarray:
    rgb = to_linear(np.asarray(img.convert("RGB")).astype(np.float32) / 255)
    return rgb @ np.array([0.2126, 0.7152, 0.0722], np.float32)


def tone(img: Image.Image, target: float, floor: float) -> Image.Image:
    """Set the mean linear luminance of a material to ``target`` and keep its darkest parts (joints, cracks)
    at or above ``floor``, without changing its hue and without flattening it.

    A plain gain keeps the relative contrast of the stone; only what would fall below the floor is lifted,
    with a soft knee (``sqrt(l² + floor²)``) instead of compressing the whole range.
    """
    rgb = to_linear(np.asarray(img.convert("RGB")).astype(np.float32) / 255)
    lum = rgb @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    gain = 1.0
    new = lum
    for _ in range(5):            # the knee adds a little light: correct the gain until the mean settles
        new = np.sqrt((lum * gain) ** 2 + floor ** 2)
        gain *= target / max(1e-6, float(new.mean()))
    new = np.clip(np.sqrt((lum * gain) ** 2 + floor ** 2), 0, 1)
    ratio = (new / np.maximum(lum, 1e-4))[..., None]
    return Image.fromarray((to_srgb(rgb * ratio) * 255).astype(np.uint8))


def lift(img: Image.Image, minimum: float, floor: float) -> Image.Image:
    """Only brighten: mean linear albedo at least ``minimum`` and nothing under ``floor`` (soft knee).
    The same rule blender_glb applies to a baked colour."""
    rgb = to_linear(np.asarray(img.convert("RGB")).astype(np.float32) / 255)
    lum = rgb @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    gain = 1.0
    for _ in range(5):
        new = np.sqrt((lum * gain) ** 2 + floor ** 2)
        if minimum <= 0:
            break
        gain *= max(1.0, minimum / max(1e-6, float(new.mean())))
    new = np.clip(np.sqrt((lum * gain) ** 2 + floor ** 2), 0, 1)
    return Image.fromarray((to_srgb(np.clip(rgb * (new / np.maximum(lum, 1e-4))[..., None], 0, 1)) * 255).astype(np.uint8))


def clamp_highlights(img: Image.Image, percentile: float = 98.0) -> Image.Image:
    """Pull down the brightest texels to the given percentile: white stains of light the generator baked into colour."""
    a = np.asarray(img.convert("RGB")).astype(np.float32)
    lum = a @ np.array([0.299, 0.587, 0.114], np.float32)
    top = float(np.percentile(lum, percentile))
    scale = np.minimum(1.0, top / np.maximum(lum, 1e-3))[..., None]
    return Image.fromarray(np.clip(a * scale, 0, 255).astype(np.uint8))


def grade(img: Image.Image, mode: str | None) -> Image.Image:
    if not mode:
        return img
    a = np.asarray(img.convert("RGB")).astype(np.float32) / 255
    lum = a @ np.array([0.299, 0.587, 0.114], np.float32)
    if mode == "frio":            # cold, muted, no pure black: dark fantasy stone that lets silhouettes read
        a = lum[..., None] + (a - lum[..., None]) * 0.45
        a = a * np.array([0.94, 0.97, 1.03], np.float32)
        a = 0.06 + a * 0.82
    elif mode == "apagado":
        a = lum[..., None] + (a - lum[..., None]) * 0.6
        a = 0.04 + a * 0.9
    return Image.fromarray((np.clip(a, 0, 1) * 255).astype(np.uint8))


def metal_mask(rgb: np.ndarray) -> np.ndarray:
    """Where a metal texture is bare metal (1) and where it is rust or dirt (0): rust is saturated orange-brown,
    bare iron is grey, gold is saturated yellow. Very dark pixels (deep grime) are not metal either."""
    mx, mn = rgb.max(axis=2), rgb.min(axis=2)
    sat = (mx - mn) / np.maximum(mx, 1e-4)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    hue = (np.degrees(np.arctan2(np.sqrt(3) * (g - b), 2 * r - g - b)) + 360) % 360
    rust = sat * np.exp(-(((hue - 22 + 180) % 360 - 180) / 14) ** 2)
    lum = rgb @ np.array([0.299, 0.587, 0.114], np.float32)
    return np.clip(1 - rust * 2.5, 0, 1) * np.clip((lum - 0.05) / 0.12, 0, 1)


def derived_maps(albedo: Image.Image, roughness_base: float, wrap_y: bool = True,
                 metal: bool = False) -> tuple[Image.Image, Image.Image]:
    """Normal (OpenGL, Y+) and MS (metallic in R, cavity occlusion in G, smoothness in A) from the colour.
    An approximation, not a scan. ``wrap_y`` false for a trim strip, which does not repeat vertically.
    Metallic is 0 unless ``metal``; then bare metal is metallic and smoother, rust and grime are not."""
    from scipy.ndimage import gaussian_filter
    rgb = np.asarray(albedo.convert("RGB")).astype(np.float32) / 255
    lum = rgb @ np.array([0.299, 0.587, 0.114], np.float32)
    mode = "wrap" if wrap_y else ("reflect", "wrap")
    height = lum - gaussian_filter(lum, min(lum.shape) / 32, mode=mode)
    height = gaussian_filter(height, 1.0, mode=mode)
    height = (height - height.min()) / max(1e-6, float(height.max() - height.min()))
    gx = (np.roll(height, -1, 1) - np.roll(height, 1, 1)) * 6.0
    gy = (np.roll(height, -1, 0) - np.roll(height, 1, 0)) * 6.0
    normal = np.dstack([-gx, gy, np.ones_like(height)])
    normal /= np.linalg.norm(normal, axis=2, keepdims=True)
    rough = np.clip(roughness_base + (0.5 - height) * 0.25 + (0.5 - lum) * 0.1, 0.35, 1.0)
    # Cavity occlusion: what sits below its surroundings (joints, cracks) gets less light; kept gentle.
    cavity = height - gaussian_filter(height, min(lum.shape) / 64, mode=mode)
    occlusion = np.clip(1.0 + cavity * 1.6, 0.55, 1.0)
    ms = np.zeros((*height.shape, 4), np.uint8)
    if metal:
        bare = metal_mask(rgb)
        ms[..., 0] = (bare * 255).astype(np.uint8)
        rough = rough * (1 - bare) + np.clip(0.38 + (0.5 - height) * 0.2, 0.25, 0.6) * bare
    ms[..., 1] = (occlusion * 255).astype(np.uint8)
    ms[..., 3] = ((1 - rough) * 255).astype(np.uint8)
    return Image.fromarray(((normal * 0.5 + 0.5) * 255).astype(np.uint8)), Image.fromarray(ms, "RGBA")


def masonry(w: int, h: int, kind: str, seed: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """A stone layout drawn by rule, not by the model: courses, blocks, thin joints and bevelled arrises.
    Repeats across both edges (for a strip only its length matters). Returns the height (0 joint ..
    1 face), the block each pixel belongs to and a crack mask.

    ``ashlar``: regular courses of dressed blocks, staggered; ``ashlar-alt``: tall and short courses
    alternating; ``slab``: large worn floor slabs, a couple cracked; ``plinth`` (a strip): two courses of
    long blocks."""
    from scipy.ndimage import distance_transform_edt, gaussian_filter
    rng = np.random.default_rng(seed)
    if kind == "slab":
        rows = [h // 4] * 4
    elif kind == "ashlar-alt":
        rows = [h * 3 // 16, h // 16] * 4
    elif kind == "plinth":
        rows = [h // 2, h - h // 2]
    else:
        rows = [h // 8] * 8
    rows[-1] += h - sum(rows)
    block = np.zeros((h, w), np.int32)
    y, ident = 0, 0
    for row_h in rows:
        lo, hi = {"slab": (1.0, 1.8), "plinth": (2.0, 3.5)}.get(kind, (1.4, 2.6))
        if kind == "ashlar-alt" and row_h < h // 10:
            lo, hi = 3.0, 5.0
        start = int(rng.uniform(0, row_h * lo))
        cuts = [0]
        while True:
            step = int(row_h * rng.uniform(lo, hi))
            if cuts[-1] + step >= w - row_h * lo * 0.6:     # the last block closes the round, not a sliver
                break
            cuts.append(cuts[-1] + step)
        cuts.append(w)
        for a, b in zip(cuts[:-1], cuts[1:]):
            block[y:y + row_h][:, (np.arange(a, b) + start) % w] = ident
            ident += 1
        y += row_h
    edge_y = block != np.roll(block, 1, 0)
    if kind == "plinth":
        edge_y[0] = False                           # a strip repeats only along its length
    edge = edge_y | (block != np.roll(block, 1, 1))
    scale = min(w, h * 4) if kind == "plinth" else min(w, h)
    joint_w = max(2, scale // 220)
    if kind == "plinth":                            # no joint, and no bevel, along the top and bottom edges
        dist = distance_transform_edt(np.pad(np.tile(~edge, (1, 3)), ((h, h), (0, 0)), mode="edge"))[h:2 * h, w:2 * w]
    else:
        dist = distance_transform_edt(np.tile(~edge, (3, 3)))[h:2 * h, w:2 * w]
    bevel = max(2, scale // 140)
    height = np.sqrt(np.clip((dist - joint_w / 2) / bevel, 0, 1))      # rounded worn arris, not a ramp
    noise = gaussian_filter(rng.standard_normal((h, w)), scale / 90, mode="wrap")
    chips = gaussian_filter(rng.standard_normal((h, w)), scale / 200, mode="wrap")
    height = np.clip(height - np.clip(chips * 0.9 - 0.9, 0, 1) * (height < 0.95), 0, 1)
    height = height * (0.85 + 0.15 * (noise - noise.min()) / max(1e-6, float(np.ptp(noise))))
    cracks = np.zeros((h, w), np.float32)
    if kind == "slab":
        # Two cracks, each kept inside one slab: a crack across a joint repeats visibly on a long floor.
        for _ in range(2):
            y0, x0 = int(rng.integers(0, h)), int(rng.integers(0, w))
            inside = block == block[y0, x0]
            t = np.arange(-rows[0] // 2, rows[0] // 2)
            angle = rng.uniform(0, np.pi)
            wobble = np.cumsum(rng.normal(0, 0.8, t.size))
            xs = ((x0 + t * np.cos(angle) + wobble * np.sin(angle)) % w).astype(int)
            ys = ((y0 + t * np.sin(angle) - wobble * np.cos(angle)) % h).astype(int)
            crack = np.zeros((h, w), np.float32)
            crack[ys, xs] = 1
            crack = np.clip(gaussian_filter(crack, 1.2, mode="wrap") * 4, 0, 1) * inside * (height > 0.3)
            height = np.clip(height - crack, 0, 1)
            cracks = np.maximum(cracks, crack)
    return height.astype(np.float32), block, cracks


SURFACE_NEGATIVE = ("joints, mortar, grout, bricks, tiles, blocks, masonry, stones, cobblestones, rubble, wall, "
                    "lines, grid, seams, edges, cracks, diagonal streaks, rain streaks, " + TEXTURE_NEGATIVE)


def surface_structure(img: Image.Image) -> float:
    """How much mid-scale structure a stone surface has (0.03 for an even face, 0.2 for one with big shapes)."""
    from scipy.ndimage import gaussian_filter
    a = np.asarray(img.convert("L")).astype(np.float32) / 255
    n = a.shape[0]
    mid = gaussian_filter(a, n / 64, mode="wrap") - gaussian_filter(a, n / 8, mode="wrap")
    return float(mid.std() / max(a.mean(), 1e-3))


def assemble(detail: Image.Image, kind: str, seed: int, w: int | None = None, h: int | None = None
             ) -> tuple[Image.Image, np.ndarray]:
    """Lay a stone surface into a masonry layout of ``w`` × ``h`` (the surface's size by default): every
    block takes the surface from its own random place and with its own tone, the joints get light mortar
    and the arrises a little shade. Both the surface and the layout repeat, and a block keeps one offset
    across the edge, so the result repeats too."""
    from scipy.ndimage import gaussian_filter
    n = detail.size[0]
    w, h = w or n, h or n
    height, block, cracks = masonry(w, h, kind, seed)
    rng = np.random.default_rng(seed + 1)
    count = int(block.max()) + 1
    ox, oy = rng.integers(0, n, count), rng.integers(0, n, count)
    # Gentle block-to-block tone: strong contrast made a pattern you could spot every repeat on a big wall.
    # and no outliers: a single very dark block marks the repeat every few metres on a large wall
    tone_b = np.clip(1 + rng.normal(0, 0.015, count), 0.97, 1.03)     # ±3 % (±6 % in linear albedo)
    d = np.asarray(detail.convert("RGB")).astype(np.float32) / 255
    # Keep only the fine grain: large shapes in the surface (a dark sweep, a big crack) would make every
    # block look cut from a different picture. The blocks' own tones carry the large variation.
    lum = d @ np.array([0.299, 0.587, 0.114], np.float32)
    # (n/48: a block is about n/8 tall, so blotches smaller than that would still make one block darker)
    broad = gaussian_filter(lum, n / 48, mode="wrap")
    d = d * np.clip(lum.mean() / np.maximum(broad, 1e-3), 0.6, 1.6)[..., None]
    d = np.clip(d, 0, 1)
    yy, xx = np.mgrid[0:h, 0:w]
    stone = d[(yy + oy[block]) % n, (xx + ox[block]) % n]
    # Each block's crop of the surface can be darker or lighter than the rest (±11 % measured): bring every
    # block to the same mean first, so that only its own chosen tone sets it apart.
    crop_lum = stone @ np.array([0.299, 0.587, 0.114], np.float32)
    block_mean = np.bincount(block.ravel(), weights=crop_lum.ravel(), minlength=count) / \
        np.maximum(np.bincount(block.ravel(), minlength=count), 1)
    stone = stone * (float(crop_lum.mean()) / np.maximum(block_mean, 1e-3) * tone_b)[block][..., None]
    stone *= (0.78 + 0.22 * height)[..., None]                  # worn arrises catch less light
    mean = d.reshape(-1, 3).mean(0)
    grit = gaussian_filter(rng.standard_normal((h, w)), 1.2, mode="wrap") * 0.04
    mortar = np.clip(mean * 1.2 + grit[..., None], 0, 1)      # lighter than the stone, never black, not tile-white
    face = (height > 0.02)[..., None]
    out = np.where(face, stone, mortar)
    out = out * (1 - cracks[..., None] * 0.55)
    return Image.fromarray((np.clip(out, 0, 1) * 255).astype(np.uint8)), height


STONE_FACE = "the flat face of a dressed pale cold grey limestone block, fine tooling, subtle mottled tone"


def plaster_over(plaster: Image.Image, stone: Image.Image, seed: int, holes_on: bool = True
                 ) -> tuple[Image.Image, np.ndarray]:
    """Lime plaster with patches fallen away, showing the ashlar behind: the plaster SDXL painted on its own
    (asked for stone too it draws a bare wall), the ashlar laid by rule, irregular holes from smooth noise,
    a shadowed rim where the plaster breaks. Repeats like both of them.

    ``holes_on`` false gives the stained plaster alone: any distinctive patch in a tile lines up into a grid
    on a long wall, so the gaps are better laid as separate decals (see ``plaster_hole_decal``)."""
    from scipy.ndimage import gaussian_filter
    n = plaster.size[0]
    wall, wall_h = assemble(stone, "ashlar", seed)
    rng = np.random.default_rng(seed + 7)
    def norm(a):
        return (a - a.mean()) / max(a.std(), 1e-6)
    # Many medium patches and rarely a large one: a single dominant patch per tile lines up into a
    # grid when the texture repeats. Plaster flakes off with ragged edges.
    big = norm(gaussian_filter(rng.standard_normal((n, n)), n / 7, mode="wrap"))
    mid = norm(gaussian_filter(rng.standard_normal((n, n)), n / 20, mode="wrap"))
    flakes = norm(gaussian_filter(rng.standard_normal((n, n)), n / 70, mode="wrap"))
    ragged = norm(gaussian_filter(rng.standard_normal((n, n)), n / 160, mode="wrap"))
    # Broad areas where the plaster is failing; inside them it comes off in connected patches, and small
    # flakes scatter around their edges. No isolated dots on an even field, which read as a grid.
    failing = np.clip((big + 0.2) / 1.0, 0, 1)
    score = np.maximum(mid * failing, np.where(failing > 0.5, flakes - 1.7, -10.0)) + 0.12 * ragged
    field = score - float(np.quantile(score, 0.88))             # about an eighth of the wall, whatever the seed
    holes = np.clip(field / 0.03, 0, 1) * (1.0 if holes_on else 0.0)
    rim = np.clip(1 - field / 0.1, 0, 1) * (holes > 0.5)        # shadow just inside the broken edge
    pl = np.asarray(plaster.convert("RGB")).astype(np.float32) / 255
    # old whitewash is never even: faint broad stains and patchy re-coats
    stain = norm(gaussian_filter(rng.standard_normal((n, n)), n / 10, mode="wrap")) * 0.025 + \
        norm(gaussian_filter(rng.standard_normal((n, n)), n / 30, mode="wrap")) * 0.02
    pl = np.clip(pl * (1 + stain - 0.03 * failing)[..., None], 0, 1)
    st = np.asarray(wall.convert("RGB")).astype(np.float32) / 255
    out = pl * (1 - holes[..., None]) + st * holes[..., None] * 0.9
    out *= (1 - 0.35 * rim)[..., None]
    height = (1 - holes) * 1.0 + holes * (0.35 + 0.4 * wall_h)
    return Image.fromarray((np.clip(out, 0, 1) * 255).astype(np.uint8)), height.astype(np.float32)


def plaster_hole_decal(stone: Image.Image, seed: int, size: int = 512, span: float = 0.25
                       ) -> tuple[Image.Image, np.ndarray]:
    """A gap in the plaster as a decal: the ashlar behind seen through a ragged hole, with a shadow along
    the broken edge, transparent elsewhere (RGBA). ``span`` is the share of a wall tile it covers, so the
    blocks keep the wall texture's scale."""
    from scipy.ndimage import gaussian_filter
    n = stone.size[0]
    wall, wall_h = assemble(stone, "ashlar", seed)
    rng = np.random.default_rng(seed + 3)
    crop = int(n * span)
    x0, y0 = int(rng.integers(0, n - crop)), int(rng.integers(0, n - crop))
    st = np.asarray(wall.crop((x0, y0, x0 + crop, y0 + crop)).resize((size, size), Image.LANCZOS)).astype(np.float32) / 255
    rel = np.asarray(Image.fromarray((wall_h[y0:y0 + crop, x0:x0 + crop] * 65535).astype(np.uint16)).resize((size, size), Image.BICUBIC)).astype(np.float32) / 65535
    shape = blob_mask(size, size, seed)
    ragged = gaussian_filter(rng.standard_normal((size, size)), size / 60)
    edge = shape + 0.25 * ragged / max(ragged.std(), 1e-6) * (shape > 0.05) * (shape < 0.95)
    alpha = np.clip((edge - 0.45) / 0.05, 0, 1)
    rim = np.clip(1 - (edge - 0.45) / 0.12, 0, 1) * (alpha > 0.5)
    colour = st * (1 - 0.4 * rim)[..., None] * 0.92
    rgba = np.dstack([np.clip(colour, 0, 1), alpha])
    return Image.fromarray((rgba * 255).astype(np.uint8), "RGBA"), rel * alpha


def layout_maps(color: Image.Image, height: np.ndarray, roughness_base: float) -> tuple[Image.Image, Image.Image]:
    """Normal and MS for a laid-out material: the relief of the joints and arrises comes from the known
    height; the fine grain of the stone from the colour SDXL drew."""
    from scipy.ndimage import gaussian_filter
    fine_normal, ms = derived_maps(color, roughness_base)
    fine = np.asarray(fine_normal).astype(np.float32) / 127.5 - 1
    h = gaussian_filter(height, 0.8, mode="wrap")
    strength = height.shape[0] / 110
    gx = (np.roll(h, -1, 1) - np.roll(h, 1, 1)) * strength
    gy = (np.roll(h, -1, 0) - np.roll(h, 1, 0)) * strength
    macro = np.dstack([-gx, gy, np.ones_like(h)])
    combined = macro + np.dstack([fine[..., 0], fine[..., 1], np.zeros_like(h)]) * 0.6
    combined /= np.linalg.norm(combined, axis=2, keepdims=True)
    ms = np.asarray(ms).copy()
    occlusion = np.clip(0.55 + 0.45 * gaussian_filter(height, height.shape[0] / 300, mode="wrap") ** 0.5, 0.55, 1.0)
    ms[..., 1] = (np.minimum(ms[..., 1] / 255, occlusion) * 255).astype(np.uint8)
    return Image.fromarray(((combined * 0.5 + 0.5) * 255).astype(np.uint8)), Image.fromarray(ms, "RGBA")


def mosaic(tile: Image.Image, across: int = 2, down: int = 2) -> Image.Image:
    grid = Image.new("RGB", (tile.width * across, tile.height * down))
    for dx in range(across):
        for dy in range(down):
            grid.paste(tile.convert("RGB"), (dx * tile.width, dy * tile.height))
    scale = min(1.0, 1536 / max(grid.width, grid.height))
    return grid.resize((int(grid.width * scale), int(grid.height * scale)))


def contact_sheet(paths: list[Path], dest: Path, cell: int = 512) -> Path:
    ims = [Image.open(p).convert("RGB") for p in paths]
    ims = [im.resize((cell, int(cell * im.height / im.width))) for im in ims]
    sheet = Image.new("RGB", (cell * len(ims), max(im.height for im in ims)), (40, 40, 40))
    for i, im in enumerate(ims):
        sheet.paste(im, (cell * i, 0))
    sheet.save(dest, quality=88)
    return dest


# -- 3D files ---------------------------------------------------------------------------

def glb_parts(data: bytes) -> tuple[dict, bytes]:
    if data[:4] != b"glTF":
        raise RuntimeError("el archivo 3D no es un GLB")
    jlen = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(data[20:20 + jlen])
    blen = struct.unpack_from("<I", data, 20 + jlen)[0]
    return doc, data[28 + jlen:28 + jlen + blen]


def glb_stats(doc: dict) -> dict:
    tris = verts = 0
    for mesh in doc.get("meshes", []):
        for prim in mesh.get("primitives", []):
            count = doc["accessors"][prim["indices"]]["count"] if "indices" in prim else doc["accessors"][prim["attributes"]["POSITION"]]["count"]
            tris += count // 3
            verts += doc["accessors"][prim["attributes"]["POSITION"]]["count"]
    return {"triangles": tris, "vertices": verts, "materials": len(doc.get("materials", [])), "textures": len(doc.get("images", []))}


def uv_islands(doc: dict, binary: bytes) -> int | None:
    """Number of UV islands: groups of triangles joined through shared vertices (the GLB splits vertices at UV seams)."""
    def read(accessor_index: int) -> np.ndarray:
        acc = doc["accessors"][accessor_index]
        view = doc["bufferViews"][acc["bufferView"]]
        dtype = {5121: np.uint8, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}[acc["componentType"]]
        width = {"SCALAR": 1, "VEC2": 2, "VEC3": 3}[acc["type"]]
        start = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
        return np.frombuffer(binary, dtype=dtype, count=acc["count"] * width, offset=start).reshape(-1, width)
    try:
        prim = doc["meshes"][0]["primitives"][0]
        if "TEXCOORD_0" not in prim["attributes"] or "indices" not in prim:
            return None
        faces = read(prim["indices"]).reshape(-1, 3).astype(np.int64)
    except (KeyError, IndexError, ValueError):
        return None
    parent = np.arange(int(faces.max()) + 1)

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for a, b, c in faces:
        ra, rb, rc = find(a), find(b), find(c)
        parent[rb] = ra
        parent[rc] = ra
    return len({find(int(v)) for v in np.unique(faces)})


def glb_textures(doc: dict, binary: bytes) -> dict[str, Image.Image]:
    """Base colour, metallic-roughness, normal and occlusion images of the first material."""
    def image(ref):
        if not ref:
            return None
        img = doc["images"][doc["textures"][ref["index"]]["source"]]
        view = doc["bufferViews"][img["bufferView"]]
        start = view.get("byteOffset", 0)
        return Image.open(io.BytesIO(binary[start:start + view["byteLength"]]))
    material = (doc.get("materials") or [{}])[0]
    pbr = material.get("pbrMetallicRoughness", {})
    found = {"base": image(pbr.get("baseColorTexture")), "mr": image(pbr.get("metallicRoughnessTexture")),
             "normal": image(material.get("normalTexture")), "occlusion": image(material.get("occlusionTexture"))}
    return {k: v for k, v in found.items() if v is not None}


# -- the kinds -------------------------------------------------------------------------

def run_concept(job: dict, comfy: Comfy, out: Path) -> dict:
    prompt = job["prompt"] + (CONCEPT_FRAMING if job.get("framing", True) else "")
    files, seconds = [], []
    for i in range(job.get("variants", 3)):
        seed = job["seed"] + i * 101
        say(f"concepto {i + 1} de {job.get('variants', 3)} (semilla {seed})")
        made, took = comfy.run(z_image(prompt, job.get("size", 1024), job.get("size", 1024), seed, f"orq/{job['name']}"))
        seconds.append(round(took, 1))
        for _, data in made:
            path = out / f"{job['name']}_concepto_{i + 1:02d}.png"
            path.write_bytes(data)
            files.append(path)
    contact_sheet(files, out / f"{job['name']}_conceptos.jpg")
    return {"files": [p.name for p in files], "seconds_each": seconds, "review_images": [p.name for p in files],
            "notes": [f"{len(files)} conceptos; ninguno elegido: el elegido se pasa a 3D con un ticket prop --image"]}


def upscale_tiling(comfy: Comfy, img: Image.Image, out: Path, name: str, axis: str) -> Image.Image:
    """Twice the size with Real-ESRGAN, keeping the tiling: the image is padded with its own opposite edges,
    upscaled, and the padding cut away, so the model never sees an edge."""
    pad = 64
    a = np.asarray(img.convert("RGB"))
    pad_y = (pad, pad) if axis == "both" else (0, 0)
    padded = np.pad(a, (pad_y, (pad, pad), (0, 0)), mode="wrap")
    if axis != "both":
        padded = np.pad(padded, ((pad, pad), (0, 0), (0, 0)), mode="reflect")
    source = out / f"_{name}_ampliar.png"
    Image.fromarray(padded).save(source)
    made, _ = comfy.run(upscaler(comfy.upload(source), f"orq/{name}_x4"))
    source.unlink(missing_ok=True)
    big = np.asarray(Image.open(io.BytesIO(made[0][1])).convert("RGB"))
    f = 4
    big = big[pad * f: big.shape[0] - pad * f, pad * f: big.shape[1] - pad * f]
    return Image.fromarray(big).resize((a.shape[1] * 2, a.shape[0] * 2), Image.LANCZOS)


def run_texture(job: dict, comfy: Comfy, out: Path) -> dict:
    trim = job["type"] == "trim"
    axis = "x" if trim else "both"
    width = job.get("size", 1024) if not trim else max(1024, job.get("size", 2048))
    height = width if not trim else width // 4
    kind = "texture strip that repeats horizontally, " if trim else "seamless tileable texture, "
    prompt = kind + job["prompt"] + ", flat orthographic view, even diffuse lighting, photographic texture scan, highly detailed"
    negative = TEXTURE_NEGATIVE + (", " + job["negative"] if job.get("negative") else "")
    target, floor = job.get("luminance"), job.get("floor") or 0.06
    variants, seconds, review = [], [], []
    for i in range(job.get("variants", 3)):
        seed = job["seed"] + i * 3
        say(f"{'franja' if trim else 'textura'} {i + 1} de {job.get('variants', 3)} (semilla {seed})")
        # SDXL is trained near one megapixel: larger textures are made at that size and then enlarged.
        native = width if width * height <= 1024 * 1024 else width // 2
        relief = None
        if job.get("layout"):
            # SDXL draws the stone surface it is good at; the layout is laid by rule (see assemble).
            # With a layout the prompt describes the stone's face; the courses and joints come from the rule.
            surface = "seamless close-up photographic texture of " + job["prompt"]
            # A surface with large shapes in it (a sweep, a blur, a big crack) makes a collage once cut into
            # blocks: try a few seeds and keep the first even one, or the most even.
            tries, took = [], 0.0
            for attempt in range(4):
                made, t = comfy.run(sdxl_seamless(surface + ", flat orthographic view, even diffuse lighting, highly detailed",
                                                  SURFACE_NEGATIVE, min(native, 1024), seed + attempt * 7919,
                                                  f"orq/{job['name']}_superficie"))
                took += t
                candidate = Image.open(io.BytesIO(made[0][1])).convert("RGB")       # graded once, below
                score = surface_structure(candidate)
                tries.append((score, attempt, candidate))
                if score <= 0.08:
                    break
                say(f"superficie {i + 1} con formas grandes ({score:.2f}); otra semilla")
            score, attempt, surface_img = min(tries, key=lambda t: t[0])
            surface_img.save(out / f"{job['name']}_v{i + 1:02d}_superficie.jpg", quality=90)
            if job["layout"] == "plaster":
                made, t = comfy.run(sdxl_seamless("seamless close-up photographic texture of " + STONE_FACE +
                                                  ", flat orthographic view, even diffuse lighting, highly detailed",
                                                  SURFACE_NEGATIVE, min(native, 1024), seed + 31, f"orq/{job['name']}_piedra"))
                took += t
                stone_img = Image.open(io.BytesIO(made[0][1])).convert("RGB")
                assembled, relief = plaster_over(surface_img, stone_img, seed)
            else:
                assembled, relief = assemble(surface_img, job["layout"], seed, native, native * height // width)
            buf = io.BytesIO()
            assembled.save(buf, format="PNG")
            made = [("aparejo", buf.getvalue())]
        else:
            made, took = comfy.run(sdxl_seamless(prompt, negative, native, seed, f"orq/{job['name']}",
                                                 height=native * height // width, axis=axis))
        seconds.append(round(took, 1))
        color = grade(Image.open(io.BytesIO(made[0][1])).convert("RGB"), job.get("grade"))
        if target:
            color = tone(color, target, floor)
        tag = f"_v{i + 1:02d}"
        sizes = {native: color}
        if native < width or job.get("upscale"):
            say(f"amplía {tag[1:]} al doble con Real-ESRGAN sin romper la repetición")
            sizes[native * 2] = upscale_tiling(comfy, color, out, f"{job['name']}{tag}", axis)
        files = []
        for size, im in sorted(sizes.items()):
            suffix_size = "" if size == min(sizes) else f"_{size}"
            if relief is not None:
                rel = relief if relief.shape == (im.height, im.width) else np.asarray(
                    Image.fromarray((relief * 65535).astype(np.uint16)).resize(im.size, Image.BICUBIC)
                ).astype(np.float32) / 65535
                normal, ms = layout_maps(im, rel, job.get("roughness", 0.75))
            else:
                normal, ms = derived_maps(im, job.get("roughness", 0.75), wrap_y=not trim, metal=job.get("metal", False))
            for suffix, layer in (("BC", im), ("N", normal), ("MS", ms)):
                name = f"{job['name']}{tag}_{suffix}{suffix_size}.png"
                layer.save(out / name)
                files.append(name)
        mosaic_path = out / f"{job['name']}{tag}_mosaico.jpg"
        (mosaic(color, 3, 1) if trim else mosaic(color)).save(mosaic_path, quality=88)
        review.append(mosaic_path.name)
        lum = luminance_linear(color)
        variants.append({"variant": tag[1:], "files": files, "seam": seam_score(np.asarray(color)),
                         "luminance": {"mean": round(float(lum.mean()), 3), "p2": round(float(np.percentile(lum, 2)), 3)},
                         "sizes": sorted(sizes)})
    notes = ["MS de URP Lit: " + ("metálico en R donde el metal está desnudo (el óxido y la mugre no)" if job.get("metal")
                                    else "metálico 0 en R") +
             ", oclusión de cavidad en G (asigna el mismo MS como Occlusion Map), suavidad en A.",
             "Normal y MS calculados del color: una aproximación. Los mosaicos repiten la textura para ver la costura."]
    if target:
        notes.append(f"Luminancia media ajustada a {target} (lineal) y juntas a {floor} como mínimo.")
    return {"variants": variants, "seconds_each": seconds, "review_images": review, "notes": notes}


def write_maps(maps: dict[str, Image.Image], out: Path, base_name: str, size: int) -> list[str]:
    written = []
    for suffix, im in maps.items():
        im = im if im.size[0] == size else im.resize((size, size), Image.LANCZOS)
        path = out / f"{base_name}_{suffix}.png"
        im.save(path)
        written.append(path.name)
    return written


def baked_maps(baked: dict, job: dict, notes: list) -> dict[str, Image.Image]:
    """URP Lit maps from what Blender baked onto the rebuilt mesh: colour, normals (OpenGL, like Blender),
    and the generator's occlusion/roughness/metallic image (glTF: occlusion R, roughness G, metallic B)."""
    base = Image.open(baked["BC"]).convert("RGB")
    if not job.get("keep_highlights", False):
        base = clamp_highlights(base)
    normal = Image.open(baked["N"]).convert("RGB")
    size = base.size
    if baked.get("ORM"):
        orm = np.asarray(Image.open(baked["ORM"]).convert("RGB").resize(size)).astype(np.float32) / 255
        occ, rough, metal = orm[..., 0], orm[..., 1], orm[..., 2]
        if occ.mean() < 0.05:            # no occlusion in that image
            occ = np.ones_like(occ)
    else:
        occ, rough, metal = (np.ones(size[::-1], np.float32), np.full(size[::-1], 0.8, np.float32),
                             np.zeros(size[::-1], np.float32))
    if not job.get("metal", False):
        metal = np.zeros_like(metal)
        # Matte unless it is metal: the generator often makes wood or
        # stone shine like varnish.
        rough = np.maximum(rough, 0.6)
    ms = np.zeros((size[1], size[0], 4), np.uint8)
    ms[..., 0] = (metal * 255).astype(np.uint8)
    ms[..., 1] = (occ * 255).astype(np.uint8)
    ms[..., 3] = ((1 - rough) * 255).astype(np.uint8)
    return {"BC": base, "N": normal, "MS": Image.fromarray(ms, "RGBA")}


DECAL_FRAMING = (", filling the whole frame, top-down orthographic view, flat even diffuse lighting, no shadows, "
                 "photographic texture scan, highly detailed")


def blob_mask(h: int, w: int, seed: int, vertical: bool = False) -> np.ndarray:
    """An irregular patch: smooth noise plus a pull towards the centre, cut with a soft edge, zero at the
    borders. Every seed gives another outline. ``vertical`` stretches the noise downwards, for streaks
    that run with gravity instead of branching like a dead tree."""
    from scipy.ndimage import gaussian_filter
    rng = np.random.default_rng(seed)
    sy, sx = (min(h, w) / 3, min(h, w) / 22) if vertical else (min(h, w) / 9, min(h, w) / 9)
    noise = gaussian_filter(rng.standard_normal((h, w)), (sy, sx))
    noise += 0.5 * gaussian_filter(rng.standard_normal((h, w)), (sy / 3, sx / 3))
    noise = (noise - noise.mean()) / max(noise.std(), 1e-6)
    yy, xx = np.mgrid[0:h, 0:w]
    r = np.sqrt(((xx - w / 2) / (w / 2)) ** 2 + ((yy - h / 2) / (h / 2)) ** 2)
    field = noise * 0.45 + (1 - r * 1.25)
    soft = np.clip((field - 0.05) / 0.25, 0, 1)
    border = np.clip((0.98 - r) / 0.12, 0, 1)
    soft = soft * border
    return soft * soft * (3 - 2 * soft)


def streaks(rgb: np.ndarray) -> np.ndarray:
    """Pull a stain down the wall: average each pixel with what lies above it, so dark marks trail
    vertically like water runoff."""
    from scipy.ndimage import uniform_filter1d
    h = rgb.shape[0]
    pulled = uniform_filter1d(rgb, size=max(3, h // 10), axis=0, origin=-(max(3, h // 10) // 2) + 1, mode="nearest")
    return np.minimum(rgb, pulled * 1.03)


def decal_key(rgb: np.ndarray) -> tuple[np.ndarray, str]:
    """How much each pixel belongs to the stain itself: the coloured part for something like moss, the part
    darker than its surroundings for grime and cracks."""
    from scipy.ndimage import gaussian_filter
    mx, mn = rgb.max(axis=2), rgb.min(axis=2)
    sat = (mx - mn) / np.maximum(mx, 1e-4)
    lum = rgb @ np.array([0.299, 0.587, 0.114], np.float32)
    if float(sat.mean()) > 0.22:
        return np.clip((gaussian_filter(sat, 1.5) - 0.12) / 0.25, 0, 1), "color"
    around = gaussian_filter(lum, max(rgb.shape[:2]) / 20)
    return np.clip((around - gaussian_filter(lum, 1.0) + 0.02) / 0.12, 0, 1), "oscuro"


def bleed_colour(rgb: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    """Colour under transparent pixels taken from the opaque ones nearby, so mipmaps show no light fringe."""
    from scipy.ndimage import gaussian_filter
    weight = gaussian_filter(alpha, 12) + 1e-4
    spread = np.dstack([gaussian_filter(rgb[..., c] * alpha, 12) / weight for c in range(3)])
    a = alpha[..., None]
    return rgb * a + spread * (1 - a)


def run_decal(job: dict, comfy: Comfy, out: Path) -> dict:
    """A patch with alpha (moss, grime, cracks) to lay over a wall or floor. SDXL draws the material filling
    the frame; an irregular outline cuts it out, and inside it the alpha follows the stain itself."""
    size = job.get("size", 512)
    prompt = job["prompt"] + DECAL_FRAMING
    negative = TEXTURE_NEGATIVE + (", " + job["negative"] if job.get("negative") else "")
    variants, seconds, review = [], [], []
    backdrop = Image.new("RGB", (size, size), (118, 116, 112))
    for i in range(job.get("variants", 3)):
        seed = job["seed"] + i * 3
        say(f"calcomanía {i + 1} de {job.get('variants', 3)} (semilla {seed})")
        made, took = comfy.run(sdxl_seamless(prompt, negative, 1024, seed, f"orq/{job['name']}", axis="none"))
        seconds.append(round(took, 1))
        raw = Image.open(io.BytesIO(made[0][1])).convert("RGB")
        drawn = np.asarray(raw).astype(np.float32) / 255
        if job.get("vertical"):
            drawn = streaks(drawn)
        key, mode = decal_key(drawn)                                           # on the colour as drawn
        rgb = np.asarray(grade(Image.fromarray((drawn * 255).astype(np.uint8)), job.get("grade") or "apagado")
                         ).astype(np.float32) / 255
        # Grime and cracks are only their dark marks: the light stone around them must not show (it read as
        # a white patch on the wall). Moss keeps a little of its stony ground.
        base_alpha = 0.35 if mode == "color" else 0.04
        alpha = blob_mask(*rgb.shape[:2], seed, bool(job.get("vertical"))) * (base_alpha + (1 - base_alpha) * key)
        color = bleed_colour(rgb, alpha)
        tag = f"_v{i + 1:02d}"
        big = Image.fromarray((np.dstack([color, alpha]) * 255).astype(np.uint8), "RGBA")
        small = big.resize((size, size), Image.LANCZOS)
        normal, ms = derived_maps(small.convert("RGB"), job.get("roughness", 0.85))
        ms_arr = np.asarray(ms).copy()
        ms_arr[..., 3] = (ms_arr[..., 3].astype(np.float32) * np.asarray(small)[..., 3] / 255).astype(np.uint8)
        files = []
        for suffix, layer in (("BC", small), ("N", normal), ("MS", Image.fromarray(ms_arr, "RGBA"))):
            name = f"{job['name']}{tag}_{suffix}.png"
            layer.save(out / name)
            files.append(name)
        # For the reviewer: the decal over mid-grey stone tone, as it will be seen.
        shown = backdrop.copy()
        shown.paste(small, (0, 0), small)
        view = out / f"{job['name']}{tag}_sobre_piedra.jpg"
        shown.save(view, quality=90)
        review.append(view.name)
        border = float(max(alpha[0].max(), alpha[-1].max(), alpha[:, 0].max(), alpha[:, -1].max()))
        variants.append({"variant": tag[1:], "files": files, "coverage": round(float((alpha > 0.5).mean()), 3),
                         "border_alpha": round(border, 3), "key": mode, "sizes": [size]})
    notes = ["Calcomanía con alfa en el BC (RGBA): úsala con un Decal Projector de URP o un quad con material transparente.",
             "Contorno irregular distinto en cada variante, a cero en los bordes (border_alpha 0 = sin borde cuadrado); "
             "dentro, el alfa sigue la mancha: lo verde en el musgo, lo oscuro en la mugre y las grietas.",
             "El color bajo lo transparente se extiende desde lo opaco: sin halo en los mipmaps."]
    return {"variants": variants, "seconds_each": seconds, "review_images": review, "notes": notes}


def run_prop(job: dict, comfy: Comfy, out: Path) -> dict:
    notes = []
    image = Path(job["image"]) if job.get("image") else None
    if image is None:
        say("no hay imagen de partida: genera un concepto primero")
        made, _ = comfy.run(z_image(job["prompt"] + CONCEPT_FRAMING, 1024, 1024, job["seed"], f"orq/{job['name']}_concepto"))
        image = out / f"{job['name']}_concepto.png"
        image.write_bytes(made[0][1])
        notes.append("Concepto generado con Z-Image a partir del encargo, sin elegir entre variantes: si la forma no convence, "
                     "pide antes un ticket concept y pasa aquí la imagen elegida con --image.")
    elif not image.exists():
        raise RuntimeError(f"no existe la imagen de partida {image}")
    say("sube la imagen y lee los nodos de ComfyUI")
    info = comfy.get("/object_info", timeout=120)
    name = comfy.upload(image)
    tex = job.get("size", 1024)
    say(f"TRELLIS.2: malla 3D con {job.get('faces', 4000)} triángulos como máximo y texturas de {max(tex, 2048)}")
    made, took = comfy.run(trellis(info, name, job.get("faces", 4000), max(tex, 2048), f"orq/{job['name']}", job["seed"],
                                   job.get("segmenter") or "pec"), timeout=2400)
    glb = next((data for key, data in made if key.startswith("322:") and key.endswith(".glb")), None)
    if glb is None:
        raise RuntimeError("TRELLIS.2 no devolvió el modelo final")
    glb_path = out / f"{job['name']}.glb"
    glb_path.write_bytes(glb)
    doc, binary = glb_parts(glb)
    stats = glb_stats(doc)
    stats["uv_islands"] = uv_islands(doc, binary)
    textures = glb_textures(doc, binary)
    base_name = job["name"].replace("SM_", "T_", 1) if job["name"].startswith("SM_") else f"T_{job['name']}"
    mr = np.asarray(textures["mr"].convert("RGB")).astype(np.float32) / 255
    metallic, rough = mr[..., 2], mr[..., 1]
    if not job.get("metal", False):
        if metallic.mean() > 0.05:
            notes.append(f"Metálico puesto a 0: TRELLIS.2 estimó {metallic.mean():.2f} de media, un error en piedra o madera. "
                         "Pide --metal si el objeto es de metal.")
        metallic = np.zeros_like(metallic)
    ms = np.zeros((*metallic.shape, 4), np.uint8)
    ms[..., 0] = (metallic * 255).astype(np.uint8)
    ms[..., 1] = 255
    if "occlusion" in textures:          # glTF keeps occlusion in R of its own map; URP Lit reads it from G
        occ = np.asarray(textures["occlusion"].convert("RGB"))[..., 0]
        if occ.shape == ms.shape[:2]:
            ms[..., 1] = occ
    ms[..., 3] = ((1 - rough) * 255).astype(np.uint8)
    base = textures["base"].convert("RGB")
    if not job.get("keep_highlights", False):
        base = clamp_highlights(base)
        notes.append("Brillos recortados en el color (percentil 98): quita la luz que el generador hornea como manchas blancas.")
    base = lift(base, job.get("luminance") or 0.0, job.get("floor") if job.get("floor") is not None else 0.05)
    maps = {"BC": base, "N": textures["normal"].convert("RGB"), "MS": Image.fromarray(ms, "RGBA")}
    written = write_maps(maps, out, base_name, tex)
    result = {"glb": glb_path.name, "mesh": stats, "maps": written, "seconds": round(took, 1), "notes": notes, "review_images": []}
    blender = job.get("blender")
    if blender and Path(blender).exists():
        rebake = tex if job.get("rebake", True) else 0
        say("Blender: " + ("malla con pocas islas de UV y mapas horneados, " if rebake else "") +
            "FBX con los ejes de Unity y fotos para la revisión")
        done = subprocess.run([blender, "--background", "--factory-startup", "--python", job["blender_script"], "--",
                               str(glb_path), str(out / f"{job['name']}.fbx"), job["name"], str(job.get("height_m") or 0),
                               str(rebake), str(job.get("budget") or 0), str(job.get("luminance") or 0),
                               str(job.get("floor") if job.get("floor") is not None else 0.05)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
        line = next((l for l in done.stdout.splitlines() if l.startswith("RESULT ")), None)
        if line:
            fbx = json.loads(line[7:])
            result["fbx"] = Path(fbx["fbx"]).name
            result["fbx_mesh"] = {k: fbx[k] for k in ("triangles", "vertices", "uv_layers", "uv_islands", "size_m")}
            result["review_images"] = [Path(p).name for p in fbx["renders"]]
            if fbx.get("albedo"):
                a = fbx["albedo"]
                notes.append(f"Albedo lineal medio del color {a.get('before')} -> {a.get('after')} "
                             f"(mínimo pedido {job.get('luminance') or 'ninguno'}, suelo {job.get('floor') or 0.05}).")
            if fbx.get("needles_removed"):
                notes.append(f"Quitadas {fbx['needles_removed']} caras o aristas sueltas en forma de aguja.")
            if fbx.get("rebake_skipped"):
                notes.append(f"Malla sin rehacer: {fbx['rebake_skipped']} (silueta perdida {fbx.get('rebuild_strays')}); "
                             f"quedan la malla y las {stats['uv_islands']} islas de UV del generador.")
            unwrap = fbx.get("unwrap") or []
            if len(unwrap) > 1:
                notes.append("Despliegue de UV: " + " -> ".join(f"{m} ({q:.0%} aplastado)" for m, q in unwrap) +
                             f"; queda {unwrap[-1][0]} con {fbx.get('uv_islands')} islas.")
            baked = fbx.get("baked") or {}
            if baked.get("BC") and baked.get("N"):
                maps = baked_maps(baked, job, notes)
                result["maps"] = write_maps(maps, out, base_name, tex)
                for p in baked.values():
                    Path(p).unlink(missing_ok=True)
                notes.append(f"Malla rehecha para el motor: islas de UV {stats['uv_islands']} -> {fbx['uv_islands']}, "
                             f"mapas horneados de la malla del generador. El GLB es la malla original, sin tocar.")
        else:
            notes.append("Blender no exportó el FBX: " + (done.stderr or done.stdout)[-400:])
    else:
        notes.append("Sin Blender: no hay FBX ni fotos; queda el GLB.")
    if image.exists():
        shutil.copy(image, out / f"{job['name']}_imagen_de_partida.png")
        result["review_images"].insert(0, f"{job['name']}_imagen_de_partida.png")
    return result


def main() -> int:
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    out = Path(job["out_dir"])
    out.mkdir(parents=True, exist_ok=True)
    models = Path(job["comfy_root"]) / "models"
    needed = dict(MODELS[job["type"]])
    if job["type"] in ("texture", "trim") and (job.get("upscale") or job.get("size", 1024) > 1024):
        needed.update(MODELS["upscale"])
    missing = {rel: url for rel, url in needed.items() if not (models / rel).exists()
               and not (job["type"] == "prop" and "pixal3d" in rel)}
    result = {"ok": False, "type": job["type"], "name": job["name"], "generator": GENERATOR[job["type"]]}
    try:
        if missing:
            raise RuntimeError("faltan modelos en " + str(models) + ": " +
                               "; ".join(f"{rel} ({url})" for rel, url in missing.items()))
        comfy = Comfy(job["comfy_url"])
        with VramPeak() as vram:
            started = time.time()
            made = {"concept": run_concept, "texture": run_texture, "trim": run_texture, "decal": run_decal,
                    "prop": run_prop}[job["type"]](job, comfy, out)
        result.update(made)
        result.update({"ok": True, "total_seconds": round(time.time() - started, 1), "vram_peak_mb": vram.peak})
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    (out / "resultado.json").write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
    print("RESULTADO " + json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
