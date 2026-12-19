---
name: peelstudio-image-edit
description: "用 PeelStudio（本機圖片分層與編輯工具）的 API 處理圖片：拆成圖層、圈選或用文字描述選取、去背、移除物件並補背景、改圖片裡的字與翻譯、換字型與顏色、換材質、指定色碼、重新打光、提升畫質到 2K／4K／8K、文字生圖、白模轉寫實、角色或商品一致、漫畫、品牌套件、貼紙與實物模擬、匯出 PNG／PSD／SVG／MP4。把角色或物件放進另一張圖並融入場景。觸發語：用 PeelStudio 修圖、幫我拆圖層、把這張圖的字改掉、圖片裡的字錯了幫我修、幫這張圖去背、把背景的某某移掉、翻譯這張海報、把這張圖放大到 4K、做成貼紙、用 PeelStudio 生一張圖、把這個角色加到那張圖裡。"
version: 1.2.0
---

# PeelStudio 修圖（peelstudio-image-edit）

## 這套 SKILL 做什麼

使用者給一張圖（或一句要生成的描述）和想要的結果，Claude 用 PeelStudio 的 API 全程操作：

1. 確認 PeelStudio 與繪圖引擎就緒。
2. 把圖片開成專案（或生成一張）。
3. 把需求拆成 PeelStudio 的操作，一步一步執行。
4. **每一步之後存圖、讀圖確認**，不對就復原再調整。
5. 匯出，回報檔案路徑、做了哪些步驟、哪些沒驗證到。

**限制先說**

- Claude 看不到使用者的螢幕，判斷結果只能靠 `render` 存下來的圖。沒讀圖就不能說「改好了」。
- 使用者在老師端（`http://127.0.0.1:7411/`）開著同一個專案時，畫面會即時同步 Claude 的操作：排隊的操作顯示「外部操作：操作名稱」工作卡與進度，結束後畫布、圖層、歷史紀錄自動更新；立即完成的操作約 2 秒內更新。不必請使用者重新整理；想讓使用者邊看邊跟時，請他先在介面開啟該專案。
- 繪圖引擎寫不好中文字。畫面上的中文一律用文字操作以真實字型排版，不要在 `generate`、`edit` 的提示詞裡要求畫出中文字。
- 花時間的操作一次只跑一個，使用者或課堂學員同時在用時要排隊。
- 這台電腦的繪圖模型（Klein）授權為非商業用途，成品要商用時提醒使用者。

## 需要的環境

| 項目 | 檢查方式 | 沒有時 |
|---|---|---|
| PeelStudio | `python "<PEEL>/tools/peel_client.py" status` | 照 `<PEEL>/docs/CLAUDE_SETUP.md` 設置 |
| 環境變數 `PEEL_ROOT` | 指到 PeelStudio 資料夾 | 沒設時請使用者告知 PeelStudio 資料夾位置 |
| 繪圖引擎（ComfyUI） | `status` 顯示「ComfyUI：就緒」（結束代碼 0） | `peel.start_comfy()` 後輪詢 `peel.status(fresh=True)`，1 到 5 分鐘。不要開 ComfyUI 桌面版 |
| LLM | `status` 顯示「LLM：就緒」 | 只影響翻譯、文字描述選取、漫畫分鏡、AI 助理；請使用者到 PeelStudio「設定」填寫，Claude 不代填金鑰 |

PeelStudio 沒在執行時 `peel_client.py` 會在背景啟動它（不開瀏覽器），不用另外開。

## 起手式

```python
import os, sys
PEEL = os.environ.get("PEEL_ROOT") or r"<PeelStudio 資料夾>"
sys.path.insert(0, os.path.join(PEEL, "tools"))
from peel_client import Peel, PeelError

peel = Peel()
p = peel.upload(r"<圖片路徑>", "專案名稱")                 # 回傳專案本身；或 peel.create("名稱", 1024, 1024)
pid = p["id"]

def look(tag):                                            # 每一步之後呼叫，然後用 Read 工具讀這張圖
    return peel.render(pid, rf"<工作資料夾>\{tag}.png", long=1280)
```

