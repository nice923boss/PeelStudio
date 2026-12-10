"""Generation: text to image, blockout to photo, consistent characters / products, upscaling, brand kit, comic.

Everything here returns plain images and layer specs; app.py stores them as projects and layers.
A layer spec is {"name", "kind", "image" (RGBA, cropped), "x", "y", "text" (props, text layers only)}.
"""
from __future__ import annotations

import logging
import re

import cv2
import numpy as np
from PIL import Image, ImageDraw

from . import graphs, llm, select, textops
from .edit import fit_dims
from .imgutil import hex_to_rgb

log = logging.getLogger("peel.gen")

RATIOS = {"1:1": (1024, 1024), "4:5": (912, 1136), "3:4": (896, 1152), "2:3": (832, 1248), "9:16": (768, 1360),
          "4:3": (1152, 896), "3:2": (1248, 832), "16:9": (1360, 768)}
TIERS = {"2K": 2048, "4K": 3840, "8K": 7680}
NO_TEXT = "No text, no letters, no numbers, no labels, no signs, no cards or paper with writing, no logo, no watermark."
HEADROOM = "The composition keeps a calm, empty area across the top third of the frame, the subject sits in the lower two thirds."
ONE_SCENE = ("One single full-bleed illustration of one moment, the scene fills the whole frame from edge to edge. "
             "No panel borders, no frames, no inner margins, no split panels, no speech bubbles.")


def _sub(progress, lo: float, hi: float, label: str):
    """Map a ComfyUI run's 0..1 progress into the lo..hi slice of the job."""
    if progress is None:
        return None
    return lambda frac, msg=None: progress(lo + (hi - lo) * (frac or 0.0), f"{label}：{msg}" if msg else label)


def _ref(img: Image.Image, long_side: int = 1024) -> Image.Image:
    """Reference pictures go in as RGB on white, at most ~1 MP."""
    if img.mode == "RGBA":
        img = Image.alpha_composite(Image.new("RGBA", img.size, "white"), img)
    img = img.convert("RGB")
    k = long_side / max(img.size)
    return img.resize((round(img.width * k), round(img.height * k)), Image.LANCZOS) if k < 1 else img


def t2i(comfy, prompt: str, size=(1024, 1024), engine: str = "klein", seed: int | None = None, progress=None) -> Image.Image:
    w, h = size
    g = graphs.zimage_t2i(prompt, w, h, seed) if engine == "zimage" else graphs.klein_t2i(prompt, w, h, seed)
    return comfy.run(g, on_progress=progress)["out"][0].convert("RGB")


def with_refs(comfy, refs: list[Image.Image], prompt: str, size=(1024, 1024), seed: int | None = None, progress=None) -> Image.Image:
    """A new picture that keeps the character / product / style of the reference images (Klein multi-reference)."""
    names = [comfy.upload(_ref(r), "ref") for r in refs[:4]]
    return comfy.run(graphs.klein_edit(names, prompt, seed=seed, size=tuple(size)), on_progress=progress)["out"][0].convert("RGB")


def blockout_to_photo(comfy, img: Image.Image, prompt: str, strength: float = 0.85, mode: str = "depth",
                      seed: int | None = None, progress=None) -> Image.Image:
    """Grey-box model / sketch -> rendered picture with the same geometry. Output is resized to the input size."""
    src = img.convert("RGB")
    res = comfy.run(graphs.zimage_control(comfy.upload(src, "block"), prompt, mode=mode, strength=strength, seed=seed),
                    on_progress=progress)["out"][0].convert("RGB")
    return res.resize(src.size, Image.LANCZOS)


