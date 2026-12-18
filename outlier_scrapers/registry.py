from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping


@dataclass(frozen=True)
class SportConfig:
    league_id: str
    app_route: str
    enabled_by_default: bool
    team_aliases: Mapping[str, str]
    market_aliases: Mapping[str, str]
    opp_rank_applicable: bool
    # Canonical alias -> full display name (e.g. "LAS" -> "Los Angeles Sparks").
    # Surfaced to the reasoning desk so ambiguous codes (LAS vs LVA) are not
    # guessed. Defaults to empty for leagues without a curated table.
    team_display: Mapping[str, str] = field(default_factory=dict)

    @property
    def props_route(self) -> str:
        return f"/{self.app_route}/props"

    @property
    def insights_route(self) -> str:
        return f"/{self.app_route}/trending/insights"

    @property
    def games_route(self) -> str:
        return f"/{self.app_route}/games"


def _compact(value: object) -> str:
    return "".join(ch for ch in str(value or "").upper() if ch.isalnum())


GAME_MARKET_TYPES = ("GAMELINE", "PLAYER_PROP", "TEAM_PROP", "GAME_PROP")


WNBA_TEAM_ALIASES = {
    "ATL": "ATL",
    "ATLANTADREAM": "ATL",
    "CHI": "CHI",
    "CHICAGOSKY": "CHI",
    "CON": "CON",
    "CONN": "CON",
    "CONNECTICUTSUN": "CON",
    "DAL": "DAL",
    "DALLASWINGS": "DAL",
    "GSV": "GSV",
    "GS": "GSV",
    "GOLDENSTATEVALKYRIES": "GSV",
    "IND": "IND",
    "INDIANAFEVER": "IND",
    "LAS": "LAS",
    "LA": "LAS",
    "LOSANGELESSPARKS": "LAS",
    "LVA": "LVA",
    "LV": "LVA",
    "LASVEGASACES": "LVA",
    "MIN": "MIN",
    "MINNESOTALYNX": "MIN",
    "NYL": "NYL",
    "NY": "NYL",
    "NEWYORKLIBERTY": "NYL",
    "PDX": "PDX",
    "POR": "PDX",
    "PORTLANDFIRE": "PDX",
    "FIRE": "PDX",
    "PHX": "PHX",
    "PHO": "PHX",
    "PHOENIXMERCURY": "PHX",
    "SEA": "SEA",
    "SEATTLESTORM": "SEA",
    "TOR": "TOR",
    "TORONTOTEMPO": "TOR",
    "TEMPO": "TOR",
    "WAS": "WAS",
    "WSH": "WAS",
    "WASHINGTONMYSTICS": "WAS",
}


MLB_TEAM_ALIASES = {
    token: token
    for token in (
        "ARI",
        "ATL",
        "BAL",
        "BOS",
        "CHC",
        "CIN",
        "CLE",
        "COL",
        "CWS",
        "DET",
        "HOU",
        "KC",
        "LAA",
        "LAD",
        "MIA",
        "MIL",
        "MIN",
        "NYM",
        "NYY",
        "ATH",
        "PHI",
        "PIT",
        "SD",
        "SEA",
        "SF",
        "STL",
        "TB",
        "TEX",
        "TOR",
        "WSH",
    )
}
MLB_TEAM_ALIASES.update(
    {
        "AZ": "ARI",
        "ARIZONADIAMONDBACKS": "ARI",
        "CHW": "CWS",
        "KCR": "KC",
        "OAK": "ATH",
        "SDP": "SD",
        "SFG": "SF",
        "TBR": "TB",
        "WAS": "WSH",
        "WSN": "WSH",
        "ATLANTABRAVES": "ATL",
        "BALTIMOREORIOLES": "BAL",
        "BOSTONREDSOX": "BOS",
        "CHICAGOCUBS": "CHC",
        "CHICAGOWHITESOX": "CWS",
        "CINCINNATIREDS": "CIN",
        "CLEVELANDGUARDIANS": "CLE",
        "COLORADOROCKIES": "COL",
        "DETROITTIGERS": "DET",
        "HOUSTONASTROS": "HOU",
        "KANSASCITYROYALS": "KC",
        "LOSANGELESANGELS": "LAA",
        "LOSANGELESDODGERS": "LAD",
        "MIAMIMARLINS": "MIA",
        "MILWAUKEEBREWERS": "MIL",
        "MINNESOTATWINS": "MIN",
        "NEWYORKMETS": "NYM",
        "NEWYORKYANKEES": "NYY",
        "ATHLETICS": "ATH",
        "OAKLANDATHLETICS": "ATH",
        "PHILADELPHIAPHILLIES": "PHI",
        "PITTSBURGHPIRATES": "PIT",
        "SANDIEGOPADRES": "SD",
        "SEATTLEMARINERS": "SEA",
        "SANFRANCISCOGIANTS": "SF",
        "STLOUISCARDINALS": "STL",
        "TAMPABAYRAYS": "TB",
        "TEXASRANGERS": "TEX",
        "TORONTOBLUEJAYS": "TOR",
        "WASHINGTONNATIONALS": "WSH",
    }
)


