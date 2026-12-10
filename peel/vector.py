"""Vector output: a colour-region tracer (raster -> filled Bezier paths) and SVG assembly with real <text>.

The tracer quantises the picture to a few colours (k-means in Lab, centres taken from flat areas so that
antialiased edges do not get colours of their own), cleans the label map, and turns every connected region
into a closed path. Regions are stroked in their own colour so that neighbours meet without hairline gaps.
"""
from __future__ import annotations

import base64
import io
import math
from xml.sax.saxutils import escape, quoteattr

import cv2
import numpy as np
from PIL import Image
from scipy import ndimage

from .imgutil import rgb_to_hex

WEIGHTS = (("extrabold", 800), ("ultrabold", 800), ("semibold", 600), ("demibold", 600), ("demi", 600), ("extralight", 200),
           ("ultralight", 200), ("semilight", 350), ("thin", 100), ("light", 300), ("medium", 500), ("black", 900),
           ("heavy", 900), ("bold", 700))
MERGE_BELOW = 6.0  # distance in 8-bit Lab under which two palette colours count as the same


def _quantise(rgb: np.ndarray, opaque: np.ndarray, colors: int) -> tuple[np.ndarray, int]:
    """-> (label map, k). Transparent pixels get label k."""
    smooth = cv2.bilateralFilter(rgb, 7, 28, 5)
    lab = cv2.cvtColor(smooth, cv2.COLOR_RGB2LAB).astype(np.float32)
    grad = sum(np.abs(cv2.Sobel(lab[..., c], cv2.CV_32F, dx, dy)) for c in range(3) for dx, dy in ((1, 0), (0, 1)))
    flat = opaque & (grad <= np.percentile(grad[opaque], 65))
    pts = lab[flat] if flat.sum() >= 64 else lab[opaque]
    rng = np.random.default_rng(3)
    sample = pts[rng.choice(len(pts), min(len(pts), 60000), replace=False)]
    k = int(max(1, min(colors, len(np.unique(sample.round(), axis=0)))))
    if k == 1:
        centers = sample.mean(0, keepdims=True)
    else:
        _, _, centers = cv2.kmeans(sample, k, None, (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.3), 3,
                                   cv2.KMEANS_PP_CENTERS)
        centers = list(centers)
        while len(centers) > 1:  # near-identical shades become one colour, or flat areas break up into veins
            d = np.linalg.norm(np.asarray(centers)[:, None] - np.asarray(centers)[None], axis=-1) + np.eye(len(centers)) * 1e9
            i, j = np.unravel_index(d.argmin(), d.shape)
            if d[i, j] >= MERGE_BELOW:
                break
            centers[i] = (centers[i] + centers[j]) / 2
            del centers[j]
        centers, k = np.asarray(centers), len(centers)
    best = np.full(lab.shape[:2], np.inf, np.float32)
    labels = np.zeros(lab.shape[:2], np.int32)
    for j, c in enumerate(centers):
        d = ((lab - c) ** 2).sum(-1)
        closer = d < best
        labels[closer], best[closer] = j, d[closer]
    labels[~opaque] = k
    return labels, k


def _clean(labels: np.ndarray, k: int, sigma: float, min_area: int) -> np.ndarray:
    """Mode filter (smooths region outlines) and removal of specks (merged into the nearest region)."""
    best = np.full(labels.shape, -1.0, np.float32)
    out = labels.copy()
    for j in range(k + 1):
        score = cv2.GaussianBlur((labels == j).astype(np.float32), (0, 0), sigma)
        win = score > best
        out[win], best[win] = j, score[win]
    speck = np.zeros(labels.shape, bool)
    for j in range(k + 1):
        n, comp, stats, _ = cv2.connectedComponentsWithStats((out == j).astype(np.uint8), connectivity=4)
        small = np.where(stats[:, cv2.CC_STAT_AREA] < min_area)[0]
        small = small[small > 0]
        if len(small):
            speck |= np.isin(comp, small)
    if speck.any() and not speck.all():
        idx = ndimage.distance_transform_edt(speck, return_distances=False, return_indices=True)
        out = out[idx[0], idx[1]]
    return out


