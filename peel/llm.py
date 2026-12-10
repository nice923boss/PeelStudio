"""LLM stages (OpenAI-compatible endpoint, vision capable). All prompts ask for JSON and are parsed defensively."""
from __future__ import annotations

import base64
import io
import json
import logging
import re

import requests
from PIL import Image, ImageDraw

from . import config
from .imgutil import fit_long_side

log = logging.getLogger("peel.llm")


class LLMError(RuntimeError):
    pass


def online() -> bool:
    try:
        r = requests.get(f"{config.LLM_BASE}/models", headers={"Authorization": f"Bearer {config.LLM_KEY}"}, timeout=4)
        return r.status_code == 200
    except requests.RequestException:
        return False


def chat(messages: list[dict], max_tokens: int = 900, temperature: float = 0.2, timeout: int = 180) -> str:
    body = {"model": config.LLM_MODEL, "messages": messages, "max_tokens": max_tokens, "temperature": temperature,
            "chat_template_kwargs": {"enable_thinking": False}}
    try:
        r = requests.post(f"{config.LLM_BASE}/chat/completions", json=body, timeout=timeout,
                          headers={"Authorization": f"Bearer {config.LLM_KEY}"})
    except requests.RequestException as e:
        raise LLMError(f"連不到 LLM（{config.LLM_BASE}）：{e}") from e
    if r.status_code != 200:
        raise LLMError(f"LLM 回應 {r.status_code}：{r.text[:300]}")
    return r.json()["choices"][0]["message"].get("content") or ""


def _img_part(img: Image.Image, long_side: int = 1024) -> dict:
    buf = io.BytesIO()
    fit_long_side(img.convert("RGB"), long_side).save(buf, "JPEG", quality=88)
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()}}


def ask(prompt: str, images: list[Image.Image] | None = None, system: str | None = None, **kw) -> str:
    content = [_img_part(im) for im in (images or [])] + [{"type": "text", "text": prompt}]
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": content}]
    return chat(msgs, **kw)


def parse_json(text: str):
    """Pull the first JSON value out of a reply (code fences, prose around it, trailing commas)."""
    t = re.sub(r"```(?:json)?", "", text).strip()
    start = min((i for i in (t.find("["), t.find("{")) if i >= 0), default=-1)
    if start < 0:
        raise LLMError(f"LLM 沒有回傳 JSON：{text[:200]}")
    dec = json.JSONDecoder()
    try:
        return dec.raw_decode(t[start:])[0]
    except json.JSONDecodeError:
        cleaned = re.sub(r",\s*([\]}])", r"\1", t[start:])
        try:
            return dec.raw_decode(cleaned)[0]
        except json.JSONDecodeError as e:
            raise LLMError(f"LLM 回傳的 JSON 無法解析：{text[:200]}") from e


def ask_json(prompt: str, images: list[Image.Image] | None = None, retries: int = 1, **kw):
    last = None
    for _ in range(retries + 1):
        try:
            return parse_json(ask(prompt, images, **kw))
        except LLMError as e:
            last = e
            log.warning("LLM JSON retry: %s", e)
    raise last


def _to_px(box, w: int, h: int) -> tuple[int, int, int, int] | None:
    """The model answers on a 0..1000 grid (verified in spike s02)."""
    try:
        x0, y0, x1, y1 = (float(v) for v in box[:4])
    except (TypeError, ValueError):
        return None
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
    out = (round(x0 * w / 1000), round(y0 * h / 1000), round(x1 * w / 1000), round(y1 * h / 1000))
    out = (max(0, out[0]), max(0, out[1]), min(w, out[2]), min(h, out[3]))
    return out if out[2] - out[0] >= 4 and out[3] - out[1] >= 4 else None


def ground(img: Image.Image, description: str) -> list[dict]:
    """Find everything matching a description. Returns [{label, box(px)}]."""
    data = ask_json(f"Detect in the image: {description}\nReturn ONLY a JSON array, one item per matching instance: "
                    '{"label": string, "bbox_2d": [x1, y1, x2, y2]}. Return [] when nothing matches.', [img])
    out = []
    for item in data if isinstance(data, list) else [data]:
        box = _to_px(item.get("bbox_2d"), *img.size) if isinstance(item, dict) else None
        if box:
            out.append({"label": str(item.get("label", description)), "box": box})
    return out


def list_elements(img: Image.Image, lo: int = 3, hi: int = 6) -> list[dict]:
    """Separable elements for layer decomposition, front to back."""
    data = ask_json(
        f"List the {lo} to {hi} main separable visual elements of this image: distinct foreground objects, characters, "
        "products, furniture pieces and text blocks. Do not list the background, sky, floor or walls. Order them front "
        "(closest to the viewer) to back. Return ONLY a JSON array, each item: "
        '{"name_zh": Traditional Chinese name, "name_en": short English noun phrase with colour, '
        '"kind": "object" or "text", "bbox_2d": [x1, y1, x2, y2]}', [img], max_tokens=1200)
    out = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        box = _to_px(item.get("bbox_2d"), *img.size)
        if box:
            # the model sometimes ignores the requested keys and answers with "label"
            en = item.get("name_en") or item.get("label") or "object"
            out.append({"name": str(item.get("name_zh") or en), "name_en": str(en),
                        "kind": "text" if item.get("kind") == "text" else "object", "box": box})
    out = out[:hi + 2]
    untranslated = [o["name_en"] for o in out if o["name"] == o["name_en"]]
    if untranslated:  # layer names are shown to the user: always Traditional Chinese
        try:
            zh = dict(zip(untranslated, translate(untranslated, "Traditional Chinese as used in Taiwan")))
            out = [{**o, "name": zh.get(o["name_en"], o["name"])} if o["name"] == o["name_en"] else o for o in out]
        except LLMError as e:
            log.warning("layer names stay in English: %s", e)
    return out


