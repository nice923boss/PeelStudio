"""Stickers: die-cut border, mock-up on a real object, print sheet with cut lines."""
from __future__ import annotations

import cv2
import numpy as np
from PIL import Image

from . import gen, vector
from .imgutil import bbox_of, hex_to_rgb

SURFACES = {
    "安全帽": "stuck on the side of a glossy helmet resting on a bench",
    "水壺": "stuck on the side of a matte stainless steel water bottle standing on a table, the sticker follows the curve of the bottle",
    "行李箱": "stuck on the shell of a hard suitcase, among a few scuffs",
    "筆記本": "stuck on the cover of a kraft paper notebook lying on a desk next to a pen",
    "手機殼": "stuck on the back of a plain pastel phone case lying on a table",
    "滑板": "stuck on the underside of a wooden skateboard deck leaning against a wall",
    "咖啡杯": "stuck on a white paper coffee cup standing on a cafe table, the sticker follows the curve of the cup",
    "筆電上蓋": "stuck on the closed lid of a silver aluminium laptop lying on a wooden desk, seen from above at a slight angle",
}
PAPERS = {"A4": (210.0, 297.0), "A5": (148.0, 210.0), "A6": (105.0, 148.0), "Letter": (215.9, 279.4), "4x6 吋": (101.6, 152.4)}
CUT_COLOR = "#EC008C"  # the magenta that cutting plotters read as the cut line


def die_cut(img: Image.Image, border: float = 0.035, color: str = "#FFFFFF", shadow: bool = True) -> dict:
    """Cut-out -> die-cut sticker. border: pixels, or a fraction of the long side when below 1.
    -> {"image": RGBA, "cut": float mask of the sticker body (same size), "border": px}"""
    img = img.convert("RGBA")
    box = bbox_of(np.asarray(img)[..., 3].astype(np.float32) / 255.0, 0.03)
    if box is None:
        raise ValueError("圖層是空的，沒有可以做成貼紙的內容")
    img = img.crop(box)
    b = max(2, round(border * max(img.size)) if border < 1 else round(border))
    sh = round(b * 0.9) if shadow else 0
    pad = b + 2 * sh + 4
    w, h = img.width + 2 * pad, img.height + 2 * pad
    art = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    art.alpha_composite(img, (pad, pad))
    solid = (np.asarray(art)[..., 3] > 96).astype(np.uint8)
    contours, _ = cv2.findContours(solid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    filled = cv2.drawContours(np.zeros_like(solid), contours, -1, 1, cv2.FILLED)  # no see-through holes inside
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * b + 1, 2 * b + 1))
    grown = cv2.dilate(filled, k).astype(np.float32)
    grown = (cv2.GaussianBlur(grown, (0, 0), b * 0.45) > 0.5).astype(np.float32)  # round off nooks and spikes
    cut = np.clip(cv2.GaussianBlur(grown, (0, 0), 0.8), 0, 1)
    out = np.zeros((h, w, 4), np.float32)
    if shadow:
        m = np.float32([[1, 0, 0], [0, 1, sh * 0.55]])
        soft = cv2.GaussianBlur(cv2.warpAffine(cut, m, (w, h)), (0, 0), sh * 0.6) * 0.34
        out[..., 3] = soft
    body = np.concatenate([np.broadcast_to(np.float32(hex_to_rgb(color)), (h, w, 3)), cut[..., None]], axis=2)
    out = _over(out, body)
    out = _over(out, np.asarray(art, np.float32) / np.float32([1, 1, 1, 255]))
    res = np.dstack([np.clip(out[..., :3], 0, 255), out[..., 3] * 255]).astype(np.uint8)
    return {"image": Image.fromarray(res, "RGBA"), "cut": cut, "border": b}


def _over(base: np.ndarray, top: np.ndarray) -> np.ndarray:
    """Straight-alpha 'over' for float arrays (rgb 0..255, alpha 0..1)."""
    ta, ba = top[..., 3:4], base[..., 3:4]
    a = ta + ba * (1 - ta)
    rgb = (top[..., :3] * ta + base[..., :3] * ba * (1 - ta)) / np.maximum(a, 1e-6)
    return np.concatenate([rgb, a], axis=2)


