"""Unified Tool Registry: schemas for Gemini Live + Infinity Skills + Timers + Rich Cards."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re
import time
from typing import Any, Callable

from navox.config import NavoxConfig
from navox.core.app_intents import AppIntentsEngine
from navox.core.apple_suite import AppleIntelligenceSuite
from navox.core.memory import MemoryEngine
from navox.core.notifications import NotificationMonitor
from navox.core.routines import RoutineEngine
from navox.core.skills_engine import SkillsEngine
from navox.core.spotlight import (
    CurrencyRateStore,
    evaluate_math,
    parse_currency_query,
    parse_unit_query,
    resolve_time_query,
)
from navox.core.system_profiler import SystemProfiler
from navox.core.timers import TimerManager
from navox.tools.files_shell import FileShellTools
from navox.tools.infinity_tools import InfinityTools
from navox.tools.input_control import WaylandInputController
from navox.tools.safety import ConfirmationCallback
from navox.tools.system_tools import SystemTools
from navox.tools.vision_tools import VisionTools
from navox.tools.web_tools import WebTools


@dataclass
class ToolOutcome:
    """Result returned by executing a tool, separating model JSON from binary attachments."""

    payload: dict[str, Any]
    image_bytes: bytes | None = None
    image_mime: str = "image/jpeg"


class ToolRegistry:
    """Registers system, keyboard, Infinity Skills, timers, web, vision, and memory tools."""

    def __init__(
        self,
        config: NavoxConfig,
        profiler: SystemProfiler,
        memory: MemoryEngine,
        timers: TimerManager | None = None,
        skills: SkillsEngine | None = None,
        confirm_callback: ConfirmationCallback | None = None,
        on_tool_event: Callable[[str, str], None] | None = None,
        on_rich_card: Callable[[dict[str, Any]], None] | None = None,
        on_live_vision_toggle: Callable[[bool], None] | None = None,
        on_sleep_requested: Callable[[], None] | None = None,
        on_clear_cards: Callable[[], None] | None = None,
        on_clear_chat: Callable[[], None] | None = None,
        on_captions_control: Callable[[str], None] | None = None,
        on_reminders_changed: Callable[[], None] | None = None,
        notifications: NotificationMonitor | None = None,
        intents: AppIntentsEngine | None = None,
    ) -> None:
        self.config = config
        self.profiler = profiler
        self.memory = memory
        self.timers = timers or TimerManager()
        self.skills = skills or SkillsEngine(config.data_dir / "skills")
        self.confirm_callback = confirm_callback
        self.on_tool_event = on_tool_event
        self.on_rich_card = on_rich_card
        self.on_live_vision_toggle = on_live_vision_toggle
        self.on_sleep_requested = on_sleep_requested
        self.on_clear_cards = on_clear_cards
        self.on_clear_chat = on_clear_chat
        self.on_captions_control = on_captions_control
        self.on_reminders_changed = on_reminders_changed
        self.fx = CurrencyRateStore(config.data_dir / "currency_rates.json")

        self.system = SystemTools(
            profiler=profiler,
            confirm_callback=confirm_callback,
            confirm_risky=config.confirm_risky_commands,
        )
        self.files = FileShellTools(
            confirm_callback=confirm_callback,
            confirm_risky=config.confirm_risky_commands,
        )
        self.infinity = InfinityTools(
            confirm_callback=confirm_callback,
            confirm_risky=config.confirm_risky_commands,
            api_key=config.gemini_api_key,
            text_model=config.text_model,
        )
        self.input_ctrl = WaylandInputController()
        self.web = WebTools()
        self.vision = VisionTools()
        self.apple = AppleIntelligenceSuite(
            api_key=config.gemini_api_key,
            text_model=config.text_model,
            output_dir=config.data_dir / "generated",
            preferred_languages=config.preferred_languages,
        )
        self.notifications = notifications or NotificationMonitor(config.db_path, apple_suite=self.apple)
        self.intents = intents or AppIntentsEngine()
        self.routines = RoutineEngine(
            system=self.system,
            intents=self.intents,
            timers=self.timers,
            notifications=self.notifications,
        )

        self._handlers: dict[str, Callable[..., dict[str, Any]]] = {
            "get_system_status": lambda **kw: self.system.get_system_status(),
            "list_installed_apps": self.system.list_installed_apps,
            "open_application": self.system.open_application,
            "list_running_apps": self.system.list_running_apps,
            "close_application": self.system.close_application,
            "open_url": self.system.open_url,
            "set_volume": self.system.set_volume,
            "set_brightness": self.system.set_brightness,
            "media_control": self._media_control,
            "play_media": self._play_media,
            "clipboard_action": self.system.clipboard_action,
            "send_notification": self.system.send_notification,
            "set_do_not_disturb": self.system.set_do_not_disturb,
            "list_directory": self.files.list_directory,
            "find_files": self.files.find_files,
            "search_system": self.files.search_system,
            "read_file": self.files.read_file,
            "edit_file_text": self.files.edit_file_text,
            "open_path": self.files.open_path,
            "run_shell_command": self.files.run_shell_command,
            "get_screen_resolution": self.input_ctrl.get_screen_resolution,
            "mouse_move": self.input_ctrl.mouse_move,
            "mouse_click": self._mouse_click,
            "mouse_scroll": self.input_ctrl.mouse_scroll,
            "mouse_drag": self.input_ctrl.mouse_drag,
            "keyboard_type": self.input_ctrl.keyboard_type,
            "keyboard_press": self.input_ctrl.keyboard_press,
            "run_python_code": self.infinity.run_python_code,
            "deep_analyze": self.infinity.deep_analyze,
            "http_request": self.infinity.http_request,
            "wait_seconds": self.infinity.wait_seconds,
            "focus_window": self.infinity.focus_window,
            "learn_skill": self.skills.learn_skill,
            "list_skills": lambda **kw: {"ok": True, "skills": self.skills.list_skills()},
            "run_skill": self._run_skill,
            "delete_skill": self.skills.delete_skill,
            "set_timer": self._set_timer,
            "cancel_timer": self._cancel_timer,
            "web_search": self.web.web_search,
            "image_search": self.web.image_search,
            "fetch_webpage": self.web.fetch_webpage,
            "get_weather": self.web.get_weather,
            "capture_screen": self._capture_screen,
            "click_text": self._click_text,
            "toggle_live_vision": self._toggle_live_vision,
            "go_to_sleep": self._go_to_sleep,
            "remember_fact": self._remember_fact,
            "forget_fact": self._forget_fact,
            "search_memory": self._search_memory,
            "index_documents": self._index_documents,
            "set_reminder": self._set_reminder,
            "list_reminders": self._list_reminders,
            "cancel_reminder": self._cancel_reminder,
            "complete_reminder": self._complete_reminder,
            "snooze_reminder": self._snooze_reminder,
            "get_current_time": self._get_current_time,
            "convert_currency": self._convert_currency,
            "calculate": self._calculate,
            "show_info_card": self._show_info_card,
            "clear_results": self._clear_results,
            "writing_tool": self._writing_tool,
            "summarize_notifications": self._summarize_notifications,
            "control_bluetooth": self._control_bluetooth,
            "control_wifi": self._control_wifi,
            "get_now_playing": self._get_now_playing,
            "open_vscode_project": self._open_vscode_project,
            "control_power_profile": self._control_power_profile,
            "set_night_light": self._set_night_light,
            "lock_screen": self._lock_screen,
            "open_telegram": self._open_telegram,
            "note_action": self._note_action,
            "get_agenda": self._get_agenda,
            "run_routine": self._run_routine,
            # Unified consolidated tools (used by Gemini Live schema)
            "manage_app": self._manage_app,
            "device_control": self._device_control,
            "clipboard_notify": self._clipboard_notify,
            "mouse_action": self._mouse_action,
            "keyboard_action": self._keyboard_action,
            "memory_action": self._memory_action,
            "schedule_action": self._schedule_action,
            "web_query": self._web_query,
            "utility_card": self._utility_card,
            "files_action": self._files_action,
        }
        if self.config.developer_mode_enabled:
            self._handlers["git_project_status"] = self._git_project_status
            self._handlers["control_docker"] = self._control_docker
            self._handlers["dev_tools"] = self._dev_tools

    def _run_skill(self, name: str, args_json: str = "{}") -> dict:
        return self.skills.run_skill(
            name=name,
            args_json=args_json,
            confirm_callback=self.confirm_callback,
            confirm_risky=self.config.confirm_risky_commands,
        )

    def _set_timer(self, duration_seconds: float, label: str = "Timer") -> dict:
        timer = self.timers.create_timer(duration_seconds=duration_seconds, label=label)
        return {"ok": True, "timer": timer}

    def _cancel_timer(self, timer_id: int | None = None, label: str = "") -> dict:
        removed = self.timers.cancel_matching(timer_id=timer_id, label_query=label)
        return {"ok": bool(removed), "cancelled": removed, "count": len(removed)}

    def _adjust_timer(self, timer_id: int, delta_seconds: float) -> dict:
        updated = self.timers.adjust_timer(timer_id=int(timer_id), delta_seconds=float(delta_seconds))
        return {"ok": updated is not None, "timer": updated}

    def _toggle_live_vision(self, enabled: bool = True) -> dict:
        if self.on_live_vision_toggle:
            self.on_live_vision_toggle(bool(enabled))
        return {"ok": True, "live_vision_enabled": bool(enabled)}

    def _go_to_sleep(self) -> dict:
        if self.on_sleep_requested:
            self.on_sleep_requested()
        return {"ok": True, "status": "entering_standby_sleep"}

    def _remember_fact(self, key: str, value: str, category: str = "general") -> dict:
        self.memory.remember_fact(key=key, value=value, category=category)
        return {"ok": True, "saved": {"key": key, "value": value, "category": category}}

    def _forget_fact(self, key: str) -> dict:
        removed = self.memory.forget_fact(key)
        return {"ok": removed, "key": key}

    def _search_memory(self, query: str) -> dict:
        res = self.memory.search_memory(query)
        return {"ok": True, **res}

    def _index_documents(self, directory: str = "") -> dict:
        if directory.strip():
            from pathlib import Path

            stats = self.memory.index_directory(Path(directory))
            return {"ok": "error" not in stats, **stats}
        summary = {}
        for d in self.config.indexed_dirs:
            summary[str(d)] = self.memory.index_directory(d)
        return {"ok": True, "indexed": summary}

    def _notify_reminders_changed(self) -> None:
        if self.on_reminders_changed:
            try:
                self.on_reminders_changed()
            except Exception:
                pass

    def _set_reminder(
        self, message: str, delay_seconds: float | None = None, due_at_iso: str | None = None
    ) -> dict:
        rem = self.memory.add_reminder(message=message, delay_seconds=delay_seconds, due_at_iso=due_at_iso)
        self._notify_reminders_changed()
        pending = self.memory.list_reminders(include_triggered=False)
        return {
            "ok": True,
            "id": rem.id,
            "message": rem.message,
            "due_at": datetime.fromtimestamp(rem.due_at).strftime("%Y-%m-%d %H:%M:%S"),
            "reminders": pending,
        }

    def _list_reminders(self) -> dict:
        return {"ok": True, "reminders": self.memory.list_reminders(include_triggered=False)}

    def _cancel_reminder(self, reminder_id: int | None = None, query: str = "") -> dict:
        deleted = self.memory.delete_reminder(reminder_id=reminder_id, query=query)
        self._notify_reminders_changed()
        pending = self.memory.list_reminders(include_triggered=False)
        if not deleted:
            return {"ok": False, "error": "No matching reminder found.", "reminders": pending}
        return {"ok": True, "deleted": deleted, "count": len(deleted), "reminders": pending}

    def _complete_reminder(self, reminder_id: int | None = None, query: str = "") -> dict:
        done = self.memory.complete_reminder(reminder_id=reminder_id, query=query)
        self._notify_reminders_changed()
        pending = self.memory.list_reminders(include_triggered=False)
        if done is None:
            return {"ok": False, "error": "No matching active reminder found.", "reminders": pending}
        return {"ok": True, "completed": done, "reminders": pending}

    def _snooze_reminder(
        self,
        reminder_id: int | None = None,
        query: str = "",
        delay_seconds: float | None = 600.0,
        due_at_iso: str | None = None,
        new_message: str | None = None,
    ) -> dict:
        updated = self.memory.snooze_reminder(
            reminder_id=reminder_id,
            query=query,
            delay_seconds=delay_seconds,
            due_at_iso=due_at_iso,
            new_message=new_message,
        )
        self._notify_reminders_changed()
        pending = self.memory.list_reminders(include_triggered=False)
        if updated is None:
            return {"ok": False, "error": "No matching reminder found to reschedule.", "reminders": pending}
        return {"ok": True, "updated": updated, "reminders": pending}

    def _get_current_time(self, city_or_timezone: str = "") -> dict:
        return resolve_time_query(city_or_timezone)

    def _convert_currency(self, amount: float, from_currency: str, to_currency: str = "UZS") -> dict:
        return self.fx.convert(amount=float(amount), src=from_currency, dst=to_currency, fetch_if_stale=True)

    def _calculate(self, expression: str) -> dict:
        fx = parse_currency_query(expression, store=self.fx)
        if fx and fx.get("ok"):
            return {"kind": "currency", **fx}
        unit = parse_unit_query(expression)
        if unit and unit.get("ok"):
            return {"kind": "unit", **unit}
        math_res = evaluate_math(expression)
        if math_res and math_res.get("ok"):
            return {"kind": "math", **math_res}
        return {"ok": False, "error": f"Could not evaluate expression: {expression}"}

    def _show_info_card(
        self,
        title: str,
        main_value: str,
        subtitle: str = "",
        category: str = "Spotlight",
        details: list[str] | None = None,
        action_url: str = "",
    ) -> dict:
        card_data = {
            "category": category.strip() or "Spotlight",
            "title": title.strip(),
            "main_value": main_value.strip(),
            "subtitle": subtitle.strip(),
            "details": [str(x) for x in (details or [])[:5]],
            "action_url": action_url.strip(),
        }
        return {"ok": True, "card": card_data}

    def _clear_results(self) -> dict:
        if self.on_clear_cards:
            self.on_clear_cards()
        return {"ok": True, "cleared": True}

    def _clear_chat(self) -> dict:
        if self.on_clear_chat:
            self.on_clear_chat()
        return {"ok": True, "cleared_chat": True}

    def _writing_tool(self, text: str = "", mode: str = "proofread", target_language: str = "", tone: str = "") -> dict:
        return self.apple.writing_tool(text=text, mode=mode, target_language=target_language, tone=tone)

    def _summarize_notifications(self, limit: int = 25) -> dict:
        return self.notifications.summarize_priority(limit=limit)

    def _control_bluetooth(self, action: str = "status", device: str = "") -> dict:
        return self.intents.control_bluetooth(action=action, device=device)

    def _control_wifi(self, action: str = "status", network: str = "") -> dict:
        return self.intents.control_wifi(action=action, network=network)

    def _get_now_playing(self) -> dict:
        return self.intents.get_now_playing()

    def _media_control(self, action: str = "play_pause") -> dict:
        act = (action or "play_pause").strip().lower()
        if act == "status":
            return {"_card_kind": "get_now_playing", **self.intents.get_now_playing()}
        res = self.system.media_control(action=act)
        if not res.get("ok"):
            key_map = {
                "play_pause": "playpause",
                "play": "playpause",
                "pause": "playpause",
                "stop": "playpause",
                "next": "nextsong",
                "previous": "prevsong",
            }
            k = key_map.get(act)
            if k:
                k_res = self.input_ctrl.keyboard_press(k)
                if k_res.get("ok"):
                    return {"ok": True, "action": action, "method": f"hardware_key:{k}"}
        return res

    def _play_media(self, query: str = "", app: str = "spotify") -> dict:
        return self.intents.play_media(query=query, app=app)

    def _open_vscode_project(self, project_name: str = "") -> dict:
        return self.intents.open_vscode_project(project_name=project_name)

    def _git_project_status(self, project_name: str = "") -> dict:
        return self.intents.git_project_status(project_name=project_name)

    def _control_docker(self, action: str = "status", container: str = "") -> dict:
        return self.intents.control_docker(action=action, container=container)

    def _control_power_profile(self, profile: str = "") -> dict:
        return self.intents.control_power_profile(profile=profile)

    def _set_night_light(self, enabled: bool | None = None, temperature: int = 3800) -> dict:
        return self.intents.set_night_light(enabled=enabled, temperature=temperature)

    def _lock_screen(self) -> dict:
        return self.intents.lock_screen()

    def _capture_screen(
        self,
        max_width: int = 1440,
        show_grid: bool = True,
        region: list[int] | None = None,
    ) -> dict:
        return self.vision.capture_screen(
            max_width=max_width,
            show_grid=show_grid,
            region=region,
            last_click=self.input_ctrl.last_click_px,
        )

    def _verify_click_result(self, click_res: dict, before_thumb: list[int] | None) -> dict:
        if not click_res.get("ok"):
            return click_res
        time.sleep(0.42)
        after_thumb = self.vision.screen_luma_thumb()
        changed = None
        if before_thumb and after_thumb and len(before_thumb) == len(after_thumb):
            diff = sum(abs(a - b) for a, b in zip(before_thumb, after_thumb)) / float(len(before_thumb))
            changed = diff >= 1.2
        shot = self.vision.capture_screen(
            max_width=1280,
            show_grid=True,
            last_click=self.input_ctrl.last_click_px,
        )
        out = {**click_res, "verified_screen_changed": changed}
        if shot.get("ok") and shot.get("_image_bytes"):
            out["_image_bytes"] = shot["_image_bytes"]
            out["_mime_type"] = shot.get("_mime_type", "image/jpeg")
        return out

    def _mouse_click(
        self,
        button: str = "left",
        x: float | None = None,
        y: float | None = None,
        double_click: bool = False,
        normalized: bool = False,
    ) -> dict:
        before_thumb = self.vision.screen_luma_thumb()
        click_res = self.input_ctrl.mouse_click(
            button=button,
            x=x,
            y=y,
            double_click=double_click,
            normalized=normalized,
        )
        return self._verify_click_result(click_res, before_thumb)

    def _click_text(
        self,
        text: str,
        button: str = "left",
        double_click: bool = False,
        region: list[int] | None = None,
    ) -> dict:
        found = self.vision.find_text_on_screen(text, region=region)
        if not found.get("ok") or not found.get("matches"):
            return found
        before_thumb = self.vision.screen_luma_thumb()
        top = found["matches"][0]
        click_res = self.input_ctrl.mouse_click(
            button=button,
            x=top["x"],
            y=top["y"],
            double_click=double_click,
            normalized=False,
        )
        verified = self._verify_click_result(click_res, before_thumb)
        return {
            **verified,
            "matched_text": top["text"],
            "nx": top["nx"],
            "ny": top["ny"],
            "alternatives": found["matches"][1:4],
        }

    def _open_telegram(self, target: str = "") -> dict:
        clean = (target or "").strip()
        if not clean:
            return self.intents.open_telegram(target="")
        if clean.startswith("@") and re.fullmatch(r"@[A-Za-z0-9_]{4,32}", clean):
            return self.intents.open_telegram(target=clean)
        # Contact display name: open Telegram and search contacts directly (never resolve as public @username)
        launch_res = self.intents.open_telegram(target="")
        time.sleep(0.55)
        foc = self.infinity.focus_window("telegram")
        if not foc.get("ok"):
            time.sleep(1.1)
            foc = self.infinity.focus_window("telegram")
        if foc.get("ok"):
            time.sleep(0.18)
            self.input_ctrl.keyboard_press("esc")
            time.sleep(0.10)
            self.input_ctrl.keyboard_press("ctrl+f")
            time.sleep(0.18)
            self.input_ctrl.keyboard_type(clean, clear_first=True)
            time.sleep(0.60)
            self.input_ctrl.keyboard_press("down")
            time.sleep(0.08)
            self.input_ctrl.keyboard_press("enter")
            return {"ok": True, "opened": "telegram_search", "contact": clean}
        return launch_res

    def _note_action(self, action: str = "list", title: str = "", content: str = "", query: str = "") -> dict:
        return self.intents.note_action(action=action, title=title, content=content, query=query)

    def _get_agenda(self) -> dict:
        rems = self.memory.list_reminders(include_triggered=False)
        tms = self.timers.list_timers()
        return {"ok": True, "reminders": rems, "timers": tms, "count": len(rems) + len(tms)}

    def _run_routine(self, routine: str = "work", project_name: str = "") -> dict:
        return self.routines.run_routine(routine=routine, project_name=project_name)

    def _manage_app(self, action: str = "open", app_name: str = "", target: str = "") -> dict:
        act = (action or "open").strip().lower()
        name = (app_name or "").strip()
        tgt = (target or "").strip()
        if act in {"open", "launch"}:
            if name.lower() == "telegram" or (tgt and ("telegram" in name.lower() or tgt.startswith("@"))):
                return self._open_telegram(tgt or ("" if name.lower() == "telegram" else name))
            if not name and tgt:
                return self.system.open_url(tgt)
            return self.system.open_application(name or tgt)
        if act == "focus":
            return self.infinity.focus_window(name or tgt)
        if act == "close":
            q = (name or tgt).strip()
            q_low = q.lower()
            if q_low in {"tab", "current tab", "browser tab", "active tab"}:
                for br in ("firefox", "google-chrome", "chromium", "brave"):
                    foc = self.infinity.focus_window(br)
                    if foc.get("ok"):
                        time.sleep(0.12)
                        res = self.input_ctrl.keyboard_press("ctrl+w")
                        return {"ok": bool(res.get("ok")), "closed": "active_browser_tab", "browser": br}
                return {"ok": False, "error": "No active browser window found to close tab."}
            proc_res = self.system.close_application(q)
            if proc_res.get("ok"):
                return proc_res
            win_res = self.infinity.close_window(q)
            if win_res.get("ok"):
                return win_res
            return proc_res
        if act == "list_installed":
            return self.system.list_installed_apps(filter_text=name or tgt)
        if act == "list_running":
            return self.system.list_running_apps()
        if act == "open_url":
            return self.system.open_url(tgt or name)
        return {"ok": False, "error": f"Unknown manage_app action: {action}"}

    def _device_control(self, target: str = "status", action: str = "status", value: str = "") -> dict:
        tgt = (target or "status").strip().lower()
        act = (action or "status").strip().lower()
        val = str(value or "").strip()
        if tgt in {"status", "telemetry", "system"}:
            res = self.system.get_system_status()
            return {"_card_kind": "get_system_status", **res}
        if tgt == "volume":
            lvl = int(re.sub(r"[^\d]", "", val) or 0) if val else None
            return self.system.set_volume(action=act if act != "status" else "get", level_percent=lvl)
        if tgt == "brightness":
            lvl = int(re.sub(r"[^\d]", "", val) or 0) if val else None
            return self.system.set_brightness(action=act if act != "status" else "get", level_percent=lvl)
        if tgt == "bluetooth":
            res = self.intents.control_bluetooth(action=act, device=val)
            return {"_card_kind": "control_bluetooth", **res}
        if tgt == "wifi":
            res = self.intents.control_wifi(action=act, network=val)
            return {"_card_kind": "control_wifi", **res}
        if tgt in {"power", "power_profile"}:
            res = self.intents.control_power_profile(profile=val or ("" if act == "status" else act))
            return {"_card_kind": "control_power_profile", **res}
        if tgt == "night_light":
            en = True if act in {"on", "enable", "true"} else (False if act in {"off", "disable", "false"} else None)
            temp = int(val) if val.isdigit() else 3800
            return self.intents.set_night_light(enabled=en, temperature=temp)
        if tgt == "dnd":
            en = act not in {"off", "disable", "false"}
            return self.system.set_do_not_disturb(enabled=en)
        if tgt == "lock":
            return self.intents.lock_screen()
        if tgt in {"captions", "subtitle", "subtitles"}:
            norm_act = act if act in {"on", "off", "toggle", "status", "enable", "disable"} else "toggle"
            if self.on_captions_control:
                self.on_captions_control(norm_act)
            return {"ok": True, "target": "captions", "action": norm_act}
        return {"ok": False, "error": f"Unknown device_control target: {target}"}

    def _clipboard_notify(self, action: str = "copy", text: str = "", title: str = "Navox AI") -> dict:
        act = (action or "copy").strip().lower()
        if act == "notify":
            return self.system.send_notification(title=title or "Navox AI", message=text)
        return self.system.clipboard_action(action=act, text=text)

    def _mouse_action(
        self,
        action: str = "click",
        x: float | None = None,
        y: float | None = None,
        end_x: float | None = None,
        end_y: float | None = None,
        button: str = "left",
        double_click: bool = False,
        normalized: bool = True,
        direction: str = "down",
        amount: int = 3,
    ) -> dict:
        act = (action or "click").strip().lower()
        if act == "resolution":
            return self.input_ctrl.get_screen_resolution()
        if act == "move":
            if x is None or y is None:
                return {"ok": False, "error": "x and y required for move"}
            return self.input_ctrl.mouse_move(x=x, y=y, normalized=normalized)
        if act == "drag":
            if None in (x, y, end_x, end_y):
                return {"ok": False, "error": "x, y, end_x, end_y required for drag"}
            return self.input_ctrl.mouse_drag(start_x=x, start_y=y, end_x=end_x, end_y=end_y, normalized=normalized)  # type: ignore[arg-type]
        if act == "scroll":
            return self.input_ctrl.mouse_scroll(amount=amount, direction=direction)
        return self._mouse_click(button=button, x=x, y=y, double_click=double_click, normalized=normalized)

    def _keyboard_action(
        self,
        action: str = "type",
        text: str = "",
        shortcut: str = "",
        press_enter: bool = False,
        clear_first: bool = False,
    ) -> dict:
        act = (action or "type").strip().lower()
        if act == "press":
            return self.input_ctrl.keyboard_press(shortcut or text)
        return self.input_ctrl.keyboard_type(text=text, press_enter=press_enter, clear_first=clear_first)

    def _memory_action(
        self,
        action: str = "search",
        key: str = "",
        value: str = "",
        category: str = "general",
        query: str = "",
        directory: str = "",
    ) -> dict:
        act = (action or "search").strip().lower()
        if act == "remember":
            return self._remember_fact(key=key, value=value, category=category)
        if act == "forget":
            return self._forget_fact(key=key or query)
        if act == "index_docs":
            return self._index_documents(directory=directory)
        return self._search_memory(query=query or key)

    def _schedule_action(
        self,
        action: str = "set_timer",
        duration_seconds: float = 0.0,
        timer_id: int = 0,
        reminder_id: int = 0,
        label: str = "Timer",
        message: str = "",
        query: str = "",
        delay_seconds: float | None = None,
        due_at_iso: str | None = None,
    ) -> dict:
        act = (action or "set_timer").strip().lower()
        if act == "set_timer":
            return self._set_timer(duration_seconds=duration_seconds or (delay_seconds or 60.0), label=label or message or "Timer")
        if act == "cancel_timer":
            return self._cancel_timer(timer_id=int(timer_id) if timer_id else None, label=query or label or message)
        if act == "adjust_timer":
            return self._adjust_timer(timer_id=int(timer_id), delta_seconds=float(duration_seconds or delay_seconds or 60.0))
        if act in {"set_reminder", "add_reminder"}:
            res = self._set_reminder(message=message or label or query, delay_seconds=delay_seconds, due_at_iso=due_at_iso)
            return {"_card_kind": "reminders_card", **res}
        if act in {"list_reminders", "list", "reminders"}:
            return {"_card_kind": "reminders_card", **self._list_reminders()}
        if act in {"cancel_reminder", "delete_reminder", "remove_reminder"}:
            res = self._cancel_reminder(reminder_id=int(reminder_id) if reminder_id else None, query=query or message or label)
            return {"_card_kind": "reminders_card", **res}
        if act in {"complete_reminder", "done_reminder"}:
            res = self._complete_reminder(reminder_id=int(reminder_id) if reminder_id else None, query=query or message or label)
            return {"_card_kind": "reminders_card", **res}
        if act in {"snooze_reminder", "reschedule_reminder", "update_reminder"}:
            res = self._snooze_reminder(
                reminder_id=int(reminder_id) if reminder_id else None,
                query=query,
                delay_seconds=delay_seconds if delay_seconds is not None else (duration_seconds or 600.0),
                due_at_iso=due_at_iso,
                new_message=message or None,
            )
            return {"_card_kind": "reminders_card", **res}
        if act == "agenda":
            res = self._get_agenda()
            return {"_card_kind": "get_agenda", **res}
        return {"ok": False, "error": f"Unknown schedule_action: {action}"}

    def _web_query(
        self,
        action: str = "search",
        query: str = "",
        url: str = "",
        location: str = "",
        max_results: int = 5,
    ) -> dict:
        act = (action or "search").strip().lower()
        if act == "images":
            return {"_card_kind": "image_search", **self.web.image_search(query=query, max_results=max_results)}
        if act == "fetch":
            return self.web.fetch_webpage(url=url or query)
        if act == "weather":
            return {"_card_kind": "get_weather", **self.web.get_weather(city=location or query)}
        return {"_card_kind": "web_search", **self.web.web_search(query=query, max_results=max_results)}

    def _utility_card(
        self,
        kind: str = "info",
        expression: str = "",
        amount: float = 1.0,
        from_currency: str = "",
        to_currency: str = "UZS",
        city_or_timezone: str = "",
        title: str = "",
        main_value: str = "",
        subtitle: str = "",
        category: str = "Spotlight",
        details: list[str] | None = None,
        action_url: str = "",
    ) -> dict:
        k = (kind or "info").strip().lower()
        if k == "time":
            return {"_card_kind": "get_current_time", **self._get_current_time(city_or_timezone or title)}
        if k == "currency":
            if not from_currency.strip() and expression.strip():
                return {"_card_kind": "calculate", **self._calculate(expression)}
            return {"_card_kind": "convert_currency", **self._convert_currency(amount=amount, from_currency=from_currency, to_currency=to_currency)}
        if k == "math":
            return {"_card_kind": "calculate", **self._calculate(expression)}
        if k == "clear":
            return self._clear_results()
        if k in {"clear_chat", "clear_history"}:
            return self._clear_chat()
        return {
            "_card_kind": "show_info_card",
            **self._show_info_card(
                title=title,
                main_value=main_value,
                subtitle=subtitle,
                category=category,
                details=details,
                action_url=action_url,
            ),
        }

    def _files_action(
        self,
        action: str = "list",
        path: str = "",
        pattern: str = "",
        query: str = "",
        target_text: str = "",
        replacement_text: str = "",
        start_line: int = 1,
        max_lines: int = 120,
        show_hidden: bool = False,
    ) -> dict:
        act = (action or "list").strip().lower()
        if act == "list":
            return self.files.list_directory(path=path or "~", show_hidden=show_hidden)
        if act == "find":
            return self.files.find_files(query=pattern or query, directory=path or "~")
        if act == "search_system":
            return self.files.search_system(query=query or pattern)
        if act == "read":
            return self.files.read_file(path=path, start_line=start_line, max_lines=max_lines)
        if act == "edit":
            return self.files.edit_file_text(path=path, target_text=target_text, replacement_text=replacement_text)
        if act == "open":
            return self.files.open_path(path=path)
        return {"ok": False, "error": f"Unknown files_action: {action}"}

    def _dev_tools(
        self,
        action: str = "git_status",
        code: str = "",
        project_name: str = "",
        container: str = "",
        url: str = "",
        method: str = "GET",
        question: str = "",
        context: str = "",
    ) -> dict:
        act = (action or "git_status").strip().lower()
        if act == "run_python":
            return self.infinity.run_python_code(code=code)
        if act == "vscode":
            return self._open_vscode_project(project_name=project_name)
        if act == "git_status":
            return {"_card_kind": "git_project_status", **self._git_project_status(project_name=project_name)}
        if act == "docker":
            return {"_card_kind": "control_docker", **self._control_docker(action=method or "status", container=container)}
        if act == "http":
            return self.infinity.http_request(url=url, method=method)
        if act == "deep_analyze":
            return self.infinity.deep_analyze(question=question, context=context)
        if act == "skill_list":
            return {"ok": True, "skills": self.skills.list_skills()}
        if act == "skill_run":
            return self._run_skill(name=project_name or question, args_json=context or "{}")
        if act == "skill_learn":
            return self.skills.learn_skill(
                name=project_name or "custom_skill",
                description=question or "Learned workflow",
                code=code,
                kind=method if method.lower() in {"bash", "python"} else "python",
            )
        if act == "skill_delete":
            return self.skills.delete_skill(name=project_name or question)
        return {"ok": False, "error": f"Unknown dev_tools action: {action}"}

    def _emit_rich_cards(self, name: str, raw: dict[str, Any]) -> None:
        if not self.on_rich_card or not raw.get("ok"):
            return
        if name == "web_search" and raw.get("results"):
            self.on_rich_card(
                {
                    "type": "sources",
                    "query": raw.get("query", ""),
                    "items": raw["results"][:4],
                }
            )
        elif name == "image_search" and raw.get("images"):
            self.on_rich_card(
                {
                    "type": "images",
                    "query": raw.get("query", ""),
                    "items": raw["images"][:4],
                }
            )
        elif name == "capture_screen" and raw.get("path"):
            self.on_rich_card(
                {
                    "type": "images",
                    "query": "Screen Capture",
                    "items": [{"title": "Current Screen", "local_path": raw["path"], "url": raw["path"]}],
                }
            )
        elif name == "get_weather":
            self.on_rich_card({"type": "weather", "data": raw})
        elif name == "get_system_status" and raw.get("status"):
            self.on_rich_card({"type": "telemetry", "data": raw["status"]})
        elif name == "get_current_time":
            self.on_rich_card({"type": "clock", "data": raw})
        elif name == "convert_currency":
            self.on_rich_card(
                {
                    "type": "hero",
                    "data": {
                        "category": f"CURRENCY • {str(raw.get('source', 'FX')).upper()}",
                        "title": f"{raw.get('amount')} {raw.get('from_currency')} → {raw.get('to_currency')}",
                        "main_value": raw.get("formatted", ""),
                        "subtitle": raw.get("rate_text", ""),
                    },
                }
            )
        elif name == "calculate":
            if raw.get("kind") == "currency":
                self._emit_rich_cards("convert_currency", raw)
            elif raw.get("kind") == "unit":
                self.on_rich_card(
                    {
                        "type": "hero",
                        "data": {
                            "category": f"UNIT • {str(raw.get('category', 'CONVERT')).upper()}",
                            "title": raw.get("input", ""),
                            "main_value": raw.get("output", ""),
                        },
                    }
                )
            else:
                self.on_rich_card(
                    {
                        "type": "hero",
                        "data": {
                            "category": "CALCULATOR",
                            "title": raw.get("expression", ""),
                            "main_value": raw.get("formatted", ""),
                        },
                    }
                )
        elif name == "show_info_card" and raw.get("card"):
            self.on_rich_card({"type": "hero", "data": raw["card"]})
        elif name == "writing_tool":
            res_txt = raw.get("result", "")
            self.on_rich_card(
                {
                    "type": "hero",
                    "data": {
                        "category": f"WRITING TOOLS • {str(raw.get('mode', 'proofread')).upper()}",
                        "title": "Refined & copied to clipboard",
                        "main_value": res_txt[:180],
                        "subtitle": res_txt[180:400] if len(res_txt) > 180 else "",
                        "replace_text": res_txt,
                        "original_text": str(raw.get("original_full") or ""),
                    },
                }
            )
        elif name == "run_routine":
            self.on_rich_card(
                {
                    "type": "hero",
                    "data": {
                        "category": "FOCUS ROUTINE",
                        "title": raw.get("description", ""),
                        "main_value": raw.get("title", "Routine Active"),
                        "details": raw.get("steps", [])[:5],
                    },
                }
            )
        elif name == "summarize_notifications":
            self.on_rich_card(
                {
                    "type": "hero",
                    "data": {
                        "category": "PRIORITY NOTIFICATIONS",
                        "title": raw.get("title", "Notification Digest"),
                        "main_value": raw.get("summary", ""),
                        "details": raw.get("highlights", []),
                    },
                }
            )
        elif name == "get_now_playing":
            active = bool(raw.get("active"))
            player = str(raw.get("player", "Media") or "Media").title()
            status = str(raw.get("status", "Idle") or "Idle")
            details = [x for x in (raw.get("album", ""),) if x]
            self.on_rich_card(
                {
                    "type": "hero",
                    "data": {
                        "category": "NOW PLAYING",
                        "title": f"{player} • {status}" if active else "Media Player",
                        "main_value": raw.get("title", "Nothing Playing") if active else "Nothing Playing",
                        "subtitle": raw.get("artist", "") or raw.get("summary", ""),
                        "details": details,
                    },
                }
            )
        elif name == "control_bluetooth":
            devs = raw.get("devices") or []
            details = [f"{'●' if d.get('connected') else '○'} {d.get('name', '')}" for d in devs[:5]]
            main = (
                f"{raw.get('device', '')}: {raw.get('action', '')}"
                if raw.get("device")
                else ("Bluetooth On" if raw.get("powered") else "Bluetooth Status")
            )
            self.on_rich_card(
                {
                    "type": "hero",
                    "data": {
                        "category": "BLUETOOTH",
                        "title": "Paired Devices",
                        "main_value": main,
                        "details": details,
                    },
                }
            )
        elif name == "control_wifi":
            nets = raw.get("networks") or []
            conns = raw.get("connections") or []
            details = [f"{'★ ' if n.get('active') else ''}{n.get('ssid', '')} ({n.get('signal', '')}%)" for n in nets[:5]]
            if not details and conns:
                details = [c.replace(":", " • ") for c in conns[:4]]
            main = (
                f"Connected: {raw.get('connected', '')}"
                if raw.get("connected")
                else ("Wi-Fi Enabled" if raw.get("wifi_enabled", True) else "Wi-Fi Off")
            )
            self.on_rich_card(
                {
                    "type": "hero",
                    "data": {
                        "category": "WI-FI",
                        "title": "Wireless Connectivity",
                        "main_value": main,
                        "details": details,
                    },
                }
            )
        elif name == "git_project_status":
            if raw.get("repo"):
                r = raw["repo"]
                self.on_rich_card(
                    {
                        "type": "hero",
                        "data": {
                            "category": "GIT REPOSITORY",
                            "title": f"{r['name']} ({r['branch']})",
                            "main_value": f"{r['dirty']} uncommitted" if r.get("dirty") else "Clean working tree",
                            "details": raw.get("recent_commits", [])[:4],
                        },
                    }
                )
            elif raw.get("repos"):
                details = [f"{r['name']} ({r['branch']}) • {r['dirty']} dirty" for r in raw["repos"][:5]]
                self.on_rich_card(
                    {
                        "type": "hero",
                        "data": {
                            "category": "GIT PROJECTS",
                            "title": "~/Projects Repositories",
                            "main_value": f"{len(raw['repos'])} repos",
                            "details": details,
                        },
                    }
                )
        elif name == "control_docker":
            ctrs = raw.get("containers") or []
            details = [f"{c['name']} • {c['status']}" for c in ctrs[:5]]
            self.on_rich_card(
                {
                    "type": "hero",
                    "data": {
                        "category": "DOCKER",
                        "title": "Containers",
                        "main_value": raw.get("container", f"{len(ctrs)} containers"),
                        "details": details,
                    },
                }
            )
        elif name == "control_power_profile":
            self.on_rich_card(
                {
                    "type": "hero",
                    "data": {
                        "category": "POWER PROFILE",
                        "title": "Performance Mode",
                        "main_value": str(raw.get("profile") or "unknown").title(),
                    },
                }
            )
        elif name == "note_action":
            if raw.get("content"):
                self.on_rich_card(
                    {
                        "type": "hero",
                        "data": {
                            "category": "NOTES",
                            "title": raw.get("title", "Note"),
                            "main_value": raw["content"][:220],
                        },
                    }
                )
            elif raw.get("notes"):
                self.on_rich_card(
                    {
                        "type": "hero",
                        "data": {
                            "category": "NOTES",
                            "title": "Saved Notes",
                            "main_value": f"{len(raw['notes'])} notes",
                            "details": [f"{n['title']}: {n['preview'][:42]}" for n in raw["notes"][:5]],
                        },
                    }
                )
            elif raw.get("action") == "saved":
                self.on_rich_card(
                    {
                        "type": "hero",
                        "data": {
                            "category": "NOTE SAVED",
                            "title": raw.get("title", "Quick Note"),
                            "main_value": "Saved to ~/Documents/Notes",
                        },
                    }
                )
        elif name in {"reminders_card", "set_reminder", "list_reminders"}:
            self.on_rich_card(
                {
                    "type": "reminders",
                    "reminders": raw.get("reminders") or [],
                    "highlight_id": raw.get("id") or (raw.get("updated") or {}).get("id"),
                }
            )
        elif name == "get_agenda":
            rems = raw.get("reminders") or []
            tms = raw.get("timers") or []
            if rems:
                self.on_rich_card({"type": "reminders", "reminders": rems, "timers": tms})
            else:
                tms_txt = [f"⏱ {t.get('label', 'Timer')} ({t.get('remaining_seconds', 0)}s)" for t in tms[:4]]
                self.on_rich_card(
                    {
                        "type": "hero",
                        "data": {
                            "category": "AGENDA & REMINDERS",
                            "title": "Upcoming Schedule",
                            "main_value": f"{len(tms_txt)} active" if tms_txt else "Clear schedule",
                            "details": tms_txt or ["No pending reminders or timers."],
                        },
                    }
                )

    def execute(self, name: str, args: dict[str, Any] | None = None) -> ToolOutcome:
        handler = self._handlers.get(name)
        if handler is None:
            return ToolOutcome(payload={"ok": False, "error": f"Unknown tool: {name}"})

        if self.on_tool_event:
            self.on_tool_event(name, "running")

        try:
            raw = handler(**(args or {}))
        except TypeError as exc:
            raw = {"ok": False, "error": f"Invalid arguments for {name}: {exc}"}
        except Exception as exc:
            raw = {"ok": False, "error": f"Tool {name} failed: {exc}"}

        card_name = str(raw.pop("_card_kind", None) or name)
        image_bytes = raw.pop("_image_bytes", None)
        image_mime = raw.pop("_mime_type", "image/jpeg")

        if self.on_tool_event:
            self.on_tool_event(name, "done" if raw.get("ok") else "error")

        self._emit_rich_cards(card_name, raw)

        return ToolOutcome(payload=raw, image_bytes=image_bytes, image_mime=image_mime)

    def gemini_function_declarations(self) -> list[dict[str, Any]]:
        """Return Gemini BidiGenerateContent compatible consolidated functionDeclarations (~22 clean core tools)."""
        decls: list[dict[str, Any]] = [
            {
                "name": "manage_app",
                "description": (
                    "Launch, focus, close, or list desktop apps and open URLs/Telegram chats. "
                    "action: 'open' | 'focus' | 'close' | 'list_installed' | 'list_running' | 'open_url'. "
                    "For Telegram chat lookup, pass app_name='telegram' and target='@handle or contact name'."
                ),
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {"type": "STRING"},
                        "app_name": {"type": "STRING"},
                        "target": {"type": "STRING"},
                    },
                    "required": ["action"],
                },
            },
            {
                "name": "device_control",
                "description": (
                    "Control or inspect Linux/KDE laptop hardware & settings. "
                    "target: 'status' | 'volume' | 'brightness' | 'bluetooth' | 'wifi' | 'power_profile' | 'night_light' | 'dnd' | 'captions' | 'lock'. "
                    "action: 'status' | 'set' | 'up' | 'down' | 'mute' | 'unmute' | 'on' | 'off' | 'toggle' | 'list' | 'connect' | 'disconnect'. "
                    "value: percentage, Bluetooth device name, Wi-Fi SSID, or power profile ('power-saver'|'balanced'|'performance')."
                ),
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "target": {"type": "STRING"},
                        "action": {"type": "STRING"},
                        "value": {"type": "STRING"},
                    },
                    "required": ["target"],
                },
            },
            {
                "name": "clipboard_notify",
                "description": "Read/write system clipboard or send a KDE desktop notification. action: 'copy' | 'paste' | 'notify'.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {"type": "STRING"},
                        "text": {"type": "STRING"},
                        "title": {"type": "STRING"},
                    },
                    "required": ["action"],
                },
            },
            {
                "name": "media_control",
                "description": "Control active media or inspect now playing track. action: 'play_pause' | 'play' | 'pause' | 'next' | 'previous' | 'stop' | 'status'.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"action": {"type": "STRING"}},
                    "required": ["action"],
                },
            },
            {
                "name": "play_media",
                "description": (
                    "Search and play music or videos. "
                    "app: 'spotify' (music), 'youtube' (opens youtube.com video/search), 'youtube_music' (opens music.youtube.com). "
                    "Use app='youtube' whenever user asks for YouTube or a video!"
                ),
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "query": {"type": "STRING"},
                        "app": {"type": "STRING"},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "capture_screen",
                "description": "Capture screen with optional 0..1000 coordinate grid (`show_grid=true`) or zoomed crop `region=[x1,y1,x2,y2]`.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "max_width": {"type": "INTEGER"},
                        "show_grid": {"type": "BOOLEAN"},
                        "region": {"type": "ARRAY", "items": {"type": "INTEGER"}},
                    },
                },
            },
            {
                "name": "click_text",
                "description": "Find visible UI text (button, tab, contact, link) on screen via native C++ OCR and click its exact center.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "text": {"type": "STRING"},
                        "button": {"type": "STRING"},
                        "double_click": {"type": "BOOLEAN"},
                        "region": {"type": "ARRAY", "items": {"type": "INTEGER"}},
                    },
                    "required": ["text"],
                },
            },
            {
                "name": "mouse_action",
                "description": (
                    "Control pointer natively on Wayland via uinput (`normalized=true` for 0..1000 capture_screen grid). "
                    "action: 'click' | 'move' | 'drag' | 'scroll' | 'resolution'."
                ),
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {"type": "STRING"},
                        "x": {"type": "NUMBER"},
                        "y": {"type": "NUMBER"},
                        "end_x": {"type": "NUMBER"},
                        "end_y": {"type": "NUMBER"},
                        "button": {"type": "STRING"},
                        "double_click": {"type": "BOOLEAN"},
                        "normalized": {"type": "BOOLEAN"},
                        "direction": {"type": "STRING"},
                        "amount": {"type": "INTEGER"},
                    },
                    "required": ["action"],
                },
            },
            {
                "name": "keyboard_action",
                "description": "Type Unicode/Uzbek/ASCII text or press a key/shortcut (`ctrl+f`, `ctrl+l`, `enter`, `esc`, `alt+tab`, `down`, `up`). action: 'type' | 'press'.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {"type": "STRING"},
                        "text": {"type": "STRING"},
                        "shortcut": {"type": "STRING"},
                        "press_enter": {"type": "BOOLEAN"},
                        "clear_first": {"type": "BOOLEAN"},
                    },
                    "required": ["action"],
                },
            },
            {
                "name": "toggle_live_vision",
                "description": "Turn continuous live screen viewing ON (`true`) or OFF (`false`).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"enabled": {"type": "BOOLEAN"}},
                    "required": ["enabled"],
                },
            },
            {
                "name": "wait_seconds",
                "description": "Pause briefly (0.1 to 10s) for windows or pages to load.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"seconds": {"type": "NUMBER"}},
                    "required": ["seconds"],
                },
            },
            {
                "name": "go_to_sleep",
                "description": "Return Navox to hidden standby mode ONLY when explicitly asked to sleep/bye.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "memory_action",
                "description": "Save, delete, search personal facts/documents (RAG), or index local docs. action: 'remember' | 'forget' | 'search' | 'index_docs'.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {"type": "STRING"},
                        "key": {"type": "STRING"},
                        "value": {"type": "STRING"},
                        "category": {"type": "STRING"},
                        "query": {"type": "STRING"},
                        "directory": {"type": "STRING"},
                    },
                    "required": ["action"],
                },
            },
            {
                "name": "note_action",
                "description": "Manage Markdown notes in ~/Documents/Notes. action: 'save' | 'edit' | 'list' | 'read' | 'delete' | 'search'.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {"type": "STRING"},
                        "title": {"type": "STRING"},
                        "content": {"type": "STRING"},
                        "query": {"type": "STRING"},
                    },
                    "required": ["action"],
                },
            },
            {
                "name": "schedule_action",
                "description": (
                    "Full lifecycle control for countdown timers, persistent reminders, and agenda. "
                    "action: 'set_timer' | 'cancel_timer' | 'adjust_timer' | 'set_reminder' | 'list_reminders' | "
                    "'cancel_reminder' | 'complete_reminder' | 'snooze_reminder' | 'update_reminder' | 'agenda'. "
                    "For due_at_iso pass ISO datetime, local 'HH:MM', or relative '+15m'/'2h'."
                ),
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {"type": "STRING"},
                        "duration_seconds": {"type": "NUMBER"},
                        "timer_id": {"type": "INTEGER"},
                        "reminder_id": {"type": "INTEGER"},
                        "label": {"type": "STRING"},
                        "message": {"type": "STRING"},
                        "query": {"type": "STRING"},
                        "delay_seconds": {"type": "NUMBER"},
                        "due_at_iso": {"type": "STRING"},
                    },
                    "required": ["action"],
                },
            },
            {
                "name": "writing_tool",
                "description": "Proofread, rewrite ('friendly'|'professional'|'concise'), summarize, translate, or compose text from scratch.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "text": {"type": "STRING"},
                        "mode": {"type": "STRING"},
                        "target_language": {"type": "STRING"},
                        "tone": {"type": "STRING"},
                    },
                },
            },
            {
                "name": "summarize_notifications",
                "description": "Summarize recent desktop notifications into a concise priority digest card.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"limit": {"type": "INTEGER"}},
                },
            },
            {
                "name": "run_routine",
                "description": "Activate a coordinated Focus mode ('work', 'study', 'night', 'meeting', 'normal').",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "routine": {"type": "STRING"},
                        "project_name": {"type": "STRING"},
                    },
                    "required": ["routine"],
                },
            },
            {
                "name": "web_query",
                "description": "Search the web, search images, read a webpage URL, or check weather. action: 'search' | 'images' | 'fetch' | 'weather'.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {"type": "STRING"},
                        "query": {"type": "STRING"},
                        "url": {"type": "STRING"},
                        "location": {"type": "STRING"},
                        "max_results": {"type": "INTEGER"},
                    },
                    "required": ["action"],
                },
            },
            {
                "name": "utility_card",
                "description": "Display a rich Spotlight card for world clock (`time`), currency FX (`currency`), math/units (`math`), custom info (`info`), clear cards (`clear`), or clear chat bubbles (`clear_chat`).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "kind": {"type": "STRING"},
                        "expression": {"type": "STRING"},
                        "amount": {"type": "NUMBER"},
                        "from_currency": {"type": "STRING"},
                        "to_currency": {"type": "STRING"},
                        "city_or_timezone": {"type": "STRING"},
                        "title": {"type": "STRING"},
                        "main_value": {"type": "STRING"},
                        "subtitle": {"type": "STRING"},
                        "category": {"type": "STRING"},
                        "details": {"type": "ARRAY", "items": {"type": "STRING"}},
                        "action_url": {"type": "STRING"},
                    },
                    "required": ["kind"],
                },
            },
            {
                "name": "files_action",
                "description": "Inspect or edit local files cleanly. action: 'list' | 'find' | 'search_system' | 'read' | 'edit' | 'open'.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {"type": "STRING"},
                        "path": {"type": "STRING"},
                        "pattern": {"type": "STRING"},
                        "query": {"type": "STRING"},
                        "target_text": {"type": "STRING"},
                        "replacement_text": {"type": "STRING"},
                        "start_line": {"type": "INTEGER"},
                        "max_lines": {"type": "INTEGER"},
                        "show_hidden": {"type": "BOOLEAN"},
                    },
                    "required": ["action"],
                },
            },
            {
                "name": "run_shell_command",
                "description": "Run a bash command on the laptop (destructive commands ask confirmation).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "command": {"type": "STRING"},
                        "working_dir": {"type": "STRING"},
                    },
                    "required": ["command"],
                },
            },
        ]
        if self.config.developer_mode_enabled:
            decls.append(
                {
                    "name": "dev_tools",
                    "description": "Developer tools: Python (`run_python`), VS Code (`vscode`), Git (`git_status`), Docker (`docker`), HTTP (`http`), deep analysis (`deep_analyze`), or reusable skills (`skill_list`|`skill_run`|`skill_learn`|`skill_delete`).",
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {
                            "action": {"type": "STRING"},
                            "code": {"type": "STRING"},
                            "project_name": {"type": "STRING"},
                            "container": {"type": "STRING"},
                            "url": {"type": "STRING"},
                            "method": {"type": "STRING"},
                            "question": {"type": "STRING"},
                            "context": {"type": "STRING"},
                        },
                        "required": ["action"],
                    },
                }
            )
        return decls
