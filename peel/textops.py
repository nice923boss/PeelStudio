"""Text in images: OCR, ink masks, font catalogue and shape-based font matching, editable text rendering."""
from __future__ import annotations

import functools
import json
import logging
import math
import threading

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import config
from .imgutil import rgb_to_hex

log = logging.getLogger("peel.text")
FONT_CACHE = config.ROOT / "fonts_cache.json"
_lock = threading.Lock()
_fonts: list[dict] | None = None
_ocr = None
DEFAULT_LATIN, DEFAULT_CJK = "arial.ttf#0", "msjh.ttc#0"
ASPECT = 0.12  # font matching: what a face loses per unit of log width mismatch (a face can be squeezed to fit)
HOME = 0.06  # font matching: head start of a face with a Chinese name on text without kana or hangul


# ---------- font catalogue ----------

def _scan_file(path, source: str) -> list[dict]:
    from fontTools.ttLib import TTCollection, TTFont
    out = []
    try:
        count = len(TTCollection(str(path), lazy=True).fonts) if path.suffix.lower() == ".ttc" else 1
    except Exception as e:
        log.warning("font skipped %s: %s", path.name, e)
        return out
    for idx in range(count):
        try:
            f = TTFont(str(path), fontNumber=idx, lazy=True)
            name = f["name"]

            def nm(ids, langs=None):
                for i in ids:
                    for rec in name.names:
                        if rec.nameID == i and (langs is None or rec.langID in langs):
                            try:
                                return rec.toUnicode().strip()
                            except UnicodeDecodeError:
                                continue
                return ""
            family = nm((16, 1), (0x409, 0)) or nm((16, 1))
            style = nm((17, 2), (0x409, 0)) or nm((17, 2)) or "Regular"
            local = nm((16, 1), (0x404, 0xC04, 0x804))
            cmap = f.getBestCmap() or {}
            base = {"file": path.name, "index": idx, "family": family, "local": local, "source": source,
                    "cjk": 0x4E2D in cmap, "symbol": 0x41 not in cmap}
            if "fvar" in f:
                axes = [a.axisTag for a in f["fvar"].axes]
                for n, inst in enumerate(f["fvar"].instances):
                    iname = name.getDebugName(inst.subfamilyNameID) or f"Instance {n}"
                    out.append({**base, "style": iname, "axes": [inst.coordinates.get(a, 0) for a in axes],
                                "key": f"{path.name}#{idx}@{n}"})
            else:
                out.append({**base, "style": style, "axes": None, "key": f"{path.name}#{idx}"})
            f.close()
        except Exception as e:
            log.warning("font face skipped %s#%d: %s", path.name, idx, e)
    return out


def fonts(force: bool = False) -> list[dict]:
    """All usable fonts (system + PeelStudio/fonts), cached on disk until the font folders change."""
    global _fonts
    with _lock:
        files = [(p, src) for d, src in ((config.FONTS_DIR, "user"), (config.SYSTEM_FONTS, "system")) if d.is_dir()
                 for p in sorted(d.iterdir()) if p.suffix.lower() in (".ttf", ".otf", ".ttc")]
        sig = [len(files), max((p.stat().st_mtime for p, _ in files), default=0)]
        if _fonts is not None and not force:
            return _fonts
        if FONT_CACHE.is_file() and not force:
            try:
                data = json.loads(FONT_CACHE.read_text(encoding="utf-8"))
                if data.get("sig") == sig:
                    _fonts = data["fonts"]
                    return _fonts
            except (OSError, json.JSONDecodeError) as e:
                log.warning("font cache unreadable, rescanning: %s", e)
        found, seen = [], set()
        for p, src in files:
            for face in _scan_file(p, src):
                if face["family"] and face["key"] not in seen:
                    seen.add(face["key"])
                    face["label"] = f'{face["local"] or face["family"]} {face["style"]}'.replace(" Regular", "")
                    found.append(face)
        found.sort(key=lambda f: (f["source"] != "user", f["family"].lower(), f["style"]))
        FONT_CACHE.write_text(json.dumps({"sig": sig, "fonts": found}, ensure_ascii=False), encoding="utf-8")
        _fonts = found
        return _fonts


