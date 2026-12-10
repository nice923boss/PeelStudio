# ComfyUI 設定：工作流、節點、模型

PeelStudio 的生圖、指令修改、Klein 補背景、深度、放大都交給 ComfyUI。PeelStudio 不讀 ComfyUI 畫面上存的工作流，而是每次由 `peel/graphs.py` 組好 API 格式的工作流送過去。所以老師這邊只要讓 ComfyUI **有對應的節點與模型**，不必手動匯入任何工作流。

`comfyui/workflows/` 附上同一批工作流的 JSON，給想在 ComfyUI 裡打開來看、單獨測試的人用。

## 1. 快速檢查

ComfyUI 開著時執行：

```
python tools/comfy_workflows.py check http://127.0.0.1:8000
```

| 輸出 | 意思 |
|---|---|
| `全部 9 個工作流的節點與模型都在。` | 可以用了 |
| `缺少節點：ColorMatch ← upscale_tiled` | 少裝自訂節點套件，見第 3 節 |
| `缺少模型：flux2-vae.safetensors（VAELoader）← klein_edit, ...` | 少放模型或檔名不同，見第 4 節 |
| `連不到 ComfyUI` | ComfyUI 沒開，或位址、port 不對 |

位址換成自己 ComfyUI 的位址（ComfyUI 預設 port 8188，桌面版 8000）。PeelStudio 用的位址寫在 `config.json` 的 `comfy_url`。

## 2. 工作流與 PeelStudio 功能對照

| 檔案（`comfyui/workflows/`） | 模型 | PeelStudio 哪些功能會送出 |
|---|---|---|
| `zimage_t2i.json` | Z-Image Turbo | 生成新圖（Z-Image 引擎） |
| `klein_t2i.json` | Klein | 生成新圖（Klein 引擎） |
| `klein_edit.json` | Klein | 指令修改、拆圖層補背景（預設）、移除物件時用 Klein 補背景、拆圖層補完被擋住的物件、去背補完、重新打光 |
| `klein_compose.json` | Klein | 多張參考圖合成 |
| `zimage_control_depth.json` | Z-Image Turbo + ControlNet + Depth Anything | 依構圖生成（深度） |
| `zimage_control_canny.json` | Z-Image Turbo + ControlNet | 依構圖生成（線稿） |
| `depth_map.json` | Depth Anything V2 | 拆圖層決定前後順序、打光、視差 |
| `upscale_model.json` | 4x-UltraSharp | 放大（快速） |
| `upscale_tiled.json` | 4x-UltraSharp + Z-Image Turbo | 放大（分塊補細節） |

在 ComfyUI 打開：把 JSON 拖進 ComfyUI 視窗。這是 API 格式（沒有節點座標），節點會疊在一起，手動拉開即可。`LoadImage` 要的 `example.png` 換成自己的圖。

這些檔案由程式產生，改了 `peel/graphs.py` 後重新產生：

```
python tools/comfy_workflows.py export
```

## 3. ComfyUI 版本與自訂節點

