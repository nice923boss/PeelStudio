"""Layer management and history: show, hide, order, merge, move, undo, redo, add a picture."""
from __future__ import annotations

import numpy as np
from PIL import Image

from . import store, textops
from .imgutil import bbox_of
from .ops import OpError, P, _find_layer, _relayer, _replace, _scaled_text, _visible, op


# ---------- layer management ----------

def _set_props(pid: str, layer: dict, v: dict) -> dict:
    out = dict(layer)
    for k in ("x", "y", "w", "h"):
        if k in v:
            out[k] = int(round(float(v[k])))
    out["w"], out["h"] = max(1, out["w"]), max(1, out["h"])
    if "rot" in v:
        out["rot"] = round(float(v["rot"]), 2)
    if "opacity" in v:
        out["opacity"] = float(np.clip(float(v["opacity"]), 0, 1))
    for k in ("visible", "locked"):
        if k in v:
            out[k] = bool(v[k])
    if str(v.get("name") or "").strip():
        out["name"] = str(v["name"]).strip()[:40]
    t = layer.get("text") if layer["kind"] == "text" else None
    if t and not t.get("pixel_exact") and out["h"] != layer["h"]:  # resizing real text changes its font size
        props = _scaled_text(t, out["h"] / layer["h"])
        img = textops.render(props)
        cx, cy = out["x"] + out["w"] / 2, out["y"] + out["h"] / 2
        out = {**out, "asset": store.add_asset(pid, img), "text": props, "w": img.width, "h": img.height,
               "x": round(cx - img.width / 2), "y": round(cy - img.height / 2)}
    return out


LAYER_ACTIONS = {"show": "顯示", "hide": "隱藏", "delete": "刪除", "rename": "改名", "opacity": "不透明度", "top": "移到最上層",
                 "bottom": "移到最下層", "up": "上移一層", "down": "下移一層", "duplicate": "複製", "merge": "向下合併",
                 "flatten": "合併可見圖層", "rasterise": "轉成一般圖層", "order": "重新排序", "props": "調整位置大小"}


@op("layer", "圖層操作", "顯示、隱藏、刪除、改名、調不透明度、調順序、複製、合併、移動縮放旋轉。", group="圖層", light=True, params=[
    P("action", "str", "、".join(f"{k} {v}" for k, v in LAYER_ACTIONS.items()), None, list(LAYER_ACTIONS)),
    P("layer", "str", "圖層：名稱、代號，或由上往下數的序號（1 = 最上層）。flatten 與 order 不需要"),
    P("value", "any", "rename：新名稱；opacity：0 到 1（或 0 到 100 的百分比）；order：由下到上的圖層代號清單；"
      "props：{x, y, w, h, rot, opacity, visible, locked, name} 中要改的項目")])