超過 20 行的流程寫成 `.py` 檔執行。參數以 `python "<PEEL>/tools/peel_client.py" ops <操作名稱>` 為準，完整表格在 `<PEEL>/docs/API.md` 第 6 節。

## 步驟

### 1. 看原圖

`look("00_原圖")` 後讀圖。確認內容、尺寸（`p["width"]`、`p["height"]`）、有沒有文字、要處理的東西在哪。

### 2. 選操作

| 使用者要的 | 操作 | 重點參數 |
|---|---|---|
| 把圖拆成可各自移動的圖層 | `decompose` | `mode="fast"`（約 1 到 3 分鐘；沒有 ComfyUI 時用 LaMa 約 35 秒）；被擋住的部分也要補完用 `mode="peel"`（數分鐘） |
| 只把某個東西拆出來 | `extract` | `target="花瓶"`、`mode="cut"`（原處補背景）或 `"copy"` |
| 移除某個東西 | `remove` | `target="路人"`；大面積用 `fill_engine="klein"` |
| 去背（透明背景） | `cutout` | `quality="fine"`（髮絲）或 `"fast"` |
| 圖裡的字錯了、要換字 | `text_detect` → `text_replace` | `old`、`new`；平面文字用 `mode="font"`（任何語言），曲面或有透視的英數用 `mode="scene"` |
| 整張翻譯 | `translate` | `language="英文"` |
| 換字型或文字顏色 | `text_style` | `font`、`color`、`text`（指定哪一段） |
| 加一段字 | `text_add` | `content`、`font`、`size`、`color`、`x`、`y` |
| 把圖裡的字變成可編輯文字層 | `text_convert` | 之後用 `text_update` 改屬性 |
| 用一句話改畫面 | `edit` | `prompt`、`target`（只改那個東西）；整張都要變用 `whole=True` |
| 換材質 | `material` | `material="黃銅"`（陶瓷、青花瓷、不鏽鋼、木頭、大理石、玻璃等，也可自由填寫）、`target` |
| 換成指定顏色 | `recolor` | `hex="#1E90FF"`、`target` |
| 換光線、時段 | `relight` | `preset="黃昏"` 等；遠近不同光用「遠景黃昏、近景白天」；先用 `relight_preview` 看 |
| 放大、提升畫質 | `upscale` | `tier="4K"`、`apply="export"`（另存檔）或 `"document"`（換掉畫布） |
| 生成一張圖 | `generate` | `prompt`、`ratio`、`engine`；不滿意要重來一張用 `replace=True`（取代目前畫布，可復原） |
| 3D 白模或草圖變寫實 | `blockout` | `prompt`、`strength` |
| 同一個角色或商品換場景 | `consistent` | `prompt`、`subject` |
| 多格漫畫 | `comic` | `notes`、`panels`、`style` |
| 一個品牌的整套素材（海報、封面、社群圖各一個專案） | `brand` | `name`、`brief`、`palette`、`font` |
| 貼紙 | `sticker_make` → `sticker_mockup`、`sticker_export` | `border`、`surface`、`kind="png"｜"svg"｜"sheet"` |
| 圖層顯示、順序、合併 | `layer` | `action`、`layer`、`value` |
| 把另一張圖（角色、商品）放進畫面 | `peel.add_image(pid, 路徑, 名稱, x=, y=, w=, trim=True)` | `x`、`y` 左上角、`w` 或 `h` 給一個即等比例；`trim=True` 先裁掉透明邊。回傳的 `layer` 是圖層代號字串 |
| 貼進來的圖像貼上去的（光色、畫風不合、沒影子） | `harmonize` | `layer`（不給用最上層圖片圖層）、`shadow`、`note`；結果在最上層新圖層，原圖層保留 |

`target` 是「用文字描述要處理的東西」，會先自動選取它。要精確控制時先用 `select`：

```python
peel.run(pid, "select", mode="text", description="左邊的花瓶")
peel.run(pid, "select", mode="box", box=[120, 80, 560, 700])
peel.run(pid, "select", mode="click", points=[[340, 420, 1]])       # 座標是畫布像素
peel.selection(pid, r"<工作資料夾>\mask.png")                        # 讀這張圖確認選對了（白 = 選取）
```

