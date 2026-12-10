"""The classroom API guide: what a student's Claude Code (or any HTTP client) reads to drive the teacher's
PeelStudio through the classroom link. Built from the student catalogue, so it names purposes, never models."""
from __future__ import annotations

from . import classroom, ops, privacy, store

HEAD = """# PeelStudio 課堂版 API 使用說明

這份說明給學員電腦上的 Claude Code（或任何會發 HTTP 請求的程式）閱讀。照著做，就能從學員的電腦操作老師這台 PeelStudio：
上傳圖片、拆圖層、去背、改字、換材質、打光、放大、生成、做貼紙、匯出。所有運算都在老師的電腦上進行，並與全班一起排隊。

## 連線規則

- 位址：`{base}`（老師開啟課堂分享時才連得上；權杖與課堂代碼每堂課不同）
- 每個請求都要帶標頭 `X-Peel-Student: <權杖>`（權杖的取得方式見下一節）
- 會寫入的請求（POST、PUT、DELETE）另外要帶標頭 `X-Peel: 1`
- 請求與回應的內容都是 UTF-8 的 JSON；上傳圖片時，內容是圖片檔的原始位元組
- 失敗時回應 `{{"error": "原因", "status": 狀態碼}}`：401 = 還沒加入課堂、404 = 不是你的專案或工作、429 = 你排隊中的工作已達上限

## 取得權杖

- 已經在瀏覽器加入課堂：按頁面上方的「用 Claude Code 操作」，視窗裡有你的權杖
- 還沒加入：`POST /api/classroom/join`，內容 `{{"name": "你的暱稱", "code": "課堂代碼"}}`，回應裡的 `token` 就是權杖。
  課堂代碼是老師畫面上的 6 位數，每堂課不同；錯太多次要等一分鐘

權杖等於你在這堂課的身分，請不要貼到公開的地方。

## 基本流程

1. 建立專案（擇一）
   - 上傳圖片：`POST /api/projects/upload?name=專案名稱`，內容是 PNG、JPG 或 WebP 的原始位元組（上限 {upload} MB）
   - 空白畫布：`POST /api/projects`，內容 `{{"name": "名稱", "width": 1024, "height": 1024}}`
   - 回應 `{{"project": {{"id": "專案代號", ...}}}}`
2. 執行操作：`POST /api/p/{{專案代號}}/run/{{操作名稱}}`，內容是參數的 JSON（沒有參數就送 `{{}}`）
   - 回應是一個「工作」：`id`、`status`（queued 排隊中、running 執行中、done 完成、error 失敗、cancelled 已取消）、
     `ahead`（前面還有幾個工作）、`progress`（0 到 1）、`message`、`result`、`error`
   - 很快的操作會直接回完成的工作；其餘的先回排隊中的工作。加上 `?wait=1&timeout=600` 可以等到結束才回應
3. 追蹤工作：`GET /api/jobs/{{工作代號}}`（也可以加 `?wait=1&timeout=600`）；取消：`POST /api/jobs/{{工作代號}}/cancel`
4. 看結果
   - 專案內容（圖層清單、尺寸、選取範圍）：`GET /api/p/{{專案代號}}`
   - 目前畫面的圖檔：`GET /api/p/{{專案代號}}/render?long=1600&fmt=png&bg=white`（`bg=none` 是透明背景，`layer=圖層代號` 只取一層）
   - 有些操作會開新專案（生成、漫畫、貼紙示意圖等），新專案代號在工作的 `result.project`
5. 匯出檔案：`POST /api/p/{{專案代號}}/run/export`，內容 `{{"format": "png"}}`；完成後 `result.urls` 是下載連結，用 `GET` 下載
6. 用說的：`POST /api/p/{{專案代號}}/chat`，內容 `{{"text": "把背景換成傍晚的海邊"}}`；工作完成後 `result.reply` 是助理的回覆，
   `result.actions` 是它實際做的操作
7. 排隊看板：`GET /api/classroom/me`，`queue` 是全班的排隊順序，`mine` 為 true 的是你自己的工作

其他：`GET /api/projects` 列出你的專案、`DELETE /api/p/{{專案代號}}` 刪除、`GET /api/ops` 取得機器可讀的操作清單、
`GET /api/fonts` 列出可用字型、`GET /api/exports` 列出你匯出的檔案。

## 課堂限制

- 每人同時最多 {jobs} 個工作在排隊或執行，送太多會收到 429，等一個結束再送
- 每人最多保留 {projects} 個專案；上傳的圖片長邊超過 4096 會先縮小
- 只看得到自己的專案與工作；排隊看板上只會顯示暱稱與操作種類，不會顯示任何人輸入的文字
- 老師關閉課堂分享後，專案、對話與匯出檔都會清除，需要的檔案請先下載

## 現成的小工具

不想自己組請求的話，下載 `{base}/static/peel_class.py`（只用 Python 內建模組）：

```
python peel_class.py join {base} 你的暱稱 課堂代碼   # 或：python peel_class.py use {base} <權杖>
python peel_class.py upload 照片.jpg            # 印出專案代號
python peel_class.py run <專案代號> cutout       # 送出操作並等到完成；參數寫成 名稱=值
python peel_class.py chat <專案代號> "把杯子改成霧面黑"
python peel_class.py queue                      # 看排隊
python peel_class.py projects                   # 列出自己的專案
python peel_class.py save <專案代號> 成品.png    # 下載目前畫面
python peel_class.py get <下載連結> 成品.zip     # 下載匯出的檔案（連結在 export 結果的 urls）
python peel_class.py ops                        # 列出所有操作與參數
```

## 操作清單

參數的型別：str 文字、int 整數、float 小數、bool 是否。標了「可選」的參數只能填列出的值。
"""


def _param(q: dict) -> str:
    bits = [q["type"]]
    if q["default"] is not None:
        bits.append(f"預設 {q['default']}")
    if q["choices"]:
        bits.append("可選 " + " | ".join(map(str, q["choices"])))
    return f"  - `{q['name']}`（{'，'.join(bits)}）：{q['desc']}"


def text(base: str) -> str:
    out = [HEAD.format(base=base, upload=classroom.MAX_UPLOAD // (1024 * 1024), jobs=classroom.MAX_JOBS,
                       projects=store.MAX_PRIVATE)]
    group = None
    for spec in privacy.catalogue(ops.catalogue()):
        if spec["group"] != group:
            group = spec["group"]
            out.append(f"\n### {group or '其他'}\n")
        out.append(f"- **`{spec['name']}`**（{spec['title']}）：{spec['desc']}")
        out += [_param(q) for q in spec["params"]]
    return "\n".join(out) + "\n"
