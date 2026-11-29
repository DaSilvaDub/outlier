"""Collect pregame availability from dated NFL and club news articles."""

from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
import json
import re
from typing import Any
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

from outlier_nfl.config import NFL_TEAMS, normalize_team
from outlier_nfl.injuries import name_key
from outlier_nfl.run_context import try_parse_utc
from outlier_nfl.utils import to_eastern_date

LEAGUE_NEWS = "https://www.nfl.com/news/"
CLUB_NEWS = {
    "DEN": "https://www.denverbroncos.com/news/",
    "PIT": "https://www.steelers.com/news/",
}
_NEWS_HOSTS = {urlsplit(url).hostname for url in (LEAGUE_NEWS, *CLUB_NEWS.values())}
_POSITION = r"(?:QB|RB|FB|WR|TE|OL|OT|OG|C|G|T|DL|DE|DT|NT|EDGE|LB|ILB|OLB|DB|CB|S|FS|SS|K|P|LS)"
_PLAYER_LINE = re.compile(rf"^{_POSITION}\s+(.+?)(?:\s+\([^)]*\))?$", re.I)


class _NewsHtml(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__()
        self.links: list[str] = []
        self.articles: list[dict[str, Any]] = []
        self._script: list[str] | None = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        href = values.get("href")
        if tag == "a" and href:
            self.links.append(href)
        if tag == "script" and values.get("type") == "application/ld+json":
            self._script = []

    def handle_data(self, data):
        if self._script is not None:
            self._script.append(data)

    def handle_endtag(self, tag):
        if tag != "script" or self._script is None:
            return
        raw, self._script = "".join(self._script), None
        try:
            doc = json.loads(raw)
        except ValueError:
            return
        if isinstance(doc, dict) and isinstance(doc.get("articleBody"), str):
            self.articles.append(doc)


def fetch_official_page(url: str) -> str:
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=7) as response:
        effective = urlsplit(response.geturl())
        if (effective.scheme != "https" or effective.hostname not in _NEWS_HOSTS
                or effective.hostname != urlsplit(url).hostname):
            raise ValueError("Official news page redirected outside the supported hosts")
        return response.read(3_000_000).decode("utf-8", errors="replace")


def _article_urls(index: str, html: str) -> list[str]:
    host = urlsplit(index).hostname
    urls: dict[str, None] = {}
    for link in _NewsHtml(html).links:
        parts = urlsplit(urljoin(index, link))
        if (parts.scheme == "https" and parts.netloc == host
                and parts.path.startswith("/news/") and "inactives" in parts.path):
            urls.setdefault(f"https://{host}{parts.path.rstrip('/')}", None)
    return list(urls)[:5]