def _path(points: np.ndarray, detail: float) -> str:
    """Closed polygon -> path data: straight joins at corners, cubic Beziers through smooth runs."""
    n = len(points)
    if n < 3:
        return ""
    p = points.astype(np.float64)
    prev, nxt = np.roll(p, 1, 0), np.roll(p, -1, 0)
    a, b = p - prev, nxt - p
    la, lb = np.hypot(a[:, 0], a[:, 1]) + 1e-9, np.hypot(b[:, 0], b[:, 1]) + 1e-9
    turn = np.degrees(np.arccos(np.clip((a * b).sum(1) / (la * lb), -1, 1)))
    long_ = 18.0 / detail
    corner = (turn > 38) | ((turn > 12) & (la > long_) & (lb > long_))
    tangent = (nxt - prev) / (np.hypot(*(nxt - prev).T) + 1e-9)[:, None]
    handle = np.where(corner, 0.0, np.minimum(la, lb) / 3.0)[:, None] * tangent
    out = [f"M{p[0, 0]:.1f} {p[0, 1]:.1f}"]
    for i in range(n):
        j = (i + 1) % n
        c1, c2 = p[i] + handle[i], p[j] - handle[j]
        if corner[i] and corner[j]:
            out.append(f"L{p[j, 0]:.1f} {p[j, 1]:.1f}")
        else:
            out.append(f"C{c1[0]:.1f} {c1[1]:.1f} {c2[0]:.1f} {c2[1]:.1f} {p[j, 0]:.1f} {p[j, 1]:.1f}")
    return "".join(out) + "Z"


