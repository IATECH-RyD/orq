"""Generating game assets with ComfyUI. ``comfy_job.py`` runs inside ComfyUI's own Python."""

from pathlib import Path

HERE = Path(__file__).parent
JOB_SCRIPT = HERE / "comfy_job.py"
BLENDER_SCRIPT = HERE / "blender_glb.py"
NODES = HERE / "comfy_nodes"