# Canonical alias -> full display name. Keyed by the canonical 3-letter code that
# ``normalize_team`` returns, so the disambiguating name that already lives in the
# alias tables (e.g. "LOSANGELESSPARKS" -> "LAS") is surfaced back downstream.
WNBA_TEAM_DISPLAY = {
    "ATL": "Atlanta Dream",
    "CHI": "Chicago Sky",
    "CON": "Connecticut Sun",
    "DAL": "Dallas Wings",
    "GSV": "Golden State Valkyries",
    "IND": "Indiana Fever",
    "LAS": "Los Angeles Sparks",
    "LVA": "Las Vegas Aces",
    "MIN": "Minnesota Lynx",
    "NYL": "New York Liberty",
    "PDX": "Portland Fire",
    "PHX": "Phoenix Mercury",
    "SEA": "Seattle Storm",
    "TOR": "Toronto Tempo",
    "WAS": "Washington Mystics",
}


# NBA: canonical tricode -> (display name, extra raw aliases). A bare "LA" is
# deliberately absent: it is ambiguous between the Clippers and the Lakers.
_NBA_TEAMS: dict[str, tuple[str, tuple[str, ...]]] = {
    "ATL": ("Atlanta Hawks", ("Hawks",)),
    "BOS": ("Boston Celtics", ("Celtics",)),
    "BKN": ("Brooklyn Nets", ("BRK", "Nets")),
    "CHA": ("Charlotte Hornets", ("CHO", "Hornets")),
    "CHI": ("Chicago Bulls", ("Bulls",)),
    "CLE": ("Cleveland Cavaliers", ("CLV", "Cavaliers", "Cavs")),
    "DAL": ("Dallas Mavericks", ("Mavericks", "Mavs")),
    "DEN": ("Denver Nuggets", ("Nuggets",)),
    "DET": ("Detroit Pistons", ("Pistons",)),
    "GSW": ("Golden State Warriors", ("GS", "GOS", "Warriors")),
    "HOU": ("Houston Rockets", ("Rockets",)),
    "IND": ("Indiana Pacers", ("Pacers",)),
    "LAC": ("Los Angeles Clippers", ("LA Clippers", "Clippers")),
    "LAL": ("Los Angeles Lakers", ("LA Lakers", "Lakers")),
    "MEM": ("Memphis Grizzlies", ("Grizzlies",)),
    "MIA": ("Miami Heat", ("Heat",)),
    "MIL": ("Milwaukee Bucks", ("Bucks",)),
    "MIN": ("Minnesota Timberwolves", ("Timberwolves", "Wolves")),
    "NOP": ("New Orleans Pelicans", ("NO", "NOR", "NOH", "Pelicans")),
    "NYK": ("New York Knicks", ("NY", "NYN", "Knicks")),
    "OKC": ("Oklahoma City Thunder", ("OKL", "Thunder")),
    "ORL": ("Orlando Magic", ("Magic",)),
    "PHI": ("Philadelphia 76ers", ("PHL", "76ers", "Sixers")),
    "PHX": ("Phoenix Suns", ("PHO", "Suns")),
    "POR": ("Portland Trail Blazers", ("Trail Blazers", "Blazers")),
    "SAC": ("Sacramento Kings", ("Kings",)),
    "SAS": ("San Antonio Spurs", ("SA", "SAN", "Spurs")),
    "TOR": ("Toronto Raptors", ("Raptors",)),
    "UTA": ("Utah Jazz", ("UTAH", "UTH", "Jazz")),
    "WAS": ("Washington Wizards", ("WSH", "WSW", "Wizards")),
}

