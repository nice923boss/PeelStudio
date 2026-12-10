"""Operations that change pixels: instruction edit, material, exact colour, depth-banded relight, upscale."""
from __future__ import annotations

import cv2
import numpy as np
from PIL import Image

from . import edit, export, gen, imgutil, relight, store, textops
from .ops import (LAYER, OpError, P, _comfy, _depth, _english, _find_layer, _full, _hex, _klein, _obj_name, _pct, _pick, _pixels, _relayer, _replace, _scaled_text, _selection, _swap, _target, _the, _variant,
                  _visible, op, view)
from .ops_text import _retext


# ---------- generative edits ----------

@op("edit", "指令修改", "用一句話修改畫面（加東西、換東西、改風格、改天氣…）。沒提到的地方保持原樣，可連續多輪修改。", group="編輯", target=True, params=[
    P("prompt", "str", "修改指令，中英文皆可，例如「把沙發換成深綠色絲絨」"),
    P("protect", "str", "auto（預設）選取範圍加上和它相連、真的有變的地方（新東西比選取範圍大的部分、影子、反光）；"
                        "mask 只改選取範圍內（新東西比選取範圍大時邊緣會被切掉）；none 整張採用 AI 結果", None, ["auto", "mask", "none"]),
    P("whole", "bool", "多圖層時是否以整張合成畫面為對象（結果放在最上層的新圖層）", False), LAYER])
def _edit(pid, p, progress):
    doc = store.load(pid)
    said = str(p.get("prompt") or "").strip()
    prompt = _english(said)
    if not prompt:
        raise OpError("請輸入修改指令")
    sel = _selection(doc)
    protect = p.get("protect") or "auto"
    label = f"修改：{said[:16]}"
    if len(_visible(doc)) > 1 and (p.get("whole") or (sel is None and not p.get("layer"))):
        rgb = np.array(view(doc)[0])
        res = edit.klein_instruct(_comfy(), rgb, prompt, mask=sel, protect=protect if sel is not None or protect == "none" else "auto",
                                  progress=progress)
        m = res["mask"]
        if (m > 0.05).sum() < 16:
            raise OpError("AI 沒有做出任何改動，換個說法再試一次")
        layer = store.make_layer(pid, imgutil.rgba(res["rgb"], m), f"編輯：{said[:12]}", "image")
        store.update(pid, label, lambda layers: layers + [layer])
        share = float((m > 0.05).mean())
    else:
        layer = _pick(doc, p, sel)
        img, share, _ = _klein(doc, layer, prompt, sel, protect, progress)
        if share <= 0:
            raise OpError("AI 沒有做出任何改動，換個說法再試一次")
        _swap(pid, label, _relayer(pid, layer, img))
    return {"changed": round(share, 4), "message": f"已修改，畫面有 {_pct(share)} 的範圍改變，其餘保持不變"}


@op("material", "換材質", "把選取的物件換成另一種材質，形狀與位置不變，反光與影子跟著更新。", group="編輯", target=True, params=[
    P("material", "str", "材質名稱，可自由填寫", examples=list(edit.MATERIALS)), LAYER])
def _material(pid, p, progress):
    doc = store.load(pid)
    mat = str(p.get("material") or "").strip()
    if not mat:
        raise OpError("請指定材質，例如 木頭、大理石")
    sel = _selection(doc)
    layer = _pick(doc, p, sel)
    rgb, alpha = _pixels(doc, layer)
    if sel is None and _full(alpha):
        raise OpError("請先選取要換材質的物件")
    mask = sel * alpha if sel is not None else alpha
    progress(0.05, "辨識物件")
    target = (layer.get("name_en") if sel is None else None) or _obj_name(rgb, mask, p.get("target"))
    said, who = mat, str(p.get("target") or "").strip() or (layer["name"] if sel is None else "選取的物件")
    if mat not in edit.MATERIALS and not mat.isascii():
        mat = _english(mat, "material")
    img, share, _ = _klein(doc, layer, edit.material_prompt(_the(target), mat), mask, "auto", progress,
                           reach=int(0.15 * max(rgb.shape[:2])))
    _swap(pid, f"換材質：{said[:12]}", _relayer(pid, layer, img))
    return {"changed": round(share, 4), "message": f"已把「{who}」換成「{said}」材質，改動範圍 {_pct(share)}"}


@op("recolor", "指定色碼", "把選取範圍（或文字層、物件圖層）換成指定的色碼，保留明暗層次。文字層是真實字型重排，色碼完全一致。", group="編輯", target=True, params=[
    P("hex", "str", "色碼，例如 #2F6F62"), LAYER])
