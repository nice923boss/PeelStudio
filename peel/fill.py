"""Background fill (object removal). LaMa runs in-process on the GPU; generative fills go through ComfyUI."""
from __future__ import annotations

import logging
import threading
from pathlib import Path

import cv2
import numpy as np

from .imgutil import bbox_of, blend, dilate, feather, pad_box

log = logging.getLogger("peel.fill")
LAMA_WEIGHT = Path.home() / ".cache" / "torch" / "hub" / "checkpoints" / "big-lama.pt"
PLAIN = 5.0  # mean error (0..255) below which the surroundings of a word count as plain
_lock = threading.Lock()
_lama = None


def lama_available() -> bool:
    return LAMA_WEIGHT.is_file()


def unload() -> bool:
    """Drop LaMa from the card (it reloads from disk on the next fill). -> whether it was loaded."""
    global _lama
    with _lock:
        held, _lama = _lama is not None, None
    return held


def _lama_raw(rgb: np.ndarray, hole: np.ndarray) -> np.ndarray:
    """rgb uint8 HxWx3, hole bool HxW -> inpainted uint8 (same size)."""
    global _lama
    import torch
    h, w = rgb.shape[:2]
    ph, pw = (8 - h % 8) % 8, (8 - w % 8) % 8
    img = np.pad(rgb, ((0, ph), (0, pw), (0, 0)), mode="symmetric").astype(np.float32) / 255.0
    msk = np.pad(hole.astype(np.float32), ((0, ph), (0, pw)), mode="symmetric")
    with _lock, torch.no_grad():
        if _lama is None:
            _lama = torch.jit.load(str(LAMA_WEIGHT), map_location="cuda").eval()
        t_img = torch.from_numpy(img).permute(2, 0, 1).unsqueeze(0).to("cuda")
        t_msk = torch.from_numpy(msk)[None, None].to("cuda")
        out = _lama(t_img, t_msk)[0].permute(1, 2, 0).clamp(0, 1).cpu().numpy()
        torch.cuda.empty_cache()
    return (out[:h, :w] * 255 + 0.5).astype(np.uint8)


def fill_lama(rgb: np.ndarray, mask: np.ndarray, grow: int | None = None, max_side: int = 1280) -> np.ndarray:
    """Remove what the mask covers. Works on the crop around the mask (context = 60% of its size)."""
    h, w = rgb.shape[:2]
    grow = grow if grow is not None else max(6, int(0.012 * max(h, w)))
    hole = dilate((mask > 0.05).astype(np.float32), grow)
    box = bbox_of(hole)
    if box is None:
        return rgb.copy()
    pad = int(0.6 * max(box[2] - box[0], box[3] - box[1])) + 32
    x0, y0, x1, y1 = pad_box(box, pad, w, h)
    crop, chole = rgb[y0:y1, x0:x1], hole[y0:y1, x0:x1]
    ch, cw = crop.shape[:2]
    s = min(1.0, max_side / max(ch, cw))
    if s < 1:
        small = cv2.resize(crop, (round(cw * s), round(ch * s)), interpolation=cv2.INTER_AREA)
        shole = cv2.resize(chole, (small.shape[1], small.shape[0]), interpolation=cv2.INTER_LINEAR) > 0.01
        res = cv2.resize(_lama_raw(small, shole), (cw, ch), interpolation=cv2.INTER_CUBIC)
    else:
        res = _lama_raw(np.ascontiguousarray(crop), chole > 0)
    out = rgb.copy()
    out[y0:y1, x0:x1] = blend(crop, res, feather(dilate(chole, 2), 4))
    return out


def _push_pull(rgb: np.ndarray, hole: np.ndarray) -> np.ndarray:
    """Smooth interpolation of the surroundings into the hole (image pyramid). float32; known pixels unchanged."""
    w = (~hole).astype(np.float32)
    stack = [(rgb.astype(np.float32) * w[..., None], w)]
    while stack[-1][1].min() <= 0 and min(stack[-1][1].shape) > 1:
        c, cw = stack[-1]
        size = (max(1, (cw.shape[1] + 1) // 2), max(1, (cw.shape[0] + 1) // 2))
        stack.append((cv2.resize(c, size, interpolation=cv2.INTER_AREA).reshape(size[1], size[0], 3),
                      cv2.resize(cw, size, interpolation=cv2.INTER_AREA).reshape(size[1], size[0])))
    cur = stack[-1][0] / np.maximum(stack[-1][1], 1e-6)[..., None]
    for c, cw in reversed(stack[:-1]):
        up = cv2.resize(cur, (cw.shape[1], cw.shape[0]), interpolation=cv2.INTER_LINEAR).reshape(c.shape)
        k = np.clip(cw, 0, 1)[..., None]
        cur = c / np.maximum(cw, 1e-6)[..., None] * k + up * (1 - k)
    return cur


def fill_ink(rgb: np.ndarray, mask: np.ndarray, grow: int = 0) -> np.ndarray:
    """Remove lettering. LaMa leaves faint blotches on plain colours (a label, a poster, a sign), so where the
    surroundings of a word are plain, the broad tones come from a smooth interpolation of those surroundings and
    only the fine grain from LaMa."""
    out = fill_lama(rgb, mask, grow)
    hole = dilate((mask > 0.05).astype(np.float32), grow) > 0
    n, comp = cv2.connectedComponents(hole.astype(np.uint8), connectivity=8)
    h, w = hole.shape
    for i in range(1, n):
        ys, xs = np.nonzero(comp == i)
        x0, y0, x1, y1 = pad_box((int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1),
                                 int(0.5 * (ys.max() - ys.min())) + 24, w, h)
        crop, one = rgb[y0:y1, x0:x1], hole[y0:y1, x0:x1]  # other words in the crop count as holes too
        ring = (dilate(one.astype(np.float32), 8) > 0) & ~one
        if ring.sum() < 16:
            continue
        guess = _push_pull(crop, one | ring)  # can the ring be told from what lies further out?
        miss = float(np.abs(guess[ring] - crop[ring]).mean())
        if miss > PLAIN:
            continue
        smooth = _push_pull(crop, one)
        for _ in range(3):  # the pyramid leaves faint blocks
            smooth = np.where(one[..., None], cv2.GaussianBlur(smooth, (0, 0), 3), smooth)
        lama = out[y0:y1, x0:x1].astype(np.float32)
        grain = lama - cv2.GaussianBlur(lama, (0, 0), 6)
        mine = (comp[y0:y1, x0:x1] == i).astype(np.float32)
        out[y0:y1, x0:x1] = blend(out[y0:y1, x0:x1], np.clip(smooth + grain, 0, 255), feather(dilate(mine, 2), 4) * one)
    return out


def fill_cv(rgb: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Instant, low quality (Telea). Used as a preview or as a prefill for diffusion inpainting."""
    hole = (dilate((mask > 0.05).astype(np.float32), 4) > 0).astype(np.uint8) * 255
    return cv2.cvtColor(cv2.inpaint(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), hole, 5, cv2.INPAINT_TELEA), cv2.COLOR_BGR2RGB)
