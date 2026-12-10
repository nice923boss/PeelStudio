"""Selection engines: turn a click, a box, a lasso or a text description into a soft-edged mask.

Default engine (no extra weights): u2net saliency on the crop + GrabCut + guided-filter edges.
When models/sam_vit_b_01ec64.pth exists, clicks and boxes go to Segment Anything instead.
"""
from __future__ import annotations

import logging
import threading

import cv2
import numpy as np

from . import config
from .imgutil import bbox_of, pad_box

log = logging.getLogger("peel.select")
SAM_WEIGHT = config.MODELS_DIR / "sam_vit_b_01ec64.pth"
_lock = threading.Lock()
_u2net = None
_sam = {"predictor": None, "key": None}


def unload() -> bool:
    """Drop SAM from the card (it reloads on the next click, and embeds the image again). -> whether it was loaded."""
    with _lock:
        held = _sam["predictor"] is not None
        _sam["predictor"], _sam["key"] = None, None
    return held


def sam_available() -> bool:
    return SAM_WEIGHT.is_file()


def saliency(rgb: np.ndarray) -> np.ndarray:
    """u2net foreground probability, same size as the input."""
    global _u2net
    from rembg import new_session, remove
    from PIL import Image
    with _lock:
        if _u2net is None:
            _u2net = new_session("u2net")
        m = remove(Image.fromarray(rgb), session=_u2net, only_mask=True)
    return np.asarray(m, dtype=np.float32) / 255.0


def _clean(binary: np.ndarray, keep_ratio: float = 0.04) -> np.ndarray:
    """Drop specks (components below keep_ratio of the largest) and fill pinholes."""
    n, labels, stats, _ = cv2.connectedComponentsWithStats(binary.astype(np.uint8), connectivity=8)
    if n <= 1:
        return binary
    areas = stats[1:, cv2.CC_STAT_AREA]
    keep = np.where(areas >= areas.max() * keep_ratio)[0] + 1
    out = np.isin(labels, keep)
    inv_n, inv_labels, inv_stats, _ = cv2.connectedComponentsWithStats((~out).astype(np.uint8), connectivity=4)
    hole_limit = out.sum() * 0.002
    for i in range(1, inv_n):
        x, y, w, h, area = inv_stats[i]
        touches = x == 0 or y == 0 or x + w == out.shape[1] or y + h == out.shape[0]
        if not touches and area < hole_limit:
            out[inv_labels == i] = True
    return out


def soft_edges(rgb: np.ndarray, binary: np.ndarray) -> np.ndarray:
    """Guided filter: snap the mask edge to image edges and return a 0..1 alpha."""
    r = max(2, int(0.003 * max(rgb.shape[:2])))
    return guided_filter(rgb, binary.astype(np.float32), r, 1e-3)


def guided_filter(rgb: np.ndarray, src: np.ndarray, radius: int, eps: float) -> np.ndarray:
    """Grey-guide guided filter (He et al.) built on box filters; no opencv-contrib needed."""
    guide = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
    k = (2 * radius + 1, 2 * radius + 1)

    def box(x):
        return cv2.boxFilter(x, cv2.CV_32F, k, borderType=cv2.BORDER_REFLECT)
    mean_i, mean_p = box(guide), box(src)
    cov_ip = box(guide * src) - mean_i * mean_p
    var_i = box(guide * guide) - mean_i * mean_i
    a = cov_ip / (var_i + eps)
    b = mean_p - a * mean_i
    return np.clip(box(a) * guide + box(b), 0, 1).astype(np.float32)


def _grabcut(rgb: np.ndarray, sure_bg: np.ndarray, prob_fg: np.ndarray, sure_fg: np.ndarray, iters: int = 4) -> np.ndarray:
    """GrabCut on a downscaled copy (long side 640), result upsampled to the input size."""
    h, w = rgb.shape[:2]
    s = min(1.0, 640 / max(h, w))
    sw, sh = max(8, round(w * s)), max(8, round(h * s))
    small = cv2.resize(rgb, (sw, sh), interpolation=cv2.INTER_AREA)

    def rs(m):
        return cv2.resize(m.astype(np.uint8), (sw, sh), interpolation=cv2.INTER_NEAREST).astype(bool)
    gc = np.full((sh, sw), cv2.GC_PR_BGD, np.uint8)
    gc[rs(prob_fg)] = cv2.GC_PR_FGD
    gc[rs(sure_fg)] = cv2.GC_FGD
    gc[rs(sure_bg)] = cv2.GC_BGD
    if not ((gc == cv2.GC_PR_FGD) | (gc == cv2.GC_FGD)).any():
        return np.zeros((h, w), bool)
    cv2.grabCut(cv2.cvtColor(small, cv2.COLOR_RGB2BGR), gc, None, np.zeros((1, 65)), np.zeros((1, 65)), iters, cv2.GC_INIT_WITH_MASK)
    fg = ((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD)).astype(np.uint8)
    return cv2.resize(fg, (w, h), interpolation=cv2.INTER_LINEAR) > 0


