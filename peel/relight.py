"""Depth-banded relighting.

A depth map splits the picture into far / middle / near bands. Every band gets its own grade (exposure,
temperature, tint, saturation, contrast, colour wash) and its own share of an AI-relit version of the whole
picture (Klein: sunset, night, ...), so "keep the foreground at noon, turn the skyline to dusk" is one slider.
"""
from __future__ import annotations

import numpy as np
from PIL import Image

from . import graphs, select
from .imgutil import hex_to_rgb

KEEP = "keep the scene geometry and every object exactly the same"
MOODS = {
    "sunset": ("黃昏", f"change the lighting to golden hour sunset, warm low sun, long shadows, orange sky, {KEEP}"),
    "night": ("夜晚", f"change the time to night, dark blue sky, street lamps and windows glowing warm, {KEEP}"),
    "day": ("正午", f"change the lighting to bright clear midday, neutral white sunlight, blue sky, soft short shadows, {KEEP}"),
    "overcast": ("陰天", f"change the lighting to a soft overcast day, grey sky, diffuse light without hard shadows, {KEEP}"),
    "blue": ("藍調時刻", f"change the time to blue hour just after sunset, deep blue ambient light, first lights turning on, {KEEP}"),
    "neon": ("霓虹夜", f"change the time to night lit by pink and cyan neon signs, wet reflective ground, {KEEP}"),
}

NEUTRAL = {"exposure": 0.0, "temperature": 0.0, "tint": 0.0, "saturation": 1.0, "contrast": 1.0,
           "wash": "#000000", "wash_amount": 0.0, "ai": 0.0}


def _band(**kw) -> dict:
    return {**NEUTRAL, **kw}


# bands are listed far -> near
PRESETS = {
    "原圖": {"mood": None, "bands": [_band(), _band(), _band()]},
    "白天": {"mood": None, "bands": [_band(exposure=0.25, temperature=-0.12, saturation=0.92), _band(exposure=0.12),
                                    _band(contrast=1.06, saturation=1.05)]},
    "黃昏": {"mood": None, "bands": [
        _band(exposure=-0.05, temperature=0.6, tint=0.12, saturation=1.2, wash="#FF9A4A", wash_amount=0.3),
        _band(exposure=-0.45, temperature=0.42, saturation=1.05, wash="#E0763A", wash_amount=0.28),
        _band(exposure=-0.9, temperature=0.25, contrast=1.1, wash="#7A3B1E", wash_amount=0.3)]},
    "夜晚": {"mood": None, "bands": [
        _band(exposure=-1.9, temperature=-0.55, saturation=0.55, wash="#22346E", wash_amount=0.5),
        _band(exposure=-1.6, temperature=-0.45, saturation=0.6, wash="#1B2A5C", wash_amount=0.45),
        _band(exposure=-1.3, temperature=-0.35, saturation=0.7, contrast=1.08, wash="#16224A", wash_amount=0.4)]},
    "黃昏（AI）": {"mood": "sunset", "bands": [_band(ai=1.0), _band(ai=1.0), _band(ai=1.0)]},
    "夜晚（AI）": {"mood": "night", "bands": [_band(ai=1.0), _band(ai=1.0), _band(ai=1.0)]},
    "遠景黃昏、近景白天": {"mood": "sunset", "bands": [_band(ai=1.0), _band(ai=0.55), _band(ai=0.0)]},
    "遠景入夜、近景留光": {"mood": "night", "bands": [_band(ai=1.0), _band(ai=0.7), _band(ai=0.15, exposure=-0.2)]},
}


def default_settings(preset: str = "原圖") -> dict:
    p = PRESETS[preset]
    return {"cuts": [0.34, 0.67], "soft": 0.12, "mood": p["mood"], "bands": [dict(b) for b in p["bands"]]}