def parse_game_day_article(
    url: str, html: str, event: dict[str, Any], captured: datetime, club: str | None,
) -> dict[str, Any] | None:
    """Extract only named decisions from a same-day, matchup-matched article."""
    kickoff = try_parse_utc(event.get("scheduledTime") or event.get("startTime"))
    event_id = event.get("eventId") or event.get("id")
    away, home = (normalize_team((event.get(side) or {}).get("alias"))
                  for side in ("away", "home"))
    if not kickoff or not event_id or not away or not home or captured >= kickoff:
        return None
    nicknames = {team: NFL_TEAMS[team].name.rsplit(" ", 1)[-1] for team in (away, home)}

    for article in _NewsHtml(html).articles:
        headline = str(article.get("headline") or "")
        if "inactives" not in headline.casefold():
            continue
        published = try_parse_utc(article.get("datePublished"))
        modified = try_parse_utc(article.get("dateModified")) or published
        if (not published or not modified or not published <= modified <= captured
                or to_eastern_date(published) != to_eastern_date(kickoff)
                or to_eastern_date(modified) != to_eastern_date(kickoff)):
            continue
        body = unescape(article["articleBody"])
        if club:
            if club not in nicknames or not all(
                re.search(rf"\b{re.escape(name)}\b", headline, re.I)
                for name in nicknames.values()
            ):
                continue
            active = re.findall(
                r"|".join((
                    r"\bback ([A-Z][A-Za-z.\x27-]*(?: [A-Z][A-Za-z.\x27-]*){1,3}) is officially poised to make his return to game action",
                    rf"^(?:The )?{re.escape(nicknames[club])} head into today[^\r\n.]*? with ([A-Z][A-Za-z.\x27-]*(?: [A-Z][A-Za-z.\x27-]*){{1,3}}) starting at quarterback\.",
                )), body, flags=re.MULTILINE,
            )
            names = [(club, name, "active") for pair in active for name in pair if name]
            starters = [(club, pair[1]) for pair in active if pair[1]]
        else:
            groups: list[tuple[str, list[str]]] = []
            for raw in body.splitlines():
                line = raw.strip()
                team = normalize_team(line) if line and line.isupper() else None
                if team:
                    groups.append((team, []))
                elif groups and (match := _PLAYER_LINE.fullmatch(line)):
                    groups[-1][1].append(match.group(1))
                elif line:
                    # Do not carry a team header through unrelated copy.
                    if groups and groups[-1][0] != "":
                        groups.append(("", []))
            names = []
            starters = []
            for (first, one), (second, two) in zip(groups, groups[1:]):
                if {first, second} == {away, home} and one and two:
                    names.extend((first, name, "inactive") for name in one)
                    names.extend((second, name, "inactive") for name in two)
        if names:
            return {
                "event_id": str(event_id), "source": url, "club": club,
                "published_at": published.isoformat(), "updated_at": modified.isoformat(),
                "observed_at": captured.isoformat(), "expires_at": kickoff.isoformat(),
                "headline": headline, "article_body": body,
                "response_sha256": sha256(html.encode()).hexdigest(),
                "names": names, "starters": starters,
            }
    return None


def collect_official_availability(
    events: list[dict[str, Any]], props: Iterable[dict[str, Any]], clock: Callable[[], datetime],
    fetch: Callable[[str], str] = fetch_official_page,
) -> dict[str, list[dict[str, Any]]]:
    now = clock()
    slate = []
    for event in events:
        kickoff = try_parse_utc(event.get("scheduledTime") or event.get("startTime"))
        if kickoff and timedelta(0) < kickoff - now <= timedelta(hours=2):
            slate.append(event)
    result: dict[str, list[dict[str, Any]]] = {"availability": [], "starters": [], "official_articles": []}
    if not slate:
        return result
    player_ids: dict[tuple[Any, Any, str], set[str]] = {}
    for prop in props:
        if prop.get("player_id") and prop.get("player_name"):
            key = prop.get("event_id"), prop.get("team"), name_key(prop["player_name"])
            player_ids.setdefault(key, set()).add(str(prop["player_id"]))
    teams = {
        normalize_team((event.get(side) or {}).get("alias"))
        for event in slate for side in ("home", "away")
    }
    for club, index in [(None, LEAGUE_NEWS), *((t, u) for t, u in CLUB_NEWS.items() if t in teams)]:
        try:
            urls = _article_urls(index, fetch(index))
        except (OSError, ValueError):
            continue
        for url in urls:
            try:
                html = fetch(url)
            except (OSError, ValueError):
                continue
            captured = clock()
            for event in slate:
                article = parse_game_day_article(url, html, event, captured, club)
                if article is None:
                    continue
                result["official_articles"].append(article)
                for team, name, status in article["names"]:
                    ids = player_ids.get((article["event_id"], team, name_key(name)), set())
                    if len(ids) != 1:
                        continue
                    row = {key: article[key] for key in ("event_id", "source", "observed_at", "expires_at")}
                    row.update(
                        team=team, player_id=next(iter(ids)), player_name=name, status=status,
                        kind="official_game_day", published_at=article["updated_at"],
                    )
                    if club:
                        row.update(source_type="official_club", source_team=club)
                    result["availability"].append(row)
                    if (team, name) in article["starters"]:
                        result["starters"].append({**row, "role": "starting_qb"})
    return result