def _recolor(pid, p, progress):
    doc = store.load(pid)
    code = _hex(p.get("hex"))
    if not code:
        raise OpError("請指定色碼，例如 #2F6F62")
    sel = _selection(doc)
    layer = _find_layer(doc, p["layer"]) if p.get("layer") else (_target(doc, sel) if sel is not None else None)
    if layer is None:
        raise OpError("請先選取要換色的範圍")
    t = layer.get("text") if layer["kind"] == "text" else None
    if t and not t.get("pixel_exact"):
        _swap(pid, f"換色：{code}", _retext(pid, layer, {"color": code}))
        return {"target": code, "measured": code, "error": 0, "message": f"文字已改成 {code}（真實字型重排，色碼完全一致）"}
    rgb, alpha = _pixels(doc, layer)
    if t:
        m = alpha
    elif sel is not None:
        m = sel * alpha
    elif not _full(alpha):
        m = alpha
    else:
        raise OpError("請先選取要換色的範圍")
    res = edit.recolor_hex(rgb, m, code)
    new = _relayer(pid, layer, imgutil.rgba(res["rgb"], alpha))
    if t:
        new = {**new, "kind": "text", "text": {**t, "color": code}}
    _swap(pid, f"換色：{code}", new)
    return {"target": res["target"], "measured": res["measured"], "error": res["error"],
            "message": f"已換成 {res['target']}，實測主色 {res['measured']}（各色版最大誤差 {res['error']}）"}


# ---------- relight ----------

def _settings(p: dict) -> dict:
    s = p.get("settings")
    if isinstance(s, dict):
        b = s.get("bands")
        if not isinstance(b, list) or len(b) != 3:
            raise OpError("打光設定需要遠、中、近三段")
        cuts = sorted(float(c) for c in (s.get("cuts") or [0.34, 0.67]))[:2]
        return {"cuts": cuts, "soft": float(s.get("soft", 0.12)), "mood": s.get("mood") or None,
                "bands": [{**relight.NEUTRAL, **{k: x[k] for k in relight.NEUTRAL if k in x}} for x in b]}
    mood = str(p.get("mood") or "").strip()
    if mood:
        base = relight.default_settings("原圖")
        labels = {v[0]: k for k, v in relight.MOODS.items()}
        mood = mood if mood in relight.MOODS else labels.get(mood) or _english(mood, "scene")
        return {**base, "mood": mood, "bands": [{**x, "ai": 1.0} for x in base["bands"]]}
    preset = p.get("preset") or "原圖"
    if preset not in relight.PRESETS:
        raise OpError(f"沒有這個打光預設：{preset}")
    return relight.default_settings(preset)


def _needs_ai(s: dict) -> bool:
    return bool(s.get("mood")) and any(x["ai"] > 0 for x in s["bands"])


@op("relight", "重新打光", "依深度把畫面分成遠、中、近三段，各自調整光線（白天、黃昏、夜晚…），可以遠景入夜而近景留光。", group="打光", params=[
    P("preset", "str", "內建預設", None, list(relight.PRESETS)),
    P("mood", "str", "整張交給 AI 重打光的氣氛：可用內建代號，也可自由描述（例如「燭光晚餐」）", None, examples=list(relight.MOODS)),
    P("settings", "dict", "完整設定 {cuts, soft, mood, bands: [遠, 中, 近]}，每段可設 exposure、temperature、tint、saturation、contrast、wash、wash_amount、ai", chat=False),
    P("split", "bool", "是否輸出成遠景、中景、近景三個圖層（之後可分別調整）", False)])
def _relight(pid, p, progress):
    doc = store.load(pid)
    s = _settings(p)
    vis = _visible(doc)
    if not vis:
        raise OpError("沒有可見的圖層")
    rgb, key = view(doc)
    depth = _depth(pid, rgb, key, gen._sub(progress, 0.0, 0.3, "分析深度"))
    variant = _variant(pid, rgb, key, s["mood"], gen._sub(progress, 0.3, 0.92, "AI 重打光")) if _needs_ai(s) else None
    progress(0.95, "合成")
    tag = p.get("preset") or p.get("mood") or "自訂"
    single = len(vis) == 1 and _full(_pixels(doc, vis[0])[1])
    if p.get("split"):
        new = [store.make_layer(pid, im, n, "image", crop=False)
               for im, n in zip(relight.split(rgb, depth, s, variant), ("遠景", "中景", "近景"))]
    else:
        img = Image.fromarray(relight.apply(rgb, depth, s, variant)).convert("RGBA")
        made = store.make_layer(pid, img, vis[0]["name"] if single else f"重打光：{tag}", "image", crop=False)
        new = [{**made, "id": vis[0]["id"]} if single else made]
    store.update(pid, f"打光：{tag}", (lambda layers: _replace(layers, {vis[0]["id"]}, new)) if single else (lambda layers: layers + new))
    return {"layers": [l["id"] for l in new],
            "message": f"已套用打光「{tag}」" + ("，並拆成遠景、中景、近景三個圖層" if p.get("split") else "")}


@op("relight_prepare", "分析深度", "先算好深度圖（以及指定氣氛的 AI 打光版本），之後調整打光滑桿就能即時預覽。", group="打光", chat=False, params=[
    P("mood", "str", "要預先算好的 AI 氣氛（可省略）", None, examples=list(relight.MOODS))])
