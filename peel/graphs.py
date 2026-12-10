"""API-format ComfyUI graph builders. Every builder returns a dict ready for POST /prompt.

Output nodes use fixed ids ("out", "out2") so callers can pick results by name.
"""
from __future__ import annotations

import json
import random

ZI_UNET = "zImageTurboQuantized_fp8E4m3fn.safetensors"
ZI_CLIP = "qwen_3_4b.safetensors"
ZI_VAE = "ae.safetensors"
ZI_CONTROL = "Z-Image-Turbo-Fun-Controlnet-Union-2.1-lite-2602-8steps.safetensors"
KL_UNET = "flux3-image-klein-int8-convrot.safetensors"
KL_CLIP = "qwen3vl_4b_int8_convrot.safetensors"
KL_VAE = "flux2-vae.safetensors"
LN16 = 2.77259  # ModelSamplingFlux shift = ln(alpha), alpha 16 (BFL reference workflow)
ZI_SAMPLER = {"steps": 9, "cfg": 1, "sampler_name": "res_multistep", "scheduler": "simple"}
KL_SAMPLER = {"steps": 16, "cfg": 1, "sampler_name": "euler", "scheduler": "simple", "denoise": 1}


def seed_of(seed: int | None) -> int:
    return random.randint(1, 2**48) if seed in (None, 0, -1) else int(seed)


class G:
    """Tiny graph builder: add(class_type, inputs) -> node id; link = [id, slot]."""

    def __init__(self) -> None:
        self.nodes: dict[str, dict] = {}

    def add(self, class_type: str, inputs: dict | None = None, id: str | None = None) -> str:
        nid = id or str(len(self.nodes) + 1)
        self.nodes[nid] = {"class_type": class_type, "inputs": dict(inputs or {})}
        return nid

    def out(self, image: list, id: str = "out") -> str:
        return self.add("PreviewImage", {"images": image}, id=id)


def _zimage(g: G) -> tuple[list, list, list]:
    unet = g.add("UNETLoader", {"unet_name": ZI_UNET, "weight_dtype": "default"})
    model = g.add("ModelSamplingAuraFlow", {"model": [unet, 0], "shift": 3})
    clip = g.add("CLIPLoader", {"clip_name": ZI_CLIP, "type": "lumina2", "device": "default"})
    vae = g.add("VAELoader", {"vae_name": ZI_VAE})
    return [model, 0], [clip, 0], [vae, 0]


def _zi_cond(g: G, clip: list, prompt: str) -> tuple[list, list]:
    pos = g.add("CLIPTextEncode", {"clip": clip, "text": prompt})
    neg = g.add("ConditioningZeroOut", {"conditioning": [pos, 0]})
    return [pos, 0], [neg, 0]


def _klein(g: G) -> tuple[list, list, list]:
    unet = g.add("UNETLoader", {"unet_name": KL_UNET, "weight_dtype": "default"})
    model = g.add("ModelSamplingFlux", {"model": [unet, 0], "max_shift": LN16, "base_shift": LN16, "width": 1024, "height": 1024})
    clip = g.add("CLIPLoader", {"clip_name": KL_CLIP, "type": "flux3", "device": "default"})
    vae = g.add("VAELoader", {"vae_name": KL_VAE})
    return [model, 0], [clip, 0], [vae, 0]


def _kl_cond(g: G, clip: list, prompt: str) -> tuple[list, list]:
    pos = g.add("CLIPTextEncode", {"clip": clip, "text": prompt})
    neg = g.add("CLIPTextEncode", {"clip": clip, "text": ""})
    return [pos, 0], [neg, 0]


def _load(g: G, name: str) -> list:
    return [g.add("LoadImage", {"image": name}), 0]


def _load_mask(g: G, name: str) -> list:
    return [g.add("ImageToMask", {"image": _load(g, name), "channel": "red"}), 0]


def zimage_t2i(prompt: str, width: int = 1024, height: int = 1024, seed: int | None = None, batch: int = 1) -> dict:
    g = G()
    model, clip, vae = _zimage(g)
    pos, neg = _zi_cond(g, clip, prompt)
    lat = g.add("EmptySD3LatentImage", {"width": width, "height": height, "batch_size": batch})
    ks = g.add("KSampler", {"model": model, "seed": seed_of(seed), **ZI_SAMPLER, "positive": pos, "negative": neg,
                            "latent_image": [lat, 0], "denoise": 1})
    g.out([g.add("VAEDecode", {"samples": [ks, 0], "vae": vae}), 0])
    return g.nodes


