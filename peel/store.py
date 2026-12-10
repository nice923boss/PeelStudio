"""Layered document store.

projects/<pid>/doc.json holds the layer stack and the undo history; pixel data lives in immutable
assets/<aid>.png files, so a history entry is only a small JSON snapshot.
Layers are listed bottom to top. Every layer is drawn from an RGBA asset placed at (x, y) with size (w, h),
rotation `rot` (degrees, around its centre) and `opacity`. Text layers keep their `text` properties and get
their asset re-rendered whenever those change.

Classroom projects (ids starting with "s") belong to a student: the document lives in memory only, because it
holds what the student typed (text layers, history labels); its pictures sit in a working folder that is emptied
when classroom sharing is switched off.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import shutil
import threading
import time
import uuid

import numpy as np
from PIL import Image

from . import config, privacy
from .imgutil import bbox_of, rotate_rgba

log = logging.getLogger("peel.store")
HISTORY_LIMIT = 80
MAX_PRIVATE = 12  # projects one student may keep at a time
_lock = threading.RLock()
_mem: dict[str, dict] = {}  # classroom documents
_touched: dict[str, float] = {}
_owners: dict[str, str] = {}  # classroom project -> student id


def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:10]


def pdir(pid: str):
    if not pid.replace("_", "").isalnum():
        raise ValueError("專案代號不合法")
    return (config.CLASS_WORK / "projects" if private(pid) else config.PROJECTS) / pid


def private(pid: str) -> bool:
    return pid.startswith("s")


def owner_of(pid: str) -> str | None:
    return _owners.get(pid)


def exists(pid: str) -> bool:
    return pid in _mem if private(pid) else (pdir(pid) / "doc.json").is_file()


def export_dir():
    """Where exported files go: the configured folder, or a student's own temporary folder."""
    who = privacy.owner()
    d = config.CLASS_WORK / "exports" / who if who else config.exports_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def wipe_private() -> None:
    """Forget every classroom project and empty the working folder."""
    with _lock:
        _mem.clear()
        _touched.clear()
        _owners.clear()
    shutil.rmtree(config.CLASS_WORK, ignore_errors=True)
    if config.CLASS_WORK.exists() and any(config.CLASS_WORK.rglob("*.*")):
        log.warning("classroom working folder could not be emptied completely: %s", config.CLASS_WORK)


# ---------- assets ----------

def add_asset(pid: str, img: Image.Image) -> str:
    if private(pid) and pid not in _owners:  # the classroom was closed while this job was still running
        raise FileNotFoundError(pid)
    aid = new_id("a")
    d = pdir(pid) / "assets"
    d.mkdir(parents=True, exist_ok=True)
    img.save(d / f"{aid}.png", compress_level=3)
    return aid


def asset_path(pid: str, aid: str):
    if not aid.isalnum():
        raise ValueError("素材代號不合法")
    return pdir(pid) / "assets" / f"{aid}.png"


def get_asset(pid: str, aid: str) -> Image.Image:
    with Image.open(asset_path(pid, aid)) as im:
        return im.convert("RGBA")


# ---------- documents ----------

def load(pid: str) -> dict:
    with _lock:
        if private(pid):
            if pid not in _mem:
                raise FileNotFoundError(pid)
            return copy.deepcopy(_mem[pid])
        return json.loads((pdir(pid) / "doc.json").read_text(encoding="utf-8"))


def save(doc: dict) -> None:
    with _lock:
        if private(doc["id"]):
            if doc["id"] not in _owners:
                raise FileNotFoundError(doc["id"])
            _mem[doc["id"]], _touched[doc["id"]] = copy.deepcopy(doc), time.time()
            return
        path = pdir(doc["id"]) / "doc.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)


def make_layer(pid: str, img: Image.Image, name: str, kind: str = "image", x: int = 0, y: int = 0,
               crop: bool = True, **extra) -> dict:
    """Store an RGBA image as a layer. With crop=True the transparent margin is trimmed and (x, y) shifted."""
    img = img.convert("RGBA")
    if crop:
        box = bbox_of(np.asarray(img)[..., 3].astype(np.float32) / 255.0, 0.004)
        if box is None:
            box = (0, 0, 1, 1)
        img = img.crop(box)
        x, y = x + box[0], y + box[1]
    return {"id": new_id("l"), "name": name, "kind": kind, "asset": add_asset(pid, img), "x": int(x), "y": int(y),
            "w": img.width, "h": img.height, "rot": 0, "opacity": 1.0, "visible": True, "locked": False, **extra}


def create(name: str, img: Image.Image | None = None, size: tuple[int, int] | None = None,
           owner: str | None = None) -> dict:
    owner = owner or privacy.owner()
    with _lock:
        if owner and sum(1 for o in _owners.values() if o == owner) >= MAX_PRIVATE:
            raise privacy.Refused(f"課堂模式每人最多保留 {MAX_PRIVATE} 個專案，請先到「專案」刪除不用的再試")
        pid = new_id("s" if owner else "p")
        if owner:
            _owners[pid] = owner
    (pdir(pid) / "assets").mkdir(parents=True)
    layers = []
    if img is not None:
        size = img.size
        layers = [make_layer(pid, img, "原圖", crop=False)]
    doc = {"id": pid, "name": name, "width": size[0], "height": size[1], "created": time.time(), "layers": layers,
           "history": [{"label": "開啟影像" if img is not None else "新畫布", "time": time.time(),
                        "layers": copy.deepcopy(layers), "size": list(size)}],
           "cursor": 0, "brand": None}
    save(doc)
    return doc


