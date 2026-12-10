"""Image -> layer stack: filled background, one cutout per object (back to front), text as editable layers.

Two modes:
  fast  every object is cut from the same picture, the background is filled once.
  peel  front to back: cut one object, fill what it hid, then look for the next one on the cleaned picture,
        so that objects standing behind others come out complete (furniture in a room).
Stacking all returned layers reproduces the input picture.
"""
from __future__ import annotations

import logging

import cv2
import numpy as np
from PIL import Image

from . import edit, fill, gpu, graphs, llm, matting, select, textops
from .imgutil import bbox_of, digest, dilate, feather, pad_box, rgba

log = logging.getLogger("peel.decompose")


def depth_of(comfy, rgb: np.ndarray, progress=None) -> np.ndarray:
    """Depth Anything through ComfyUI, 0..1 with 1 = nearest, same size as the input."""
    h, w = rgb.shape[:2]
    out = comfy.run(graphs.depth_map(comfy.upload(Image.fromarray(rgb), "depth")), on_progress=progress)["out"][0]
    return np.asarray(out.convert("L").resize((w, h), Image.BILINEAR), dtype=np.float32) / 255.0


def text_layers(rgb: np.ndarray, items: list[dict], match: bool = True) -> list[dict]:
    """Flat text -> layers that keep the original pixels and carry editable properties (font matched, size fitted)."""
    out = []
    for it in items:
        ink = textops._ink(rgb, np.asarray(it["quad"], np.float32))[0]
        soft = select.soft_edges(rgb, ink)
        col, alpha = matting.cutout(rgb, soft, "fast")
        font = None
        if match:
            ranked = textops.match_fonts(rgb, it, top=1)
            font = ranked[0]["key"] if ranked else None
        x0, y0, x1, y1 = it["box"]
        props = textops.fit(textops.new_text(it["text"], font=font, color=it["color"], align="left"), x1 - x0, y1 - y0)
        out.append({"name": f"文字：{it['text'][:12]}", "kind": "text", "image": rgba(col, alpha),
                    "text": {**props, "pixel_exact": True}})
    return out


def _object_mask(rgb: np.ndarray, box, key: str) -> np.ndarray:
    if select.sam_available():
        return gpu.run(select.sam_box, rgb, key, box)
    return select.from_region(rgb, select.box_region(rgb.shape[:2], box))


def _usable(mask: np.ndarray) -> bool:
    share = float((mask > 0.5).mean())
    return 0.002 < share < 0.7


REMOVE = ("Remove the {name} completely from the image. Fill the place where it was with the plain background "
          "that continues behind it. Do not add any new object. Keep everything else exactly the same.")


