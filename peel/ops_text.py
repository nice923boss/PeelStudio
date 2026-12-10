"""Text operations: read the text in a picture, change what it says, restyle it, translate it, add new text.

Baked-in text is read with OCR. Changing it means taking the old ink out (LaMa) and typesetting the new wording
with a real font, so the spelling is always right, in any language. Latin text can instead be redrawn in place by
Klein ("scene" mode: follows curvature and refraction); that result is read back with OCR before it is kept.

Import peel.ops, never this module directly: ops_edit takes _retext from here while ops is still loading.
"""
from __future__ import annotations

import json
import re

import cv2
import numpy as np

from . import decompose, edit, fill, gen, gpu, imgutil, llm, store, textops
from .imgutil import bbox_of, dilate, feather
from .ops import (LAYER, WHITE, OpError, P, _best, _cache, _find_layer, _full, _hex, _klein, _norm, _pct, _pixels,
                  _relayer, _target, _visible, op, view)

STYLE_KEYS = ("content", "font", "size", "color", "align", "spacing", "stretch", "line_height", "stroke_color",
              "stroke_width", "curve")
FALLBACK_FONTS = ("Malgun Gothic", "Yu Gothic", "Meiryo", "Microsoft YaHei", "Segoe UI", "Leelawadee UI", "Nirmala UI", "Arial")
FONT_EXAMPLES = ["Georgia", "Impact", "Arial Black", "微軟正黑體 Bold", "標楷體"]


def _short(text) -> str:
    return str(text).replace("\n", " ")[:12]


# ---------- fonts and fitting ----------

def _resolve_font(name) -> str | None:
    """A font key from a key or a human name; None when nothing was asked for."""
    name = str(name or "").strip()
    if not name:
        return None
    try:
        return textops.face_of(name)["key"]
    except ValueError:
        face = textops.find_font(name)
    if not face:
        raise OpError(f"這台電腦沒有「{name}」字型：把字型檔（ttf / otf）放進 PeelStudio 的 fonts 資料夾後，按「重新整理字型」再試一次")
    return face["key"]


def _font_key(content: str, key: str | None) -> str:
    """A face that can draw the text: the wanted one when it has every glyph, else the nearest fallback."""
    if key and textops.covers(key, content):
        return key
    cands = [gen.font_for(content)] + [f["key"] for f in map(textops.find_font, FALLBACK_FONTS) if f]
    for k in cands:
        if textops.covers(k, content):
            return k
    return next((f["key"] for f in textops.fonts() if not f["symbol"] and textops.covers(f["key"], content)),
                key or cands[0])


def _fit_new(props: dict, old_text: str, bw: float, bh: float, ink=None, ref: dict | None = None) -> dict:
    """Size, glyph width and spacing that put new wording where `old_text` stood. They come from the old wording
    (`ref` = its properties when already fitted, `ink` = mask of the original lettering) when both are the same
    script: a descender in the new word must not shrink it, and a face squeezed to match stays squeezed. A result
    that is too wide loses its extra spacing, then shrinks: letters never overlap."""
    new, old_text = str(props["content"]), str(old_text)
    if old_text.strip() and textops.has_cjk(old_text) == textops.has_cjk(new) and textops.covers(props["font"], old_text):
        ref = ref or textops.fit({**props, "content": old_text}, bw, bh, ink)
        size, spacing, stretch = float(ref["size"]), float(ref.get("spacing", 0)), float(ref.get("stretch", 1) or 1)
    else:  # another script: its glyphs keep their own proportions
        ref = textops.fit(props, bw, bh, squeeze=0.85)
        size, spacing, stretch = ref["size"], min(ref["spacing"], 0.3), ref["stretch"]
    gaps = max(1, max(len(ln) for ln in new.split("\n")) - 1)
    width = textops.render({**props, "size": size, "spacing": 0.0, "stretch": stretch}).width
    spacing = max(0.0, min(spacing, (bw * 1.02 - width) / gaps / size / stretch))
    if width > bw * 1.02:
        size *= bw / width
    return {**props, "size": round(float(size), 2), "spacing": round(float(spacing), 4), "stretch": round(float(stretch), 4)}


