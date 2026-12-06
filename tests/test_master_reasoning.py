"""Master pass (M): provider fallback chain, publication, desk wiring.

Every provider call is mocked; nothing here reaches OpenAI, Anthropic or Gemini.
"""

from __future__ import annotations

import csv
import importlib.util
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import openai
import pytest

from outlier_scrapers import (
    daily_job,
    desk_snapshot,
    master_reasoning,
    pack,
    pack_index,
    provider_executor,
    run_desk,
    verdict_report,
)
from outlier_scrapers import runner_common as rc
from outlier_scrapers.models import MASTER_CHAIN, ProviderConfig

PACK_DATE = "2026-08-14"
REPO_ROOT = Path(__file__).resolve().parent.parent


def _fast_chain() -> tuple[ProviderConfig, ...]:
    """Real chain order and models, zero backoff so retries do not sleep."""
    return tuple(
        c.with_overrides(base_delay_seconds=0.0, max_delay_seconds=0.0) for c in MASTER_CHAIN
    )


def _write_pack(pack_dir: Path) -> None:
    pack_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "briefing.md").write_text("SLATE\n", encoding="utf-8")
    start = (datetime.now().astimezone() + timedelta(hours=6)).isoformat()
    with (pack_dir / "candidates.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=pack.CANDIDATES_HEADER)
        writer.writeheader()
        row = {field: "" for field in pack.CANDIDATES_HEADER}
        row.update(
            {
                "sport": "MLB",
                "event_id": "e1",
                "_event_starts_at": start,
                "market_id": "m1",
                "outcome_id": "out1",
                "market_type": "PLAYER_PROP",
                "player_id": "p1",
                "selection": "Player One Over 5.5",
                "line": "5.5",
                "price": "-110",
                "book": "FD",
                "board": "A",
                "actionable": "true",
                "market_label": "SO",
                "max_units": "2.0",
                "recommended_units_pre_news": "1.5",
                "edge_pct": "4.2",
                "model_prob_source": "blend",
            }
        )
        writer.writerow(row)


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(name, "test-key")
    monkeypatch.setattr(master_reasoning.paths, "PROJECT_ROOT", tmp_path)
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "Master.md").write_text("Master prompt body", encoding="utf-8")
    pack_dir = tmp_path / "packs" / PACK_DATE
    _write_pack(pack_dir)
    return pack_dir


def _envelope_text(pack_dir: Path, *, units: float = 1.0, contradictions: bool = True) -> str:
    index = pack_index.build_pack_index(pack_dir, policy_path=pack_dir / "no-policy.json")
    return json.dumps(
        {
            "schema_version": "1.0",
            "pass": "M",
            "pack_date": pack_dir.name,
            "candidates_sha256": index.candidates_sha256,
            "game_totals_sha256": index.game_totals_sha256,
            "team_totals_sha256": index.team_totals_sha256,
            "verdicts": [
                {
                    "market_id": "m1",
                    "outcome_id": "out1",
                    "stream": "candidates",
                    "selection": "Player One Over 5.5",
                    "line": "5.5",
                    "price": "-110",
                    "book": "FD",
                    "verdict": "BET",
                    "confidence": 0.7,
                    "recommended_units": units,
                    "evidence": [
                        {
                            "claim": "Independent blend shows a 4.2% EV edge at 5.5.",
                            "kind": "pack",
                            "subject_type": "market",
                            "player_id": None,
                            "team": None,
                            "market_id": "m1",
                            "outcome_id": "out1",
                            "source": None,
                            "tier": None,
                            "timestamp": None,
                        }
                    ],
                    "contradictions": (
                        [{"claim": "Single-book price.", "severity": "minor"}]
                        if contradictions
                        else []
                    ),
                    "kill_triggers": [
                        {"condition": "Scratched probable starter.", "observable_before_lock": True}
                    ],
                    "rejection_reasons": [],
                }
            ],
            "slate_notes": ["One-row slate."],
            "needs": [],
        }
    )


class Recorder:
    """A mocked provider transport that records how often it is called."""

    def __init__(self, behavior):
        self.behavior = behavior
        self.calls = 0

    def __call__(self, config, role_block, full_prompt, schema):
        self.calls += 1
        return self.behavior(self.calls)