def _iou(a, b) -> float:
    inter = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return inter / max(1, (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


def _reground(rgb: np.ndarray, e: dict):
    """An object grows once whatever covered it is gone: look for its box again on the cleaned picture."""
    try:
        found = llm.ground(Image.fromarray(rgb), e["name_en"])
    except llm.LLMError as err:
        log.warning("re-grounding %s failed: %s", e["name_en"], err)
        return e["box"]
    best = max(found, key=lambda f: _iou(f["box"], e["box"]), default=None)
    return tuple(best["box"]) if best and _iou(best["box"], e["box"]) > 0.3 else e["box"]


def _still_there(before: np.ndarray, after: np.ndarray, mask: np.ndarray, name_en: str) -> bool:
    """Klein sometimes swaps an object for a smaller one instead of removing it."""
    core = mask > 0.5
    if core.sum() < 64:
        return False
    same = float((edit._delta(before, after)[core] < 12).mean())
    if same < 0.15:
        return False
    # little changed inside the mask: either nothing was removed, or the object simply looks like its
    # background (a white lamp shade on a white wall). The LLM tells the two apart.
    h, w = before.shape[:2]
    x0, y0, x1, y1 = pad_box(bbox_of(mask, 0.5), 16, w, h)
    try:
        ans = llm.describe(Image.fromarray(after[y0:y1, x0:x1]),
                           f"Is a {name_en}, or a part of one, visible in this picture? Answer with one word: yes or no.",
                           max_tokens=8)
    except llm.LLMError:
        return same > 0.4
    return ans.strip().lower().startswith("yes")


CLEAN = ("Clean up this picture: remove smudges, stains, leftover shadows and leftover pieces of removed objects, "
         "so that walls, floor and background look even and natural. Do not add any object. "
         "Keep everything else exactly the same.")


def _reach(rgb: np.ndarray) -> int:
    """How far from an object its contact shadow may be picked up."""
    return int(0.045 * max(rgb.shape[:2]))


def _fill(comfy, rgb: np.ndarray, mask: np.ndarray, engine: str, name_en: str, name: str,
          notes: list[str]) -> tuple[np.ndarray, np.ndarray]:
    """-> (picture without the object, mask of the pixels that were replaced)."""
    if engine == "klein":
        for attempt in range(2):
            res = edit.klein_instruct(comfy, rgb, REMOVE.format(name=name_en), mask=dilate(mask, 6), protect="auto",
                                      reach=_reach(rgb), seed=None if attempt == 0 else 7919)
            if not _still_there(rgb, res["rgb"], mask, name_en):
                return res["rgb"], res["mask"]
        notes.append(f"「{name}」用 Klein 移不乾淨，這一件改用 LaMa 補背景")
    return gpu.run(fill.fill_lama, rgb, mask), dilate((mask > 0.05).astype(np.float32), 12)


def _shadow(before: np.ndarray, after: np.ndarray, mask: np.ndarray, reach: int) -> np.ndarray:
    """The contact shadow an object cast, as the alpha of a black layer: after * (1 - alpha) == before.
    Non-zero only where removing the object made its surroundings lighter, and only in patches that touch it."""
    body = (mask > 0.3).astype(np.float32)
    valid = (dilate(body, 3) < 0.5).astype(np.float32)  # the object's own pixels say nothing about its shadow
    grey = [cv2.cvtColor(im, cv2.COLOR_RGB2GRAY).astype(np.float32) + 1.0 for im in (before, after)]
    raw = np.clip(1.0 - grey[0] / grey[1], 0.0, 0.8) * valid
    a = cv2.GaussianBlur(raw, (0, 0), 3) / np.maximum(cv2.GaussianBlur(valid, (0, 0), 3), 1e-3)
    near = (dilate(body, reach) > 0.5) & (valid > 0.5)
    if near.sum() > 64:  # an even lightening all around the object is the fill's tone, not a shadow: take it off
        a = np.clip(a - float(np.percentile(a[near], 40)), 0.0, 0.8)
    a = a * (dilate(valid, 9) > 0.5) * (dilate(body, reach) > 0.5)  # may slide under the object's soft edge
    n, labels = cv2.connectedComponents((a > 0.1).astype(np.uint8), connectivity=8)
    touching = np.unique(labels[(dilate(body, 8) > 0.5) & (labels > 0)])
    return a * feather(dilate(np.isin(labels, touching).astype(np.float32), 5), 4)


def auto(rgb: np.ndarray, max_objects: int = 5, mode: str = "fast", fill_engine: str = "lama", text_layer: bool = True,
         shadows: bool = True, comfy=None, progress=None) -> dict:
    """Returns {"layers": [{name, kind, image (RGBA, canvas size), text?}] bottom to top, "notes": [str]}.
    shadows (peel mode with Klein only): each object layer carries the contact shadow it cast, so the shadow
    moves with the object and the background is left without it."""
    say = progress or (lambda frac, msg=None: None)
    notes: list[str] = []
    h, w = rgb.shape[:2]
    work = rgb.copy()
    texts: list[dict] = []
    comfy_ok = comfy is not None and comfy.online()
    if fill_engine == "klein" and not comfy_ok:
        fill_engine = "lama"
        notes.append("ComfyUI 未連線，補背景改用 LaMa")

    if text_layer:
        say(0.03, "辨識文字")
        flat = [it for it in textops.detect(rgb) if it["flat"]]
        if flat:
            say(0.08, f"文字 {len(flat)} 段：配對字型")
            texts = text_layers(rgb, flat)
            say(0.14, "抹除文字")
            work = gpu.run(fill.fill_ink, rgb, textops.ink_mask(rgb, flat), 0)

    say(0.18, "LLM 列出可分離的元素")
    try:
        elements = [e for e in llm.list_elements(Image.fromarray(work), 2, max_objects) if e["kind"] == "object" or not text_layer]
    except llm.LLMError as e:
        log.warning("list_elements failed: %s", e)
        elements = []
        notes.append(f"LLM 無法列出元素（{e}），改用顯著主體")
    if not elements:
        sal = matting.auto_subject(work)
        box = bbox_of(sal, 0.5)
        elements = [{"name": "主體", "name_en": "main subject", "box": box}] if box else []
    elements = elements[:max_objects]

    if comfy_ok and len(elements) > 1:
        say(0.24, "深度估計：決定前後順序")
        try:
            depth = depth_of(comfy, work)
            for e in elements:
                x0, y0, x1, y1 = e["box"]
                e["near"] = float(np.median(depth[y0:y1, x0:x1]))
            elements.sort(key=lambda e: -e["near"])
        except Exception as e:  # ordering is a refinement: keep the LLM's front-to-back order, but say so
            log.warning("depth ordering failed: %s", e)
            notes.append("深度估計失敗，前後順序改用 LLM 判斷")

    objects: list[dict] = []  # front to back
    taken = np.zeros((h, w), np.float32)
    touched = np.zeros((h, w), np.float32)  # every pixel a fill replaced
    n = max(1, len(elements))
    for i, e in enumerate(elements):
        say(0.28 + 0.6 * i / n, f"切出 {e['name']}（{i + 1}/{n}）")
        box = _reground(work, e) if mode == "peel" and objects else e["box"]
        mask = _object_mask(work, box, digest(work))
        if mode == "fast":
            mask = mask * (1 - taken)
        if not _usable(mask):
            notes.append(f"略過「{e['name']}」：選取範圍不合理")
            continue
        col, alpha = matting.cutout(work, mask, "fine")
        image = rgba(col, alpha)
        if mode == "peel":
            say(0.28 + 0.6 * (i + 0.5) / n, f"補上 {e['name']} 後面的畫面")
            filled, changed = _fill(comfy, work, mask, fill_engine, e["name_en"], e["name"], notes)
            if shadows and fill_engine == "klein":  # LaMa leaves shadows on the background
                cast = _shadow(work, filled, mask, _reach(work))
                if cast.max() > 0.08:
                    image = Image.alpha_composite(rgba(np.zeros_like(work), cast), image)
            touched = np.maximum(touched, changed)
            work = filled
        else:
            taken = np.maximum(taken, (mask > 0.5).astype(np.float32))
        objects.append({"name": e["name"], "kind": "image", "image": image, "name_en": e["name_en"]})

    if mode != "peel" and taken.max() > 0:
        say(0.9, "補背景")
        work = _fill(comfy, work, taken, fill_engine, " and the ".join(o["name_en"] for o in objects), "前景物件", notes)[0]
    elif fill_engine == "klein" and len(objects) > 1:
        say(0.92, "統一補過的背景")  # several fills, each with its own tone: one pass over all of them evens it out
        work = edit.klein_instruct(comfy, work, CLEAN, mask=touched, protect="mask")["rgb"]
    say(0.97, "整理圖層")
    background = {"name": "背景（AI 補完）" if objects or texts else "背景", "kind": "image",
                  "image": Image.fromarray(work).convert("RGBA"), "full": True}
    return {"layers": [background] + objects[::-1] + texts, "notes": notes}


def cut_selection(rgb: np.ndarray, mask: np.ndarray, quality: str = "fine") -> Image.Image:
    """Selection -> RGBA cutout on a canvas-size image."""
    col, alpha = matting.cutout(rgb, mask, quality)
    return rgba(col, alpha)
