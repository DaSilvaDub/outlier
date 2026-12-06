"""Shared read-only helpers for CTG hub files: number parsing and newest-file-per-team lookup."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from outlier_nba.ingest.ctg import _BLANK

_FILE_DATE = re.compile(r"_(\d{2})_(\d{2})_(\d{4})\.json$")


def num(value: Any) -> float | None:
    """A float from ``27.7``, ``'+3.9'`` or ``'28.9%'``; ``None`` for blanks and non-numbers."""
    if isinstance(value, bool) or value is None:
        return None
    text = str(value).strip()
    if text.lower() in _BLANK:
        return None
    try:
        number = float(text.replace("+", "").replace("%", ""))
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _file_stamp(path: Path) -> tuple[int, int, int]:
    m = _FILE_DATE.search(path.name)
    return (int(m[3]), int(m[1]), int(m[2])) if m else (0, 0, 0)


def newest_by_team(
    root: Path,
    globs: Iterable[str],
    *,
    rank: Callable[[Path], tuple[int, ...] | None] | None = None,
) -> dict[str, Path]:
    """Best file per team tricode (the folder two levels above the file).

    ``rank`` returns a sort key, or None to skip the file. Default key: the filename date.
    """
    choose: Callable[[Path], tuple[int, ...] | None] = _file_stamp if rank is None else rank
    best: dict[str, Path] = {}
    chosen: dict[str, tuple[int, ...]] = {}
    for pattern in globs:
        for path in Path(root).glob(pattern):
            key = choose(path)
            if key is None:
                continue
            team = path.parent.parent.name
            if team not in best or key > chosen[team]:
                best[team] = path
                chosen[team] = key
    return best
