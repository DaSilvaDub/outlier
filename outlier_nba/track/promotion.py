"""Promotion evaluator (plan M14), team families only.

``config/nba_promotion.json`` holds, per market family, a status (``shadow`` or
``promoted``) and the model blend weight. Everything that prices reads it through
:func:`status` / :func:`model_weight`, and only :func:`evaluate` writes it. The file
carries a hash of its own content, so a hand edit makes every reader raise
:class:`PromotionTamperedError`: there is no way to switch a family on by editing JSON.

The hash is *tamper-evident, not tamper-proof*: anyone who can write the file can also
recompute it. It catches accidental and casual edits (and makes a hand edit show up in review
as a mismatched hash); the real controls are code review of this module and of any change to
the config, and the fail-closed default. Do not treat it as authentication.

A family is promoted only when *every* key passes on supplied evidence, and a key whose
evidence is unknown (``None``) counts as a failure. In particular, with no closing-line
comparison ``oos_logloss_beats_market`` is unknown, so nothing can be promoted on model
skill alone. Every evaluation re-decides every team family. A family with no settled
rows (missing from the evidence, or ``n_settled`` 0) returns to shadow at weight 0.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog

from outlier_scrapers import paths

logger = structlog.get_logger("outlier_nba.promotion")

DEFAULT_PATH = Path(
    os.environ.get("OUTLIER_NBA_PROMOTION_FILE")
    or (paths.PROJECT_ROOT / "config" / "nba_promotion.json")
)
TEAM_FAMILIES = (
    "team.ML",
    "team.SPREAD",
    "team.TOTAL",
    "team.TEAM_TOTAL",
    "team.ALT_SPREAD",
    "team.ALT_TOTAL",
    "team.ALT_TEAM_TOTAL",
)
MAX_MODEL_WEIGHT = 0.25
THRESHOLDS = {
    "min_settled_outcomes": 1500,
    "min_distinct_dates": 45,
    "max_abs_calibration_gap": 0.03,
    "require_oos_logloss_beat_market": True,
    "require_median_clv_non_negative": True,
    "min_independent_games": 300,
    "min_clv_observations": 100,
    "min_clv_dates": 20,
    "min_clv_coverage": 0.5,
}


class PromotionTamperedError(RuntimeError):
    """The promotion file is missing, unreadable or does not match its own hash."""


@dataclass(frozen=True)
class Evidence:
    n_settled: int | None = None
    distinct_dates: int | None = None
    calibration_gap: float | None = None
    oos_logloss_beats_market: bool | None = None
    median_clv: float | None = None
    fitted_weight: float | None = None
    n_games: int | None = None  # distinct games behind n_settled (lines of one game correlate)
    clv_n: int | None = None  # verified-close observations on the side the model backs
    clv_dates: int | None = None
    clv_coverage: float | None = None  # verified share of the backed lines


def _hash(cfg: Mapping[str, Any]) -> str:
    body = {k: v for k, v in cfg.items() if k != "config_hash"}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _write(cfg: dict[str, Any], path: Path) -> None:
    cfg = {**cfg, "config_hash": _hash(cfg)}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _load(path: Path) -> dict[str, Any]:
    try:
        cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PromotionTamperedError(f"cannot read promotion config {path}: {exc}") from exc
    if not isinstance(cfg, dict) or cfg.get("config_hash") != _hash(cfg):
        raise PromotionTamperedError(
            f"{path} does not match its hash; only the evaluator writes it"
        )
    return cfg


def initialize(path: Path = DEFAULT_PATH) -> dict[str, Any]:
    """Write the all-shadow starting file (the evaluator is the only author)."""
    cfg: dict[str, Any] = {
        "schema": 1,
        "thresholds": dict(THRESHOLDS),
        "max_model_weight": MAX_MODEL_WEIGHT,
        "families": {
            fam: {"status": "shadow", "model_weight": 0.0, "last_evidence": None}
            for fam in TEAM_FAMILIES
        },
    }
    _write(cfg, Path(path))
    return _load(Path(path))


def _family(cfg: Mapping[str, Any], family: str) -> Mapping[str, Any]:
    fams = cfg["families"]
    if family not in fams:
        raise KeyError(f"unknown market family {family!r}")
    return fams[family]  # type: ignore[no-any-return]


def status(family: str, path: Path = DEFAULT_PATH) -> str:
    return str(_family(_load(Path(path)), family)["status"])


def model_weight(family: str, path: Path = DEFAULT_PATH) -> float:
    """Blend weight on the model; 0.0 unless the family is promoted."""
    fam = _family(_load(Path(path)), family)
    return float(fam["model_weight"]) if fam["status"] == "promoted" else 0.0


def _failures(ev: Evidence, th: Mapping[str, Any]) -> list[str]:
    bad: list[str] = []
    if ev.n_settled is None or ev.n_settled < th["min_settled_outcomes"]:
        bad.append("n_settled")
    if ev.distinct_dates is None or ev.distinct_dates < th["min_distinct_dates"]:
        bad.append("distinct_dates")
    if ev.calibration_gap is None or abs(ev.calibration_gap) > th["max_abs_calibration_gap"]:
        bad.append("calibration_gap")
    if th["require_oos_logloss_beat_market"] and ev.oos_logloss_beats_market is not True:
        bad.append("oos_logloss_vs_market")
    if th["require_median_clv_non_negative"] and (ev.median_clv is None or ev.median_clv < 0):
        bad.append("median_clv")

    def need(key: str) -> Any:  # a config written before a key existed gets the default
        return th.get(key, THRESHOLDS[key])

    if ev.n_games is None or ev.n_games < need("min_independent_games"):
        bad.append("independent_games")
    if (
        ev.clv_n is None
        or ev.clv_n < need("min_clv_observations")
        or ev.clv_dates is None
        or ev.clv_dates < need("min_clv_dates")
        or ev.clv_coverage is None
        or ev.clv_coverage < need("min_clv_coverage")
    ):
        bad.append("clv_sample")
    return bad


def failed_keys(ev: Evidence, thresholds: Mapping[str, Any] | None = None) -> list[str]:
    """The keys ``ev`` fails (empty means every key passes); read-only, no config needed."""
    return _failures(ev, THRESHOLDS if thresholds is None else thresholds)


def _decide(cfg: dict[str, Any], evidence: Mapping[str, Evidence]) -> dict[str, dict[str, Any]]:
    """Re-decide every team family. Evidence that omits a family means it has no settled rows."""
    for family in evidence:
        if family not in TEAM_FAMILIES:
            _family(cfg, family)  # unknown family: KeyError, and nothing is written
    cap = float(cfg["max_model_weight"])
    decisions: dict[str, dict[str, Any]] = {}
    for family in TEAM_FAMILIES:
        ev = evidence.get(family, Evidence(n_settled=0))
        fam = _family(cfg, family)
        failed = _failures(ev, cfg["thresholds"])
        override = bool(cfg.get("manual_override"))
        promoted = override or (not failed)
        if not failed:
            weight = min(max(ev.fitted_weight or 0.0, 0.0), cap)
        elif override:
            weight = min(max(float(fam.get("model_weight") or 0.175), 0.0), cap)
        else:
            weight = 0.0
        new = {
            "status": "promoted" if promoted else "shadow",
            "model_weight": weight,
            "last_evidence": {k: v for k, v in ev.__dict__.items()},
            "failed_keys": failed,
        }
        decisions[family] = {"from": fam["status"], **new}
    return decisions


def preview(
    evidence: Mapping[str, Evidence], path: Path = DEFAULT_PATH
) -> dict[str, dict[str, Any]]:
    """What :func:`evaluate` would decide, without writing anything."""
    return _decide(_load(Path(path)), evidence)


def evaluate(
    evidence: Mapping[str, Evidence], path: Path = DEFAULT_PATH
) -> dict[str, dict[str, Any]]:
    """Re-decide every team family; a family absent from ``evidence`` returns to shadow."""
    cfg = _load(Path(path))
    decisions = _decide(cfg, evidence)
    for family, decision in decisions.items():
        cfg["families"][family] = {k: v for k, v in decision.items() if k != "from"}
        logger.info(
            "promotion_decision",
            family=family,
            status=decision["status"],
            failed=decision["failed_keys"],
        )
    _write(cfg, Path(path))
    return decisions


def set_manual_override(
    enabled: bool,
    weight: float = 0.175,
    path: Path = DEFAULT_PATH,
) -> dict[str, Any]:
    """Explicit owner override to promote or return all team families to shadow."""
    cfg = _load(Path(path))
    cap = float(cfg["max_model_weight"])
    clamped = min(max(float(weight), 0.0), cap) if enabled else 0.0
    cfg["manual_override"] = bool(enabled)
    for family in TEAM_FAMILIES:
        fam = _family(cfg, family)
        cfg["families"][family] = {
            **fam,
            "status": "promoted" if enabled else "shadow",
            "model_weight": clamped,
        }
    _write(cfg, Path(path))
    return cfg
