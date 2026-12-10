"""Write docs/API.md: the hand-written parts below plus the operation tables read from the running PeelStudio
(GET /api/ops), so the reference cannot drift from the code.

    python tools/build_api_doc.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from peel_client import Peel  # noqa: E402

HEAD = """# PeelStudio API

PeelStudio 是本機的圖片分層與編輯工具：介面跑在瀏覽器，後端是 FastAPI，繪圖交給這台電腦的 ComfyUI，文字理解交給設定裡的 LLM。
介面上的每一個動作都走這份 API，所以 Claude 能做到的事和使用者在畫面上能做到的一樣多。

這份文件由 `tools/build_api_doc.py` 產生（版本 {version}，build {build}）。第 6 節的操作表直接讀自 `GET /api/ops`，改了程式後重跑一次即可更新。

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
| 錯誤格式 | `{{"error": "給人看的原因", "status": 400}}`，HTTP 狀態碼相同 |
| 座標 | 畫布像素，左上角是 (0, 0) |

沒有帳號與登入：能連到本機 7411 的程式都能操作，所以它不對外開放。對外只有「課堂分享」的學員埠 7412（第 8 節），權限另外限制。

### 1.1 啟動方式

- 使用者：雙擊 `start.bat`（開瀏覽器），`stop.bat` 關閉。
- Claude：`python tools/peel_client.py status`，沒開時用 `launcher.py --no-window` 背景啟動，不開瀏覽器。
- 啟動後第一次使用繪圖功能前，`GET /api/ping` 的 `comfy` 要是 `true`；是 `false` 時呼叫 `POST /api/comfy/start`（透過使用者自己的啟動腳本開 ComfyUI，約 1 到 5 分鐘），再輪詢 `GET /api/status?fresh=1`。

## 2. 資料結構

### 2.1 專案（`GET /api/p/{{pid}}`）

| 欄位 | 說明 |
|---|---|
| `id`、`name`、`width`、`height`、`created` | 專案代號、名稱、畫布像素尺寸、建立時間 |
| `layers` | 圖層清單，**由下到上**（最後一個是最上層） |
| `history`、`cursor` | 歷史紀錄 `[{{label, time}}]`（每做一步多一筆），與目前所在位置（0 = 最早） |
| `selection` | `{{active, v}}`：`active` 表示目前有沒有選取範圍，`v` 是版本號（變了就代表選取改過） |
| `brand` | 品牌套件（名稱、色票、字型），沒有時是 `null` |
| `sticker` | 最近一次製作貼紙的版本號，沒有做過時是 `null` |

### 2.2 圖層

| 欄位 | 說明 |
|---|---|
| `id`、`name` | 代號與名稱。操作的 `layer` 參數可以給代號、名稱，或由上往下數的序號（1 = 最上層） |
| `kind` | `image` 點陣圖層、`text` 可編輯文字層 |
| `asset` | 圖層圖片的代號，`GET /api/p/{{pid}}/asset/{{asset}}` 取得 PNG |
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
| `GET /api/ping` | `{{ok, app, role, version, build, busy, classroom, comfy, llm, comfy_starting}}`。`comfy`、`llm` 表示繪圖引擎與 LLM 是否就緒 |
| `GET /api/status?fresh=1` | `{{comfy, llm, comfy_starting, lights, jobs, version}}`。`fresh=1` 重新偵測而不用快取 |
| `POST /api/comfy/start` | 啟動 ComfyUI（已在線上時直接回報） |
| `GET /api/ops` | 全部操作與參數（第 6 節的來源） |
| `GET /api/meta` | 介面用的選項：`engines`、`fills`、`materials`、`ratios`、`tiers`、`relight`、`sticker`、`formats`、`layer_actions`、`exports_dir`、`max_side` |
| `GET /api/settings` | `{{base_url, model, key_set, key_hint}}`。**API Key 本身不會回傳**，只回是否已設定與遮蔽後的提示 |
| `POST /api/settings` | 本文 `{{base_url, api_key, model}}`。`api_key` 留空表示沿用已存的金鑰；換 `base_url` 時必須一起給新金鑰 |
| `POST /api/settings/test` | 同樣的本文，測試連線、文字回應與看圖能力，回 `{{ok, vision, listed, models, message}}`，不儲存 |
| `POST /api/settings/models` | 同樣的本文，回 `{{models}}` |

