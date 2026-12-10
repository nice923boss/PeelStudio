"""The 6 GB card is shared with ComfyUI. When an in-process model runs out of VRAM, ask ComfyUI to unload and retry once."""
from __future__ import annotations

import logging

log = logging.getLogger("peel.gpu")


def run(fn, *args, **kw):
    import torch
    try:
        return fn(*args, **kw)
    except torch.OutOfMemoryError:
        from .comfy import Comfy
        log.warning("VRAM 不足，請 ComfyUI 卸載模型後重試：%s", getattr(fn, "__name__", fn))
        torch.cuda.empty_cache()
        Comfy().free()
        return fn(*args, **kw)
