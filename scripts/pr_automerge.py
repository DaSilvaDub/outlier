"""Deterministic pull-request triage and auto-merge for GitHub Actions.

No model is called here (house rule: no paid reasoning outside the master pass). "Review" is a
fixed policy: a PR merges only when it is a same-repo, non-draft PR whose required checks all
passed on a head that already contains the current base, that carries no hold label or
changes-requested review, and that touches none of the protected paths. Everything else is
reported with the reason it was skipped, so a backlog is explainable instead of silent.

The decision function is pure (`decide`); `main` is the only part that talks to GitHub, through
the `gh` CLI. Pull-request code is never checked out or executed.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

REQUIRED_CHECKS = ("core", "typecheck", "provider")
HOLD_LABELS = frozenset({"hold", "do-not-merge", "wip", "needs-human"})
# A PR touching any of these never merges unattended. calibration/ and data/ are the house-rule
# lock; the hold file gates publication; .github/ and this script are the automation itself.
PROTECTED_PREFIXES = (
    "calibration/",
    "data/",
    ".github/",
    "scripts/pr_automerge.py",
    "docs/remediation/publication_hold.json",
)
# `gh pr list --json files` reads GitHub's GraphQL `files` connection, which gh requests as
# `files(first: 100)` and never paginates, so it silently stops at 100 paths per PR. The REST
# file list is the only complete source for the protected-path gate; it has its own 3000-file
# ceiling, past which the list is incomplete and the PR is left to a human.
FILES_PAGE_SIZE = 100
FILES_MAX_PAGES = 30
BACKLOG_THRESHOLD = 8
MAX_UPDATES_PER_RUN = 3
BACKLOG_ISSUE_TITLE = "PR backlog needs attention"


class Action(Enum):
    MERGE = "merge"
    UPDATE_BRANCH = "update-branch"
    SKIP = "skip"


@dataclass(frozen=True)
class PullRequest:
    number: int
    title: str
    is_draft: bool
    labels: frozenset[str]
    same_repo: bool
    mergeable: str
    review_decision: str
    checks: Mapping[str, str]
    files: tuple[str, ...]
    behind_by: int
    head_sha: str = ""
    url: str = ""
    files_truncated: bool = False


@dataclass(frozen=True)
class Decision:
    pr: PullRequest
    action: Action
    reason: str
    blockers: tuple[str, ...] = field(default=())


def protected_files(files: Iterable[str]) -> tuple[str, ...]:
    """Return the changed paths that automation must leave to a human."""
    normalized = (f.replace("\\", "/").removeprefix("./") for f in files)
    return tuple(f for f in normalized if f.startswith(PROTECTED_PREFIXES))


def check_state(checks: Mapping[str, str], required: Sequence[str]) -> str:
    """Collapse required checks to 'success', 'pending' or 'failed'."""
    states = [checks.get(name, "missing").lower() for name in required]
    if any(s in {"failure", "cancelled", "timed_out", "action_required", "error"} for s in states):
        return "failed"
    if all(s == "success" for s in states):
        return "success"
    return "pending"


def decide(
    pr: PullRequest,
    *,
    required: Sequence[str] = REQUIRED_CHECKS,
    can_update_branch: bool = False,
) -> Decision:
    """Pure policy: what should automation do with this PR right now."""

    def skip(reason: str, *blockers: str) -> Decision:
        return Decision(pr, Action.SKIP, reason, tuple(blockers))

    if pr.is_draft:
        return skip("draft")
    if not pr.same_repo:
        return skip("fork PR: never auto-merged")
    held = sorted(pr.labels & HOLD_LABELS)
    if held:
        return skip(f"hold label: {', '.join(held)}")
    if pr.review_decision == "CHANGES_REQUESTED":
        return skip("changes requested")
    if pr.files_truncated:
        return skip("changed file list is truncated; cannot clear protected paths")
    touched = protected_files(pr.files)
    if touched:
        return skip("touches protected paths; needs a human", *touched)
    if pr.mergeable == "CONFLICTING":
        return skip("merge conflict; needs a human or its author")
    if pr.mergeable != "MERGEABLE":
        return skip("mergeability not computed yet; retry next run")

    state = check_state(pr.checks, required)
    if state == "failed":
        return skip("a required check failed")
    if state == "pending":
        return skip("required checks pending or missing")
    if pr.behind_by > 0:
        if can_update_branch:
            return Decision(pr, Action.UPDATE_BRANCH, f"{pr.behind_by} commit(s) behind base")
        return skip(
            f"{pr.behind_by} commit(s) behind base and no AUTOMERGE_TOKEN to refresh it "
            "(a GITHUB_TOKEN push would not re-run CI)"
        )
    return Decision(pr, Action.MERGE, "checks green, up to date, no blockers")


def _gh(*args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["gh", *args], capture_output=True, text=True, check=False, encoding="utf-8"
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed: {result.stderr.strip()}")
    return result.stdout


def _check_map(rollup: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in rollup:
        name = str(item.get("name") or item.get("context") or "")
        if not name:
            continue
        if item.get("status") not in (None, "COMPLETED"):
            out[name] = "pending"
        else:
            out[name] = str(item.get("conclusion") or item.get("state") or "pending").lower()
    return out


def changed_paths(repo: str, number: int) -> tuple[tuple[str, ...], bool]:
    """Every changed path on a PR, plus whether GitHub truncated the list.

    Paged explicitly rather than with `--paginate` so a short page is the only stop condition
    and a run never mistakes a cut-off listing for a complete one.
    """
    paths: list[str] = []
    for page in range(1, FILES_MAX_PAGES + 1):
        batch = json.loads(
            _gh("api", f"repos/{repo}/pulls/{number}/files"
                       f"?per_page={FILES_PAGE_SIZE}&page={page}")
        )
        paths.extend(str(f["filename"]) for f in batch)
        if len(batch) < FILES_PAGE_SIZE:
            return tuple(paths), False
    return tuple(paths), True


def load_prs(repo: str, base: str) -> list[PullRequest]:
    fields = (
        "number,title,isDraft,labels,isCrossRepository,mergeable,reviewDecision,"
        "statusCheckRollup,headRefOid,url"
    )
    raw = json.loads(_gh("pr", "list", "--repo", repo, "--state", "open", "--limit", "200",
                         "--json", fields))
    prs: list[PullRequest] = []
    for item in raw:
        sha = item["headRefOid"]
        behind = int(
            _gh("api", f"repos/{repo}/compare/{base}...{sha}", "--jq", ".behind_by").strip() or 0
        )
        files, files_truncated = changed_paths(repo, item["number"])
        prs.append(
            PullRequest(
                number=item["number"],
                title=item["title"],
                is_draft=item["isDraft"],
                labels=frozenset(label["name"].lower() for label in item["labels"]),
                same_repo=not item["isCrossRepository"],
                mergeable=item["mergeable"],
                review_decision=item.get("reviewDecision") or "",
                checks=_check_map(item["statusCheckRollup"] or []),
                files=files,
                behind_by=behind,
                head_sha=sha,
                url=item["url"],
                files_truncated=files_truncated,
            )
        )
    return sorted(prs, key=lambda p: p.number)


def render_report(decisions: Sequence[Decision], *, live: bool) -> str:
    lines = [f"## PR automerge ({'LIVE' if live else 'DRY RUN'})", ""]
    if not decisions:
        return "\n".join([*lines, "No open pull requests."])
    lines += ["| PR | Action | Reason |", "|---|---|---|"]
    for d in decisions:
        extra = f" ({', '.join(d.blockers[:3])})" if d.blockers else ""
        lines.append(f"| #{d.pr.number} {d.pr.title[:60]} | {d.action.value} | {d.reason}{extra} |")
    return "\n".join(lines)


def sync_backlog_issue(repo: str, decisions: Sequence[Decision], threshold: int) -> None:
    """Open/refresh one tracking issue while the backlog is large; close it when it clears."""
    found = json.loads(
        _gh("issue", "list", "--repo", repo, "--state", "open", "--search",
            f'"{BACKLOG_ISSUE_TITLE}" in:title', "--json", "number,title")
    )
    existing = next((i["number"] for i in found if i["title"] == BACKLOG_ISSUE_TITLE), None)
    stuck = [d for d in decisions if d.action is Action.SKIP]
    if len(decisions) <= threshold:
        if existing:
            _gh("issue", "close", str(existing), "--repo", repo, "--comment",
                f"Backlog is down to {len(decisions)} open PR(s).")
        return
    body = [f"{len(decisions)} PRs are open (threshold {threshold}). Why each is not merging:", ""]
    body += [f"- #{d.pr.number} {d.pr.title[:70]}: {d.reason}" for d in stuck]
    text = "\n".join(body)
    if existing:
        _gh("issue", "edit", str(existing), "--repo", repo, "--body", text)
    else:
        _gh("issue", "create", "--repo", repo, "--title", BACKLOG_ISSUE_TITLE, "--body", text)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--base", default="master")
    parser.add_argument("--live", action="store_true", help="actually merge/update (default: dry)")
    parser.add_argument("--can-update-branch", action="store_true")
    parser.add_argument("--backlog-threshold", type=int, default=BACKLOG_THRESHOLD)
    args = parser.parse_args(argv)
    if not args.repo:
        parser.error("--repo or GITHUB_REPOSITORY is required")

    decisions = [
        decide(pr, can_update_branch=args.can_update_branch)
        for pr in load_prs(args.repo, args.base)
    ]
    print(render_report(decisions, live=args.live))
    if not args.live:
        return 0

    # One merge per run: each merge moves the base, so the rest must be re-validated.
    merged = False
    updates = 0
    for d in decisions:
        if d.action is Action.MERGE and not merged:
            _gh("pr", "merge", str(d.pr.number), "--repo", args.repo, "--merge",
                "--match-head-commit", d.pr.head_sha)
            print(f"merged #{d.pr.number}")
            merged = True
        elif d.action is Action.UPDATE_BRANCH and updates < MAX_UPDATES_PER_RUN:
            _gh("pr", "update-branch", str(d.pr.number), "--repo", args.repo, check=False)
            print(f"updated #{d.pr.number}")
            updates += 1
    sync_backlog_issue(args.repo, decisions, args.backlog_threshold)
    return 0


if __name__ == "__main__":
    sys.exit(main())
