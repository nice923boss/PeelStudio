"""Small numpy / PIL helpers shared by the engines. Masks are float32 HxW in 0..1 unless noted."""
from __future__ import annotations

import hashlib

import cv2
import numpy as np
from PIL import Image


def to_rgb(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("RGB"))


def to_mask(img: Image.Image, size: tuple[int, int] | None = None) -> np.ndarray:
    m = img.convert("L")
    if size and m.size != size:
        m = m.resize(size, Image.BILINEAR)
    return np.asarray(m, dtype=np.float32) / 255.0


def mask_img(mask: np.ndarray) -> Image.Image:
    return Image.fromarray((np.clip(mask, 0, 1) * 255).astype(np.uint8), "L")


def rgba(rgb: np.ndarray, alpha: np.ndarray) -> Image.Image:
    return Image.fromarray(np.dstack([rgb, (np.clip(alpha, 0, 1) * 255).astype(np.uint8)]), "RGBA")


def rotate_rgba(im: Image.Image, deg: float) -> Image.Image:
    """Rotate clockwise by `deg`; the canvas grows to fit. Premultiplied and in float: 8-bit rotation leaves a
    bright rim on the edges of lettering."""
    a = np.asarray(im.convert("RGBA"), np.float32)
    h, w = a.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), -deg, 1.0)
    c, s = abs(m[0, 0]), abs(m[0, 1])
    nw, nh = int(np.ceil(w * c + h * s)), int(np.ceil(w * s + h * c))
    m[0, 2] += (nw - w) / 2
    m[1, 2] += (nh - h) / 2
    al = a[..., 3:] / 255.0
    pre = cv2.warpAffine(np.concatenate([a[..., :3] * al, al], -1), m, (nw, nh), flags=cv2.INTER_CUBIC)
    out = np.concatenate([pre[..., :3] / np.maximum(pre[..., 3:], 1e-3), pre[..., 3:] * 255.0], -1)
    return Image.fromarray(np.clip(out, 0, 255).round().astype(np.uint8), "RGBA")


def bbox_of(mask: np.ndarray, thr: float = 0.02) -> tuple[int, int, int, int] | None:
    ys, xs = np.where(mask > thr)
    if len(xs) == 0:
        return None
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def pad_box(box: tuple[int, int, int, int], pad: int, w: int, h: int) -> tuple[int, int, int, int]:
    return max(0, box[0] - pad), max(0, box[1] - pad), min(w, box[2] + pad), min(h, box[3] + pad)


def dilate(mask: np.ndarray, px: int) -> np.ndarray:
    if px <= 0:
        return mask
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * px + 1, 2 * px + 1))
    return cv2.dilate(mask, k)


def erode(mask: np.ndarray, px: int) -> np.ndarray:
    if px <= 0:
        return mask
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * px + 1, 2 * px + 1))
    return cv2.erode(mask, k)


def feather(mask: np.ndarray, px: int) -> np.ndarray:
    if px <= 0:
        return mask
    return cv2.GaussianBlur(mask, (0, 0), px / 2)


def blend(base: np.ndarray, top: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Composite `top` over `base` through a 0..1 mask. Pixels where mask == 0 stay bit-identical."""
    m = mask[..., None]
    out = base.astype(np.float32) * (1 - m) + top.astype(np.float32) * m
    out = np.clip(out + 0.5, 0, 255).astype(np.uint8)
    keep = mask <= 0
    out[keep] = base[keep]
    return out


def fit_long_side(img: Image.Image, long_side: int) -> Image.Image:
    s = long_side / max(img.size)
    if s >= 1:
        return img
    return img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))), Image.LANCZOS)


def hex_to_rgb(code: str) -> tuple[int, int, int]:
    c = code.strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if len(c) != 6:
        raise ValueError(f"色碼格式不正確：{code}")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def rgb_to_hex(rgb) -> str:
    return "#{:02X}{:02X}{:02X}".format(*(int(v) for v in rgb))


def changed_ratio(a: np.ndarray, b: np.ndarray, thr: int = 6) -> float:
    """Share of pixels whose colour moved by more than `thr` levels in any channel."""
    return float((np.abs(a.astype(np.int16) - b.astype(np.int16)).max(axis=2) > thr).mean())


def digest(arr: np.ndarray) -> str:
    """Short content hash (cache keys for embeddings, depth maps and relight variants)."""
    return hashlib.sha1(np.ascontiguousarray(arr).tobytes()).hexdigest()[:14]