def _region_paths(mask: np.ndarray, detail: float) -> list[tuple[float, str]]:
    """One (area, path data) per connected region, holes included (fill-rule evenodd)."""
    contours, hier = cv2.findContours(mask.astype(np.uint8), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if hier is None:
        return []
    eps = 0.9 / detail
    parts: dict[int, list] = {}
    for i, cnt in enumerate(contours):
        parent = hier[0][i][3]
        poly = cv2.approxPolyDP(cnt, eps, True)[:, 0, :]
        d = _path(poly, detail)
        if d:
            parts.setdefault(i if parent < 0 else parent, []).append((cv2.contourArea(cnt), d, parent < 0))
    out = []
    for group in parts.values():
        outer = [g for g in group if g[2]]
        if outer:
            out.append((outer[0][0], "".join(g[1] for g in sorted(group, key=lambda g: not g[2]))))
    return out


def trace(img: Image.Image, colors: int = 16, detail: float = 1.0, max_side: int = 1600) -> dict:
    """-> {"w", "h", "scale", "groups": [{"fill", "paths": [d, ...]}], "count"} in the traced (maybe reduced) size.
    scale = original size / traced size. detail: 0.5 coarse ... 2 fine."""
    img = img.convert("RGBA")
    scale = max(img.size) / max_side if max(img.size) > max_side else 1.0
    if scale > 1:
        img = img.resize((round(img.width / scale), round(img.height / scale)), Image.LANCZOS)
    arr = np.asarray(img)
    rgb, opaque = np.ascontiguousarray(arr[..., :3]), arr[..., 3] >= 128
    if not opaque.any():
        return {"w": img.width, "h": img.height, "scale": scale, "groups": [], "count": 0}
    labels, k = _quantise(rgb, opaque, int(np.clip(colors, 1, 48)))
    labels = _clean(labels, k, sigma=1.1 / detail, min_area=max(4, round(14 / detail ** 2)))
    groups, count = [], 0
    for j in range(k):
        mask = labels == j
        if not mask.any():
            continue
        regions = sorted(_region_paths(mask, detail), key=lambda r: -r[0])
        if regions:
            fill = rgb_to_hex(tuple(int(v) for v in np.median(rgb[mask], axis=0)))
            groups.append({"fill": fill, "area": int(mask.sum()), "paths": [d for _, d in regions]})
            count += len(regions)
    groups.sort(key=lambda g: -g["area"])
    return {"w": img.width, "h": img.height, "scale": scale, "groups": groups, "count": count}


def outline(mask: np.ndarray, detail: float = 1.0) -> str:
    """Path data of a mask's outer contours (the cut line of a sticker)."""
    contours, _ = cv2.findContours((mask > 0.5).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    return "".join(_path(cv2.approxPolyDP(c, 0.9 / detail, True)[:, 0, :], detail) for c in contours)


# ---------- SVG pieces ----------

def traced_body(tr: dict) -> str:
    inner = "".join(
        f'<g fill="{g["fill"]}" stroke="{g["fill"]}">' + "".join(f'<path d="{d}"/>' for d in g["paths"]) + "</g>"
        for g in tr["groups"])
    s = tr["scale"]
    scale = f' transform="scale({s:.5f})"' if s != 1 else ""
    return f'<g fill-rule="evenodd" stroke-width="1.3" stroke-linejoin="round"{scale}>{inner}</g>'


def image_body(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    data = base64.b64encode(buf.getvalue()).decode("ascii")
    return (f'<image width="{img.width}" height="{img.height}" href="data:image/png;base64,{data}" '
            f'xlink:href="data:image/png;base64,{data}"/>')


def _font_attrs(t: dict, face: dict) -> str:
    style = face["style"].lower().replace(" ", "").replace("-", "")
    weight = next((w for key, w in WEIGHTS if key in style), 400)
    fams = [f for f in (face["family"], face.get("local")) if f]
    family = ", ".join(f"'{f}'" for f in dict.fromkeys(fams)) + (", sans-serif" if fams else "sans-serif")
    size = max(4, round(float(t["size"])))
    out = f'font-family={quoteattr(family)} font-size="{size}" font-weight="{weight}" fill="{t["color"]}"'
    if "italic" in style or "oblique" in style:
        out += ' font-style="italic"'
    if float(t.get("spacing", 0)):
        out += f' letter-spacing="{float(t["spacing"]) * float(t["size"]):.2f}"'
    sw = max(0, round(float(t.get("stroke_width", 0))))
    if sw:
        out += f' stroke="{t.get("stroke_color", "#FFFFFF")}" stroke-width="{2 * sw}" stroke-linejoin="round" paint-order="stroke"'
    return out


def text_body(t: dict, geo: dict, face: dict, uid: str) -> str:
    """Real, editable <text> at the same place the raster text layer was drawn."""
    attrs = _font_attrs(t, face)
    if "arc" not in geo:
        k = float(t.get("stretch", 1) or 1)  # glyphs made narrower / wider: the whole line is scaled sideways
        tf = f' transform="scale({k:.4f} 1)"' if abs(k - 1) > 0.005 else ""
        spans = "".join(f'<tspan x="{ln["x"] / k:.2f}" y="{ln["y"]:.2f}">{escape(ln["text"])}</tspan>' for ln in geo["lines"])
        return f'<text xml:space="preserve" {attrs}{tf}>{spans}</text>'
    arc, out = geo["arc"], []
    for i, ln in enumerate(arc["lines"]):
        r = ln["r"]
        if r <= 1:
            continue
        phi = min(math.pi * 0.98, ln["w"] / 2 / r * 1.4 + 0.25)
        dx, dy = r * math.sin(phi), r * math.cos(phi) * arc["sign"]
        x0, x1, y = arc["cx"] - dx, arc["cx"] + dx, arc["cy"] - dy
        big, sweep = int(2 * phi > math.pi), int(arc["sign"] > 0)
        pid = f"{uid}-arc{i}"
        out.append(f'<defs><path id="{pid}" d="M{x0:.2f} {y:.2f}A{r:.2f} {r:.2f} 0 {big} {sweep} {x1:.2f} {y:.2f}"/></defs>'
                   f'<text xml:space="preserve" {attrs} text-anchor="middle"><textPath href="#{pid}" xlink:href="#{pid}" '
                   f'startOffset="50%">{escape(ln["text"])}</textPath></text>')
    return "".join(out)


def group(name: str, body: str, uid: str, x: float = 0, y: float = 0, w: float | None = None, h: float | None = None,
          rot: float = 0, sx: float = 1, sy: float = 1, opacity: float = 1, visible: bool = True) -> str:
    """One document layer as an SVG group (an Inkscape layer; other editors show the name through the id)."""
    tf = []
    if rot and w and h:
        tf.append(f"rotate({rot:.3f} {x + w / 2:.2f} {y + h / 2:.2f})")
    if x or y:
        tf.append(f"translate({x:.2f} {y:.2f})")
    if abs(sx - 1) > 1e-4 or abs(sy - 1) > 1e-4:
        tf.append(f"scale({sx:.5f} {sy:.5f})")
    extra = (f' transform="{" ".join(tf)}"' if tf else "") + (f' opacity="{opacity:.3f}"' if opacity < 1 else "")
    extra += "" if visible else ' display="none"'
    return f'<g id={quoteattr(uid)} inkscape:groupmode="layer" inkscape:label={quoteattr(name)}{extra}><title>{escape(name)}</title>{body}</g>'


def document(w: int, h: int, groups: list[str], title: str = "") -> str:
    head = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
            f'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" width="{w}" height="{h}" viewBox="0 0 {w} {h}">\n')
    return head + (f"<title>{escape(title)}</title>\n" if title else "") + "\n".join(groups) + "\n</svg>\n"
