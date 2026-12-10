"""Operations that decide what to work on and take a picture apart: select, decompose, extract, remove, cutout."""
from __future__ import annotations

import numpy as np
from PIL import Image

from . import decompose, gpu, imgutil, llm, matting, select, store
from .imgutil import bbox_of
from .ops import (LAYER, OpError, P, _box_mask, _comfy, _erase, _find_layer, _full, _obj_name, _pct, _pick, _pixels,
                  _relayer, _replace, _selection, _swap, _visible, op, view)


# ---------- selection ----------

@op("select", "選取", "決定接下來的操作要作用在哪裡。選取範圍存在伺服器上，不進歷史紀錄。", group="選取", light=True, params=[
    P("mode", "str", "click 點選（SAM）、box 框選、lasso 套索、text 用文字描述找、all 全選、invert 反選、clear 清除、layer 選取圖層內容",
      "click", ["click", "box", "lasso", "text", "all", "invert", "clear", "layer"]),
    P("points", "list", "click：[[x, y, 1 或 0]]（1 = 要、0 = 不要）；lasso：[[x, y], ...]，畫布像素座標", chat=False),
    P("box", "list", "box：[x0, y0, x1, y1]，畫布像素座標", chat=False),
    P("description", "str", "text：要選的東西，例如「左邊的花瓶」"),
    P("combine", "str", "與現有選取的關係：replace 取代、add 加入、subtract 減去", "replace", ["replace", "add", "subtract"]),
    P("level", "int", "click：0 小、1 中、2 大；不給則自動挑", chat=False),
    P("snap", "bool", "lasso：是否吸附物件邊緣", True, chat=False), LAYER])
def _select(pid, p, progress):
    doc = store.load(pid)
    mode, combine = p.get("mode", "click"), p.get("combine", "replace")
    h, w = doc["height"], doc["width"]
    cur, extra = store.get_selection(doc), {}
    if mode == "clear":
        store.set_selection(doc, None)
        return {"share": 0.0, "message": "已清除選取"}
    if mode == "all":
        new = np.ones((h, w), np.float32)
    elif mode == "invert":
        new, combine = (1 - cur if cur is not None else np.ones((h, w), np.float32)), "replace"
    elif mode == "layer":
        new = _pixels(doc, _find_layer(doc, p.get("layer")))[1]
    elif mode in ("click", "box", "lasso", "text"):
        rgb, key = view(doc)
        if mode == "click":
            pts = [(float(q[0]), float(q[1]), int(q[2]) if len(q) > 2 else 1) for q in p.get("points") or []]
            if not pts:
                raise OpError("請在畫面上點一下要選的東西")
            if not select.sam_available():
                raise OpError("找不到 SAM 模型檔（models/sam_vit_b_01ec64.pth），點選功能無法使用；請改用框選或套索")
            levels, pick = gpu.run(select.sam_levels, rgb, key, pts)
            lv = p.get("level")
            if isinstance(lv, int) and 0 <= lv < len(levels):
                pick = lv
            new, extra = levels[pick], {"levels": len(levels), "level": int(pick)}
        elif mode == "box":
            if not p.get("box") or len(p["box"]) != 4:
                raise OpError("框選需要 [x0, y0, x1, y1]")
            new = _box_mask(rgb, key, p["box"])
        elif mode == "lasso":
            pts = [(float(q[0]), float(q[1])) for q in p.get("points") or []]
            if len(pts) < 3:
                raise OpError("套索至少要三個點")
            new = select.from_region(rgb, select.lasso_region((h, w), pts), snap=bool(p.get("snap", True)))
        else:
            desc = str(p.get("description") or "").strip()
            if not desc:
                raise OpError("請描述要選的東西")
            boxes = llm.ground(Image.fromarray(rgb), desc)
            if not boxes:
                raise OpError(f"畫面中找不到「{desc}」")
            new = np.zeros((h, w), np.float32)
            for b in boxes[:6]:
                new = np.maximum(new, _box_mask(rgb, key, b["box"]).astype(np.float32))
            extra = {"found": len(boxes[:6])}
    else:
        raise OpError(f"沒有這種選取方式：{mode}")
    new = np.asarray(new, np.float32)
    if cur is not None and combine == "add":
        new = np.maximum(cur, new)
    elif cur is not None and combine == "subtract":
        new = cur * (1 - new)
    elif combine == "subtract":
        new = np.zeros((h, w), np.float32)
    store.set_selection(doc, new)
    share = float((new > 0.5).mean())
    box = bbox_of(new, 0.5)
    return {"share": round(share, 4), "box": list(box) if box else None, **extra,
            "message": f"已選取畫面的 {_pct(share)}" if share > 0 else "沒有選到東西"}


