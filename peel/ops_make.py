"""Making and delivering: generate pictures, grey-box to photo, consistent characters, brand kits, comics,
stickers and file export."""
from __future__ import annotations

import json
import re

import numpy as np
from PIL import Image

from . import edit, export, gen, imgutil, llm, matting, sticker, store, textops
from .ops import (LAYER, WHITE, OpError, P, _cache, _comfy, _english, _find_layer, _full, _hex, _pixels, _selection,
                  _visible, op, state_key, view)

RATIO = P("ratio", "str", "畫面比例", "1:1", list(gen.RATIOS))
NEW = P("new_project", "bool", "true：結果另開一個新專案（目前的畫布不動）；false：放進目前畫布成為最上層的新圖層。畫布是空的時候一律直接放進來", True)


def _prompt_en(text, fallback: str = "") -> str:
    text = str(text or "").strip()
    if not text:
        return fallback
    return text if text.isascii() else llm.to_prompt(text)


def _size(doc: dict, ratio, new: bool) -> tuple[int, int]:
    if ratio:
        if ratio not in gen.RATIOS:
            raise OpError(f"沒有這個比例：{ratio}（可用 {'、'.join(gen.RATIOS)}）")
        if new or not doc["layers"]:
            return gen.RATIOS[ratio]
    elif new or not doc["layers"]:
        return gen.RATIOS["1:1"]
    return edit.fit_dims(doc["width"], doc["height"], 1.0, 16)


def _place(pid: str, doc: dict, img: Image.Image, title: str, layer_name: str, label: str, new: bool,
           replace: bool = False) -> str:
    """Put a generated picture somewhere -> the project it went to. replace: it takes the place of every layer."""
    if not doc["layers"] or replace:  # the canvas takes the size of the picture
        if replace:
            store.set_selection(doc, None)  # it outlined something of the picture that is gone
        layer = store.make_layer(pid, img, layer_name, crop=False)
        store.update(pid, label, lambda layers: [layer], width=img.width, height=img.height, generated=True)
        return pid
    if new:
        made = store.create(title[:40], img)
        store.update(made["id"], None, lambda layers: [{**layers[0], "name": layer_name}], generated=True)
        return made["id"]
    layer = store.make_layer(pid, gen._cover(img, doc["width"], doc["height"]), layer_name, crop=False)
    store.update(pid, label, lambda layers: layers + [layer], generated=True)
    return pid


def _where(pid: str, target: str) -> str:
    return "" if target == pid else "（已另開新專案）"


def _source(doc: dict, ref) -> Image.Image:
    """The picture an operation starts from: one layer, or the whole canvas, on white."""
    if not _visible(doc):
        raise OpError("畫布是空的：請先開啟或生成一張圖")
    if ref:
        return store.flatten(doc, [{**_find_layer(doc, ref), "visible": True}], background=WHITE).convert("RGB")
    return Image.fromarray(view(doc)[0])


# ---------- generation ----------

@op("generate", "生成圖片", "用文字描述生成一張新的圖，之後可以接著用其他操作修改。生成後會用 OCR 讀出圖裡的字，寫錯的字可以再用「改字」修正。", group="生圖", params=[
    P("prompt", "str", "畫面描述，中英文皆可。要出現在圖上的字請用引號括起來", examples=["一隻戴著紅圍巾的柴犬坐在雪地裡，電影感光線", 'a bubble tea cup with the word "BOBA" on the label, studio product photo']),
    RATIO,
    P("engine", "str", "klein：速度快、聽得懂複雜指令（預設）；zimage：照片質感較強", "klein", ["klein", "zimage"]),
    NEW,
    P("replace", "bool", "true：新圖取代目前畫布上的所有圖層，畫布改成新圖的大小（對結果不滿意、想重來一張時用；可用復原回到上一張）。優先於 new_project", False)])
