"""Apple Intelligence desktop suite: Writing Tools, Visual Intelligence, and Image Playground / Genmoji."""

from __future__ import annotations

import base64
from collections import OrderedDict
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any
from urllib.parse import unquote, urlparse

import requests

from navox.config import DATA_DIR
from navox.core.native_bridge import clipboard_get_native, clipboard_set_native

_WRITING_PROMPTS: dict[str, str] = {
    "proofread": "Proofread and fix all grammar, spelling, and punctuation errors cleanly. Preserve original language and meaning. Return ONLY the corrected text.",
    "friendly": "Rewrite this text in a warm, natural, friendly tone while preserving the core meaning and language. Return ONLY the rewritten text.",
    "professional": "Rewrite this text in a polished, clear, professional tone while preserving the core meaning and language. Return ONLY the rewritten text.",
    "concise": "Rewrite this text to be crisp, concise, and direct without losing key facts. Preserve original language. Return ONLY the shortened text.",
    "summarize": "Summarize the key message cleanly in 2-4 crisp bullet points in the same language as the input. Return ONLY the summary.",
    "bullets": "Convert this text into a structured bulleted list of key points. Return ONLY the bullet points.",
    "translate": "Detect the source language and translate naturally into the requested target language (or into natural English if non-English and no target is specified, or into the user's preferred language if English). Return ONLY the translation.",
    "fix_error": "Explain clearly what caused this error or code snippet and provide the concise, practical fix. Keep it crisp and actionable.",
    "compose": "Write a clear, polished, natural message, reply, email, or note fulfilling the instruction below. Automatically match the language requested or used in the instruction (any language globally: English, Uzbek, Russian, Turkish, etc.) and return ONLY the ready-to-use text.",
}


def read_primary_selection() -> str:
    """Read highlighted primary Wayland text selection natively via Qt6/C++ (fallback wl-paste)."""
    native_sel = clipboard_get_native(primary=True)
    if native_sel and native_sel.strip():
        return native_sel.strip()
    if shutil.which("wl-paste"):
        try:
            proc = subprocess.run(
                ["wl-paste", "--primary", "--no-newline"],
                capture_output=True,
                text=True,
                timeout=1.2,
            )
            if proc.returncode == 0:
                return (proc.stdout or "").strip()
        except Exception:
            pass
    return ""


def read_selection_or_clipboard() -> tuple[str, str]:
    """Read highlighted primary Wayland selection first, falling back to clipboard."""
    for primary, src in ((True, "selection"), (False, "clipboard")):
        native_txt = clipboard_get_native(primary=primary)
        if native_txt is not None and native_txt.strip():
            return native_txt.strip(), src
    if shutil.which("wl-paste"):
        for args, src in ((["wl-paste", "--primary", "--no-newline"], "selection"), (["wl-paste", "--no-newline"], "clipboard")):
            try:
                proc = subprocess.run(args, capture_output=True, text=True, timeout=1.5)
                txt = (proc.stdout or "").strip()
                if proc.returncode == 0 and txt:
                    return txt, src
            except Exception:
                pass
    return "", "empty"


def copy_to_clipboard(text: str) -> bool:
    if not text:
        return False
    if clipboard_set_native(text):
        return True
    if shutil.which("wl-copy"):
        try:
            proc = subprocess.run(["wl-copy"], input=text, text=True, timeout=1.5)
            return proc.returncode == 0
        except Exception:
            pass
    return False


def read_clipboard_image() -> tuple[bytes | None, str, str]:
    """Read image pixels or copied image file URI directly from Wayland clipboard."""
    if not shutil.which("wl-paste"):
        return None, "", ""
    try:
        types_proc = subprocess.run(["wl-paste", "--list-types"], capture_output=True, text=True, timeout=1.2)
        mime_list = [t.strip().lower() for t in (types_proc.stdout or "").splitlines() if t.strip()]
    except Exception:
        mime_list = []

    for mime in ("image/png", "image/jpeg", "image/webp"):
        if mime in mime_list:
            try:
                p = subprocess.run(["wl-paste", "--type", mime], capture_output=True, timeout=2.5)
                if p.returncode == 0 and p.stdout:
                    return p.stdout, mime, f"clipboard:{mime}"
            except Exception:
                pass

    # Fallback: file copied in Dolphin / file manager (text/uri-list or text/plain path)
    for t_mime in ("text/uri-list", "text/plain"):
        if mime_list and t_mime not in mime_list:
            continue
        try:
            p = subprocess.run(["wl-paste", "--no-newline", "--type", t_mime], capture_output=True, text=True, timeout=1.2)
            raw = (p.stdout or "").strip()
            for line in raw.splitlines():
                line = line.strip()
                if line.startswith("file://"):
                    line = unquote(urlparse(line).path)
                fp = Path(line).expanduser()
                if fp.is_file() and fp.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                    mime = "image/jpeg" if fp.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
                    return fp.read_bytes(), mime, str(fp)
        except Exception:
            pass
    return None, "", ""


