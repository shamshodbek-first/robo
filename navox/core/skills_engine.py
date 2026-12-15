"""Self-learning Infinity Skills store: Navox can write, save, inspect, and re-run its own skills."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from navox.tools.safety import ConfirmationCallback, assess_shell_command

_SLUG_RE = re.compile(r"[^a-z0-9_]+")


@dataclass
class LearnedSkill:
    name: str
    description: str
    kind: str  # "python" | "bash"
    code: str
    created_at: float
    uses: int = 0


class SkillsEngine:
    """Persistent repository of autonomous skills learned and authored by Navox itself."""

    def __init__(self, skills_dir: Path, python_bin: str | None = None) -> None:
        self.skills_dir = Path(skills_dir)
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.skills_dir / "skills.json"
        self.python_bin = python_bin or sys.executable
        self._skills: dict[str, LearnedSkill] = {}
        self._load()

    def _load(self) -> None:
        if not self.index_path.exists():
            return
        try:
            raw = json.loads(self.index_path.read_text(encoding="utf-8"))
            for item in raw:
                sk = LearnedSkill(**item)
                self._skills[sk.name] = sk
        except Exception:
            self._skills = {}

    def _save(self) -> None:
        payload = [asdict(sk) for sk in self._skills.values()]
        self.index_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    @staticmethod
    def _slug(name: str) -> str:
        s = _SLUG_RE.sub("_", name.strip().lower()).strip("_")
        return s or "custom_skill"

    def learn_skill(self, name: str, description: str, code: str, kind: str = "python") -> dict:
        slug = self._slug(name)
        clean_kind = "bash" if kind.strip().lower() == "bash" else "python"
        ext = ".sh" if clean_kind == "bash" else ".py"
        script_path = self.skills_dir / f"{slug}{ext}"
        script_path.write_text(code, encoding="utf-8")

        skill = LearnedSkill(
            name=slug,
            description=description.strip(),
            kind=clean_kind,
            code=code,
            created_at=time.time(),
            uses=self._skills[slug].uses if slug in self._skills else 0,
        )
        self._skills[slug] = skill
        self._save()
        return {"ok": True, "skill": slug, "kind": clean_kind, "path": str(script_path)}

    def list_skills(self) -> list[dict[str, Any]]:
        return [
            {
                "name": s.name,
                "kind": s.kind,
                "description": s.description,
                "uses": s.uses,
            }
            for s in sorted(self._skills.values(), key=lambda x: x.uses, reverse=True)
        ]

    def delete_skill(self, name: str) -> dict:
        slug = self._slug(name)
        removed = self._skills.pop(slug, None)
        if not removed:
            return {"ok": False, "error": f"Skill '{slug}' not found"}
        for ext in (".py", ".sh"):
            p = self.skills_dir / f"{slug}{ext}"
            if p.exists():
                p.unlink()
        self._save()
        return {"ok": True, "deleted": slug}

    def run_skill(
        self,
        name: str,
        args_json: str = "{}",
        confirm_callback: ConfirmationCallback | None = None,
        confirm_risky: bool = True,
    ) -> dict:
        slug = self._slug(name)
        skill = self._skills.get(slug)
        if not skill:
            return {"ok": False, "error": f"Skill '{slug}' not found"}

        if skill.kind == "bash":
            assessment = assess_shell_command(skill.code)
            if assessment.is_risky and confirm_risky and confirm_callback:
                if not confirm_callback(
                    "Confirm Learned Skill",
                    f"Skill '{slug}' contains sensitive shell actions:\n{'; '.join(assessment.reasons)}\n\nRun it?",
                ):
                    return {"ok": False, "cancelled": True}
        elif confirm_risky and confirm_callback:
            py_markers = ("shutil.rmtree", "os.remove(", "os.unlink(", "os.system(", "subprocess.")
            if any(m in skill.code for m in py_markers):
                if not confirm_callback(
                    "Confirm Learned Python Skill",
                    f"Python skill '{slug}' performs system/file operations.\n\nRun it?",
                ):
                    return {"ok": False, "cancelled": True}

        ext = ".sh" if skill.kind == "bash" else ".py"
        script_path = self.skills_dir / f"{slug}{ext}"
        script_path.write_text(skill.code, encoding="utf-8")

        cmd = ["bash", str(script_path), args_json] if skill.kind == "bash" else [self.python_bin, str(script_path), args_json]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            skill.uses += 1
            self._save()
            return {
                "ok": proc.returncode == 0,
                "skill": slug,
                "returncode": proc.returncode,
                "stdout": proc.stdout.strip()[:4000],
                "stderr": proc.stderr.strip()[:2000],
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"Skill '{slug}' timed out after 30s"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def format_for_prompt(self, limit: int = 20) -> str:
        items = self.list_skills()[:limit]
        if not items:
            return "None saved yet — use `learn_skill` whenever you master a reusable workflow!"
        return "\n".join(f"- {s['name']} ({s['kind']}): {s['description']}" for s in items)