def _relight_prepare(pid, p, progress):
    doc = store.load(pid)
    rgb, key = view(doc)
    mood = str(p.get("mood") or "").strip()
    _depth(pid, rgb, key, gen._sub(progress, 0.0, 0.35 if mood else 1.0, "分析深度"))
    if mood:
        _variant(pid, rgb, key, mood, gen._sub(progress, 0.35, 1.0, "AI 重打光"))
    return {"mood": mood or None, "message": "深度分析完成" + ("，AI 打光版本已備妥" if mood else "")}


def relight_preview(pid: str, params: dict, long_side: int = 1024) -> tuple[Image.Image, dict]:
    """Numpy only, from the cached depth and AI variant, so sliders can be dragged live."""
    doc = store.load(pid)
    s = _settings(params)
    rgb, key = view(doc)
    depth = _depth(pid, rgb, key, compute=False)
    if depth is None:
        raise OpError("請先按「分析深度」")
    variant = _variant(pid, rgb, key, s["mood"], compute=False) if s.get("mood") else None
    k = min(1.0, long_side / max(rgb.shape[:2]))
    if k < 1:
        size = (round(rgb.shape[1] * k), round(rgb.shape[0] * k))
        rgb, depth = cv2.resize(rgb, size, interpolation=cv2.INTER_AREA), cv2.resize(depth, size, interpolation=cv2.INTER_AREA)
        variant = cv2.resize(variant, size, interpolation=cv2.INTER_AREA) if variant is not None else None
    return Image.fromarray(relight.apply(rgb, depth, s, variant)), {"ai_missing": _needs_ai(s) and variant is None}


# ---------- resolution ----------

def _scale_layer(pid: str, c, layer: dict, k: float, canvas_area: int, quality: str, progress) -> dict:
    tw, th = max(1, round(layer["w"] * k)), max(1, round(layer["h"] * k))
    t = layer.get("text") if layer["kind"] == "text" else None
    if t and not t.get("pixel_exact"):  # real text is set again at the new size: sharp at any resolution
        props = _scaled_text(t, k)
        img = textops.render(props)
        cx, cy = (layer["x"] + layer["w"] / 2) * k, (layer["y"] + layer["h"] / 2) * k
        return {**layer, "asset": store.add_asset(pid, img), "text": props, "w": img.width, "h": img.height,
                "x": round(cx - img.width / 2), "y": round(cy - img.height / 2)}
    asset = store.get_asset(pid, layer["asset"])
    need = max(tw / asset.width, th / asset.height)
    if need > 1.05 and min(asset.size) >= 16:
        q = quality if layer["w"] * layer["h"] >= 0.6 * canvas_area else "fast"
        asset = gen.upscale(c, asset, round(max(asset.size) * need), quality=q, progress=progress)
    if asset.size != (tw, th):
        asset = asset.resize((tw, th), Image.LANCZOS)
    out = {**layer, "asset": store.add_asset(pid, asset), "x": round(layer["x"] * k), "y": round(layer["y"] * k), "w": tw, "h": th}
    return {**out, "text": _scaled_text(t, k)} if t else out


@op("upscale", "提升畫質", "把畫面放大到 2K / 4K / 8K（長邊）。可以匯出成高畫質檔，或直接把整份畫布（每個圖層）放大。", group="畫質", params=[
    P("tier", "str", "目標等級（長邊像素：2K = 2048、4K = 3840、8K = 7680）", "4K", list(gen.TIERS)),
    P("quality", "str", "fast 模型放大（十幾秒）；quality 分塊重繪細節（數分鐘）", "fast", ["fast", "quality"]),
    P("apply", "str", "export 匯出成檔案、畫布不變；document 把畫布與所有圖層放大", "export", ["export", "document"])])
def _upscale(pid, p, progress):
    doc = store.load(pid)
    tier = str(p.get("tier") or "4K").upper()
    if tier not in gen.TIERS:
        raise OpError(f"沒有這個畫質等級：{tier}（可用 2K、4K、8K）")
    w, h = doc["width"], doc["height"]
    k = gen.TIERS[tier] / max(w, h)
    if k <= 1:
        raise OpError(f"畫布已經是 {w}×{h}，不需要再提升到 {tier}")
    if not _visible(doc):
        raise OpError("畫布是空的，沒有可以放大的內容")
    c, quality = _comfy(), p.get("quality", "fast")
    if p.get("apply", "export") == "document":
        n = len(doc["layers"])
        new = [_scale_layer(pid, c, l, k, w * h, quality, gen._sub(progress, i / n, (i + 1) / n, f"圖層 {i + 1}/{n}"))
               for i, l in enumerate(doc["layers"])]
        W, H = round(w * k), round(h * k)
        store.update(pid, f"提升畫質到 {tier}", lambda layers: new, width=W, height=H)
        store.set_selection(doc, None)
        return {"size": [W, H], "message": f"畫布已從 {w}×{h} 放大到 {W}×{H}"}
    out = gen.upscale(c, store.flatten(doc), gen.TIERS[tier], quality=quality, progress=gen._sub(progress, 0.0, 0.9, "放大"))
    path = export.out_path(doc, f"_{tier}.png")
    out.save(path, compress_level=4)
    return {"files": [str(path)], "size": list(out.size), "message": f"已匯出 {out.width}×{out.height} 的高畫質檔：{path.name}"}
