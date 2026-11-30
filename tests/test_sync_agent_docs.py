from scripts import sync_agent_docs


def test_common_invariants_include_structured_verdict_contracts():
    block = sync_agent_docs.COMMON_INVARIANTS_BLOCK

    assert "9. Whitelisted ≠ Recommendable" in block
    assert "10. Structured desk verdicts" in block
    assert "desk_snapshot.json" in block


def test_update_file_invariants_is_idempotent(tmp_path):
    target = tmp_path / "AGENTS.md"
    target.write_text(
        "# Test\n\n"
        + sync_agent_docs.INVARIANT_HEADER
        + "\n1. stale invariant\n",
        encoding="utf-8",
    )

    assert sync_agent_docs.update_file_invariants(target) is True
    first = target.read_text(encoding="utf-8")
    assert first.count(sync_agent_docs.INVARIANT_HEADER) == 1
    assert "10. Structured desk verdicts" in first

    assert sync_agent_docs.update_file_invariants(target) is False
    assert target.read_text(encoding="utf-8") == first


def _doc(tail: str) -> str:
    return (
        "# Title\n\nintro\n\n"
        + sync_agent_docs.COMMON_INVARIANTS_BLOCK
        + "\n\n**House rule (calibration lock):** never write `calibration`.\n\n"
        + tail
    )


def test_resync_keeps_paragraphs_after_invariants(tmp_path):
    f = tmp_path / "CLAUDE.md"
    f.write_text(_doc("## NFL pipeline requests\n\nrunbook\n"), encoding="utf-8", newline="\n")
    before = f.read_bytes()
    sync_agent_docs.update_file_invariants(f)
    assert f.read_bytes() == before


def test_stale_block_replaced_without_eating_following_text(tmp_path):
    f = tmp_path / "GEMINI.md"
    doc = _doc("## Next\n\nkeep me\n").replace("Pitcher Strikeouts (SO) only", "STALE")
    f.write_text(doc, encoding="utf-8", newline="\n")
    assert sync_agent_docs.update_file_invariants(f) is True
    out = f.read_text(encoding="utf-8")
    assert "STALE" not in out
    assert "House rule (calibration lock)" in out and "keep me" in out


def test_sync_writes_lf_not_crlf(tmp_path):
    f = tmp_path / "GROK.md"
    f.write_text("# T\n\nno block yet\n", encoding="utf-8", newline="\n")
    sync_agent_docs.update_file_invariants(f)
    assert b"\r\n" not in f.read_bytes()
