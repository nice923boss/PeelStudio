"""What the HTTP layer needs besides the operations: status lights, LLM settings checks, uploads, export links."""
from __future__ import annotations

import io
import logging
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

import numpy as np
import requests
from PIL import Image, ImageOps, UnidentifiedImageError

from . import comfy, config, imgutil, llm, ops, privacy, store, textops

log = logging.getLogger("peel.service")
MAX_SIDE = 4096  # an opened picture is scaled down to this long side
MAX_UPLOAD = 80 * 1024 * 1024
TTL = 8.0  # seconds a status check is reused

_lights = {"comfy": False, "llm": False, "time": 0.0}
_check = threading.Lock()
_starter: subprocess.Popen | None = None


# ---------- status ----------

def lights(fresh: bool = False) -> dict:
    """Whether ComfyUI and the LLM answer. Checked at most every TTL seconds, both at once."""
    with _check:
        if fresh or time.time() - _lights["time"] > TTL:
            with ThreadPoolExecutor(2) as pool:
                a, b = pool.submit(comfy.Comfy().online), pool.submit(llm.online)
                _lights.update(comfy=bool(a.result()), llm=bool(b.result()), time=time.time())
    starting = bool(_starter and _starter.poll() is None) and not _lights["comfy"]
    return {"comfy": _lights["comfy"], "llm": _lights["llm"], "comfy_starting": starting}


def light_list(student: bool = False) -> list[dict]:
    """The status lights as the page draws them. A student gets what each service is for, not what it is."""
    now = lights()
    if student:
        return [{"key": "draw", "label": "繪圖引擎", "on": now["comfy"],
                 "hint": "生成、修改、補背景、放大都靠它。" + ("" if now["comfy"] else "目前沒有回應，請告訴老師。")},
                {"key": "talk", "label": "語言助理", "on": now["llm"],
                 "hint": "AI 助理、用文字描述選取、翻譯都靠它。" + ("" if now["llm"] else "目前沒有回應，請告訴老師。")}]
    return [{"key": "comfy", "label": "ComfyUI", "on": now["comfy"], "starting": now["comfy_starting"],
             "hint": f"ComfyUI（{config.COMFY_URL}）：生成、修改、補背景、放大"},
            {"key": "llm", "label": "LLM", "on": now["llm"],
             "hint": f"LLM（{config.LLM_MODEL}）：AI 助理、文字描述選取、翻譯"}]