def zimage_inpaint(image: str, mask: str, prompt: str, seed: int | None = None, denoise: float = 0.9) -> dict:
    """Inpaint the white area of the mask (InpaintModelConditioning + DifferentialDiffusion)."""
    g = G()
    model, clip, vae = _zimage(g)
    pos, neg = _zi_cond(g, clip, prompt)
    dd = g.add("DifferentialDiffusion", {"model": model})
    cond = g.add("InpaintModelConditioning", {"positive": pos, "negative": neg, "vae": vae, "pixels": _load(g, image),
                                              "mask": _load_mask(g, mask), "noise_mask": True})
    ks = g.add("KSampler", {"model": [dd, 0], "seed": seed_of(seed), **ZI_SAMPLER, "positive": [cond, 0],
                            "negative": [cond, 1], "latent_image": [cond, 2], "denoise": denoise})
    g.out([g.add("VAEDecode", {"samples": [ks, 0], "vae": vae}), 0])
    return g.nodes


def zimage_control(image: str, prompt: str, mode: str = "depth", strength: float = 0.85, megapixels: float = 1.0,
                   seed: int | None = None) -> dict:
    """Structure-locked generation (white-box render -> photo). Outputs: out = result, out2 = control map."""
    g = G()
    model, clip, vae = _zimage(g)
    pos, neg = _zi_cond(g, clip, prompt)
    src = g.add("ImageScaleToTotalPixels", {"image": _load(g, image), "upscale_method": "lanczos",
                                            "megapixels": megapixels, "resolution_steps": 64})
    if mode == "canny":
        ctrl = g.add("Canny", {"image": [src, 0], "low_threshold": 0.1, "high_threshold": 0.3})
    else:
        ctrl = g.add("DepthAnythingV2Preprocessor", {"image": [src, 0], "ckpt_name": "depth_anything_v2_vitl.pth", "resolution": 1024})
    patch = g.add("ModelPatchLoader", {"name": ZI_CONTROL})
    cn = g.add("ZImageFunControlnet", {"model": model, "model_patch": [patch, 0], "vae": vae, "image": [ctrl, 0], "strength": strength})
    size = g.add("GetImageSize", {"image": [src, 0]})
    lat = g.add("EmptySD3LatentImage", {"width": [size, 0], "height": [size, 1], "batch_size": 1})
    ks = g.add("KSampler", {"model": [cn, 0], "seed": seed_of(seed), **{**ZI_SAMPLER, "steps": 8}, "positive": pos,
                            "negative": neg, "latent_image": [lat, 0], "denoise": 1})
    g.out([g.add("VAEDecode", {"samples": [ks, 0], "vae": vae}), 0])
    g.out([ctrl, 0], id="out2")
    return g.nodes


def depth_map(image: str, resolution: int = 1024, ckpt: str = "depth_anything_v2_vitl.pth") -> dict:
    g = G()
    g.out([g.add("DepthAnythingV2Preprocessor", {"image": _load(g, image), "ckpt_name": ckpt, "resolution": resolution}), 0])
    return g.nodes


def rembg(image: str, model: str = "u2net: general purpose") -> dict:
    """Saliency mask on the GPU. Output image = mask as greyscale."""
    g = G()
    sess = g.add("RemBGSession+", {"model": model, "providers": "CUDA"})
    rb = g.add("ImageRemoveBackground+", {"rembg_session": [sess, 0], "image": _load(g, image)})
    g.out([g.add("MaskToImage", {"mask": [rb, 1]}), 0])
    return g.nodes


def upscale_model(image: str, scale_to_4x: float = 1.0, model: str = "4x-UltraSharp.pth") -> dict:
    """Pure model upscale: 4x, then lanczos by scale_to_4x (0.5 gives 2x)."""
    g = G()
    up = g.add("UpscaleModelLoader", {"model_name": model})
    img = g.add("ImageUpscaleWithModel", {"upscale_model": [up, 0], "image": _load(g, image)})
    if scale_to_4x != 1.0:
        img = g.add("ImageScaleBy", {"image": [img, 0], "upscale_method": "lanczos", "scale_by": scale_to_4x})
    g.out([img, 0])
    return g.nodes