NBA_TEAM_DISPLAY = {code: name for code, (name, _extra) in _NBA_TEAMS.items()}
NBA_TEAM_ALIASES = {
    _compact(alias): code
    for code, (name, extra) in _NBA_TEAMS.items()
    for alias in (code, name, *extra)
}


MLB_TEAM_DISPLAY = {
    "ARI": "Arizona Diamondbacks",
    "ATL": "Atlanta Braves",
    "BAL": "Baltimore Orioles",
    "BOS": "Boston Red Sox",
    "CHC": "Chicago Cubs",
    "CIN": "Cincinnati Reds",
    "CLE": "Cleveland Guardians",
    "COL": "Colorado Rockies",
    "CWS": "Chicago White Sox",
    "DET": "Detroit Tigers",
    "HOU": "Houston Astros",
    "KC": "Kansas City Royals",
    "LAA": "Los Angeles Angels",
    "LAD": "Los Angeles Dodgers",
    "MIA": "Miami Marlins",
    "MIL": "Milwaukee Brewers",
    "MIN": "Minnesota Twins",
    "NYM": "New York Mets",
    "NYY": "New York Yankees",
    "ATH": "Athletics",
    "PHI": "Philadelphia Phillies",
    "PIT": "Pittsburgh Pirates",
    "SD": "San Diego Padres",
    "SEA": "Seattle Mariners",
    "SF": "San Francisco Giants",
    "STL": "St. Louis Cardinals",
    "TB": "Tampa Bay Rays",
    "TEX": "Texas Rangers",
    "TOR": "Toronto Blue Jays",
    "WSH": "Washington Nationals",
}


BASKETBALL_MARKET_ALIASES = {
    "POINTS": "PTS",
    "PTS": "PTS",
    "REBOUNDS": "REB",
    "REB": "REB",
    "ASSISTS": "AST",
    "AST": "AST",
    "THREEPOINTERS": "3PTS",
    "THREE_POINTERS": "3PTS",
    "3POINTERS": "3PTS",
    "POINTSREBOUNDS": "PR",
    "POINTS_REBOUNDS": "PR",
    "POINTSASSISTS": "PA",
    "POINTS_ASSISTS": "PA",
    "REBOUNDSASSISTS": "RA",
    "REBOUNDS_ASSISTS": "RA",
    "POINTSREBOUNDSASSISTS": "PRA",
    "POINTS_REBOUNDS_ASSISTS": "PRA",
    "STEALSBLOCKS": "S+B",
    "STEALS_BLOCKS": "S+B",
    "TURNOVERS": "TO",
    "FANTASYSCORE": "FANTASY",
    "FANTASYSCOREPP": "FANTASY_PP",
    "FANTASYSCOREUD": "FANTASY_UD",
    # Keys are matched after _compact() (uppercased, alnum-only), so the
    # canonical lookup keys carry no separators. Proposition strings are tried
    # first by the normalizer; the "*ATT" variants cover the market_raw fallback
    # labels ("Three Pointers Att", etc.).
    "STEALS": "STL",
    "BLOCKS": "BLK",
    "MADEFIELDGOALS": "FGM",
    "FIELDGOALSATTEMPTED": "FGA",
    "FIELDGOALSATT": "FGA",
    "TWOPOINTERS": "2PTS",
    "TWOPOINTERSATTEMPTED": "2PA",
    "TWOPOINTERSATT": "2PA",
    "THREEPOINTERSATTEMPTED": "3PA",
    "THREEPOINTERSATT": "3PA",
    "FREETHROWS": "FTM",
    "FREETHROWSATTEMPTED": "FTA",
    "FREETHROWSATT": "FTA",
    "OFFENSIVEREBOUNDS": "OREB",
    "DEFENSIVEREBOUNDS": "DREB",
    "DOUBLEDOUBLE": "DD",
    "TRIPLEDOUBLE": "TD",
    "MONEYLINE": "ML",
    "SPREAD": "SPREAD",
    "TOTAL": "TOTAL",
    "MONEYLINE_THREE_WAY": "ML_3WAY",
    "MONEYLINETHREEWAY": "ML_3WAY",
    "WINNING_MARGIN": "MARGIN",
    "WINNINGMARGIN": "MARGIN",
}


