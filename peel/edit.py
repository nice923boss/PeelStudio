"""Edits: instruction edit through FLUX Klein with crop-and-stitch and change protection, exact-hex recolour."""
from __future__ import annotations

import logging

import cv2
import numpy as np
from PIL import Image

from . import gpu, graphs, select
from .comfy import Comfy
from .imgutil import bbox_of, blend, changed_ratio, digest, dilate, feather, hex_to_rgb, pad_box, rgb_to_hex

log = logging.getLogger("peel.edit")

MATERIALS = {
    "木頭": "natural oak wood with visible grain", "大理石": "white Carrara marble with grey veins", "玻璃": "clear transparent glass",
    "皮革": "brown full grain leather", "水泥": "raw grey concrete", "絨布": "soft velvet fabric", "塑膠": "matte coloured plastic",
    "不鏽鋼": "brushed stainless steel", "陶瓷": "glossy white glazed ceramic", "黃金": "polished gold", "黃銅": "polished brass metal",
    "青花瓷": "blue and white Chinese porcelain with hand painted cobalt floral patterns",
}


def fit_dims(w: int, h: int, megapixels: float = 1.0, step: int = 16) -> tuple[int, int]:
    """Size near `megapixels` with the same aspect, both sides multiples of `step`."""
    s = (megapixels * 1024 * 1024 / (w * h)) ** 0.5
    return max(step * 16, round(w * s / step) * step), max(step * 16, round(h * s / step) * step)


def _lab(rgb: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)


