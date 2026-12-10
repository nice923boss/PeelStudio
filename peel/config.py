"""Paths and user settings (config.json in the project root)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECTS = ROOT / "projects"
FONTS_DIR = ROOT / "fonts"
MODELS_DIR = ROOT / "models"
STATIC = ROOT / "static"
EXPORTS = ROOT / "exports"  # default export folder (config.json: exports_dir)
GALLERY = ROOT / "student_gallery"  # default folder for the pictures made by students (config.json: gallery_dir)
CLASS_WORK = ROOT / "classroom" / "work"  # students' working files; emptied when classroom sharing is switched off
TUNNEL_YML = ROOT / "classroom" / "quick_tunnel.yml"  # an empty config, so the shared named tunnel's is not read
NAMED_YML = ROOT / "classroom" / "named_tunnel.yml"  # our own named tunnel; written at each start from config.json
LOG = ROOT / "peelstudio.log"
SYSTEM_FONTS = Path(r"C:\Windows\Fonts")

for _d in (PROJECTS, FONTS_DIR, MODELS_DIR):
    _d.mkdir(exist_ok=True)

if not (ROOT / "config.json").is_file():  # first run of a fresh copy: start from the example settings
    shutil.copyfile(ROOT / "config.example.json", ROOT / "config.json")
CFG: dict = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
PORT: int = CFG["port"]
CLASS_PORT: int = int(CFG.get("class_port") or PORT + 1)  # the second listener students reach through the tunnel
COMFY_URL: str = CFG["comfy_url"]
COMFY_INPUT_DIR = Path(CFG["comfy_input_dir"])
COMFY_START_SCRIPT: str = CFG["comfy_start_script"]
LLM_BASE: str = CFG["llm_base_url"].rstrip("/")
LLM_KEY: str = CFG["llm_api_key"]
LLM_MODEL: str = CFG["llm_model"]


def named_tunnel() -> dict | None:
    """PeelStudio's own Cloudflare tunnel with a fixed address (config.json: tunnel = {id, hostname, credentials}),
    or None when it is not set up: classroom sharing then uses a quick tunnel, whose address is new every time."""
    t = CFG.get("tunnel") or {}
    cred = ROOT / str(t.get("credentials") or "-")
    if not (t.get("id") and t.get("hostname") and cred.is_file()):
        return None
    return {"id": str(t["id"]), "hostname": str(t["hostname"]), "credentials": cred}


def llm_settings() -> dict:
    """What the settings dialog may see: the key never leaves the server in full."""
    tail = LLM_KEY[-4:] if len(LLM_KEY) > 8 else ""
    return {"base_url": LLM_BASE, "model": LLM_MODEL, "key_set": bool(LLM_KEY), "key_hint": f"…{tail}" if tail else ""}


def set_llm(base_url: str, api_key: str | None, model: str) -> dict:
    """Change the LLM endpoint at runtime and keep it in config.json. An empty api_key keeps the stored one."""
    global CFG, LLM_BASE, LLM_KEY, LLM_MODEL
    base_url, model = base_url.strip().rstrip("/"), model.strip()
    if not base_url.startswith(("http://", "https://")):
        raise ValueError("Base URL 必須以 http:// 或 https:// 開頭")
    if not model:
        raise ValueError("Model 不可空白")
    CFG = {**CFG, "llm_base_url": base_url, "llm_api_key": (api_key or "").strip() or LLM_KEY, "llm_model": model}
    (ROOT / "config.json").write_text(json.dumps(CFG, ensure_ascii=False, indent=2), encoding="utf-8")
    LLM_BASE, LLM_KEY, LLM_MODEL = CFG["llm_base_url"], CFG["llm_api_key"], CFG["llm_model"]
    return llm_settings()


def exports_dir() -> Path:
    return Path(CFG.get("exports_dir") or EXPORTS)


def gallery_dir() -> Path:
    return Path(CFG.get("gallery_dir") or GALLERY)


def folders() -> dict:
    return {"exports_dir": str(exports_dir()), "gallery_dir": str(gallery_dir()),
            "exports_default": str(EXPORTS), "gallery_default": str(GALLERY)}


def _folder(text: str, label: str) -> str:
    """A folder the user typed: "" (use the default) or an absolute path that can be created and written to."""
    text = str(text or "").strip().strip('"')
    if not text:
        return ""
    path = Path(text)
    if not path.is_absolute():
        raise ValueError(f"{label}請填完整路徑（例如 D:/課堂作品），留白則使用預設資料夾")
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".peel_write_test"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as e:
        raise ValueError(f"{label}無法建立或寫入：{path}（{type(e).__name__}）") from e
    return str(path)


def set_folders(exports: str, gallery: str) -> dict:
    """Where exports and the students' pictures go; kept in config.json. Empty text means the default folder."""
    global CFG
    new = {"exports_dir": _folder(exports, "匯出資料夾"), "gallery_dir": _folder(gallery, "學員作品資料夾")}
    if Path(new["exports_dir"] or EXPORTS).resolve() == Path(new["gallery_dir"] or GALLERY).resolve():
        raise ValueError("匯出資料夾與學員作品資料夾不能是同一個")
    CFG = {**CFG, **new}
    (ROOT / "config.json").write_text(json.dumps(CFG, ensure_ascii=False, indent=2), encoding="utf-8")
    return folders()