def from_region(rgb: np.ndarray, region: np.ndarray, snap: bool = True) -> np.ndarray:
    """Refine a rough region (bool HxW: a filled box or lasso) to the object inside it."""
    h, w = rgb.shape[:2]
    box = bbox_of(region.astype(np.float32))
    if box is None:
        return np.zeros((h, w), np.float32)
    if not snap:
        return soft_edges(rgb, region)
    pad = int(0.15 * max(box[2] - box[0], box[3] - box[1])) + 8
    x0, y0, x1, y1 = pad_box(box, pad, w, h)
    crop = np.ascontiguousarray(rgb[y0:y1, x0:x1])
    reg = region[y0:y1, x0:x1]
    sal = saliency(crop)
    inside = sal * reg
    # saliency may latch onto something outside the region; fall back to the region core when it does
    if inside.sum() < 0.05 * reg.sum():
        k = max(3, int(0.2 * min(reg.shape)))
        prob_fg = cv2.erode(reg.astype(np.uint8), np.ones((k, k), np.uint8)).astype(bool)
        sure_fg = np.zeros_like(reg)
    else:
        prob_fg = (inside > 0.3)
        sure_fg = cv2.erode((inside > 0.9).astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool)
    fg = _grabcut(crop, sure_bg=~reg, prob_fg=prob_fg, sure_fg=sure_fg)
    fg = _clean(fg & reg)
    out = np.zeros((h, w), np.float32)
    out[y0:y1, x0:x1] = soft_edges(crop, fg)
    return out


def box_region(shape: tuple[int, int], box: tuple[float, float, float, float]) -> np.ndarray:
    h, w = shape
    x0, y0, x1, y1 = (int(round(v)) for v in box)
    reg = np.zeros((h, w), bool)
    reg[max(0, y0):min(h, y1), max(0, x0):min(w, x1)] = True
    return reg


def lasso_region(shape: tuple[int, int], points: list[tuple[float, float]]) -> np.ndarray:
    reg = np.zeros(shape, np.uint8)
    cv2.fillPoly(reg, [np.asarray(points, np.float32).round().astype(np.int32)], 1)
    return reg.astype(bool)


# ---------- Segment Anything (optional weight) ----------

def _sam_predictor(rgb: np.ndarray, key: str):
    """Cached predictor; the image embedding is computed once per image key, later clicks are instant."""
    import torch
    from segment_anything import SamPredictor, sam_model_registry
    with _lock:
        if _sam["predictor"] is None:
            model = sam_model_registry["vit_b"]()
            # weights_only: the checkpoint is a downloaded file, never unpickle arbitrary objects from it
            model.load_state_dict(torch.load(str(SAM_WEIGHT), map_location="cpu", weights_only=True))
            model = model.to("cuda").eval()
            _sam["predictor"] = SamPredictor(model)
        if _sam["key"] != key:
            _sam["predictor"].set_image(rgb)
            _sam["key"] = key
    return _sam["predictor"]


def sam_levels(rgb: np.ndarray, key: str, points: list[tuple[float, float, int]]) -> tuple[list[np.ndarray], int]:
    """A click is ambiguous (window pane / cabin / whole cable car). Returns the candidate masks sorted
    small -> large and the index to show first: the largest one that SAM still scores close to its best."""
    pred = _sam_predictor(rgb, key)
    masks, scores, _ = pred.predict(point_coords=np.asarray([[p[0], p[1]] for p in points], np.float32),
                                    point_labels=np.asarray([p[2] for p in points], np.int32), multimask_output=True)
    order = np.argsort([m.sum() for m in masks])
    masks, scores = [masks[i] for i in order], [float(scores[i]) for i in order]
    ok = [i for i, m in enumerate(masks) if scores[i] >= max(scores) - 0.08 and m.mean() < 0.6]
    pick = max(ok) if ok else int(np.argmax(scores))
    return [soft_edges(rgb, _clean(m)) for m in masks], pick


def sam_mask(rgb: np.ndarray, key: str, points: list[tuple[float, float, int]] | None = None,
             box: tuple[float, float, float, float] | None = None) -> np.ndarray:
    if points and box is None and len(points) == 1:
        masks, pick = sam_levels(rgb, key, points)
        return masks[pick]
    pred = _sam_predictor(rgb, key)
    kw = {}
    if points:
        kw["point_coords"] = np.asarray([[p[0], p[1]] for p in points], np.float32)
        kw["point_labels"] = np.asarray([p[2] for p in points], np.int32)
    if box is not None:
        kw["box"] = np.asarray(box, np.float32)
    masks, _, _ = pred.predict(multimask_output=False, **kw)
    return soft_edges(rgb, _clean(masks[0]))


def sam_box(rgb: np.ndarray, key: str, box: tuple[float, float, float, float]) -> np.ndarray:
    """Box prompt for a whole object. Of SAM's candidates take the one whose extent matches the box best,
    so attached parts inside the box (the hanger of a cable car) come along with the body."""
    pred = _sam_predictor(rgb, key)
    masks, scores, _ = pred.predict(box=np.asarray(box, np.float32), multimask_output=True)
    bx0, by0, bx1, by1 = box

    def fit(m: np.ndarray) -> float:
        ys, xs = np.nonzero(m)
        if not len(xs):
            return 0.0
        x0, y0, x1, y1 = xs.min(), ys.min(), xs.max() + 1, ys.max() + 1
        inter = max(0, min(x1, bx1) - max(x0, bx0)) * max(0, min(y1, by1) - max(y0, by0))
        return inter / ((x1 - x0) * (y1 - y0) + (bx1 - bx0) * (by1 - by0) - inter)

    best = max(range(len(masks)), key=lambda i: fit(masks[i]) + 0.25 * float(scores[i]))
    return soft_edges(rgb, _clean(masks[best]))
