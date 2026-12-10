"""Classroom sharing: a switch (off whenever the program starts) that lets students who have not installed
PeelStudio use this computer through a Cloudflare tunnel.

While it is on, a second listener (config.CLASS_PORT) serves the student side of the same app, and a cloudflared
child process of our own forwards a public address to it: the fixed address of PeelStudio's own named tunnel when
config.json has one (config.named_tunnel), else a random https://….trycloudflare.com address (a quick tunnel).
The admin port is never exposed. Switching it off ends that child (only ours, by its handle: the shared named
tunnel is never touched), closes the listener and forgets everything the students made, except the pictures kept
in the gallery folder. A fixed address is known to outsiders, so newcomers also need the class code of the session.
"""
from __future__ import annotations

import atexit
import logging
import re
import secrets
import shutil
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlparse

import requests
import uvicorn

from . import agent, comfy, config, jobs, ops, privacy, service, store, winjob

log = logging.getLogger("peel.classroom")
URL = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")
NAME = re.compile(r"[\w\- ]{1,12}")
PICTURES = (".png", ".jpg", ".jpeg", ".webp")
MAX_STUDENTS = 60
MAX_JOBS = 2  # long jobs one student may have waiting or running
MAX_UPLOAD = 25 * 1024 * 1024
TUNNEL_PAUSES = (20, 40, 60, 60)  # seconds to wait before each further try at a quick tunnel
MAX_WRONG = 10  # wrong class codes one sender may try within a minute
LOCAL_HOSTS = {f"127.0.0.1:{config.CLASS_PORT}", f"localhost:{config.CLASS_PORT}"}

_lock = threading.RLock()
# status: off | starting | on | closing | error; code: what a newcomer must know, new at every opening
_state = {"status": "off", "url": "", "code": "", "error": "", "warning": "", "note": "", "since": 0.0}
_wrong: dict[str, list[float]] = {}  # sender -> when they sent a wrong class code (the last minute)
_epoch = 0  # goes up whenever sharing is switched: an older start that is still running gives up
_app = None
_server = _thread = _proc = _up = None
_lines: deque[str] = deque(maxlen=30)  # what cloudflared said last; memory only
_students: dict[str, dict] = {}  # token -> {id, token, name, joined}
_snap: dict[str, dict] = {}  # job id -> the state of its sender's projects when it began


class _Stopped(Exception):
    """Sharing was switched off while it was still starting."""


class _Ended(RuntimeError):
    """The tunnel program ended before the tunnel was up."""


def attach(app) -> None:
    global _app
    _app = app
    jobs.watch(_watch)
    atexit.register(lambda: close(quick=True))


# ---------- who may come in ----------

def accepting() -> bool:
    return _state["status"] in ("starting", "on")


def host_ok(host: str) -> bool:
    url = _state["url"]
    return host in LOCAL_HOSTS or bool(url) and host == urlparse(url).netloc


def _admit(code: str, sender: str) -> None:
    """A newcomer has to know the class code of this session; a sender who keeps guessing waits a minute."""
    now = time.time()
    recent = [t for t in _wrong.get(sender, []) if now - t < 60]
    if len(recent) >= MAX_WRONG:
        raise privacy.Refused("課堂代碼錯太多次，請等一分鐘再試")
    mine = _state["code"]
    if mine and secrets.compare_digest(str(code or "").strip().encode(), mine.encode()):
        return
    _wrong[sender] = [*recent, now]
    raise privacy.Refused("課堂代碼不對，請看老師畫面上的 6 位數代碼")


def join(name: str, token: str | None = None, code: str = "", sender: str = "") -> dict:
    """A student comes in with the class code (or, with their token, changes their nickname) -> the student."""
    name = " ".join(str(name or "").split())
    if not NAME.fullmatch(name):
        raise privacy.Refused("暱稱請用 1 到 12 個字：中英文、數字、空格、- 或 _")
    with _lock:
        me = _students.get(token or "")
        if me is None:
            _admit(code, sender)
            if len(_students) >= MAX_STUDENTS:
                raise privacy.Refused(f"這堂課的連線人數已滿（{MAX_STUDENTS} 人），請告訴老師")
            me = {"id": secrets.token_hex(4), "token": secrets.token_urlsafe(24), "joined": time.time()}
        me = {**me, "name": name}
        _students[me["token"]] = me
        return me


