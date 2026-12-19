# PeelStudio API

PeelStudio 是本機的圖片分層與編輯工具：介面跑在瀏覽器，後端是 FastAPI，繪圖交給這台電腦的 ComfyUI，文字理解交給設定裡的 LLM。
介面上的每一個動作都走這份 API，所以 Claude 能做到的事和使用者在畫面上能做到的一樣多。

這份文件由 `tools/build_api_doc.py` 產生（版本 0.1.1，build 2026-12-11）。第 6 節的操作表直接讀自 `GET /api/ops`，改了程式後重跑一次即可更新。

配套檔案：

- `tools/peel_client.py`：只用 Python 標準庫的用戶端（`Peel` 類別與命令列），會在 PeelStudio 沒開時自動背景啟動。
- `docs/CLAUDE_SETUP.md`：寫給 Claude Code 讀的設置步驟。
- `docs/ComfyUI.md`：ComfyUI 需要的自訂節點、模型下載網址與 `comfyui/workflows/` 工作流對照。
- `claude/skills/peelstudio-image-edit/`：Claude Code SKILL（用 PeelStudio 修圖、拆圖層、改字、生成的流程）。

## 1. 連線

| 項目 | 內容 |
|---|---|
| 位址 | `http://127.0.0.1:7411`（只聽本機） |
| 連接埠 | `config.json` 的 `port`，沒有時是 7411 |
| 健康檢查 | `GET /api/ping`，回 `app: "PeelStudio"` |
| 必要標頭 | 所有 POST、PUT、DELETE 要帶 `X-Peel: 1`，否則 403 |
| 主機檢查 | `Host` 必須是 `127.0.0.1:7411` 或 `localhost:7411`，否則 403 |
| 資料格式 | 請求與回應都是 UTF-8 JSON；上傳圖片時本文是圖片檔的原始位元組 |
| 錯誤格式 | `{"error": "給人看的原因", "status": 400}`，HTTP 狀態碼相同 |
| 座標 | 畫布像素，左上角是 (0, 0) |

沒有帳號與登入：能連到本機 7411 的程式都能操作，所以它不對外開放。對外只有「課堂分享」的學員埠 7412（第 8 節），權限另外限制。

### 1.1 啟動方式

- 使用者：雙擊 `start.bat`（開瀏覽器），`stop.bat` 關閉。
- Claude：`python tools/peel_client.py status`，沒開時用 `launcher.py --no-window` 背景啟動，不開瀏覽器。
- 啟動後第一次使用繪圖功能前，`GET /api/ping` 的 `comfy` 要是 `true`；是 `false` 時呼叫 `POST /api/comfy/start`（透過使用者自己的啟動腳本開 ComfyUI，約 1 到 5 分鐘），再輪詢 `GET /api/status?fresh=1`。

## 2. 資料結構

### 2.1 專案（`GET /api/p/{pid}`）

| 欄位 | 說明 |
|---|---|
| `id`、`name`、`width`、`height`、`created` | 專案代號、名稱、畫布像素尺寸、建立時間 |
| `layers` | 圖層清單，**由下到上**（最後一個是最上層） |
| `history`、`cursor` | 歷史紀錄 `[{label, time}]`（每做一步多一筆），與目前所在位置（0 = 最早） |
| `selection` | `{active, v}`：`active` 表示目前有沒有選取範圍，`v` 是版本號（變了就代表選取改過） |
| `brand` | 品牌套件（名稱、色票、字型），沒有時是 `null` |
| `sticker` | 最近一次製作貼紙的版本號，沒有做過時是 `null` |

### 2.2 圖層

| 欄位 | 說明 |
|---|---|
| `id`、`name` | 代號與名稱。操作的 `layer` 參數可以給代號、名稱，或由上往下數的序號（1 = 最上層） |
| `kind` | `image` 點陣圖層、`text` 可編輯文字層 |
| `asset` | 圖層圖片的代號，`GET /api/p/{pid}/asset/{asset}` 取得 PNG |
| `x`、`y`、`w`、`h`、`rot` | 位置、大小（畫布像素）與旋轉角度 |
| `opacity`、`visible`、`locked` | 不透明度（0 到 1）、是否顯示、是否鎖定 |
| `text` | 只有文字層有：`content`、`font`（`GET /api/fonts` 的代號）、`size`、`color`、`align`、`spacing`、`stretch`、`line_height`、`stroke_color`、`stroke_width`、`curve`，用 `text_update` 修改 |

### 2.3 工作（job）

花時間的操作都排進同一條佇列，一次跑一個。

| 欄位 | 說明 |
|---|---|
| `id`、`kind`、`label`、`project` | 工作代號、操作名稱、給人看的標題、所屬專案 |
| `status` | `queued` 排隊、`running` 執行中、`done` 完成、`error` 失敗、`cancelled` 已取消 |
| `progress`、`message` | 0 到 1 的進度與目前步驟的說明 |
| `ahead` | 前面還有幾個工作 |
| `error`、`fault` | 失敗原因；`fault` 為 `true` 表示程式或引擎出錯（HTTP 500），`false` 表示請求本身不成立（HTTP 400） |
| `result` | 完成後的結果，一定有 `message`；有產出檔案時有 `files`（這台電腦上的完整路徑）與 `urls`（下載連結） |
| `light`、`first`、`owner` | 佇列內部用：是否為立即操作、是否插隊、課堂學員代號（本機操作為 `null`） |