## 4. 專案與圖片

| 方法與路徑 | 說明 |
|---|---|
| `GET /api/projects` | `{{projects: [{{id, name, width, height, created, modified, layers}}]}}`，`layers` 是圖層數 |
| `POST /api/projects` | 本文 `{{name, width, height}}`，建立空白畫布（16 到 8192 像素），回 `{{project}}` |
| `POST /api/projects/upload?name=` | 本文是圖片檔位元組，圖片成為新專案，回 `{{project, note}}`（圖片太大被縮小時 `note` 會說明） |
| `GET /api/p/{{pid}}` | 專案（2.1 節） |
| `PUT /api/p/{{pid}}` | 本文 `{{name}}`，改名 |
| `DELETE /api/p/{{pid}}` | 刪除專案（無法復原，先問使用者） |
| `POST /api/p/{{pid}}/upload?name=` | 本文是圖片檔位元組，加成最上層的新圖層，回 `{{layer, note, message}}` |
| `GET /api/p/{{pid}}/render?long=&bg=&layer=&fmt=` | 目前畫面的圖片。`long` 長邊像素（0 = 原尺寸）；`bg` 為 `white`、`none`（透明）或 `#RRGGBB`；`layer` 只輸出該圖層；`fmt` 為 `png` 或 `jpg` |
| `GET /api/p/{{pid}}/thumb` | 縮圖（JPEG） |
| `GET /api/p/{{pid}}/asset/{{aid}}` | 單一圖層的原始 PNG |
| `GET /api/p/{{pid}}/selection.png` | 選取範圍遮罩（白 = 選取），沒有選取時 404 |
| `POST /api/p/{{pid}}/history` | 本文 `{{cursor}}`，跳到歷史紀錄的某一步，回專案 |

Claude 看不到使用者的螢幕：每做完一步，用 `render` 存成檔案再讀圖確認結果。

## 5. 執行操作

### 5.1 單一操作

`POST /api/p/{{pid}}/run/{{操作名稱}}?wait=&timeout=`，本文是該操作的參數（JSON 物件，全部可省略的就給 `{{}}`）。

- 參數不合規定（名稱不存在、型別不對、不在可選值內）會立刻回 400，不會進佇列。
- 標示「立即」的操作預設等到做完才回應，回完成的工作（2.3 節）。
- 標示「排隊」的操作預設立刻回 `queued` 的工作；加 `?wait=1` 則等到結束，`timeout`（秒，預設 600）到了還沒結束回 HTTP 202 與當下的工作。
- 等待時失敗回 400 或 500（本文多一個 `job`），被取消回 409。

### 5.2 工作

| 方法與路徑 | 說明 |
|---|---|
| `GET /api/jobs` | `{{jobs}}`：排隊中與執行中的工作，依執行順序 |
| `GET /api/jobs/{{jid}}?wait=1&timeout=20` | 單一工作；`wait=1` 會等到它結束或逾時才回應（長輪詢） |
| `POST /api/jobs/{{jid}}/cancel` | 取消。執行中的繪圖工作會一併從 ComfyUI 停掉 |

同一個專案的工作不會重疊也不會插隊；立即操作只會越過**其他專案**的長工作。

### 5.3 AI 助理（用一句話修圖）

| 方法與路徑 | 說明 |
|---|---|
| `POST /api/p/{{pid}}/chat?wait=&timeout=` | 本文 `{{text, layer}}`（`layer` 可省略）。回工作；完成後 `result` 是 `{{reply, actions: [{{op, params, title, ok, message}}]}}` |
| `GET /api/p/{{pid}}/chat` | `{{messages}}`：這個專案的對話紀錄 |
| `DELETE /api/p/{{pid}}/chat` | 清除對話 |

