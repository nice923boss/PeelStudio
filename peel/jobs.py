"""One GPU, one queue: operations wait here in the order they were sent and the browser polls their progress.

Two workers share the queue. The main one runs jobs one at a time, earliest first. The light one runs only quick
CPU-only edits (layer order, text properties, undo), so nobody's small change waits behind a long job of somebody
else. Jobs of one project never overlap and never overtake each other.

Every job belongs to its sender: None for this computer, a student id for classroom work. A student's job runs in
the privacy context (nothing typed reaches the log) and its messages carry no model or workflow names.
"""
from __future__ import annotations

import itertools
import logging
import threading
import time
import traceback
import uuid

from . import privacy

log = logging.getLogger("peel.jobs")
KEEP = 200  # finished jobs remembered
ACTIVE = ("queued", "running")
INNER = ("cancel", "seq", "over", "fn")  # fields that are not part of a job's view
_jobs: dict[str, dict] = {}
_cv = threading.Condition()
_seq = itertools.count()  # submission order (time.time() can repeat within one clock tick on Windows)
_watchers: list = []


class Cancelled(Exception):
    pass


def expected(e: Exception) -> bool:
    """A problem with a message written for the user (OpError, LLMError, a classroom limit), not a bug."""
    return type(e).__name__ in ("OpError", "LLMError", "Refused")


def says(e: Exception) -> str:
    """The text an error is shown with: the message itself when it was written for the user."""
    if privacy.owner() is None:
        return str(e) if expected(e) or (isinstance(e, ValueError) and str(e)) else f"{type(e).__name__}: {e}"
    kind = type(e).__name__  # a student: no model names, no internals
    if kind == "LLMError":
        return "語言助理目前沒有回應，請稍後再試，或告訴老師"
    if kind == "ComfyError":
        return "繪圖引擎這次沒有完成，請再試一次，或告訴老師"
    text = privacy.neutral(str(e))
    if kind in ("OpError", "Refused") or (isinstance(e, ValueError) and text and privacy.plain(text)):
        return text
    return "處理失敗，請再試一次，或告訴老師"


def watch(fn) -> None:
    """fn("start" | "done", job) is called around every job, in the job's own privacy context."""
    _watchers.append(fn)


def _tell(event: str, job: dict) -> None:
    for fn in _watchers:
        try:
            fn(event, job)
        except Exception as e:  # a watcher must not change the job's outcome
            log.error("job watcher failed on %s: %s\n%s", event, e, privacy.frames(e))


def submit(kind: str, label: str, fn, project: str | None = None, light: bool = False, first: bool = False) -> dict:
    """fn(progress) -> JSON-serialisable result; progress(fraction or None, message).
    light=True: a quick CPU-only change that may run beside a long job of another project.
    first=True: a quick step that shares the GPU (a click selection): it runs next, ahead of the long jobs waiting."""
    job = {"id": uuid.uuid4().hex[:10], "kind": kind, "label": label, "project": project, "owner": privacy.owner(),
           "light": bool(light), "first": bool(first), "status": "queued", "progress": 0.0, "message": "排隊中", "result": None,
           "error": None, "fault": False, "created": time.time(), "cancel": False, "seq": next(_seq),
           "over": threading.Event(), "fn": fn}
    with _cv:
        _jobs[job["id"]] = job
        done = sorted((j for j in _jobs.values() if j["status"] not in ACTIVE), key=lambda j: j["seq"])
        for old in done[:-KEEP]:
            _jobs.pop(old["id"], None)
        _cv.notify_all()
    return view(job)


def _order(job: dict) -> tuple:
    """Running first, then the quick GPU steps, then everything else as it came."""
    return (job["status"] != "running", not job["first"], job["seq"])


def view(job: dict) -> dict:
    out = {k: v for k, v in job.items() if k not in INNER}
    out["ahead"] = sum(1 for j in list(_jobs.values()) if not j["light"] and j["status"] in ACTIVE
                       and _order(j) < _order(job)) if job["status"] == "queued" else 0
    return out


def get(jid: str) -> dict | None:
    job = _jobs.get(jid)
    return view(job) if job else None


def owner_of(jid: str) -> str | None:
    job = _jobs.get(jid)
    return job["owner"] if job else None