def upscale(comfy, img: Image.Image, long_side: int, quality: str = "fast", prompt: str = "", progress=None) -> Image.Image:
    """fast: 4x-UltraSharp (seconds). quality: tiled diffusion refine (minutes, more natural texture).
    Above 4x the picture is enlarged first so the model resolves detail at the final size in one pass."""
    alpha = img.getchannel("A") if img.mode == "RGBA" else None
    src = img.convert("RGB")
    s = long_side / max(src.size)
    target = (round(src.width * s), round(src.height * s))
    if s <= 1.0:
        return img
    if s > 4:
        src = src.resize((round(src.width * s / 4), round(src.height * s / 4)), Image.LANCZOS)
        s = 4.0
    name = comfy.upload(src, "up")
    # On the shared 6 GB card a diffusion model left resident by an earlier generate / edit leaves the 4x model
    # almost no VRAM, and the first tile can take tens of minutes instead of seconds: unload first.
    comfy.free()
    if quality == "quality":
        g = graphs.upscale_tiled(name, prompt or "high quality photo, sharp natural details", scale_to_4x=s / 4)
    else:
        g = graphs.upscale_model(name, scale_to_4x=s / 4)
    out = comfy.run(g, on_progress=progress, timeout=3 * 3600)["out"][0].convert("RGB")
    if out.size != target:
        out = out.resize(target, Image.LANCZOS)
    if alpha is not None:
        out.putalpha(alpha.resize(target, Image.LANCZOS))
    return out


# ---------- text helpers ----------

def wrap(content: str, font_key: str, size: float, max_w: float) -> str:
    """Break lines to fit max_w: CJK may break anywhere, Latin words stay whole."""
    font = textops.get_font(font_key, size)
    lines = []
    for para in content.split("\n"):
        cur = ""
        for tok in re.findall(r"[A-Za-z0-9'’\-]+[ ,.!?;:]*|\s+|.", para):
            if cur.strip() and font.getlength((cur + tok).rstrip()) > max_w:
                lines.append(cur.rstrip())
                cur = tok.lstrip()
            else:
                cur += tok
        lines.append(cur.rstrip())
    return "\n".join(lines)


def sized(content: str, font: str, color: str, max_w: float, max_h: float, **kw) -> tuple[dict, Image.Image]:
    """Largest text that fits the box, spacing untouched."""
    t = textops.new_text(content, font=font, size=100, color=color, **kw)
    im = textops.render(t)
    t = {**t, "size": round(100 * min(max_w / im.width, max_h / im.height), 2)}
    return t, textops.render(t)


def _lum(rgb) -> float:
    c = [(v / 255) ** 2.2 for v in rgb]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def contrast_pick(palette: list[str], under: np.ndarray) -> str:
    """The palette colour that reads best on the pixels it will sit on (WCAG contrast); black / white if none does."""
    ul = _lum(under.reshape(-1, 3).mean(axis=0))

    def ratio(code: str) -> float:
        a, b = sorted((_lum(hex_to_rgb(code)), ul))
        return (b + 0.05) / (a + 0.05)

    best = max(palette, key=ratio)
    return best if ratio(best) >= 3.0 else max(("#FFFFFF", "#111111"), key=ratio)


def font_for(text: str, mood: str = "sans", wanted: str | None = None) -> str:
    """A font key that exists on this computer: the wanted family, else one by mood."""
    names = [wanted] if wanted else []
    if textops.has_cjk(text):
        names += ["Microsoft JhengHei UI Bold", "Microsoft JhengHei Bold", "Microsoft JhengHei"]
    else:
        names += {"serif": ["Georgia Bold", "Georgia", "Times New Roman Bold"], "display": ["Impact", "Arial Black"],
                  "rounded": ["Arial Rounded MT Bold", "Segoe UI Black"],
                  "sans": ["Segoe UI Bold", "Arial Bold", "Arial"]}.get(mood, ["Segoe UI Bold", "Arial"])
    for n in names:
        face = textops.find_font(n) if n else None
        if face and (face["cjk"] or not textops.has_cjk(text)):
            return face["key"]
    return textops.DEFAULT_CJK if textops.has_cjk(text) else textops.DEFAULT_LATIN


def _quiet_band(rgb: np.ndarray, bands: list[tuple[float, float]]) -> tuple[float, float]:
    """Of the vertical bands (as shares of the height) the one with the least detail."""
    h = rgb.shape[0]
    detail = np.abs(cv2.Laplacian(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), cv2.CV_32F))
    return min(bands, key=lambda b: float(detail[int(b[0] * h):int(b[1] * h)].mean()))