def _retext(pid: str, layer: dict, changes: dict) -> dict:
    """A text layer typeset again with some properties changed -> the new layer (same id, not committed).
    A layer that still shows the original pixels becomes real type here."""
    old = layer["text"]
    exact = bool(old.get("pixel_exact"))
    props = {k: v for k, v in {**old, **changes}.items() if k != "pixel_exact"}
    box = old.get("box") or ([layer["w"], layer["h"]] if exact else None)
    if "size" in changes:  # an explicit size wins over the box the text was fitted to
        props.pop("box", None)
        box = None
    elif box and "spacing" not in changes and "stretch" not in changes:
        if "content" in changes:
            props = {**_fit_new(props, old["content"], *box, ref=None if "font" in changes else old), "box": list(box)}
        elif exact or "font" in changes:
            props = {**textops.fit(props, *box), "box": list(box)}
    img = textops.render(props)
    rot = props.get("angle", 0) if exact else layer.get("rot", 0)
    cx, cy = layer["x"] + layer["w"] / 2, layer["y"] + layer["h"] / 2
    if box or rot:
        x = cx - img.width / 2
    else:  # free text grows away from the side it is aligned to
        x = {"left": layer["x"], "right": layer["x"] + layer["w"] - img.width}.get(props.get("align"), cx - img.width / 2)
    name = layer["name"]
    if "content" in changes:
        name = f"{name.split('：')[0] if '：' in name else '文字'}：{_short(props['content'])}"
    new = store.make_layer(pid, img, name, "text", x=round(x), y=round(cy - img.height / 2), crop=False, text=props, rot=rot)
    return {**new, **{k: layer[k] for k in ("id", "opacity", "visible", "locked") if k in layer}}


def _tint_layer(pid: str, doc: dict, layer: dict, code: str) -> dict:
    """New colour for a text layer that still shows the original pixels: the letter shapes stay as they are."""
    rgb, alpha = _pixels(doc, layer)
    res = edit.recolor_hex(rgb, alpha, code)
    return {**_relayer(pid, layer, imgutil.rgba(res["rgb"], alpha)), "kind": "text", "text": {**layer["text"], "color": code}}


# ---------- reading ----------

def _ocr(pid: str, doc: dict) -> tuple[list[dict], np.ndarray]:
    """The baked-in text of the picture (editable text layers left out) -> (items, the rgb they were read from)."""
    rgb, key = view(doc, text=False)
    path = _cache(pid, f"ocr_{key}.json")
    if not path.exists():
        path.write_text(json.dumps(textops.detect(rgb), ensure_ascii=False), encoding="utf-8")
    return json.loads(path.read_text(encoding="utf-8")), rgb


def _text_layers(doc: dict) -> list[dict]:
    return [l for l in _visible(doc) if l["kind"] == "text"]


def _sub_text(text: str, old: str, new: str) -> str:
    """Swap the part of `text` that reads `old` (case, spaces and punctuation ignored) for `new`."""
    chars = [re.escape(c) for c in _norm(old)]
    if not chars:
        return new
    out = re.sub(r"[\s\W_]*".join(chars), lambda m: new, text, count=1, flags=re.I)
    return out if out != text else new


def _reads(rgb: np.ndarray, box, content: str) -> tuple[bool, str]:
    """OCR check of a result: does the area of `box` now read `content`? -> (yes / no, what was read)."""
    want = _norm(content)
    h, w = rgb.shape[:2]
    x0, y0, x1, y1 = imgutil.pad_box(tuple(int(v) for v in box), int(0.5 * (box[3] - box[1])) + 12, w, h)

    def ok(seen: list[str]) -> bool:
        return any(_norm(s) == want for s in seen) or (bool(want) and want in _norm("".join(seen)))

    seen = [it["text"] for it in textops.detect(rgb, min_score=0.3)
            if it["box"][0] < x1 and it["box"][2] > x0 and it["box"][1] < y1 and it["box"][3] > y0]
    if not ok(seen):  # small or tilted text often reads better alone and enlarged
        crop = rgb[y0:y1, x0:x1]
        k = 2 if crop.shape[0] < 160 else 1
        big = cv2.resize(crop, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC) if k > 1 else crop
        again = [it["text"] for it in textops.detect(np.ascontiguousarray(big), min_score=0.3)]
        if ok(again) or not seen:
            seen = again
    return ok(seen), " / ".join(seen)