MLB_MARKET_ALIASES = {
    # Outlier sends proposition "BASES" (label "Bases") for total bases; there
    # is no TOTAL_BASES proposition in the live feed.
    "BASES": "TB",
    "HITS": "H",
    "HIT": "H",
    "RUNS": "R",
    "R": "R",
    "RBI": "RBI",
    "RBIS": "RBI",
    # ``_compact`` drops every non-alphanumeric character before the lookup, so a
    # spelling only resolves through its separator-free key. The underscored twins
    # below are kept for readability; "HOMERUN" is what makes the singular label
    # ("Home Run") resolve at all.
    "HOMERUNS": "HR",
    "HOME_RUNS": "HR",
    "HOMERUN": "HR",
    "HOME_RUN": "HR",
    "STOLENBASES": "SB",
    "STOLEN_BASES": "SB",
    "SINGLES": "1B",
    "DOUBLES": "2B",
    "TRIPLES": "3B",
    "SO": "SO",
    # Pack rows already call pitcher strikeouts "K".
    "K": "SO",
    "STRIKEOUTS": "SO",
    "PITCHERSTRIKEOUTS": "SO",
    "PITCHER_STRIKEOUTS": "SO",
    "OUTS": "OUTS",
    "PITCHINGOUTS": "OUTS",
    "PITCHING_OUTS": "OUTS",
    "EARNEDRUNS": "ER",
    "EARNED_RUNS": "ER",
    "EARNEDRUNSALLOWED": "ER",
    "HITSALLOWED": "HA",
    "HITS_ALLOWED": "HA",
    "WALKS": "BB",
    "BATTINGWALKS": "BB",
    # Full-game additions confirmed from the live feed (2026-06-20). Scoped
    # variants (1st inning, etc.) are gated to market=None by the normalizer,
    # so these only apply to full-game markets.
    "BATTERSTRIKEOUTS": "BSO",
    "HITSRUNSRBIS": "HRR",
    "RUNSRBIS": "RR",
    "HITSSTOLENBASES": "HSB",
    "HITSRUNSSTOLENBASES": "HRSB",
    "HITSWALKSSTOLENBASES": "HWSB",
    "HITSWALKSEARNEDRUNSALLOWED": "HWER",
    "EXTRABASEHITS": "XBH",
    "WALKSALLOWED": "BBA",
    "PITCHESTHROWN": "PT",
    "BATTERSFACED": "BF",
    "FANTASYSCORE": "FANTASY",
    "FANTASYSCOREPP": "FANTASY_PP",
    "FANTASYSCOREUD": "FANTASY_UD",
    "MONEYLINE": "ML",
    "SPREAD": "SPREAD",
    "TOTAL": "TOTAL",
    "MONEYLINE_THREE_WAY": "ML_3WAY",
    "MONEYLINETHREEWAY": "ML_3WAY",
    "WINNING_MARGIN": "MARGIN",
    "WINNINGMARGIN": "MARGIN",
}


