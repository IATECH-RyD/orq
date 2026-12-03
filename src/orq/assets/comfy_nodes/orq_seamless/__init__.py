"""Textures that really tile: circular padding in the model's and the VAE's convolutions.

With circular padding every convolution sees the opposite edge of the image as its neighbour, so what is
generated already continues across the edges: there is no seam to repair afterwards. ``axis`` picks which
edges: ``both`` for a material that repeats in every direction, ``x`` for a trim strip (a skirting or a
cornice) that repeats along a wall but has a top and a bottom.

It only works for models built from convolutions (SDXL, SD 1.5); on a pure transformer (Z-Image, FLUX) it
has no effect. It changes the model held in memory: run it with ``axis`` = ``none``, or restart ComfyUI,
to go back. Installed by orq into ComfyUI's ``custom_nodes``.
"""

import torch
import torch.nn.functional as F

AXES = ["both", "x", "none"]


def _pair(value):
    return tuple(value) if isinstance(value, (tuple, list)) else (value, value)


def _set_padding(module: torch.nn.Module, axis: str) -> int:
    changed = 0
    for layer in module.modules():
        if not isinstance(layer, torch.nn.Conv2d):
            continue
        # Undo whatever a previous run did, so the node can be applied again with another axis.
        if "_conv_forward" in layer.__dict__:
            del layer.__dict__["_conv_forward"]
        if hasattr(layer, "_orq_padding"):
            layer.padding = layer._orq_padding
        layer.padding_mode = "zeros"
        if axis == "both":
            layer.padding_mode = "circular"
        elif axis == "x" and not isinstance(layer.padding, str):
            ph, pw = _pair(layer.padding)
            layer._orq_padding = layer.padding

            def conv(input, weight, bias, *_args, _layer=layer, _ph=ph, _pw=pw, **_kwargs):
                input = F.pad(input, (_pw, _pw, 0, 0), mode="circular")
                input = F.pad(input, (0, 0, _ph, _ph), mode="constant")
                return F.conv2d(input, weight, bias, _layer.stride, 0, _layer.dilation, _layer.groups)

            layer._conv_forward = conv
        changed += 1
    return changed


class SeamlessModel:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"model": ("MODEL",), "axis": (AXES, {"default": "both"})}}

    RETURN_TYPES = ("MODEL",)
    FUNCTION = "apply"
    CATEGORY = "orq"

    def apply(self, model, axis):
        _set_padding(model.model.diffusion_model, axis)
        return (model,)


class SeamlessVAE:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"vae": ("VAE",), "axis": (AXES, {"default": "both"})}}

    RETURN_TYPES = ("VAE",)
    FUNCTION = "apply"
    CATEGORY = "orq"

    def apply(self, vae, axis):
        _set_padding(vae.first_stage_model, axis)
        return (vae,)


NODE_CLASS_MAPPINGS = {"OrqSeamlessModel": SeamlessModel, "OrqSeamlessVAE": SeamlessVAE}
NODE_DISPLAY_NAME_MAPPINGS = {"OrqSeamlessModel": "Seamless model (circular padding)",
                              "OrqSeamlessVAE": "Seamless VAE (circular padding)"}