def title_layers(art: Image.Image, title: str, sub: str, font: str, palette: list[str]) -> list[dict]:
    """Title and subtitle as real text layers, placed in the calmer of the top / bottom thirds."""
    rgb = np.asarray(art.convert("RGB"))
    h, w = rgb.shape[:2]
    y0, y1 = _quiet_band(rgb, [(0.05, 0.3), (0.7, 0.95)])
    color = contrast_pick(palette, rgb[int(y0 * h):int(y1 * h)])
    out = []
    t, im = sized(title, font, color, 0.86 * w, (y1 - y0) * h * (0.62 if sub else 0.9), align="center")
    ty = int(y0 * h + ((y1 - y0) * h - im.height * (1.45 if sub else 1)) / 2)
    out.append({"name": f"標題：{title[:12]}", "kind": "text", "image": im, "x": (w - im.width) // 2, "y": ty, "text": t})
    if sub:
        t2, im2 = sized(sub, font_for(sub, "sans"), color, 0.7 * w, im.height * 0.3, align="center", spacing=0.08)
        out.append({"name": f"副標：{sub[:12]}", "kind": "text", "image": im2, "x": (w - im2.width) // 2,
                    "y": ty + im.height + int(im.height * 0.16), "text": t2})
    return out


# ---------- brand kit ----------

BRAND_ITEMS = {"poster": ("海報", RATIOS["3:4"]), "album": ("專輯封面", RATIOS["1:1"]), "social": ("社群圖", RATIOS["16:9"])}

BRAND_PROMPT = """You are an art director. Design one consistent visual identity for three pieces: a poster, an album cover, a social media banner.
Brand name: {name}
Brief: {brief}
{palette_line}
Answer with JSON only:
{{"palette": ["#RRGGBB", 5 colours, one very dark and one very light among them],
 "palette_en": "the palette as plain colour words",
 "style_en": "one sentence: illustration or photo style, texture, lighting, shared by all three pieces",
 "font_mood": "serif" or "sans" or "display" or "rounded",
 "poster": {{"art_en": "what the picture shows, no text in it", "title": "short headline", "sub": "one short line"}},
 "album": {{"art_en": "...", "title": "...", "sub": "..."}},
 "social": {{"art_en": "...", "title": "...", "sub": "..."}}}}
Titles and sub lines are written in the language of the brief. Keep each title under 14 characters if Chinese, under 4 words otherwise."""


def brand_plan(name: str, brief: str, palette: list[str] | None = None) -> dict:
    line = f"Use exactly this palette: {', '.join(palette)}" if palette else "Choose the palette yourself."
    plan = llm.ask_json(BRAND_PROMPT.format(name=name, brief=brief, palette_line=line), max_tokens=900, temperature=0.6)
    if palette:
        plan["palette"] = palette
    plan["palette"] = [c.upper() for c in plan.get("palette", []) if re.fullmatch(r"#[0-9A-Fa-f]{6}", str(c))][:6]
    if len(plan["palette"]) < 2:
        raise llm.LLMError("LLM 沒有回傳可用的色票")
    for key in BRAND_ITEMS:
        if not isinstance(plan.get(key), dict) or not plan[key].get("art_en"):
            raise llm.LLMError(f"LLM 回傳的品牌企劃缺少 {key}")
    return plan


def brand_build(comfy, plan: dict, font: str | None = None, progress=None) -> list[dict]:
    """-> [{"key", "name", "art" (RGB), "texts" (layer specs), "font"}], one per piece. The first picture is the
    style reference for the other two, so colours and rendering stay in the family."""
    # colour words only: hex codes in an image prompt come back as lettering in the picture
    look = f"{plan['style_en']} Colour palette limited to {plan.get('palette_en', '')}. {HEADROOM} {NO_TEXT}"
    out, ref = [], None
    for i, (key, (label, size)) in enumerate(BRAND_ITEMS.items()):
        item = plan[key]
        sub = _sub(progress, i / 3, (i + 1) / 3, f"{label}（{i + 1}/3）")
        if ref is None:
            art = ref = t2i(comfy, f"{item['art_en']}. {look}", size, "klein", progress=sub)
        else:
            art = with_refs(comfy, [ref], "A new picture in exactly the same art style, colours and rendering as the "
                            f"reference image, different subject: {item['art_en']}. {look}", size, progress=sub)
        title = str(item.get("title") or plan.get("name") or "")
        key_font = font_for(title, plan.get("font_mood", "sans"), font)
        out.append({"key": key, "name": label, "art": art, "font": key_font,
                    "texts": title_layers(art, title, str(item.get("sub") or ""), key_font, plan["palette"])})
    return out


# ---------- comic ----------

COMIC_PROMPT = """Turn these notes into a {n}-panel comic page.
Notes: {notes}
{style_line}
Answer with JSON only:
{{"title": "short title in the language of the notes",
 "style_en": "one sentence describing the drawing style for an image model",
 "character_en": "the recurring characters, each with fixed looks: age, hair, clothes, colours",
 "panels": [{{"scene_en": "what is visible in this panel: who, doing what, where, camera framing",
             "caption": "narration box text in the language of the notes, may be empty",
             "dialogue": "one spoken line in the language of the notes, may be empty"}}]}}
Exactly {n} panels. Captions under 24 characters, dialogue under 18 characters."""

ROWS = {1: [1], 2: [1, 1], 3: [1, 2], 4: [2, 2], 5: [2, 1, 2], 6: [2, 2, 2], 7: [2, 3, 2], 8: [2, 2, 2, 2]}
PAGE = (1600, 2260)
MARGIN, GUTTER = 56, 30


def comic_plan(notes: str, n: int = 4, style: str = "") -> dict:
    n = int(np.clip(n, 1, 8))
    line = f"Drawing style requested: {style}" if style else "Pick a fitting drawing style."
    plan = llm.ask_json(COMIC_PROMPT.format(n=n, notes=notes, style_line=line), max_tokens=1400, temperature=0.6)
    panels = [p for p in plan.get("panels", []) if isinstance(p, dict) and p.get("scene_en")][:n]
    if not panels:
        raise llm.LLMError("LLM 沒有回傳分鏡")
    return {**plan, "panels": panels}


def comic_cells(n: int, page=PAGE) -> list[tuple[int, int, int, int]]:
    rows = ROWS[n]
    w, h = page
    row_h = (h - 2 * MARGIN - GUTTER * (len(rows) - 1)) / len(rows)
    cells = []
    for r, cols in enumerate(rows):
        cw = (w - 2 * MARGIN - GUTTER * (cols - 1)) / cols
        for c in range(cols):
            cells.append((round(MARGIN + c * (cw + GUTTER)), round(MARGIN + r * (row_h + GUTTER)), round(cw), round(row_h)))
    return cells


def _cover(img: Image.Image, w: int, h: int) -> Image.Image:
    k = max(w / img.width, h / img.height)
    im = img.resize((max(w, round(img.width * k)), max(h, round(img.height * k))), Image.LANCZOS)
    x, y = (im.width - w) // 2, (im.height - h) // 2
    return im.crop((x, y, x + w, y + h))


def _bubble(w: int, h: int, tail: tuple[float, float] | None) -> Image.Image:
    """White speech bubble, 4x supersampled. tail = direction (dx, dy) the tail points to, None for a caption box."""
    s, pad = 4, 30
    im = Image.new("RGBA", ((w + 2 * pad) * s, (h + 2 * pad) * s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    box = [pad * s, pad * s, (pad + w) * s, (pad + h) * s]
    line = 4 * s
    if tail is None:
        d.rectangle(box, fill="#FFF6D6", outline="#111111", width=line)
    else:
        cx, cy = (pad + w / 2) * s, (pad + h / 2) * s
        n = np.hypot(*tail) or 1.0
        dx, dy = tail[0] / n, tail[1] / n
        tip = (cx + dx * (w / 2 + pad * 0.9) * s, cy + dy * (h / 2 + pad * 0.9) * s)
        base = (cx + dx * w * 0.3 * s, cy + dy * h * 0.3 * s)
        side = (-dy * 18 * s, dx * 18 * s)
        tri = [tip, (base[0] + side[0], base[1] + side[1]), (base[0] - side[0], base[1] - side[1])]
        d.polygon(tri, fill="#111111")
        d.ellipse(box, fill="#111111")
        inner = [box[0] + line, box[1] + line, box[2] - line, box[3] - line]
        shrink = [(tip[0] - dx * line * 2.4, tip[1] - dy * line * 2.4),
                  (base[0] + side[0] * 0.72, base[1] + side[1] * 0.72), (base[0] - side[0] * 0.72, base[1] - side[1] * 0.72)]
        d.polygon(shrink, fill="#FFFFFF")
        d.ellipse(inner, fill="#FFFFFF")
    return im.resize((w + 2 * pad, h + 2 * pad), Image.LANCZOS)


def _place(sal: np.ndarray, bw: int, bh: int, taken: list[tuple[int, int, int, int]]) -> tuple[int, int]:
    """Top-left corner (inside the panel) for a bw x bh box: the calmest corner not already used."""
    h, w = sal.shape
    m = 14
    spots = [(m, m), (w - bw - m, m), (m, h - bh - m), (w - bw - m, h - bh - m)]

    def cost(p):
        x, y = max(0, p[0]), max(0, p[1])
        hit = any(x < t[2] and t[0] < x + bw and y < t[3] and t[1] < y + bh for t in taken)
        return float(sal[y:y + bh, x:x + bw].mean()) + (10 if hit else 0) + (0.08 if p[1] > m else 0)

    x, y = min(spots, key=cost)
    return max(0, x), max(0, y)


def comic_build(comfy, plan: dict, progress=None, page=PAGE) -> dict:
    """-> {"size", "layers" bottom to top}: paper, one picture per panel, frame lines, bubbles, editable texts.
    Panel 1 is drawn first and is the reference for every later panel, so the characters stay the same."""
    panels = plan["panels"]
    cells = comic_cells(len(panels), page)
    look = f"{plan.get('style_en', 'comic book illustration')} Characters: {plan.get('character_en', '')}"
    layers = [{"name": "紙張", "kind": "image", "image": Image.new("RGBA", page, "white"), "x": 0, "y": 0}]
    frames = Image.new("RGBA", page, (0, 0, 0, 0))
    fd = ImageDraw.Draw(frames)
    overlays, ref = [], None
    for i, (p, (x, y, w, h)) in enumerate(zip(panels, cells)):
        sub = _sub(progress, i / len(panels), (i + 1) / len(panels), f"第 {i + 1}/{len(panels)} 格")
        size = fit_dims(w, h, 0.8)
        if ref is None:
            art = ref = t2i(comfy, f"{p['scene_en']}. {look} {ONE_SCENE} {NO_TEXT}", size, "klein", progress=sub)
        else:
            art = with_refs(comfy, [ref], "The same characters and the same drawing style as the reference image, a new "
                            f"scene: {p['scene_en']}. {look} {ONE_SCENE} {NO_TEXT}", size, progress=sub)
        art = _cover(art, w, h)
        layers.append({"name": f"第 {i + 1} 格", "kind": "image", "image": art.convert("RGBA"), "x": x, "y": y})
        fd.rectangle([x - 3, y - 3, x + w + 2, y + h + 2], outline="#111111", width=6)
        sal = cv2.resize(select.saliency(np.asarray(art)), (w, h))
        ys, xs = np.mgrid[0:h, 0:w]
        total = float(sal.sum()) or 1.0
        focus = (float((sal * xs).sum()) / total, float((sal * ys).sum()) / total)  # bubble tails point at the subject
        taken: list[tuple[int, int, int, int]] = []
        for kind, content in (("caption", str(p.get("caption") or "").strip()), ("dialogue", str(p.get("dialogue") or "").strip())):
            if not content:
                continue
            font = font_for(content, "sans")
            size_px = round(page[1] * 0.0165)
            text = wrap(content, font, size_px, w * (0.62 if kind == "caption" else 0.42))
            t = textops.new_text(text, font=font, size=size_px, color="#111111", align="center", line_height=1.25)
            tim = textops.render(t)
            bw, bh = (tim.width + 36, tim.height + 26) if kind == "caption" else (round(tim.width * 1.32) + 30, round(tim.height * 1.5) + 30)
            bx, by = _place(sal, bw + 60, bh + 60, taken)
            taken.append((bx, by, bx + bw + 60, by + bh + 60))
            tail = None if kind == "caption" else (focus[0] - (bx + bw / 2 + 30), focus[1] - (by + bh / 2 + 30))
            overlays.append({"name": f"{'旁白框' if tail is None else '對話框'} {i + 1}", "kind": "image",
                             "image": _bubble(bw, bh, tail), "x": x + bx, "y": y + by})
            overlays.append({"name": f"{'旁白' if tail is None else '對白'}：{content[:10]}", "kind": "text", "image": tim,
                             "x": x + bx + 30 + (bw - tim.width) // 2, "y": y + by + 30 + (bh - tim.height) // 2, "text": t})
    layers.append({"name": "分格框線", "kind": "image", "image": frames, "x": 0, "y": 0})
    return {"size": page, "layers": layers + overlays}
