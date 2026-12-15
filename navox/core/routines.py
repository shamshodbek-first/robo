"""Multi-app Apple Focus & Shortcuts style Smart Routines for Navox OS."""

from __future__ import annotations

from typing import Any

ROUTINE_PRESETS: dict[str, dict[str, Any]] = {
    "work": {
        "title": "Work Focus",
        "description": "Performance profile, DND On, Reduce Interruptions On, Night Light Off, VS Code ready",
    },
    "study": {
        "title": "Study / Deep Focus",
        "description": "Balanced profile, DND On, Reduce Interruptions On, 25m Pomodoro focus timer",
    },
    "night": {
        "title": "Night / Rest Mode",
        "description": "Night Light On (3500K), Power Saver, Volume 30%, DND On, Reduce Interruptions On",
    },
    "meeting": {
        "title": "Meeting Ready",
        "description": "Balanced profile, DND On, Reduce Interruptions On, Speaker 65%, Unmute Mic",
    },
    "normal": {
        "title": "Normal Mode",
        "description": "Balanced profile, DND Off, Reduce Interruptions Off, Night Light Off",
    },
}


class RoutineEngine:
    """Executes coordinated multi-app App Intent scenes cleanly in one command."""

    def __init__(self, system, intents, timers=None, notifications=None, on_mic_unmute=None) -> None:
        self.system = system
        self.intents = intents
        self.timers = timers
        self.notifications = notifications
        self.on_mic_unmute = on_mic_unmute

    @staticmethod
    def resolve_routine_name(raw: str) -> str:
        q = (raw or "work").strip().lower()
        for key, aliases in (
            ("work", ("work", "ish", "coding", "dev", "office")),
            ("study", ("study", "dars", "read", "pomodoro", "focus")),
            ("night", ("night", "tun", "kecha", "sleep", "uyqu", "rest")),
            ("meeting", ("meeting", "call", "zoom", "meet", "uchrashuv", "majlis")),
            ("normal", ("normal", "off", "reset", "oddiy", "disable")),
        ):
            if any(a in q for a in aliases):
                return key
        return "work"

    def run_routine(self, routine: str = "work", project_name: str = "") -> dict[str, Any]:
        key = self.resolve_routine_name(routine)
        preset = ROUTINE_PRESETS[key]
        steps: list[str] = []

        if key == "work":
            p = self.intents.control_power_profile("performance")
            steps.append(f"{'✓' if p.get('ok') else '•'} Power Profile: Performance")
            d = self.system.set_do_not_disturb(True)
            steps.append(f"{'✓' if d.get('ok') else '•'} Do Not Disturb: ON")
            self.intents.set_night_light(False)
            steps.append("✓ Night Light: OFF")
            if self.notifications is not None:
                self.notifications.set_reduce_interruptions(True)
                steps.append("✓ Reduce Interruptions: ON")
            if project_name.strip():
                vs = self.intents.open_vscode_project(project_name.strip())
                if vs.get("ok"):
                    steps.append(f"✓ VS Code opened: {vs.get('name', project_name)}")

        elif key == "study":
            p = self.intents.control_power_profile("balanced")
            steps.append(f"{'✓' if p.get('ok') else '•'} Power Profile: Balanced")
            d = self.system.set_do_not_disturb(True)
            steps.append(f"{'✓' if d.get('ok') else '•'} Do Not Disturb: ON")
            if self.notifications is not None:
                self.notifications.set_reduce_interruptions(True)
                steps.append("✓ Reduce Interruptions: ON")
            if self.timers is not None:
                self.timers.create_timer(1500, "Deep Study")
                steps.append("✓ 25:00 Deep Study Timer started")

        elif key == "night":
            self.intents.set_night_light(True, temperature=3500)
            steps.append("✓ Night Light: Warm (3500K)")
            p = self.intents.control_power_profile("power-saver")
            steps.append(f"{'✓' if p.get('ok') else '•'} Power Profile: Power Saver")
            v = self.system.set_volume("set", 30)
            steps.append(f"{'✓' if v.get('ok') else '•'} Volume: 30%")
            d = self.system.set_do_not_disturb(True)
            steps.append(f"{'✓' if d.get('ok') else '•'} Do Not Disturb: ON")
            if self.notifications is not None:
                self.notifications.set_reduce_interruptions(True)

        elif key == "meeting":
            p = self.intents.control_power_profile("balanced")
            steps.append(f"{'✓' if p.get('ok') else '•'} Power Profile: Balanced")
            d = self.system.set_do_not_disturb(True)
            steps.append(f"{'✓' if d.get('ok') else '•'} Do Not Disturb: ON")
            v = self.system.set_volume("set", 65)
            steps.append(f"{'✓' if v.get('ok') else '•'} Volume: 65%")
            if self.notifications is not None:
                self.notifications.set_reduce_interruptions(True)
                steps.append("✓ Reduce Interruptions: ON")
            if self.on_mic_unmute:
                self.on_mic_unmute()
                steps.append("✓ Mic Ready")

        else:  # normal
            d = self.system.set_do_not_disturb(False)
            steps.append(f"{'✓' if d.get('ok') else '•'} Do Not Disturb: OFF")
            self.intents.set_night_light(False)
            steps.append("✓ Night Light: OFF")
            p = self.intents.control_power_profile("balanced")
            steps.append(f"{'✓' if p.get('ok') else '•'} Power Profile: Balanced")
            if self.notifications is not None:
                self.notifications.set_reduce_interruptions(False)
                steps.append("✓ Reduce Interruptions: OFF")

        return {
            "ok": True,
            "routine": key,
            "title": preset["title"],
            "description": preset["description"],
            "steps": steps,
        }
