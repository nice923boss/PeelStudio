"""Export: flat images, layered ZIP / OpenRaster / PSD, SVG and a parallax video.

Every function writes into store.export_dir() and returns the file path.
"""
from __future__ import annotations

import io
import json
import logging
import math
import re
import shutil
import struct
import subprocess
import time
import zipfile
from pathlib import Path
from xml.sax.saxutils import quoteattr

import cv2
import numpy as np
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from . import store, textops, vector

log = logging.getLogger("peel.export")
FFMPEG_FALLBACK = (Path.home() / "AppData/Local/Microsoft/WinGet/Packages/Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe"
                   / "ffmpeg-8.0.1-full_build/bin/ffmpeg.exe")
NOTE = "Made with PeelStudio. Contains AI-generated or AI-edited content."


def out_path(doc: dict, suffix: str) -> Path:
    name = re.sub(r'[\\/:*?"<>|\s]+', "_", doc["name"]).strip("_")[:40] or "peel"
    return store.export_dir() / f"{name}_{time.strftime('%Y%m%d_%H%M%S')}{suffix}"


def _visible(doc: dict) -> list[dict]:
    return [l for l in doc["layers"] if l.get("visible", True)]


def _cropped(doc: dict, layer: dict, even: bool = False) -> tuple[Image.Image, int, int]:
    """Layer as drawn on the canvas (transform applied, opacity not), trimmed to its content.
    even=True grows the rectangle by one transparent column or row when its pixel count is odd."""
    full = store.layer_canvas(doc, layer, with_opacity=False)
    x0, y0, x1, y1 = full.getbbox() or (0, 0, 1, 1)
    if even and (x1 - x0) * (y1 - y0) % 2:
        if x1 < full.width:
            x1 += 1
        elif x0 > 0:
            x0 -= 1
        elif y1 < full.height:
            y1 += 1
        elif y0 > 0:
            y0 -= 1
    return full.crop((x0, y0, x1, y1)), x0, y0


# ---------- flat image ----------

def save_flat(doc: dict, fmt: str = "png", long_side: int | None = None) -> Path:
    """fmt: png (keeps transparency) / jpg / webp."""
    img = store.flatten(doc)
    if long_side and long_side < max(img.size):
        k = long_side / max(img.size)
        img = img.resize((round(img.width * k), round(img.height * k)), Image.LANCZOS)
    path = out_path(doc, "." + fmt)
    if fmt == "png":
        meta = PngInfo()
        meta.add_text("Software", "PeelStudio")
        meta.add_text("Comment", NOTE)
        img.save(path, pnginfo=meta, compress_level=6)
    elif fmt == "jpg":
        Image.alpha_composite(Image.new("RGBA", img.size, "white"), img).convert("RGB").save(path, quality=93, subsampling=0)
    elif fmt == "webp":
        img.save(path, quality=92, method=4)
    else:
        raise ValueError(f"不支援的格式：{fmt}")
    return path


# ---------- layered ZIP ----------

def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", compress_level=6)
    return buf.getvalue()


def save_zip(doc: dict) -> Path:
    """One full-canvas PNG per layer (bottom = 01), the merged picture and a manifest with every layer's placement."""
    path = out_path(doc, "_layers.zip")
    manifest = {"name": doc["name"], "width": doc["width"], "height": doc["height"], "note": NOTE, "layers": []}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:
        for i, layer in enumerate(doc["layers"], 1):
            fname = f"{i:02d}_{re.sub(r'[^0-9A-Za-z一-鿿_-]+', '_', layer['name'])[:40]}.png"
            z.writestr(fname, _png(store.layer_canvas(doc, layer)))
            manifest["layers"].append({"file": fname, **{k: layer.get(k) for k in
                                       ("name", "kind", "x", "y", "w", "h", "rot", "opacity", "visible", "text")}})
        z.writestr("merged.png", _png(store.flatten(doc)))
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return path


# ---------- OpenRaster (Krita, GIMP, MyPaint) ----------

