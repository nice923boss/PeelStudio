"""PeelStudio server: the web interface and the open HTTP API (docs/API.md describes every call).

Everything that changes a document or uses the GPU runs on the single job queue, one after another.

Two listeners serve this one app. The admin port (config.PORT) is this computer only: the teacher. The classroom
port (config.CLASS_PORT) exists only while classroom sharing is on and is what the tunnel forwards: every request
there is a student's, passes classroom_api.gate and runs in that student's privacy context."""
from __future__ import annotations

import io
import json
import logging
from logging.handlers import RotatingFileHandler

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from peel import config, ops  # ops first: it loads the operation modules in the right order
from peel import agent, classroom, classroom_api, comfy, edit, explorer, gen, jobs, llm, privacy, relight, service
from peel import sticker, store
from peel.ops_edit import relight_preview
from peel.ops_layer import LAYER_ACTIONS, add_image
from peel.ops_make import FORMATS

VERSION, BUILD = "0.1.1", "2026-12-11"
HOSTS = {f"127.0.0.1:{config.PORT}", f"localhost:{config.PORT}"}
WRITES = ("POST", "PUT", "DELETE", "PATCH")
LIGHT_LANE = {"layer", "undo", "redo", "text_add", "text_update"}  # quick edits that never touch the GPU
ENGINES = [("klein", "Klein：快，聽得懂複雜指令"), ("zimage", "Z-Image：照片質感較強")]
FILLS = [("auto", "自動"), ("lama", "快速補洞"), ("klein", "AI 重繪（較慢，大面積較自然）"), ("none", "不補，留透明")]
STUDENT_SIDE = 4096  # the largest canvas a student may make
log = logging.getLogger("peel.app")

config.STATIC.mkdir(exist_ok=True)
config.exports_dir().mkdir(parents=True, exist_ok=True)
app = FastAPI(title="PeelStudio", version=VERSION, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=config.STATIC), name="static")
app.include_router(classroom_api.router)


class ApiError(Exception):
    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra


def fail(status: int, message: str, **extra) -> JSONResponse:
    return JSONResponse({"error": message, "status": status, **extra}, status_code=status)


@app.middleware("http")
async def guard(request: Request, call_next):
    """Admin port: local use only. The Host must be this server, and every write needs the X-Peel header
    (a web page on another site cannot add it without a CORS preflight, which is never granted).
    Classroom port: the gate decides; the request then runs as that student, its JSON answer is cleaned of
    model names, and an error leaves only its place in the log, never its text."""
    student = classroom_api.on_student_port(request)
    if student:
        try:
            who = classroom_api.gate(request)
        except classroom_api.Denied as e:
            return fail(e.status, e.message)
    else:
        who = None
        if request.headers.get("host", "") not in HOSTS:
            return fail(403, "只接受本機連線（Host 不符）")
        if request.method in WRITES and request.headers.get("x-peel") != "1":
            return fail(403, "寫入請求需要標頭 X-Peel: 1")
    token = privacy.OWNER.set(who)
    try:
        response = await call_next(request)
        if student:
            response = await classroom_api.clean(response)
    except Exception as e:
        if not student:
            raise
        log.error("a student request failed: %s", privacy.frames(e))
        response = fail(500, "伺服器忙碌或發生錯誤，請再試一次")
    finally:
        privacy.OWNER.reset(token)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.exception_handler(ApiError)
async def _api_error(request, e: ApiError):
    return fail(e.status, e.message, **e.extra)


@app.exception_handler(HTTPException)
async def _http_error(request, e: HTTPException):
    return fail(e.status_code, "找不到這個位址" if e.status_code == 404 else str(e.detail))


@app.exception_handler(classroom_api.Denied)
async def _denied(request, e):
    return fail(e.status, e.message)


@app.exception_handler(llm.LLMError)
async def _llm_error(request, e):
    return fail(502, jobs.says(e))


@app.exception_handler(FileNotFoundError)
async def _missing(request, e):
    return fail(404, "找不到檔案")


@app.exception_handler(ValueError)
async def _bad_request(request, e):
    return fail(400, (jobs.says(e) if privacy.owner() else str(e)) or "請求內容不正確")


@app.exception_handler(Exception)
async def _crash(request: Request, e):
    log.exception("%s %s failed", request.method, request.url.path)
    return fail(500, f"伺服器內部錯誤：{type(e).__name__}（詳情見 peelstudio.log）")


# ---------- helpers ----------

def _pid(pid: str) -> str:
    try:
        known = store.exists(pid)
    except ValueError:
        known = False
    if not known:
        raise ApiError(404, "找不到這個專案")
    return pid


