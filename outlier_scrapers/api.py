from __future__ import annotations

import gzip
import json
import random
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

import structlog

from .auth import build_api_headers, load_storage_state
from .redaction import shape_summary

structlog.configure(
    processors=[
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.JSONRenderer()
    ],
    logger_factory=structlog.stdlib.LoggerFactory(),
)
logger = structlog.get_logger("outlier_scrapers.api")

# Provenance: fetch/retry behavior adapted from
# C:\Users\dasil\Dev\GitHub\nba-props-pipeline\scrapers\outlier\Props_outlier_improved.py
# lines 262-293 as inspected on 2026-06-19.

API_BASE_URL = "https://api.outlier.bet"
# Outlier can return short-lived 403s during bursty market-detail fetches.
# Treat only 401 as a definitive auth failure.
RETRYABLE_STATUS_CODES = {403, 429, 500, 502, 503, 504}

# playerProps is paginated. The exact query-param name Outlier expects for the
# next page is not documented, so we try a small candidate list and lock onto
# whichever one actually advances the feed (verified by a changed page
# signature). A wrong guess therefore degrades safely to "first page only"
# rather than looping or duplicating.
MAX_PROP_PAGES = 60
TOKEN_PARAM_CANDIDATES = ("pageToken", "nextPageToken", "page_token")
NUMBER_PARAM_CANDIDATES = ("pageNumber", "page", "pageNo", "page_number")

# EV+ feed. Verified live 2026-11-28 (docs/popular_ev_api_map.md): the path carries no league
# and no query param filters by league (league/leagueId/leagues/leagueIds were all ignored).
POSITIVE_EV_PATH = "/sportsdata/marketOpportunities/positiveEV"
# Arbitrage tab. Same shape of problem: no params, every league in one list, and a league
# param is ignored by the server (verified live 2026-11-28, docs/popular_ev_api_map.md §7).
ARBITRAGE_PATH = "/sportsdata/marketOpportunities/arbitrage"
# Keys seen in every opportunity's ``calculatedEV``. Passing one as ``devigMethod`` keeps only
# that key and drops opportunities under +1% EV; an unknown value returns HTTP 502, which this
# client treats as retryable, so values are validated before any request is made.
DEVIG_METHODS = frozenset(
    {"MULTIPLICATIVE", "ADDITIVE", "POWER", "SHIN", "PROBIT", "WORSTCASE", "AVERAGE"}
)


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _record_id(record: Any) -> str:
    if not isinstance(record, dict):
        return ""
    for key in ("insightId", "outcomeId", "marketOutcomeId", "marketId", "id"):
        value = record.get(key)
        if value:
            return str(value)
    outcome = record.get("outcome")
    if isinstance(outcome, dict):
        return str(outcome.get("outcomeId") or outcome.get("marketId") or "")
    return ""


def _records_signature(records: list[Any]) -> tuple[Any, ...]:
    """A cheap fingerprint of a page used to detect lack of progress."""
    ids = [_record_id(record) for record in records]
    return (len(records), tuple(ids[:3]), tuple(ids[-3:]))