## 3. 狀態與設定

| 方法與路徑 | 說明 |
|---|---|
| `GET /api/ping` | `{ok, app, role, version, build, busy, classroom, comfy, llm, comfy_starting}`。`comfy`、`llm` 表示繪圖引擎與 LLM 是否就緒 |
| `GET /api/status?fresh=1` | `{comfy, llm, comfy_starting, lights, jobs, version}`。`fresh=1` 重新偵測而不用快取 |
| `POST /api/comfy/start` | 啟動 ComfyUI（已在線上時直接回報） |
| `GET /api/ops` | 全部操作與參數（第 6 節的來源） |
| `GET /api/meta` | 介面用的選項：`engines`、`fills`、`materials`、`ratios`、`tiers`、`relight`、`sticker`、`formats`、`layer_actions`、`exports_dir`、`max_side` |
| `GET /api/settings` | `{base_url, model, key_set, key_hint}`。**API Key 本身不會回傳**，只回是否已設定與遮蔽後的提示 |
| `POST /api/settings` | 本文 `{base_url, api_key, model}`。`api_key` 留空表示沿用已存的金鑰；換 `base_url` 時必須一起給新金鑰 |
| `POST /api/settings/test` | 同樣的本文，測試連線、文字回應與看圖能力，回 `{ok, vision, listed, models, message}`，不儲存 |
| `POST /api/settings/models` | 同樣的本文，回 `{models}` |

## 4. 專案與圖片

| 方法與路徑 | 說明 |
|---|---|
| `GET /api/projects` | `{projects: [{id, name, width, height, created, modified, layers}]}`，`layers` 是圖層數 |
| `POST /api/projects` | 本文 `{name, width, height}`，建立空白畫布（16 到 8192 像素），回 `{project}` |
| `POST /api/projects/upload?name=` | 本文是圖片檔位元組，圖片成為新專案，回 `{project, note}`（圖片太大被縮小時 `note` 會說明） |
| `GET /api/p/{pid}` | 專案（2.1 節） |
| `PUT /api/p/{pid}` | 本文 `{name}`，改名 |
| `DELETE /api/p/{pid}` | 刪除專案（無法復原，先問使用者） |
| `POST /api/p/{pid}/upload?name=&x=&y=&w=&h=&trim=` | 本文是圖片檔位元組，加成最上層的新圖層，回 `{layer, note, message}`（`layer` 是圖層代號）。`x`、`y`：左上角（畫布像素，不給則置中）；`w`、`h`：大小（只給一個則等比例）；`trim=true`：先裁掉透明邊 |
| `GET /api/p/{pid}/render?long=&bg=&layer=&fmt=` | 目前畫面的圖片。`long` 長邊像素（0 = 原尺寸）；`bg` 為 `white`、`none`（透明）或 `#RRGGBB`；`layer` 只輸出該圖層；`fmt` 為 `png` 或 `jpg` |
| `GET /api/p/{pid}/thumb` | 縮圖（JPEG） |
| `GET /api/p/{pid}/asset/{aid}` | 單一圖層的原始 PNG |
| `GET /api/p/{pid}/selection.png` | 選取範圍遮罩（白 = 選取），沒有選取時 404 |
| `POST /api/p/{pid}/history` | 本文 `{cursor}`，跳到歷史紀錄的某一步，回專案 |

Claude 看不到使用者的螢幕：每做完一步，用 `render` 存成檔案再讀圖確認結果。

## 5. 執行操作

### 5.1 單一操作

`POST /api/p/{pid}/run/{操作名稱}?wait=&timeout=`，本文是該操作的參數（JSON 物件，全部可省略的就給 `{}`）。

- 參數不合規定（名稱不存在、型別不對、不在可選值內）會立刻回 400，不會進佇列。
- 標示「立即」的操作預設等到做完才回應，回完成的工作（2.3 節）。
- 標示「排隊」的操作預設立刻回 `queued` 的工作；加 `?wait=1` 則等到結束，`timeout`（秒，預設 600）到了還沒結束回 HTTP 202 與當下的工作。
- 等待時失敗回 400 或 500（本文多一個 `job`），被取消回 409。

### 5.2 工作

| 方法與路徑 | 說明 |
|---|---|
| `GET /api/jobs` | `{jobs}`：排隊中與執行中的工作，依執行順序 |
| `GET /api/jobs/{jid}?wait=1&timeout=20` | 單一工作；`wait=1` 會等到它結束或逾時才回應（長輪詢） |
| `POST /api/jobs/{jid}/cancel` | 取消。執行中的繪圖工作會一併從 ComfyUI 停掉 |

同一個專案的工作不會重疊也不會插隊；立即操作只會越過**其他專案**的長工作。

### 5.3 AI 助理（用一句話修圖）

| 方法與路徑 | 說明 |
|---|---|
| `POST /api/p/{pid}/chat?wait=&timeout=` | 本文 `{text, layer}`（`layer` 可省略）。回工作；完成後 `result` 是 `{reply, actions: [{op, params, title, ok, message}]}` |
| `GET /api/p/{pid}/chat` | `{messages}`：這個專案的對話紀錄 |
| `DELETE /api/p/{pid}/chat` | 清除對話 |

助理由設定裡的 LLM 把一句話拆成第 6 節的操作並依序執行。Claude 自己能判斷要哪個操作時，直接呼叫 5.1 比較快也比較準；助理適合「我不確定該用哪個操作」的時候。

