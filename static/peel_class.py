"""PeelStudio classroom helper: drive the teacher's PeelStudio from your own computer.

Python standard library only. The address and your token are kept in peel_class.json beside this file.

  python peel_class.py join <課堂網址> <暱稱> <課堂代碼>   加入課堂（或：use <課堂網址> <權杖>）
  python peel_class.py upload <圖片檔> [名稱]      上傳圖片，印出專案代號
  python peel_class.py run <專案代號> <操作> [名稱=值 ...]   送出操作並等到完成
  python peel_class.py chat <專案代號> "要做的事"  用說的
  python peel_class.py queue                       看全班排隊
  python peel_class.py projects                    列出自己的專案
  python peel_class.py save <專案代號> <存檔名> [背景]   下載目前畫面（背景：white、none 或 #RRGGBB）
  python peel_class.py get <下載連結> <存檔名>     下載匯出的檔案（連結在 export 結果的 urls）
  python peel_class.py ops                         列出所有操作與參數
"""
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HOME = Path(__file__).with_name("peel_class.json")
OVER = ("done", "error", "cancelled")
WORDS = {"queued": "排隊中", "running": "執行中", "done": "完成", "error": "失敗", "cancelled": "已取消"}


def stop(message: str):
    print(message, file=sys.stderr)
    sys.exit(1)


def room() -> dict:
    if not HOME.is_file():
        stop("還沒加入課堂：先執行 python peel_class.py join <課堂網址> <暱稱> <課堂代碼>")
    return json.loads(HOME.read_text(encoding="utf-8"))


def call(method: str, path: str, body=None, raw: bool = False, at: dict | None = None):
    """One request -> the parsed JSON answer (raw=True: the bytes). Problems end the program with their reason."""
    at = at or room()
    headers = {"User-Agent": "peel-class/1", "X-Peel": "1"}
    if at.get("token"):
        headers["X-Peel-Student"] = at["token"]
    data = body
    if body is not None and not isinstance(body, bytes):
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(at["base"] + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=120) as answer:
            got = answer.read()
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        try:
            reason = json.loads(text).get("error") or text
        except ValueError:
            reason = text[:200]
        stop(f"失敗（{e.code}）：{reason}")
    except (urllib.error.URLError, TimeoutError) as e:
        stop(f"連不上課堂（老師可能已經關閉課堂分享）：{e}")
    return got if raw else json.loads(got)


def value(text: str):
    try:
        return json.loads(text)
    except ValueError:
        return text


def follow(job: dict) -> dict:
    """Wait for a job, printing its place in the queue and its progress as they change."""
    said = None
    while True:
        line = WORDS.get(job["status"], job["status"])
        if job["status"] == "queued":
            line += f"，前面還有 {job.get('ahead', 0)} 個工作"
        elif job["status"] == "running":
            line += f" {round(job.get('progress', 0) * 100)}% {job.get('message') or ''}"
        if line != said:
            print(line, flush=True)
            said = line
        if job["status"] in OVER:
            return job
        time.sleep(1)
        job = call("GET", f"/api/jobs/{job['id']}?wait=1&timeout=20")


def finish(job: dict) -> dict:
    job = follow(job)
    if job["status"] != "done":
        stop(job.get("error") or "工作沒有完成")
    return job.get("result") or {}


def show(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: list[str]) -> None:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return
    cmd, rest = argv[0], argv[1:]
    if cmd == "join" and len(rest) == 2:
        stop("加入課堂要帶課堂代碼（在老師的畫面上）：python peel_class.py join <課堂網址> <暱稱> <課堂代碼>")
    if (cmd, len(rest)) in (("join", 3), ("use", 2)):
        at = {"base": rest[0].split("?")[0].rstrip("/"), "token": "" if cmd == "join" else rest[1]}
        if cmd == "join":
            at["token"] = call("POST", "/api/classroom/join", {"name": rest[1], "code": rest[2]}, at=at)["token"]
        me = call("GET", "/api/classroom/me", at=at)
        HOME.write_text(json.dumps(at, ensure_ascii=False), encoding="utf-8")
        print(f"已加入課堂，暱稱：{me['name']}")
    elif cmd == "upload" and rest:
        path = Path(rest[0])
        name = urllib.parse.quote(rest[1] if len(rest) > 1 else path.stem)
        got = call("POST", f"/api/projects/upload?name={name}", path.read_bytes())
        print(got["project"]["id"])
    elif cmd == "run" and len(rest) >= 2:
        bad = [a for a in rest[2:] if "=" not in a]
        if bad:
            stop(f"參數要寫成 名稱=值：{bad[0]}")
        params = {k: value(v) for k, v in (a.split("=", 1) for a in rest[2:])}
        show(finish(call("POST", f"/api/p/{rest[0]}/run/{rest[1]}", params)))
    elif cmd == "chat" and len(rest) >= 2:
        result = finish(call("POST", f"/api/p/{rest[0]}/chat", {"text": " ".join(rest[1:])}))
        print(result.get("reply") or "")
        for act in result.get("actions") or []:
            print(f"- {act.get('title')}：{'完成' if act.get('ok') else '沒有完成'} {act.get('message') or ''}")
    elif cmd == "queue":
        rows = call("GET", "/api/classroom/me")["queue"]
        for r in rows:
            print(f"{r['position']:>2}. {r['who']}  {r['title']}  {WORDS.get(r['status'], r['status'])}"
                  f"{'  ← 你的' if r.get('mine') else ''}")
        if not rows:
            print("目前沒有人在排隊")
    elif cmd == "projects":
        for p in call("GET", "/api/projects")["projects"]:
            print(f"{p['id']}  {p.get('width')}x{p.get('height')}  {p.get('name')}")
    elif cmd == "save" and len(rest) >= 2:
        fmt = "jpg" if rest[1].lower().endswith((".jpg", ".jpeg")) else "png"
        bg = urllib.parse.quote(rest[2] if len(rest) > 2 else "white")
        Path(rest[1]).write_bytes(call("GET", f"/api/p/{rest[0]}/render?fmt={fmt}&bg={bg}", raw=True))
        print(f"已存成 {rest[1]}")
    elif cmd == "get" and len(rest) == 2:
        Path(rest[1]).write_bytes(call("GET", rest[0], raw=True))
        print(f"已存成 {rest[1]}")
    elif cmd == "ops":
        for spec in call("GET", "/api/ops")["ops"]:
            print(f"{spec['name']}（{spec['title']}）：{spec['desc']}")
            for q in spec["params"]:
                choice = "，可選 " + " | ".join(map(str, q["choices"])) if q.get("choices") else ""
                print(f"    {q['name']}（{q['type']}{choice}）：{q['desc']}")
    else:
        stop("指令或參數不對，用法：\n" + __doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
