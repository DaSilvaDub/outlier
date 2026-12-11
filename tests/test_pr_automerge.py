from __future__ import annotations

import json
from dataclasses import replace

import pytest

from scripts import pr_automerge as am


def _pr(**overrides: object) -> am.PullRequest:
    base = am.PullRequest(
        number=1,
        title="fix: thing",
        is_draft=False,
        labels=frozenset(),
        same_repo=True,
        mergeable="MERGEABLE",
        review_decision="",
        checks={"core": "success", "typecheck": "success", "provider": "success"},
        files=("outlier_nfl/best_bets.py", "tests/test_best_bets.py"),
        behind_by=0,
        head_sha="abc",
    )
    return replace(base, **overrides)  # type: ignore[arg-type]


def test_clean_green_pr_merges() -> None:
    assert am.decide(_pr()).action is am.Action.MERGE


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"is_draft": True}, "draft"),
        ({"same_repo": False}, "fork"),
        ({"labels": frozenset({"hold"})}, "hold label"),
        ({"labels": frozenset({"needs-human"})}, "hold label"),
        ({"review_decision": "CHANGES_REQUESTED"}, "changes requested"),
        ({"mergeable": "CONFLICTING"}, "conflict"),
        ({"mergeable": "UNKNOWN"}, "not computed"),
        ({"checks": {"core": "failure", "typecheck": "success", "provider": "success"}}, "failed"),
        ({"checks": {"core": "success", "typecheck": "success"}}, "pending or missing"),
        ({"checks": {"core": "pending", "typecheck": "success", "provider": "success"}}, "pending"),
    ],
)
def test_blockers_skip_with_reason(overrides: dict[str, object], fragment: str) -> None:
    decision = am.decide(_pr(**overrides))
    assert decision.action is am.Action.SKIP
    assert fragment in decision.reason


@pytest.mark.parametrize(
    "path",
    [
        "calibration/model.json",
        "data/outlier.db",
        ".github/workflows/pytest.yml",
        "scripts/pr_automerge.py",
        "docs/remediation/publication_hold.json",
        "data\\raw.csv",
    ],
)
def test_protected_paths_never_merge(path: str) -> None:
    decision = am.decide(_pr(files=("tests/test_x.py", path)))
    assert decision.action is am.Action.SKIP
    assert decision.blockers


def test_failed_check_beats_behind() -> None:
    pr = _pr(behind_by=3, checks={"core": "failure", "typecheck": "success", "provider": "success"})
    assert am.decide(pr, can_update_branch=True).action is am.Action.SKIP


def test_behind_pr_is_updated_only_with_a_token() -> None:
    behind = _pr(behind_by=2)
    assert am.decide(behind, can_update_branch=True).action is am.Action.UPDATE_BRANCH
    refused = am.decide(behind, can_update_branch=False)
    assert refused.action is am.Action.SKIP
    assert "AUTOMERGE_TOKEN" in refused.reason


def test_check_map_normalizes_rollup_shapes() -> None:
    rollup = [
        {"name": "core", "status": "COMPLETED", "conclusion": "SUCCESS"},
        {"name": "typecheck", "status": "IN_PROGRESS", "conclusion": ""},
        {"context": "legacy", "state": "SUCCESS"},
    ]
    assert am._check_map(rollup) == {"core": "success", "typecheck": "pending", "legacy": "success"}


def test_report_lists_every_pr_and_mode() -> None:
    decisions = [am.decide(_pr(number=7)), am.decide(_pr(number=8, is_draft=True))]
    text = am.render_report(decisions, live=False)
    assert "DRY RUN" in text and "#7" in text and "#8" in text
    assert "LIVE" in am.render_report(decisions, live=True)


def test_truncated_file_list_never_merges() -> None:
    """A PR whose changed paths could not all be read is a human's call, not automation's."""
    decision = am.decide(_pr(files=("tests/test_x.py",), files_truncated=True))
    assert decision.action is am.Action.SKIP
    assert "truncated" in decision.reason


def _paged_gh(pages: list[list[str]]):
    """Stub `_gh` that serves `repos/.../files?...&page=N` from `pages`."""
    calls: list[int] = []

    def fake(*args: str, check: bool = True) -> str:
        assert args[0] == "api" and "/files?" in args[1], args
        page = int(args[1].rsplit("page=", 1)[1])
        calls.append(page)
        names = pages[page - 1] if page <= len(pages) else []
        return json.dumps([{"filename": n} for n in names])

    return fake, calls


def test_changed_paths_reads_past_the_graphql_hundred_file_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 101 changed files with the protected one last: exactly the shape that slipped the gate
    # when the list came from `gh pr list --json files` (capped at 100, unpaginated).
    first = [f"outlier_nfl/mod_{i}.py" for i in range(am.FILES_PAGE_SIZE)]
    fake, calls = _paged_gh([first, ["calibration/model.json"]])
    monkeypatch.setattr(am, "_gh", fake)

    paths, truncated = am.changed_paths("o/r", 1)

    assert calls == [1, 2]
    assert len(paths) == am.FILES_PAGE_SIZE + 1
    assert not truncated
    assert am.protected_files(paths) == ("calibration/model.json",)
    assert am.decide(_pr(files=paths)).action is am.Action.SKIP


def test_changed_paths_stops_at_the_rest_ceiling_and_reports_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    full = [f"outlier_nfl/mod_{i}.py" for i in range(am.FILES_PAGE_SIZE)]
    fake, calls = _paged_gh([list(full) for _ in range(am.FILES_MAX_PAGES + 2)])
    monkeypatch.setattr(am, "_gh", fake)

    paths, truncated = am.changed_paths("o/r", 1)

    assert truncated
    assert len(calls) == am.FILES_MAX_PAGES
    assert len(paths) == am.FILES_MAX_PAGES * am.FILES_PAGE_SIZE