### 5.4 打光預覽與貼紙預覽

| 方法與路徑 | 說明 |
|---|---|
| `POST /api/p/{pid}/relight/preview?long=1024` | 本文與 `relight` 操作相同，回 JPEG，不改動專案。標頭 `X-Peel-AI-Missing: 1` 表示指定的 AI 氣氛還沒算好（先跑 `relight_prepare`） |
| `GET /api/p/{pid}/cache/sticker.png` | 最近一次 `sticker_make` 的結果 |

## 6. 操作一覽

共 32 個操作。「立即」約 1 秒內完成；「排隊」要等繪圖引擎或 LLM。`layer` 與 `target` 兩個參數在很多操作都有：

- `layer`：要處理的圖層（代號、名稱或由上往下的序號）。不給時自動判斷。
- `target`：用文字描述要處理的東西（例如「花瓶」），會先自動選取它；不給則使用目前的選取範圍。

實測耗時（RTX 4050 Laptop 6 GB，供估計等待時間）：文字生圖 18 到 39 秒、指令修改 40 到 80 秒（保護範圍「自動」會多跑一次 SAM 找出新物件）、換材質 36 到 49 秒、拆圖層快速模式約 3 分鐘（Klein 補背景；沒有 ComfyUI 改用 LaMa 約 35 秒）、逐件剝離一張客廳約 8 分鐘、去背 1 到 3 秒、提升畫質 2K／4K 約 16 秒、8K 約 39 秒、分塊重繪約 5 分鐘、打光 1 到 2 秒、AI 助理一輪 15 到 126 秒。

| 分類 | 操作 |
|---|---|
| 選取 | `select` 選取 |
| 拆圖層 | `decompose` 拆成圖層、`extract` 選取範圍拆成圖層、`remove` 移除並補背景 |
| 去背 | `cutout` 去背 |
| 文字 | `text_detect` 偵測文字、`text_match` 比對字型、`text_replace` 改字、`text_convert` 轉成可編輯文字層、`translate` 翻譯文字、`text_style` 換字型／文字顏色、`text_add` 加文字、`text_update` 修改文字層屬性 |
| 編輯 | `edit` 指令修改、`harmonize` 融入場景、`material` 換材質、`recolor` 指定色碼 |
| 打光 | `relight` 重新打光、`relight_prepare` 分析深度 |
| 畫質 | `upscale` 提升畫質 |
| 圖層 | `layer` 圖層操作 |
| 歷史 | `undo` 復原、`redo` 重做 |
| 生圖 | `generate` 生成圖片 |
| 生成 | `blockout` 白模轉寫實、`consistent` 角色／商品一致、`brand` 品牌套件、`comic` 漫畫 |
| 貼紙 | `sticker_make` 製作貼紙、`sticker_mockup` 貼紙實物模擬、`sticker_export` 匯出貼紙 |
| 匯出 | `export` 匯出 |

### 6.1 選取

#### `select`：選取（立即）

決定接下來的操作要作用在哪裡。選取範圍存在伺服器上，不進歷史紀錄。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `mode` | str | `click` | click 點選（SAM）、box 框選、lasso 套索、text 用文字描述找、all 全選、invert 反選、clear 清除、layer 選取圖層內容。可選：`click`、`box`、`lasso`、`text`、`all`、`invert`、`clear`、`layer` |
| `points` | list |  | click：[[x, y, 1 或 0]]（1 = 要、0 = 不要）；lasso：[[x, y], ...]，畫布像素座標 |
| `box` | list |  | box：[x0, y0, x1, y1]，畫布像素座標 |
| `description` | str |  | text：要選的東西，例如「左邊的花瓶」 |
| `combine` | str | `replace` | 與現有選取的關係：replace 取代、add 加入、subtract 減去。可選：`replace`、`add`、`subtract` |
| `level` | int |  | click：0 小、1 中、2 大；不給則自動挑 |
| `snap` | bool | `true` | lasso：是否吸附物件邊緣 |
| `layer` | str |  | 圖層：代號、名稱，或由上往下數的序號（1 = 最上層）。不給則自動判斷 |

### 6.2 拆圖層

#### `decompose`：拆成圖層（排隊）

把一張圖自動拆成背景（挖空處由 AI 補完）、各個物件（透明底、留在原位）與文字層。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `max_objects` | int | `5` | 最多拆出幾個物件（1 到 8） |
| `mode` | str | `fast` | fast 快速（一次辨識、一次補背景）；peel 逐件剝離（由前往後一件一件移除，較慢、遮擋處較完整）。可選：`fast`、`peel` |
| `fill_engine` | str | `klein` | 補背景的方式：klein（預設）連影子一起清、補得較自然，每次約 1 分鐘，ComfyUI 沒開時自動改用 lama；lama 快但會留下影子。可選：`lama`、`klein` |
| `text_layer` | bool | `true` | 是否把平面文字拆成獨立文字層 |
| `shadows` | bool | `true` | 物件圖層是否帶著自己的影子（peel + klein 才有） |
| `finish` | bool | `true` | fast 模式：被前面物件擋住的物件，用 AI 補出被擋住的部分（需要 ComfyUI，每件約 1 分鐘） |
| `layer` | str |  | 圖層：代號、名稱，或由上往下數的序號（1 = 最上層）。不給則自動判斷 |

