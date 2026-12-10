"""Alpha matting and edge colour decontamination: cutouts with true alpha and no white fringe."""
from __future__ import annotations

import logging

import cv2
import numpy as np

from . import select
from .imgutil import bbox_of, dilate, erode, pad_box

log = logging.getLogger("peel.matting")


def trimap_of(mask: np.ndarray, band: int) -> np.ndarray:
    """0 = background, 1 = foreground, 0.5 = unknown band around the mask edge."""
    hard = (mask > 0.5).astype(np.float32)
    fg, bg = erode(hard, band), 1 - dilate(hard, band)
    tri = np.full(mask.shape, 0.5, np.float32)
    tri[fg > 0.5] = 1.0
    tri[bg > 0.5] = 0.0
    return tri


def refine_alpha(rgb: np.ndarray, mask: np.ndarray, band: int | None = None, max_side: int = 1024) -> np.ndarray:
    """Closed-form matting inside the unknown band (hair, fur, soft edges). Works on the mask's crop."""
    from pymatting import estimate_alpha_cf
    h, w = mask.shape
    box = bbox_of(mask)
    if box is None:
        return mask
    band = band or max(4, int(0.012 * max(box[2] - box[0], box[3] - box[1])))
    x0, y0, x1, y1 = pad_box(box, band * 3, w, h)
    crop, cmask = rgb[y0:y1, x0:x1], mask[y0:y1, x0:x1]
    ch, cw = cmask.shape
    s = min(1.0, max_side / max(ch, cw))
    if s < 1:
        small = cv2.resize(crop, (round(cw * s), round(ch * s)), interpolation=cv2.INTER_AREA)
        smask = cv2.resize(cmask, (small.shape[1], small.shape[0]), interpolation=cv2.INTER_LINEAR)
    else:
        small, smask = crop, cmask
    tri = trimap_of(smask, max(2, round(band * s)))
    try:
        alpha = estimate_alpha_cf(small.astype(np.float64) / 255.0, tri.astype(np.float64)).astype(np.float32)
    except Exception as e:  # singular systems on flat crops: keep the incoming mask, but say so
        log.warning("closed-form matting failed (%s); keeping the guided-filter edge", e)
        return mask
    if s < 1:
        alpha = cv2.resize(alpha, (cw, ch), interpolation=cv2.INTER_LINEAR)
    out = mask.copy()
    out[y0:y1, x0:x1] = np.clip(alpha, 0, 1)
    return out


def decontaminate(rgb: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    """Replace edge pixel colours with the estimated pure foreground colour (kills background fringes)."""
    from pymatting import estimate_foreground_ml
    box = bbox_of(alpha)
    if box is None:
        return rgb
    x0, y0, x1, y1 = pad_box(box, 8, alpha.shape[1], alpha.shape[0])
    fg = estimate_foreground_ml(rgb[y0:y1, x0:x1].astype(np.float64) / 255.0, alpha[y0:y1, x0:x1].astype(np.float64))
    out = rgb.copy()
    out[y0:y1, x0:x1] = (np.clip(fg, 0, 1) * 255 + 0.5).astype(np.uint8)
    return out


def cutout(rgb: np.ndarray, mask: np.ndarray, quality: str = "fine") -> tuple[np.ndarray, np.ndarray]:
    """Mask -> (rgb with clean edge colours, alpha). quality: 'fast' keeps the mask edge, 'fine' runs matting."""
    alpha = refine_alpha(rgb, mask) if quality == "fine" else mask
    alpha = np.where(alpha < 0.02, 0, alpha).astype(np.float32)
    return decontaminate(rgb, alpha), alpha


def auto_subject(rgb: np.ndarray) -> np.ndarray:
    """Whole-image subject mask (saliency + GrabCut + guided edges), for one-click background removal."""
    h, w = rgb.shape[:2]
    return select.from_region(rgb, np.ones((h, w), bool))