SPORTS: dict[str, SportConfig] = {
    "MLB": SportConfig(
        league_id="MLB",
        app_route="MLB",
        enabled_by_default=True,
        team_aliases=MLB_TEAM_ALIASES,
        market_aliases=MLB_MARKET_ALIASES,
        opp_rank_applicable=False,
        team_display=MLB_TEAM_DISPLAY,
    ),
    "WNBA": SportConfig(
        league_id="WNBA",
        app_route="WNBA",
        enabled_by_default=True,
        team_aliases=WNBA_TEAM_ALIASES,
        market_aliases=BASKETBALL_MARKET_ALIASES,
        team_display=WNBA_TEAM_DISPLAY,
        # The playerProps API does not return opponent rank for any league
        # (confirmed via discovery 2026-06-20). Treat as not-applicable for the
        # API-only V1; revisit if a d-rank endpoint is found.
        opp_rank_applicable=False,
    ),
    "NBA": SportConfig(
        league_id="NBA",
        app_route="NBA",
        enabled_by_default=False,
        team_aliases=NBA_TEAM_ALIASES,
        market_aliases=BASKETBALL_MARKET_ALIASES,
        team_display=NBA_TEAM_DISPLAY,
        # Same playerProps API as WNBA: no opponent rank is returned.
        opp_rank_applicable=False,
    ),
}


def supported_leagues(include_disabled: bool = False) -> list[str]:
    return [
        league
        for league, config in SPORTS.items()
        if include_disabled or config.enabled_by_default
    ]


def get_sport_config(league: str, *, allow_disabled: bool = False) -> SportConfig:
    token = league.strip().upper()
    try:
        config = SPORTS[token]
    except KeyError as exc:
        supported = ", ".join(supported_leagues(include_disabled=allow_disabled))
        raise ValueError(f"Unsupported league {league!r}. Supported: {supported}") from exc
    if not allow_disabled and not config.enabled_by_default:
        raise ValueError(f"{token} is disabled by default in this standalone V1 project")
    return config


def normalize_team(config: SportConfig, value: object) -> str | None:
    """Return the canonical alias for a team, or None when it is unknown.

    A miss returns None on purpose: callers keep the original under ``team_raw``.
    Passing unknown tokens through would let a non-canonical value masquerade as
    canonical, so ``team`` is only ever a value present in ``team_aliases``.
    """
    token = _compact(value)
    if not token:
        return None
    return config.team_aliases.get(token)


def canon_team(sport: str, value: object) -> str:
    """Registry code for a team, or the compacted token when none is listed.

    Schedule normalize, form, and settlement share ``team_aliases``. An unknown
    league or club keeps the compacted token so two copies of one raw name still match.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        config = get_sport_config(str(sport or ""), allow_disabled=True)
    except ValueError:
        config = None
    if config is not None:
        canonical = normalize_team(config, text)
        if canonical:
            return canonical
    return _compact(text)


def normalize_market(config: SportConfig, value: object) -> str | None:
    token = _compact(value)
    if not token:
        return None
    return config.market_aliases.get(token)


def classify_foreign_market(league: str, value: object) -> str | None:
    """Return an enabled league (other than ``league``) whose market taxonomy
    recognizes ``value`` when ``league`` itself does not.

    This flags a cross-sport market artifact — e.g. a basketball ``REBOUNDS``
    proposition landing on an MLB event, which ``normalize_market`` leaves as
    ``None`` for MLB but resolves under WNBA. Returns ``None`` when the value is
    recognized by ``league`` (shared markets like TOTAL/SPREAD/MONEYLINE always
    are), unknown everywhere, or the league is unknown. Deterministic; no
    magnitude/threshold heuristics, so it never false-flags a valid market.
    """
    try:
        config = get_sport_config(league, allow_disabled=True)
    except ValueError:
        return None
    if normalize_market(config, value) is not None:
        return None
    for other_league, other_cfg in SPORTS.items():
        if other_league == config.league_id or not other_cfg.enabled_by_default:
            continue
        if normalize_market(other_cfg, value) is not None:
            return other_league
    return None


def team_display_name(config: SportConfig, value: object) -> str | None:
    """Return the full display name for a team, or None when unknown.

    Accepts either a canonical alias or any raw value ``normalize_team`` can
    canonicalize, so callers may pass through a code like ``"LAS"`` or a raw
    ``"Los Angeles Sparks"`` and get the curated display name back. A miss
    returns None so callers can fall back to the code itself.
    """
    token = _compact(value)
    if not token:
        return None
    alias = config.team_aliases.get(token, token)
    return config.team_display.get(alias)