def copy_image_to_clipboard(image_path: Path) -> bool:
    """Copy PNG/image bytes directly to Wayland clipboard so Ctrl+V pastes the image."""
    p = Path(image_path)
    if not p.is_file():
        return False
    if shutil.which("wl-copy"):
        try:
            mime = "image/jpeg" if p.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
            proc = subprocess.run(["wl-copy", "--type", mime], input=p.read_bytes(), timeout=2.0)
            if proc.returncode == 0:
                return True
        except Exception:
            pass
    return False


_TERMINAL_CLASSES = {"konsole", "org.kde.konsole", "kitty", "alacritty", "wezterm", "gnome-terminal", "foot"}


def focus_kwin_window_id(win_id: str) -> bool:
    """Focus a specific KWin window by internalId (used by Writing Tools Replace)."""
    wid = (win_id or "").strip()
    if not wid:
        return False
    try:
        from PySide6.QtDBus import QDBusConnection, QDBusInterface

        bus = QDBusConnection.sessionBus()
        kwin = QDBusInterface("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", bus)
        if not kwin.isValid():
            return False
        js = (
            f"const target = {json.dumps(wid)};\n"
            "for (const w of workspace.windowList()) {\n"
            "  if (String(w.internalId) === target) {\n"
            "    w.minimized = false;\n"
            "    workspace.activeWindow = w;\n"
            "    break;\n"
            "  }\n"
            "}\n"
        )
        p = Path(tempfile.gettempdir()) / "navox_refocus.js"
        p.write_text(js, encoding="utf-8")
        kwin.call("unloadScript", "nv_refocus")
        kwin.call("loadScript", str(p), "nv_refocus")
        kwin.call("start")
        kwin.call("unloadScript", "nv_refocus")
        return True
    except Exception:
        return False


def replace_in_target_window(
    text: str,
    win_id: str = "",
    win_cls: str = "",
    input_ctrl=None,
    select_all_first: bool = False,
) -> dict[str, Any]:
    """Copy text to clipboard, re-focus source window if known, optionally select existing draft, and paste."""
    if not text:
        return {"ok": False, "error": "Empty replacement text."}
    copied = copy_to_clipboard(text)
    if not copied:
        return {"ok": False, "error": "wl-copy failed."}
    if win_id:
        focus_kwin_window_id(win_id)
        time.sleep(0.22)
    else:
        time.sleep(0.14)
    if input_ctrl is not None:
        cls_low = (win_cls or "").lower()
        is_term = any(t in cls_low for t in _TERMINAL_CLASSES)
        if select_all_first and not is_term:
            input_ctrl.keyboard_press("ctrl+a")
            time.sleep(0.06)
        shortcut = "ctrl+shift+v" if is_term else "ctrl+v"
        res = input_ctrl.keyboard_press(shortcut)
        return {
            "ok": bool(res.get("ok")),
            "shortcut": shortcut,
            "focused": bool(win_id),
            "replaced_all": bool(select_all_first and not is_term),
        }
    return {"ok": False, "error": "Keyboard controller unavailable."}