def face_of(key: str) -> dict:
    face = next((f for f in fonts() if f["key"] == key), None)
    if face is None:
        raise ValueError(f"找不到字型：{key}")
    return face


def find_font(name: str) -> dict | None:
    """Look a font up by a human name ("Instrument Serif", "微軟正黑體 Bold"). Best match or None."""
    q = name.lower().replace("-", " ").split()
    if not q:
        return None
    best, score = None, 0
    for f in fonts():
        hay = f'{f["family"]} {f["local"]} {f["style"]}'.lower()
        fam = f'{f["family"]} {f["local"]}'.lower()
        s = sum(2 if w in fam else 1 if w in hay else -3 for w in q)
        s += 1 if f["style"] in ("Regular", "Book", "Roman") and not any(w in f["style"].lower() for w in q) else 0
        if all(w in hay for w in q) and s > score:
            best, score = f, s
    return best


def get_font(key: str, size: float) -> ImageFont.FreeTypeFont:
    face = face_of(key)
    folder = config.FONTS_DIR if face["source"] == "user" else config.SYSTEM_FONTS
    font = ImageFont.truetype(str(folder / face["file"]), max(4, round(size)), index=face["index"])
    if face.get("axes"):
        font.set_variation_by_axes(face["axes"])
    return font


@functools.lru_cache(maxsize=96)
def _cmap(key: str) -> frozenset:
    from fontTools.ttLib import TTFont
    face = face_of(key)
    folder = config.FONTS_DIR if face["source"] == "user" else config.SYSTEM_FONTS
    f = TTFont(str(folder / face["file"]), fontNumber=face["index"], lazy=True)
    try:
        return frozenset(f.getBestCmap() or {})
    finally:
        f.close()


def covers(key: str, text: str) -> bool:
    """Whether the face has a glyph for every character of the text."""
    have = _cmap(key)
    return all(ord(ch) in have for ch in str(text) if not ch.isspace())


def has_cjk(text: str) -> bool:
    return any("⺀" <= ch <= "鿿" or "豈" <= ch <= "﫿" or "぀" <= ch <= "ヿ" or "가" <= ch <= "힯"
               for ch in text)


# ---------- rendering ----------

def new_text(content: str, font: str | None = None, size: float = 64, color: str = "#111111", **kw) -> dict:
    return {"content": content, "font": font or (DEFAULT_CJK if has_cjk(content) else DEFAULT_LATIN), "size": float(size),
            "color": color, "align": "center", "spacing": 0.0, "stretch": 1.0, "line_height": 1.2,
            "stroke_color": "#FFFFFF", "stroke_width": 0.0, "curve": 0.0, **kw}


def _line_width(font, line: str, spacing: float) -> float:
    if not spacing:
        return font.getlength(line)
    return sum(font.getlength(ch) for ch in line) + spacing * max(0, len(line) - 1)


def render(t: dict) -> Image.Image:
    """Rasterise text properties to a tightly cropped RGBA image."""
    return layout(t)[0]