#### `extract`：選取範圍拆成圖層（排隊）

把選取的東西去背後變成獨立圖層；cut 會把原處補上背景，copy 只複製。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `mode` | str | `cut` | cut 拆出並補背景、copy 只複製成新圖層。可選：`cut`、`copy` |
| `fill` | str | `auto` | 原處補背景的方式：auto 自動、lama、klein、none 留透明洞。可選：`auto`、`lama`、`klein`、`none` |
| `quality` | str | `fine` | 去背邊緣：fine 精細（髮絲）、fast 快速。可選：`fine`、`fast` |
| `name` | str |  | 新圖層的名稱 |
| `layer` | str |  | 圖層：代號、名稱，或由上往下數的序號（1 = 最上層）。不給則自動判斷 |
| `target` | str |  | 要處理的東西（文字描述，例如「花瓶」「the red car」）。有給就先自動選取它；不給則使用目前的選取範圍 |

#### `remove`：移除並補背景（排隊）

把選取的東西從畫面移除，原處由 AI 補上背景。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `fill_engine` | str | `auto` | auto 自動、lama 快、klein 較會補大面積、none 只挖洞。可選：`auto`、`lama`、`klein`、`none` |
| `layer` | str |  | 圖層：代號、名稱，或由上往下數的序號（1 = 最上層）。不給則自動判斷 |
| `target` | str |  | 要處理的東西（文字描述，例如「花瓶」「the red car」）。有給就先自動選取它；不給則使用目前的選取範圍 |

### 6.3 去背

#### `cutout`：去背（排隊）

把圖層變成透明背景：有選取就保留選取的東西，沒有就自動找主體。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `quality` | str | `fine` | fine 精細（髮絲、毛邊）、fast 快速。可選：`fine`、`fast` |
| `complete` | bool | `true` | 主體有一部分被前面的東西擋住時，用 AI 補出被擋住的部分，去背後是完整的主體（需要 ComfyUI，約 1 分鐘） |
| `use_selection` | bool | `true` | 是否使用目前的選取範圍 |
| `layer` | str |  | 圖層：代號、名稱，或由上往下數的序號（1 = 最上層）。不給則自動判斷 |
| `target` | str |  | 要處理的東西（文字描述，例如「花瓶」「the red car」）。有給就先自動選取它；不給則使用目前的選取範圍 |

### 6.4 文字

#### `text_detect`：偵測文字（立即）

讀出畫面中所有的文字（內容、位置、顏色），並列出已經可以編輯的文字層。改字、翻譯、換字型會自己偵測，不必先呼叫這個。

沒有參數。

#### `text_match`：比對字型（立即，AI 助理不會用到）

找出這台電腦上與畫面中某段文字最像的字型。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `id` | str |  | 偵測文字回傳的代號 |

#### `text_replace`：改字（排隊）

把畫面裡的文字換成別的字（例如把 OPEN 改成 CLOSED），也能修正生成圖片裡寫錯的字。位置、大小、顏色沿用原本的字，改完會用 OCR 複核拼字。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `old` | str |  | 要換掉的文字（畫面上現有的字，可以只給其中一段）。畫面只有一段文字時可以省略 |
| `new` | str |  | 新的文字 |
| `mode` | str | `font` | font：移除原字後用真實字型重排，任何語言都不會寫錯（預設）。scene：交給 AI 在場景裡重畫，會跟著瓶身弧度、玻璃折射，只適用英文與數字，寫錯會自動改用 font。可選：`font`、`scene` |
| `font` | str |  | 字型名稱。不給則自動比對原本的字型。例：Georgia、Impact、Arial Black、微軟正黑體 Bold、標楷體 |
| `color` | str |  | 色碼，例如 #2F6F62。不給則沿用原本的顏色 |
| `id` | str |  | 偵測文字回傳的代號 |
| `layer` | str |  | 圖層：代號、名稱，或由上往下數的序號（1 = 最上層）。不給則自動判斷 |

#### `text_convert`：轉成可編輯文字層（排隊）

把畫面裡的文字變成獨立的文字層：外觀保持原樣（沿用原本的像素），之後可以直接改內容、字型、顏色、位置。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `text` | str |  | 只轉換這段文字。不給則轉換畫面上全部的文字 |
| `ids` | list |  | 偵測文字回傳的代號清單 |

#### `translate`：翻譯文字（排隊）

把畫面上所有的文字翻成另一種語言，位置與大小不變，用真實字型排版（中日韓文也不會寫錯）。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `language` | str |  | 目標語言。例：繁體中文、English、日本語、한국어、Español、Français |

#### `text_style`：換字型／文字顏色（排隊）

更換文字的字型或顏色，內容與版面位置不變。不指定哪段文字時，套用到畫面上所有的文字。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `font` | str |  | 字型名稱（要已經安裝在這台電腦，或放在 PeelStudio 的 fonts 資料夾）。例：Georgia、Impact、Arial Black、微軟正黑體 Bold、標楷體 |
| `color` | str |  | 色碼，例如 #2F6F62 |
| `text` | str |  | 只改這段文字。不給則全部 |
| `layer` | str |  | 圖層：代號、名稱，或由上往下數的序號（1 = 最上層）。不給則自動判斷 |

#### `text_add`：加文字（立即）