# ---------- baked text -> text layers ----------

def _text_props(rgb: np.ndarray, item: dict, content: str, font: str | None = None, color: str | None = None):
    """Text properties that put `content` where the OCR item stands: same height, width, tilt and colour
    -> (props, centre x, centre y)."""
    x0, y0, x1, y1 = item["box"]
    cx, cy, bw, bh, angle = (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0, float(item.get("angle", 0))
    raw = textops._ink(rgb, np.asarray(item["quad"], np.float32))[0].astype(np.uint8)

    def upright(deg: float) -> np.ndarray:
        if abs(deg) < 0.05:
            return raw
        return cv2.warpAffine(raw, cv2.getRotationMatrix2D((cx, cy), deg, 1.0), raw.shape[::-1], flags=cv2.INTER_NEAREST)

    est = angle + (textops.tilt(upright(angle)) or 0.0)  # the OCR quad corrected by the letters themselves
    angle = 0.0 if min(abs(angle), abs(est)) < 1.0 else est  # either reading may be off by most of a degree
    ink = upright(angle)
    if angle:  # the box of tilted text is larger than the text: measure it upright
        up = bbox_of(ink.astype(np.float32), 0.5)
        if up:
            x0, y0, x1, y1 = up
            bw, bh = x1 - x0, y1 - y0
    if font is None:
        ranked = textops.match_fonts(rgb, item, top=1)
        font = ranked[0]["key"] if ranked else None
    base = textops.new_text(content, font=_font_key(content, font), color=color or item["color"], align="left")
    fitted = _fit_new(base, item["text"], bw, bh, ink[y0:y1, x0:x1])
    return {**fitted, "box": [int(bw), int(bh)], "angle": round(angle, 2)}, cx, cy


def _typeset(pid: str, props: dict, cx: float, cy: float) -> dict:
    img = textops.render(props)
    return store.make_layer(pid, img, f"文字：{_short(props['content'])}", "text", x=round(cx - img.width / 2),
                            y=round(cy - img.height / 2), crop=False, text=props, rot=props.get("angle", 0))


def _holders(doc: dict, rgb: np.ndarray, items: list[dict]) -> dict[str, tuple[dict, list[dict]]]:
    """Which layer each baked text sits in -> {layer id: (layer, its items)}."""
    out: dict[str, tuple[dict, list[dict]]] = {}
    for it in items:
        holder = _target(doc, textops.ink_mask(rgb, [it]), skip_text=True)
        out.setdefault(holder["id"], (holder, []))[1].append(it)
    return out


def _leftover(filled: np.ndarray, items: list[dict]) -> np.ndarray | None:
    """After the ink was filled over: does OCR still read letters where an item stood (ink that could not be told
    from the surface, e.g. lettering the colour of a highlight)? -> block mask of what is left, or None."""
    h, w = filled.shape[:2]
    left = np.zeros((h, w), np.float32)
    for seen in textops.detect(filled):
        q = np.asarray(seen["quad"], np.float32)
        mid = (float(q[:, 0].mean()), float(q[:, 1].mean()))
        for it in items:
            if cv2.pointPolygonTest(np.asarray(it["quad"], np.float32), mid, False) < 0:
                continue
            x0, y0, x1, y1 = imgutil.pad_box(tuple(it["box"]), int(0.2 * (it["box"][3] - it["box"][1])) + 8, w, h)
            x0, y0 = max(x0, int(q[:, 0].min())), max(y0, int(q[:, 1].min()))
            x1, y1 = min(x1, int(q[:, 0].max()) + 1), min(y1, int(q[:, 1].max()) + 1)
            if x1 > x0 and y1 > y0:
                left[y0:y1, x0:x1] = 1.0
    return left if left.any() else None


def _retypeset(pid: str, doc: dict, rgb: np.ndarray, pairs: list[tuple], font: str | None = None,
               color: str | None = None, exact: bool = False, progress=None, notes: list | None = None):
    """Baked text becomes text layers: the ink is filled over in the layer that holds it, and each item is typeset
    with its new wording (exact=True: it keeps its own pixels instead). Nothing is committed.
    -> ({holder id: new holder layer}, [(holder id, text layer)])"""
    wording = {it["id"]: content for it, content in pairs}
    erased, added, done = {}, [], 0
    for lid, (holder, items) in _holders(doc, rgb, [it for it, _ in pairs]).items():
        if progress:
            progress(0.1 + 0.8 * done / len(pairs), "移除原本的字")
        layer_rgb, alpha = _pixels(doc, holder)
        mask = textops.ink_mask(rgb, items)
        ctx = layer_rgb if _full(alpha) else np.array(store.flatten(doc, store.upto(doc, lid), background=WHITE).convert("RGB"))
        fresh = gpu.run(fill.fill_ink, ctx, mask, 0)
        left = None if exact else _leftover(fresh, items)  # exact keeps the look: nothing more may go
        if left is not None:
            fresh, mask = gpu.run(fill.fill_lama, fresh, left), np.maximum(mask, left)
            if notes is not None:
                notes.append("原本的字有一部分和底色分不開，已把剩下的字整塊補平，請放大確認那一帶的底圖")
        if _full(alpha):
            out = fresh
        else:  # an object layer: filled with what lies below in view, the layer keeps its own outline
            out = imgutil.blend(layer_rgb, fresh, feather(dilate((mask > 0.05).astype(np.float32), 3), 4))
        erased[lid] = _relayer(pid, holder, imgutil.rgba(out, alpha))
        for it in items:
            done += 1
            if progress:
                progress(0.1 + 0.8 * done / len(pairs), f"排版：{_short(wording[it['id']])}")
            props, cx, cy = _text_props(rgb, it, wording[it["id"]], font, color)
            if exact:
                own = decompose.text_layers(rgb, [it], match=False)[0]
                layer = store.make_layer(pid, own["image"], own["name"], "text", text={**props, "pixel_exact": True})
            else:
                layer = _typeset(pid, props, cx, cy)
            added.append((lid, layer))
    return erased, added


def _apply_text(pid: str, label: str, erased: dict | None = None, added=(), changed: dict | None = None) -> dict:
    """One history step: holders and changed text layers are swapped, each new text layer goes right above its holder."""
    swap = {**(erased or {}), **(changed or {})}

    def fn(layers):
        out = []
        for l in layers:
            out.append(swap.get(l["id"], l))
            out.extend(t for lid, t in added if lid == l["id"])
        return out
    return store.update(pid, label, fn)


def _known(items: list[dict], layers: list[dict]) -> str:
    seen = [l["text"]["content"] for l in layers] + [it["text"] for it in items]
    return "、".join(f"「{_short(s)}」" for s in seen[:12]) or "（沒有讀到任何文字）"


def _find_text(doc: dict, items: list[dict], p: dict, wanted: str):
    """The text an operation means -> (text layer or OCR item or None, matched only a part of it)."""
    layers = _text_layers(doc)
    if p.get("layer"):
        layer = _find_layer(doc, p["layer"])
        if layer["kind"] != "text":
            raise OpError("這個圖層不是文字層：請先用「轉成可編輯文字層」")
        return layer, False
    if p.get("id"):
        hit = next((it for it in items if it["id"] == p["id"]), None)
        if hit is None:
            raise OpError("找不到這段文字（畫面已經改變），請重新偵測文字")
        return hit, False
    if wanted:
        return _best([(l["text"]["content"], l) for l in reversed(layers)] + [(it["text"], it) for it in items], wanted, 0.5)
    both = layers + items
    return (both[0], False) if len(both) == 1 else (None, False)


# ---------- operations ----------

@op("text_detect", "偵測文字", "讀出畫面中所有的文字（內容、位置、顏色），並列出已經可以編輯的文字層。改字、翻譯、換字型會自己偵測，不必先呼叫這個。", group="文字", light=True)
def _text_detect(pid, p, progress):
    doc = store.load(pid)
    items, _ = _ocr(pid, doc)
    layers = [{"id": l["id"], "text": l["text"]["content"], "exact": bool(l["text"].get("pixel_exact"))}
              for l in doc["layers"] if l["kind"] == "text"]
    return {"items": items, "layers": layers,
            "message": f"畫面中讀到 {len(items)} 段文字：{_known(items, [])}；可編輯文字層 {len(layers)} 個" if items or layers
            else "畫面中沒有讀到文字"}


@op("text_match", "比對字型", "找出這台電腦上與畫面中某段文字最像的字型。", group="文字", chat=False, light=True, params=[
    P("id", "str", "偵測文字回傳的代號")])
def _text_match(pid, p, progress):
    doc = store.load(pid)
    items, rgb = _ocr(pid, doc)
    item = next((it for it in items if it["id"] == p.get("id")), None)
    if item is None:
        raise OpError("找不到這段文字（畫面已經改變），請重新偵測文字")
    ranked = textops.match_fonts(rgb, item, top=6)
    return {"fonts": ranked, "message": f"最接近的字型：{ranked[0]['label']}" if ranked else "沒有找到相近的字型"}


@op("text_replace", "改字", "把畫面裡的文字換成別的字（例如把 OPEN 改成 CLOSED），也能修正生成圖片裡寫錯的字。位置、大小、顏色沿用原本的字，改完會用 OCR 複核拼字。", group="文字", params=[
    P("old", "str", "要換掉的文字（畫面上現有的字，可以只給其中一段）。畫面只有一段文字時可以省略"),
    P("new", "str", "新的文字"),
    P("mode", "str", "font：移除原字後用真實字型重排，任何語言都不會寫錯（預設）。scene：交給 AI 在場景裡重畫，會跟著瓶身弧度、玻璃折射，只適用英文與數字，寫錯會自動改用 font", "font", ["font", "scene"]),
    P("font", "str", "字型名稱。不給則自動比對原本的字型", examples=FONT_EXAMPLES),
    P("color", "str", "色碼，例如 #2F6F62。不給則沿用原本的顏色"),
    P("id", "str", "偵測文字回傳的代號", chat=False), LAYER])
def _text_replace(pid, p, progress):
    doc = store.load(pid)
    new = None if p.get("new") is None else str(p["new"]).replace("\\n", "\n").strip()
    old, font, color = str(p.get("old") or "").strip(), _resolve_font(p.get("font")), _hex(p.get("color"))
    if not new and not font and not color:
        raise OpError("請給新的文字")
    progress(0.05, "讀取畫面上的文字")
    items, rgb = _ocr(pid, doc)
    hit, part = _find_text(doc, items, p, old)
    if hit is None:
        raise OpError(f"畫面中找不到「{old}」。目前讀到的文字：{_known(items, _text_layers(doc))}" if old
                      else f"請說明要改哪一段文字。目前讀到的文字：{_known(items, _text_layers(doc))}")
    is_layer = "asset" in hit
    cur = hit["text"]["content"] if is_layer else hit["text"]
    content = cur if not new else (_sub_text(cur, old, new) if part else new)
    label = f"改字：{_short(content)}" if content != cur else "文字樣式"
    notes = []

    if is_layer:
        t = hit["text"]
        if content == cur and color and not font and t.get("pixel_exact"):
            _apply_text(pid, label, changed={hit["id"]: _tint_layer(pid, doc, hit, color)})
            return {"verified": True, "text": cur, "layer": hit["id"], "message": f"已把「{_short(cur)}」改成 {color}"}
        key = _font_key(content, font or t["font"])
        changes = {k: v for k, v in (("content", content), ("font", key), ("color", color)) if v and v != t.get(k)}
        if not changes and not t.get("pixel_exact"):
            raise OpError("文字沒有任何變化")
        _apply_text(pid, label, changed={hit["id"]: _retext(pid, hit, changes)})
        return {"verified": True, "text": content, "layer": hit["id"],
                "message": f"已把文字層改成「{_short(content)}」（真實字型排版，拼字與輸入完全一致）"}

    if (p.get("mode") or "font") == "scene" and content != cur:
        if not content.isascii():
            notes.append("中文與非英數文字走真實字型排版（AI 融合無法寫出正確的中文）")
        elif font or color:
            notes.append("指定了字型或色碼，改用真實字型排版（AI 融合無法保證字型與色碼）")
        else:
            holder = _target(doc, textops.ink_mask(rgb, [hit]), skip_text=True)
            h, w = rgb.shape[:2]
            bx0, by0, bx1, by1 = hit["box"]
            pad = int(0.25 * (by1 - by0)) + 6
            wider = int(max(0.0, len(content) / max(len(cur), 1) - 1) * (bx1 - bx0) / 2)  # room for a longer word
            mask = np.zeros((h, w), np.float32)
            mask[max(0, by0 - pad): min(h, by1 + pad), max(0, bx0 - pad - wider): min(w, bx1 + pad + wider)] = 1.0
            prompt = (f'change the text "{cur}" to "{content}", keep the same font, colour, size, perspective and '
                      f"curvature, keep everything else exactly the same")
            seen = ""
            for n, seed in enumerate((None, 7919)):
                img, share, _ = _klein(doc, holder, prompt, mask, "within",
                                       gen._sub(progress, 0.1 + 0.42 * n, 0.48 + 0.42 * n, f"AI 融合改字（第 {n + 1} 次）"), seed=seed)
                cand = _relayer(pid, holder, img)
                after = view({**doc, "layers": [cand if l["id"] == holder["id"] else l for l in doc["layers"]]}, text=False)[0]
                ok, seen = _reads(after, hit["box"], content)
                if ok:
                    _apply_text(pid, label, changed={holder["id"]: cand})
                    return {"verified": True, "read": seen, "mode": "scene", "text": content, "changed": round(share, 4),
                            "message": f"已在場景中把「{_short(cur)}」改成「{_short(content)}」，OCR 複核讀到「{seen}」，改動範圍 {_pct(share)}"}
            notes.append(f"AI 融合兩次都沒有寫對（讀到「{seen or '讀不到'}」），已改用真實字型排版")

    erased, added = _retypeset(pid, doc, rgb, [(hit, content)], font=font, color=color, notes=notes,
                               progress=lambda f, m=None: progress(0.2 + 0.7 * f, m))
    after = _apply_text(pid, label, erased, added)
    ok, seen = _reads(view(after)[0], hit["box"], content)
    if not ok:
        notes.append(f"OCR 複核讀到「{seen or '讀不到'}」，與輸入不完全相同：字是照輸入的內容排版的，請放大確認畫面")
    face = textops.face_of(added[0][1]["text"]["font"])["label"]
    done = f"已把「{_short(cur)}」改成「{_short(content)}」" if content != cur else f"已重新排版「{_short(cur)}」"
    return {"verified": ok, "read": seen, "mode": "font", "text": content, "layer": added[0][1]["id"], "font": face, "notes": notes,
            "message": "；".join([f"{done}（字型 {face}，成為可編輯的文字層）" + ("，OCR 複核通過" if ok else "")] + notes)}


@op("text_convert", "轉成可編輯文字層", "把畫面裡的文字變成獨立的文字層：外觀保持原樣（沿用原本的像素），之後可以直接改內容、字型、顏色、位置。", group="文字", params=[
    P("text", "str", "只轉換這段文字。不給則轉換畫面上全部的文字"),
    P("ids", "list", "偵測文字回傳的代號清單", chat=False)])
def _text_convert(pid, p, progress):
    doc = store.load(pid)
    progress(0.03, "讀取畫面上的文字")
    items, rgb = _ocr(pid, doc)
    if p.get("ids"):
        items = [it for it in items if it["id"] in set(p["ids"])]
    elif str(p.get("text") or "").strip():
        hit = _best([(it["text"], it) for it in items], p["text"], 0.5)[0]
        if hit is None:
            raise OpError(f"畫面中找不到「{p['text']}」。目前讀到的文字：{_known(items, [])}")
        items = [hit]
    if not items:
        raise OpError("畫面中沒有讀到可以轉換的文字")
    erased, added = _retypeset(pid, doc, rgb, [(it, it["text"]) for it in items], exact=True, progress=progress)
    _apply_text(pid, "轉成文字層", erased, added)
    return {"layers": [t["id"] for _, t in added], "message": f"已把 {len(added)} 段文字轉成可編輯的文字層：{_known(items, [])}"}


@op("translate", "翻譯文字", "把畫面上所有的文字翻成另一種語言，位置與大小不變，用真實字型排版（中日韓文也不會寫錯）。", group="文字", params=[
    P("language", "str", "目標語言", examples=["繁體中文", "English", "日本語", "한국어", "Español", "Français"])])
def _translate(pid, p, progress):
    lang = str(p.get("language") or "").strip()
    if not lang:
        raise OpError("請指定要翻成哪一種語言")
    doc = store.load(pid)
    progress(0.03, "讀取畫面上的文字")
    items, rgb = _ocr(pid, doc)
    layers = _text_layers(doc)
    texts = [it["text"] for it in items] + [l["text"]["content"] for l in layers]
    if not texts:
        raise OpError("畫面中沒有找到文字")
    progress(0.08, f"翻譯 {len(texts)} 段文字")
    out = [s.strip() for s in llm.translate(texts, lang)]
    pairs = [(it, s) for it, s in zip(items, out) if s and _norm(s) != _norm(it["text"])]
    erased, added = _retypeset(pid, doc, rgb, pairs, progress=lambda f, m=None: progress(0.15 + 0.8 * f, m)) if pairs else ({}, [])
    changed = {l["id"]: _retext(pid, l, {"content": s, "font": _font_key(s, l["text"]["font"])})
               for l, s in zip(layers, out[len(items):]) if s and s != l["text"]["content"]}
    if not pairs and not changed:
        return {"count": 0, "message": f"文字已經是{lang}，沒有需要翻譯的內容"}
    _apply_text(pid, f"翻譯：{lang}", erased, added, changed)
    return {"count": len(pairs) + len(changed), "texts": [s for _, s in pairs] + [l["text"]["content"] for l in changed.values()],
            "message": f"已把 {len(pairs) + len(changed)} 段文字翻成{lang}，都是可編輯的文字層"}


@op("text_style", "換字型／文字顏色", "更換文字的字型或顏色，內容與版面位置不變。不指定哪段文字時，套用到畫面上所有的文字。", group="文字", params=[
    P("font", "str", "字型名稱（要已經安裝在這台電腦，或放在 PeelStudio 的 fonts 資料夾）", examples=FONT_EXAMPLES),
    P("color", "str", "色碼，例如 #2F6F62"),
    P("text", "str", "只改這段文字。不給則全部"), LAYER])
def _text_style(pid, p, progress):
    font, color = _resolve_font(p.get("font")), _hex(p.get("color"))
    if not font and not color:
        raise OpError("請指定字型或色碼")
    doc = store.load(pid)
    progress(0.03, "讀取畫面上的文字")
    items, rgb = _ocr(pid, doc)
    wanted = str(p.get("text") or "").strip()
    if p.get("layer") or wanted:
        hit = _find_text(doc, items, p, wanted)[0]
        if hit is None:
            raise OpError(f"畫面中找不到「{wanted}」。目前讀到的文字：{_known(items, _text_layers(doc))}")
        targets = [hit]
    else:
        targets = _text_layers(doc) + items
    if not targets:
        raise OpError("畫面中沒有找到文字")
    changed, pairs, notes = {}, [], []
    for t in targets:
        said = t["text"]["content"] if "asset" in t else t["text"]
        if font and _font_key(said, font) != font:
            notes.append(f"這個字型沒有「{_short(said)}」需要的字，這段改用最接近的字型")
        if "asset" not in t:
            pairs.append(t)
        elif t["text"].get("pixel_exact") and not font:
            changed[t["id"]] = _tint_layer(pid, doc, t, color)
        else:
            ch = {"font": _font_key(said, font) if font else None, "color": color}
            changed[t["id"]] = _retext(pid, t, {k: v for k, v in ch.items() if v})
    erased, added = {}, []
    if pairs and font:
        erased, added = _retypeset(pid, doc, rgb, [(it, it["text"]) for it in pairs], font=font, color=color, notes=notes,
                                   progress=lambda f, m=None: progress(0.1 + 0.85 * f, m))
    elif pairs:  # colour only: the letters stay as they are, their pixels move to the new colour
        for lid, (holder, its) in _holders(doc, rgb, pairs).items():
            layer_rgb, alpha = _pixels(doc, holder)
            res = edit.recolor_hex(layer_rgb, textops.ink_mask(rgb, its, grow=1) * alpha, color)
            erased[lid] = _relayer(pid, holder, imgutil.rgba(res["rgb"], alpha))
    what = "、".join(x for x in (textops.face_of(font)["label"] if font else None, color) if x)
    _apply_text(pid, f"文字樣式：{what}", erased, added, changed)
    n = len(pairs) + len(changed)
    return {"count": n, "notes": notes, "message": "；".join([f"已把 {n} 段文字改成 {what}"] + notes)}


@op("text_add", "加文字", "在畫面上加一段新的文字（真實字型的文字層，之後可以再改內容、字型、顏色、大小、位置）。", group="文字", light=True, params=[
    P("content", "str", "文字內容，換行寫 \\n"),
    P("font", "str", "字型名稱。不給則依品牌設定或文字內容自動選", examples=FONT_EXAMPLES),
    P("size", "float", "字級（像素）。不給則為畫布高度的 8%"),
    P("color", "str", "色碼。不給則自動挑一個和底色對比足夠的顏色"),
    P("x", "float", "文字中心點的 x 座標（像素）。不給則水平置中"),
    P("y", "float", "文字中心點的 y 座標（像素）。不給則垂直置中")])
def _text_add(pid, p, progress):
    doc = store.load(pid)
    content = str(p.get("content") or "").replace("\\n", "\n").strip()
    if not content:
        raise OpError("請輸入文字內容")
    w, h = doc["width"], doc["height"]
    brand = doc.get("brand") or {}
    key = _font_key(content, _resolve_font(p.get("font")) or brand.get("font") or gen.font_for(content))
    props = textops.new_text(content, font=key, size=float(p.get("size") or 0.08 * h))
    img = textops.render(props)
    if img.width > 0.9 * w:
        props = {**props, "size": round(props["size"] * 0.9 * w / img.width, 2)}
        img = textops.render(props)
    cx = float(p["x"]) if p.get("x") is not None else w / 2
    cy = float(p["y"]) if p.get("y") is not None else h / 2
    x, y = round(cx - img.width / 2), round(cy - img.height / 2)
    color = _hex(p.get("color"))
    if not color:
        under = view(doc)[0][max(0, y):max(0, y + img.height), max(0, x):max(0, x + img.width)]
        color = gen.contrast_pick(brand.get("palette") or ["#111111", "#FFFFFF"], under if under.size else view(doc)[0])
    props = {**props, "color": color}
    layer = store.make_layer(pid, textops.render(props), f"文字：{_short(content)}", "text", x=x, y=y, crop=False, text=props)
    store.update(pid, f"加文字：{_short(content)}", lambda layers: layers + [layer])
    return {"layer": layer["id"], "message": f"已加上文字「{_short(content)}」（{textops.face_of(key)['label']}，{color}）"}


@op("text_update", "修改文字層屬性", "直接設定文字層的屬性（內容、字型、字級、顏色、對齊、字距、行距、外框、弧度）。", group="文字", chat=False, light=True, params=[
    LAYER, P("props", "dict", "要改的屬性：content、font、size、color、align（left／center／right）、spacing（字距，相對字級）、stretch（字寬，1 = 原寬，0.5 到 1.6）、line_height、stroke_color、stroke_width（像素）、curve（弧度，-100 到 100）")])
def _text_update(pid, p, progress):
    doc = store.load(pid)
    layer = _find_layer(doc, p.get("layer"))
    if layer["kind"] != "text":
        raise OpError("這個圖層不是文字層：請先用「轉成可編輯文字層」")
    t, ch = layer["text"], {}
    for k, v in (p.get("props") or {}).items():
        if k not in STYLE_KEYS or v is None:
            continue
        if k == "content":
            v = str(v)
            if not v.strip():
                raise OpError("文字內容不可以是空白（要拿掉請刪除圖層）")
        elif k == "font":
            v = _resolve_font(v)
        elif k in ("color", "stroke_color"):
            v = _hex(v)
        elif k == "align":
            if v not in ("left", "center", "right"):
                raise OpError("對齊只能是 left、center、right")
        else:
            v = float(v)
        if v is not None and v != t.get(k):
            ch[k] = v
    if not ch:
        return {"layer": layer["id"], "message": "文字層沒有變化"}
    content = ch.get("content", t["content"])
    key = _font_key(content, ch.get("font") or t["font"])
    note = ""
    if key != (ch.get("font") or t["font"]):
        ch["font"], note = key, "（原字型缺字，已換成最接近的字型）"
    if set(ch) == {"color"} and t.get("pixel_exact"):
        new = _tint_layer(pid, doc, layer, ch["color"])
    else:
        new = _retext(pid, layer, ch)
    _apply_text(pid, f"文字：{_short(content)}", changed={layer["id"]: new})
    return {"layer": layer["id"], "message": f"已更新文字層「{_short(content)}」{note}"}
