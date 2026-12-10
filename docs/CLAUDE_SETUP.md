# PeelStudio 設置指南（給 Claude Code）

使用者只要對 Claude 說這一句：

> 請讀 `<PeelStudio 資料夾>\docs\CLAUDE_SETUP.md`，照著幫我把 PeelStudio 設置好，讓你之後可以直接操作它。

以下是寫給 Claude 的步驟。每一步做完確認結果再往下；需要下載或安裝東西時，先跟使用者說明檔名、來源、大小並取得同意。

## 0. 認識這個工具

- PeelStudio 是本機的圖片分層與編輯工具：拆圖層、圈選、去背、改字與翻譯、換材質與顏色、重新打光、提升畫質、生成（文字生圖、白模轉寫實、角色一致、漫畫、品牌套件）、貼紙、匯出（PNG、PSD、SVG、影片等）。
- 介面在瀏覽器（`http://127.0.0.1:7411`），繪圖交給這台電腦的 ComfyUI，文字理解交給設定裡的 LLM。
- 介面上的每個動作都有 API，Claude 透過 API 操作，使用者開著頁面會即時看到變化。
- API 文件：`docs/API.md`。用戶端：`tools/peel_client.py`（只用 Python 標準庫）。
- 這份指南的 `<資料夾>` 指 PeelStudio 所在位置。

## 1. 確認資料夾與 Python

```bash
ls "<資料夾>/app.py" "<資料夾>/launcher.py" "<資料夾>/tools/peel_client.py"
python --version
```

需要 Python 3.12。缺檔案就停下來告訴使用者，不要自己重建。

## 2. 啟動並檢查

```bash
python "<資料夾>/tools/peel_client.py" status
```

- 沒開時用戶端會在背景啟動（不開瀏覽器），最多等 90 秒。
- 結束代碼 0：PeelStudio 與繪圖引擎都就緒。
- 結束代碼 1 且顯示「ComfyUI：未連線」：做第 3 步。
- 連不上：讀 `<資料夾>/peelstudio.log` 最後 40 行找原因。常見原因是缺套件（第 4 步）或 7411 埠被占用。

## 3. 繪圖引擎（ComfyUI）

PeelStudio 用 `config.json` 的 `comfy_start_script` 啟動 ComfyUI。

```python
import sys; sys.path.insert(0, r"<資料夾>\tools")
from peel_client import Peel
peel = Peel()
print(peel.start_comfy())          # {"online": ..., "message": ...}
print(peel.status(fresh=True))     # 輪詢到 comfy 為 True，通常 1 到 5 分鐘
```

**守則：只透過這個 API（或使用者自己的啟動腳本）啟動 ComfyUI。不要開啟 ComfyUI 桌面版的 `ComfyUI.exe`，更不要執行它的解除安裝程式。**

沒有 ComfyUI 時仍可用的功能：選取、去背、文字偵測與改字（`font` 模式）、加文字、圖層操作、打光的非 AI 預設、貼紙、匯出。需要 ComfyUI 的：生成、指令修改、換材質、提升畫質、拆圖層的 `klein` 補背景與補完被擋住的物件、去背補完主體、`scene` 模式改字、打光的 AI 氣氛。

## 4. 套件與模型（只檢查，缺了再問）

```bash
python -c "import fastapi, uvicorn, PIL, numpy, cv2, torch, rembg, segment_anything, rapidocr, pymatting, scipy, fontTools, qrcode, requests, websocket; print('ok', torch.cuda.is_available())"
```

| 項目 | 檢查方式 | 沒有時 |
|---|---|---|
| Python 套件 | 上面的指令印出 `ok True` | 逐一 `python -m pip install <套件>`（不加 `--upgrade`），先問使用者 |
| NVIDIA 顯示卡與 CUDA 版 torch | 上面印出 `True` | PeelStudio 的本機運算固定用 CUDA，沒有就無法使用，告訴使用者 |
| 選取模型 | `<資料夾>/models/sam_vit_b_01ec64.pth` 存在 | 需下載（約 375 MB，來源 Meta 的 segment-anything 釋出檔），先問使用者 |
| 補背景模型 | `%USERPROFILE%\.cache\torch\hub\checkpoints\big-lama.pt` 存在 | 需下載（約 200 MB），先問使用者 |
| ffmpeg | `ffmpeg -version` | 只影響匯出 MP4 |
| cloudflared | `cloudflared --version` | 只影響課堂分享 |
| ComfyUI 節點與模型 | `python tools/comfy_workflows.py check <ComfyUI 位址>` | 列出缺少的節點與模型；下載網址、資料夾、授權見 `docs/ComfyUI.md`，下載前交給使用者決定 |