在畫面上加一段新的文字（真實字型的文字層，之後可以再改內容、字型、顏色、大小、位置）。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `content` | str |  | 文字內容，換行寫 \n |
| `font` | str |  | 字型名稱。不給則依品牌設定或文字內容自動選。例：Georgia、Impact、Arial Black、微軟正黑體 Bold、標楷體 |
| `size` | float |  | 字級（像素）。不給則為畫布高度的 8% |
| `color` | str |  | 色碼。不給則自動挑一個和底色對比足夠的顏色 |
| `x` | float |  | 文字中心點的 x 座標（像素）。不給則水平置中 |
| `y` | float |  | 文字中心點的 y 座標（像素）。不給則垂直置中 |

#### `text_update`：修改文字層屬性（立即，AI 助理不會用到）

直接設定文字層的屬性（內容、字型、字級、顏色、對齊、字距、行距、外框、弧度）。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `layer` | str |  | 圖層：代號、名稱，或由上往下數的序號（1 = 最上層）。不給則自動判斷 |
| `props` | dict |  | 要改的屬性：content、font、size、color、align（left／center／right）、spacing（字距，相對字級）、stretch（字寬，1 = 原寬，0.5 到 1.6）、line_height、stroke_color、stroke_width（像素）、curve（弧度，-100 到 100） |

### 6.5 編輯

#### `edit`：指令修改（排隊）

用一句話修改畫面（加東西、換東西、改風格、改天氣…）。沒提到的地方保持原樣，可連續多輪修改。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `prompt` | str |  | 修改指令，中英文皆可，例如「把沙發換成深綠色絲絨」 |
| `protect` | str |  | auto（預設）選取範圍加上和它相連、真的有變的地方（新東西比選取範圍大的部分、影子、反光）；mask 只改選取範圍內（新東西比選取範圍大時邊緣會被切掉）；none 整張採用 AI 結果。可選：`auto`、`mask`、`none` |
| `whole` | bool | `false` | 多圖層時是否以整張合成畫面為對象（結果放在最上層的新圖層） |
| `layer` | str |  | 圖層：代號、名稱，或由上往下數的序號（1 = 最上層）。不給則自動判斷 |
| `target` | str |  | 要處理的東西（文字描述，例如「花瓶」「the red car」）。有給就先自動選取它；不給則使用目前的選取範圍 |

#### `material`：換材質（排隊）

把選取的物件換成另一種材質，形狀與位置不變，反光與影子跟著更新。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `material` | str |  | 材質名稱，可自由填寫。例：木頭、大理石、玻璃、皮革、水泥、絨布 |
#### `harmonize`：融入場景（排隊）

把貼進來的圖層（角色、商品、物件）融入背景：光線方向、色調、畫風與輪廓跟著場景，並在地上補影子。形狀、姿勢、位置不變；結果放在最上層的新圖層，原圖層保留可隱藏或刪除。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `layer` | str |  | 要融入的圖層：代號、名稱，或由上往下數的序號（1 = 最上層）。不給則用最上層的圖片圖層 |
| `shadow` | bool | `true` | 是否在地上補接觸影與投影 |
| `note` | str |  | 補充指示（選填），例如「影子往左下」「保留橘色領巾的顏色」 |
| `name` | str |  | 這個東西是什麼（選填，例如「黑貓」），不給則由 AI 看圖判斷 |

| `layer` | str |  | 圖層：代號、名稱，或由上往下數的序號（1 = 最上層）。不給則自動判斷 |
| `target` | str |  | 要處理的東西（文字描述，例如「花瓶」「the red car」）。有給就先自動選取它；不給則使用目前的選取範圍 |

#### `recolor`：指定色碼（排隊）

把選取範圍（或文字層、物件圖層）換成指定的色碼，保留明暗層次。文字層是真實字型重排，色碼完全一致。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `hex` | str |  | 色碼，例如 #2F6F62 |
| `layer` | str |  | 圖層：代號、名稱，或由上往下數的序號（1 = 最上層）。不給則自動判斷 |
| `target` | str |  | 要處理的東西（文字描述，例如「花瓶」「the red car」）。有給就先自動選取它；不給則使用目前的選取範圍 |

### 6.6 打光

#### `relight`：重新打光（排隊）

依深度把畫面分成遠、中、近三段，各自調整光線（白天、黃昏、夜晚…），可以遠景入夜而近景留光。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `preset` | str |  | 內建預設。可選：`原圖`、`白天`、`黃昏`、`夜晚`、`黃昏（AI）`、`夜晚（AI）`、`遠景黃昏、近景白天`、`遠景入夜、近景留光` |
| `mood` | str |  | 整張交給 AI 重打光的氣氛：可用內建代號，也可自由描述（例如「燭光晚餐」）。例：sunset、night、day、overcast、blue、neon |
| `settings` | dict |  | 完整設定 {cuts, soft, mood, bands: [遠, 中, 近]}，每段可設 exposure、temperature、tint、saturation、contrast、wash、wash_amount、ai |
| `split` | bool | `false` | 是否輸出成遠景、中景、近景三個圖層（之後可分別調整） |

#### `relight_prepare`：分析深度（排隊，AI 助理不會用到）

先算好深度圖（以及指定氣氛的 AI 打光版本），之後調整打光滑桿就能即時預覽。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `mood` | str |  | 要預先算好的 AI 氣氛（可省略）。例：sunset、night、day、overcast、blue、neon |

### 6.7 畫質

#### `upscale`：提升畫質（排隊）