def bands(depth: np.ndarray, cuts=(0.34, 0.67), soft: float = 0.12, rgb: np.ndarray | None = None) -> list[np.ndarray]:
    """Soft masks far -> near that sum to 1. `cuts` are area shares (0.34 = the farthest third of the pixels),
    `soft` the transition width as a share of the depth range. With `rgb` the masks are snapped to image edges."""
    qs = np.quantile(depth, sorted(float(np.clip(c, 0.01, 0.99)) for c in cuts))
    width = max(1e-3, soft * float(depth.max() - depth.min()))
    steps = []
    for q in qs:
        s = np.clip((depth - q) / width + 0.5, 0.0, 1.0)
        s = s * s * (3 - 2 * s)
        steps.append(np.minimum(s, steps[-1]) if steps else s)
    edges = [np.ones_like(depth)] + steps + [np.zeros_like(depth)]
    masks = [edges[i] - edges[i + 1] for i in range(len(steps) + 1)]
    if rgb is not None:
        r = max(4, int(0.006 * max(depth.shape)))
        masks = [np.clip(select.guided_filter(rgb, m, r, 1e-3), 0, 1) for m in masks]
        total = np.maximum(sum(masks), 1e-4)
        masks = [m / total for m in masks]
    return masks


def grade(x: np.ndarray, p: dict) -> np.ndarray:
    """x: float32 0..1 RGB. Exposure in stops; temperature / tint -1..1 (warm, magenta positive)."""
    lin = np.power(np.clip(x, 0, 1), 2.2) * (2.0 ** float(p.get("exposure", 0)))
    t, g = float(p.get("temperature", 0)), float(p.get("tint", 0))
    lin = lin * np.array([1 + 0.4 * t, 1 - 0.25 * g, 1 - 0.4 * t], np.float32)
    out = np.power(np.clip(lin, 0, None), 1 / 2.2)
    out = (out - 0.5) * float(p.get("contrast", 1)) + 0.5
    lum = (out @ np.array([0.299, 0.587, 0.114], np.float32))[..., None]
    out = lum + (out - lum) * float(p.get("saturation", 1))
    a = float(p.get("wash_amount", 0))
    if a > 0:
        wash = np.array(hex_to_rgb(p.get("wash", "#000000")), np.float32) / 255.0
        out = out * (1 - a) + out * wash * a
    return np.clip(out, 0, 1)


def _graded(rgb: np.ndarray, settings: dict, variant: np.ndarray | None) -> list[np.ndarray]:
    x = rgb.astype(np.float32) / 255.0
    v = variant.astype(np.float32) / 255.0 if variant is not None else None
    out = []
    for p in settings["bands"]:
        ai = float(p.get("ai", 0)) if v is not None else 0.0
        out.append(grade(x * (1 - ai) + v * ai if ai > 0 else x, p))
    return out


def apply(rgb: np.ndarray, depth: np.ndarray, settings: dict, variant: np.ndarray | None = None) -> np.ndarray:
    """variant: the AI-relit picture for settings["mood"], same size as rgb (None = grades only)."""
    masks = bands(depth, settings["cuts"], settings["soft"], rgb)
    out = sum(g * m[..., None] for g, m in zip(_graded(rgb, settings, variant), masks))
    return (np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8)


def split(rgb: np.ndarray, depth: np.ndarray, settings: dict, variant: np.ndarray | None = None) -> list[Image.Image]:
    """One RGBA layer per band, far -> near. Stacked with normal blending they give exactly apply()'s result:
    a layer's alpha is its mask divided by what the layers above leave uncovered."""
    masks = bands(depth, settings["cuts"], settings["soft"], rgb)
    graded = _graded(rgb, settings, variant)
    layers, above = [], np.zeros_like(depth)
    for g, m in zip(graded[::-1], masks[::-1]):  # near first
        alpha = np.clip(m / np.maximum(1 - above, 1e-4), 0, 1)
        above = above + m
        rgba = np.dstack([(g * 255 + 0.5).astype(np.uint8), (alpha * 255 + 0.5).astype(np.uint8)])
        layers.append(Image.fromarray(rgba, "RGBA"))
    return layers[::-1]


def ai_variant(comfy, rgb: np.ndarray, prompt: str, progress=None) -> np.ndarray:
    """Whole picture relit by Klein, resized back to the input size."""
    from .edit import fit_dims
    h, w = rgb.shape[:2]
    tw, th = fit_dims(w, h, 1.0)
    name = comfy.upload(Image.fromarray(rgb).resize((tw, th), Image.LANCZOS), "relight")
    out = comfy.run(graphs.klein_edit([name], prompt, megapixels=tw * th / (1024 * 1024), size=(tw, th)),
                    on_progress=progress)["out"][0]
    return np.asarray(out.convert("RGB").resize((w, h), Image.LANCZOS))


def mood_prompt(mood: str) -> str:
    return MOODS[mood][1] if mood in MOODS else f"change the lighting: {mood}, {KEEP}"