助理由設定裡的 LLM 把一句話拆成第 6 節的操作並依序執行。Claude 自己能判斷要哪個操作時，直接呼叫 5.1 比較快也比較準；助理適合「我不確定該用哪個操作」的時候。

### 5.4 打光預覽與貼紙預覽

| 方法與路徑 | 說明 |
|---|---|
| `POST /api/p/{{pid}}/relight/preview?long=1024` | 本文與 `relight` 操作相同，回 JPEG，不改動專案。標頭 `X-Peel-AI-Missing: 1` 表示指定的 AI 氣氛還沒算好（先跑 `relight_prepare`） |
| `GET /api/p/{{pid}}/cache/sticker.png` | 最近一次 `sticker_make` 的結果 |

## 6. 操作一覽

共 {count} 個操作。「立即」約 1 秒內完成；「排隊」要等繪圖引擎或 LLM。`layer` 與 `target` 兩個參數在很多操作都有：

- `layer`：要處理的圖層（代號、名稱或由上往下的序號）。不給時自動判斷。
- `target`：用文字描述要處理的東西（例如「花瓶」），會先自動選取它；不給則使用目前的選取範圍。

實測耗時（RTX 4050 Laptop 6 GB，供估計等待時間）：文字生圖 18 到 39 秒、指令修改 40 到 80 秒（保護範圍「自動」會多跑一次 SAM 找出新物件）、換材質 36 到 49 秒、拆圖層快速模式約 3 分鐘（Klein 補背景；沒有 ComfyUI 改用 LaMa 約 35 秒）、逐件剝離一張客廳約 8 分鐘、去背 1 到 3 秒、提升畫質 2K／4K 約 16 秒、8K 約 39 秒、分塊重繪約 5 分鐘、打光 1 到 2 秒、AI 助理一輪 15 到 126 秒。
"""

TAIL = """
## 7. 匯出檔與字型

| 方法與路徑 | 說明 |
|---|---|
| `GET /api/exports` | `{{folder, files: [{{name, path, size, modified, url}}]}}`：匯出資料夾與最新的檔案（最多 300 個） |
| `GET /api/exports/{{name}}?inline=1` | 下載（或直接顯示）一個匯出檔 |
| `POST /api/reveal` | 本文 `{{path}}`，在使用者螢幕的檔案總管顯示該檔案；不給 `path` 則開啟匯出資料夾。只接受 PeelStudio、匯出資料夾與課堂作品資料夾內的路徑 |
| `GET /api/fonts` | `{{fonts}}`：這台電腦可用的字型（文字操作的 `font` 參數用其中的名稱） |
| `POST /api/fonts/refresh` | 重新掃描字型（把字型檔放進 `fonts/` 後呼叫） |
| `GET /api/fonts/sample?key=&text=` | 某個字型的預覽圖（PNG） |

## 8. 課堂分享（老師端）

開啟後，PeelStudio 會啟動自己的 Cloudflare 通道程式，把學員埠 7412 公開到外面；關閉後通道程式結束，外面連不上。
`config.json` 有 `tunnel` 設定時用專屬的具名通道，網址固定（回應的 `fixed` 為 true）；沒有時用臨時通道，網址每次不同（`https://….trycloudflare.com`）。
每次開啟都會產生新的 6 位數課堂代碼（`code`），學員加入時要輸入；`link` 是帶著代碼的網址，QR 碼編的就是它。
**開啟等於讓外面的人使用這台電腦，Claude 呼叫前必須先取得使用者同意。**

