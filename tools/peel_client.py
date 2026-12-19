"""Small client for the PeelStudio local HTTP API. Standard library only.

PeelStudio listens on 127.0.0.1 only; its port is `port` in <PeelStudio>/config.json (7411 when absent).
Every write needs the `X-Peel: 1` header. Full reference: docs/API.md (operations: GET /api/ops).

    from peel_client import Peel
    peel = Peel()                                  # starts PeelStudio without a window when it is not running
    p = peel.upload("can.png")                     # -> the new project
    peel.run(p["id"], "cutout")                    # one operation, waits until it is over
    peel.run(p["id"], "edit", prompt="把罐子改成霧面黑")
    peel.render(p["id"], "look.png", long=1024)    # save the picture, then look at it
    print(peel.run(p["id"], "export", format="png")["files"])

Command line (prints JSON or plain lines):

    python tools/peel_client.py status
    python tools/peel_client.py ops [名稱]
    python tools/peel_client.py projects
    python tools/peel_client.py upload <圖片檔> [名稱]
    python tools/peel_client.py run <專案代號> <操作> [名稱=值 ...]
    python tools/peel_client.py chat <專案代號> "要做的事"
    python tools/peel_client.py render <專案代號> <存檔名> [長邊像素]

PeelStudio folder: $PEEL_ROOT, else the folder this file sits in when it is <PeelStudio>/tools, else the default.
"""
from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

OVER = ("done", "error", "cancelled")
WORDS = {"queued": "排隊中", "running": "執行中", "done": "完成", "error": "失敗", "cancelled": "已取消"}


def _default_root() -> Path:
    if os.environ.get("PEEL_ROOT"):
        return Path(os.environ["PEEL_ROOT"])
    here = Path(__file__).resolve().parent.parent
    return here


class PeelError(RuntimeError):
    pass


