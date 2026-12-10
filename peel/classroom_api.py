"""Classroom sharing over HTTP: the gate every request on the student port passes, the calls students use
(join, their view of the queue, the API guide) and the calls of the teacher's panel (switch, QR code, folders)."""
from __future__ import annotations

import io
import json
import re

import qrcode
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from . import classguide, classroom, config, explorer, jobs, privacy, store

router = APIRouter()
GUEST = "guest"  # a visitor on the student port who has not joined yet: never the teacher's view
COOKIE = "peel_student"
WRITES = ("POST", "PUT", "DELETE", "PATCH")
TEACHER_FILES = {"/static/js/settings.js", "/static/js/classroom.js"}  # modules of the teacher's page only
OPEN = {"/", "/api/ping", "/api/meta", "/api/status", "/api/ops", "/api/classroom/guide"}  # GET, before joining
MINE = {("GET", "/api/classroom/me"), ("GET", "/api/fonts"), ("GET", "/api/fonts/sample"), ("GET", "/api/projects"),
        ("POST", "/api/projects"), ("POST", "/api/projects/upload"), ("GET", "/api/jobs"), ("GET", "/api/exports")}
PROJECT = re.compile(r"/api/p/([^/]+)(?:/.*)?")
JOB = re.compile(r"/api/jobs/([^/]+)(/cancel)?")
EXPORT = re.compile(r"/api/exports/[^/]+")


class Denied(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def on_student_port(request: Request) -> bool:
    return request.scope["server"][1] == config.CLASS_PORT


def _token(request: Request) -> str:
    return request.headers.get("x-peel-student") or request.cookies.get(COOKIE) or ""


def gate(request: Request) -> str:
    """Who a request on the student port is: a student id, or GUEST on the few pages open before joining.
    Everything that is not listed here does not exist for students (Denied)."""
    if not (classroom.accepting() and classroom.host_ok(request.headers.get("host", ""))):
        raise Denied(403, "課堂分享目前沒有開啟")
    method, path = request.method, request.url.path
    if method in WRITES and request.headers.get("x-peel") != "1":
        raise Denied(403, "寫入請求需要標頭 X-Peel: 1")
    try:
        size = int(request.headers.get("content-length") or 0)
    except ValueError:
        size = 0
    if size > classroom.MAX_UPLOAD:
        raise Denied(413, f"檔案太大（上限 {classroom.MAX_UPLOAD // (1024 * 1024)} MB）")
    me = classroom.student(_token(request))
    who = me["id"] if me else GUEST
    if method == "GET" and (path in OPEN or path.startswith("/static/") and path not in TEACHER_FILES):
        return who
    if (method, path) == ("POST", "/api/classroom/join"):
        return who
    if path.startswith("/static/"):
        raise Denied(404, "找不到這個位址")
    if me is None:
        raise Denied(401, "請先輸入暱稱加入課堂")
    if (method, path) in MINE or method == "GET" and EXPORT.fullmatch(path):
        return who
    found = PROJECT.fullmatch(path)
    if found:
        if store.owner_of(found.group(1)) != who:
            raise Denied(404, "找不到這個專案")
        return who
    found = JOB.fullmatch(path)
    if found and (method, bool(found.group(2))) in (("GET", False), ("POST", True)):
        if jobs.owner_of(found.group(1)) != who:
            raise Denied(404, "找不到這個工作")
        return who
    raise Denied(404, "找不到這個位址")


async def clean(response):
    """A JSON answer as a student gets it (see privacy.scrub); other answers pass as they are."""
    if not response.headers.get("content-type", "").startswith("application/json"):
        return response
    body = b"".join([chunk async for chunk in response.body_iterator])
    out = JSONResponse(privacy.scrub(json.loads(body)), status_code=response.status_code)
    out.raw_headers.extend((k, v) for k, v in response.raw_headers if k not in (b"content-length", b"content-type"))
    return out


def _student() -> str:
    who = privacy.owner()
    if not who:
        raise Denied(404, "這是學員端的功能；老師端請用「課堂分享」面板")
    return who


def _base(request: Request) -> str:
    if on_student_port(request):
        scheme = request.headers.get("x-forwarded-proto") or "http"
        return f"{scheme}://{request.headers.get('host', '')}"
    state = classroom.status()
    return state["url"] or state["local_url"].rstrip("/")


# ---------- students ----------

@router.post("/api/classroom/join")
async def join(request: Request):
    _student()
    try:
        body = json.loads(await request.body() or b"{}")
    except ValueError as e:
        raise Denied(400, "請求內容不是合法的 JSON") from e
    body = body if isinstance(body, dict) else {}
    sender = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "")
    me = classroom.join(body.get("name"), _token(request), body.get("code") or "", sender)
    out = JSONResponse({"name": me["name"], "id": me["id"], "token": me["token"], "message": f"歡迎，{me['name']}"})
    out.set_cookie(COOKIE, me["token"], httponly=True, samesite="lax", path="/",
                   secure=request.headers.get("x-forwarded-proto") == "https")
    return out


@router.get("/api/classroom/me")
def me(request: Request):
    who = _student()
    mine = classroom.student(_token(request))
    return {"name": mine["name"], "id": who, "token": mine["token"], "base": _base(request),
            "queue": classroom.board(who),
            "limits": {"jobs": classroom.MAX_JOBS, "projects": store.MAX_PRIVATE,
                       "upload_mb": classroom.MAX_UPLOAD // (1024 * 1024)}}


@router.get("/api/classroom/guide")
def guide(request: Request):
    return PlainTextResponse(classguide.text(_base(request)), media_type="text/markdown; charset=utf-8",
                             headers={"Cache-Control": "no-store"})


# ---------- the teacher's panel (the gate keeps these away from the student port) ----------

@router.get("/api/classroom")
def state():
    return {**classroom.status(), "queue": classroom.board(), "folders": config.folders()}


@router.post("/api/classroom/open")
def switch_on():
    return {**classroom.open_(), "message": "正在開啟課堂分享，大約需要 10 到 20 秒"}


@router.post("/api/classroom/close")
def switch_off():
    return {**classroom.close(), "message": "課堂分享已關閉，學員的專案與對話已清除"}


@router.get("/api/classroom/qr.png")
def qr():
    url = classroom.status()["link"]  # the address with the class code, so a scan needs no typing
    if not url:
        raise Denied(404, "課堂分享還沒開啟")
    buf = io.BytesIO()
    qrcode.make(url, box_size=8, border=2).save(buf, format="PNG")
    return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})


@router.get("/api/classroom/folders")
def folders_get():
    return config.folders()


@router.put("/api/classroom/folders")
async def folders_set(request: Request):
    try:
        body = json.loads(await request.body() or b"{}")
    except ValueError as e:
        raise Denied(400, "請求內容不是合法的 JSON") from e
    out = config.set_folders(body.get("exports_dir", ""), body.get("gallery_dir", ""))
    return {**out, "message": "已儲存資料夾設定"}


@router.post("/api/classroom/reveal")
def reveal():
    folder = config.gallery_dir()
    folder.mkdir(parents=True, exist_ok=True)
    explorer.show(folder, select=False)
    return {"message": "已在檔案總管顯示學員作品資料夾"}