def layout(t: dict) -> tuple[Image.Image, dict]:
    """-> (tightly cropped RGBA image, geometry relative to that image). Geometry feeds the SVG export:
    {"lines": [{"text", "x", "y", "w"}]} with (x, y) = start of the baseline, or for curved text
    {"arc": {"cx", "cy", "sign", "lines": [{"text", "r", "w"}]}}."""
    size = max(4.0, float(t["size"]))
    font = get_font(t["font"], size)
    lines = str(t["content"]).split("\n") or [""]
    sw = max(0, round(float(t.get("stroke_width", 0))))
    stroke = t.get("stroke_color", "#FFFFFF") if sw else None
    spacing = float(t.get("spacing", 0)) * size
    pitch = size * float(t.get("line_height", 1.2))
    asc, desc = font.getmetrics()
    widths = [_line_width(font, ln, spacing) for ln in lines]
    full = max(widths + [1])
    pad = sw + math.ceil(size * 0.3) + 4
    curve = float(t.get("curve", 0))
    k = {"left": 0.0, "center": 0.5, "right": 1.0}.get(t.get("align", "center"), 0.5)
    if abs(curve) < 1:
        img = Image.new("RGBA", (math.ceil(full) + 2 * pad, math.ceil(pitch * (len(lines) - 1) + asc + desc) + 2 * pad), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        geo = {"lines": [{"text": ln, "x": pad + (full - widths[i]) * k, "y": pad + asc + i * pitch, "w": widths[i]}
                         for i, ln in enumerate(lines)]}
        for i, ln in enumerate(lines):
            x, y = pad + (full - widths[i]) * k, pad + asc + i * pitch
            if not spacing:
                d.text((x, y), ln, font=font, fill=t["color"], anchor="ls", stroke_width=sw, stroke_fill=stroke)
            else:
                for ch in ln:
                    d.text((x, y), ch, font=font, fill=t["color"], anchor="ls", stroke_width=sw, stroke_fill=stroke)
                    x += font.getlength(ch) + spacing
    else:
        img = _render_arc(lines, widths, font, t["color"], sw, stroke, spacing, pitch, curve, size)
        sign = 1 if curve > 0 else -1
        radius = max(widths) / math.radians(abs(curve))
        geo = {"arc": {"cx": img.width / 2, "cy": img.height / 2, "sign": sign,
                       "lines": [{"text": ln, "r": radius - sign * i * pitch, "w": widths[i]} for i, ln in enumerate(lines)]}}
    box = img.getbbox()
    if not box:
        return Image.new("RGBA", (max(1, round(size)), max(1, round(size))), (0, 0, 0, 0)), {"lines": []}
    if "arc" in geo:
        geo["arc"] = {**geo["arc"], "cx": geo["arc"]["cx"] - box[0], "cy": geo["arc"]["cy"] - box[1]}
        return img.crop(box), geo
    geo = {"lines": [{**ln, "x": ln["x"] - box[0], "y": ln["y"] - box[1]} for ln in geo["lines"]]}
    img, k = img.crop(box), float(t.get("stretch", 1) or 1)
    if abs(k - 1) > 0.005:  # glyphs made narrower / wider (straight text only); premultiplied, or the edges darken
        img = img.convert("RGBa").resize((max(1, round(img.width * k)), img.height), Image.LANCZOS).convert("RGBA")
        geo = {"lines": [{**ln, "x": ln["x"] * k, "w": ln["w"] * k} for ln in geo["lines"]]}
    return img, geo


def _render_arc(lines, widths, font, color, sw, stroke, spacing, pitch, curve, size) -> Image.Image:
    """Text on a circular arc. curve > 0 arches upward (rainbow), curve < 0 downward (smile)."""
    sign = 1 if curve > 0 else -1
    radius = max(widths) / math.radians(abs(curve))
    side = math.ceil(2 * (radius + pitch * len(lines) + size * 2))
    img = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    cx = cy = side / 2
    tile = math.ceil(size * 3) + 2 * sw
    for i, ln in enumerate(lines):
        r = radius - sign * i * pitch
        if r <= size * 0.2:
            continue
        pos = -widths[i] / 2
        for ch in ln:
            adv = font.getlength(ch)
            theta = (pos + adv / 2) / r
            g = Image.new("RGBA", (tile, tile), (0, 0, 0, 0))
            ImageDraw.Draw(g).text((tile / 2, tile / 2), ch, font=font, fill=color, anchor="ms", stroke_width=sw, stroke_fill=stroke)
            g = g.rotate(-math.degrees(theta) * sign, resample=Image.BICUBIC)
            px = cx + r * math.sin(theta)
            py = cy - sign * r * math.cos(theta)
            img.alpha_composite(g, (max(0, round(px - tile / 2)), max(0, round(py - tile / 2))))
            pos += adv + spacing
    return img


def tilt(ink: np.ndarray) -> float | None:
    """Tilt of one line of lettering in degrees (clockwise positive), from the heads and feet of its letters; None
    when there are too few letters to tell. An OCR quad is a rotated rectangle: around lettering seen in perspective
    it reports a tilt that is not there."""
    parts = cv2.connectedComponentsWithStats((ink > 0).astype(np.uint8), connectivity=8)[2][1:]  # x, y, w, h, area
    tall = parts[parts[:, 3] >= 0.6 * parts[:, 3].max()] if len(parts) else parts  # letters, not dots or accents
    xs, tops = tall[:, 0] + tall[:, 2] / 2, tall[:, 1]
    feet = tops + tall[:, 3]
    pairs = [(i, j) for i in range(len(xs)) for j in range(i + 1, len(xs)) if abs(xs[j] - xs[i]) >= 2]
    if len(tall) < 3 or not pairs:
        return None
    slope = [float(np.median([(ys[j] - ys[i]) / (xs[j] - xs[i]) for i, j in pairs])) for ys in (tops, feet)]
    deg = math.degrees(math.atan(sum(slope) / 2))  # heads and feet lean opposite ways in perspective
    return deg if abs(deg) <= 8 else None


def _shape(ink: np.ndarray) -> np.ndarray:
    """Ink mask -> bool silhouette 48 px high, for comparing letter shapes."""
    tw = max(8, round(ink.shape[1] * 48 / ink.shape[0]))
    return cv2.resize(ink.astype(np.uint8) * 255, (tw, 48), interpolation=cv2.INTER_AREA) > 96


def _iou(alpha: np.ndarray, tgt: np.ndarray) -> float:
    """Overlap of a rendering (its alpha, stretched over the silhouette) with the silhouette."""
    cand = cv2.resize(alpha, tgt.shape[::-1], interpolation=cv2.INTER_AREA) > 96
    union = (cand | tgt).sum()
    return float((cand & tgt).sum() / union) if union else 0.0


def fit(t: dict, box_w: float, box_h: float, ink: np.ndarray | None = None, squeeze: float = 0.5) -> dict:
    """Size, glyph width and letter spacing so that the rendered ink fills box_w x box_h. Returns updated properties.
    Lettering narrower than the face is squeezed (`stretch`, down to `squeeze`: glyphs never overlap), then made
    smaller. Wider lettering is spaced out, or widened when that looks more like `ink` (mask of the original)."""
    base = {**t, "spacing": 0.0, "stretch": 1.0}
    probe = render({**base, "size": 200.0})
    size = max(6.0, 200.0 * box_h / max(1, probe.height))
    width = probe.width * size / 200.0
    gaps = max(1, max(len(ln) for ln in str(t["content"]).split("\n")) - 1)
    known = ink is not None and min(ink.shape) >= 8
    if width > box_w:
        stretch = max(squeeze, box_w / width)
        shrink = min(1.0, box_w / (width * stretch))
        size, width = size * shrink, width * shrink
        cands = [{**base, "size": round(size, 2), "stretch": round(stretch, 4)}]
        if known:  # narrower glyphs set further apart may be closer to the original
            cands += [{**base, "size": round(size, 2), "stretch": round(k, 4),
                       "spacing": round((box_w / k - width) / gaps / size, 4)}
                      for k in (stretch * 0.92, stretch * 0.84) if k >= squeeze * 0.9]
    else:
        cands = [{**base, "size": round(size, 2), "spacing": round(min(0.6, (box_w - width) / gaps / size), 4)}]
        if known:
            cands.append({**base, "size": round(size, 2), "stretch": round(min(1.6, box_w / width), 4)})
    if len(cands) == 1:
        return cands[0]
    tgt = _shape(ink)
    return max(cands, key=lambda p: _iou(np.asarray(render(p))[..., 3], tgt))


# ---------- OCR ----------

def _engine():
    global _ocr
    with _lock:
        if _ocr is None:
            from rapidocr import RapidOCR
            _ocr = RapidOCR()
        return _ocr


def detect(rgb: np.ndarray, min_score: float = 0.5) -> list[dict]:
    """OCR + per-item ink analysis. box = tight ink bbox, color = ink colour, flat = separable flat text."""
    res = _engine()(rgb)
    items = []
    if res.boxes is None:
        return items
    for n, (quad, txt, score) in enumerate(zip(res.boxes, res.txts, res.scores)):
        if score < min_score or not str(txt).strip():
            continue
        quad = np.asarray(quad, np.float32)
        ink, sep, color, bg = _ink(rgb, quad)
        ys, xs = np.where(ink)
        if len(xs) < 12:
            continue
        run = (quad[1] - quad[0]) + (quad[2] - quad[3])  # top + bottom edge: perspective tilts them opposite ways
        angle = math.degrees(math.atan2(run[1], run[0]))
        items.append({"id": f"t{n}", "text": str(txt), "score": round(float(score), 3), "quad": quad.round(1).tolist(),
                      "box": [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1], "angle": round(angle, 2),
                      "color": color, "bg": bg, "flat": bool(sep > 14 and abs(angle) < 4)})
    return items


def _carried_out(lab: np.ndarray, lost: np.ndarray, ink: np.ndarray, inside: np.ndarray, least: float) -> np.ndarray:
    """Letters the 3-colour split lost. On a glossy surface a highlight shares a colour cluster with the ink; a
    letter that touches the highlight then runs out of the quad with it and reads as background. `lost` (the part
    of the ink's cluster that ran out) is split in two once more: a patch that now stays inside the quad and stands
    out from what surrounds it is a letter too."""
    least = max(least, 0.02 * ink.sum())
    if lost.sum() < least:
        return ink
    pts = lab[lost]
    cv2.setRNGSeed(7)
    _, _, two = cv2.kmeans(np.ascontiguousarray(pts[:: max(1, len(pts) // 20000)]), 2, None,
                           (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 0.5), 3, cv2.KMEANS_PP_CENTERS)
    if np.linalg.norm(two[0] - two[1]) < 12:
        return ink
    side = np.linalg.norm(lab[:, :, None] - two[None, None], axis=3).argmin(axis=2)
    out = ink.copy()
    # a streak of the highlight that hangs on to a letter is much thinner than the strokes: open it away
    thin = int(np.clip(1.6 * cv2.distanceTransform(ink.astype(np.uint8), cv2.DIST_L2, 3)[ink].mean(), 3, 25))
    brush = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (thin, thin))
    for j in range(2):
        part = lost & (side == j)
        held = (part & ~_runs_out(part)).astype(np.uint8)
        held &= cv2.dilate(cv2.morphologyEx(held, cv2.MORPH_OPEN, brush), brush)  # the corners of the letters back
        n, comp = cv2.connectedComponents(held, connectivity=4)
        size = np.bincount(comp.ravel(), minlength=n)
        for c in np.flatnonzero(size[1:] >= least) + 1:  # label 0 is everything else
            own = comp == c
            around = cv2.dilate(own.astype(np.uint8), np.ones((9, 9), np.uint8)).astype(bool) & ~own & ~out
            if around.any() and np.linalg.norm(np.median(lab[own], axis=0) - np.median(lab[around], axis=0)) > 12:
                out |= own & inside
    return out


def _ink(rgb: np.ndarray, quad: np.ndarray):
    """Split the quad into ink / background. Its colours are clustered (3-means in Lab). A patch of one colour that
    runs on past the quad is background (the page, or the surface the text is printed on, often both). An enclosed
    patch is ink, unless it has the colour of the background next to it (the counter of a letter).
    Returns (full-size bool mask, separation, ink hex, bg hex)."""
    h, w = rgb.shape[:2]
    r = max(4, int(0.05 * (quad[:, 1].max() - quad[:, 1].min())))
    x0, y0 = max(0, int(quad[:, 0].min()) - r), max(0, int(quad[:, 1].min()) - r)
    x1, y1 = min(w, int(quad[:, 0].max()) + r + 1), min(h, int(quad[:, 1].max()) + r + 1)
    crop = rgb[y0:y1, x0:x1]
    poly = np.zeros(crop.shape[:2], np.uint8)
    cv2.fillPoly(poly, [(quad - [x0, y0]).round().astype(np.int32)], 1)
    inside = poly > 0
    lab = cv2.cvtColor(crop, cv2.COLOR_RGB2LAB).astype(np.float32)
    lab[..., 0] *= 100 / 255
    pts = lab[inside]
    full = np.zeros((h, w), bool)
    if len(pts) < 32:
        return full, 0.0, "#000000", "#FFFFFF"
    cv2.setRNGSeed(7)  # the same quad always gives the same split
    _, _, centers = cv2.kmeans(np.ascontiguousarray(pts[:: max(1, len(pts) // 20000)]), 3, None,
                               (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 0.5), 3, cv2.KMEANS_PP_CENTERS)
    near = np.linalg.norm(lab[:, :, None] - centers[None, None], axis=3).argmin(axis=2)
    outs = [_runs_out(near == i) for i in range(3)]
    reached = outs[0] | outs[1] | outs[2]
    ink, sep, bg = np.zeros(inside.shape, bool), 0.0, None
    if (reached & inside).sum() >= 0.15 * inside.sum():
        clean = cv2.erode(reached.astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool)  # without the soft edges
        by, bx = _nearest(clean if clean.any() else reached)
        diff = np.linalg.norm(lab - lab[by, bx], axis=2).ravel()
        least = max(3, 0.0002 * inside.sum())
        for i in range(3):
            n, comp = cv2.connectedComponents(((near == i) & ~outs[i]).astype(np.uint8), connectivity=4)
            size = np.bincount(comp.ravel(), minlength=n)
            keep = (np.bincount(comp.ravel(), diff, n) / np.maximum(size, 1) > 8) & (size >= least)
            keep[0] = False
            ink |= keep[comp]
        ink &= inside
        if ink.sum() >= 12:
            sep = float(np.linalg.norm(np.median(lab[ink], axis=0) - np.median(lab[by[ink], bx[ink]], axis=0)))
            bg = np.median(crop[by[ink], bx[ink]], axis=0)
            main = int(np.bincount(near[ink], minlength=3).argmax())
            ink = _carried_out(lab, outs[main], ink, inside, least)
    else:  # nothing runs past the quad (a plate just the size of the text): the colour along its rim is background
        rim = inside & ~cv2.erode(poly, np.ones((5, 5), np.uint8)).astype(bool)
        base = int(np.bincount(near[rim], minlength=3).argmax())
        ink = inside & (near != base)
        if ink.sum() >= 12:
            sep = float(np.linalg.norm(np.median(lab[ink], axis=0) - centers[base]))
            bg = np.median(crop[inside & (near == base)], axis=0)
    if sep < 8:  # not separable (textured photo): fall back to the whole quad
        ink, bg = cv2.erode(poly, np.ones((3, 3), np.uint8)).astype(bool), None
    ink = _main_rows(ink)
    core = cv2.erode(ink.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
    core = core if core.sum() >= 12 else ink
    color = rgb_to_hex(np.median(crop[core], axis=0))
    full[y0:y1, x0:x1] = ink
    return full, sep, color, rgb_to_hex(bg) if bg is not None else "#FFFFFF"


def _runs_out(own: np.ndarray) -> np.ndarray:
    """The part of a colour mask that is connected to the border of the crop, i.e. runs on past the quad."""
    _, comp = cv2.connectedComponents(own.astype(np.uint8), connectivity=4)
    frame = np.zeros(own.shape, bool)
    frame[[0, -1]] = True
    frame[:, [0, -1]] = True
    return np.isin(comp, np.unique(comp[own & frame])) & own


def _nearest(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """For every pixel, the (rows, columns) of the nearest pixel of the mask."""
    _, lbl = cv2.distanceTransformWithLabels((~mask).astype(np.uint8), cv2.DIST_L2, 3, labelType=cv2.DIST_LABEL_PIXEL)
    ys, xs = np.nonzero(mask)
    lut = np.zeros(int(lbl.max()) + 1, np.int64)
    lut[lbl[ys, xs]] = np.arange(len(ys))
    return ys[lut[lbl]], xs[lut[lbl]]


def _main_rows(ink: np.ndarray) -> np.ndarray:
    """OCR quads of big headlines often reach into the neighbouring line. Keep the dominant run of rows."""
    rows = ink.sum(axis=1)
    if rows.max() == 0:
        return ink
    on = rows >= 0.04 * rows.max()
    gap = max(2, int(0.06 * len(rows)))
    runs, start, last = [], None, None
    for y in np.flatnonzero(on):
        if start is None:
            start = last = y
        elif y - last <= gap:
            last = y
        else:
            runs.append((start, last))
            start = last = y
    runs.append((start, last))
    a, b = max(runs, key=lambda r: rows[r[0]:r[1] + 1].sum())
    out = np.zeros_like(ink)
    out[a:b + 1] = ink[a:b + 1]
    return out


def ink_mask(rgb: np.ndarray, items: list[dict], grow: int | None = None) -> np.ndarray:
    """Union of the ink of the given OCR items, grown a little (for removing the text)."""
    h, w = rgb.shape[:2]
    out = np.zeros((h, w), np.uint8)
    for it in items:
        one = _ink(rgb, np.asarray(it["quad"], np.float32))[0].astype(np.uint8)
        # generated images have a soft halo around glyphs: grow a little with the glyph size. Not more: big letters
        # then merge into one large hole, which the fill paints with invented colours
        g = grow if grow is not None else int(np.clip(0.05 * (it["box"][3] - it["box"][1]) + 3, 5, 12))
        out |= cv2.dilate(one, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * g + 1, 2 * g + 1)))
    return out.astype(np.float32)


def match_fonts(rgb: np.ndarray, item: dict, top: int = 6) -> list[dict]:
    """Rank installed fonts by how well their rendering of the same text overlaps the ink in the image."""
    x0, y0, x1, y1 = item["box"]
    target = _ink(rgb, np.asarray(item["quad"], np.float32))[0][y0:y1, x0:x1].astype(np.uint8)
    if target.size == 0:
        return []
    tgt, ar = _shape(target), target.shape[1] / target.shape[0]
    cjk = has_cjk(item["text"])
    chinese = cjk and not any("぀" <= ch <= "ヿ" or "가" <= ch <= "힯" for ch in item["text"])
    scored = []
    for f in fonts():
        if f["symbol"] or (cjk and not f["cjk"]):
            continue
        try:
            img = render({"content": item["text"], "font": f["key"], "size": 72, "color": "#000000", "align": "left"})
        except Exception:
            continue  # broken face: cannot be a candidate
        a = np.asarray(img)[..., 3]
        if a.shape[0] < 8 or a.shape[1] < 8:
            continue
        score = _iou(a, tgt) - ASPECT * abs(math.log((a.shape[1] / a.shape[0]) / ar))
        scored.append((score + (HOME if chinese and f["local"] else 0.0), f))
    scored.sort(key=lambda s: -s[0])
    return [{"key": f["key"], "label": f["label"], "score": round(float(s), 3)} for s, f in scored[:top]]