def upscale_tiled(image: str, prompt: str, scale_to_4x: float = 0.75, denoise: float = 0.25, seed: int | None = None,
                  tile: tuple[int, int] = (1152, 1152), overlap: int = 128, model: str = "4x-UltraSharp.pth") -> dict:
    """4x model upscale, rescale, then Z-Image tile-by-tile refinement with colour matching (ZI-18 recipe)."""
    g = G()
    zmodel, clip, vae = _zimage(g)
    pos, neg = _zi_cond(g, clip, prompt)
    up = g.add("UpscaleModelLoader", {"model_name": model})
    big = g.add("ImageUpscaleWithModel", {"upscale_model": [up, 0], "image": _load(g, image)})
    scaled = g.add("ImageScaleBy", {"image": [big, 0], "upscale_method": "lanczos", "scale_by": scale_to_4x})
    size = g.add("GetImageSize", {"image": [scaled, 0]})
    tiles = g.add("SplitImageToTileList", {"image": [scaled, 0], "tile_width": tile[0], "tile_height": tile[1], "overlap": overlap})
    enc = g.add("VAEEncodeTiled", {"pixels": [tiles, 0], "vae": vae, "tile_size": 1024, "overlap": 64,
                                   "temporal_size": 64, "temporal_overlap": 8})
    ks = g.add("KSampler", {"model": zmodel, "seed": seed_of(seed), "steps": 5, "cfg": 1, "sampler_name": "res_multistep",
                            "scheduler": "simple", "positive": pos, "negative": neg, "latent_image": [enc, 0], "denoise": denoise})
    dec = g.add("VAEDecodeTiled", {"samples": [ks, 0], "vae": vae, "tile_size": 1024, "overlap": 64,
                                   "temporal_size": 64, "temporal_overlap": 8})
    cm = g.add("ColorMatch", {"image_ref": [tiles, 0], "image_target": [dec, 0], "method": "mkl", "strength": 1, "multithread": True})
    merged = g.add("ImageMergeTileList", {"image_list": [cm, 0], "final_width": [size, 0], "final_height": [size, 1], "overlap": overlap})
    g.out([merged, 0])
    return g.nodes


def klein_t2i(prompt: str, width: int = 1024, height: int = 1024, seed: int | None = None) -> dict:
    g = G()
    model, clip, vae = _klein(g)
    pos, neg = _kl_cond(g, clip, prompt)
    lat = g.add("EmptyFlux2LatentImage", {"width": width, "height": height, "batch_size": 1})
    ks = g.add("KSampler", {"model": model, "seed": seed_of(seed), **KL_SAMPLER, "positive": pos, "negative": neg, "latent_image": [lat, 0]})
    g.out([g.add("VAEDecode", {"samples": [ks, 0], "vae": vae}), 0])
    return g.nodes


def klein_edit(images: list[str], prompt: str, seed: int | None = None, megapixels: float = 1.0,
               size: tuple[int, int] | None = None) -> dict:
    """Instruction edit (one image) or multi-reference composition (several).

    Output size follows the first image scaled to `megapixels`, unless `size` is given.
    """
    g = G()
    model, clip, vae = _klein(g)
    pos, neg = _kl_cond(g, clip, prompt)
    loads = [_load(g, name) for name in images]
    if size is None:
        scaled = g.add("ImageScaleToTotalPixels", {"image": loads[0], "upscale_method": "lanczos",
                                                   "megapixels": megapixels, "resolution_steps": 16})
        dims = g.add("GetImageSize", {"image": [scaled, 0]})
        lat = g.add("EmptyFlux2LatentImage", {"width": [dims, 0], "height": [dims, 1], "batch_size": 1})
    else:
        lat = g.add("EmptyFlux2LatentImage", {"width": size[0], "height": size[1], "batch_size": 1})
    ref_in = {"positive": pos, "negative": neg, "vae": vae, "resolution": "resize", "resolution.megapixels": megapixels}
    ref_in.update({f"images.image{i}": img for i, img in enumerate(loads)})
    ref = g.add("ReferenceMultiLatent", ref_in)
    ks = g.add("KSampler", {"model": model, "seed": seed_of(seed), **KL_SAMPLER, "positive": [ref, 0], "negative": [ref, 1],
                            "latent_image": [lat, 0]})
    g.out([g.add("VAEDecode", {"samples": [ks, 0], "vae": vae}), 0])
    return g.nodes


def klein_layout(scene: str, elements: list[dict], width: int = 1024, height: int = 1024, seed: int | None = None) -> dict:
    """Layout-controlled generation: `scene` refers to elements as <obj_1>..; bbox = [y0, x0, y1, x1] on a 0-1000 grid."""
    g = G()
    model, clip, vae = _klein(g)
    boxes = g.add("CreateBoundingBoxes", {"bboxes": json.dumps(elements, ensure_ascii=False), "width": width, "height": height})
    layout = g.add("Flux3LayoutPrompt", {"prompt": scene, "element": [boxes, 0]})
    pos = g.add("CLIPTextEncode", {"clip": clip, "text": [layout, 0]})
    neg = g.add("CLIPTextEncode", {"clip": clip, "text": ""})
    lat = g.add("EmptyFlux2LatentImage", {"width": width, "height": height, "batch_size": 1})
    ks = g.add("KSampler", {"model": model, "seed": seed_of(seed), **KL_SAMPLER, "positive": [pos, 0], "negative": [neg, 0],
                            "latent_image": [lat, 0]})
    g.out([g.add("VAEDecode", {"samples": [ks, 0], "vae": vae}), 0])
    return g.nodes