把畫面放大到 2K / 4K / 8K（長邊）。可以匯出成高畫質檔，或直接把整份畫布（每個圖層）放大。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `tier` | str | `4K` | 目標等級（長邊像素：2K = 2048、4K = 3840、8K = 7680）。可選：`2K`、`4K`、`8K` |
| `quality` | str | `fast` | fast 模型放大（十幾秒）；quality 分塊重繪細節（數分鐘）。可選：`fast`、`quality` |
| `apply` | str | `export` | export 匯出成檔案、畫布不變；document 把畫布與所有圖層放大。可選：`export`、`document` |

### 6.8 圖層

#### `layer`：圖層操作（立即）

顯示、隱藏、刪除、改名、調不透明度、調順序、複製、合併、移動縮放旋轉。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `action` | str |  | show 顯示、hide 隱藏、delete 刪除、rename 改名、opacity 不透明度、top 移到最上層、bottom 移到最下層、up 上移一層、down 下移一層、duplicate 複製、merge 向下合併、flatten 合併可見圖層、rasterise 轉成一般圖層、order 重新排序、props 調整位置大小。可選：`show`、`hide`、`delete`、`rename`、`opacity`、`top`、`bottom`、`up`、`down`、`duplicate`、`merge`、`flatten`、`rasterise`、`order`、`props` |
| `layer` | str |  | 圖層：名稱、代號，或由上往下數的序號（1 = 最上層）。flatten 與 order 不需要 |
| `value` | any |  | rename：新名稱；opacity：0 到 1（或 0 到 100 的百分比）；order：由下到上的圖層代號清單；props：{x, y, w, h, rot, opacity, visible, locked, name} 中要改的項目 |

### 6.9 歷史

#### `undo`：復原（立即）

回到上一步。

沒有參數。

#### `redo`：重做（立即）

重做剛剛復原的那一步。

沒有參數。

### 6.10 生圖

#### `generate`：生成圖片（排隊）

用文字描述生成一張新的圖，之後可以接著用其他操作修改。生成後會用 OCR 讀出圖裡的字，寫錯的字可以再用「改字」修正。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `prompt` | str |  | 畫面描述，中英文皆可。要出現在圖上的字請用引號括起來。例：一隻戴著紅圍巾的柴犬坐在雪地裡，電影感光線、a bubble tea cup with the word "BOBA" on the label, studio product photo |
| `ratio` | str | `1:1` | 畫面比例。可選：`1:1`、`4:5`、`3:4`、`2:3`、`9:16`、`4:3`、`3:2`、`16:9` |
| `engine` | str | `klein` | klein：速度快、聽得懂複雜指令（預設）；zimage：照片質感較強。可選：`klein`、`zimage` |
| `new_project` | bool | `true` | true：結果另開一個新專案（目前的畫布不動）；false：放進目前畫布成為最上層的新圖層。畫布是空的時候一律直接放進來 |
| `replace` | bool | `false` | true：新圖取代目前畫布上的所有圖層，畫布改成新圖的大小（對結果不滿意、想重來一張時用；可用復原回到上一張）。優先於 new_project |

### 6.11 生成

#### `blockout`：白模轉寫實（排隊）

把白模、灰階 3D 草稿或線稿變成寫實畫面：構圖與每個物體的位置不變，只換上材質與光線。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `prompt` | str |  | 想要的樣子，例如「台南老街的木造茶攤車，紅燈籠，傍晚暖光」。不給則直接渲染成寫實照片 |
| `strength` | float | `0.85` | 貼合原構圖的程度，0.5（自由）到 1.0（嚴格） |
| `mode` | str | `depth` | depth：依遠近深度（白模、3D 草稿）；canny：依線條（線稿、草圖）。可選：`depth`、`canny` |
| `layer` | str |  | 圖層：代號、名稱，或由上往下數的序號（1 = 最上層）。不給則自動判斷 |

#### `consistent`：角色／商品一致（排隊）

讓目前畫面裡的角色或商品出現在新的場景：長相、配色、畫風保持一致。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `prompt` | str |  | 新的場景與動作，例如「在騎樓下的板凳上打盹」「放在竹編托盤上，窗邊晨光」 |
| `subject` | str |  | 主角是什麼，例如「橘貓」「茶葉罐」。不給則指畫面的主體 |
| `ratio` | str |  | 畫面比例。不給則和目前畫布相同。可選：`1:1`、`4:5`、`3:4`、`2:3`、`9:16`、`4:3`、`3:2`、`16:9` |
| `new_project` | bool | `true` | true：結果另開一個新專案（目前的畫布不動）；false：放進目前畫布成為最上層的新圖層。畫布是空的時候一律直接放進來 |
| `layer` | str |  | 圖層：代號、名稱，或由上往下數的序號（1 = 最上層）。不給則自動判斷 |

#### `brand`：品牌套件（排隊）

依品牌名稱與簡述，一次做出海報、專輯封面、社群圖三件素材：共用色票、字型與畫風，標題是可編輯的文字層。各自存成一個專案。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `name` | str |  | 品牌或活動名稱 |
| `brief` | str |  | 品牌簡述：做什麼的、想要的感覺。例：台南老屋茶館，懷舊、手作感、青綠配磚紅 |
| `palette` | list |  | 指定色票（色碼清單，例如 ["#1F3A2E", "#E8DCC2"]）。不給則由 AI 配色 |
| `font` | str |  | 標題字型名稱。不給則依風格自動選 |