async def _json(request: Request) -> dict:
    raw = await request.body()
    if not raw.strip():
        return {}
    try:
        body = json.loads(raw)
    except ValueError as e:
        raise ApiError(400, "請求內容不是合法的 JSON") from e
    if not isinstance(body, dict):
        raise ApiError(400, "請求內容必須是 JSON 物件")
    return body


def _job(job: dict | None) -> dict:
    if job is None:
        raise ApiError(404, "找不到這個工作")
    return {**job, "result": service.with_urls(job["result"])}


def _settle(job: dict, wait: bool, timeout: float = 600.0):
    """Answer for a submitted job: at once, or (wait) when it is over. A job that is still running when the
    timeout passes comes back as it is, with HTTP 202."""
    if not wait:
        return _job(job)
    job = _job(jobs.wait(job["id"], timeout))
    if job["status"] == "done":
        return job
    if job["status"] == "error":
        status = 500 if job["fault"] else 400
        return fail(status, job["error"], job=job)
    if job["status"] == "cancelled":
        return fail(409, "已取消", job=job)
    return JSONResponse(job, status_code=202)


def _do(kind: str, label: str, fn, pid: str | None = None):
    """Run a small change on the queue and wait for it -> its result (errors come out as HTTP errors)."""
    job = jobs.wait(jobs.submit(kind, label, lambda progress: fn(), pid, light=True)["id"])
    if job["status"] == "error":
        raise ApiError(500 if job["fault"] else 400, job["error"])
    if job["status"] == "cancelled":
        raise ApiError(409, "已取消")
    return job["result"]


def _flag(v, default: bool) -> bool:
    return default if v is None else str(v).lower() in ("1", "true", "yes", "on")


def _room(who: str | None) -> None:
    """A student may have only a few long jobs waiting, so that everybody gets a turn."""
    if who and jobs.load(who) >= classroom.MAX_JOBS:
        raise ApiError(429, f"你已經有 {classroom.MAX_JOBS} 個工作在排隊，等其中一個完成再送出")


def _picture(data: bytes):
    """An uploaded picture; a student's is limited in size."""
    return service.decode_upload(data, classroom.MAX_UPLOAD) if privacy.owner() else service.decode_upload(data)


def _choices(pairs, student: bool) -> list[dict]:
    return [{"value": privacy.alias(v) if student else v, "label": privacy.neutral(label) if student else label}
            for v, label in pairs]


# ---------- pages and status ----------

@app.get("/")
def index():
    return FileResponse(config.STATIC / "index.html")


@app.get("/api/ping")
def ping():
    if privacy.owner():
        return {"ok": True, "app": "PeelStudio", "role": "student"}
    return {"ok": True, "app": "PeelStudio", "role": "teacher", "version": VERSION, "build": BUILD,
            "busy": bool(jobs.active()), "classroom": classroom.status()["status"], **service.lights()}


@app.get("/api/status")
def status(fresh: int = 0):
    who = privacy.owner()
    now = service.lights(bool(fresh))
    mine = {"lights": service.light_list(bool(who)), "jobs": jobs.active(who)}
    return mine if who else {**now, **mine, "version": VERSION}


@app.post("/api/comfy/start")
def comfy_start():
    return service.start_comfy()


@app.get("/api/settings")
def settings_get():
    return config.llm_settings()


@app.post("/api/settings")
async def settings_set(request: Request):
    return await run_in_threadpool(service.save_llm, await _json(request))


@app.post("/api/settings/test")
async def settings_test(request: Request):
    return await run_in_threadpool(service.test_llm, await _json(request))


@app.post("/api/settings/models")
async def settings_models(request: Request):
    return await run_in_threadpool(service.list_models, await _json(request))


@app.get("/api/ops")
def ops_list():
    return {"ops": privacy.catalogue(ops.catalogue()) if privacy.owner() else ops.catalogue()}


@app.get("/api/meta")
def meta():
    student = bool(privacy.owner())
    mine = ({"role": "student", "caps": privacy.caps(), "max_side": STUDENT_SIDE} if student else
            {"role": "teacher", "caps": {}, "max_side": 8192, "exports_dir": str(config.exports_dir()),
             "class_port": config.CLASS_PORT})
    return {"version": VERSION, "build": BUILD, **mine,
            "engines": _choices(ENGINES, student), "fills": _choices(FILLS, student),
            "materials": list(edit.MATERIALS), "ratios": gen.RATIOS, "tiers": gen.TIERS,
            "relight": {"presets": {name: relight.default_settings(name) for name in relight.PRESETS},
                        "moods": {key: label for key, (label, _) in relight.MOODS.items()}, "neutral": relight.NEUTRAL},
            "sticker": {"surfaces": list(sticker.SURFACES), "papers": sticker.PAPERS},
            "formats": FORMATS, "layer_actions": LAYER_ACTIONS}