def save_ora(doc: dict) -> Path:
    path = out_path(doc, ".ora")
    rows = []
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "image/openraster", zipfile.ZIP_STORED)  # must be first and uncompressed
        for i, layer in enumerate(doc["layers"]):
            im, x, y = _cropped(doc, layer)
            z.writestr(f"data/{i:03d}.png", _png(im), zipfile.ZIP_STORED)
            rows.append(f'<layer name={quoteattr(layer["name"])} src="data/{i:03d}.png" x="{x}" y="{y}" '
                        f'opacity="{layer.get("opacity", 1):.3f}" visibility="{"visible" if layer.get("visible", True) else "hidden"}" '
                        'composite-op="svg:src-over"/>')
        merged = store.flatten(doc)
        thumb = merged.copy()
        thumb.thumbnail((256, 256))
        z.writestr("mergedimage.png", _png(merged), zipfile.ZIP_STORED)
        z.writestr("Thumbnails/thumbnail.png", _png(thumb), zipfile.ZIP_STORED)
        stack = "\n".join(reversed(rows))  # stack.xml lists the top layer first
        z.writestr("stack.xml", "<?xml version='1.0' encoding='UTF-8'?>\n"
                   f'<image version="0.0.3" w="{doc["width"]}" h="{doc["height"]}" xres="72" yres="72">\n<stack>\n{stack}\n</stack>\n</image>\n',
                   zipfile.ZIP_DEFLATED)
    return path


# ---------- PSD ----------

