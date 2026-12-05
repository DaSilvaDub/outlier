"""Defensive drive scores stay out of the offensive rates, and pace bins round half up."""

from collections import Counter
from datetime import UTC, datetime

import pytest

from outlier_nfl.drive_sim import OUTCOMES
from outlier_nfl.external.drives import matchup_receipts


def _receipt(specs: list[tuple[dict[tuple[int, int], int], dict[tuple[int, int], int]]]) -> dict:
    games = {
        f"g{i}": {("PHI", "DAL"): Counter(phi), ("DAL", "PHI"): Counter(dal)}
        for i, (phi, dal) in enumerate(specs)
    }
    records = matchup_receipts(
        [{"eventId": "E1", "startTime": "2026-10-04T17:00:00+00:00"}],
        games,
        [
            {
                "game_id": gid,
                "home_team": "PHI",
                "away_team": "DAL",
                "home_score": 21,
                "away_score": 17,
                "kickoff_utc": "2026-09-01T17:00:00+00:00",
            }
            for gid in games
        ],
        datetime(2026, 10, 4, 16, tzinfo=UTC),
        lambda _event: ("PHI", "DAL"),
    )
    assert len(records) == 1
    return records[0]


def _weight(record: dict, outcome: tuple[int, int]) -> float:
    return record["simulation"]["inputs"]["home"][OUTCOMES.index(outcome)]


def test_defensive_touchdown_mass_is_not_renormalized_into_offense() -> None:
    """10 of 45 drives are (7, 0) and 10 are (0, 7); the TD rate stays 10/45."""
    specs: list[tuple[dict[tuple[int, int], int], dict[tuple[int, int], int]]] = [
        ({(7, 0): 3, (0, 7): 3, (0, 0): 6}, {(0, 0): 5}),
        ({(7, 0): 3, (0, 7): 2, (0, 0): 6}, {(0, 0): 5}),
        ({(7, 0): 2, (0, 7): 3, (0, 0): 6}, {(0, 0): 5}),
        ({(7, 0): 2, (0, 7): 2, (0, 0): 7}, {(0, 0): 5}),
    ]
    record = _receipt(specs)
    assert record["status"] == "RESEARCH_ONLY"
    assert _weight(record, (7, 0)) == pytest.approx(10 / 45)
    assert (0, 7) in OUTCOMES
    assert _weight(record, (0, 7)) == pytest.approx(10 / 45)
    coverage = record["drive_coverage"]["PHI"]
    assert coverage["offense_supported"] == 45
    assert coverage["offense_excluded"] == 0
    assert sum(record["simulation"]["inputs"]["home"]) == pytest.approx(1.0)


def test_pace_bins_round_half_up() -> None:
    """10.5 and 12.5 land on 11 and 13; an integer 12 stays on 12."""
    specs = [
        ({(0, 0): home_n}, {(0, 0): away_n})
        for home_n, away_n in ((10, 11), (11, 10), (12, 13), (12, 12))
    ]
    record = _receipt(specs)
    assert record["status"] == "RESEARCH_ONLY"
    bins = {8 + i: share for i, share in enumerate(record["simulation"]["inputs"]["drives"])}
    assert bins[10] == pytest.approx(0.0)
    assert bins[11] == pytest.approx(0.5)
    assert bins[12] == pytest.approx(0.25)
    assert bins[13] == pytest.approx(0.25)
