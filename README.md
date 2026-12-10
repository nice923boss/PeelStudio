# PeelStudio

本機影像編輯工具：把圖片拆成圖層、改圖內文字、換材質與顏色、重新打光、提升畫質、做貼紙、匯出多種格式，並內建 AI 助理與課堂分享。繪圖運算在自己的電腦（ComfyUI 加本機模型），也能讓 Claude Code 透過 API 直接操作。

![一句話生成海報，再用真實字型改字](docs/images/hero_text_poster.jpg)

**說明影片**：[YouTube（即將上線）](https://www.youtube.com/watch?v=PLACEHOLDER)

| 拆圖層 | 改字 |
|---|---|
| ![拆圖層動畫](docs/images/anim_split.webp) | ![改字動畫](docs/images/anim_replace_text.webp) |
| **圖層視差** | **Claude Code 操作，畫面即時同步** |
| ![圖層動畫](docs/images/anim_layers.webp) | ![外部操作即時同步](docs/images/anim_claude_sync.webp) |

## 畫面

| | |
|---|---|
| ![生圖](docs/images/generate.jpg) 生圖：一句話生成，再接著修 | ![拆圖層](docs/images/split_layers.jpg) 拆圖層：逐件拆出並補背景 |
| ![去背](docs/images/cutout.jpg) 去背：點一下抽出物件 | ![換材質](docs/images/edit_material.jpg) 編輯：換材質、指定色碼 |
| ![翻譯](docs/images/translate.jpg) 文字：偵測、改字、翻譯 | ![打光](docs/images/relight.jpg) 打光：依深度分層重新打光 |
| ![貼紙](docs/images/sticker_mockup.jpg) 貼紙與實物效果圖 | ![AI 助理](docs/images/assistant.jpg) AI 助理：打字下指令 |
| ![課堂分享](docs/images/classroom.jpg) 課堂分享：學員用瀏覽器加入 | ![即時同步](docs/images/claude_sync.jpg) Claude Code 的操作即時顯示 |

## 系統需求

- Windows 10／11（啟動腳本、行程管理用到 Windows 專用功能）
- Python 3.12
- NVIDIA 顯示卡與 CUDA 版 PyTorch（本機運算固定用 CUDA）；建議 12 GB 以上 VRAM
- [ComfyUI](https://github.com/comfyanonymous/ComfyUI)（較新版本，含 Z-Image、Flux 2 系列節點）
- 選用：ffmpeg（匯出 MP4）、cloudflared（課堂分享）、OpenAI 相容的 LLM 服務（翻譯、文字描述選取、漫畫分鏡、AI 助理）

## 安裝

1. 下載或 clone 這個 repo。
2. 先依 [pytorch.org](https://pytorch.org) 安裝符合顯示卡的 CUDA 版 torch，再安裝其他套件：
   ```
   python -m pip install -r requirements.txt
   ```
3. 下載本機模型：
   - 選取模型 `sam_vit_b_01ec64.pth`（約 375 MB，[segment-anything](https://github.com/facebookresearch/segment-anything#model-checkpoints)）放到 `models/`
   - 補背景模型 LaMa TorchScript 權重 `big-lama.pt`（約 200 MB）放到 `%USERPROFILE%\.cache\torch\hub\checkpoints\`
4. ComfyUI 安裝自訂節點 [ComfyUI-KJNodes](https://github.com/kijai/ComfyUI-KJNodes)、[comfyui_controlnet_aux](https://github.com/Fannovel16/comfyui_controlnet_aux)，並放入下列模型（檔名要相同，或改 `peel/graphs.py` 開頭的常數）：

   | 資料夾 | 檔案 | 用途 |
   |---|---|---|
   | `diffusion_models` | `zImageTurboQuantized_fp8E4m3fn.safetensors` | Z-Image Turbo 生圖 |
   | `text_encoders` | `qwen_3_4b.safetensors` | Z-Image 文字編碼 |
   | `vae` | `ae.safetensors` | Z-Image VAE |
   | `model_patches` | `Z-Image-Turbo-Fun-Controlnet-Union-2.1-lite-2602-8steps.safetensors` | 白模轉寫實、構圖控制 |
   | `diffusion_models` | `flux3-image-klein-int8-convrot.safetensors` | Klein 指令修改、場景重繪、補背景 |
   | `text_encoders` | `qwen3vl_4b_int8_convrot.safetensors` | Klein 文字編碼 |
   | `vae` | `flux2-vae.safetensors` | Klein VAE |
   | `upscale_models` | `4x-UltraSharp.pth` | 提升畫質 |
   | （controlnet_aux 自動下載） | `depth_anything_v2_vitl.pth` | 深度分析（打光、視差） |

   Klein 模型為非商用授權，商用前請確認授權。
5. 第一次執行 `start.bat`：
   - 自動用這台電腦的 Python 3.12 建立啟動器 `pythonw_peelstudio.exe`（`relink_launcher.bat`）
   - 自動從 `config.example.json` 建立 `config.json`
6. 開啟 `http://127.0.0.1:7411/`，到「設定」填 LLM，並編輯 `config.json`：

   | 欄位 | 說明 |
   |---|---|
   | `comfy_url` | ComfyUI 位址，預設 `http://127.0.0.1:8188` |
   | `comfy_input_dir` | ComfyUI 的 `input` 資料夾（PeelStudio 把工作圖放這裡） |
   | `comfy_start_script` | 選填：啟動 ComfyUI 的 Python 腳本，介面上的「啟動」按鈕會執行它 |
   | `llm_base_url`、`llm_api_key`、`llm_model` | OpenAI 相容 API，也可在「設定」視窗填 |
   | `exports_dir`、`gallery_dir` | 選填：匯出與學員作品資料夾，留白用預設 |
   | `tunnel` | 選填：自己的 Cloudflare 具名通道 `{id, hostname, credentials}`，留空時課堂分享用臨時網址 |

   `config.json` 含金鑰，已列在 `.gitignore`，不要上傳。

## 啟動與停止

- 啟動：執行 `start.bat`，約 20 秒後自動開啟 `http://127.0.0.1:7411/`
- 停止：執行 `stop.bat`（只關 PeelStudio 與它自己開的通道，不動其他 cloudflared）
- 日誌：`peelstudio.log`
- ComfyUI 沒開時，畫面右上角可按啟動（需設定 `comfy_start_script`），或自行啟動 ComfyUI

## 功能（標記：[實作] 已做且測過）

| 面板 | 功能 |
|------|------|
| 生圖 | [實作] 起點：用一句話生成一張圖（可選風格、比例；不滿意可「取代這張」重來），再用下面各面板接著修 |
| 選取 | [實作] 點選、框選、圈選、文字描述選取 |
| 拆圖層 | [實作] 快速拆層、逐件拆出（含補背景） |
| 去背 | [實作] 透明背景、抽出物件、移除物件 |
| 文字 | [實作] 偵測文字、找相似字型、改字（字型重排或場景重繪）、轉可編輯文字層、翻譯、加文字 |
| 編輯 | [實作] 指令修改、換材質、指定色碼 |
| 打光 | [實作] 深度分析後依遠近分層打光，即時預覽 |
| 畫質 | [實作] 2K、4K、8K 放大 |
| 生成 | [實作] 進階生成：白模轉寫實、角色／商品一致、品牌一致、漫畫 |
| 貼紙 | [實作] 製作貼紙、實物效果圖、PNG／SVG／列印排版 |
| 匯出 | [實作] PNG、JPG、WEBP、ZIP、ORA、PSD、SVG、MP4（視差動畫） |
| AI 助理 | [實作] 用打字下指令，助理會呼叫上列功能 |
| 設定 | [實作] 自訂 LLM 的 Base URL、API Key、模型；匯出與學員作品資料夾路徑 |

### 手機版面 [實作]

老師端與學員端畫面寬度小於 760 px（手機直式）時自動切換：

- 下方一排「畫布／工具／圖層／AI 助理」，一次顯示一個畫面；選「工具」「圖層」時畫布縮在上方，下面是工具列（可左右滑動）與面板。
- 畫布上兩指捏合縮放、兩指一起拖曳平移；兩指放上去時，第一指開始的拖曳或框選會取消，不會留下編輯紀錄。
- 上方工具列可左右滑動，課堂工具（老師的「課堂分享」、學員的暱稱與「我的工作：第 N 位」）排在 PeelStudio 字樣後面；狀態燈與圖片尺寸不顯示。
- 學員加入畫面的暱稱欄獨占一行，課堂代碼與「加入」在下一行。
- 桌機寬度的版面與操作不變。

## 課堂分享

1. 右上角「課堂分享」，打開「讓學員連線」（每次開程式預設關閉）。
2. 幾秒後出現網址、6 位數課堂代碼與 QR Code。沒設定 `tunnel` 時是每次不同的 `https://….trycloudflare.com` 臨時網址；設定自己的 Cloudflare 具名通道（例如 `https://peelstudio.example.com`，憑證檔放 `classroom/`）後網址固定。課堂代碼每次開啟都不同。學員用瀏覽器開啟、輸入暱稱與代碼即可使用，不必安裝；掃 QR Code 會自動帶入代碼。
3. 學員的工作與老師的工作一起排隊，雙方都看得到排隊列表與自己的進度。
4. 關閉開關後通道程式結束，外面連不進來，學員專案與對話清除。
5. 學員做出的圖片另存到「學員作品資料夾」（預設 `student_gallery/`，可在面板內更改）。
6. 學員端看不到模型名稱、工作流、API 設定，也沒有通道開關。
7. 學員頁面有「用 Claude Code 操作」說明，可從學員電腦呼叫這台電腦。

學員的文字與提示詞不寫入本機檔案與日誌。

## 給 Claude 使用的 API

- 全部操作都有 HTTP API，文件在 `docs/API.md`（31 個操作）
- 命令列工具：`python tools/peel_client.py status`
- Claude 設定說明：`docs/CLAUDE_SETUP.md`；SKILL：`claude/skills/peelstudio-image-edit/SKILL.md`
- 管理端 API 只接受本機連線（`127.0.0.1:7411`），寫入需帶標頭 `X-Peel: 1`

### 外部操作即時同步 [實作]

老師端開著某個專案時，Claude Code、`peel_client.py` 或 curl 對同一專案送出的操作會即時顯示在畫面上，不必重新整理：

- 需要排隊的操作（改字、生圖、去背、AI 助理…）：工作卡出現「外部操作：操作名稱」，藍色外框與進度條跟著工作走，可按「取消」。結束後畫布、圖層、歷史紀錄自動更新，並跳出結果或失敗原因；結果在新專案時自動切換過去。
- 立即完成的操作（加文字、圖層操作、復原、重做…）：約 2 秒內更新畫面，提示「外部操作：加文字」「外部操作：復原到「…」」等。
- 本頁自己送出的工作照舊顯示（金色工作卡），不會重複顯示成外部操作。
- 分頁切到背景時暫停檢查，切回來立即同步；拖曳圖層途中不會被打斷。學員端（7412）不受影響。

## 連接埠

- 7411：老師端（本機）
- 7412：學員端（只在課堂分享開啟時監聽）

## 已知限制

詳見 `GAPS.md`。重點：課堂網址只有開關打開時連得上；沒設定 `tunnel` 時用每次不同的臨時網址；只在 Windows 11 與作者電腦實測；改字的字型重排是平面文字；部分介面按鈕只做過 API 層測試。

## 授權

MIT，見 [LICENSE](LICENSE)。ComfyUI 模型各有授權，使用前請自行確認。

製作者：黃政文