def student(token: str | None) -> dict | None:
    return _students.get(token or "")


def board(viewer: str | None = None) -> list[dict]:
    """Everybody's long jobs in the order they will run: who, what kind of step, how far. No text, no parameters.
    viewer: the student looking (None: the teacher); rows of the viewer carry `mine` and the job id."""
    names = {s["id"]: s["name"] for s in list(_students.values())}
    rows = []
    for n, j in enumerate(jobs.queue(), 1):
        mine = j["owner"] == viewer
        rows.append({"position": n, "who": names.get(j["owner"], "學員") if j["owner"] else "老師", "title": j["label"],
                     "status": j["status"], "progress": round(j["progress"], 3), "mine": mine,
                     "waited": round(time.time() - j["created"]), **({"id": j["id"]} if mine or viewer is None else {})})
    return rows


def status() -> dict:
    """What the teacher's panel shows."""
    with _lock:
        state, people = dict(_state), sorted(_students.values(), key=lambda s: s["joined"])
    url, local = state["url"] if state["status"] == "on" else "", f"http://127.0.0.1:{config.CLASS_PORT}/"
    return {**state, "url": url, "link": f"{url}/?c={state['code']}" if url else "", "port": config.CLASS_PORT,
            "fixed": config.named_tunnel() is not None, "local_url": local,
            "local_link": f"{local}?c={state['code']}", "max_students": MAX_STUDENTS,
            "students": [{"id": s["id"], "name": s["name"], "joined": s["joined"], "jobs": jobs.load(s["id"]),
                          "projects": len(store.list_projects(s["id"]))} for s in people]}


# ---------- the switch ----------

def open_() -> dict:
    global _epoch, _up
    with _lock:
        if accepting():
            return status()
        if _state["status"] == "closing":
            raise ValueError("課堂分享正在關閉，請稍候幾秒再開")
        if not shutil.which("cloudflared"):
            raise ValueError("這台電腦找不到 cloudflared，無法開啟課堂分享")
        _epoch += 1
        _state.update(status="starting", url="", code=f"{secrets.randbelow(10 ** 6):06d}", error="", warning="",
                      note="", since=0.0)
        _lines.clear()
        _up = threading.Thread(target=_bring_up, args=(_epoch,), name="peel-classroom-up", daemon=True)
        _up.start()
    return status()


def close(quick: bool = False) -> dict:
    with _lock:
        if _state["status"] == "error":  # everything was taken down when it failed
            _state.update(status="off", error="")
        if _state["status"] in ("off", "closing"):
            return status()
    _shut("off", "", quick)
    return status()


def _shut(final: str, error: str, quick: bool = False, epoch: int | None = None) -> None:
    """Take everything down and forget the students. epoch: only when sharing has not been switched since."""
    global _epoch
    with _lock:
        if epoch is not None and epoch != _epoch:
            return
        _epoch += 1
        _state.update(status="closing")
        up = _up
    if up is not None and up is not threading.current_thread():
        up.join(40)
    cancelled = jobs.cancel_owned()
    idle = jobs.wait_owned(3 if quick else 20)
    _teardown()
    people = len(_students)
    _forget(2 if quick else 20)
    if not idle:  # a step that cannot be interrupted is still running: clean up again when it ends
        threading.Thread(target=_forget_later, name="peel-classroom-sweep", daemon=True).start()
    with _lock:
        _state.update(status=final, url="", code="", error=error, warning="", note="", since=0.0)
    log.info("classroom sharing is %s (%s students, %s jobs cancelled)", privacy.Safe(final), people, cancelled)


def _teardown() -> None:
    global _proc, _server, _thread
    with _lock:
        proc, server, thread = _proc, _server, _thread
        _proc = _server = _thread = None
    if proc is not None and proc.poll() is None:  # the tunnel first, so that nothing new comes in
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(5)
    if server is not None:
        server.should_exit = True
    if thread is not None:
        thread.join(10)
        if thread.is_alive():
            server.force_exit = True
            thread.join(5)
            if thread.is_alive():
                log.warning("the classroom listener did not stop; port %s stays busy until it does", config.CLASS_PORT)