def _generate(pid, p, progress):
    doc = store.load(pid)
    said = str(p.get("prompt") or "").strip()
    if not said:
        raise OpError("請描述想要生成的畫面")
    replace = bool(p.get("replace")) and bool(doc["layers"])
    new = bool(p.get("new_project", True)) and not replace
    size = _size(doc, p.get("ratio"), new or replace)
    progress(0.03, "整理提示詞")
    prompt = _prompt_en(said)
    engine = "zimage" if p.get("engine") == "zimage" else "klein"
    img = gen.t2i(_comfy(), prompt, size, engine, progress=gen._sub(progress, 0.08, 0.92, "生成"))
    progress(0.95, "檢查圖上的文字")
    seen = [it["text"] for it in textops.detect(np.asarray(img))]
    target = _place(pid, doc, img, said, "生成圖", f"生成：{said[:14]}", new, replace)
    note = f"；圖上讀到的文字：{'、'.join(f'「{s[:16]}」' for s in seen[:8])}（有寫錯的可以用「改字」修正）" if seen else ""
    return {"project": target, "size": list(img.size), "prompt_en": prompt, "texts": seen,
            "message": f"已生成 {img.width}×{img.height} 的圖{_where(pid, target)}{note}"}


@op("blockout", "白模轉寫實", "把白模、灰階 3D 草稿或線稿變成寫實畫面：構圖與每個物體的位置不變，只換上材質與光線。", group="生成", params=[
    P("prompt", "str", "想要的樣子，例如「台南老街的木造茶攤車，紅燈籠，傍晚暖光」。不給則直接渲染成寫實照片"),
    P("strength", "float", "貼合原構圖的程度，0.5（自由）到 1.0（嚴格）", 0.85),
    P("mode", "str", "depth：依遠近深度（白模、3D 草稿）；canny：依線條（線稿、草圖）", "depth", ["depth", "canny"]), LAYER])
def _blockout(pid, p, progress):
    doc = store.load(pid)
    src = _source(doc, p.get("layer"))
    progress(0.03, "整理提示詞")
    prompt = _prompt_en(p.get("prompt"), "a photorealistic photograph of this scene, realistic materials, natural lighting, high detail")
    strength = float(np.clip(float(p.get("strength") or 0.85), 0.3, 1.2))
    mode = "canny" if p.get("mode") == "canny" else "depth"
    out = gen.blockout_to_photo(_comfy(), src, prompt, strength, mode, progress=gen._sub(progress, 0.08, 0.95, "渲染"))
    layer = store.make_layer(pid, out, "寫實渲染", crop=False)
    store.update(pid, "白模轉寫實", lambda layers: layers + [layer], generated=True)
    return {"layer": layer["id"], "prompt_en": prompt, "message": "已照原本的構圖渲染成寫實畫面（新圖層「寫實渲染」，原本的白模保留在下方）"}


@op("consistent", "角色／商品一致", "讓目前畫面裡的角色或商品出現在新的場景：長相、配色、畫風保持一致。", group="生成", params=[
    P("prompt", "str", "新的場景與動作，例如「在騎樓下的板凳上打盹」「放在竹編托盤上，窗邊晨光」"),
    P("subject", "str", "主角是什麼，例如「橘貓」「茶葉罐」。不給則指畫面的主體"),
    P("ratio", "str", "畫面比例。不給則和目前畫布相同", None, list(gen.RATIOS)), NEW, LAYER])
def _consistent(pid, p, progress):
    doc = store.load(pid)
    said = str(p.get("prompt") or "").strip()
    if not said:
        raise OpError("請描述新的場景")
    ref = _source(doc, p.get("layer"))
    new = bool(p.get("new_project", True))
    if p.get("ratio") and p["ratio"] not in gen.RATIOS:
        raise OpError(f"沒有這個比例：{p['ratio']}")
    size = gen.RATIOS[p["ratio"]] if p.get("ratio") and new else edit.fit_dims(doc["width"], doc["height"], 1.0, 16)
    progress(0.03, "整理提示詞")
    subject = str(p.get("subject") or "").strip()
    if subject and not subject.isascii():  # named from the picture: translated without it, 罐子 came back as "vase"
        subject = llm.describe(ref, f'The user calls something in this picture "{subject}". What kind of object or '
                               "character is it? Answer in 1 to 4 English words (what it is, not the text written on it).",
                               max_tokens=20).strip('".').lower()
    subject = subject or "main subject"
    subject = subject if subject.lower().startswith("the ") else f"the {subject}"
    prompt = f"{subject} from the image, {_english(said, 'scene')}, same character design, same colours and same art style"
    img = gen.with_refs(_comfy(), [ref], prompt, size, progress=gen._sub(progress, 0.08, 0.95, "生成"))
    target = _place(pid, doc, img, f"{doc['name']}：{said[:16]}", f"同角色：{said[:10]}", f"同角色：{said[:12]}", new)
    return {"project": target, "size": list(img.size), "prompt_en": prompt,
            "message": f"已生成同一個主角的新場景{_where(pid, target)}"}