class Peel:
    def __init__(self, root: Path | str | None = None, start: bool = True):
        self.root = Path(root) if root else _default_root()
        if not (self.root / "app.py").is_file():
            raise PeelError(f"{self.root} 不是 PeelStudio 資料夾，請設定環境變數 PEEL_ROOT")
        try:
            self.port = int(json.loads((self.root / "config.json").read_text(encoding="utf-8")).get("port", 7411))
        except (OSError, ValueError):
            self.port = 7411
        if not self._alive():
            if not start:
                raise PeelError("PeelStudio 沒有在執行")
            self._start()

    # ------------------------------------------------------------ server
    def _alive(self) -> bool:
        try:
            return self._request("GET", "/api/ping", timeout=5).get("app") == "PeelStudio"
        except (OSError, PeelError, ValueError):
            return False

    def _start(self) -> None:
        """Launch PeelStudio without a browser window and wait until it answers."""
        own = self.root / "pythonw_peelstudio.exe"
        pyw = Path(sys.executable).with_name("pythonw.exe")
        exe = own if own.is_file() else pyw if pyw.is_file() else Path(sys.executable)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen([str(exe), str(self.root / "launcher.py"), "--no-window"], cwd=self.root, creationflags=flags,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.monotonic() + 90
        while time.monotonic() < end:
            time.sleep(1)
            if self._alive():
                return
        raise PeelError(f"PeelStudio 90 秒內沒有啟動，請看 {self.root / 'peelstudio.log'}")

    # ------------------------------------------------------------ HTTP
    def _request(self, method: str, path: str, body=None, *, timeout: float = 120, raw: bool = False):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        headers = {"X-Peel": "1"}
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
        finally:
            conn.close()
        if resp.status >= 400:
            try:
                message = json.loads(data).get("error") or data.decode("utf-8", "replace")
            except ValueError:
                message = data.decode("utf-8", "replace")[:300]
            raise PeelError(f"{method} {path} -> {resp.status}：{message}")
        return data if raw else (json.loads(data) if data else None)

    def get(self, path: str, **kw):
        return self._request("GET", path, **kw)

    def post(self, path: str, body=None, **kw):
        return self._request("POST", path, body if body is not None else {}, **kw)

    def put(self, path: str, body: dict):
        return self._request("PUT", path, body)

    def delete(self, path: str):
        return self._request("DELETE", path)

    # ------------------------------------------------------------ what there is
    def ping(self) -> dict:
        """{app, version, build, busy, classroom, comfy (drawing engine ready), llm (chat model ready)}."""
        return self.get("/api/ping")

    def status(self, fresh: bool = False) -> dict:
        return self.get(f"/api/status?fresh={int(fresh)}")

    def ops(self) -> list[dict]:
        """Every operation with its parameters: [{name, title, desc, group, light, params: [{name, type, desc, ...}]}]."""
        return self.get("/api/ops")["ops"]

    def meta(self) -> dict:
        """Choices the interface offers: engines, fills, materials, ratios, tiers, relight presets, formats."""
        return self.get("/api/meta")

    def start_comfy(self) -> dict:
        """Ask PeelStudio to start ComfyUI through the owner's tray script (never the desktop app)."""
        return self.post("/api/comfy/start")

    # ------------------------------------------------------------ projects
    def projects(self) -> list[dict]:
        return self.get("/api/projects")["projects"]

    def create(self, name: str = "未命名", width: int = 1024, height: int = 1024) -> dict:
        """An empty canvas -> the project."""
        return self.post("/api/projects", {"name": name, "width": width, "height": height})["project"]

    def upload(self, path: str | Path, name: str | None = None) -> dict:
        """A picture file becomes a new project -> the project."""
        path = Path(path)
        query = urllib.parse.urlencode({"name": name or path.stem})
        return self._request("POST", f"/api/projects/upload?{query}", path.read_bytes(), timeout=300)["project"]

    def add_image(self, pid: str, path: str | Path, name: str | None = None, x: float | None = None,
                  y: float | None = None, w: float | None = None, h: float | None = None, trim: bool = False) -> dict:
        """A picture file becomes a new layer of the project -> {layer (its id), note, message}.
        x, y: top-left corner in canvas pixels (default: centred); w / h: size (give one to keep the proportions);
        trim: cut the transparent margin first (a cut-out character), so x, y, w, h mean the visible part."""
        path = Path(path)
        place = {k: v for k, v in (("x", x), ("y", y), ("w", w), ("h", h)) if v is not None}
        query = urllib.parse.urlencode({"name": name or path.stem, **place, **({"trim": "true"} if trim else {})})
        return self._request("POST", f"/api/p/{pid}/upload?{query}", path.read_bytes(), timeout=300)

    def project(self, pid: str) -> dict:
        """{id, name, width, height, layers (bottom first), history, cursor, brand, selection, sticker}."""
        return self.get(f"/api/p/{pid}")

    def rename(self, pid: str, name: str) -> dict:
        return self.put(f"/api/p/{pid}", {"name": name})

    def delete_project(self, pid: str) -> dict:
        return self.delete(f"/api/p/{pid}")

    def history(self, pid: str, cursor: int) -> dict:
        """Jump to a place in the history (0 = the earliest) -> the project."""
        return self.post(f"/api/p/{pid}/history", {"cursor": cursor})

    # ------------------------------------------------------------ operations and jobs
    def run(self, pid: str, op: str, *, wait: bool = True, timeout: float = 3600, quiet: bool = True, **params) -> dict:
        """One operation of GET /api/ops. With wait: its result (PeelError when it fails); else the queued job.
        Every result has `message`; one that wrote files has `files` (full paths on this computer) and `urls`."""
        job = self.post(f"/api/p/{pid}/run/{op}?wait=0", params)
        return (self.wait(job["id"], timeout, quiet).get("result") or {}) if wait else job

    def chat(self, pid: str, text: str, layer: str | None = None, timeout: float = 1800, quiet: bool = True) -> dict:
        """Say what to do in words to the built-in assistant -> {reply, actions: [{op, params, title, ok, message}]}."""
        job = self.post(f"/api/p/{pid}/chat", {"text": text, **({"layer": layer} if layer else {})})
        return self.wait(job["id"], timeout, quiet).get("result") or {}

    def chat_history(self, pid: str) -> list[dict]:
        return self.get(f"/api/p/{pid}/chat")["messages"]

    def chat_clear(self, pid: str) -> dict:
        return self.delete(f"/api/p/{pid}/chat")

    def jobs(self) -> list[dict]:
        """The jobs that are waiting or running, in the order they run."""
        return self.get("/api/jobs")["jobs"]

    def job(self, jid: str) -> dict:
        return self.get(f"/api/jobs/{jid}")

    def cancel(self, jid: str) -> dict:
        return self.post(f"/api/jobs/{jid}/cancel")

    def wait(self, jid: str, timeout: float = 3600, quiet: bool = True) -> dict:
        """Wait until the job is over; PeelError unless it is done."""
        end, said = time.monotonic() + timeout, None
        while True:
            job = self.get(f"/api/jobs/{jid}?wait=1&timeout=20", timeout=60)
            line = f"[{job['label']}] {WORDS.get(job['status'], job['status'])} {round((job.get('progress') or 0) * 100)}% " \
                   f"{job.get('message') or ''}"
            if not quiet and line != said:
                print("  " + line, file=sys.stderr, flush=True)
                said = line
            if job["status"] in OVER:
                if job["status"] != "done":
                    raise PeelError(f"工作 {jid}（{job['label']}）{WORDS[job['status']]}：{job.get('error') or ''}")
                return job
            if time.monotonic() > end:
                raise PeelError(f"工作 {jid}（{job['label']}）超過 {timeout} 秒沒有完成")

    # ------------------------------------------------------------ pictures and files
    def render(self, pid: str, out: str | Path, long: int = 0, bg: str = "white", layer: str | None = None) -> Path:
        """Save the picture as it stands (.png or .jpg by the file name). long: longest side in pixels (0 = full
        size); bg: white, none (transparent, PNG) or #RRGGBB; layer: only that layer."""
        out = Path(out)
        query = {"long": long, "bg": bg, "fmt": "jpg" if out.suffix.lower() in (".jpg", ".jpeg") else "png"}
        if layer:
            query["layer"] = layer
        out.write_bytes(self.get(f"/api/p/{pid}/render?{urllib.parse.urlencode(query)}", raw=True, timeout=300))
        return out

    def selection(self, pid: str, out: str | Path) -> Path:
        """Save the current selection mask (white = selected); PeelError when nothing is selected."""
        out = Path(out)
        out.write_bytes(self.get(f"/api/p/{pid}/selection.png", raw=True))
        return out

    def relight_preview(self, pid: str, out: str | Path, long: int = 1024, **params) -> Path:
        """A quick JPEG of the relight settings (the parameters of the `relight` operation) without changing anything."""
        out = Path(out)
        out.write_bytes(self._request("POST", f"/api/p/{pid}/relight/preview?long={long}", params, raw=True, timeout=600))
        return out

    def exports(self) -> dict:
        """{folder, files: [{name, size, modified, ...}]}: what has been exported."""
        return self.get("/api/exports")

    def fonts(self) -> list[dict]:
        return self.get("/api/fonts")["fonts"]

    def reveal(self, path: str = "") -> dict:
        """Show an exported file (or, with no path, the exports folder) in Explorer on the owner's screen."""
        return self.post("/api/reveal", {"path": path})

    # ------------------------------------------------------------ settings and classroom sharing
    def settings(self) -> dict:
        """The chat model settings. The key itself is never returned, only whether one is set and a hint."""
        return self.get("/api/settings")

    def set_settings(self, **changes) -> dict:
        """base_url, api_key, model: only what is given changes (leave api_key out to keep the stored key)."""
        return self.post("/api/settings", changes)

    def test_settings(self, **changes) -> dict:
        return self.post("/api/settings/test", changes, timeout=180)

    def classroom(self) -> dict:
        """{status: off|starting|on|closing|error, url, students, queue, folders, ...}."""
        return self.get("/api/classroom")

    def classroom_open(self, timeout: float = 360) -> dict:
        """Switch classroom sharing on (a public address through a Cloudflare tunnel) and wait for the address.
        Ask the owner before calling this: it lets other people use this computer."""
        self.post("/api/classroom/open")
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            state = self.classroom()
            if state["status"] == "on":
                return state
            if state["status"] not in ("starting",):
                raise PeelError(state.get("error") or f"課堂分享沒有開啟（{state['status']}）")
            time.sleep(1)
        raise PeelError("課堂分享超過時間沒有開啟")

    def classroom_close(self) -> dict:
        return self.post("/api/classroom/close", timeout=180)

    def folders(self, exports_dir: str | None = None, gallery_dir: str | None = None) -> dict:
        """Read, or change, where exports and students' pictures are kept ("" = back to the default folder)."""
        if exports_dir is None and gallery_dir is None:
            return self.get("/api/classroom/folders")
        now = self.get("/api/classroom/folders")
        return self.put("/api/classroom/folders", {
            "exports_dir": now["exports_dir"] if exports_dir is None else exports_dir,
            "gallery_dir": now["gallery_dir"] if gallery_dir is None else gallery_dir})


def _value(text: str):
    try:
        return json.loads(text)
    except ValueError:
        return text


def _show(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _op_lines(spec: dict) -> list[str]:
    lines = [f"{spec['name']}（{spec['title']}，{'立即' if spec['light'] else '排隊'}）：{spec['desc']}"]
    for q in spec["params"]:
        choice = "，可選 " + " | ".join(map(str, q["choices"])) if q.get("choices") else ""
        lines.append(f"    {q['name']}（{q['type']}{choice}）：{q['desc']}")
    return lines


def main(argv: list[str]) -> int:
    cmd, rest = (argv[0], argv[1:]) if argv else ("", [])
    if cmd in ("", "-h", "--help", "help"):
        print(__doc__)
        return 0
    peel = Peel()
    if cmd == "status":
        pong = peel.ping()
        print(f"PeelStudio {pong['version']}：執行中，127.0.0.1:{peel.port}（{peel.root}）")
        for light in peel.status(fresh=True)["lights"]:
            print(f"  {light['label']}：{'就緒' if light['on'] else '未就緒'} {'' if light['on'] else light.get('hint') or ''}")
        print(f"  課堂分享：{pong['classroom']}　專案數：{len(peel.projects())}　排隊中的工作：{len(peel.jobs())}")
        return 0 if pong.get("comfy") else 1
    if cmd == "ops":
        for spec in peel.ops():
            if not rest or spec["name"] in rest:
                print("\n".join(_op_lines(spec)))
    elif cmd == "projects":
        for p in peel.projects():
            print(f"{p['id']}  {p['width']}x{p['height']}  {p['layers']} 層  {p['name']}")
    elif cmd == "upload" and rest:
        print(peel.upload(rest[0], rest[1] if len(rest) > 1 else None)["id"])
    elif cmd == "run" and len(rest) >= 2 and all("=" in a for a in rest[2:]):
        params = {k: _value(v) for k, v in (a.split("=", 1) for a in rest[2:])}
        _show(peel.run(rest[0], rest[1], quiet=False, **params))
    elif cmd == "chat" and len(rest) >= 2:
        _show(peel.chat(rest[0], " ".join(rest[1:]), quiet=False))
    elif cmd == "render" and len(rest) >= 2:
        print(peel.render(rest[0], rest[1], long=int(rest[2]) if len(rest) > 2 else 0))
    else:
        print("指令或參數不對，用法：\n" + __doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if stream.encoding and stream.encoding.lower() not in ("utf-8", "utf8"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        sys.exit(main(sys.argv[1:]))
    except PeelError as e:
        print(f"錯誤：{e}", file=sys.stderr)
        sys.exit(1)