### 2.1 把角色換姿勢後放進另一張圖

例：「在左下角的人旁邊加一隻同樣跪拜的貓」。

1. 角色圖開成專案，`consistent` 改姿勢（`new_project=False` 會放在最上層）。**視角要跟場景一致**：場景人物背對鏡頭時，提示詞寫明 rear view、facing away、face hidden，否則會生成正面。
2. `cutout` 去背，`peel.render(cid, 檔名, bg="none", layer="1")` 存透明 PNG。
3. 場景專案用 `add_image(..., x, y, w, trim=True)` 放到旁邊人物的位置，大小依透視（越近越大）、底部對齊旁邊人物著地的高度。
4. `harmonize` 融入光色並補影子。讀圖確認後 `export`。

### 3. 執行並確認

```python
r = peel.run(pid, "text_replace", old="SOPA", new="SOAP", mode="font")
print(r["message"])
look("01_改字")          # 讀圖：字對不對、位置與顏色有沒有跑掉
```

- 結果不對：`peel.run(pid, "undo")`，換參數再試。同一步最多試 3 次，還是不行就照實告訴使用者卡在哪。
- `PeelError` 的訊息是給人看的原因（參數不對、引擎沒開、找不到要選的東西），照著修正；不要用別的方法繞過。
- 長操作預設等到結束（上限 1 小時）。要先送出再做別的事用 `wait=False`，之後 `peel.wait(job["id"])`。

### 4. 改字的判斷（最常用）

1. `d = peel.run(pid, "text_detect")`：讀 `message` 與回傳的文字清單，確認要改的那一段被偵測到。
2. 平面、正面的字（海報、截圖、標籤正面）：`mode="font"`。PeelStudio 會抹掉原字、比對字型、用真實字型重排，中文也正確。
3. 印在曲面、有透視或有材質感的英數字（瓶身、招牌）：`mode="scene"`，由繪圖引擎重畫，約 40 秒，只適用英文與數字。
4. 讀圖檢查三件事：字正確、原字沒有殘影、字型與顏色接近原本。字型差太多時用 `text_style` 指定字型（清單 `peel.fonts()`）。

### 5. 匯出與交付

```python
r = peel.run(pid, "export", format="png")            # 也可 jpg、webp、zip（各圖層）、psd、ora、svg、mp4
print(r["files"])                                     # 這台電腦上的完整路徑
peel.reveal(r["files"][0])                            # 在使用者的檔案總管顯示
```

- 要保留圖層給其他軟體：`psd` 或 `ora`。要向量：`svg`（`raster="trace"` 會把漸層變色階）。要視差動態：`mp4`。
- 專案留在 PeelStudio 裡，使用者可以開介面接著改。自己建的測試專案用完刪掉，使用者的專案不要刪。

### 6. 回報

用繁體中文簡短說明：

- 成品的完整路徑。
- 做了哪些操作（對應使用者的需求）。
- 實際讀過哪幾張圖、看到什麼；哪些沒驗證到（例如 PSD 沒在 Photoshop 開過、列印尺寸沒量過）。
- 還留著的問題（例如字型只是相近、補背景處有接縫）。

## 用 AI 助理代替自己選操作

```python
r = peel.chat(pid, "把背景換成黃昏，標題改成白色")
print(r["reply"], [(a["op"], a["ok"], a["message"]) for a in r["actions"]])
```

助理由 PeelStudio 設定的 LLM 把一句話拆成操作。Claude 自己能判斷要哪個操作時，直接 `run` 比較快也比較準；需求很模糊、或想重現使用者在介面上打字的效果時才用它。用完同樣要讀圖。

## 守則

1. 只透過 API 操作，不直接改 `projects/` 裡的檔案。
2. 刪除或覆蓋使用者的專案、檔案之前先問。
3. 不代填、不讀取、不輸出 LLM 金鑰。
4. 課堂分享（`classroom_open`）會把這台電腦開放給外面的人，沒有使用者明確同意不要呼叫。
5. 只用 `peel.start_comfy()` 啟動繪圖引擎，不開 ComfyUI 桌面版。