def list_projects(owner: str | None = None) -> list[dict]:
    """The projects on disk; with owner, that student's classroom projects instead."""
    if owner:
        with _lock:
            docs = [_mem[pid] for pid, who in _owners.items() if who == owner and pid in _mem]
            out = [{"id": d["id"], "name": d["name"], "width": d["width"], "height": d["height"],
                    "created": d.get("created", 0), "modified": _touched.get(d["id"], 0), "layers": len(d["layers"])}
                   for d in docs]
        return sorted(out, key=lambda p: -p["modified"])
    out = []
    for d in config.PROJECTS.iterdir():
        f = d / "doc.json"
        if f.is_file():
            try:
                doc = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            out.append({"id": doc["id"], "name": doc["name"], "width": doc["width"], "height": doc["height"],
                        "created": doc.get("created", 0), "modified": f.stat().st_mtime, "layers": len(doc["layers"])})
    return sorted(out, key=lambda p: -p["modified"])


def delete(pid: str) -> None:
    with _lock:
        if private(pid):
            for table in (_mem, _touched, _owners):
                table.pop(pid, None)
            shutil.rmtree(pdir(pid), ignore_errors=True)
            return
        shutil.rmtree(pdir(pid))


def update(pid: str, label: str | None, fn, **doc_fields) -> dict:
    """Apply fn(layers) -> layers to the current document under the lock. label=None skips the history entry
    (used for live drags); otherwise a snapshot is appended and the redo tail dropped."""
    with _lock:
        doc = load(pid)
        layers = fn(copy.deepcopy(doc["layers"]))
        doc = {**doc, **doc_fields, "layers": layers}
        size = [doc["width"], doc["height"]]  # the canvas size is part of a snapshot: undo of an upscale restores it
        if label is not None:
            hist = doc["history"][: doc["cursor"] + 1] + [{"label": label, "time": time.time(),
                                                           "layers": copy.deepcopy(layers), "size": size}]
            drop = max(0, len(hist) - HISTORY_LIMIT)
            doc["history"], doc["cursor"] = hist[drop:], len(hist) - drop - 1
        else:
            doc["history"][doc["cursor"]] = {**doc["history"][doc["cursor"]], "layers": copy.deepcopy(layers), "size": size}
        save(doc)
        return doc


def jump(pid: str, cursor: int) -> dict:
    """Undo / redo / jump to any history entry."""
    with _lock:
        doc = load(pid)
        cursor = max(0, min(len(doc["history"]) - 1, cursor))
        entry = doc["history"][cursor]
        w, h = entry.get("size") or (doc["width"], doc["height"])
        doc = {**doc, "cursor": cursor, "layers": copy.deepcopy(entry["layers"]), "width": w, "height": h}
        save(doc)
        return doc


def public(doc: dict) -> dict:
    """What the browser needs (history without layer snapshots)."""
    return {**doc, "history": [{"label": h["label"], "time": h["time"]} for h in doc["history"]]}


def find(layers: list[dict], lid: str) -> dict | None:
    return next((l for l in layers if l["id"] == lid), None)


# ---------- rendering ----------

def layer_canvas(doc: dict, layer: dict, with_opacity: bool = True) -> Image.Image:
    """One layer drawn alone on a transparent canvas of the document size (transform applied)."""
    im = get_asset(doc["id"], layer["asset"])
    if im.size != (layer["w"], layer["h"]):
        im = im.resize((max(1, layer["w"]), max(1, layer["h"])), Image.LANCZOS)
    x, y = layer["x"], layer["y"]
    if layer.get("rot"):
        cx, cy = x + im.width / 2, y + im.height / 2
        im = rotate_rgba(im, layer["rot"])
        x, y = round(cx - im.width / 2), round(cy - im.height / 2)
    if with_opacity and layer.get("opacity", 1) < 1:
        a = im.getchannel("A").point(lambda v: round(v * layer["opacity"]))
        im.putalpha(a)
    canvas = Image.new("RGBA", (doc["width"], doc["height"]), (0, 0, 0, 0))
    x0, y0, x1, y1 = max(0, x), max(0, y), min(canvas.width, x + im.width), min(canvas.height, y + im.height)
    if x1 > x0 and y1 > y0:  # layers may hang over the canvas edge: composite only the visible part
        canvas.alpha_composite(im.crop((x0 - x, y0 - y, x1 - x, y1 - y)), (x0, y0))
    return canvas


def flatten(doc: dict, layers: list[dict] | None = None, background: tuple | None = None) -> Image.Image:
    """Composite visible layers bottom to top. background=(r, g, b) gives an opaque result."""
    out = Image.new("RGBA", (doc["width"], doc["height"]), (*background, 255) if background else (0, 0, 0, 0))
    for layer in doc["layers"] if layers is None else layers:
        if layer.get("visible", True):
            out = Image.alpha_composite(out, layer_canvas(doc, layer))
    return out


def upto(doc: dict, lid: str) -> list[dict]:
    """The layer and everything beneath it (context for an edit of that layer)."""
    ids = [l["id"] for l in doc["layers"]]
    return doc["layers"][: ids.index(lid) + 1] if lid in ids else doc["layers"]


def selection_path(pid: str):
    return pdir(pid) / "selection.png"


def get_selection(doc: dict) -> np.ndarray | None:
    p = selection_path(doc["id"])
    if not p.is_file():
        return None
    with Image.open(p) as im:
        m = im.convert("L")
        if m.size != (doc["width"], doc["height"]):
            return None
        arr = np.asarray(m, dtype=np.float32) / 255.0
    return arr if arr.max() > 0.02 else None


def set_selection(doc: dict, mask: np.ndarray | None) -> None:
    p = selection_path(doc["id"])
    if mask is None or mask.max() <= 0.02:
        p.unlink(missing_ok=True)
        return
    Image.fromarray((np.clip(mask, 0, 1) * 255).astype(np.uint8), "L").save(p, compress_level=1)