@app.get("/api/fonts")
def fonts():
    return {"fonts": service.font_list()}


@app.post("/api/fonts/refresh")
def fonts_refresh():
    found = service.font_list(force=True)
    service.font_sample.cache_clear()
    return {"fonts": found, "message": f"已重新整理字型，共 {len(found)} 個"}


@app.get("/api/fonts/sample")
def fonts_sample(key: str, text: str = ""):
    return Response(service.font_sample(key, text), media_type="image/png", headers={"Cache-Control": "max-age=3600"})


# ---------- projects ----------

@app.get("/api/projects")
def projects():
    return {"projects": store.list_projects(privacy.owner())}


@app.post("/api/projects")
async def project_new(request: Request):
    body = await _json(request)
    try:
        w, h = int(body.get("width", 1024)), int(body.get("height", 1024))
    except (TypeError, ValueError) as e:
        raise ApiError(400, "寬與高必須是整數") from e
    most = STUDENT_SIDE if privacy.owner() else 8192
    if not (16 <= w <= most and 16 <= h <= most):
        raise ApiError(400, f"寬與高必須在 16 到 {most} 之間")
    doc = store.create(str(body.get("name") or "未命名").strip()[:80], size=(w, h))
    return {"project": service.public(doc["id"])}


@app.post("/api/projects/upload")
async def project_upload(request: Request, name: str = "未命名"):
    data = await request.body()

    def work():
        img, note = _picture(data)
        doc = store.create(name.strip()[:80] or "未命名", img)
        return {"project": service.public(doc["id"]), "note": note}
    return await run_in_threadpool(work)


@app.get("/api/p/{pid}")
def project_get(pid: str):
    return service.public(_pid(pid))


@app.put("/api/p/{pid}")
async def project_rename(pid: str, request: Request):
    name = str((await _json(request)).get("name") or "").strip()[:80]
    if not name:
        raise ApiError(400, "名稱不可空白")
    store.update(_pid(pid), None, lambda layers: layers, name=name)
    return service.public(pid)


@app.delete("/api/p/{pid}")
def project_delete(pid: str):
    _pid(pid)
    _do("delete", "刪除專案", lambda: store.delete(pid), pid)
    return {"message": "已刪除專案"}


@app.get("/api/p/{pid}/thumb")
def project_thumb(pid: str):
    return FileResponse(service.thumb(_pid(pid)), media_type="image/jpeg", headers={"Cache-Control": "no-cache"})


@app.post("/api/p/{pid}/upload")
async def project_add_image(pid: str, request: Request, name: str = "圖片", x: float | None = None,
                            y: float | None = None, w: float | None = None, h: float | None = None, trim: bool = False):
    _pid(pid)
    data = await request.body()

    def work():
        img, note = _picture(data)
        layer = _do("upload", "加入圖片", lambda: add_image(pid, img, name.strip()[:60] or "圖片", x, y, w, h, trim), pid)
        return {"layer": layer["id"], "note": note, "message": f"已加入圖片「{layer['name']}」"}
    return await run_in_threadpool(work)


@app.get("/api/p/{pid}/asset/{aid}")
def asset(pid: str, aid: str):
    path = store.asset_path(_pid(pid), aid)
    if not path.is_file():
        raise ApiError(404, "找不到這個素材")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/api/p/{pid}/render")
def render(pid: str, long: int = 0, bg: str = "white", layer: str = "", fmt: str = "png"):
    data, kind = service.render(_pid(pid), long, bg, layer or None, fmt)
    return Response(data, media_type=kind, headers={"Cache-Control": "no-store"})


@app.get("/api/p/{pid}/selection.png")
def selection(pid: str):
    path = store.selection_path(_pid(pid))
    if not path.is_file():
        raise ApiError(404, "目前沒有選取範圍")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.post("/api/p/{pid}/history")
async def history(pid: str, request: Request):
    body = await _json(request)
    if not isinstance(body.get("cursor"), int):
        raise ApiError(400, "需要整數 cursor（歷史紀錄的位置，0 = 最早）")
    _pid(pid)
    await run_in_threadpool(_do, "history", "切換歷史紀錄", lambda: store.jump(pid, body["cursor"]) and None, pid)
    return service.public(pid)


# ---------- operations ----------