def _delta(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    d = _lab(a) - _lab(b)
    d[..., 0] *= 100 / 255  # OpenCV stores L in 0..255
    return cv2.GaussianBlur(np.sqrt((d ** 2).sum(axis=2)), (0, 0), 2)


def match_drift(src: np.ndarray, out: np.ndarray, keep: np.ndarray) -> np.ndarray:
    """Diffusion edits drift in global colour. Fit a per-channel gain/offset on the pixels that should be
    unchanged (`keep`, bool) and apply it to the whole result so that the stitch is invisible."""
    if keep.sum() < 500:
        return out
    a, b = _lab(src), _lab(out)
    res = b.copy()
    for c in range(3):
        x, y = b[..., c][keep], a[..., c][keep]
        sx = x.std()
        gain = float(np.clip(y.std() / sx, 0.85, 1.18)) if sx > 1e-3 else 1.0
        res[..., c] = (b[..., c] - x.mean()) * gain + y.mean()
    return cv2.cvtColor(np.clip(res, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB)


def _membrane(values: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """Smooth interpolation of `values` (H, W, C) from the valid pixels into the rest (push-pull pyramid)."""
    v, wgt = values * valid[..., None], valid.astype(np.float32)
    levels = []
    while min(wgt.shape) > 1:
        levels.append((v, wgt))
        half = (max(1, wgt.shape[1] // 2), max(1, wgt.shape[0] // 2))
        v, wgt = cv2.resize(v, half, interpolation=cv2.INTER_AREA), cv2.resize(wgt, half, interpolation=cv2.INTER_AREA)
    cur = v / np.maximum(wgt, 1e-6).reshape(*wgt.shape, 1)
    for v_l, w_l in reversed(levels):
        up = cv2.resize(cur, (w_l.shape[1], w_l.shape[0]), interpolation=cv2.INTER_LINEAR).reshape(v_l.shape)
        a = np.clip(w_l, 0, 1)[..., None]
        cur = v_l / np.maximum(w_l, 1e-6)[..., None] * a + up * (1 - a)
    return cur


def seam_free(src: np.ndarray, out: np.ndarray, m: np.ndarray) -> np.ndarray:
    """Poisson-style stitch. The tone difference between the edit and the original, measured around the
    replaced area `m`, is spread smoothly across that area and subtracted, so the new pixels meet their
    surroundings without a visible step or patch."""
    hole = m > 0.02
    if not hole.any() or hole.mean() > 0.85:
        return out
    h, w = m.shape
    s = max(1, round(max(h, w) / 256))  # the correction is smooth: solve it on a small grid
    size = (max(8, w // s), max(8, h // s))
    diff = cv2.resize(out.astype(np.float32) - src.astype(np.float32), size, interpolation=cv2.INTER_AREA)
    valid = cv2.resize(hole.astype(np.float32), size, interpolation=cv2.INTER_AREA) < 0.01
    if valid.sum() < 16:
        return out
    corr = cv2.resize(cv2.GaussianBlur(_membrane(diff, valid), (0, 0), 1.0), (w, h), interpolation=cv2.INTER_CUBIC)
    return np.clip(out.astype(np.float32) - corr, 0, 255).astype(np.uint8)


def change_mask(src: np.ndarray, out: np.ndarray, thr: float = 7.0) -> np.ndarray:
    """Where did the edit really change something? (soft 0..1 mask)"""
    hard = (_delta(src, out) > thr).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(hard, connectivity=8)
    min_area = max(40, int(0.0004 * hard.size))
    keep = np.isin(labels, [i for i in range(1, n) if stats[i, cv2.CC_STAT_AREA] >= min_area])
    return dilate(keep.astype(np.float32), max(3, int(0.006 * max(hard.shape))))


def _touching(m: np.ndarray, seed: np.ndarray) -> np.ndarray:
    """Only the patches of `m` that touch `seed`: a change far from the selection is drift, not part of the edit."""
    n, labels = cv2.connectedComponents((m > 0.5).astype(np.uint8), connectivity=8)
    keep = np.unique(labels[(seed > 0.5) & (labels > 0)])
    return m * np.isin(labels, keep)


def _new_thing(out: np.ndarray, sel: np.ndarray) -> np.ndarray | None:
    """The object the edit put where `sel` is, found in the edited picture: a SAM click in the middle of the
    selection, taking the largest candidate that covers most of the selection. None without SAM."""
    if not select.sam_available():
        return None
    core = (sel > 0.5).astype(np.uint8)
    y, x = np.unravel_index(int(np.argmax(cv2.distanceTransform(core, cv2.DIST_L2, 5))), core.shape)
    masks, pick = gpu.run(select.sam_levels, out, "edit-" + digest(out), [(float(x), float(y), 1)])
    fits = [m for m in masks if (m > 0.5).mean() < 0.6 and ((m > 0.5) & (core > 0)).sum() >= 0.5 * core.sum()]
    return max(fits, key=lambda m: float((m > 0.5).sum())) if fits else masks[pick]


def klein_instruct(comfy: Comfy, rgb: np.ndarray, prompt: str, mask: np.ndarray | None = None, protect: str = "auto",
                   seed: int | None = None, progress=None, refs: list[Image.Image] | None = None,
                   reach: int | None = None) -> dict:
    """Instruction edit. Returns {"rgb", "mask" (what was replaced), "changed" (share of pixels), "region"}.

    protect: "mask" = only inside `mask` (a new thing bigger than the selection is cut at its edge); "within" = only
    what really changed inside `mask`; "auto" = `mask` plus every real change that touches it (the new thing where it
    outgrows the selection, its shadow and reflections; with `reach` only within that many pixels of the mask);
    "none" = take the whole result.
    Pixels outside the returned mask are bit-identical to the input.
    Small selections are cropped with context and edited at a higher effective resolution, then stitched back.
    """
    h, w = rgb.shape[:2]
    region = (0, 0, w, h)
    if mask is not None and protect in ("mask", "within", "auto"):
        box = bbox_of(mask)
        if box and (box[2] - box[0]) * (box[3] - box[1]) < 0.45 * w * h:
            grow = 0.9 if protect == "auto" else 0.45  # auto keeps what outgrows the selection: leave it room
            pad = int(grow * max(box[2] - box[0], box[3] - box[1])) + 48
            region = pad_box(box, pad, w, h)
    x0, y0, x1, y1 = region
    crop = np.ascontiguousarray(rgb[y0:y1, x0:x1])
    ch, cw = crop.shape[:2]
    mp = float(np.clip(cw * ch * 6.0 / (1024 * 1024), 0.35, 1.0))
    tw, th = fit_dims(cw, ch, mp)
    sent = Image.fromarray(crop).resize((tw, th), Image.LANCZOS)
    names = [comfy.upload(sent, "edit")] + [comfy.upload(r.convert("RGB"), "ref") for r in (refs or [])]
    g = graphs.klein_edit(names, prompt, seed=seed, megapixels=tw * th / (1024 * 1024), size=(tw, th))
    res = comfy.run(g, on_progress=progress)["out"][0].convert("RGB").resize((cw, ch), Image.LANCZOS)
    out = np.asarray(res)

    cmask = mask[y0:y1, x0:x1] if mask is not None else None
    if protect == "none":
        m = np.ones((ch, cw), np.float32)
    else:
        grown = dilate((cmask > 0.05).astype(np.float32), max(4, int(0.01 * max(ch, cw)))) if cmask is not None else None
        rough = _delta(crop, out) < 12 if grown is None else grown < 0.5
        out = match_drift(crop, out, rough)
        if protect == "mask" and grown is not None:
            m = grown
        else:
            m = change_mask(crop, out)
            if grown is not None and protect == "within":
                m = m * grown
            elif grown is not None:
                if reach is not None:  # side effects (shadows, reflections) count only this close to the selection
                    m = m * (dilate(grown, reach) > 0.5)
                m = _touching(m, grown)
                rim = np.ones_like(m, bool)
                rim[3:-3, 3:-3] = False
                if protect == "auto" and (m[rim] > 0.5).mean() > 0.4:
                    # the model redrew the surroundings too (the change runs out to the crop border): taking every
                    # change would paste a visible rectangle. Keep the new thing and only a narrow band around it.
                    thing = _new_thing(out, grown)
                    if thing is not None:
                        m = np.maximum(thing, m * (dilate(np.maximum(thing, grown), max(6, int(0.02 * max(ch, cw)))) > 0.5))
                m = np.maximum(m, grown)
        out = seam_free(crop, out, m)
        m = feather(m, max(3, int(0.006 * max(ch, cw))))
        if (x1 - x0, y1 - y0) != (w, h):  # never let the blend reach the crop border
            edge = np.zeros_like(m)
            edge[2:-2, 2:-2] = 1
            m = np.minimum(m, feather(edge, 4))
    full = np.zeros((h, w), np.float32)
    full[y0:y1, x0:x1] = m
    result = rgb.copy()
    result[y0:y1, x0:x1] = blend(crop, out, m)
    return {"rgb": result, "mask": full, "changed": changed_ratio(rgb, result), "region": region}


def recolor_hex(rgb: np.ndarray, mask: np.ndarray, code: str) -> dict:
    """Move the selected region to an exact colour: its median colour becomes `code`, shading is kept."""
    target = np.array([[hex_to_rgb(code)]], np.uint8)
    core = mask > 0.5
    if core.sum() < 16:
        raise ValueError("選取範圍太小，無法換色")
    lab = _lab(rgb)
    t = cv2.cvtColor(target, cv2.COLOR_RGB2LAB).astype(np.float32)[0, 0]
    med = np.median(lab[core], axis=0)
    lo, hi = np.percentile(lab[core][:, 0], [2, 98])
    # keep the light/shadow contrast, compress it only as far as needed to stay inside 0..255
    s = min(1.0, (250 - t[0]) / max(hi - med[0], 1e-3), (t[0] - 5) / max(med[0] - lo, 1e-3))
    new = lab.copy()
    new[..., 0] = t[0] + (lab[..., 0] - med[0]) * max(s, 0.15)
    # half the old colour variation: all of it pushes a saturated target out of gamut (brass -> blue clipped red to 0)
    new[..., 1] = t[1] + (lab[..., 1] - med[1]) * 0.5
    new[..., 2] = t[2] + (lab[..., 2] - med[2]) * 0.5
    out = cv2.cvtColor(np.clip(new, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB).astype(np.int16)
    want = target[0, 0].astype(np.int16)
    result = blend(rgb, out.astype(np.uint8), mask)
    for _ in range(4):  # nudge each channel until the median really is the code, also where a channel clipped
        miss = want - np.round(np.median(result[core], axis=0)).astype(np.int16)
        if not miss.any():
            break
        out = np.clip(out + miss, 0, 255)
        result = blend(rgb, out.astype(np.uint8), mask)
    got = np.round(np.median(result[core], axis=0))
    return {"rgb": result, "measured": rgb_to_hex(got), "target": rgb_to_hex(target[0, 0]),
            "error": int(np.abs(got - target[0, 0]).max())}


def material_prompt(target_en: str, material: str) -> str:
    desc = MATERIALS.get(material, material)
    thing = target_en or "the selected object"
    return (f"change the material of {thing} to {desc}, keep its shape, position and the lighting, update its "
            f"reflections and shadows to match, keep everything else exactly the same")