#### `comic`：漫畫（排隊）

把一段筆記或故事畫成多格漫畫：每格一張圖、同一組角色，對白與旁白是可編輯的文字層（中文不會寫錯）。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `notes` | str |  | 故事或筆記內容 |
| `panels` | int | `4` | 格數，1 到 8 |
| `style` | str |  | 畫風，例如「日系黑白漫畫」「美式彩色漫畫」「可愛四格」。不給則自動決定 |

### 6.12 貼紙

#### `sticker_make`：製作貼紙（排隊）

把主體做成模切貼紙：自動去背、加上外框與影子。有選取範圍就用選取的東西，否則自動找主體。做好後可以做實物模擬或匯出。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `border` | float | `0.035` | 外框寬度：小於 1 是長邊的比例（0.035 = 3.5%），大於等於 1 是像素 |
| `color` | str | `#FFFFFF` | 外框顏色的色碼 |
| `shadow` | bool | `true` | 是否加上柔和的影子 |
| `as_layer` | bool | `false` | 是否把貼紙放進畫布成為新圖層 |
| `layer` | str |  | 圖層：代號、名稱，或由上往下數的序號（1 = 最上層）。不給則自動判斷 |
| `target` | str |  | 要處理的東西（文字描述，例如「花瓶」「the red car」）。有給就先自動選取它；不給則使用目前的選取範圍 |

#### `sticker_mockup`：貼紙實物模擬（排隊）

把貼紙貼到實物上看效果（AI 合成的照片，圖案可能有細微差異）。還沒做貼紙時會先自動製作。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `surface` | str | `安全帽` | 貼在哪裡。可用清單裡的名稱，或自己描述（例如「吉他琴身」）。例：安全帽、水壺、行李箱、筆記本、手機殼、滑板 |
| `new_project` | bool | `true` | true：結果另開一個新專案（目前的畫布不動）；false：放進目前畫布成為最上層的新圖層。畫布是空的時候一律直接放進來 |

#### `sticker_export`：匯出貼紙（排隊）

把貼紙存成檔案：透明 PNG、含刀線（CutContour）的 SVG，或排滿一張紙的列印檔（PNG 與 PDF）。還沒做貼紙時會先自動製作。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `kind` | str | `png` | png 透明去背圖；svg 向量檔含刀線；sheet 列印排版。可選：`png`、`svg`、`sheet` |
| `paper` | str | `A4` | 紙張（sheet 用）。可選：`A4`、`A5`、`A6`、`Letter`、`4x6 吋` |
| `width_mm` | float | `60.0` | 每張貼紙的寬度，公釐（sheet 用） |
| `dpi` | int | `300` | 列印解析度（sheet 用） |
| `gap_mm` | float | `4.0` | 貼紙間距，公釐（sheet 用） |
| `cut_line` | bool | `true` | 是否印出洋紅色刀線（sheet 用） |

### 6.13 匯出

#### `export`：匯出（排隊）

把作品存成檔案：平面圖（png／jpg／webp）、分層檔（zip／ora／psd）、向量檔（svg）、視差動態影片（mp4）。檔案存在 PeelStudio 的 exports 資料夾。

| 參數 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `format` | str | `png` | 檔案格式。可選：`png`、`jpg`、`webp`、`zip`、`ora`、`psd`、`svg`、`mp4` |
| `long_side` | int |  | 平面圖的長邊像素上限。不給則為畫布原尺寸 |
| `raster` | str | `embed` | svg 用：embed 點陣圖層原樣嵌入；trace 描成色塊向量（可無限放大，漸層會變成色階）。可選：`embed`、`trace` |
| `colors` | int | `16` | svg trace 用：色塊顏色數，4 到 32 |
| `text` | str | `real` | svg 用：real 文字層輸出成可編輯文字（開啟的電腦要有同一個字型）；outline 轉成外框。可選：`real`、`outline` |
| `seconds` | float | `6.0` | mp4 用：影片長度（秒） |
| `amount` | float | `0.03` | mp4 用：視差位移幅度，0.01 到 0.08 |

## 7. 匯出檔與字型

| 方法與路徑 | 說明 |
|---|---|
| `GET /api/exports` | `{folder, files: [{name, path, size, modified, url}]}`：匯出資料夾與最新的檔案（最多 300 個） |
| `GET /api/exports/{name}?inline=1` | 下載（或直接顯示）一個匯出檔 |
| `POST /api/reveal` | 本文 `{path}`，在使用者螢幕的檔案總管顯示該檔案；不給 `path` 則開啟匯出資料夾。只接受 PeelStudio、匯出資料夾與課堂作品資料夾內的路徑 |
| `GET /api/fonts` | `{fonts}`：這台電腦可用的字型（文字操作的 `font` 參數用其中的名稱） |
| `POST /api/fonts/refresh` | 重新掃描字型（把字型檔放進 `fonts/` 後呼叫） |
| `GET /api/fonts/sample?key=&text=` | 某個字型的預覽圖（PNG） |

## 8. 課堂分享（老師端）

開啟後，PeelStudio 會啟動自己的 Cloudflare 通道程式，把學員埠 7412 公開到外面；關閉後通道程式結束，外面連不上。
`config.json` 有 `tunnel` 設定時用專屬的具名通道，網址固定（回應的 `fixed` 為 true）；沒有時用臨時通道，網址每次不同（`https://….trycloudflare.com`）。
每次開啟都會產生新的 6 位數課堂代碼（`code`），學員加入時要輸入；`link` 是帶著代碼的網址，QR 碼編的就是它。
**開啟等於讓外面的人使用這台電腦，Claude 呼叫前必須先取得使用者同意。**