def _forget(wait: float) -> None:
    """Drop everything students typed or made: documents, conversations, working files, caches, ComfyUI leftovers."""
    with _lock:
        _students.clear()
        _snap.clear()
        _lines.clear()
        _wrong.clear()
    store.wipe_private()
    agent.wipe()
    service.font_sample.cache_clear()
    with ops._views_lock:
        ops._views.clear()
    if not comfy.forget_all(wait):
        log.warning("a student job is still inside ComfyUI; its leftovers are removed when it ends")


def _forget_later() -> None:
    jobs.wait_owned(1800)
    if not accepting():
        _forget(20)


# ---------- bringing it up ----------

def _bring_up(epoch: int) -> None:
    try:
        store.wipe_private()
        _listen()
        url = _address(epoch)
        _wait(lambda: any("Registered tunnel connection" in line for line in list(_lines)), 45, epoch, "通道沒有連上 Cloudflare")
        warning = ""
        try:
            _wait(lambda: _reachable(url), 45, epoch, "")
        except TimeoutError:  # this computer's DNS may lag behind; the tunnel itself is registered
            warning = "通道已建立，但本機還連不到這個網址（通常是 DNS 尚未更新），請用手機開網址確認"
        with _lock:
            if epoch == _epoch:
                _state.update(status="on", warning=warning, note="", since=time.time())
                log.info("classroom sharing is on")
    except _Stopped:
        pass  # close() is taking it down
    except Exception as e:
        tail = _last_word()
        log.error("classroom sharing could not start: %s (%s)", e, tail)
        _shut("error", f"課堂分享開不起來：{e}" + (f"（{tail[-160:]}）" if tail else ""), epoch=epoch)


def _last_word() -> str:
    """What the tunnel program said last, leaving out its routine lines and the note about our empty config file."""
    return next((line for line in reversed(_lines) if line and " INF " not in line and "was empty" not in line), "")


def _address(epoch: int) -> str:
    """Our own cloudflared and the address it got. The quick tunnel service refuses a request for a minute or so
    when another quick tunnel was asked for shortly before (the program then ends within seconds), so a start that
    dies is tried again after a growing pause; the panel shows the countdown and the teacher can switch it off.
    Our named tunnel has its address from the start and is not tried again: if it ends, the reason is shown."""
    if config.named_tunnel():
        _dig()
        return _state["url"]
    tries = len(TUNNEL_PAUSES) + 1
    for n in range(1, tries + 1):
        _dig()
        try:
            return _wait(lambda: _state["url"], 45, epoch, "等不到通道網址")
        except _Ended:
            if n == tries:
                raise _Ended(f"Cloudflare 臨時通道連續 {n} 次沒有建立成功，請過幾分鐘再開") from None
            log.warning("the tunnel program ended at once (try %s of %s): %s", n, tries, _last_word())
            end = time.time() + TUNNEL_PAUSES[n - 1]
            while time.time() < end:
                if epoch != _epoch:
                    raise _Stopped()
                with _lock:
                    _state["note"] = (f"Cloudflare 暫時不給新的臨時通道（短時間內重複開啟時會這樣），"
                                      f"{max(1, round(end - time.time()))} 秒後自動再試（第 {n + 1} 次，共 {tries} 次）")
                time.sleep(0.5)
            _lines.clear()
            with _lock:
                _state.update(url="", note="")


def _wait(test, seconds: float, epoch: int, problem: str):
    end = time.time() + seconds
    while True:
        if epoch != _epoch:
            raise _Stopped()
        proc = _proc
        if proc is not None and proc.poll() is not None:
            raise _Ended("通道程式啟動後就結束了")
        got = test()
        if got:
            return got
        if time.time() > end:
            raise TimeoutError(problem)
        time.sleep(0.5)


def _listen() -> None:
    global _server, _thread
    server = uvicorn.Server(uvicorn.Config(
        _app, host="127.0.0.1", port=config.CLASS_PORT, log_config=None, access_log=False, proxy_headers=False,
        server_header=False, timeout_graceful_shutdown=3, lifespan="off"))
    logging.getLogger("uvicorn.access").propagate = True  # that Config silenced the access log of both listeners
    thread =threading.Thread(target=server.run, name="peel-classroom", daemon=True)
    thread.start()
    with _lock:
        _server, _thread = server, thread
    end = time.time() + 15
    while not server.started:
        if not thread.is_alive():
            raise RuntimeError(f"連接埠 {config.CLASS_PORT} 無法使用（可能被其他程式占用）")
        if time.time() > end:
            raise RuntimeError("課堂連線服務啟動逾時")
        time.sleep(0.1)


