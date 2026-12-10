"""ComfyUI workflows PeelStudio sends, as files a teacher can open, and a check that a ComfyUI has every node and model.

    python tools/comfy_workflows.py export          # write comfyui/workflows/*.json (API format) from peel/graphs.py
    python tools/comfy_workflows.py check [URL]     # ask a running ComfyUI (default http://127.0.0.1:8000) what is missing

The JSON files are generated from the same builders PeelStudio uses, so they cannot drift from the code.
"""
from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from peel import graphs  # noqa: E402

OUT = ROOT / "comfyui" / "workflows"
IMG = "example.png"  # PeelStudio uploads the real image and puts its name here

# file name -> (graph, PeelStudio features that send it)
WORKFLOWS = {
    "zimage_t2i": (lambda: graphs.zimage_t2i("a cozy tea house, warm light", 1024, 1024, seed=1),
                   "生成新圖（Z-Image 引擎）"),
    "klein_t2i": (lambda: graphs.klein_t2i("a cozy tea house, warm light", 1024, 1024, seed=1),
                  "生成新圖（Klein 引擎）"),
    "klein_edit": (lambda: graphs.klein_edit([IMG], "make the cup red", seed=1),
                   "指令修改、移除物件時用 Klein 補背景、拆圖層補完被擋住的物件、去背補完、重新打光"),
    "klein_compose": (lambda: graphs.klein_edit([IMG, "example2.png"], "put the cat from image 2 on the table", seed=1),
                      "多張參考圖合成"),
    "zimage_control_depth": (lambda: graphs.zimage_control(IMG, "a cozy tea house", mode="depth", seed=1),
                             "依構圖生成（深度）"),
    "zimage_control_canny": (lambda: graphs.zimage_control(IMG, "a cozy tea house", mode="canny", seed=1),
                             "依構圖生成（線稿）"),
    "depth_map": (lambda: graphs.depth_map(IMG), "拆圖層：估計深度決定前後順序"),
    "upscale_model": (lambda: graphs.upscale_model(IMG, scale_to_4x=0.5), "放大（快速）"),
    "upscale_tiled": (lambda: graphs.upscale_tiled(IMG, "high quality photo, sharp natural details", 0.5, seed=1),
                      "放大（補細節）"),
}

# loader node -> input that names a model file
MODEL_INPUTS = {"UNETLoader": "unet_name", "CLIPLoader": "clip_name", "VAELoader": "vae_name",
                "UpscaleModelLoader": "model_name", "ModelPatchLoader": "name"}


def export() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, (build, used_by) in WORKFLOWS.items():
        path = OUT / f"{name}.json"
        path.write_text(json.dumps(build(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"{path.relative_to(ROOT)}  ← {used_by}")


def check(url: str) -> int:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/object_info", timeout=30) as r:
            info = json.load(r)
    except OSError as e:
        print(f"連不到 ComfyUI（{url}）：{e}")
        return 2
    missing_nodes: dict[str, set] = {}
    missing_models: dict[str, set] = {}
    for name, (build, _) in WORKFLOWS.items():
        for node in build().values():
            cls = node["class_type"]
            if cls not in info:
                missing_nodes.setdefault(cls, set()).add(name)
                continue
            key = MODEL_INPUTS.get(cls)
            if key:
                want = node["inputs"][key]
                choices = info[cls]["input"]["required"][key][0]
                if isinstance(choices, list) and want not in choices:
                    missing_models.setdefault(f"{want}（{cls}）", set()).add(name)
    for title, found in (("缺少節點", missing_nodes), ("缺少模型", missing_models)):
        for item, used in sorted(found.items()):
            print(f"{title}：{item}  ← {', '.join(sorted(used))}")
    if not missing_nodes and not missing_models:
        print(f"全部 {len(WORKFLOWS)} 個工作流的節點與模型都在。")
        print("注意：depth_anything_v2_vitl.pth 第一次執行時才由 controlnet_aux 自動下載，這裡檢查不到。")
        return 0
    print("對照 docs/ComfyUI.md 安裝缺少的節點套件與模型。")
    return 1


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "export":
        export()
    elif cmd == "check":
        sys.exit(check(sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8000"))
    else:
        print(__doc__)
        sys.exit(2)