def _psd_layer(name: str, im: Image.Image, x: int, y: int, opacity: float, visible: bool) -> tuple[bytes, bytes]:
    """-> (layer record, channel image data). Channels are stored raw, one byte per pixel."""
    w, h = im.size
    r, g, b, a = (np.asarray(c).tobytes() for c in im.split())
    planes = ((0, r), (1, g), (2, b), (-1, a))  # ids say which is which; this order also suits readers that ignore them
    rec = struct.pack(">iiiiH", y, x, y + h, x + w, 4)
    rec += b"".join(struct.pack(">hI", cid, len(data) + 2) for cid, data in planes)
    rec += b"8BIMnorm" + struct.pack(">BBBB", max(0, min(255, round(opacity * 255))), 0, 0 if visible else 2, 0)
    legacy = name.encode("ascii", "replace")[:255]
    pascal = bytes([len(legacy)]) + legacy
    pascal += b"\0" * (-len(pascal) % 4)
    uni = name.encode("utf-16-be")
    luni = struct.pack(">I", len(uni) // 2) + uni
    luni += b"\0" * (-len(luni) % 4)
    extra = struct.pack(">I", 0) + struct.pack(">I", 0) + pascal + b"8BIMluni" + struct.pack(">I", len(luni)) + luni
    rec += struct.pack(">I", len(extra)) + extra
    return rec, b"".join(struct.pack(">H", 0) + data for _, data in planes)


def save_psd(doc: dict) -> Path:
    """Layered PSD (8-bit RGB, uncompressed). Text layers are written as pixels."""
    w, h = doc["width"], doc["height"]
    records, pixels = [], []
    for layer in doc["layers"]:
        im, x, y = _cropped(doc, layer, even=True)  # even sizes keep readers that ignore the channel lengths (PIL) aligned
        rec, data = _psd_layer(layer["name"], im, x, y, layer.get("opacity", 1.0), layer.get("visible", True))
        records.append(rec)
        pixels.append(data)
    info = struct.pack(">h", -len(records)) + b"".join(records) + b"".join(pixels)  # negative: alpha 1 = transparency
    info += b"\0" * (len(info) % 2)
    section = struct.pack(">I", len(info)) + info + struct.pack(">I", 0)
    merged = np.asarray(store.flatten(doc))
    path = out_path(doc, ".psd")
    with open(path, "wb") as f:
        f.write(b"8BPS" + struct.pack(">H6xHIIHH", 1, 4, h, w, 8, 3))
        f.write(struct.pack(">I", 0))  # colour mode data
        f.write(struct.pack(">I", 0))  # image resources
        f.write(struct.pack(">I", len(section)) + section)
        f.write(struct.pack(">H", 0))  # merged picture, raw, planar
        for c in range(4):
            f.write(np.ascontiguousarray(merged[..., c]).tobytes())
    return path


# ---------- SVG ----------

def save_svg(doc: dict, raster: str = "embed", colors: int = 16, text: str = "real", progress=None) -> Path:
    """raster: 'embed' keeps pixel layers as pictures, 'trace' turns them into colour shapes.
    text: 'real' writes text layers as editable <text> (the viewer needs the font), 'outline' as shapes / pixels."""
    groups, layers = [], doc["layers"]
    for i, layer in enumerate(layers):
        if progress:
            progress(i / max(1, len(layers)), f"轉換圖層：{layer['name']}")
        asset = store.get_asset(doc["id"], layer["asset"])
        if layer.get("kind") == "text" and layer.get("text") and text == "real":
            im, geo = textops.layout(layer["text"])
            body, base = vector.text_body(layer["text"], geo, textops.face_of(layer["text"]["font"]), layer["id"]), im
        elif raster == "trace":
            body, base = vector.traced_body(vector.trace(asset, colors=colors)), asset
        else:
            body, base = vector.image_body(asset), asset
        groups.append(vector.group(layer["name"], body, layer["id"], x=layer["x"], y=layer["y"], w=layer["w"], h=layer["h"],
                                   rot=layer.get("rot", 0), sx=layer["w"] / base.width, sy=layer["h"] / base.height,
                                   opacity=layer.get("opacity", 1.0), visible=layer.get("visible", True)))
    path = out_path(doc, ".svg")
    path.write_text(vector.document(doc["width"], doc["height"], groups, doc["name"]), encoding="utf-8")
    return path


# ---------- parallax video ----------

def ffmpeg_path() -> str:
    found = shutil.which("ffmpeg") or (str(FFMPEG_FALLBACK) if FFMPEG_FALLBACK.is_file() else None)
    if not found:
        raise RuntimeError("找不到 ffmpeg，無法輸出影片")
    return found


def save_parallax(doc: dict, seconds: float = 6.0, fps: int = 30, amount: float = 0.03, zoom: float = 0.04,
                  long_side: int = 1280, progress=None) -> Path:
    """Layers drift sideways by their stacking order (back against front) with a slow push-in; the clip loops."""
    layers = _visible(doc)
    if not layers:
        raise ValueError("沒有可見的圖層")
    k = min(1.0, long_side / max(doc["width"], doc["height"]))
    w, h = int(doc["width"] * k) // 2 * 2, int(doc["height"] * k) // 2 * 2
    planes = []
    for layer in layers:  # premultiplied float planes at output size
        im = np.asarray(store.layer_canvas(doc, layer).resize((w, h), Image.LANCZOS), np.float32) / 255.0
        planes.append(np.dstack([im[..., :3] * im[..., 3:4], im[..., 3]]))
    n = len(planes)
    depth = [0.0] if n == 1 else [-1 + 2 * i / (n - 1) for i in range(n)]
    path = out_path(doc, "_parallax.mp4")
    cmd = [ffmpeg_path(), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps),
           "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-movflags", "+faststart", str(path)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
    total = max(2, round(seconds * fps))
    try:
        for f in range(total):
            ph = 2 * math.pi * f / total
            sway, push = math.sin(ph), (1 - math.cos(ph)) / 2
            frame = np.ones((h, w, 3), np.float32)
            for plane, d in zip(planes, depth):
                s = 1 + 2.3 * amount + zoom * push * (1 + 0.6 * d)  # the base enlargement hides the back layer's edges
                dx = d * amount * w * sway
                m = np.float32([[s, 0, w / 2 * (1 - s) + dx], [0, s, h / 2 * (1 - s)]])
                moved = cv2.warpAffine(plane, m, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
                frame = moved[..., :3] + frame * (1 - moved[..., 3:4])
            proc.stdin.write((np.clip(frame, 0, 1) * 255 + 0.5).astype(np.uint8).tobytes())
            if progress and f % 5 == 0:
                progress(f / total, f"輸出影格 {f + 1}／{total}")
        proc.stdin.close()
        err = proc.stderr.read().decode("utf-8", "replace")
        if proc.wait() != 0:
            raise RuntimeError(f"ffmpeg 輸出失敗：{err[-400:]}")
    except OSError as e:  # the pipe closes when ffmpeg stops early
        raise RuntimeError(f"ffmpeg 中途結束（{e}）：{proc.stderr.read().decode('utf-8', 'replace')[-400:]}") from None
    finally:
        if proc.poll() is None:
            proc.kill()
    return path