def _ok(pack_dir: Path):
    return Recorder(lambda _n: _envelope_text(pack_dir))


def _quota_error() -> openai.RateLimitError:
    response = httpx.Response(429, request=httpx.Request("POST", "https://api.openai.com/v1"))
    body = {"error": {"code": "insufficient_quota", "message": "You exceeded your current quota"}}
    return openai.RateLimitError("insufficient_quota", response=response, body=body)


def _plain_rate_limit() -> openai.RateLimitError:
    response = httpx.Response(429, request=httpx.Request("POST", "https://api.openai.com/v1"))
    body = {"error": {"code": "rate_limit_exceeded", "message": "slow down"}}
    return openai.RateLimitError("rate limited", response=response, body=body)


class _FakeOpenAI:
    """Stands in for openai.OpenAI; every responses.create raises ``error``."""

    def __init__(self, error: Exception):
        self._error = error
        self.calls = 0
        outer = self

        class _Responses:
            def create(self, **_kwargs):
                outer.calls += 1
                raise outer._error

        self.responses = _Responses()


def _patch_openai_client(monkeypatch, error: Exception) -> _FakeOpenAI:
    fake = _FakeOpenAI(error)
    monkeypatch.setattr(openai, "OpenAI", lambda **_kw: fake)
    return fake


def _status(pack_dir: Path) -> dict:
    current = json.loads((pack_dir / "verdicts" / "M" / "current.json").read_text("utf-8"))
    path = pack_dir / "verdicts" / "M" / current["publication_id"] / "status_fragment.json"
    return json.loads(path.read_text(encoding="utf-8"))


# --- classification ----------------------------------------------------------


def test_quota_exhaustion_is_detected_structurally_and_by_text():
    assert master_reasoning.is_quota_exhausted(_quota_error())
    assert not master_reasoning.is_quota_exhausted(_plain_rate_limit())
    assert master_reasoning.is_quota_exhausted(RuntimeError("Your credit balance is too low"))
    assert not master_reasoning.is_quota_exhausted(RuntimeError("503 overloaded"))


def test_openai_quota_error_is_not_retryable_but_rate_limit_is(monkeypatch):
    chain = _fast_chain()
    _patch_openai_client(monkeypatch, _quota_error())
    with pytest.raises(provider_executor.ProviderCallError) as quota:
        master_reasoning._call_openai_once(chain[0], ["role"], "prompt", {})
    assert quota.value.retryable is False

    _patch_openai_client(monkeypatch, _plain_rate_limit())
    with pytest.raises(provider_executor.ProviderCallError) as limited:
        master_reasoning._call_openai_once(chain[0], ["role"], "prompt", {})
    assert limited.value.retryable is True


# --- fallback chain ----------------------------------------------------------


def test_exhausted_openai_quota_falls_through_to_anthropic_and_records_it(env, monkeypatch):
    openai_fake = _patch_openai_client(monkeypatch, _quota_error())
    anthropic_call = _ok(env)
    gemini_call = _ok(env)

    code = master_reasoning.run_master(
        env,
        chain=_fast_chain(),
        calls={
            "openai": master_reasoning._call_openai_once,
            "anthropic": anthropic_call,
            "google_gemini": gemini_call,
        },
    )

    assert code == 0
    assert openai_fake.calls == 1, "a dead balance must not be retried"
    assert anthropic_call.calls == 1
    assert gemini_call.calls == 0
    out = env / "master.md"
    assert master_reasoning.read_front_matter_field(out, "provider") == "anthropic"
    assert master_reasoning.read_front_matter_field(out, "model") == MASTER_CHAIN[1].model
    assert (
        master_reasoning.read_front_matter_field(out, "fallback_from")
        == "openai:quota_exhausted"
    )
    status = _status(env)
    assert status["provider"] == "anthropic"
    assert status["fallback_from"] == ["openai:quota_exhausted"]