def _layer(pid, p, progress):
    doc = store.load(pid)
    act, val = p.get("action"), p.get("value")
    if act not in LAYER_ACTIONS:
        raise OpError(f"沒有這個圖層操作：{act}")
    label = LAYER_ACTIONS[act]
    if act == "flatten":
        vis = _visible(doc)
        if not vis:
            raise OpError("沒有可見的圖層")
        new = store.make_layer(pid, store.flatten(doc), "合併圖層", "image")
        store.update(pid, label, lambda layers: _replace(layers, {l["id"] for l in vis}, [new]))
        return {"layer": new["id"], "message": f"已把 {len(vis)} 個可見圖層合併成一層"}
    if act == "order":
        ids = [str(i) for i in (val or [])]
        if sorted(ids) != sorted(l["id"] for l in doc["layers"]):
            raise OpError("圖層順序清單與現有圖層不符")
        store.update(pid, label, lambda layers: [store.find(layers, i) for i in ids])
        return {"message": "已重新排序圖層"}
    layer = _find_layer(doc, p.get("layer"))
    lid, name = layer["id"], layer["name"]

    def one(change):
        return lambda layers: [change(l) if l["id"] == lid else l for l in layers]

    def move(where):
        def fn(layers):
            i = next(k for k, l in enumerate(layers) if l["id"] == lid)
            rest = layers[:i] + layers[i + 1:]
            at = {"top": len(rest), "bottom": 0, "up": min(len(rest), i + 1), "down": max(0, i - 1)}[where]
            return rest[:at] + [layers[i]] + rest[at:]
        return fn

    if act in ("show", "hide"):
        fn = one(lambda l: {**l, "visible": act == "show"})
    elif act == "delete":
        fn = lambda layers: [l for l in layers if l["id"] != lid]
    elif act == "rename":
        new_name = str(val or "").strip()[:40]
        if not new_name:
            raise OpError("請給新的圖層名稱")
        fn = one(lambda l: {**l, "name": new_name})
    elif act == "opacity":
        try:
            v = float(val)
        except (TypeError, ValueError):
            raise OpError("不透明度請給 0 到 1 的數字") from None
        fn = one(lambda l: {**l, "opacity": float(np.clip(v / 100 if v > 1 else v, 0, 1))})
    elif act in ("top", "bottom", "up", "down"):
        fn = move(act)
    elif act == "duplicate":
        copy = {**layer, "id": store.new_id("l"), "name": f"{name} 複製"[:40], "x": layer["x"] + 24, "y": layer["y"] + 24}
        fn = lambda layers: [x for l in layers for x in ((l, copy) if l["id"] == lid else (l,))]
    elif act == "merge":
        i = next(k for k, l in enumerate(doc["layers"]) if l["id"] == lid)
        if i == 0:
            raise OpError("下面沒有可以合併的圖層")
        below = doc["layers"][i - 1]
        img = store.flatten(doc, [{**below, "visible": True}, {**layer, "visible": True}])
        merged = {**_relayer(pid, below, img), "opacity": 1.0}
        fn = lambda layers: _replace(layers, {lid, below["id"]}, [merged])
    elif act == "rasterise":
        flat = _relayer(pid, layer, store.layer_canvas(doc, layer, with_opacity=False))
        fn = one(lambda l: flat)
    else:
        if not isinstance(val, dict):
            raise OpError("props 需要一組要修改的屬性")
        changed = _set_props(pid, layer, val)
        fn = one(lambda l: changed)
    store.update(pid, f"{label}：{name[:12]}", fn)
    return {"layer": lid, "message": f"已{label}「{name}」"}


@op("undo", "復原", "回到上一步。", group="歷史", light=True)
def _undo(pid, p, progress):
    doc = store.load(pid)
    if doc["cursor"] <= 0:
        raise OpError("已經是最初的狀態，沒有可以復原的步驟")
    label = doc["history"][doc["cursor"]]["label"]
    store.jump(pid, doc["cursor"] - 1)
    return {"message": f"已復原：{label}"}


@op("redo", "重做", "重做剛剛復原的那一步。", group="歷史", light=True)
def _redo(pid, p, progress):
    doc = store.load(pid)
    if doc["cursor"] >= len(doc["history"]) - 1:
        raise OpError("沒有可以重做的步驟")
    store.jump(pid, doc["cursor"] + 1)
    return {"message": f"已重做：{doc['history'][doc['cursor'] + 1]['label']}"}


def add_image(pid: str, img: Image.Image, name: str = "圖片", x=None, y=None, w=None, h=None,
              trim: bool = False) -> dict:
    """Bring a picture into the project: an empty canvas takes its size, otherwise it lands on top, centred unless
    (x, y) = its top-left corner is given. w / h set its size in canvas pixels (one of them keeps the proportions).
    trim: cut the transparent margin first, so (x, y, w, h) mean the visible picture."""
    doc = store.load(pid)
    img = img.convert("RGBA")
    if trim:
        box = bbox_of(np.asarray(img)[..., 3].astype(np.float32) / 255.0, 0.03)
        if box is not None:
            img = img.crop(box)
    if not doc["layers"]:
        layer = store.make_layer(pid, img, name, crop=False)
        store.update(pid, f"加入圖片：{name[:12]}", lambda layers: [layer], width=img.width, height=img.height)
        return layer
    if w or h:
        w, h = float(w or 0), float(h or 0)
        if w < 0 or h < 0 or (w == 0 and h == 0):
            raise OpError("寬或高必須大於 0")
        w = w or img.width * h / img.height
        h = h or img.height * w / img.width
        img = img.resize((max(1, round(w)), max(1, round(h))), Image.LANCZOS)
    else:
        k = min(1.0, doc["width"] / img.width, doc["height"] / img.height)
        if k < 1:
            img = img.resize((max(1, round(img.width * k)), max(1, round(img.height * k))), Image.LANCZOS)
    left = round(float(x)) if x is not None else (doc["width"] - img.width) // 2
    top = round(float(y)) if y is not None else (doc["height"] - img.height) // 2
    layer = store.make_layer(pid, img, name, x=left, y=top, crop=False)
    store.update(pid, f"加入圖片：{name[:12]}", lambda layers: layers + [layer])
    return layer