def wait(jid: str, timeout: float | None = None) -> dict | None:
    """Block until the job is over (or the timeout passes) -> its view."""
    job = _jobs.get(jid)
    if not job:
        return None
    job["over"].wait(timeout)
    return view(job)


def cancel(jid: str) -> bool:
    with _cv:
        job = _jobs.get(jid)
        if not job or job["status"] not in ACTIVE:
            return False
        job["cancel"] = True
        if job["status"] == "queued":
            job["status"], job["message"], job["fn"] = "cancelled", "已取消", None
            job["over"].set()
            _cv.notify_all()
    return True


def active(owner: str | None = None) -> list[dict]:
    """The waiting and running jobs of one sender (None: this computer)."""
    return [view(j) for j in list(_jobs.values()) if j["status"] in ACTIVE and j["owner"] == owner]


def load(owner: str) -> int:
    """How many long jobs a student has waiting or running."""
    return sum(1 for j in list(_jobs.values()) if j["status"] in ACTIVE and j["owner"] == owner and not j["light"])


def queue() -> list[dict]:
    """Everybody's long jobs, running first then in waiting order. Titles only: no parameters, messages or results."""
    rows = sorted((j for j in list(_jobs.values()) if j["status"] in ACTIVE and not j["light"]), key=_order)
    return [{k: j[k] for k in ("id", "kind", "label", "status", "progress", "owner", "project", "created")} for j in rows]


def cancel_owned() -> int:
    """Cancel every student job (classroom sharing is being switched off)."""
    ids = [j["id"] for j in list(_jobs.values()) if j["owner"] and j["status"] in ACTIVE]
    return sum(1 for jid in ids if cancel(jid))


def wait_owned(timeout: float) -> bool:
    """Wait until no student job is running -> False when one still is after the timeout."""
    end = time.time() + timeout
    for job in [j for j in list(_jobs.values()) if j["owner"] and j["status"] == "running"]:
        if not job["over"].wait(max(0.0, end - time.time())):
            return False
    return True


def _blocked(job: dict) -> bool:
    """An earlier job of the same project is still waiting or running."""
    return job["project"] is not None and any(
        j["project"] == job["project"] and j["seq"] < job["seq"] and j["status"] in ACTIVE for j in _jobs.values())


def _take(light_only: bool) -> dict:
    with _cv:
        while True:
            waiting = sorted((j for j in _jobs.values() if j["status"] == "queued"), key=_order)
            if light_only:
                job = next((j for j in waiting if j["light"] and not _blocked(j)), None)
            else:  # in order; a job waiting for an earlier one of its own project lets the next one pass
                job = next((j for j in waiting if not _blocked(j)), None)
            if job:
                job["status"], job["message"], job["started"] = "running", "開始", time.time()
                return job
            _cv.wait(1.0)


def _run(job: dict) -> None:
    fn, job["fn"] = job["fn"], None

    def progress(frac, message=None):
        if job["cancel"]:
            raise Cancelled()
        if frac is not None:
            job["progress"] = max(0.0, min(1.0, float(frac)))
        if message:
            job["message"] = privacy.calm(message) if job["owner"] else message

    with privacy.job(job["owner"]):
        _tell("start", job)
        try:
            job["result"] = fn(progress)
            job["status"], job["progress"], job["message"] = "done", 1.0, "完成"
        except Cancelled:
            job["status"], job["message"] = "cancelled", "已取消"
        except Exception as e:  # shown in the UI; anything that is not a plain user-fixable problem is logged with the stack
            job["status"], job["error"], job["message"] = "error", says(e), "失敗"
            job["fault"] = not (expected(e) or isinstance(e, ValueError))  # a bug, not something the user can fix
            if expected(e):
                log.warning("job %s (%s): %s", job["id"], job["kind"], e)
            else:
                trace = privacy.frames(e) if job["owner"] else traceback.format_exc()
                log.error("job %s (%s) failed: %s\n%s", job["id"], job["kind"], e, trace)
        job["seconds"] = round(time.time() - job["started"], 1)
        _tell("done", job)


def _worker(light_only: bool) -> None:
    while True:
        job = _take(light_only)
        try:
            _run(job)
        finally:
            job["over"].set()
            with _cv:
                _cv.notify_all()


threading.Thread(target=_worker, args=(False,), name="peel-worker", daemon=True).start()
threading.Thread(target=_worker, args=(True,), name="peel-light", daemon=True).start()