# ---------- layers out of a picture ----------

@op("decompose", "拆成圖層", "把一張圖自動拆成背景（挖空處由 AI 補完）、各個物件（透明底、留在原位）與文字層。", group="拆圖層", params=[
    P("max_objects", "int", "最多拆出幾個物件（1 到 8）", 5),
    P("mode", "str", "fast 快速（一次辨識、一次補背景）；peel 逐件剝離（由前往後一件一件移除，較慢、遮擋處較完整）", "fast", ["fast", "peel"]),
    P("fill_engine", "str", "補背景的方式：klein（預設）連影子一起清、補得較自然，每次約 1 分鐘，ComfyUI 沒開時自動改用 lama；lama 快但會留下影子", "klein", ["lama", "klein"]),
    P("text_layer", "bool", "是否把平面文字拆成獨立文字層", True),
    P("shadows", "bool", "物件圖層是否帶著自己的影子（peel + klein 才有）", True),
    P("finish", "bool", "fast 模式：被前面物件擋住的物件，用 AI 補出被擋住的部分（需要 ComfyUI，每件約 1 分鐘）", True), LAYER])
def _decompose(pid, p, progress):
    doc = store.load(pid)
    alpha = None
    if p.get("layer"):
        src = [_find_layer(doc, p["layer"])]
        rgb, a = _pixels(doc, src[0])
        if not _full(a):
            alpha = a
            rgb = (rgb * a[..., None] + 255 * (1 - a[..., None])).astype(np.uint8)
    else:
        src = _visible(doc)
        if not src:
            raise OpError("沒有可見的圖層")
        rgb = np.array(view(doc)[0])
    res = decompose.auto(rgb, max_objects=int(np.clip(int(p.get("max_objects", 5)), 1, 8)), mode=p.get("mode", "fast"),
                         fill_engine=p.get("fill_engine", "klein"), text_layer=bool(p.get("text_layer", True)),
                         shadows=bool(p.get("shadows", True)), finish=bool(p.get("finish", True)),
                         comfy=_comfy(need=False), progress=progress)
    if len(res["layers"]) < 2:
        raise OpError("畫面中找不到可以拆開的物件")
    new = []
    for s in res["layers"]:
        img = s["image"].convert("RGBA")
        if alpha is not None:
            px = np.array(img)
            px[..., 3] = (px[..., 3] * alpha).astype(np.uint8)
            img = Image.fromarray(px)
        layer = store.make_layer(pid, img, s["name"], s["kind"], crop=not (s.get("full") and alpha is None),
                                 **({"name_en": s["name_en"]} if s.get("name_en") else {}))
        if s.get("text"):
            layer["text"] = {**s["text"], "box": [layer["w"], layer["h"]], "angle": s["text"].get("angle", 0)}
        new.append(layer)
    ids = {l["id"] for l in src}
    store.update(pid, "拆成圖層", lambda layers: _replace(layers, ids, new))
    store.set_selection(doc, None)
    names = "、".join(l["name"] for l in new)
    return {"layers": [l["id"] for l in new], "notes": res["notes"],
            "message": f"拆成 {len(new)} 個圖層：{names}" + ("。" + "；".join(res["notes"]) if res["notes"] else "")}


@op("extract", "選取範圍拆成圖層", "把選取的東西去背後變成獨立圖層；cut 會把原處補上背景，copy 只複製。", group="拆圖層", target=True, params=[
    P("mode", "str", "cut 拆出並補背景、copy 只複製成新圖層", "cut", ["cut", "copy"]),
    P("fill", "str", "原處補背景的方式：auto 自動、lama、klein、none 留透明洞", "auto", ["auto", "lama", "klein", "none"]),
    P("quality", "str", "去背邊緣：fine 精細（髮絲）、fast 快速", "fine", ["fine", "fast"]),
    P("name", "str", "新圖層的名稱"), LAYER])