def test_transient_rate_limit_retries_same_provider_before_falling_over(env):
    flaky = Recorder(
        lambda n: (_ for _ in ()).throw(
            provider_executor.ProviderCallError("429", retryable=True)
        )
        if n < 3
        else _envelope_text(env)
    )
    backup = _ok(env)
    code = master_reasoning.run_master(
        env,
        chain=_fast_chain(),
        calls={"openai": flaky, "anthropic": backup, "google_gemini": backup},
    )
    assert code == 0
    assert flaky.calls == 3
    assert backup.calls == 0
    assert master_reasoning.read_front_matter_field(env / "master.md", "provider") == "openai"
    assert master_reasoning.read_front_matter_field(env / "master.md", "fallback_from") == "none"


def test_missing_key_skips_provider(env, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")
    openai_call = _ok(env)
    anthropic_call = _ok(env)
    code = master_reasoning.run_master(
        env,
        chain=_fast_chain(),
        calls={
            "openai": openai_call,
            "anthropic": anthropic_call,
            "google_gemini": _ok(env),
        },
    )
    assert code == 0
    assert openai_call.calls == 0
    assert master_reasoning.read_front_matter_field(env / "master.md", "provider") == "anthropic"
    assert (
        master_reasoning.read_front_matter_field(env / "master.md", "fallback_from")
        == "openai:missing_api_key"
    )


def test_invalid_output_and_provider_errors_fall_through_to_gemini(env):
    garbage = Recorder(lambda _n: "not json at all")
    broken = Recorder(
        lambda _n: (_ for _ in ()).throw(provider_executor.ProviderCallError("boom"))
    )
    gemini = _ok(env)
    code = master_reasoning.run_master(
        env,
        chain=_fast_chain(),
        calls={"openai": garbage, "anthropic": broken, "google_gemini": gemini},
    )
    assert code == 0
    out = env / "master.md"
    assert master_reasoning.read_front_matter_field(out, "provider") == "google_gemini"
    assert (
        master_reasoning.read_front_matter_field(out, "fallback_from")
        == "openai:invalid_output, anthropic:provider_error"
    )


def test_master_bet_without_contradiction_is_flagged_by_the_gate(env):
    """M is red-teamed like D: an un-argued BET is a violation (warn in shadow mode)."""
    unargued = Recorder(lambda _n: _envelope_text(env, contradictions=False))
    code = master_reasoning.run_master(
        env,
        chain=_fast_chain(),
        calls={"openai": unargued, "anthropic": _ok(env), "google_gemini": _ok(env)},
    )
    assert code == 0
    current = json.loads((env / "verdicts" / "M" / "current.json").read_text("utf-8"))
    violations = json.loads(
        (env / "verdicts" / "M" / current["publication_id"] / "violations.json").read_text("utf-8")
    )
    assert "bet_missing_contradictions" in {item["code"] for item in violations}


def test_every_provider_failing_is_a_clean_failure(env):
    dead = Recorder(lambda _n: (_ for _ in ()).throw(provider_executor.ProviderCallError("x")))
    code = master_reasoning.run_master(
        env,
        chain=_fast_chain(),
        calls={"openai": dead, "anthropic": dead, "google_gemini": dead},
    )
    assert code == 1
    assert not (env / "master.md").exists()
    assert not (env / "verdicts" / "M" / "current.json").exists()


def test_request_hash_ignores_winner_and_cache_hit_skips_providers(env):
    first = _ok(env)
    calls = {"openai": first, "anthropic": _ok(env), "google_gemini": _ok(env)}
    assert master_reasoning.run_master(env, chain=_fast_chain(), calls=calls) == 0
    written_hash = rc.extract_yaml_request_hash((env / "master.md").read_text("utf-8"))

    again = _ok(env)
    calls["openai"] = again
    assert (
        master_reasoning.run_master(
            env, chain=_fast_chain(), calls=calls, refresh_if_stale=True
        )
        == 0
    )
    assert again.calls == 0
    assert rc.extract_yaml_request_hash((env / "master.md").read_text("utf-8")) == written_hash


# --- desk wiring -------------------------------------------------------------


def test_orchestrated_master_run_publishes_snapshot_and_report(env, monkeypatch):
    openai_fake = _patch_openai_client(monkeypatch, _quota_error())
    calls = {
        "openai": master_reasoning._call_openai_once,
        "anthropic": _ok(env),
        "google_gemini": _ok(env),
    }
    monkeypatch.setitem(
        run_desk.PHASE_RUNNERS,
        "M",
        lambda pack_dir, **kw: master_reasoning.run_master(
            pack_dir, chain=_fast_chain(), calls=calls, **kw
        ),
    )

    code = run_desk.orchestrate_desk(env, steps=["M"], allow_local_synth=True, hold_locks=False)

    assert code == 0 and openai_fake.calls == 1
    status = json.loads((env / "reasoning_status.json").read_text("utf-8"))
    assert status["overall"] == "FULL"
    assert status["master"]["provider"] == "anthropic"
    assert status["master"]["fallback_from"] == "openai:quota_exhausted"
    assert status["desk_snapshot"]["synthesis_source"] == "master"
    snapshot = desk_snapshot.read_desk_snapshot(env)
    assert snapshot is not None
    assert snapshot["synthesis_source"] == "master"
    assert snapshot["publications"]["M"] and not snapshot["publications"]["A"]
    report = (env / "manual_betting_report.md").read_text(encoding="utf-8")
    assert "synthesis_source: master" in report
    assert "Player One Over 5.5" in report
    assert "Evidence: Independent blend shows a 4.2% EV edge" in report
    assert "Kill trigger (pre-lock): Scratched probable starter." in report


def test_master_preferred_only_when_published_and_newest(env):
    assert verdict_report.master_preferred(env) is False
    assert (
        master_reasoning.run_master(
            env,
            chain=_fast_chain(),
            calls={"openai": _ok(env), "anthropic": _ok(env), "google_gemini": _ok(env)},
        )
        == 0
    )
    assert verdict_report.master_preferred(env) is True


def test_ae_sequence_and_default_phases_are_unchanged():
    assert run_desk.PHASES == ("A", "B", "C", "D", "E")
    assert "M" not in run_desk.PHASES
    assert run_desk.VALID_PHASES[-1] == "M"
    assert daily_job._desk_steps_for_profile("master") == ["M"]
    assert daily_job._desk_steps_for_profile("openai") == ["A"]
    assert daily_job._desk_steps_for_profile("full") == ["A", "B", "C", "D", "E"]
    assert daily_job._desk_steps_for_profile("local") == ["E"]


def test_unknown_phase_still_rejected(env):
    assert run_desk.orchestrate_desk(env, steps=["Z"]) == 1


# --- hook parity -------------------------------------------------------------


def _py_hook_pattern() -> re.Pattern[str]:
    spec = importlib.util.spec_from_file_location(
        "block_reasoning_hook", REPO_ROOT / ".claude" / "hooks" / "block-reasoning.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PATTERN


def _ps1_hook_pattern() -> re.Pattern[str]:
    text = (REPO_ROOT / ".claude" / "hooks" / "block-reasoning.ps1").read_text("utf-8")
    block = text.split("$ReasoningPattern =", 1)[1].split("$BypassToken", 1)[0]
    parts = re.findall(r"'((?:[^']|'')*)'", block)
    return re.compile("".join(parts).replace("''", "'"))


@pytest.mark.parametrize(
    "command,blocked",
    [
        ("python -m outlier_scrapers.daily_job --analysis-profile full", True),
        ("python -m outlier_scrapers.daily_job --analysis-profile=openai", True),
        ('python -m outlier_scrapers.daily_job --analysis-profile "full" --leagues MLB', True),
        ("python -m outlier_scrapers.daily_job --run-reasoning", True),
        ("python -m outlier_scrapers.run_desk", True),
        ("python -m outlier_scrapers.daily_job --analysis-profile master", False),
        ("python -m outlier_scrapers.daily_job --analysis-profile local", False),
        ("python -m outlier_scrapers.daily_job --leagues MLB", False),
        ("python -m outlier_scrapers.master_reasoning --date 2026-12-01", False),
    ],
)
def test_hook_patterns_agree_and_gate_the_right_commands(command, blocked):
    py_pattern, ps1_pattern = _py_hook_pattern(), _ps1_hook_pattern()
    assert bool(py_pattern.search(command)) is blocked
    assert bool(ps1_pattern.search(command)) is blocked
