"""Classroom sharing: whose work a request or job is, and what a student may be told.

Students reach this machine through a tunnel. Two promises are kept here:
- what they type (prompts, chat, text on the picture) is not written to this machine's disk: no log line, no file;
- they are told what a feature is for, never which model or workflow does the work.
"""
from __future__ import annotations

import contextvars
import logging
import re
import threading
import traceback
from contextlib import contextmanager
from pathlib import PurePath

from . import config

log = logging.getLogger("peel.privacy")

# The student a request or job belongs to. None: the teacher (this computer).
OWNER: contextvars.ContextVar[str | None] = contextvars.ContextVar("peel_owner", default=None)
_end_hooks: list = []


class Refused(ValueError):
    """Something the classroom does not allow. The message is shown to the student as it is."""


def owner() -> str | None:
    return OWNER.get()


def on_end(fn) -> None:
    """Run fn() after every student job (clean-up of what the job left in other programs)."""
    _end_hooks.append(fn)


@contextmanager
def job(who: str | None):
    """Run a job as its owner; a student's job ends with the clean-up hooks."""
    token = OWNER.set(who)
    try:
        yield
    finally:
        if who:
            for fn in _end_hooks:
                try:
                    fn()
                except Exception as e:  # a failed clean-up must not fail the job
                    log.warning("clean-up %s failed: %s", Safe(getattr(fn, "__name__", "hook")), e)
        OWNER.reset(token)


# ---------- names a student never sees ----------

ALIAS = {"klein": "smart", "zimage": "photo", "lama": "quick"}  # choice values, as students see and send them
BACK = {v: k for k, v in ALIAS.items()}
ALIAS_KEYS = ("engine", "fill_engine", "fill")
ENGINE_LABELS = {"smart": "智慧（速度快、聽得懂複雜指令）", "photo": "寫實（照片質感較強）",
                 "quick": "快速", "auto": "自動", "none": "不補（留透明）"}

_W = r"(?<![A-Za-z0-9])(?:{})(?![A-Za-z0-9])"
_CJK = "[一-鿿]"
_TIGHT = rf"(?:(?<={_CJK}) )?{_W}(?: (?={_CJK}))?"  # a Chinese stand-in needs no space around it
_NAMES = [(re.compile((_W if to.isascii() else _TIGHT).format(pat), flags), to) for pat, to, flags in (
    (r"models/[\w.\-]+\.(?:pth|pt|onnx|safetensors|ckpt)", "模型檔", re.I),
    (r"ComfyUI", "繪圖引擎", re.I),
    (r"klein", "smart", 0),
    (r"zimage", "photo", 0),
    (r"lama", "quick", 0),
    (r"FLUX(?:[.\s]?\d)?(?:\s*Klein)?|Klein", "智慧繪圖", re.I),
    (r"Z-?Image(?:\s*Turbo)?", "寫實繪圖", re.I),
    (r"LaMa", "快速補圖", re.I),
    (r"Segment Anything|SAM", "點選辨識", 0),
    (r"ControlNet", "構圖控制", re.I),
    (r"VAE", "影像編碼", 0),
    (r"Depth\s?Anything(?:\s?V?\d)?", "深度估計", re.I),
    (r"RapidOCR|OCR", "文字辨識", 0),
    (r"rembg|BiRefNet|ISNet|U2-?Net|PyMatting", "去背", re.I),
    (r"(?:Real-?)?ESRGAN|UltraSharp|SwinIR", "放大", re.I),
    (r"Stable Diffusion|SDXL|LoRA", "繪圖", re.I),
    (r"qwen[\w.\-]*|通義千問|通义千问|Alibaba|OpenAI|Ollama|llama\.cpp|vLLM", "語言助理", re.I),
    (r"LLM", "語言助理", 0),
    (r"peelstudio\.log|config\.json", "紀錄檔", re.I),
)]
_URL = re.compile(r"https?://[^\s）)」，；]+")


def neutral(text: str) -> str:
    """The same sentence without model, workflow or server names."""
    out = str(text)
    for secret in (config.LLM_MODEL, config.LLM_BASE, config.COMFY_URL):
        if secret:
            out = out.replace(secret, "語言助理" if secret != config.COMFY_URL else "繪圖引擎")
    out = _URL.sub("（位址）", out)
    for rx, to in _NAMES:
        out = rx.sub(to, out)
    return out


_LATIN = re.compile(r"[A-Za-z]{4,}")


def plain(text: str) -> bool:
    """True when no Latin word is left: nothing that could be a technical name this module does not know."""
    return not _LATIN.search(text)


def calm(message: str) -> str:
    """A progress line for a student: technical names that are still in it turn the line into a plain one."""
    text = neutral(message)
    return text if plain(text) else "處理中"


def alias(value):
    return ALIAS.get(value, value) if isinstance(value, str) else value


TEXT_KEYS = {"message", "error", "desc", "title", "label", "reply", "note", "notes", "hint", "detail"}