class AppleIntelligenceSuite:
    """Fast REST-powered Apple Intelligence tools (Writing Tools, Visual Intelligence, Image Playground)."""

    _LANG_NAMES: dict[str, str] = {
        "en": "English",
        "uz": "Uzbek (Latin script)",
        "ru": "Russian",
        "tr": "Turkish",
        "de": "German",
        "fr": "French",
        "es": "Spanish",
        "ar": "Arabic",
    }
    _FAST_WRITING_MODES = frozenset({"translate", "proofread", "friendly", "professional", "concise", "summarize", "bullets"})
    _GT_ENDPOINT = "https://translate.googleapis.com/translate_a/single"
    _GT_CODES: dict[str, str] = {
        "auto": "auto",
        "uz": "uz",
        "uzbek": "uz",
        "uzbek (latin script)": "uz",
        "o'zbek": "uz",
        "en": "en",
        "english": "en",
        "ru": "ru",
        "russian": "ru",
        "русский": "ru",
        "tr": "tr",
        "turkish": "tr",
        "türk": "tr",
        "de": "de",
        "german": "de",
        "fr": "fr",
        "french": "fr",
        "es": "es",
        "spanish": "es",
        "ar": "ar",
        "arabic": "ar",
    }

    def __init__(
        self,
        api_key: str = "",
        text_model: str = "gemini-2.5-flash",
        output_dir: Path | None = None,
        preferred_languages: list[str] | None = None,
    ) -> None:
        self.api_key = api_key
        self.text_model = text_model
        self.preferred_languages = list(preferred_languages or ["en", "uz"])
        self.output_dir = output_dir or (DATA_DIR / "generated")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._gt_session = requests.Session()
        self._gt_session.headers.update({"User-Agent": "Mozilla/5.0"})
        self._gt_lock = threading.Lock()
        self._gt_cache: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()

    def _model_candidates(self, fast_mode: bool = False) -> list[str]:
        seq = (
            ("gemini-2.5-flash", self.text_model, "gemini-2.0-flash")
            if fast_mode
            else (self.text_model, "gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash")
        )
        out: list[str] = []
        for m in seq:
            if m and m not in out:
                out.append(m)
        return out or ["gemini-2.5-flash"]

    def _generate(
        self,
        parts: list[dict[str, Any]],
        models: list[str] | None = None,
        modal_images: bool = False,
        timeout: float = 24.0,
        fast_mode: bool = False,
    ) -> tuple[bool, dict[str, Any]]:
        if not self.api_key:
            return False, {"error": "GEMINI_API_KEY missing."}
        cands = models or self._model_candidates(fast_mode=fast_mode)
        last_err = "request failed"
        for model in cands:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={self.api_key}"
            gen_cfg: dict[str, Any] = {"temperature": 0.25}
            if modal_images:
                gen_cfg = {"responseModalities": ["IMAGE", "TEXT"]}
            elif fast_mode and "2.5" in model:
                # Zero-thinking budget eliminates 2-4s latency on instant translate/proofread tasks
                gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
            body = {"contents": [{"parts": parts}], "generationConfig": gen_cfg}
            try:
                resp = requests.post(url, json=body, timeout=timeout)
                if resp.status_code in (404, 429, 503):
                    last_err = f"{model} HTTP {resp.status_code}"
                    continue
                if not resp.ok:
                    last_err = f"{model} HTTP {resp.status_code}: {resp.text[:180]}"
                    continue
                data = resp.json()
                res_parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                return True, {"model": model, "parts": res_parts}
            except Exception as exc:
                last_err = f"{model}: {exc}"
        return False, {"error": last_err}

    def _gt_code_for(self, target_language: str) -> str:
        clean = (target_language or "").strip().lower()
        if not clean or clean == "auto":
            return "auto"
        return self._GT_CODES.get(clean, clean[:2] if len(clean) >= 2 and clean.isalpha() else "uz")

    def _gt_request_chunk(self, chunk: str, tl: str) -> tuple[bool, str, str, str]:
        try:
            resp = self._gt_session.get(
                self._GT_ENDPOINT,
                params={"client": "gtx", "sl": "auto", "tl": tl, "dt": "t", "q": chunk},
                timeout=6.0,
            )
            if resp.status_code != 200:
                return False, "", "", f"Google Translate HTTP {resp.status_code}"
            data = resp.json()
            if not isinstance(data, list) or not data:
                return False, "", "", "Unexpected Google Translate payload."
            translated = "".join(
                str(seg[0]) for seg in (data[0] or []) if isinstance(seg, list) and seg and seg[0] is not None
            ).strip()
            src_lang = str(data[2] or "").strip().lower() if len(data) > 2 else ""
            if not translated:
                return False, "", src_lang, "Empty translation returned."
            return True, translated, src_lang, ""
        except Exception as exc:
            return False, "", "", f"Google Translate request failed: {exc}"

    def google_translate(self, text: str, target_language: str = "") -> tuple[bool, dict[str, Any]]:
        """Fast, zero-API-key Google Translate (GTX) with keep-alive session, LRU cache & smart EN<->UZ auto flip."""
        src = (text or "").strip()
        if not src:
            return False, {"error": "No text provided."}
        if len(src) > 4800:
            src = src[:4800]

        tl_req = self._gt_code_for(target_language)
        is_auto = tl_req == "auto"
        alt_code = next((self._gt_code_for(c) for c in self.preferred_languages if self._gt_code_for(c) not in {"en", "auto"}), "uz")
        if is_auto:
            # Cyrillic input skips straight to English in 1 call unless user's preferred alt is Russian.
            if alt_code != "ru" and re.search(r"[\u0400-\u04FF]", src):
                tl = "en"
            else:
                tl = alt_code
        else:
            tl = tl_req

        cache_key = (src, f"auto:{alt_code}" if is_auto else tl)
        with self._gt_lock:
            cached = self._gt_cache.get(cache_key)
            if cached is not None:
                self._gt_cache.move_to_end(cache_key)
                return True, dict(cached)

        ok, translated, detected_src, err = self._gt_request_chunk(src, tl)
        if not ok:
            return False, {"error": err}

        # Smart Auto toggle: non-English source translates cleanly into English in 1 fast keep-alive follow-up.
        if is_auto and tl != "en" and detected_src and not detected_src.startswith("en"):
            ok2, translated2, detected_src2, _err2 = self._gt_request_chunk(src, "en")
            if ok2 and translated2:
                translated = translated2
                detected_src = detected_src2 or detected_src
                tl = "en"

        res = {
            "model": "google-translate",
            "text": translated,
            "source_lang": detected_src,
            "target_lang": tl,
        }
        with self._gt_lock:
            self._gt_cache[cache_key] = dict(res)
            while len(self._gt_cache) > 256:
                self._gt_cache.popitem(last=False)
        return True, res

    def writing_tool(
        self,
        text: str = "",
        mode: str = "proofread",
        target_language: str = "",
        tone: str = "",
    ) -> dict[str, Any]:
        """Proofread, rewrite (friendly/professional/concise), summarize, compose, or API-free Google Translate."""
        src_text = text.strip()
        src_origin = "argument"
        if not src_text:
            src_text, src_origin = read_selection_or_clipboard()
        if not src_text:
            return {"ok": False, "error": "No text provided or selected on clipboard."}

        clean_mode = (mode or "proofread").strip().lower()
        clean_target = target_language.strip()
        if clean_mode == "translate":
            ok_gt, gt_payload = self.google_translate(src_text, target_language=clean_target)
            if ok_gt:
                out_gt = gt_payload["text"]
                copy_to_clipboard(out_gt)
                return {
                    "ok": True,
                    "mode": "translate",
                    "source": src_origin,
                    "model": gt_payload["model"],
                    "source_lang": gt_payload.get("source_lang", ""),
                    "target_lang": gt_payload.get("target_lang", ""),
                    "original": src_text[:300],
                    "original_full": src_text[:4000],
                    "result": out_gt,
                    "copied": True,
                }
            if not self.api_key:
                return {"ok": False, **gt_payload}

        instr = _WRITING_PROMPTS.get(clean_mode, _WRITING_PROMPTS["proofread"])
        if clean_mode == "translate":
            if clean_target and clean_target.lower() != "auto":
                instr = f"Translate naturally into {clean_target}. Return ONLY the translation."
            else:
                alt_code = next((c for c in self.preferred_languages if c.lower() != "en"), "uz")
                alt_name = self._LANG_NAMES.get(alt_code.lower(), alt_code)
                instr = (
                    f"Detect the source language cleanly: if the text is in English, translate naturally into {alt_name}; "
                    f"otherwise if it is non-English, translate naturally into English. Return ONLY the translation."
                )
        elif clean_mode == "compose" and tone.strip() and tone.strip().lower() != "auto":
            instr = f"{instr} Use a {tone.strip().lower()} tone."

        prompt_label = "INSTRUCTION" if clean_mode == "compose" else "TEXT"
        is_fast = clean_mode in self._FAST_WRITING_MODES
        ok, payload = self._generate([{"text": f"{instr}\n\n{prompt_label}:\n{src_text[:8000]}"}], fast_mode=is_fast)
        if not ok:
            return {"ok": False, **payload}

        out_text = "\n".join(
            p.get("text", "") for p in payload["parts"] if p.get("text") and not p.get("thought")
        ).strip()
        if not out_text:
            return {"ok": False, "error": "Model returned empty writing output."}

        copy_to_clipboard(out_text)
        return {
            "ok": True,
            "mode": clean_mode,
            "source": src_origin,
            "model": payload["model"],
            "original": src_text[:300],
            "original_full": "" if clean_mode == "compose" else src_text[:4000],
            "result": out_text,
            "copied": True,
        }
