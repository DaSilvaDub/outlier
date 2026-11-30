"""Centralized constants for the standalone outlier_nfl pipeline.

This module defines API endpoints, retry policies, pagination limits, and
market types for NFL betting data ingestion. Completely decoupled from
outlier_scrapers.
"""

from __future__ import annotations

import os
from pathlib import Path

# Where NFL reports (alt floors, matchup rankings, game scripts, weekly cards) are
# published. Scheduled tasks set OUTLIER_NFL_REPORTS_DIR to an untracked folder so a
# run never rewrites tracked files in the canonical checkout.
REPORTS_DIR_ENV: str = "OUTLIER_NFL_REPORTS_DIR"
DEFAULT_REPORTS_DIR: str = "reports/NFL"


def resolve_reports_dir(default: Path | str | None = None) -> Path:
    """``OUTLIER_NFL_REPORTS_DIR`` when set, else ``default`` (or ``reports/NFL``)."""
    override = os.environ.get(REPORTS_DIR_ENV, "").strip()
    if override:
        return Path(override)
    return Path(default) if default is not None else Path(DEFAULT_REPORTS_DIR)


# Outlier API Base Configuration
API_BASE_URL: str = "https://api.outlier.bet"
APP_ORIGIN: str = "https://app.outlier.bet"
LEAGUE_TOKEN: str = "NFL"
SPORT_NAME: str = "football"

# HTTP Transport & Retry Policy Settings
RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({403, 429, 500, 502, 503, 504})
MAX_RETRIES: int = 5
BASE_DELAY_SECONDS: float = 0.5
MAX_DELAY_SECONDS: float = 8.0
REQUEST_TIMEOUT_SECONDS: int = 60

# Pagination Controls
PAGINATION_MAX_PAGES: int = 60
TOKEN_PARAM_CANDIDATES: tuple[str, ...] = ("pageToken", "nextPageToken", "page_token")
NUMBER_PARAM_CANDIDATES: tuple[str, ...] = ("pageNumber", "page", "pageNo", "page_number")

# Outlier Event Market Types for NFL
MARKET_TYPE_GAMELINE: str = "GAMELINE"
MARKET_TYPE_TEAM_PROP: str = "TEAM_PROP"
MARKET_TYPE_PLAYER_PROP: str = "PLAYER_PROP"
MARKET_TYPE_GAME_PROP: str = "GAME_PROP"

NFL_GAME_MARKET_TYPES: tuple[str, ...] = (
    MARKET_TYPE_GAMELINE,
    MARKET_TYPE_TEAM_PROP,
    MARKET_TYPE_PLAYER_PROP,
)

# Canonical API Endpoint Routes
SCHEDULE_ENDPOINT: str = f"/sportsdata/leagues/{LEAGUE_TOKEN}/schedule"
PLAYER_PROPS_ENDPOINT: str = f"/sportsdata/leagues/{LEAGUE_TOKEN}/playerProps"
EVENT_MARKETS_ENDPOINT: str = "/sportsdata/events/{event_id}/markets"
EVENT_MATCHUP_ENDPOINT: str = "/sportsdata/events/{event_id}/matchup"
EVENT_INSIGHTS_ENDPOINT: str = "/sportsdata/events/{event_id}/insights"
TEAM_INJURIES_ENDPOINT: str = f"/sportsdata/leagues/{LEAGUE_TOKEN}/teams/{{team_id}}/injuries"
EVENT_METADATA_ENDPOINT: str = "/sportsdata/events/{event_id}"
MARKET_DETAIL_ENDPOINT: str = "/sportsdata/markets/{market_id}"
# Popular tab (``/{L}/trending/picks``). Live 2026-11-28: a top-100 list, no page token.
POPULAR_BETS_ENDPOINT: str = "/sportsdata/leagues/{league}/popularBets"
# EV+ tab (``/pro/ev``). No league in the path and no server-side league filter.
POSITIVE_EV_ENDPOINT: str = "/sportsdata/marketOpportunities/positiveEV"
# Arbitrage tab (``/pro/arbitrage``). No params; every league in one list, league param ignored.
ARBITRAGE_ENDPOINT: str = "/sportsdata/marketOpportunities/arbitrage"
# ``calculatedEV`` keys; an unknown ``devigMethod`` answers HTTP 502 (which the client retries).
DEVIG_METHODS: frozenset[str] = frozenset(
    {"MULTIPLICATIVE", "ADDITIVE", "POWER", "SHIN", "PROBIT", "WORSTCASE", "AVERAGE"}
)

# Timezone for NFL game slates (night games kick off across midnight UTC)
SLATE_TIMEZONE: str = "America/New_York"

# Data Storage Layout Defaults
DEFAULT_DATA_DIR: str = "data/NFL"
RAW_DATA_SUBDIR: str = "raw"
NORMALIZED_DATA_SUBDIR: str = "normalized"
REPORTS_DATA_SUBDIR: str = "reports"