| 方法與路徑 | 說明 |
|---|---|
| `GET /api/classroom` | `{{status, url, code, link, fixed, error, warning, note, since, port, local_url, local_link, max_students, students, queue, folders}}`。`status` 為 `off`、`starting`、`on`、`closing`、`error` |
| `POST /api/classroom/open` | 開始開啟，立刻回狀態（`starting`）；之後輪詢 `GET /api/classroom` 直到 `on`。Cloudflare 暫時拒絕時會自動重試（最久約 3 分鐘），`note` 是倒數說明 |
| `POST /api/classroom/close` | 關閉：取消學員的工作、結束通道、清掉學員的暫存專案 |
| `GET /api/classroom/qr.png` | 學員網址的 QR 碼 |
| `GET /api/classroom/folders` | `{{exports_dir, gallery_dir, exports_default, gallery_default}}` |
| `PUT /api/classroom/folders` | 本文 `{{exports_dir, gallery_dir}}`（完整路徑，留空 = 預設資料夾），設定匯出資料夾與學員作品資料夾 |
| `POST /api/classroom/reveal` | 在檔案總管開啟學員作品資料夾 |

學員端（7412）的規則：以暱稱加課堂代碼加入（同一來源 60 秒內輸錯 10 次要等一分鐘）、只看得到自己的專案、每人同時最多 2 個排隊工作、看不到模型與工作流名稱、不能改設定。學員的文字與提示詞不寫入這台電腦的檔案；學員做出的圖片另存在學員作品資料夾。學員端的 API 說明由 `GET /api/classroom/guide`（學員埠）提供，不在這份文件範圍內。

## 9. 用戶端對照（`tools/peel_client.py`）

```python
import sys; sys.path.insert(0, r"<PeelStudio 資料夾>\\tools")
from peel_client import Peel, PeelError
peel = Peel()
```

| 方法 | 對應 |
|---|---|
| `ping()`、`status(fresh)`、`ops()`、`meta()`、`start_comfy()` | 第 3 節 |
| `projects()`、`create(name, width, height)`、`upload(path, name)`、`add_image(pid, path, name)`、`project(pid)`、`rename(pid, name)`、`delete_project(pid)`、`history(pid, cursor)` | 第 4 節 |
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
"""


def _cell(text) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _default(q: dict) -> str:
    v = q.get("default")
    return "" if v is None else f"`{str(v).lower() if isinstance(v, bool) else v}`"


def _param_row(q: dict) -> str:
    notes = [q["desc"]]
    if q.get("choices"):
        notes.append("可選：" + "、".join(f"`{c}`" for c in q["choices"]))
    if q.get("examples"):
        notes.append("例：" + "、".join(str(e) for e in q["examples"][:6]))
    return f"| `{q['name']}` | {q['type']} | {_default(q)} | {_cell('。'.join(notes))} |"


def operations(ops: list[dict]) -> str:
    out, groups = [], {}
    for spec in ops:
        groups.setdefault(spec["group"], []).append(spec)
    out.append("| 分類 | 操作 |\n|---|---|")
    out += [f"| {g} | {'、'.join(f'`{s['name']}` {s['title']}' for s in specs)} |" for g, specs in groups.items()]
    for n, (group, specs) in enumerate(groups.items(), 1):
        out.append(f"\n### 6.{n} {group}")
        for spec in specs:
            tags = ["立即" if spec["light"] else "排隊"] + ([] if spec["chat"] else ["AI 助理不會用到"])
            out.append(f"\n#### `{spec['name']}`：{spec['title']}（{'，'.join(tags)}）\n\n{spec['desc']}\n")
            if spec["params"]:
                out.append("| 參數 | 型別 | 預設 | 說明 |\n|---|---|---|---|")
                out += [_param_row(q) for q in spec["params"]]
            else:
                out.append("沒有參數。")
    return "\n".join(out) + "\n"


def main() -> int:
    peel = Peel()
    pong, ops = peel.ping(), peel.ops()
    text = HEAD.format(version=pong["version"], build=pong["build"], count=len(ops)) + "\n" + operations(ops) + TAIL.format()
    out = peel.root / "docs" / "API.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text(text, encoding="utf-8", newline="\n")
    print(f"{out}  {len(text.splitlines())} lines, {len(ops)} operations")
    return 0


if __name__ == "__main__":
    sys.exit(main())