@op("brand", "品牌套件", "依品牌名稱與簡述，一次做出海報、專輯封面、社群圖三件素材：共用色票、字型與畫風，標題是可編輯的文字層。各自存成一個專案。", group="生成", params=[
    P("name", "str", "品牌或活動名稱"),
    P("brief", "str", "品牌簡述：做什麼的、想要的感覺", examples=["台南老屋茶館，懷舊、手作感、青綠配磚紅"]),
    P("palette", "list", "指定色票（色碼清單，例如 [\"#1F3A2E\", \"#E8DCC2\"]）。不給則由 AI 配色"),
    P("font", "str", "標題字型名稱。不給則依風格自動選")])
def _brand(pid, p, progress):
    name, brief = str(p.get("name") or "").strip(), str(p.get("brief") or "").strip()
    if not name:
        raise OpError("請輸入品牌名稱")
    palette = p.get("palette") or []
    if isinstance(palette, str):
        palette = re.findall(r"#?[0-9A-Fa-f]{6}", palette)
    palette = [c for c in (_hex(c) for c in palette) if c]
    font = str(p.get("font") or "").strip() or None
    if font and not textops.find_font(font):
        raise OpError(f"這台電腦沒有「{font}」字型：把字型檔（ttf / otf）放進 PeelStudio 的 fonts 資料夾後再試一次")
    c = _comfy()
    progress(0.02, "規劃品牌視覺")
    plan = {**gen.brand_plan(name, brief or name, palette or None), "name": name}
    items = gen.brand_build(c, plan, font=font, progress=lambda f, m=None: progress(0.08 + 0.87 * (f or 0.0), m))
    made = []
    for item in items:
        doc = store.create(f"{name}：{item['name']}"[:40], item["art"])
        texts = [store.make_layer(doc["id"], t["image"], t["name"], "text", x=t["x"], y=t["y"], crop=False, text=t["text"])
                 for t in item["texts"]]
        store.update(doc["id"], None, lambda layers: [{**layers[0], "name": "主視覺"}] + texts, generated=True,
                     brand={"name": name, "palette": plan["palette"], "font": item["font"]})
        made.append({"id": doc["id"], "name": doc["name"], "kind": item["key"]})
    face = textops.face_of(items[0]["font"])["label"]
    return {"projects": made, "project": made[0]["id"], "palette": plan["palette"], "font": face,
            "message": f"已做好「{name}」的海報、專輯封面、社群圖（各一個專案）。色票 {'、'.join(plan['palette'])}，標題字型 {face}，標題都是可編輯的文字層"}


@op("comic", "漫畫", "把一段筆記或故事畫成多格漫畫：每格一張圖、同一組角色，對白與旁白是可編輯的文字層（中文不會寫錯）。", group="生成", params=[
    P("notes", "str", "故事或筆記內容"),
    P("panels", "int", "格數，1 到 8", 4),
    P("style", "str", "畫風，例如「日系黑白漫畫」「美式彩色漫畫」「可愛四格」。不給則自動決定")])
def _comic(pid, p, progress):
    notes = str(p.get("notes") or "").strip()
    if not notes:
        raise OpError("請輸入故事或筆記內容")
    doc = store.load(pid)
    c = _comfy()
    progress(0.02, "規劃分鏡")
    plan = gen.comic_plan(notes, int(p.get("panels") or 4), str(p.get("style") or "").strip())
    tidy = lambda s: re.sub(r"\s*—+\s*", "，", str(s or "")).strip("， ")  # noqa: E731
    plan = {**plan, "panels": [{**q, "caption": tidy(q.get("caption")), "dialogue": tidy(q.get("dialogue"))} for q in plan["panels"]]}
    res = gen.comic_build(c, plan, progress=lambda f, m=None: progress(0.08 + 0.88 * (f or 0.0), m))
    title = tidy(plan.get("title")) or "漫畫"
    empty = not doc["layers"]
    target = pid if empty else store.create(title[:40], size=tuple(res["size"]))["id"]
    layers = [store.make_layer(target, l["image"], l["name"], l["kind"], x=l["x"], y=l["y"], crop=False,
                               **({"text": l["text"]} if "text" in l else {})) for l in res["layers"]]
    store.update(target, f"漫畫：{title[:12]}" if empty else None, lambda _: layers,
                 width=res["size"][0], height=res["size"][1], generated=True)
    return {"project": target, "title": title, "panels": len(plan["panels"]),
            "message": f"已畫好 {len(plan['panels'])} 格漫畫「{title}」{_where(pid, target)}，對白與旁白都是可編輯的文字層"}