def mockup(comfy, sticker: Image.Image, surface: str, size=(1216, 832), seed: int | None = None, progress=None) -> Image.Image:
    """Photo of the sticker on a real object. `surface` is a key of SURFACES or a free English description."""
    card = Image.new("RGBA", sticker.size, "#AEB4BC")  # grey card: the white border stays visible to the model
    card.alpha_composite(sticker.convert("RGBA"))
    where = SURFACES.get(surface, surface)
    prompt = (f"A realistic product photo: the die-cut vinyl sticker from the reference image, with its white border, {where}. "
              "The sticker artwork is reproduced exactly, same shapes and colours, it lies flat with a slight gloss. "
              "Soft natural light, shallow depth of field, no other stickers, no text.")
    return gen.with_refs(comfy, [card.convert("RGB")], prompt, size, seed, progress)


def print_sheet(sticker: Image.Image, cut: np.ndarray, paper: str = "A4", dpi: int = 300, width_mm: float = 60.0,
                gap_mm: float = 4.0, margin_mm: float = 8.0, cut_line: bool = True) -> dict:
    """Copies of the sticker tiled on a sheet. The soft shadow is left out: only artwork, border and cut line print.
    -> {"sheet": RGB image, "count", "cols", "rows", "dpi"}"""
    mm = dpi / 25.4
    pw, ph = (round(v * mm) for v in PAPERS[paper])
    box = bbox_of(cut, 0.5)
    art = np.asarray(sticker.convert("RGBA"), np.float32)[box[1]:box[3], box[0]:box[2]]
    body = cut[box[1]:box[3], box[0]:box[2]]
    art = np.dstack([art[..., :3], np.minimum(art[..., 3] / 255.0, body) * 255]).astype(np.uint8)
    tw = max(8, round(width_mm * mm))
    th = max(8, round(tw * art.shape[0] / art.shape[1]))
    tile = Image.fromarray(art, "RGBA").resize((tw, th), Image.LANCZOS)
    if cut_line:
        edge = cv2.resize(body, (tw, th), interpolation=cv2.INTER_LINEAR) > 0.5
        contours, _ = cv2.findContours(edge.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        line = np.zeros((th, tw, 4), np.uint8)
        cv2.drawContours(line, contours, -1, (*hex_to_rgb(CUT_COLOR), 255), max(1, round(0.12 * mm)), cv2.LINE_AA)
        tile = Image.alpha_composite(tile, Image.fromarray(line, "RGBA"))
    gap, margin = round(gap_mm * mm), round(margin_mm * mm)
    cols, rows = (pw - 2 * margin + gap) // (tw + gap), (ph - 2 * margin + gap) // (th + gap)
    if cols < 1 or rows < 1:
        raise ValueError("貼紙比紙張大，請縮小貼紙寬度或換大一點的紙")
    sheet = Image.new("RGBA", (pw, ph), "white")
    x0 = (pw - cols * tw - (cols - 1) * gap) // 2
    y0 = (ph - rows * th - (rows - 1) * gap) // 2
    for r in range(rows):
        for c in range(cols):
            sheet.alpha_composite(tile, (x0 + c * (tw + gap), y0 + r * (th + gap)))
    return {"sheet": sheet.convert("RGB"), "count": int(cols * rows), "cols": int(cols), "rows": int(rows), "dpi": dpi}


def svg(sticker: Image.Image, cut: np.ndarray) -> str:
    """Sticker as SVG: the artwork plus a separate 'CutContour' path for print-and-cut machines."""
    w, h = sticker.size
    art = np.asarray(sticker.convert("RGBA"), np.float32)
    art = np.dstack([art[..., :3], np.minimum(art[..., 3] / 255.0, cut) * 255]).astype(np.uint8)  # no soft shadow in a cut file
    path = f'<path d="{vector.outline(cut)}" fill="none" stroke="{CUT_COLOR}" stroke-width="1"/>'
    return vector.document(w, h, [vector.group("Artwork", vector.image_body(Image.fromarray(art, "RGBA")), "artwork"),
                                  vector.group("CutContour", path, "CutContour")], "sticker")