def _dig() -> None:
    """Start our own cloudflared with a config file of our own, so the shared named tunnel's settings are not read:
    our named tunnel (a fixed address) when config.json has one, else a quick tunnel (an empty config file)."""
    global _proc
    named, origin = config.named_tunnel(), f"http://127.0.0.1:{config.CLASS_PORT}"
    config.TUNNEL_YML.parent.mkdir(parents=True, exist_ok=True)
    if named:
        config.NAMED_YML.write_text(
            f"tunnel: {named['id']}\ncredentials-file: {named['credentials']}\ningress:\n"
            f"  - hostname: {named['hostname']}\n    service: {origin}\n  - service: http_status:404\n", encoding="utf-8")
        args = ["--config", str(config.NAMED_YML), "--no-autoupdate", "run"]
    else:
        config.TUNNEL_YML.write_text("", encoding="utf-8")
        args = ["--config", str(config.TUNNEL_YML), "--no-autoupdate", "--url", origin]
    proc = subprocess.Popen(
        [shutil.which("cloudflared"), "tunnel", *args],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        creationflags=subprocess.CREATE_NO_WINDOW)
    winjob.bind(proc)
    with _lock:
        _proc = proc
        epoch = _epoch
        if named:
            _state["url"] = f"https://{named['hostname']}"
    threading.Thread(target=_read, args=(proc, epoch), name="peel-classroom-tunnel", daemon=True).start()


def _read(proc: subprocess.Popen, epoch: int) -> None:
    for line in proc.stdout:
        _lines.append(line.rstrip())
        found = URL.search(line)
        if found:
            with _lock:
                if epoch == _epoch and not _state["url"]:
                    _state["url"] = found.group(0)
    if epoch == _epoch and _state["status"] == "on":  # it ended by itself
        log.error("the classroom tunnel ended by itself")
        change = "代碼會換新的" if config.named_tunnel() else "網址與代碼會換新的"
        _shut("error", f"通道程式中途結束，課堂分享已關閉，請重新開啟（{change}）", epoch=epoch)


def _reachable(url: str) -> bool:
    try:
        r = requests.get(f"{url}/api/ping", timeout=6)
        return r.ok and r.json().get("app") == "PeelStudio"
    except (requests.RequestException, ValueError):
        return False


# ---------- the gallery ----------

def _keys(owner: str) -> dict:
    return {p["id"]: ops.state_key(store.load(p["id"])) for p in store.list_projects(owner)}


def _free(folder: Path, stem: str, suffix: str) -> Path:
    stem = re.sub(r'[\\/:*?"<>|\s]+', "_", stem).strip("._") or "作品"
    path, n = folder / f"{stem}{suffix}", 1
    while path.exists():
        n += 1
        path = folder / f"{stem}_{n}{suffix}"
    return path


def gallery_folder(owner: str) -> Path:
    who = next((s for s in list(_students.values()) if s["id"] == owner), None)
    name = re.sub(r"\s+", "_", who["name"]).strip("._") if who else "學員"
    folder = config.gallery_dir() / time.strftime("%Y-%m-%d") / f"{name}_{owner[:4]}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _watch(event: str, job: dict) -> None:
    """Keep the pictures a student's job made: every project it created or changed, and every picture it exported.
    Only pixels are written (no prompt, no metadata); the file is named after the kind of step, not its text."""
    who = job["owner"]
    if not who or job["light"]:
        return
    if event == "start":
        _snap[job["id"]] = _keys(who)
        return
    before = _snap.pop(job["id"], {})
    if job["status"] != "done":
        return
    stamp, folder = time.strftime("%H%M%S"), gallery_folder(who)
    for pid, key in _keys(who).items():
        if before.get(pid) != key:
            store.flatten(store.load(pid)).save(_free(folder, f"{stamp}_{job['label']}", ".png"))
    result = job["result"] if isinstance(job["result"], dict) else {}
    for name in result.get("files") or []:
        src = Path(str(name))
        if src.suffix.lower() in PICTURES and src.is_file():
            shutil.copyfile(src, _free(folder, f"{stamp}_匯出", src.suffix.lower()))