## 5. LLM 設定

```python
print(peel.settings())        # {"base_url", "model", "key_set", "key_hint"}：金鑰本身不會回傳
print(peel.test_settings())   # 用已存的設定測連線、文字回應與看圖
```

- `key_set` 為 `False` 或測試失敗：請使用者在 PeelStudio 右上角「設定」自行填入 Base URL、API Key、Model。
- **Claude 不代填金鑰**，也不要把金鑰寫進任何檔案、指令或回覆。API 與用戶端都不會回傳完整金鑰。
- LLM 只影響 AI 助理、翻譯、文字描述選取、漫畫分鏡這類需要理解文字的功能；其餘操作不需要它。

## 6. 讓 Claude 記得在哪裡（需使用者同意）

以下會改動使用者的環境，逐項先問：

```bash
setx PEEL_ROOT "<資料夾>"
```

設了 `PEEL_ROOT` 之後，用戶端不論從哪裡執行都找得到 PeelStudio。

可再徵得同意後，在 `%USERPROFILE%\.claude\CLAUDE.md` 加一小段：

```markdown
## PeelStudio（圖片分層與編輯）
- 位置：<資料夾>，API：http://127.0.0.1:7411，文件：docs/API.md
- 操作一律透過 tools/peel_client.py；每做完一步用 render 存圖並讀圖確認
```

## 7. 安裝 SKILL（選用，需使用者同意）

| SKILL | 用途 |
|---|---|
| `peelstudio-image-edit` | 用 PeelStudio 修圖、拆圖層、改字與翻譯、生成、匯出的完整流程 |

```bash
cp -r "<資料夾>/claude/skills/peelstudio-image-edit" ~/.claude/skills/
```

## 8. 連線測試

用臨時專案跑一輪讀、寫、看圖、刪除：

```python
p = peel.create("claude-setup-test", 640, 480)
r = peel.run(p["id"], "text_add", content="設置測試", size=72)
print(r["message"])
peel.render(p["id"], r"<暫存資料夾>\peel_test.png", long=640)   # 讀這張圖，確認看得到文字
peel.delete_project(p["id"])
```

讀到圖且文字正確才算通過。

## 9. 回報使用者

用繁體中文簡短說明：PeelStudio 是否啟動、ComfyUI 與 LLM 是否就緒、哪些項目缺少（附檔名、來源、大小）、做了哪些環境變更、哪些步驟因為沒取得同意而跳過。

## 操作 PeelStudio 時的守則

1. 只透過 API 操作，不直接改 `projects/` 裡的檔案。
2. **看圖才算驗證**：Claude 看不到使用者的螢幕，每做完一步用 `render` 存檔並讀圖；只看 `message` 不算確認。
3. 刪除使用者既有的專案、覆蓋使用者的檔案之前先問。自己建的臨時專案用完就刪。
4. 花時間的操作會排隊：用 `peel.run()`（預設等到結束）。使用者同時在介面上操作時，同一專案的工作會依序執行。
5. 中文字一律用文字操作（`text_add`、`text_replace` 的 `font` 模式、`translate`）排版，不要叫繪圖引擎畫中文。
6. 不確定參數時查 `python tools/peel_client.py ops <操作名稱>`，以它為準。
7. **課堂分享會把這台電腦開放給外面的人**：`classroom_open()` 之前一定要先取得使用者同意；用完提醒關閉。不要停止別的 cloudflared 程序。
8. 設定類的寫入（`set_settings`、`folders`）屬於改變使用者的長期設定，先問。
9. 匯出檔在 `GET /api/exports` 的 `folder`；交付時給使用者完整路徑，可用 `peel.reveal(path)` 在檔案總管顯示。
