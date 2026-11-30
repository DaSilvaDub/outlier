"""OUTLIER_NFL_REPORTS_DIR redirects NFL report output (scheduled tasks use it)."""
from pathlib import Path

from outlier_nfl import archive_legacy
from outlier_nfl.constants import REPORTS_DIR_ENV, resolve_reports_dir


def test_default_is_reports_nfl(monkeypatch):
    monkeypatch.delenv(REPORTS_DIR_ENV, raising=False)
    assert resolve_reports_dir() == Path("reports/NFL")
    assert resolve_reports_dir(Path("/x/reports/NFL")) == Path("/x/reports/NFL")


def test_env_overrides_any_default(monkeypatch, tmp_path):
    monkeypatch.setenv(REPORTS_DIR_ENV, str(tmp_path / "out"))
    assert resolve_reports_dir() == tmp_path / "out"
    assert resolve_reports_dir(Path("/x/reports/NFL")) == tmp_path / "out"


def test_blank_env_is_ignored(monkeypatch):
    monkeypatch.setenv(REPORTS_DIR_ENV, "   ")
    assert resolve_reports_dir() == Path("reports/NFL")


def test_archive_legacy_default_honours_env(monkeypatch, tmp_path):
    monkeypatch.setenv(REPORTS_DIR_ENV, str(tmp_path / "gen"))
    assert archive_legacy.default_reports_dir(tmp_path / "data" / "NFL") == tmp_path / "gen"
