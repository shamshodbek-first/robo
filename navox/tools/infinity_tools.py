"""Infinity capabilities: dynamic Python execution, HTTP API client, UI timing, and KDE window focus."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

from navox.tools.safety import ConfirmationCallback


class InfinityTools:
    """Provides open-ended computation, API integration, and KDE window orchestration."""

    def __init__(
        self,
        confirm_callback: ConfirmationCallback | None = None,
        confirm_risky: bool = True,
        python_bin: str | None = None,
        api_key: str = "",
        text_model: str = "gemini-2.5-flash",
    ) -> None:
        self.confirm_callback = confirm_callback
        self.confirm_risky = confirm_risky
        self.python_bin = python_bin or sys.executable
        self.api_key = api_key
        self.text_model = text_model

    def deep_analyze(self, question: str, context: str = "") -> dict:
        """Run deep reasoning/code/log analysis via Gemini reasoning models with automatic fallback."""
        q = question.strip()
        if not q:
            return {"ok": False, "error": "Empty question for deep analysis"}
        if not self.api_key:
            return {"ok": False, "error": "GEMINI_API_KEY missing"}

        prompt = f"{q}\n\nCONTEXT:\n{context[:16000]}" if context.strip() else q
        candidates = []
        for m in (
            self.text_model,
            "gemini-2.5-flash",
            "gemini-2.5-pro",
            "gemini-2.0-flash",
        ):
            if m and m not in candidates:
                candidates.append(m)

        last_err = "unknown error"
        for model in candidates:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={self.api_key}"
            body = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.2},
            }
            try:
                resp = requests.post(url, json=body, timeout=22)
                if resp.status_code in (429, 503):
                    last_err = f"{model} HTTP {resp.status_code}"
                    continue
                if not resp.ok:
                    last_err = f"{model} HTTP {resp.status_code}: {resp.text[:220]}"
                    continue
                data = resp.json()
                parts = (
                    ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                )
                text = "\n".join(p.get("text", "") for p in parts if p.get("text") and not p.get("thought")).strip()
                if text:
                    return {"ok": True, "model": model, "analysis": text[:6000]}
            except Exception as exc:
                last_err = f"{model}: {exc}"
        return {"ok": False, "error": f"Deep analysis fallback exhausted: {last_err}"}

    def run_python_code(self, code: str, timeout_sec: int = 20) -> dict:
        """Execute a dynamic Python script in Navox's venv and return stdout/stderr."""
        src = code.strip()
        if not src:
            return {"ok": False, "error": "Empty Python code"}

        risky_markers = ("shutil.rmtree", "os.remove(", "os.unlink(", "sudo ", "pacman -R")
        if self.confirm_risky and any(m in src for m in risky_markers) and self.confirm_callback:
            if not self.confirm_callback(
                "Confirm Dynamic Python",
                f"Code performs file/system modifications:\n{src[:320]}\n\nAllow execution?",
            ):
                return {"ok": False, "cancelled": True}

        try:
            proc = subprocess.run(
                [self.python_bin, "-c", src],
                capture_output=True,
                text=True,
                timeout=max(1, min(timeout_sec, 45)),
            )
            return {
                "ok": proc.returncode == 0,
                "returncode": proc.returncode,
                "stdout": proc.stdout.strip()[:4000],
                "stderr": proc.stderr.strip()[:2000],
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"Python execution timed out after {timeout_sec}s"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def http_request(
        self,
        url: str,
        method: str = "GET",
        headers_json: str = "{}",
        body_json: str = "",
    ) -> dict:
        """Make any HTTP/REST API call (GET/POST/PUT/DELETE) and return status + body."""
        target = url.strip()
        if not target.startswith(("http://", "https://")):
            target = "https://" + target
        try:
            headers = json.loads(headers_json) if headers_json.strip() else {}
        except json.JSONDecodeError:
            headers = {}

        json_payload = None
        data_payload = None
        if body_json.strip():
            try:
                json_payload = json.loads(body_json)
            except json.JSONDecodeError:
                data_payload = body_json

        try:
            resp = requests.request(
                method=method.strip().upper() or "GET",
                url=target,
                headers=headers,
                json=json_payload,
                data=data_payload,
                timeout=12,
            )
            return {
                "ok": resp.ok,
                "status_code": resp.status_code,
                "url": target,
                "body": resp.text[:4500],
            }
        except Exception as exc:
            return {"ok": False, "error": f"HTTP request failed: {exc}"}

    def wait_seconds(self, seconds: float = 1.0) -> dict:
        """Pause briefly (0.1s - 10s) between UI automation steps so apps finish opening/rendering."""
        dur = max(0.1, min(10.0, float(seconds)))
        time.sleep(dur)
        return {"ok": True, "waited_seconds": dur}

    def _run_kwin_window_action(self, query: str, action: str = "focus") -> dict:
        from navox.core.native_bridge import list_processes_native
        from navox.core.system_profiler import APP_ALIASES

        q = query.strip().lower()
        if not q:
            return {"ok": False, "error": "Empty window query"}

        # Verify candidate process terms so we don't blindly report success on nonexistent apps
        terms = [q]
        for alias, mapped in APP_ALIASES.items():
            if alias == q or alias in q:
                terms.extend(mapped)
        procs = list_processes_native(100) or []
        proc_match = any(
            t in str(p.get("name", "")).lower() or t in str(p.get("cmd", "")).lower()
            for p in procs
            for t in terms
        )

        if shutil.which("qdbus6"):
            try:
                script_name = f"navox_win_{int(time.time() * 1000)}"
                tmp = Path(tempfile.gettempdir()) / f"{script_name}.js"
                body_js = (
                    "    w.closeWindow();\n"
                    if action == "close"
                    else "    w.minimized = false; w.keepAbove = false; workspace.activeWindow = w;\n"
                )
                js = (
                    "const terms = " + json.dumps(terms) + ";\n"
                    "const wins = workspace.windowList();\n"
                    "let hit = '';\n"
                    "for (let i = 0; i < wins.length; i++) {\n"
                    "  const w = wins[i];\n"
                    "  const cap = (w.caption || '').toLowerCase();\n"
                    "  const cls = (w.resourceClass || '').toLowerCase();\n"
                    "  if (cls.includes('navox')) continue;\n"
                    "  if (terms.some(t => cap.includes(t) || cls.includes(t))) {\n"
                    + body_js +
                    "    hit = w.resourceClass + '|' + w.caption;\n"
                    + ("    continue;\n" if action == "close" else "    break;\n") +
                    "  }\n"
                    "}\n"
                )
                tmp.write_text(js, encoding="utf-8")
                subprocess.run(
                    ["qdbus6", "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting.loadScript", str(tmp), script_name],
                    capture_output=True,
                    timeout=3,
                )
                subprocess.run(
                    ["qdbus6", "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting.start"],
                    capture_output=True,
                    timeout=3,
                )
                subprocess.run(
                    ["qdbus6", "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting.unloadScript", script_name],
                    capture_output=True,
                    timeout=3,
                )
                tmp.unlink(missing_ok=True)
                time.sleep(0.12)
                if procs and not proc_match and action == "focus":
                    return {"ok": False, "error": f"No running window matching '{query}'."}
                return {"ok": True, "action": action, "query": q, "method": "kwin_scripting"}
            except Exception:
                pass

        return {"ok": False, "error": "KWin DBus window control unavailable."}

    def focus_window(self, query: str) -> dict:
        """Bring a matching window (e.g. 'telegram', 'code', 'firefox') to focus on KDE Plasma 6."""
        return self._run_kwin_window_action(query, action="focus")

    def close_window(self, query: str) -> dict:
        """Gracefully ask KWin to close matching window(s) (preserves session state cleanly)."""
        return self._run_kwin_window_action(query, action="close")