@app.post("/api/p/{pid}/run/{name}")
async def run(pid: str, name: str, request: Request, wait: str | None = None, timeout: float = 600.0):
    """Run one operation of the catalogue. Quick ones (light) answer with the finished job; the others answer
    at once with the queued job unless ?wait=1."""
    _pid(pid)
    params = await _json(request)
    if name not in ops.OPS:
        raise ApiError(404, f"沒有這個操作：{name}（清單見 GET /api/ops）")
    spec, who = ops.OPS[name], privacy.owner()
    if who:
        params = privacy.student_params(name, params)
    ops.tidy(name, params)  # a wrong parameter is refused now, not after waiting in the queue
    light = name in LIGHT_LANE
    if not spec["light"]:
        _room(who)
    job = jobs.submit(name, spec["title"], lambda progress: ops.run(pid, name, params, progress), pid,
                      light=light, first=spec["light"] and not light)
    return await run_in_threadpool(_settle, job, _flag(wait, spec["light"]), timeout)


@app.post("/api/p/{pid}/relight/preview")
async def relight_view(pid: str, request: Request, long: int = 1024):
    params = await _json(request)
    img, info = await run_in_threadpool(relight_preview, _pid(pid), params, max(256, min(2048, long)))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=88)
    return Response(buf.getvalue(), media_type="image/jpeg",
                    headers={"Cache-Control": "no-store", "X-Peel-AI-Missing": "1" if info.get("ai_missing") else "0"})


@app.get("/api/p/{pid}/cache/sticker.png")
def sticker_preview(pid: str):
    path = ops._cache(_pid(pid), "sticker.png")
    if not path.is_file():
        raise ApiError(404, "還沒有製作貼紙")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


# ---------- AI chat ----------

@app.get("/api/p/{pid}/chat")
def chat_history(pid: str):
    return {"messages": [service.with_urls(m) for m in agent.history(_pid(pid))]}


@app.post("/api/p/{pid}/chat")
async def chat_send(pid: str, request: Request, wait: str | None = None, timeout: float = 900.0):
    _pid(pid)
    body = await _json(request)
    text = str(body.get("text") or "").strip()
    if not text:
        raise ApiError(400, "請輸入訊息")
    layer = body.get("layer") or None
    _room(privacy.owner())
    job = jobs.submit("chat", "AI 助理", lambda progress: agent.turn(pid, text, progress, layer), pid)
    return await run_in_threadpool(_settle, job, _flag(wait, False), timeout)


@app.delete("/api/p/{pid}/chat")
def chat_clear(pid: str):
    agent.clear(_pid(pid))
    return {"message": "已清除對話"}


# ---------- jobs ----------

@app.get("/api/jobs")
def job_list():
    return {"jobs": jobs.active(privacy.owner())}


@app.get("/api/jobs/{jid}")
def job_get(jid: str, wait: str | None = None, timeout: float = 600.0):
    job = jobs.wait(jid, timeout) if _flag(wait, False) else jobs.get(jid)
    return _job(job)


@app.post("/api/jobs/{jid}/cancel")
def job_cancel(jid: str):
    if jobs.get(jid) is None:
        raise ApiError(404, "找不到這個工作")
    done = jobs.cancel(jid)
    return {"cancelled": done, "message": "已要求取消，會在目前步驟結束後停下" if done else "這個工作已經結束"}


# ---------- exports ----------

@app.get("/api/exports")
def export_list():
    mine = {} if privacy.owner() else {"folder": str(config.exports_dir())}
    return {**mine, "files": service.exports()}


@app.get("/api/exports/{name}")
def export_get(name: str, inline: int = 0):
    path = service.export_file(name)
    return FileResponse(path, filename=None if inline else path.name, headers={"Cache-Control": "no-store"})


@app.post("/api/reveal")
async def reveal(request: Request):
    """Show a file (or, with no path, the exports folder) in Explorer, in front of the browser."""
    target = str((await _json(request)).get("path") or "").strip()
    path = service.inside_project(target) if target else config.exports_dir()
    explorer.show(path, select=path.is_file())
    return {"message": "已在檔案總管顯示"}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[RotatingFileHandler(config.LOG, maxBytes=2_000_000, backupCount=2, encoding="utf-8")])
    for handler in logging.getLogger().handlers:  # on the handlers: a logger's own filter misses its children
        handler.addFilter(privacy.LogFilter())
    privacy.allow_words(ops.OPS)
    log.info("PeelStudio %s starting on http://127.0.0.1:%s", VERSION, config.PORT)
    store.wipe_private()  # classroom leftovers of a run that was ended the hard way
    classroom.attach(app)
    try:
        removed = comfy.clean_inputs()
        log.info("removed %s old uploads from the ComfyUI input folder", removed)
    except OSError as e:
        log.warning("could not clean the ComfyUI input folder: %s", e)
    uvicorn.run(app, host="127.0.0.1", port=config.PORT, log_config=None)


if __name__ == "__main__":
    main()
