"""Every editing operation in one registry.

The buttons, the chat agent and the open HTTP API all go through run(), and all three learn what exists
from catalogue(): one list, so a feature can never be reachable from one side only.

This file holds the registry and the helpers the operations share; the operations themselves live in
ops_cut (select, split into layers), ops_edit (edit, relight, upscale), ops_layer, ops_text and ops_make.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import logging
import re
import threading

import numpy as np
from PIL import Image

from . import comfy, decompose, edit, gpu, imgutil, llm, relight, select, store
from .imgutil import bbox_of, dilate, feather

log = logging.getLogger("peel.ops")
OPS: dict[str, dict] = {}
WHITE = (255, 255, 255)


class OpError(ValueError):
    """A problem the user can fix; the message is shown as it is."""


def P(name: str, kind: str, desc: str, default=None, choices=None, examples=None, chat: bool = True) -> dict:
    """One parameter of an operation. choices = the only accepted values, examples = suggestions (free text allowed)."""
    return {"name": name, "type": kind, "desc": desc, "default": default, "choices": list(choices) if choices else None,
            "examples": list(examples) if examples else None, "chat": chat}


TARGET = P("target", "str", "要處理的東西（文字描述，例如「花瓶」「the red car」）。有給就先自動選取它；不給則使用目前的選取範圍")
LAYER = P("layer", "str", "圖層：代號、名稱，或由上往下數的序號（1 = 最上層）。不給則自動判斷", chat=False)


def op(name: str, title: str, desc: str, params=(), group: str = "", chat: bool = True, target: bool = False,
       light: bool = False):
    """Register an operation. target: works on the selection, so `target` may name the thing to select first.
    light: quick and needs no GPU queue (the server runs it at once instead of as a job)."""
    def deco(fn):
        OPS[name] = {"name": name, "title": title, "desc": desc, "group": group, "chat": chat, "target": target,
                     "light": light, "params": list(params) + ([TARGET] if target else []), "fn": fn}
        return fn
    return deco


def catalogue() -> list[dict]:
    return [{k: v for k, v in spec.items() if k != "fn"} for spec in OPS.values()]


def _quiet(frac, message=None) -> None:
    pass


TRUE, FALSE = ("true", "1", "yes", "on", "是"), ("false", "0", "no", "off", "否", "")


def _cast(kind: str, v):
    if kind == "bool" and isinstance(v, str):
        s = v.strip().lower()
        if s not in TRUE + FALSE:
            raise ValueError(v)
        return s in TRUE
    if kind == "bool":
        return bool(v)
    if kind == "int":
        return int(round(float(v)))
    if kind == "float":
        return float(v)
    if kind in ("list", "dict") and isinstance(v, str) and v.strip()[:1] in ("[", "{"):
        v = json.loads(v)
    if kind == "dict" and not isinstance(v, dict):
        raise ValueError(v)
    if kind == "str" and isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(v)
    return v


def tidy(name: str, params: dict | None, lenient: bool = False) -> dict:
    """Parameters the way the operation expects them: None dropped, "true" / "3" turned into bool / number, a value
    matched to its choices whatever the case. A wrong value is an error. So is a name the operation does not have,
    unless lenient=True (the chat agent), which drops it."""
    spec = OPS.get(name)
    if not spec:
        raise OpError(f"沒有這個操作：{name}")
    known, out = {q["name"]: q for q in spec["params"]}, {}
    for k, v in (params or {}).items():
        q = known.get(k)
        if v is None or (q is None and lenient):
            continue
        if q is None:
            raise OpError(f"操作 {name} 沒有參數「{k}」（可用：{'、'.join(known) or '無'}）")
        try:
            v = _cast(q["type"], v)
        except (TypeError, ValueError):
            raise OpError(f"操作 {name} 的參數 {k} 格式不對（應為 {q['type']}）") from None
        if q["choices"] and isinstance(v, str):
            hit = next((c for c in q["choices"] if str(c).lower() == v.strip().lower()), None)
            if hit is None:
                raise OpError(f"操作 {name} 的參數 {k} 只能是：{'、'.join(map(str, q['choices']))}")
            v = hit
        out[k] = v
    return out


def run(pid: str, name: str, params: dict | None = None, progress=None) -> dict:
    p, progress = tidy(name, params), progress or _quiet
    spec = OPS[name]
    if spec["target"] and str(p.get("target") or "").strip():
        progress(0.02, f"定位：{p['target']}")
        OPS["select"]["fn"](pid, {"mode": "text", "description": p["target"]}, _quiet)
    return spec["fn"](pid, p, progress)


# ---------- shared helpers ----------

def _comfy(need: bool = True):
    c = comfy.Comfy()
    if c.online():
        return c
    if need:
        raise OpError("ComfyUI 還沒啟動：請按右上角的「啟動 ComfyUI」，燈號變綠後再試一次")
    return None


def _pixels(doc: dict, layer: dict) -> tuple[np.ndarray, np.ndarray]:
    """The layer alone on a document-size canvas -> (rgb uint8, alpha float 0..1)."""
    a = np.array(store.layer_canvas(doc, layer, with_opacity=False))
    return np.ascontiguousarray(a[..., :3]), a[..., 3].astype(np.float32) / 255


def _full(alpha: np.ndarray) -> bool:
    return float(alpha.min()) >= 250 / 255


def _hex(code) -> str | None:
    code = str(code or "").strip()
    return imgutil.rgb_to_hex(imgutil.hex_to_rgb(code)) if code else None


def _visible(doc: dict) -> list[dict]:
    return [l for l in doc["layers"] if l.get("visible", True)]


def _relayer(pid: str, layer: dict, img: Image.Image, full: bool | None = None) -> dict:
    """New pixels (canvas space) for an existing layer: same id, name, opacity and flags."""
    img = img.convert("RGBA")
    if full is None:
        full = img.getextrema()[3][0] >= 250
    new = store.make_layer(pid, img, layer["name"], "image", crop=not full)
    return {**new, **{k: layer[k] for k in ("id", "name", "opacity", "visible", "locked", "name_en") if k in layer}}


def _swap(pid: str, label: str, new: dict) -> dict:
    return store.update(pid, label, lambda layers: [new if l["id"] == new["id"] else l for l in layers])


def _replace(layers: list[dict], ids: set, new: list[dict]) -> list[dict]:
    """The layers in `ids` leave; `new` takes the place of the first of them."""
    at = next((i for i, l in enumerate(layers) if l["id"] in ids), len(layers))
    return [l for l in layers[:at] if l["id"] not in ids] + list(new) + [l for l in layers[at:] if l["id"] not in ids]


_views: dict[str, np.ndarray] = {}
_views_lock = threading.Lock()


def state_key(doc: dict, text: bool = True) -> str:
    body = [doc["id"], doc["width"], doc["height"], text] + [
        [l["asset"], l["x"], l["y"], l["w"], l["h"], l.get("rot", 0), l.get("opacity", 1), l.get("visible", True)]
        for l in doc["layers"] if text or l["kind"] != "text"]
    return hashlib.sha1(json.dumps(body).encode()).hexdigest()[:14]


def view(doc: dict, text: bool = True) -> tuple[np.ndarray, str]:
    """What the user sees, on white -> (rgb, key). text=False leaves text layers out (for OCR of baked text).
    The array is cached: copy it before changing it."""
    key = state_key(doc, text)
    with _views_lock:
        hit = _views.get(key)
    if hit is None:
        layers = [l for l in doc["layers"] if text or l["kind"] != "text"]
        hit = np.array(store.flatten(doc, layers, background=WHITE).convert("RGB"))
        with _views_lock:
            _views[key] = hit
            for old in list(_views)[:-6]:
                _views.pop(old, None)
    return hit, key


def _cache(pid: str, name: str):
    folder = store.pdir(pid) / "cache"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / name


def _depth(pid: str, rgb: np.ndarray, key: str, progress=None, compute: bool = True) -> np.ndarray | None:
    path = _cache(pid, f"depth_{key}.png")
    if not path.exists():
        if not compute:
            return None
        d = decompose.depth_of(_comfy(), rgb, progress)
        Image.fromarray((np.clip(d, 0, 1) * 255).astype(np.uint8)).save(path)
    return np.array(Image.open(path).convert("L")).astype(np.float32) / 255


def _variant(pid: str, rgb: np.ndarray, key: str, mood: str, progress=None, compute: bool = True) -> np.ndarray | None:
    path = _cache(pid, f"relight_{key}_{hashlib.sha1(mood.encode()).hexdigest()[:8]}.png")
    if not path.exists():
        if not compute:
            return None
        said = mood if mood in relight.MOODS else _english(mood, "scene")  # the cache stays keyed by the user's wording
        Image.fromarray(relight.ai_variant(_comfy(), rgb, relight.mood_prompt(said), progress)).save(path)
    return np.array(Image.open(path).convert("RGB"))


def _selection(doc: dict, need: bool = False) -> np.ndarray | None:
    sel = store.get_selection(doc)
    if sel is None and need:
        raise OpError("請先選取範圍：用選取工具點一下物件，或在聊天裡說要改哪個東西")
    return sel


KINDS = {"instruction": "an image editing instruction", "material": "a material, as a short noun phrase",
         "scene": "a scene description", "object": "the name of an everyday object in its most common meaning, as a short noun phrase"}


def _english(text, kind: str = "instruction") -> str:
    text = str(text or "").strip()
    if not text or text.isascii():
        return text
    return llm.ask(f"Translate into English as {KINDS[kind]} for an image model. Keep quoted text, names and colour "
                   f"codes exactly as written. Answer with the translation only.\n\n{text}", max_tokens=200).strip().strip('"')


def _obj_name(rgb: np.ndarray, mask: np.ndarray, said=None) -> str:
    """English name of the thing under the mask, for edit prompts: the user's own wording when it is English,
    else what the vision model sees there (`said` goes along as a hint; translated without the picture,
    罐子 came back as "vase")."""
    said = str(said or "").strip()
    if said and said.isascii():
        return said
    box = bbox_of(mask, 0.5)
    if not box:
        return "main object"
    h, w = mask.shape
    x0, y0, x1, y1 = imgutil.pad_box(box, int(0.15 * max(box[2] - box[0], box[3] - box[1])) + 8, w, h)
    m = mask[y0:y1, x0:x1, None]
    crop = (rgb[y0:y1, x0:x1] * (0.35 + 0.65 * m) + 128 * 0.65 * (1 - m)).astype(np.uint8)  # the rest dimmed to grey
    try:
        hint = f'The user calls it "{said}". ' if said else ""
        name = llm.describe(Image.fromarray(crop), f"Name the main object in this picture in 2 to 4 English words. {hint}"
                            "Answer with the English name only.", max_tokens=20)
    except llm.LLMError as e:
        log.warning("object naming failed: %s", e)
        return "main object"
    name = re.sub(r"^(the|a|an)\s+", "", re.sub(r"[^A-Za-z0-9 \-]", "", name).strip(), flags=re.I)
    return name[:40] or "main object"


def _the(name: str) -> str:
    return name if name.lower().startswith("the ") else f"the {name}"


def _find_layer(doc: dict, ref) -> dict:
    """By id, by position from the top (1 = top), or by (fuzzy) name."""
    if ref is None or str(ref).strip() == "":
        raise OpError("沒有指定圖層")
    hit = store.find(doc["layers"], str(ref))
    if hit:
        return hit
    if isinstance(ref, int) or str(ref).strip().isdigit():
        i = int(ref)
        if not 1 <= i <= len(doc["layers"]):
            raise OpError(f"沒有第 {i} 個圖層")
        return doc["layers"][-i]
    cands = [(l["name"], l) for l in doc["layers"]] + [(l["name_en"], l) for l in doc["layers"] if l.get("name_en")]
    layer = _best(cands, ref, 0.55)[0]
    if not layer:
        raise OpError(f"找不到叫「{ref}」的圖層")
    return layer


def _target(doc: dict, mask: np.ndarray | None = None, skip_text: bool = False) -> dict:
    """The layer an operation means: the topmost visible one under the mask, else the bottom one."""
    vis = [l for l in _visible(doc) if not (skip_text and l["kind"] == "text")]
    if not vis:
        raise OpError("沒有可見的圖層")
    core = mask > 0.5 if mask is not None else None
    n = int(core.sum()) if core is not None else 0
    if n:
        for l in reversed(vis):
            a = np.array(store.layer_canvas(doc, l, with_opacity=False))[..., 3]
            if (a[core] > 128).sum() > 0.5 * n:
                return l
    return vis[0]


def _pick(doc: dict, p: dict, mask: np.ndarray | None = None, skip_text: bool = False) -> dict:
    return _find_layer(doc, p["layer"]) if p.get("layer") else _target(doc, mask, skip_text)


def _box_mask(rgb: np.ndarray, key: str, box) -> np.ndarray:
    box = tuple(int(v) for v in box)
    if select.sam_available():
        return gpu.run(select.sam_box, rgb, key, box)
    return select.from_region(rgb, select.box_region(rgb.shape[:2], box))


def _erase(pid: str, doc: dict, layer: dict, mask: np.ndarray, engine: str = "auto", name_en: str | None = None,
           name: str = "物件", notes: list | None = None) -> dict | None:
    """Take `mask` out of the layer: an object layer gets a hole, an opaque layer gets the background filled in.
    -> the new layer, or None when nothing of it is left."""
    notes = notes if notes is not None else []
    rgb, alpha = _pixels(doc, layer)
    if engine == "none" or not _full(alpha):
        left = alpha * (1 - feather(dilate((mask > 0.3).astype(np.float32), 2), 2))
        if (left > 0.5).sum() < 16:
            return None
        return _relayer(pid, layer, imgutil.rgba(rgb, left), full=False)
    c = _comfy(need=False)
    if engine == "auto":  # big holes need invention, small ones are cleaner and faster with LaMa
        engine = "klein" if c and float((mask > 0.5).mean()) > 0.08 else "lama"
    if engine == "klein" and not c:
        engine = "lama"
        notes.append("ComfyUI 未連線，補背景改用 LaMa")
    if engine == "klein" and not name_en:
        name_en = _obj_name(rgb, mask)
    out = decompose._fill(c, rgb, mask, engine, name_en or "object", name, notes)[0]
    return _relayer(pid, layer, imgutil.rgba(out, alpha), full=True)


def _klein(doc: dict, layer: dict, prompt: str, mask, protect: str, progress, refs=None, seed=None, reach=None):
    """Instruction edit of one layer, not committed -> (canvas-size RGBA, changed share, change mask).
    An object layer is edited in front of what lies below it and keeps its own outline."""
    rgb, alpha = _pixels(doc, layer)
    full = _full(alpha)
    ctx = rgb if full else np.array(store.flatten(doc, store.upto(doc, layer["id"]), background=WHITE).convert("RGB"))
    if protect == "mask" and mask is None:
        protect = "auto"
    res = edit.klein_instruct(_comfy(), ctx, prompt, mask=mask, protect=protect, progress=progress, refs=refs,
                              seed=seed, reach=reach)
    m = res["mask"] if full else res["mask"] * (alpha > 0.02)
    return imgutil.rgba(imgutil.blend(rgb, res["rgb"], m), alpha), float((m > 0.05).mean()), m


def _norm(s) -> str:
    return re.sub(r"[\s\W_]+", "", str(s)).lower()


def _best(cands: list[tuple], wanted, floor: float) -> tuple:
    """cands = [(text, object)] -> (object, matched only a part of it): exact, then contained, then closest."""
    w = _norm(wanted)
    if not w or not cands:
        return None, False
    for text, obj in cands:
        if _norm(text) == w:
            return obj, False
    for text, obj in cands:
        if w in _norm(text):
            return obj, True
    score, obj = max(((difflib.SequenceMatcher(None, _norm(t), w).ratio(), o) for t, o in cands), key=lambda s: s[0])
    return (obj, False) if score >= floor else (None, False)


def _pct(share: float) -> str:
    return f"{share * 100:.1f}%"


def _scaled_text(t: dict, k: float) -> dict:
    props = {**t, "size": t["size"] * k, "stroke_width": t.get("stroke_width", 0) * k}
    return {**props, "box": [round(v * k) for v in t["box"]]} if t.get("box") else props


from . import ops_cut, ops_edit, ops_layer, ops_make, ops_text  # noqa: E402,F401  (they register into OPS)