| 方法與路徑 | 說明 |
|---|---|
| `GET /api/classroom` | `{status, url, code, link, fixed, error, warning, note, since, port, local_url, local_link, max_students, students, queue, folders}`。`status` 為 `off`、`starting`、`on`、`closing`、`error` |
| `POST /api/classroom/open` | 開始開啟，立刻回狀態（`starting`）；之後輪詢 `GET /api/classroom` 直到 `on`。Cloudflare 暫時拒絕時會自動重試（最久約 3 分鐘），`note` 是倒數說明 |
| `POST /api/classroom/close` | 關閉：取消學員的工作、結束通道、清掉學員的暫存專案 |
| `GET /api/classroom/qr.png` | 學員網址的 QR 碼 |
| `GET /api/classroom/folders` | `{exports_dir, gallery_dir, exports_default, gallery_default}` |
| `PUT /api/classroom/folders` | 本文 `{exports_dir, gallery_dir}`（完整路徑，留空 = 預設資料夾），設定匯出資料夾與學員作品資料夾 |
| `POST /api/classroom/reveal` | 在檔案總管開啟學員作品資料夾 |

學員端（7412）的規則：以暱稱加課堂代碼加入（同一來源 60 秒內輸錯 10 次要等一分鐘）、只看得到自己的專案、每人同時最多 2 個排隊工作、看不到模型與工作流名稱、不能改設定。學員的文字與提示詞不寫入這台電腦的檔案；學員做出的圖片另存在學員作品資料夾。學員端的 API 說明由 `GET /api/classroom/guide`（學員埠）提供，不在這份文件範圍內。

## 9. 用戶端對照（`tools/peel_client.py`）

```python
import sys; sys.path.insert(0, r"<PeelStudio 資料夾>\tools")
from peel_client import Peel, PeelError
peel = Peel()
```

| 方法 | 對應 |
|---|---|
| `ping()`、`status(fresh)`、`ops()`、`meta()`、`start_comfy()` | 第 3 節 |
| `projects()`、`create(name, width, height)`、`upload(path, name)`、`add_image(pid, path, name, x, y, w, h, trim)`、`project(pid)`、`rename(pid, name)`、`delete_project(pid)`、`history(pid, cursor)` | 第 4 節 |
| `render(pid, out, long, bg, layer)`、`selection(pid, out)` | 存成檔案，回路徑 |
| `run(pid, op, **參數)` | 5.1 節。送出後等到結束，回 `result`；失敗丟 `PeelError`。`wait=False` 只送出，回工作 |
| `jobs()`、`job(jid)`、`wait(jid, timeout)`、`cancel(jid)` | 5.2 節 |
| `chat(pid, text, layer)`、`chat_history(pid)`、`chat_clear(pid)` | 5.3 節 |
| `relight_preview(pid, out, long, **參數)` | 5.4 節 |
| `exports()`、`reveal(path)`、`fonts()` | 第 7 節 |
| `settings()`、`set_settings(**欄位)`、`test_settings(**欄位)` | 第 3 節 |
| `classroom()`、`classroom_open()`、`classroom_close()`、`folders(exports_dir, gallery_dir)` | 第 8 節 |
| `get(path)`、`post(path, body)`、`put(path, body)`、`delete(path)` | 沒有包裝到的路徑直接呼叫 |

命令列：`status`、`ops [名稱]`、`projects`、`upload <圖片檔> [名稱]`、`run <專案代號> <操作> [名稱=值 ...]`、`chat <專案代號> "要做的事"`、`render <專案代號> <存檔名> [長邊像素]`。`status` 的結束代碼 0 表示繪圖引擎就緒。

## 10. 限制

- 花時間的操作一次只跑一個（顯示卡 6 GB），其餘排隊。
- 沒有帳號：管理埠只認本機連線與 `X-Peel` 標頭。
- 繪圖引擎寫不好中文字：畫面上的中文一律用文字操作（`text_replace` 的 `font` 模式、`text_add`、`translate`）以真實字型排版。
- `text_replace` 的 `font` 模式是平面排版，不會跟著曲面彎曲；`scene` 模式會，但只適用英文與數字。
- 拆圖層預設用 Klein 補背景（連影子一起清），補完被擋住的物件、去背補完主體也要 ComfyUI（Klein），每次約 1 分鐘；ComfyUI 沒開時改用 LaMa 補背景（會留下影子），被擋住的部分保留看得到的樣子。逐件剝離一張圖要數分鐘。
- 指令修改時 Klein 常連周圍一起重畫：保護範圍 `auto` 只收新東西本身（SAM 在結果圖上找出來）和它旁邊一圈，不會貼上一整塊方框；拆圖層移除物件時偶爾留下較長的投影。
- 8K 是放大而不是原生 8K 生成。
- `svg` 的 `trace` 會把漸層變成色階；`real` 文字需要開啟的電腦有同一個字型。
- AI 助理的表現取決於設定的 LLM 是否照格式回答、能不能看圖。
- 課堂分享用的是 Cloudflare 臨時通道：網址每次不同，短時間內重複開啟可能被拒絕一兩分鐘。
