"""Master pass runner: one self-contained prompt, OpenAI -> Anthropic -> Gemini.

``prompts/Master.md`` needs no other prompt. The pass is published as pass ``M``
through the same structured-verdict gate as A/D (PackIndex validation, versioned
``verdicts/M/<publication_id>/``), so the desk snapshot and report renderer keep
working. The A-E sequence in ``run_desk`` is a separate, opt-in path.

Fallback chain: providers are tried in order. A provider is skipped or failed over
when its API key is missing, its usage credits/quota are exhausted (a non-retryable
condition: waiting does not refill a balance), transient failures outlast its retry
budget, or its output fails envelope validation. The provider that actually produced
the published result is recorded in ``master.md`` front matter, the publication's
status fragment, and the desk status.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from outlier_scrapers import pack, paths, provider_executor
from outlier_scrapers import runner_common as rc
from outlier_scrapers.environment import load_environment
from outlier_scrapers.models import MASTER_CHAIN, MASTER_PASS, ProviderConfig

logger = logging.getLogger(__name__)

OUT_NAME = "master.md"
PROMPT_FILE = "Master.md"
KEY_ENV = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "google_gemini": "GEMINI_API_KEY",
}
OPENAI_MAX_OUTPUT_TOKENS = 32_000
ANTHROPIC_MAX_TOKENS = 16_000
GEMINI_MAX_OUTPUT_TOKENS = 32_000

# (config, role_block, full_prompt, schema) -> raw envelope text. One logical attempt.
ProviderCall = Callable[[ProviderConfig, list[str], str, dict[str, Any]], str]


class MasterError(rc.RunnerError):
    """No provider in the chain produced a publishable master result."""


@dataclass(frozen=True)
class ChainAttempt:
    provider: str
    model: str
    outcome: str  # "ok" or a short machine-readable reason


# --- failure classification --------------------------------------------------


def is_quota_exhausted(exc: BaseException) -> bool:
    """True for 'out of credits' errors, which retrying cannot fix.

    OpenAI reports exhausted credits as ``RateLimitError`` with code
    ``insufficient_quota``; Anthropic as a billing/credit-balance error; Google as
    ``RESOURCE_EXHAUSTED`` with a quota message. Match structurally first, then on text.
    """
    code = getattr(exc, "code", None)
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            code = code or err.get("code") or err.get("type")
    if isinstance(code, str) and code.lower() in {"insufficient_quota", "billing_hard_limit_reached"}:
        return True
    text = str(exc).lower()
    needles = (
        "insufficient_quota",
        "exceeded your current quota",
        "credit balance is too low",
        "billing_hard_limit",
        "purchase more credits",
    )
    return any(needle in text for needle in needles)


# --- provider transports (one logical attempt each) --------------------------


def _call_openai_once(
    config: ProviderConfig, role_block: list[str], full_prompt: str, schema: dict[str, Any]
) -> str:
    import openai

    client: Any = openai.OpenAI(timeout=config.timeout_seconds, max_retries=0)
    try:
        response = client.responses.create(
            model=config.model,
            reasoning={"effort": config.request_extra["reasoning_effort"]},
            max_output_tokens=OPENAI_MAX_OUTPUT_TOKENS,
            store=False,
            instructions="\n".join(role_block),
            input=[{"role": "user", "content": full_prompt}],
            text={
                "format": {
                    "type": "json_schema",
                    "name": "outlier_verdicts",
                    "schema": schema,
                    "strict": True,
                }
            },
        )
    except openai.RateLimitError as exc:
        # insufficient_quota is a RateLimitError too; only a true rate limit retries.
        raise provider_executor.ProviderCallError(
            f"openai rate limit: status={getattr(exc, 'status_code', None)} "
            f"code={getattr(exc, 'code', None)}",
            retryable=not is_quota_exhausted(exc),
        ) from exc
    except openai.APIError as exc:
        raise provider_executor.ProviderCallError(
            f"openai api error: {type(exc).__name__} status={getattr(exc, 'status_code', None)}"
        ) from exc
    text = getattr(response, "output_text", "") or ""
    if not text.strip():
        raise provider_executor.ProviderCallError("openai returned an empty response")
    return text


def _call_anthropic_once(
    config: ProviderConfig, role_block: list[str], full_prompt: str, schema: dict[str, Any]
) -> str:
    import anthropic

    client = anthropic.Anthropic(timeout=config.timeout_seconds, max_retries=0)
    try:
        with client.messages.stream(
            model=config.model,
            max_tokens=ANTHROPIC_MAX_TOKENS,
            system="\n".join(role_block),
            messages=[{"role": "user", "content": full_prompt}],
            tools=[{"name": "emit_verdicts", "input_schema": schema}],
            tool_choice={"type": "tool", "name": "emit_verdicts"},
        ) as stream:
            message = stream.get_final_message()
    except anthropic.RateLimitError as exc:
        raise provider_executor.ProviderCallError(
            f"anthropic rate limit: status={getattr(exc, 'status_code', None)}",
            retryable=not is_quota_exhausted(exc),
        ) from exc
    except anthropic.APIError as exc:
        raise provider_executor.ProviderCallError(
            f"anthropic api error: {type(exc).__name__} "
            f"status={getattr(exc, 'status_code', None)}",
            retryable=False,
        ) from exc
    if getattr(message, "stop_reason", None) == "refusal":
        raise provider_executor.ProviderCallError("anthropic refused the request")
    for block in message.content:
        if getattr(block, "type", None) == "tool_use" and getattr(block, "name", "") == (
            "emit_verdicts"
        ):
            return json.dumps(getattr(block, "input", {}))
    text = "".join(getattr(b, "text", "") for b in message.content)
    if not text.strip():
        raise provider_executor.ProviderCallError("anthropic returned an empty response")
    return text


def _gemini_config(role_block: list[str], schema: dict[str, Any], *, with_schema: bool) -> Any:
    from google.genai import types

    kwargs: dict[str, Any] = {
        "system_instruction": "\n".join(role_block),
        "max_output_tokens": GEMINI_MAX_OUTPUT_TOKENS,
        "response_mime_type": "application/json",
    }
    if with_schema:
        kwargs["response_json_schema"] = schema
    return types.GenerateContentConfig(**kwargs)  # no tools: pack-only, no grounding


def _call_gemini_once(
    config: ProviderConfig, role_block: list[str], full_prompt: str, schema: dict[str, Any]
) -> str:
    from google import genai

    client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
    try:
        try:
            gen_config = _gemini_config(role_block, schema, with_schema=True)
        except Exception:
            gen_config = _gemini_config(role_block, schema, with_schema=False)
        response = client.models.generate_content(
            model=config.model, contents=full_prompt, config=gen_config
        )
    except Exception as exc:
        text = str(exc)
        transient = ("429" in text or "Too Many Requests" in text) and not is_quota_exhausted(exc)
        raise provider_executor.ProviderCallError(
            f"gemini call failed: {type(exc).__name__}", retryable=transient
        ) from exc
    out = getattr(response, "text", None) or ""
    if not out.strip():
        raise provider_executor.ProviderCallError("gemini returned an empty response")
    return out


DEFAULT_CALLS: dict[str, ProviderCall] = {
    "openai": _call_openai_once,
    "anthropic": _call_anthropic_once,
    "google_gemini": _call_gemini_once,
}


# --- request identity --------------------------------------------------------


def chain_request_fields(chain: Sequence[ProviderConfig]) -> list[dict[str, object]]:
    """Content-affecting chain description. Order matters; the winner does not."""
    return [config.request_fields() for config in chain]


def _request_hash(
    chain: Sequence[ProviderConfig],
    prompt_text: str,
    *,
    pack_date: str,
    candidates_sha256: str,
    game_totals_sha256: str,
    team_totals_sha256: str,
) -> str:
    return rc.compute_request_hash(
        {
            "pass": MASTER_PASS,
            "chain": chain_request_fields(chain),
            "role_block": pack.ROLE_BLOCK,
            "prompt": prompt_text,
            "candidates_hash": candidates_sha256,
            "game_totals_hash": game_totals_sha256,
            "team_totals_hash": team_totals_sha256,
            **rc.structured_request_fields(
                pack_date=pack_date,
                candidates_sha256=candidates_sha256,
                game_totals_sha256=game_totals_sha256,
                team_totals_sha256=team_totals_sha256,
            ),
        }
    )


def provider_configuration(chain: Sequence[ProviderConfig] = MASTER_CHAIN) -> dict[str, object]:
    return {"pass": MASTER_PASS, "chain": chain_request_fields(chain)}


def has_any_key(chain: Sequence[ProviderConfig] = MASTER_CHAIN) -> bool:
    load_environment()
    return any(os.getenv(KEY_ENV[config.provider]) for config in chain)


# --- chain execution ---------------------------------------------------------


def _attempt_provider(
    config: ProviderConfig,
    call: ProviderCall,
    role_block: list[str],
    full_prompt: str,
    schema: dict[str, Any],
) -> str:
    return provider_executor.execute_with_retry(
        lambda: call(config, role_block, full_prompt, schema),
        max_attempts=config.max_attempts,
        base_delay_seconds=config.base_delay_seconds,
        max_delay_seconds=config.max_delay_seconds,
    )


def _causes(exc: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    seen: BaseException | None = exc
    while seen is not None and seen not in chain:
        chain.append(seen)
        seen = seen.__cause__ or seen.__context__
    return chain


def _reason(exc: BaseException) -> str:
    if any(is_quota_exhausted(item) for item in _causes(exc)):
        return "quota_exhausted"
    if isinstance(exc, provider_executor.ProviderCallError):
        return "retries_exhausted" if exc.retryable else "provider_error"
    if isinstance(exc, rc.RunnerError):
        return "invalid_output"
    return f"error:{type(exc).__name__}"


def run_chain(
    pack_dir: Path,
    *,
    chain: Sequence[ProviderConfig],
    calls: dict[str, ProviderCall],
    prompt_text: str,
    full_prompt: str,
    request_sha256: str,
    candidates_sha256: str,
    game_totals_sha256: str,
    team_totals_sha256: str,
    has_key: Callable[[str], bool],
) -> tuple[str, ProviderConfig, list[ChainAttempt]]:
    """Try each provider in order; publish the first valid result as pass M.

    Returns ``(raw_output, winning_config, attempts)``. Raises ``MasterError``
    when every provider is skipped or fails.
    """
    schema = rc.request_structured("verdict").schema
    attempts: list[ChainAttempt] = []
    for config in chain:
        if not has_key(config.provider):
            attempts.append(ChainAttempt(config.provider, config.model, "missing_api_key"))
            logger.warning("Master chain: %s skipped (no API key).", config.provider)
            continue
        call = calls[config.provider]
        try:
            output = _attempt_provider(config, call, pack.ROLE_BLOCK, full_prompt, schema)
            failed_before = [a for a in attempts if a.outcome != "ok"]
            rc.publish_verdict_pass(
                pack_dir,
                output,
                pass_=MASTER_PASS,
                request_sha256=request_sha256,
                candidates_sha256=candidates_sha256,
                game_totals_sha256=game_totals_sha256,
                team_totals_sha256=team_totals_sha256,
                model=config.model,
                extra_status={
                    "provider": config.provider,
                    "model": config.model,
                    "fallback_from": [f"{a.provider}:{a.outcome}" for a in failed_before],
                },
            )
        except Exception as exc:
            reason = _reason(exc)
            attempts.append(ChainAttempt(config.provider, config.model, reason))
            logger.warning(
                "Master chain: %s failed (%s: %s); trying next provider.",
                config.provider,
                reason,
                type(exc).__name__,
            )
            continue
        attempts.append(ChainAttempt(config.provider, config.model, "ok"))
        return output, config, attempts
    summary = ", ".join(f"{a.provider}={a.outcome}" for a in attempts) or "empty chain"
    raise MasterError(f"All master providers failed or were skipped: {summary}")


def _front_matter(
    winner: ProviderConfig,
    attempts: Sequence[ChainAttempt],
    *,
    candidates_sha256: str,
    game_totals_sha256: str,
    team_totals_sha256: str,
    request_sha256: str,
) -> str:
    fallback = [f"{a.provider}:{a.outcome}" for a in attempts if a.outcome != "ok"]
    return (
        "---\n"
        f"pass: {MASTER_PASS}\n"
        f"provider: {winner.provider}\n"
        f"model: {winner.model}\n"
        f"fallback_from: {', '.join(fallback) if fallback else 'none'}\n"
        f"timestamp: {datetime.now(timezone.utc).isoformat()}\n"
        f"candidates_sha256: {candidates_sha256}\n"
        f"game_totals_sha256: {game_totals_sha256}\n"
        f"team_totals_sha256: {team_totals_sha256}\n"
        f"request_sha256: {request_sha256}\n"
        "---\n\n"
    )


def read_front_matter_field(path: Path, key: str) -> str:
    """Hand-rolled reader for one scalar front-matter key; '' when absent."""
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    if not content.startswith("---\n"):
        return ""
    end = content.find("\n---\n", 4)
    if end == -1:
        return ""
    for line in content[4:end].splitlines():
        if line.startswith(f"{key}:"):
            return line.split(":", 1)[1].strip()
    return ""


def run_master(
    pack_dir: Path,
    *,
    force: bool = False,
    refresh_if_stale: bool = False,
    chain: Sequence[ProviderConfig] = MASTER_CHAIN,
    calls: dict[str, ProviderCall] | None = None,
    has_key: Callable[[str], bool] | None = None,
) -> int:
    """Run the master pass. Returns 0 on success/cache hit, 1 on failure."""
    try:
        load_environment()
        out_file = pack_dir / OUT_NAME
        if out_file.exists():
            if force:
                out_file.unlink()
            elif not refresh_if_stale:
                logger.info("Output exists. Clean no-op.")
                return 0

        totals_bytes, game_sha, team_totals_bytes, team_sha = rc.load_all_totals(pack_dir)
        raw_bytes, candidates_sha = rc.validate_candidates(
            pack_dir,
            allow_empty=rc.has_actionable_any_totals(totals_bytes, team_totals_bytes),
        )
        prompt_text = rc.read_required_text(
            paths.PROJECT_ROOT / "prompts" / PROMPT_FILE, "Prompt file"
        )
        request_sha = _request_hash(
            chain,
            prompt_text,
            pack_date=pack_dir.name,
            candidates_sha256=candidates_sha,
            game_totals_sha256=game_sha,
            team_totals_sha256=team_sha,
        )
        if out_file.exists() and refresh_if_stale:
            if rc.extract_yaml_request_hash(out_file.read_text(encoding="utf-8")) == request_sha:
                logger.info("Output exists and matches hash. Skipping.")
                return 0
            out_file.unlink()

        data_block = rc.build_reasoning_data_block(raw_bytes, totals_bytes, team_totals_bytes)
        identity_block = rc.build_pack_identity_block(
            pack_date=pack_dir.name,
            candidates_sha256=candidates_sha,
            game_totals_sha256=game_sha,
            team_totals_sha256=team_sha,
        )
        full_prompt = prompt_text + "\n\n" + identity_block + "\nData:\n" + data_block
        key_check = has_key or (lambda provider: bool(os.getenv(KEY_ENV[provider])))
        output, winner, attempts = run_chain(
            pack_dir,
            chain=chain,
            calls=calls or DEFAULT_CALLS,
            prompt_text=prompt_text,
            full_prompt=full_prompt,
            request_sha256=request_sha,
            candidates_sha256=candidates_sha,
            game_totals_sha256=game_sha,
            team_totals_sha256=team_sha,
            has_key=key_check,
        )
        rc.atomic_write(
            pack_dir,
            OUT_NAME,
            _front_matter(
                winner,
                attempts,
                candidates_sha256=candidates_sha,
                game_totals_sha256=game_sha,
                team_totals_sha256=team_sha,
                request_sha256=request_sha,
            ),
            output,
        )
        logger.info("Master pass written by %s (%s).", winner.provider, winner.model)
        return 0
    except rc.RunnerError as exc:
        logger.error(str(exc))
        return 1
    except Exception as exc:
        logger.error("Unexpected master runner error: %s", type(exc).__name__)
        return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Master single-pass runner (paid reasoning).")
    parser.add_argument("--date", default=datetime.now().astimezone().strftime("%Y-%m-%d"))
    parser.add_argument("--force", action="store_true", help="Force replace output.")
    args = parser.parse_args(argv)
    return run_master(paths.PROJECT_ROOT / "packs" / args.date, force=args.force)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sys.exit(main())
