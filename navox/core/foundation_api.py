"""Navox Foundation Models Framework: localhost OpenAI-compatible AI & App Intents API."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
from typing import Any

import requests

_SAFE_LOCAL_TOOLS: frozenset[str] = frozenset(
    {
        "get_system_status",
        "get_current_time",
        "calculate",
        "convert_currency",
        "search_memory",
        "get_now_playing",
        "control_bluetooth",
        "control_wifi",
        "control_power_profile",
        "git_project_status",
        "control_docker",
        "note_action",
        "summarize_notifications",
        "get_agenda",
    }
)


class FoundationApiServer:
    """Localhost HTTP server exposing Navox Foundation Models, Writing Tools, Memory & App Intents."""

    def __init__(
        self,
        apple_suite,
        memory=None,
        tools=None,
        host: str = "127.0.0.1",
        port: int = 8765,
    ) -> None:
        self.apple = apple_suite
        self.memory = memory
        self.tools = tools
        self.host = host
        self.port = int(port)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        if self._httpd is not None:
            actual_port = self._httpd.server_address[1]
            return f"http://{self.host}:{actual_port}"
        return f"http://{self.host}:{self.port}"

    @property
    def is_running(self) -> bool:
        return self._httpd is not None and self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        if self.is_running:
            return True
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                del format, args

            def _send_json(self, code: int, data: dict[str, Any]) -> None:
                raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or "0")
                if length <= 0 or length > 262_144:
                    return {}
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/health":
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "service": "navox-foundation",
                            "model": parent.apple.text_model,
                            "safe_tools": sorted(_SAFE_LOCAL_TOOLS),
                        },
                    )
                    return
                if self.path == "/v1/models":
                    self._send_json(
                        200,
                        {
                            "object": "list",
                            "data": [
                                {"id": "navox-foundation", "object": "model", "owned_by": "navox"},
                                {"id": parent.apple.text_model, "object": "model", "owned_by": "google"},
                            ],
                        },
                    )
                    return
                self._send_json(404, {"ok": False, "error": "Not found"})

            def do_POST(self) -> None:  # noqa: N802
                try:
                    body = self._read_json()
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": f"Invalid JSON: {exc}"})
                    return

                if self.path == "/v1/writing-tools":
                    res = parent.apple.writing_tool(
                        text=str(body.get("text") or ""),
                        mode=str(body.get("mode") or "proofread"),
                        target_language=str(body.get("target_language") or ""),
                    )
                    self._send_json(200 if res.get("ok") else 422, res)
                    return

                if self.path == "/v1/tools/execute":
                    name = str(body.get("tool") or "").strip()
                    args = body.get("arguments") or {}
                    if name not in _SAFE_LOCAL_TOOLS:
                        self._send_json(403, {"ok": False, "error": f"Tool '{name}' is not exposed on Foundation API."})
                        return
                    if parent.tools is None:
                        self._send_json(503, {"ok": False, "error": "Tool registry unavailable."})
                        return
                    out = parent.tools.execute(name, args if isinstance(args, dict) else {})
                    self._send_json(200, out.payload)
                    return

                if self.path == "/v1/chat/completions":
                    messages = body.get("messages") or []
                    prompt_parts: list[str] = []
                    for msg in messages[-10:]:
                        if isinstance(msg, dict) and msg.get("content"):
                            role = str(msg.get("role") or "user").upper()
                            prompt_parts.append(f"{role}: {msg['content']}")
                    if not prompt_parts and body.get("prompt"):
                        prompt_parts.append(str(body["prompt"]))
                    if not prompt_parts:
                        self._send_json(400, {"ok": False, "error": "Missing messages or prompt."})
                        return

                    if body.get("use_personal_context") and parent.memory is not None:
                        facts = parent.memory.format_facts_for_prompt()
                        if facts:
                            prompt_parts.insert(0, f"PERSONAL CONTEXT:\n{facts}")

                    ok, payload = parent.apple._generate([{"text": "\n".join(prompt_parts)[:12000]}])
                    if not ok:
                        self._send_json(502, {"ok": False, **payload})
                        return
                    txt = "\n".join(
                        p.get("text", "") for p in payload["parts"] if p.get("text") and not p.get("thought")
                    ).strip()
                    self._send_json(
                        200,
                        {
                            "id": f"nvx-{int(time.time() * 1000)}",
                            "object": "chat.completion",
                            "created": int(time.time()),
                            "model": payload["model"],
                            "choices": [{"index": 0, "message": {"role": "assistant", "content": txt}, "finish_reason": "stop"}],
                        },
                    )
                    return

                self._send_json(404, {"ok": False, "error": "Unknown endpoint"})

        try:
            self._httpd = ThreadingHTTPServer((self.host, self.port), _Handler)
            self._httpd.daemon_threads = True
            self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name="navox-foundation-api")
            self._thread.start()
            return True
        except OSError:
            self._httpd = None
            return False

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None


class FoundationClient:
    """Minimal Python SDK helper for external apps/scripts calling Navox Foundation Models API."""

    def __init__(self, base_url: str = "http://127.0.0.1:8765") -> None:
        self.base_url = base_url.rstrip("/")

    def chat(self, prompt: str, use_personal_context: bool = False, timeout: float = 20.0) -> str:
        r = requests.post(
            f"{self.base_url}/v1/chat/completions",
            json={"prompt": prompt, "use_personal_context": use_personal_context},
            timeout=timeout,
        )
        r.raise_for_status()
        return str((r.json().get("choices") or [{}])[0].get("message", {}).get("content") or "")

    def writing_tool(self, text: str, mode: str = "proofread", timeout: float = 20.0) -> dict[str, Any]:
        r = requests.post(f"{self.base_url}/v1/writing-tools", json={"text": text, "mode": mode}, timeout=timeout)
        return r.json()

    def run_tool(self, tool: str, arguments: dict[str, Any] | None = None, timeout: float = 10.0) -> dict[str, Any]:
        r = requests.post(
            f"{self.base_url}/v1/tools/execute",
            json={"tool": tool, "arguments": arguments or {}},
            timeout=timeout,
        )
        return r.json()