# ---------- stickers ----------

def _sticker_src(doc: dict, ref) -> Image.Image:
    """The cut-out a sticker is made from: the selection, else a layer that is already cut out, else the main subject."""
    if not _visible(doc):
        raise OpError("畫布是空的：請先開啟或生成一張圖")
    if ref:
        rgb, alpha = _pixels(doc, _find_layer(doc, ref))
    else:
        im = np.asarray(store.flatten(doc))
        rgb, alpha = np.ascontiguousarray(im[..., :3]), im[..., 3].astype(np.float32) / 255.0
    sel = _selection(doc)
    if sel is not None and float((sel * alpha > 0.5).mean()) > 0.0005:
        rgb, alpha = matting.cutout(rgb, sel * alpha)
    elif _full(alpha):
        mask = matting.auto_subject(rgb)
        if float((mask > 0.5).mean()) < 0.002:
            raise OpError("找不到主體：請先選取要做成貼紙的東西")
        rgb, alpha = matting.cutout(rgb, mask)
    return imgutil.rgba(rgb, alpha)


def _sticker_build(pid: str, doc: dict, p: dict) -> tuple[Image.Image, np.ndarray, dict]:
    meta = {"border": float(p.get("border") or 0.035), "color": _hex(p.get("color")) or "#FFFFFF",
            "shadow": bool(p.get("shadow", True)), "layer": p.get("layer") or None}
    if meta["layer"] and not any(l["id"] == meta["layer"] for l in doc["layers"]):
        meta["layer"] = _find_layer(doc, meta["layer"])["id"]
    try:
        res = sticker.die_cut(_sticker_src(doc, meta["layer"]), meta["border"], meta["color"], meta["shadow"])
    except OpError:
        raise
    except ValueError as e:
        raise OpError(str(e)) from e
    res["image"].save(_cache(pid, "sticker.png"))
    Image.fromarray((res["cut"] * 255).astype(np.uint8), "L").save(_cache(pid, "sticker_cut.png"))
    meta = {**meta, "px": int(res["border"]), "key": state_key(doc)}
    _cache(pid, "sticker.json").write_text(json.dumps(meta), encoding="utf-8")
    return res["image"], res["cut"], meta


def _sticker(pid: str, doc: dict) -> tuple[Image.Image, np.ndarray]:
    """The current sticker of the project; made (again) when there is none or the picture changed since."""
    path = _cache(pid, "sticker.json")
    meta = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if meta.get("key") == state_key(doc) and _cache(pid, "sticker.png").exists() and _cache(pid, "sticker_cut.png").exists():
        return (Image.open(_cache(pid, "sticker.png")).convert("RGBA"),
                np.asarray(Image.open(_cache(pid, "sticker_cut.png")).convert("L"), np.float32) / 255.0)
    if meta.get("layer") and not any(l["id"] == meta["layer"] for l in doc["layers"]):
        meta["layer"] = None
    return _sticker_build(pid, doc, meta)[:2]


def _stamp(pid: str, doc: dict) -> None:
    """The canvas changed because of a sticker operation itself: the sticker on file is still the current one."""
    path = _cache(pid, "sticker.json")
    if path.exists():
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "key": state_key(doc)}), encoding="utf-8")


@op("sticker_make", "製作貼紙", "把主體做成模切貼紙：自動去背、加上外框與影子。有選取範圍就用選取的東西，否則自動找主體。做好後可以做實物模擬或匯出。", group="貼紙", target=True, params=[
    P("border", "float", "外框寬度：小於 1 是長邊的比例（0.035 = 3.5%），大於等於 1 是像素", 0.035),
    P("color", "str", "外框顏色的色碼", "#FFFFFF"),
    P("shadow", "bool", "是否加上柔和的影子", True),
    P("as_layer", "bool", "是否把貼紙放進畫布成為新圖層", False), LAYER])