def _page_token_and_meta(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Return (nextPageToken, page-meta), supporting both layouts.

    playerProps nests pagination under ``_page``; insights puts ``nextPageToken``
    at the top level with no ``_page`` wrapper.
    """
    meta = payload.get("_page") if isinstance(payload.get("_page"), dict) else {}
    token = str(meta.get("nextPageToken") or "").strip()
    if not token:
        token = str(payload.get("nextPageToken") or "").strip()
    return token, meta


class OutlierApiError(RuntimeError):
    pass


class AuthRequiredError(OutlierApiError):
    pass


@dataclass(frozen=True)
class ApiResponse:
    path: str
    status: int
    payload: dict[str, Any]


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded exponential backoff with jitter for OutlierApiClient.fetch_json.

    Replaces the old linear ``sleep(0.5 * attempt)`` with the same shape used
    by provider_executor: delay doubles each attempt from ``base_delay_seconds``,
    capped at ``max_delay_seconds``, with +/-50% jitter.
    """

    max_retries: int = 5
    timeout_seconds: int = 60
    base_delay_seconds: float = 0.5
    max_delay_seconds: float = 8.0

    def delay_for(self, attempt: int, *, rng: Callable[[], float] = random.random) -> float:
        delay = min(self.max_delay_seconds, self.base_delay_seconds * (2 ** (attempt - 1)))
        return delay * (0.5 + rng() / 2)


class OutlierApiClient:
    def __init__(
        self,
        *,
        storage_state: dict[str, Any] | None = None,
        session_path: Path | None = None,
        opener: Callable[..., Any] = urlopen,
        retry_policy: RetryPolicy | None = None,
        max_retries: int | None = None,
        timeout: int | None = None,
        base_url: str = API_BASE_URL,
    ) -> None:
        if session_path is not None:
            if storage_state is not None:
                raise ValueError("Specify either a saved session path or a storage state.")
            storage_state = json.loads(session_path.read_text(encoding="utf-8"))
        self.storage_state = storage_state if storage_state is not None else load_storage_state()
        self._session_path = session_path
        self.opener = opener
        default_policy = RetryPolicy()
        self.retry_policy = retry_policy or RetryPolicy(
            max_retries=max_retries if max_retries is not None else default_policy.max_retries,
            timeout_seconds=timeout if timeout is not None else default_policy.timeout_seconds,
        )
        self.base_url = base_url.rstrip("/")

    @property
    def max_retries(self) -> int:
        return self.retry_policy.max_retries

    @property
    def timeout(self) -> int:
        return self.retry_policy.timeout_seconds

    def url_for(self, path: str) -> str:
        return path if path.startswith("http") else f"{self.base_url}{path}"

    def _renew_expiring_session(self, headers: dict[str, str]) -> dict[str, str]:
        from outlier_nfl.session import SessionRefreshError, refresh_saved_session, token_needs_refresh

        path = self._session_path
        token = headers.get("Authorization", "").removeprefix("Bearer ")
        if path is None or not token_needs_refresh(token):
            return headers
        try:
            _, self.storage_state = refresh_saved_session(
                path, token, opener=self.opener, timeout=self.timeout
            )
        except SessionRefreshError:
            raise AuthRequiredError(
                "Saved Outlier session expired and could not be renewed. Sign in again."
            ) from None
        return build_api_headers(self.storage_state)

    def fetch_json(self, path: str) -> dict[str, Any]:
        url = self.url_for(path)
        policy = self.retry_policy
        last_error: Exception | None = None
        
        for attempt in range(1, policy.max_retries + 1):
            headers = build_api_headers(self.storage_state)
            if self._session_path is not None:
                headers = self._renew_expiring_session(headers)
            request = Request(url, headers=headers)
            start_time = time.monotonic()
            
            try:
                with self.opener(request, timeout=policy.timeout_seconds) as response:
                    body = response.read()
                    
                    latency_ms = (time.monotonic() - start_time) * 1000
                    getcode_fn = getattr(response, "getcode", None)
                    status_code = getcode_fn() if callable(getcode_fn) else getattr(response, "status", 200)
                    logger.info("api_request", url=url, attempt=attempt, status_code=status_code, latency_ms=latency_ms, throttled=False)
                    
                    if body[:2] == b"\x1f\x8b":
                        body = gzip.decompress(body)
                    payload = json.loads(body.decode("utf-8"), strict=False)
                    if isinstance(payload, dict):
                        return payload
                    raise OutlierApiError(f"Unexpected non-object payload for {url}")
            except HTTPError as exc:
                last_error = exc
                
                latency_ms = (time.monotonic() - start_time) * 1000
                is_throttled = exc.code in (429, 403)
                logger.warning("api_request", url=url, attempt=attempt, status_code=exc.code, latency_ms=latency_ms, throttled=is_throttled, error=str(exc))
                
                if exc.code == 401:
                    raise AuthRequiredError(_safe_http_error_message(exc, url)) from exc
                if exc.code not in RETRYABLE_STATUS_CODES or attempt >= policy.max_retries:
                    raise OutlierApiError(_safe_http_error_message(exc, url)) from exc
                time.sleep(policy.delay_for(attempt))
            except (URLError, OSError) as exc:
                last_error = exc
                
                latency_ms = (time.monotonic() - start_time) * 1000
                logger.warning("api_request", url=url, attempt=attempt, status_code=0, latency_ms=latency_ms, throttled=False, error=str(exc))
                
                if attempt >= policy.max_retries:
                    raise OutlierApiError(f"Network error for {url}: {exc}") from exc
                time.sleep(policy.delay_for(attempt))
        if last_error:
            raise OutlierApiError(f"Failed to fetch {url}: {last_error}") from last_error
        raise OutlierApiError(f"Failed to fetch {url}")

    def fetch_schedule(self, league: str) -> dict[str, Any]:
        token = league.strip().upper()
        return self.fetch_json(f"/sportsdata/leagues/{token}/schedule")

    def _fetch_props_page(
        self,
        base_path: str,
        *,
        param: str,
        page_token: str | None = None,
        page_number: int | None = None,
    ) -> dict[str, Any]:
        sep = "&" if "?" in base_path else "?"
        value = page_token if page_token is not None else page_number
        return self.fetch_json(f"{base_path}{sep}{param}={quote(str(value))}")

    def _fetch_paginated(
        self,
        base: str,
        record_key: str,
        *,
        max_pages: int = MAX_PROP_PAGES,
    ) -> dict[str, Any]:
        """Fetch all pages of a paginated list endpoint, merged under record_key.

        Follows ``nextPageToken`` (under ``_page`` or top-level), otherwise walks
        ``_page.pageNumber`` up to ``_page.pages``. The next-page query param is
        unknown, so we try a candidate list and lock onto whichever advances the
        feed (verified by a changed page signature). Stops on a repeated token, a
        non-advancing page, exhaustion, or ``max_pages``. A non-secret
        ``_page_summary`` is attached.
        """
        first = self.fetch_json(base)
        records = list(first.get(record_key) or [])
        token, meta = _page_token_and_meta(first)
        pages_total = _as_int(meta.get("pages"))

        summary: dict[str, Any] = {
            "pages_reported": pages_total,
            "total_reported": _as_int(meta.get("total")),
            "pages_fetched": 1,
            "merged_records": len(records),
            f"merged_{record_key}": len(records),
            "pagination_method": None,
            "param_used": None,
            "stopped_reason": "single_page",
        }

        if not token and (not pages_total or pages_total <= 1):
            first[record_key] = records
            first["_page_summary"] = summary
            return first

        last_sig = _records_signature(records)
        seen_tokens: set[str] = set()
        locked_param: str | None = None
        method: str | None = None
        current = first
        fetched = 1
        stopped = "exhausted"

        while fetched < max_pages:
            token_val, current_meta = _page_token_and_meta(current)
            cur_num = _as_int(current_meta.get("pageNumber")) or fetched
            use_token = bool(token_val)

            if use_token and token_val in seen_tokens:
                stopped = "token_repeat"
                break
            if not use_token and not (pages_total and cur_num < pages_total):
                stopped = "exhausted"
                break

            if use_token:
                seen_tokens.add(token_val)
                candidates = [locked_param] if locked_param else list(TOKEN_PARAM_CANDIDATES)
                key, value = "page_token", token_val
            else:
                candidates = [locked_param] if locked_param else list(NUMBER_PARAM_CANDIDATES)
                key, value = "page_number", cur_num + 1

            page = None
            used_param = None
            for param in candidates:
                try:
                    candidate = self._fetch_props_page(base, param=param, **{key: value})
                except AuthRequiredError:
                    raise
                except OutlierApiError:
                    continue
                cand_records = candidate.get(record_key) if isinstance(candidate.get(record_key), list) else []
                if cand_records and _records_signature(cand_records) != last_sig:
                    page = candidate
                    used_param = param
                    break

            if page is None:
                stopped = "no_progress"
                break

            locked_param = used_param
            method = "nextPageToken" if use_token else "pageNumber"
            page_records = page.get(record_key)
            records.extend(page_records)
            last_sig = _records_signature(page_records)
            fetched += 1
            current = page
        else:
            stopped = "max_pages_cap"

        summary.update(
            pages_fetched=fetched,
            merged_records=len(records),
            **{f"merged_{record_key}": len(records)},
            pagination_method=method,
            param_used=locked_param,
            stopped_reason=stopped,
        )
        first[record_key] = records
        first["_page_summary"] = summary
        return first

    def fetch_player_props(self, league: str, *, max_pages: int = MAX_PROP_PAGES) -> dict[str, Any]:
        token = league.strip().upper()
        return self._fetch_paginated(
            f"/sportsdata/leagues/{token}/playerProps", "props", max_pages=max_pages
        )

    def fetch_insights(self, league: str, *, max_pages: int = MAX_PROP_PAGES) -> dict[str, Any]:
        token = league.strip().upper()
        return self._fetch_paginated(
            f"/sportsdata/leagues/{token}/insights", "insights", max_pages=max_pages
        )

    def fetch_market(self, market_id: str) -> dict[str, Any]:
        return self.fetch_json(f"/sportsdata/markets/{market_id}")

    def fetch_event(self, event_id: str) -> dict[str, Any]:
        return self.fetch_json(f"/sportsdata/events/{event_id}")

    def fetch_event_markets(self, event_id: str, market_type: str) -> dict[str, Any]:
        return self.fetch_json(f"/sportsdata/events/{event_id}/markets?marketType={quote(market_type)}")

    def fetch_event_insights(self, event_id: str, *, max_pages: int = MAX_PROP_PAGES) -> dict[str, Any]:
        return self._fetch_paginated(
            f"/sportsdata/events/{event_id}/insights", "insights", max_pages=max_pages
        )

    def fetch_event_matchup(self, event_id: str) -> dict[str, Any]:
        return self.fetch_json(f"/sportsdata/events/{event_id}/matchup")

    def fetch_team_injuries(self, league: str, team_id: str) -> dict[str, Any]:
        token = league.strip().upper()
        return self.fetch_json(f"/sportsdata/leagues/{token}/teams/{team_id}/injuries")

    def fetch_popular_bets(self, league: str) -> dict[str, Any]:
        """The app's Popular tab: ``{"etag", "content": {"leagueId", "lastUpdated", "bets"}}``.

        Returned unchanged. Each bet is a ``playerProps``-shaped outcome plus ``uniqueUsers`` and
        ``activityCounts``. Live 2026-11-28: NFL returned exactly 100 distinct bets sorted by
        ``uniqueUsers``, with no page token and ``limit``/``pageSize`` ignored, so treat 100 as a
        server-side top-N cap rather than the full set.
        """
        token = league.strip().upper()
        return self.fetch_json(f"/sportsdata/leagues/{token}/popularBets")

    def fetch_positive_ev(
        self,
        *,
        req_books: Sequence[str] | None = None,
        weights: Sequence[float] | None = None,
        min_books: int | None = None,
        devig_method: str | None = None,
        league: str | None = None,
    ) -> dict[str, Any]:
        """The app's EV+ tab: ``{"opportunities": [...]}`` across every league.

        ``req_books`` are the reference (sharp) books and ``weights`` their blend weights, one per
        book (the server rejects ``weights`` without ``reqBooks`` and a count mismatch with 400).
        Without ``devig_method`` every opportunity is returned with all seven ``calculatedEV``
        methods, including non-positive ones; with it, only opportunities at or above 1% EV under
        that method. ``league`` is applied here, after the fetch, because the server ignores it.
        """
        query = _positive_ev_query(req_books, weights, min_books, devig_method)
        payload = self.fetch_json(POSITIVE_EV_PATH + (f"?{query}" if query else ""))
        return _filter_opportunities_by_league(payload, league)

    def fetch_arbitrage(self, *, league: str | None = None) -> dict[str, Any]:
        """The app's Arbitrage tab: ``{"opportunities": [...]}`` across every league.

        Each opportunity has ``percent`` (the guaranteed return), the ``event``, and two ``bets``
        legs with ``stake``/``profit`` and the book to place each at. The endpoint takes no
        params and ignores a league param, so ``league`` is applied here after the fetch.
        """
        return _filter_opportunities_by_league(self.fetch_json(ARBITRAGE_PATH), league)


def _filter_opportunities_by_league(
    payload: dict[str, Any], league: str | None
) -> dict[str, Any]:
    """Keep only ``opportunities`` rows for ``league``; a copy, never mutating ``payload``."""
    if league is None:
        return payload
    token = league.strip().upper()
    kept = [
        row
        for row in payload.get("opportunities") or []
        if isinstance(row, dict) and str(row.get("leagueId") or "").upper() == token
    ]
    return {**payload, "opportunities": kept}


def _positive_ev_query(
    req_books: Sequence[str] | None,
    weights: Sequence[float] | None,
    min_books: int | None,
    devig_method: str | None,
) -> str:
    """Validate positiveEV params and encode them; raises ValueError before any request."""
    parts: list[str] = []
    books: list[str] = []
    if req_books is not None:
        books = [str(book).strip().upper() for book in req_books]
        if not books or not all(books):
            raise ValueError("req_books must be a non-empty sequence of non-blank book ids")
        parts.append("reqBooks=" + quote(",".join(books), safe=","))
    if weights is not None:
        if not books:
            raise ValueError("weights requires req_books (the server answers 400 otherwise)")
        if len(weights) != len(books):
            raise ValueError("weights must have exactly one entry per req_books entry")
        if any(weight <= 0 for weight in weights):
            raise ValueError("weights must all be positive (the server rejects 0)")
        parts.append("weights=" + quote(",".join(f"{weight:g}" for weight in weights), safe=","))
    if min_books is not None:
        if min_books < 1:
            raise ValueError("min_books must be at least 1")
        parts.append(f"minBooks={int(min_books)}")
    if devig_method is not None:
        method = devig_method.strip().upper()
        if method not in DEVIG_METHODS:
            raise ValueError(
                f"devig_method must be one of {sorted(DEVIG_METHODS)}, got {devig_method!r}"
            )
        parts.append(f"devigMethod={method}")
    return "&".join(parts)


def _safe_http_error_message(exc: HTTPError, url: str) -> str:
    """Return an error string with body shape only, never raw payload values."""
    body = exc.read().decode("utf-8", errors="replace")
    body_note = f"body_len={len(body)}"
    if body.strip():
        try:
            decoded = json.loads(body)
        except Exception:
            decoded = None
        if isinstance(decoded, dict):
            body_note = f"body_shape={shape_summary(decoded, max_depth=2)}"
    return f"HTTP {exc.code} for {url}: {body_note}"
