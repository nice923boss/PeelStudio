"""ComfyUI client: upload inputs, queue an API-format graph, follow progress, fetch outputs."""
from __future__ import annotations

import io
import json
import logging
import time
import uuid
from pathlib import Path
from typing import Callable

import requests
import websocket
from PIL import Image

from . import config, gpu, privacy

log = logging.getLogger("peel.comfy")
_private: set[str] = set()  # prompt ids of students' jobs whose traces are still inside ComfyUI
_uploads: set[str] = set()  # input files uploaded for a student's job
Progress = Callable[[float | None, str], None]

NODE_LABELS = {
    "UNETLoader": "載入模型", "CLIPLoader": "載入文字編碼器", "VAELoader": "載入 VAE",
    "CLIPTextEncode": "編碼提示詞", "KSampler": "取樣", "VAEDecode": "解碼影像", "VAEDecodeTiled": "分塊解碼",
    "VAEEncode": "編碼影像", "VAEEncodeTiled": "分塊編碼", "ImageUpscaleWithModel": "模型放大",
    "DepthAnythingV2Preprocessor": "計算深度圖", "ReferenceMultiLatent": "編碼參考圖",
    "ImageRemoveBackground+": "去背", "ModelPatchLoader": "載入 ControlNet",
}


class ComfyError(RuntimeError):
    pass


class Comfy:
    def __init__(self, base_url: str = config.COMFY_URL):
        self.base = base_url.rstrip("/")
        self.client_id = "peelstudio-" + uuid.uuid4().hex[:12]

    def online(self) -> bool:
        try:
            return requests.get(f"{self.base}/system_stats", timeout=3).ok
        except requests.RequestException:
            return False

    def upload(self, image: Image.Image, tag: str = "img") -> str:
        """Upload a PIL image into ComfyUI's input/peelstudio folder; returns the LoadImage value."""
        buf = io.BytesIO()
        image.save(buf, "PNG", compress_level=1)
        name = f"{tag}_{uuid.uuid4().hex[:10]}.png"
        r = requests.post(f"{self.base}/upload/image", files={"image": (name, buf.getvalue(), "image/png")},
                          data={"subfolder": "peelstudio", "overwrite": "true", "type": "input"}, timeout=120)
        r.raise_for_status()
        j = r.json()
        if privacy.owner():
            _uploads.add(j["name"])
        return f"{j['subfolder']}/{j['name']}" if j.get("subfolder") else j["name"]

    def submit(self, graph: dict) -> str:
        r = requests.post(f"{self.base}/prompt", json={"prompt": graph, "client_id": self.client_id}, timeout=60)
        if r.status_code != 200:
            raise ComfyError(f"ComfyUI 拒絕工作流（HTTP {r.status_code}）：{r.text[:1500]}")
        return r.json()["prompt_id"]

    def _history(self, pid: str) -> dict | None:
        r = requests.get(f"{self.base}/history/{pid}", timeout=30)
        r.raise_for_status()
        return r.json().get(pid)

    def _fetch(self, ref: dict) -> Image.Image:
        r = requests.get(f"{self.base}/view", params={"filename": ref["filename"], "subfolder": ref.get("subfolder", ""),
                                                      "type": ref.get("type", "output")}, timeout=120)
        r.raise_for_status()
        im = Image.open(io.BytesIO(r.content))
        im.load()
        return im

    def stop(self, pid: str) -> None:
        """Take one job out of ComfyUI: off the waiting list, and interrupted if it is the one running."""
        try:
            requests.post(f"{self.base}/queue", json={"delete": [pid]}, timeout=10)
            requests.post(f"{self.base}/interrupt", json={"prompt_id": pid}, timeout=10)
        except requests.RequestException as e:
            log.warning("could not stop a job inside ComfyUI: %s", e)

    def run(self, graph: dict, on_progress: Progress | None = None, timeout: float = 3600) -> dict[str, list[Image.Image]]:
        """Queue the graph and block until it finishes. Returns {output node id: [images]}.
        A job that is cancelled or fails on the way is stopped inside ComfyUI too; a student's job leaves no
        history entry and no temporary file behind."""
        sent: list[str] = []
        gpu.release()
        try:
            out = self._run(graph, on_progress, timeout, sent)
            sent.clear()
            return out
        finally:
            for pid in sent:  # left before the result came back
                self.stop(pid)
            if privacy.owner():
                sweep()

    def _run(self, graph: dict, on_progress: Progress | None, timeout: float, sent: list[str]) -> dict[str, list[Image.Image]]:
        ws = None
        try:
            ws = websocket.create_connection(self.base.replace("http", "ws", 1) + f"/ws?clientId={self.client_id}", timeout=5)
            ws.settimeout(1.0)
        except (OSError, websocket.WebSocketException) as e:
            log.warning("ComfyUI websocket 連線失敗，改用輪詢（沒有逐步進度）：%s", e)
        pid = self.submit(graph)
        sent.append(pid)
        if privacy.owner():
            _private.add(pid)
        t0 = time.time()
        try:
            while True:
                if time.time() - t0 > timeout:
                    raise ComfyError(f"ComfyUI 執行逾時（{timeout:.0f} 秒）")
                if ws is not None:
                    try:
                        raw = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        raw = None
                    except (OSError, websocket.WebSocketException) as e:
                        log.warning("websocket 中斷，改用輪詢：%s", e)
                        ws, raw = None, None
                    if isinstance(raw, str) and on_progress:
                        self._emit(json.loads(raw), pid, graph, on_progress)
                    if raw is not None:
                        continue
                else:
                    time.sleep(1.0)
                entry = self._history(pid)
                if entry is not None:
                    break
        finally:
            if ws is not None:
                ws.close()
        status = entry.get("status", {})
        if status.get("status_str") != "success":
            errs = [m[1] for m in status.get("messages", []) if m and m[0] == "execution_error"]
            detail = "；".join(f"{e.get('node_type')}: {e.get('exception_message', '').strip()}" for e in errs) or json.dumps(status)[:800]
            raise ComfyError(f"ComfyUI 執行失敗：{detail}")
        return {nid: [self._fetch(ref) for ref in out.get("images", [])] for nid, out in entry.get("outputs", {}).items()}

    @staticmethod
    def _emit(msg: dict, pid: str, graph: dict, on_progress: Progress) -> None:
        data = msg.get("data") or {}
        if data.get("prompt_id") not in (None, pid):
            return
        if msg.get("type") == "progress" and data.get("max"):
            on_progress(data["value"] / data["max"], f"取樣 {data['value']}/{data['max']}")
        elif msg.get("type") == "executing" and data.get("node"):
            cls = graph.get(str(data["node"]), {}).get("class_type", "")
            on_progress(None, NODE_LABELS.get(cls, cls))

    def free(self) -> None:
        """Ask ComfyUI to unload models (frees VRAM for in-process models)."""
        requests.post(f"{self.base}/free", json={"unload_models": True, "free_memory": True}, timeout=30)