def start_comfy() -> dict:
    """Run the user's own ComfyUI start script (it returns when ComfyUI is online)."""
    global _starter
    if comfy.Comfy().online():
        return {"online": True, "message": "ComfyUI 已經在線上"}
    if _starter and _starter.poll() is None:
        return {"online": False, "message": "ComfyUI 啟動中，通常需要 1 到 5 分鐘"}
    if not config.COMFY_START_SCRIPT:
        raise ValueError("尚未設定 ComfyUI 啟動腳本：請自行啟動 ComfyUI，或在 config.json 的 comfy_start_script 填入啟動腳本")
    script = Path(config.COMFY_START_SCRIPT)
    if not script.is_file():
        raise ValueError(f"找不到 ComfyUI 啟動腳本：{script}（可在 config.json 的 comfy_start_script 修改）")
    python = shutil.which("python") or sys.executable
    _starter = subprocess.Popen([python, str(script)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    log.info("started ComfyUI through %s", script)
    return {"online": False, "message": "已開始啟動 ComfyUI，通常需要 1 到 5 分鐘"}


# ---------- LLM settings ----------

def _creds(body: dict) -> tuple[str, str, str]:
    """Base URL, key and model for a check: the form's values, the stored ones where the form is blank.
    The stored key is never sent to another address than the one it was saved for."""
    base = str(body.get("base_url") or config.LLM_BASE).strip().rstrip("/")
    key = str(body.get("api_key") or "").strip()
    model = str(body.get("model") or config.LLM_MODEL).strip()
    if not base.startswith(("http://", "https://")):
        raise ValueError("Base URL 必須以 http:// 或 https:// 開頭")
    if not key:
        if base != config.LLM_BASE:
            raise ValueError("更換 Base URL 時請重新輸入 API Key")
        key = config.LLM_KEY
    return base, key, model


def save_llm(body: dict) -> dict:
    base, _, model = _creds(body)
    out = config.set_llm(base, str(body.get("api_key") or ""), model)
    lights(fresh=True)
    return out


def _get_models(base: str, key: str) -> list[str]:
    try:
        r = requests.get(f"{base}/models", headers={"Authorization": f"Bearer {key}"}, timeout=8)
    except requests.RequestException as e:
        raise llm.LLMError(f"連不到 {base}：{type(e).__name__}") from e
    if r.status_code in (401, 403):
        raise llm.LLMError(f"API Key 被拒絕（HTTP {r.status_code}）")
    if r.status_code != 200:
        raise llm.LLMError(f"{base}/models 回應 HTTP {r.status_code}")
    try:
        return sorted(str(m["id"]) for m in r.json().get("data", []) if isinstance(m, dict) and m.get("id"))
    except ValueError as e:
        raise llm.LLMError("模型清單不是 JSON：這個位址可能不是 OpenAI 相容的 /v1 端點") from e


def list_models(body: dict) -> dict:
    base, key, _ = _creds(body)
    return {"models": _get_models(base, key)}


def _say(base: str, key: str, model: str, content) -> str:
    try:
        r = requests.post(f"{base}/chat/completions", timeout=90, headers={"Authorization": f"Bearer {key}"},
                          json={"model": model, "messages": [{"role": "user", "content": content}], "max_tokens": 20,
                                "temperature": 0, "chat_template_kwargs": {"enable_thinking": False}})
    except requests.RequestException as e:
        raise llm.LLMError(f"連不到 {base}：{type(e).__name__}") from e
    if r.status_code != 200:
        raise llm.LLMError(f"模型 {model} 回應 HTTP {r.status_code}：{r.text[:200]}")
    return str(r.json()["choices"][0]["message"].get("content") or "")


def test_llm(body: dict) -> dict:
    """Three checks with the form's values: the model list, a text answer, and whether the model sees pictures
    (most of PeelStudio's LLM steps send the canvas along)."""
    base, key, model = _creds(body)
    started = time.time()
    models = _get_models(base, key)
    _say(base, key, model, "Reply with the single word: ok")
    red = Image.new("RGB", (96, 96), (220, 20, 20))
    try:
        seen = _say(base, key, model, [llm._img_part(red, 96), {"type": "text", "text": "What colour is this picture? One word."}])
        vision = "red" in seen.lower() or "紅" in seen
    except llm.LLMError as e:
        log.warning("vision check failed: %s", e)
        vision = False
    listed = model in models
    notes = [f"連線成功（{time.time() - started:.1f} 秒）"]
    notes += [] if listed or not models else [f"模型清單裡沒有「{model}」，但它有回應"]
    notes += ["可以看懂圖片"] if vision else ["這個模型看不懂圖片：用文字描述選取、拆圖層、AI 助理看畫面等功能會失準，請改用支援影像輸入的模型"]
    return {"ok": True, "vision": vision, "listed": listed, "models": models, "message": "；".join(notes)}


# ---------- pictures in, results out ----------

def decode_upload(data: bytes, limit: int = MAX_UPLOAD) -> tuple[Image.Image, str]:
    """Bytes of an uploaded file -> (picture, note). Follows the EXIF rotation; very large pictures are scaled down."""
    if not data:
        raise ValueError("沒有收到檔案內容")
    if len(data) > limit:
        raise ValueError(f"檔案超過 {limit // (1024 * 1024)} MB")
    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)
        img = img.convert("RGBA" if img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info else "RGB")
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as e:
        raise ValueError("無法讀取這個檔案：請用 PNG、JPG 或 WEBP 圖片") from e
    note = ""
    if max(img.size) > MAX_SIDE:
        k = MAX_SIDE / max(img.size)
        was = img.size
        img = img.resize((round(img.width * k), round(img.height * k)), Image.LANCZOS)
        note = f"原圖 {was[0]}×{was[1]} 已縮小為 {img.width}×{img.height}（長邊上限 {MAX_SIDE}）"
    return img, note


def plain(v):
    """A result as plain JSON types (numpy numbers and paths turn up in operation results)."""
    if isinstance(v, dict):
        return {str(k): plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [plain(x) for x in v]
    if isinstance(v, np.generic):
        return v.item()
    if isinstance(v, np.ndarray):
        return v.tolist()
    return str(v) if isinstance(v, Path) else v


def export_url(path) -> str | None:
    """The download link of a file in the sender's export folder (a student's is a temporary one of their own)."""
    p = Path(str(path))
    try:
        inside = p.resolve().parent == store.export_dir().resolve()
    except OSError:
        return None
    return f"/api/exports/{quote(p.name)}" if inside else None


def with_urls(result):
    """Add `urls`, the download links of the files a result names (same order as `files`)."""
    result = plain(result)
    if isinstance(result, dict) and result.get("files"):
        return {**result, "urls": [export_url(f) for f in result["files"]]}
    return result


def export_file(name: str) -> Path:
    folder = store.export_dir().resolve()
    path = (folder / name).resolve()
    if path.parent != folder or not path.is_file():
        raise FileNotFoundError(name)
    return path


def exports() -> list[dict]:
    """The newest files of the sender's export folder. Only this computer is told where they are on disk."""
    mine = privacy.owner() is None
    files = sorted((f for f in store.export_dir().iterdir() if f.is_file()), key=lambda f: -f.stat().st_mtime)
    return [{"name": f.name, **({"path": str(f)} if mine else {}), "size": f.stat().st_size,
             "modified": f.stat().st_mtime, "url": export_url(f)} for f in files[:300]]


def inside_project(path: str) -> Path:
    """A path the reveal button may open: inside the PeelStudio folder, the export folder or the classroom gallery."""
    p = Path(path).resolve()
    roots = [config.ROOT.resolve(), config.exports_dir().resolve(), config.gallery_dir().resolve()]
    if not any(r in (p, *p.parents) for r in roots) or not p.exists():
        raise ValueError("只能顯示 PeelStudio、匯出資料夾與課堂作品資料夾裡的檔案")
    return p


# ---------- views of a document ----------

def selection_info(doc: dict) -> dict:
    p = store.selection_path(doc["id"])
    if not p.is_file():
        return {"active": False, "v": 0}
    with Image.open(p) as im:
        return {"active": im.size == (doc["width"], doc["height"]), "v": p.stat().st_mtime_ns}


def public(pid: str) -> dict:
    doc = store.load(pid)
    made = store.pdir(pid) / "cache" / "sticker.png"
    return {**store.public(doc), "selection": selection_info(doc),
            "sticker": made.stat().st_mtime_ns if made.is_file() else 0}


def render(pid: str, long_side: int = 0, bg: str = "white", layer: str | None = None, fmt: str = "png") -> tuple[bytes, str]:
    """The canvas (or one layer) as picture bytes. bg: white, none (transparent) or a #RRGGBB colour."""
    doc = store.load(pid)
    layers = None
    if layer:
        layers = [{**ops._find_layer(doc, layer), "visible": True}]
    back = None if bg == "none" else (255, 255, 255) if bg in ("", "white") else imgutil.hex_to_rgb(bg)
    img = store.flatten(doc, layers, background=back)
    if long_side and max(img.size) > long_side:
        k = long_side / max(img.size)
        img = img.resize((max(1, round(img.width * k)), max(1, round(img.height * k))), Image.LANCZOS)
    buf = io.BytesIO()
    if fmt in ("jpg", "jpeg"):
        flat = Image.new("RGB", img.size, back or (255, 255, 255))
        flat.paste(img, mask=img.getchannel("A"))
        flat.save(buf, "JPEG", quality=90)
        return buf.getvalue(), "image/jpeg"
    img.save(buf, "PNG", compress_level=3)
    return buf.getvalue(), "image/png"


def thumb(pid: str) -> Path:
    """A small preview of the project, redrawn only when the document changed."""
    doc = store.load(pid)
    path = ops._cache(pid, f"thumb_{ops.state_key(doc)[:16]}.jpg")
    if not path.is_file():
        for old in path.parent.glob("thumb_*.jpg"):
            old.unlink(missing_ok=True)
        data, _ = render(pid, 360, "white", None, "jpg")
        path.write_bytes(data)
    return path


def font_list(force: bool = False) -> list[dict]:
    return [{k: f.get(k) for k in ("key", "label", "family", "cjk", "source")} for f in textops.fonts(force)
            if not f.get("symbol")]


@lru_cache(maxsize=512)
def font_sample(key: str, text: str) -> bytes:
    """A line of text set in one face, for the font pickers."""
    textops.face_of(key)
    img = textops.render(textops.new_text(text[:24] or "Aa 字型", key, 40, "#E8E8EE"))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()
