"""The 6 GB card is shared with ComfyUI. Before an in-process model runs, make room: on Windows a model that does not
fit does not fail, the driver moves it to shared system memory and it runs a hundred times slower. When it still runs
out of VRAM, ask ComfyUI to unload and retry once."""
from __future__ import annotations

import logging
import time

log = logging.getLogger("peel.gpu")


ROOM = 2.0 * 2**30  # free VRAM an in-process model (SAM, LaMa) needs to stay on the card


def _make_room(torch) -> None:
    if not torch.cuda.is_available() or torch.cuda.mem_get_info()[0] >= ROOM:
        return
    from .comfy import Comfy
    log.info("VRAM 剩 %.1f GB，請 ComfyUI 先卸載模型", torch.cuda.mem_get_info()[0] / 2**30)
    torch.cuda.empty_cache()
    try:
        Comfy().free()
    except Exception as e:  # ComfyUI not running: nothing to unload
        log.info("ComfyUI 無法卸載模型：%s", e)
        return
    for _ in range(20):  # ComfyUI unloads between prompts, give it a moment
        if torch.cuda.mem_get_info()[0] >= ROOM:
            return
        time.sleep(0.5)


def release() -> None:
    """Hand the card to ComfyUI before a job goes there: the in-process models left on it (SAM, LaMa) would push
    ComfyUI's model into shared memory, and a Klein edit takes ten times longer."""
    import sys
    torch = sys.modules.get("torch")
    if torch is None or not torch.cuda.is_available():
        return
    from . import fill, select
    if fill.unload() | select.unload():
        torch.cuda.empty_cache()
        log.info("把顯示卡讓給 ComfyUI：卸載 SAM／LaMa，剩 %.1f GB", torch.cuda.mem_get_info()[0] / 2**30)


def run(fn, *args, **kw):
    import torch
    _make_room(torch)
    try:
        return fn(*args, **kw)
    except torch.OutOfMemoryError:
        from .comfy import Comfy
        log.warning("VRAM 不足，請 ComfyUI 卸載模型後重試：%s", getattr(fn, "__name__", fn))
        torch.cuda.empty_cache()
        Comfy().free()
        return fn(*args, **kw)