def _extract(pid, p, progress):
    doc = store.load(pid)
    sel = _selection(doc, need=True)
    layer = _pick(doc, p, sel)
    rgb, alpha = _pixels(doc, layer)
    m = sel * alpha
    if (m > 0.5).sum() < 16:
        raise OpError("選取範圍在這個圖層上沒有內容")
    progress(0.1, "去背")
    cut = np.array(decompose.cut_selection(rgb, m, p.get("quality", "fine")))
    cut[..., 3] = (cut[..., 3] * alpha).astype(np.uint8)
    name = str(p.get("name") or p.get("target") or "擷取物件")[:24]
    name_en = _obj_name(rgb, m, p["target"]) if p.get("target") else None
    new = store.make_layer(pid, Image.fromarray(cut), name, "image", **({"name_en": name_en} if name_en else {}))
    notes: list[str] = []
    rest = layer
    if p.get("mode", "cut") == "cut":
        progress(0.4, "補背景")
        rest = _erase(pid, doc, layer, np.maximum(m, cut[..., 3] / 255.0), p.get("fill", "auto"), name_en, name, notes)
    store.update(pid, f"拆出圖層：{name}", lambda layers: _replace(layers, {layer["id"]}, ([rest] if rest else []) + [new]))
    store.set_selection(doc, None)
    return {"layer": new["id"], "notes": notes, "message": f"已把「{name}」拆成獨立圖層" + ("。" + "；".join(notes) if notes else "")}


@op("remove", "移除並補背景", "把選取的東西從畫面移除，原處由 AI 補上背景。", group="拆圖層", target=True, params=[
    P("fill_engine", "str", "auto 自動、lama 快、klein 較會補大面積、none 只挖洞", "auto", ["auto", "lama", "klein", "none"]), LAYER])
def _remove(pid, p, progress):
    doc = store.load(pid)
    sel = _selection(doc, need=True)
    layer = _pick(doc, p, sel)
    m = sel * (_pixels(doc, layer)[1] > 0.02)
    if (m > 0.5).sum() < 16:
        raise OpError("選取範圍在這個圖層上沒有內容")
    progress(0.1, "移除並補背景")
    notes: list[str] = []
    new = _erase(pid, doc, layer, m, p.get("fill_engine", "auto"), None, str(p.get("target") or "物件"), notes)
    store.update(pid, "移除物件", lambda layers: _replace(layers, {layer["id"]}, [new] if new else []))
    store.set_selection(doc, None)
    return {"notes": notes, "message": "已移除並補上背景" + ("。" + "；".join(notes) if notes else "")}


@op("cutout", "去背", "把圖層變成透明背景：有選取就保留選取的東西，沒有就自動找主體。", group="去背", target=True, params=[
    P("quality", "str", "fine 精細（髮絲、毛邊）、fast 快速", "fine", ["fine", "fast"]),
    P("complete", "bool", "主體有一部分被前面的東西擋住時，用 AI 補出被擋住的部分，去背後是完整的主體（需要 ComfyUI，約 1 分鐘）", True),
    P("use_selection", "bool", "是否使用目前的選取範圍", True, chat=False), LAYER])
def _cutout(pid, p, progress):
    doc = store.load(pid)
    sel = _selection(doc) if p.get("use_selection", True) else None
    layer = _pick(doc, p, sel)
    rgb, alpha = _pixels(doc, layer)
    progress(0.2, "找主體" if sel is None else "去背")
    m = (sel if sel is not None else matting.auto_subject(rgb)) * alpha
    if (m > 0.5).sum() < 16:
        raise OpError("找不到可以去背的主體：請先用選取工具點一下要保留的東西")
    notes, src, done = [], rgb, None
    if p.get("complete", True) and _full(alpha):
        progress(0.3, "檢查主體有沒有被擋住")
        name_en = _obj_name(rgb, m, p.get("target"))
        front = decompose.hidden_by(rgb, m, name_en)
        if front:
            c = _comfy(need=False)
            if c is None:
                notes.append("主體有一部分被擋住；ComfyUI 未連線，沒有補出被擋住的部分")
            else:
                progress(0.4, "補出被擋住的部分")
                done = decompose.complete(c, rgb, m, name_en, front, progress=lambda f, msg=None: progress(None if f is None else 0.4 + 0.5 * f, msg))
                if done:
                    src, m = done
                else:
                    notes.append("被擋住的部分沒補成功，保留看得到的部分")
    col, a = matting.cutout(src, m, p.get("quality", "fine"))
    _swap(pid, "去背", _relayer(pid, layer, imgutil.rgba(col, a * alpha), full=False))
    store.set_selection(doc, None)
    msg = "已去背，背景變成透明" + ("，並補出被擋住的部分" if done else "")
    return {"notes": notes, "message": msg + ("。" + "；".join(notes) if notes else "")}