def scrub(obj, key: str = ""):
    """A JSON answer as a student gets it: neutral wording, aliased engine values, file names without folders."""
    if isinstance(obj, dict):
        return {k: scrub(v, k) for k, v in obj.items()}
    if isinstance(obj, list):
        return [scrub(v, key) for v in obj]
    if isinstance(obj, str):
        if key in TEXT_KEYS:
            return neutral(obj)
        if key in ALIAS_KEYS:
            return alias(obj)
        if key == "files":
            return PurePath(obj).name
    return obj


# ---------- what a student may ask for ----------

ONLY = {("decompose", "mode"): ["fast"], ("upscale", "quality"): ["fast"], ("upscale", "tier"): ["2K", "4K"]}
MOST = {("comic", "panels"): 4}
HIDDEN = {("decompose", "shadows")}
DESCS = {("decompose", "mode"): "課堂模式固定用 fast 快速拆解",
         ("upscale", "quality"): "課堂模式固定用 fast 快速放大",
         ("upscale", "tier"): "目標等級（長邊像素：2K = 2048、4K = 3840）",
         ("comic", "panels"): "格數，1 到 4"}
ABOUT = {"export": "把作品存成檔案：平面圖（png／jpg／webp）、分層檔（zip／ora／psd）、向量檔（svg）、視差動態影片（mp4）。"
                   "完成後從結果的下載連結取回。"}


def caps() -> dict:
    """The limits as the page reads them: {"op.param": allowed values or the largest number}."""
    return {f"{o}.{p}": v for (o, p), v in {**ONLY, **MOST}.items()}


def catalogue(cat: list[dict]) -> list[dict]:
    """The operation list for students: neutral wording, aliased values, classroom limits applied."""
    out = []
    for spec in cat:
        params = []
        for q in spec["params"]:
            at = (spec["name"], q["name"])
            if at in HIDDEN:
                continue
            choices = q["choices"]
            if choices and at in ONLY:
                choices = [c for c in choices if c in ONLY[at]]
            default = min(q["default"], MOST[at]) if at in MOST and isinstance(q["default"], int) else q["default"]
            params.append({**q, "desc": DESCS.get(at) or neutral(q["desc"]), "default": alias(default),
                           "choices": [alias(c) for c in choices] if choices else choices})
        out.append({**spec, "desc": ABOUT.get(spec["name"]) or neutral(spec["desc"]), "params": params})
    return out


def student_params(name: str, params: dict) -> dict:
    """A student's parameters as the operations expect them; Refused when one is outside the classroom limits."""
    out = {k: BACK.get(v, v) if k in ALIAS_KEYS and isinstance(v, str) else v for k, v in params.items()
           if (name, k) not in HIDDEN}
    for (op, p), allowed in ONLY.items():
        if op == name and out.get(p) is not None and str(out[p]).strip().lower() not in [a.lower() for a in allowed]:
            raise Refused(f"課堂模式的 {p} 只開放：{'、'.join(allowed)}")
    for (op, p), most in MOST.items():
        if op == name and out.get(p) is not None:
            try:
                over = float(out[p]) > most
            except (TypeError, ValueError):
                over = False  # not a number: the operation's own check answers
            if over:
                raise Refused(f"課堂模式的 {p} 最多 {most}")
    return out


# ---------- the log ----------

class Safe(str):
    """Text that may be logged during a student's request (it was not typed by the student)."""


def frames(e: BaseException) -> Safe:
    """Where an error happened, without its message (the message can quote what the student typed)."""
    return Safe(f"{type(e).__name__}\n{''.join(traceback.format_tb(e.__traceback__))}")


_ID = re.compile(r"[a-z]?[0-9a-f]{8,12}")
_words: set[str] = {"GET", "POST", "PUT", "DELETE", "chat", "upload", "delete", "history"}
_words_lock = threading.Lock()


def allow_words(words) -> None:
    """Fixed words (operation names) that may appear in log lines of student work."""
    with _words_lock:
        _words.update(map(str, words))


def _arg(a):
    if a is None or isinstance(a, (bool, int, float, Safe)):
        return a
    if isinstance(a, BaseException):
        return type(a).__name__
    if isinstance(a, str) and (a in _words or _ID.fullmatch(a)):
        return a
    return "…"


class LogFilter(logging.Filter):
    """During a student's request or job, log lines keep their fixed wording and lose every free-text value."""

    def filter(self, record: logging.LogRecord) -> bool:
        if OWNER.get() is None:
            return True
        if isinstance(record.args, dict):
            record.args = {k: _arg(v) for k, v in record.args.items()}
        elif record.args:
            record.args = tuple(_arg(a) for a in record.args)
        if record.exc_info:
            kind, _, tb = record.exc_info
            record.exc_text = f"{getattr(kind, '__name__', kind)}\n{''.join(traceback.format_tb(tb))}"
            record.exc_info = None
        return True
