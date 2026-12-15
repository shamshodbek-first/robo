"""File system exploration, autonomous system search, and safety-guarded shell tools."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from navox.tools.safety import ConfirmationCallback, assess_shell_command


class FileShellTools:
    """Handles files, notes, deep system search, and safe terminal commands on the laptop."""

    def __init__(
        self,
        confirm_callback: ConfirmationCallback | None = None,
        confirm_risky: bool = True,
    ) -> None:
        self.confirm_callback = confirm_callback
        self.confirm_risky = confirm_risky

    @staticmethod
    def _resolve(path_str: str) -> Path:
        raw = path_str.strip() or str(Path.home())
        return Path(raw).expanduser().resolve()

    def list_directory(self, path: str = "~", show_hidden: bool = False) -> dict:
        target = self._resolve(path)
        if not target.exists():
            return {"ok": False, "error": f"Path does not exist: {target}"}
        if not target.is_dir():
            return {"ok": False, "error": f"Not a directory: {target}"}

        entries = []
        for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if not show_hidden and item.name.startswith("."):
                continue
            try:
                sz = item.stat().st_size if item.is_file() else None
                kind = "dir" if item.is_dir() else "file"
            except OSError:
                sz = None
                kind = "link"
            entries.append({"name": item.name, "type": kind, "size_bytes": sz})
            if len(entries) >= 80:
                break
        return {"ok": True, "path": str(target), "entries": entries}

    def find_files(self, query: str, directory: str = "~", max_results: int = 25) -> dict:
        root = self._resolve(directory)
        if not root.exists() or not root.is_dir():
            return {"ok": False, "error": f"Directory not found: {root}"}

        q = query.strip().lower()
        if not q:
            return {"ok": False, "error": "Empty search query"}

        from navox.core.native_bridge import find_files_native

        native_hits = find_files_native(str(root), query.strip(), max_results=max_results, max_depth=6)
        if native_hits:
            return {"ok": True, "matches": native_hits}

        matches: list[dict] = []
        visited = 0
        for p in root.rglob("*"):
            visited += 1
            if visited > 35000:
                break
            if any(part.startswith(".") or part in {"node_modules", "__pycache__", ".git"} for part in p.parts):
                continue
            if q in p.name.lower():
                matches.append({"path": str(p), "type": "dir" if p.is_dir() else "file"})
                if len(matches) >= max_results:
                    break

        # Fast terminal `find` fallback if Python walk hit limit or missed hidden folders
        if not matches and shutil.which("find"):
            try:
                proc = subprocess.run(
                    ["find", str(root), "-maxdepth", "5", "-iname", f"*{query.strip()}*"],
                    capture_output=True,
                    text=True,
                    timeout=6,
                )
                for line in proc.stdout.splitlines()[:max_results]:
                    lp = Path(line)
                    matches.append({"path": line, "type": "dir" if lp.is_dir() else "file"})
            except Exception:
                pass

        return {"ok": True, "matches": matches}

    def search_system(self, query: str) -> dict:
        """Deep autonomous search via terminal: binaries, pacman packages, .desktop entries, and home files."""
        q = query.strip()
        if not q:
            return {"ok": False, "error": "Empty search query"}

        result: dict[str, object] = {"ok": True, "query": q}

        which_bin = shutil.which(q)
        result["binary_in_path"] = which_bin

        # Search .desktop files
        try:
            proc = subprocess.run(
                ["bash", "-lc", f"grep -rli {subprocess.list2cmdline([q])} /usr/share/applications ~/.local/share/applications 2>/dev/null | head -n 10"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            result["desktop_matches"] = [line for line in proc.stdout.splitlines() if line]
        except Exception:
            result["desktop_matches"] = []

        # Search Arch installed packages
        if shutil.which("pacman"):
            try:
                proc = subprocess.run(
                    ["pacman", "-Qs", q],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                lines = [l for l in proc.stdout.splitlines() if l.startswith("local/")]
                result["installed_packages"] = lines[:10]
            except Exception:
                result["installed_packages"] = []

        # Search home directory fast
        result["home_files"] = self.find_files(q, "~", max_results=12).get("matches", [])
        return result

    def read_file(self, path: str, start_line: int = 1, max_lines: int = 160) -> dict:
        target = self._resolve(path)
        if not target.exists() or not target.is_file():
            return {"ok": False, "error": f"File not found: {target}"}
        try:
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
            start_idx = max(0, int(start_line) - 1)
            count = max(1, min(int(max_lines), 300))
            clipped = lines[start_idx : start_idx + count]
            return {
                "ok": True,
                "path": str(target),
                "start_line": start_idx + 1,
                "total_lines": len(lines),
                "content": "\n".join(clipped),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def edit_file_text(self, path: str, target_text: str, replacement_text: str) -> dict:
        """Replace an exact snippet inside a local text/source/config file cleanly."""
        target = self._resolve(path)
        if not target.exists() or not target.is_file():
            return {"ok": False, "error": f"File not found: {target}"}
        if not target_text:
            return {"ok": False, "error": "target_text cannot be empty"}
        try:
            raw = target.read_text(encoding="utf-8")
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        if target_text not in raw:
            return {"ok": False, "error": "target_text not found in file (must match exactly)"}
        occurrences = raw.count(target_text)
        updated = raw.replace(target_text, replacement_text)
        try:
            target.write_text(updated, encoding="utf-8")
            return {"ok": True, "path": str(target), "replacements": occurrences}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def write_note_file(self, path: str, content: str, append: bool = False) -> dict:
        target = Path(path).expanduser()
        if not target.is_absolute():
            target = Path.home() / "Documents" / "Notes" / target
        target = target.resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            mode = "a" if append else "w"
            with target.open(mode, encoding="utf-8") as fh:
                if append and target.exists() and target.stat().st_size > 0:
                    fh.write("\n")
                fh.write(content)
            return {"ok": True, "path": str(target), "bytes": len(content.encode("utf-8"))}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_path(self, path: str) -> dict:
        target = self._resolve(path)
        if not target.exists():
            return {"ok": False, "error": f"Path not found: {target}"}
        if shutil.which("xdg-open"):
            subprocess.Popen(
                ["xdg-open", str(target)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return {"ok": True, "opened": str(target)}
        return {"ok": False, "error": "xdg-open not available"}

    def run_shell_command(self, command: str, working_dir: str = "~", timeout_sec: int = 20) -> dict:
        cmd = command.strip()
        if not cmd:
            return {"ok": False, "error": "Empty command"}

        cwd = self._resolve(working_dir)
        if not cwd.exists() or not cwd.is_dir():
            cwd = Path.home()

        assessment = assess_shell_command(cmd)
        if assessment.is_risky and self.confirm_risky:
            if self.confirm_callback is None:
                return {
                    "ok": False,
                    "blocked": True,
                    "reasons": assessment.reasons,
                    "error": "Risky command blocked because no confirmation handler is active.",
                }
            reason_txt = "; ".join(assessment.reasons)
            approved = self.confirm_callback(
                "Confirm Risky Command",
                f"Command: {cmd}\nReason: {reason_txt}\n\nAllow execution?",
            )
            if not approved:
                return {
                    "ok": False,
                    "cancelled": True,
                    "message": "User denied running this command.",
                }

        try:
            proc = subprocess.run(
                ["bash", "-lc", cmd],
                cwd=str(cwd),
                capture_output=True,
                text=True,
                timeout=max(1, min(timeout_sec, 60)),
            )
            return {
                "ok": proc.returncode == 0,
                "returncode": proc.returncode,
                "stdout": proc.stdout.strip()[:4000],
                "stderr": proc.stderr.strip()[:2000],
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"Command timed out after {timeout_sec}s"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