| 項目 | 需求 | 本機實測版本 |
|---|---|---|
| ComfyUI | 需含 Z-Image（`ModelSamplingAuraFlow`、`ZImageFunControlnet`）與 Flux 2／Klein（`EmptyFlux2LatentImage`、`ReferenceMultiLatent`、CLIPLoader 的 `flux3` 類型）節點的版本 | 0.41.0（Python 3.12、PyTorch 2.9.1 CUDA 13.0） |
| [ComfyUI-KJNodes](https://github.com/kijai/ComfyUI-KJNodes) | `ColorMatch`（分塊放大後對齊顏色） | 1.1.9 |
| [comfyui_controlnet_aux](https://github.com/Fannovel16/comfyui_controlnet_aux) | `DepthAnythingV2Preprocessor`（深度） | 1.1.3 |

其餘節點都是 ComfyUI 內建。自訂節點可用 ComfyUI-Manager 搜尋名稱安裝，或 clone 到 `ComfyUI/custom_nodes/` 後裝 requirements。

## 4. 模型

檔名要和下表一樣（PeelStudio 用檔名指定模型）。用別的檔名時，改 `peel/graphs.py` 開頭的常數。

| 放到 `ComfyUI/models/` 的資料夾 | 檔名 | 大小 | 下載來源 | 授權 |
|---|---|---|---|---|
| `diffusion_models` | `zImageTurboQuantized_fp8E4m3fn.safetensors` | 6.2 GB | Civitai「Z-Image Turbo Quantized」的 fp8 e4m3fn 版本（[模型頁](https://civitai.com/models/2169712)，下載後檔名即為此名；註 1） | Apache 2.0 |
| `text_encoders` | `qwen_3_4b.safetensors` | 8.0 GB | [Comfy-Org/z_image_turbo](https://huggingface.co/Comfy-Org/z_image_turbo/blob/main/split_files/text_encoders/qwen_3_4b.safetensors) | 見 repo 頁 |
| `vae` | `ae.safetensors` | 335 MB | [Comfy-Org/z_image_turbo](https://huggingface.co/Comfy-Org/z_image_turbo/blob/main/split_files/vae/ae.safetensors) | 見 repo 頁 |
| `model_patches` | `Z-Image-Turbo-Fun-Controlnet-Union-2.1-lite-2602-8steps.safetensors` | 2.0 GB | [alibaba-pai/Z-Image-Turbo-Fun-Controlnet-Union-2.1](https://huggingface.co/alibaba-pai/Z-Image-Turbo-Fun-Controlnet-Union-2.1/resolve/main/Z-Image-Turbo-Fun-Controlnet-Union-2.1-lite-2602-8steps.safetensors)（同 repo 另有 `2601` 版，要選 `2602`） | Apache 2.0 |
| `diffusion_models` | `flux3-image-klein-int8-convrot.safetensors` | 5.8 GB | [black-forest-labs/flux-3-image-klein-comfy](https://huggingface.co/black-forest-labs/flux-3-image-klein-comfy/resolve/main/diffusion_models/flux3-image-klein-int8-convrot.safetensors)（註 2） | FLUX 授權，非商用（註 3） |
| `text_encoders` | `qwen3vl_4b_int8_convrot.safetensors` | 4.9 GB | [black-forest-labs/flux-3-image-klein-comfy](https://huggingface.co/black-forest-labs/flux-3-image-klein-comfy/resolve/main/text_encoders/qwen3vl_4b_int8_convrot.safetensors)（註 2） | 見 repo 頁 |
| `vae` | `flux2-vae.safetensors` | 336 MB | [Comfy-Org/flux2-dev](https://huggingface.co/Comfy-Org/flux2-dev/resolve/main/split_files/vae/flux2-vae.safetensors) | 見 repo 頁 |
| `upscale_models` | `4x-UltraSharp.pth` | 67 MB | [Kim2091/UltraSharp](https://huggingface.co/Kim2091/UltraSharp/resolve/main/4x-UltraSharp.pth) | CC BY-NC-SA 4.0（非商用） |
| `custom_nodes/comfyui_controlnet_aux/ckpts/...` | `depth_anything_v2_vitl.pth` | 1.3 GB | 不用手動下載：第一次跑深度時 controlnet_aux 自動下載 | 見 controlnet_aux 說明 |

全部約 29 GB。來源網址查證日期：2026-12-10。

註：

1. Civitai 下載的檔名由「模型名稱_版本名稱」組成，`zImageTurboQuantized_fp8E4m3fn` 對應這個模型頁的 fp8 e4m3fn 版本；本文件撰寫時 Civitai 頁面拒絕自動讀取，版本清單沒有逐項核對。找不到時，可改用其他 Z-Image Turbo 的 fp8 e4m3fn 量化檔（例如 [drbaph/Z-Image-Turbo-FP8](https://huggingface.co/drbaph/Z-Image-Turbo-FP8)），改成上表的檔名或改 `peel/graphs.py` 的 `ZI_UNET`；或用官方 [Comfy-Org/z_image_turbo](https://huggingface.co/Comfy-Org/z_image_turbo/tree/main/split_files/diffusion_models) 的 `z_image_turbo_bf16.safetensors`（12.3 GB，VRAM 小的顯卡會比較慢）。換成其他量化檔都沒有在本機測過。
2. 這個 repo 要先登入 Hugging Face、在 repo 頁面同意授權後才能下載。命令列下載：建立 Hugging Face 的 read token，`hf auth login` 登入後執行
   ```
   hf download black-forest-labs/flux-3-image-klein-comfy diffusion_models/flux3-image-klein-int8-convrot.safetensors text_encoders/qwen3vl_4b_int8_convrot.safetensors --local-dir ComfyUI/models
   ```
3. Klein 權重與 4x-UltraSharp 都有非商用限制。課堂教學以外的用途（商用接案、販售成品）請先讀各 repo 頁的授權條款。

## 5. 顯示卡記憶體

本機實測環境：RTX 4050 Laptop 6 GB、系統記憶體 32 GB。可以跑全部功能，但 ComfyUI 和 PeelStudio 共用同一張卡：

- PeelStudio 自己的模型（SAM 選取、LaMa 補背景）執行前，若顯示卡剩不到 2 GB，會先請 ComfyUI 卸載模型（`POST /free`）。Windows 上 VRAM 不夠時不會報錯，而是借用系統記憶體，速度會慢上百倍，所以要先騰出空間。
- 反過來，每次把工作送給 ComfyUI 前，PeelStudio 會先卸載自己的 SAM 與 LaMa（下次用到時再從硬碟載入，約 2 到 5 秒）。
- 下一次用到 ComfyUI 時會重新載入模型，第一張會多等 10 到 30 秒。
- Klein 模型約 5.5 GB，6 GB 的卡放不下全部權重，ComfyUI 會邊算邊搬：卡上沒有其他程式時每步約 0.8 秒（一次修改約 15 秒）；同時有別的程式佔用顯示卡（語音辨識、另一個 AI 工具）時每步可到 10 秒以上（一次修改約 3 分鐘）。用工作管理員的「GPU 專用記憶體」可以看出是誰佔用。
- 12 GB 以上的顯示卡比較不會遇到上述來回卸載與變慢。
