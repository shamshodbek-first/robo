"""Two-tier safety guard for shell commands and destructive system actions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

# Patterns that require explicit user confirmation before execution
_RISKY_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(^|\s|;|&&|\|\|)(sudo|doas|su)\b"), "Requires elevated privileges (sudo/doas)"),
    (re.compile(r"(^|\s|;|&&|\|\|)rm\b"), "Deletes files or directories (rm)"),
    (re.compile(r"(^|\s|;|&&|\|\|)(rmdir|shred|unlink)\b"), "Removes files or directories"),
    (re.compile(r"(^|\s|;|&&|\|\|)(mkfs|fdisk|parted|gdisk|dd|wipefs)\b"), "Disk/partition modification"),
    (re.compile(r"(^|\s|;|&&|\|\|)(shutdown|reboot|poweroff|halt|init\s+0|init\s+6)\b"), "System power/reboot action"),
    (re.compile(r"systemctl\s+(stop|disable|restart|mask|poweroff|reboot)"), "Changes running system services"),
    (re.compile(r"pacman\s+(-R|-Syu|-S\b)"), "Modifies system packages via pacman"),
    (re.compile(r"(^|\s)(chmod|chown)\s+-R\b"), "Recursive permission/ownership change"),
    (re.compile(r"(^|\s)(kill|pkill|killall)\b"), "Terminates running processes"),
    (re.compile(r"\|\s*(sh|bash|zsh|fish)\b"), "Pipes remote/generated script directly to shell"),
    (re.compile(r">\s*/(etc|boot|usr|var|dev)/"), "Writes directly to system directory"),
]


@dataclass
class SafetyAssessment:
    is_risky: bool
    reasons: list[str]


def assess_shell_command(command: str) -> SafetyAssessment:
    """Assess whether a shell command requires explicit user confirmation."""
    cmd = command.strip()
    reasons: list[str] = []
    for pattern, reason in _RISKY_PATTERNS:
        if pattern.search(cmd):
            reasons.append(reason)
    return SafetyAssessment(is_risky=bool(reasons), reasons=reasons)


ConfirmationCallback = Callable[[str, str], bool]