def sweep() -> None:
    """Remove what students' jobs left in ComfyUI: the history entry (it holds the whole graph, prompt included)
    and the temporary output files (the graph is embedded in each PNG). A job ComfyUI has not finished yet has no
    entry: it stays on the list for the next sweep."""
    c = Comfy()
    for pid in list(_private):
        try:
            entry = c._history(pid)
            if entry is None:
                continue
            for out in entry.get("outputs", {}).values():
                for ref in out.get("images", []):
                    if ref.get("type") == "temp":
                        name, sub = Path(ref["filename"]).name, Path(ref.get("subfolder") or "").name
                        (config.COMFY_INPUT_DIR.parent / "temp" / sub / name).unlink(missing_ok=True)
            requests.post(f"{c.base}/history", json={"delete": [pid]}, timeout=30).raise_for_status()
            _private.discard(pid)
        except (requests.RequestException, OSError) as e:
            log.warning("could not remove a student's job from ComfyUI: %s", e)


def forget_uploads() -> None:
    """Delete the input pictures uploaded for students' jobs."""
    for name in list(_uploads):
        try:
            (config.COMFY_INPUT_DIR / "peelstudio" / Path(name).name).unlink(missing_ok=True)
            _uploads.discard(name)
        except OSError as e:
            log.warning("could not delete a student's upload in ComfyUI: %s", e)


def forget_all(wait: float = 20.0) -> bool:
    """Classroom sharing is switched off: sweep until nothing of the students is left -> False when a job is
    still running inside ComfyUI after the wait (it is swept when the next student job ends or at the next close)."""
    end = time.time() + wait
    while True:
        try:
            sweep()
        except Exception as e:
            log.warning("sweep failed: %s", e)
        forget_uploads()
        if not _private or time.time() > end:
            return not _private
        time.sleep(1.0)


def _job_end() -> None:
    sweep()
    forget_uploads()


privacy.on_end(_job_end)


def clean_inputs(max_age_hours: float = 24) -> int:
    """Delete old uploads in ComfyUI/input/peelstudio. Returns the number of files removed."""
    folder = config.COMFY_INPUT_DIR / "peelstudio"
    if not folder.is_dir():
        return 0
    limit = time.time() - max_age_hours * 3600
    old = [p for p in folder.iterdir() if p.is_file() and p.stat().st_mtime < limit]
    for p in old:
        p.unlink()
    return len(old)