def object_at(img: Image.Image, x: float, y: float) -> dict | None:
    """Which object is under the click? A red ring is drawn at the click so the model can see it."""
    marked = img.convert("RGB").copy()
    d = ImageDraw.Draw(marked)
    r = max(8, round(0.012 * max(img.size)))
    d.ellipse([x - r, y - r, x + r, y + r], outline=(255, 0, 0), width=max(3, r // 3))
    d.ellipse([x - r - 3, y - r - 3, x + r + 3, y + r + 3], outline=(255, 255, 255), width=2)
    data = ask_json("A red ring marks one point in the image. Identify the single whole object (or text block) that the "
                    "ring is on, and return ONLY JSON: "
                    '{"name_zh": Traditional Chinese name, "name_en": short English noun phrase, "bbox_2d": [x1, y1, x2, y2]} '
                    "where the box tightly encloses that whole object.", [marked])
    if isinstance(data, list):
        data = data[0] if data else {}
    box = _to_px(data.get("bbox_2d"), *img.size)
    if not box:
        return None
    en = str(data.get("name_en") or data.get("label") or "object")
    name = str(data.get("name_zh") or "")
    if not name:  # names are shown to the user: always Traditional Chinese
        try:
            name = translate([en], "Traditional Chinese as used in Taiwan")[0]
        except LLMError as e:
            log.warning("object name stays in English: %s", e)
            name = en
    return {"name": name, "name_en": en, "box": box}


ROUTER = """You route image-editing instructions for a layered image editor. The user writes in Traditional Chinese or English.
{sel}
Return ONLY JSON with these keys:
"op": one of
  "recolor"   change the colour of something to a specific colour (hex or named colour)
  "material"  change material / texture / finish of something
  "remove"    delete something and fill the background
  "text"      change the wording of text that is in the image
  "translate" translate the text in the image to another language
  "font"      change the typeface of the text in the image
  "relight"   change time of day / lighting / mood of the whole scene
  "cutout"    remove the background / make it transparent
  "upscale"   increase resolution / make it sharper
  "edit"      anything else (add an object, change pose, restyle, replace background ...)
"target_en": short English noun phrase of the thing to act on ("" when it is the whole image or the current selection)
"prompt_en": one English imperative sentence for an instruction-based image editing model, precise and self-contained,
             ending with "keep everything else exactly the same"
"hex": "#RRGGBB" for recolor (convert named colours), else ""
"old_text" / "new_text": for op text, else ""
"language": target language in English for translate, else ""
"font": font family name for op font, else ""
"mood": for relight one of "day", "sunset", "night", "overcast", "custom"
"reply_zh": one short Traditional Chinese sentence telling the user what will be done
Instruction: {text}"""


def route(text: str, img: Image.Image | None, has_selection: bool) -> dict:
    sel = ("The user has an active selection; an instruction without a named target applies to the selection."
           if has_selection else "There is no active selection.")
    data = ask_json(ROUTER.format(sel=sel, text=text), [img] if img is not None else None, max_tokens=500)
    if not isinstance(data, dict) or "op" not in data:
        raise LLMError("LLM 無法理解這個指令，請換個說法")
    return {k: (str(v) if v is not None else "") for k, v in data.items()}


def translate(texts: list[str], language: str) -> list[str]:
    data = ask_json(f"Translate each string to {language}. Keep numbers, brand names and line count. Keep each "
                    f"translation about as short as the source so it fits the same space. Return ONLY a JSON array of "
                    f"{len(texts)} strings in the same order.\n{json.dumps(texts, ensure_ascii=False)}")
    if not isinstance(data, list) or len(data) != len(texts):
        raise LLMError("翻譯結果筆數不符")
    return [str(s) for s in data]


def to_prompt(text: str, purpose: str = "a text-to-image model") -> str:
    """Turn a short (often Chinese) idea into one detailed English prompt."""
    out = ask(f"Rewrite the following idea as one detailed English prompt for {purpose}. Describe subject, setting, "
              f"composition, lighting and style in 40 to 80 words. Keep any quoted text to be rendered exactly as "
              f"written. Return only the prompt.\nIdea: {text}", max_tokens=300, temperature=0.5)
    return out.strip().strip('"')


def describe(img: Image.Image, question: str, max_tokens: int = 300) -> str:
    return ask(question, [img], max_tokens=max_tokens).strip()