def _sticker_make(pid, p, progress):
    doc = store.load(pid)
    progress(0.1, "去背與外框")
    img, _, meta = _sticker_build(pid, doc, p)
    if p.get("as_layer"):
        k = min(1.0, 0.8 * doc["width"] / img.width, 0.8 * doc["height"] / img.height)
        im = img if k >= 1 else img.resize((round(img.width * k), round(img.height * k)), Image.LANCZOS)
        layer = store.make_layer(pid, im, "貼紙", x=(doc["width"] - im.width) // 2, y=(doc["height"] - im.height) // 2)
        _stamp(pid, store.update(pid, "加入貼紙圖層", lambda layers: layers + [layer]))
    return {"size": list(img.size), "border": meta["px"], "preview": "cache/sticker.png",
            "message": f"貼紙做好了（{img.width}×{img.height}，外框 {meta['px']} 像素）。可以接著做實物模擬，或匯出 PNG、SVG、列印排版"}


@op("sticker_mockup", "貼紙實物模擬", "把貼紙貼到實物上看效果（AI 合成的照片，圖案可能有細微差異）。還沒做貼紙時會先自動製作。", group="貼紙", params=[
    P("surface", "str", "貼在哪裡。可用清單裡的名稱，或自己描述（例如「吉他琴身」）", "安全帽", examples=list(sticker.SURFACES)), NEW])
def _sticker_mockup(pid, p, progress):
    doc = store.load(pid)
    progress(0.03, "準備貼紙")
    img, _ = _sticker(pid, doc)
    surface = str(p.get("surface") or "安全帽").strip()
    where = surface
    if surface not in sticker.SURFACES:
        where = _english(surface, "object")
        where = where if where.lower().startswith("stuck") else f"stuck on {where}"
    shot = sticker.mockup(_comfy(), img, where, progress=gen._sub(progress, 0.08, 0.95, "合成"))
    new = bool(p.get("new_project", True))
    target = _place(pid, doc, shot, f"{doc['name']}：貼紙模擬", f"貼紙模擬：{surface[:10]}", f"貼紙模擬：{surface[:10]}", new)
    if target == pid:
        _stamp(pid, store.load(pid))
    return {"project": target, "surface": surface, "message": f"已合成貼紙貼在「{surface}」上的照片{_where(pid, target)}"}


@op("sticker_export", "匯出貼紙", "把貼紙存成檔案：透明 PNG、含刀線（CutContour）的 SVG，或排滿一張紙的列印檔（PNG 與 PDF）。還沒做貼紙時會先自動製作。", group="貼紙", params=[
    P("kind", "str", "png 透明去背圖；svg 向量檔含刀線；sheet 列印排版", "png", ["png", "svg", "sheet"]),
    P("paper", "str", "紙張（sheet 用）", "A4", list(sticker.PAPERS)),
    P("width_mm", "float", "每張貼紙的寬度，公釐（sheet 用）", 60.0),
    P("dpi", "int", "列印解析度（sheet 用）", 300),
    P("gap_mm", "float", "貼紙間距，公釐（sheet 用）", 4.0),
    P("cut_line", "bool", "是否印出洋紅色刀線（sheet 用）", True)])
def _sticker_export(pid, p, progress):
    doc = store.load(pid)
    kind = str(p.get("kind") or "png").lower()
    if kind not in ("png", "svg", "sheet"):
        raise OpError(f"不支援的貼紙匯出種類：{kind}（可用 png、svg、sheet）")
    progress(0.05, "準備貼紙")
    img, cut = _sticker(pid, doc)
    if kind == "png":
        path = export.out_path(doc, "_sticker.png")
        img.save(path)
        return {"files": [str(path)], "message": f"已匯出貼紙 PNG：{path.name}"}
    if kind == "svg":
        path = export.out_path(doc, "_sticker.svg")
        path.write_text(sticker.svg(img, cut), encoding="utf-8")
        return {"files": [str(path)], "message": f"已匯出貼紙 SVG（含 CutContour 刀線）：{path.name}"}
    paper = str(p.get("paper") or "A4")
    if paper not in sticker.PAPERS:
        raise OpError(f"沒有這個紙張：{paper}（可用 {'、'.join(sticker.PAPERS)}）")
    dpi = int(np.clip(int(p.get("dpi") or 300), 72, 600))
    progress(0.3, "排版")
    try:
        res = sticker.print_sheet(img, cut, paper, dpi, float(p.get("width_mm") or 60.0), float(p.get("gap_mm") or 4.0),
                                  cut_line=bool(p.get("cut_line", True)))
    except ValueError as e:
        raise OpError(str(e)) from e
    tag = re.sub(r"[^A-Za-z0-9]+", "", paper) or "sheet"
    png, pdf = export.out_path(doc, f"_sticker_{tag}.png"), export.out_path(doc, f"_sticker_{tag}.pdf")
    res["sheet"].save(png, dpi=(dpi, dpi))
    res["sheet"].save(pdf, "PDF", resolution=dpi)
    return {"files": [str(pdf), str(png)], "count": res["count"],
            "message": f"已排好 {paper} 列印檔：{res['cols']}×{res['rows']} 共 {res['count']} 張，{dpi} dpi（{pdf.name}、{png.name}）"}


# ---------- export ----------

FORMATS = {"png": "PNG（保留透明）", "jpg": "JPG", "webp": "WEBP", "zip": "分層 ZIP（每層一張 PNG 加說明檔）", "ora": "OpenRaster 分層檔",
           "psd": "PSD 分層檔", "svg": "SVG 向量檔", "mp4": "視差動態影片"}


def _bytes(path) -> str:
    n = path.stat().st_size
    return f"{n / 1048576:.1f} MB" if n >= 1048576 else f"{max(1, round(n / 1024))} KB"


@op("export", "匯出", "把作品存成檔案：平面圖（png／jpg／webp）、分層檔（zip／ora／psd）、向量檔（svg）、視差動態影片（mp4）。檔案存在 PeelStudio 的 exports 資料夾。", group="匯出", params=[
    P("format", "str", "檔案格式", "png", list(FORMATS)),
    P("long_side", "int", "平面圖的長邊像素上限。不給則為畫布原尺寸"),
    P("raster", "str", "svg 用：embed 點陣圖層原樣嵌入；trace 描成色塊向量（可無限放大，漸層會變成色階）", "embed", ["embed", "trace"]),
    P("colors", "int", "svg trace 用：色塊顏色數，4 到 32", 16),
    P("text", "str", "svg 用：real 文字層輸出成可編輯文字（開啟的電腦要有同一個字型）；outline 轉成外框", "real", ["real", "outline"]),
    P("seconds", "float", "mp4 用：影片長度（秒）", 6.0),
    P("amount", "float", "mp4 用：視差位移幅度，0.01 到 0.08", 0.03)])
def _export(pid, p, progress):
    doc = store.load(pid)
    fmt = str(p.get("format") or "png").lower().lstrip(".")
    if fmt not in FORMATS:
        raise OpError(f"不支援的匯出格式：{fmt}（可用 {'、'.join(FORMATS)}）")
    if not _visible(doc):
        raise OpError("畫布是空的，沒有可以匯出的內容")
    progress(0.05, f"匯出 {fmt.upper()}")
    note = ""
    if fmt in ("png", "jpg", "webp"):
        path = export.save_flat(doc, fmt, long_side=int(p["long_side"]) if p.get("long_side") else None)
    elif fmt == "zip":
        path = export.save_zip(doc)
    elif fmt == "ora":
        path = export.save_ora(doc)
    elif fmt == "psd":
        path, note = export.save_psd(doc), "；文字層在 PSD 裡是點陣圖層"
    elif fmt == "svg":
        raster = "trace" if p.get("raster") == "trace" else "embed"
        path = export.save_svg(doc, raster=raster, colors=int(np.clip(int(p.get("colors") or 16), 4, 32)),
                               text="outline" if p.get("text") == "outline" else "real", progress=progress)
    else:
        if len(_visible(doc)) < 2:
            note = "；目前只有一個圖層，影片只有輕微擺動與推近，先「拆圖層」再匯出才有前後景視差"
        path = export.save_parallax(doc, seconds=float(np.clip(float(p.get("seconds") or 6.0), 2.0, 20.0)),
                                    amount=float(np.clip(float(p.get("amount") or 0.03), 0.005, 0.1)), progress=progress)
    return {"files": [str(path)], "format": fmt,
            "message": f"已匯出 {FORMATS[fmt].split('（')[0]}：{path.name}（{_bytes(path)}）{note}"}
