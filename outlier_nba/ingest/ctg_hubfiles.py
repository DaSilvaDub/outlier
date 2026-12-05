"""Shared read-only helpers for CTG hub files: number parsing and newest-file-per-team lookup."""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

_FILE_DATE = re.compile(r"_(\d{2})_(\d{2})_(\d{4})\.json$")


def num(value: Any) -> float | None:
    """A float from ``27.7``, ``'+3.9'`` or ``'28.9%'``; ``None`` for blanks and non-numbers."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(str(value).replace("+", "").replace("%", ""))
    except ValueError:
        return None


def _file_stamp(path: Path) -> tuple[int, int, int]:
    m = _FILE_DATE.search(path.name)
    return (int(m[3]), int(m[1]), int(m[2])) if m else (0, 0, 0)


def newest_by_team(root: Path, globs: Iterable[str]) -> dict[str, Path]:
    """Newest dated file per team tricode (the folder two levels above the file)."""
    best: dict[str, Path] = {}
    for pattern in globs:
        for path in Path(root).glob(pattern):
            team = path.parent.parent.name
            if team not in best or _file_stamp(path) > _file_stamp(best[team]):
                best[team] = path
    return best
