"""Compress old ``Older_Data`` run folders into one zip per run.

``organize_desktop_today.py`` copies ``Fresh_Data/<SPORT>`` into
``Older_Data/<SPORT>/Run_<timestamp>/`` before each refresh and never compresses or prunes
those copies, so the folder grew to ~40 GB / 100k files (the 2026-11-29 disk-full incident).
This tool turns each run older than ``--keep-days`` into ``Run_<timestamp>.zip`` (about 13x
smaller on the JSON-heavy NFL runs) and removes the folder only after the zip is verified.

Safety rules:
- Dry run by default; nothing is written or removed without ``--apply``.
- The newest *complete* run per sport (the one with ``_archive_manifest.json``) always stays a
  folder: the organizer compares Fresh_Data against it to decide whether to archive again.
- Every zip is verified against the source (file set, sizes and CRC-32) before the source
  folder is removed. A zip is written to ``*.zip.tmp`` first and renamed only when verified.
- An existing zip is reused only when it verifies against the folder; it is never overwritten.
- Runs containing OneDrive cloud-only placeholders are skipped (reading them would silently
  download them and fill the disk).
- Archiving refuses to start a run when it would leave less than ``--min-free-gb`` free.

Extract a run with ``Expand-Archive Run_<ts>.zip -DestinationPath Older_Data\\<SPORT>``; the
zip stores paths as ``Run_<ts>/...`` so it restores the original folder layout.
"""

from __future__ import annotations

import argparse
import datetime
import os
import re
import shutil
import stat
import sys
import time
import zipfile
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TODAY_ROOT = Path(r"C:\Users\dasil\OneDrive\Desktop\Today")
MANIFEST_NAME = "_archive_manifest.json"
DEFAULT_KEEP_DAYS = 3
DEFAULT_MIN_FREE_GB = 5.0
_GB = 1024**3
_CHUNK = 1024 * 1024
_RUN_RE = re.compile(r"^Run_(\d{4})-(\d{2})-(\d{2})_(\d{2})(\d{2})(\d{2})(?:_\d+)?$")
# FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS | FILE_ATTRIBUTE_RECALL_ON_OPEN (OneDrive cloud-only)
_CLOUD_ATTRS = 0x400000 | 0x40000

DiskUsageFn = Callable[[Path], "shutil._ntuple_diskusage"]
LogFn = Callable[[str], None]


class ArchiveError(RuntimeError):
    """Base class for failures that leave the source folder untouched."""


class ArchiveVerificationError(ArchiveError):
    """A zip does not match its source folder."""


class InsufficientDiskSpace(ArchiveError):
    """Writing the zip would push free space below the configured floor."""


@dataclass(frozen=True)
class ArchiveSummary:
    planned: int
    zipped: int
    skipped_cloud_only: int
    bytes_before: int
    bytes_after: int
    errors: list[str]
    deferred: int = 0  # eligible runs left for a later pass when the time budget ran out


def parse_run_time(name: str) -> datetime.datetime | None:
    match = _RUN_RE.match(name)
    if not match:
        return None
    year, month, day, hour, minute, second = (int(part) for part in match.groups())
    try:
        return datetime.datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None


def _run_files(run_dir: Path) -> list[Path]:
    """Regular files under ``run_dir``; symlinks are neither followed nor archived."""
    files: list[Path] = []
    for root, _dirs, names in os.walk(run_dir):
        for name in names:
            path = Path(root) / name
            if not path.is_symlink():
                files.append(path)
    return sorted(files)


def _arcname(run_dir: Path, path: Path) -> str:
    return f"{run_dir.name}/{path.relative_to(run_dir).as_posix()}"


def _is_cloud_placeholder(path: Path) -> bool:
    attrs = getattr(os.lstat(path), "st_file_attributes", 0)
    return bool(attrs & _CLOUD_ATTRS)


def _file_crc(path: Path) -> int:
    crc = 0
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            crc = zlib.crc32(chunk, crc)
    return crc


def verify_zip(run_dir: Path, zip_path: Path) -> None:
    """Raise ArchiveVerificationError unless the zip holds exactly the folder's files."""
    expected = {_arcname(run_dir, p): p for p in _run_files(run_dir)}
    with zipfile.ZipFile(zip_path) as zf:
        bad = zf.testzip()
        if bad is not None:
            raise ArchiveVerificationError(f"{zip_path.name}: corrupt member {bad}")
        actual = {i.filename: i for i in zf.infolist() if not i.is_dir()}
    if set(actual) != set(expected):
        missing = len(set(expected) - set(actual))
        extra = len(set(actual) - set(expected))
        raise ArchiveVerificationError(
            f"{zip_path.name}: file set differs from {run_dir.name} "
            f"({missing} missing, {extra} unexpected)"
        )
    for name, path in expected.items():
        info = actual[name]
        if info.file_size != path.stat().st_size or info.CRC != _file_crc(path):
            raise ArchiveVerificationError(f"{zip_path.name}: {name} does not match its source")


def write_zip(run_dir: Path, zip_path: Path) -> None:
    """Write and verify ``zip_path`` via a temp file; the final name only appears if verified."""
    if zip_path.exists():
        raise ArchiveError(f"{zip_path.name} already exists; refusing to overwrite")
    tmp_path = zip_path.with_name(zip_path.name + ".tmp")
    try:
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for path in _run_files(run_dir):
                zf.write(path, _arcname(run_dir, path))
        verify_zip(run_dir, tmp_path)
        os.replace(tmp_path, zip_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _remove_tree(path: Path, retries: int = 5, delay: float = 0.5) -> None:
    """rmtree with retries for transient OneDrive/AV locks and read-only files."""
    for attempt in range(1, retries + 1):
        try:
            shutil.rmtree(path)
            return
        except OSError:
            if attempt == retries:
                raise
            for root, dirs, names in os.walk(path):
                for name in (*dirs, *names):
                    try:
                        os.chmod(os.path.join(root, name), stat.S_IWRITE | stat.S_IREAD)
                    except OSError:
                        pass
            time.sleep(delay * attempt)


def _is_archived_shell(run: Path) -> bool:
    """Empty folder left behind after archiving (sync filters can block removing it)."""
    return (run.parent / f"{run.name}.zip").is_file() and not _run_files(run)


def _candidates(
    today_root: Path, keep_days: int, now: datetime.datetime, sports: Iterable[str] | None
) -> list[tuple[str, Path]]:
    cutoff = now - datetime.timedelta(days=keep_days)
    wanted = {s.upper() for s in sports} if sports else None
    older_root = today_root / "Older_Data"
    found: list[tuple[str, Path]] = []
    if not older_root.is_dir():
        return found
    for sport_dir in sorted(p for p in older_root.iterdir() if p.is_dir()):
        if wanted and sport_dir.name.upper() not in wanted:
            continue
        runs = sorted(
            p for p in sport_dir.iterdir() if p.is_dir() and parse_run_time(p.name) is not None
        )
        baseline = next((p for p in reversed(runs) if (p / MANIFEST_NAME).is_file()), None)
        for run in runs:
            run_time = parse_run_time(run.name)
            if _is_archived_shell(run):
                continue
            if run != baseline and run_time is not None and run_time < cutoff:
                found.append((sport_dir.name, run))
    return found


def _check_free_space(
    target: Path, needed: int, min_free_gb: float, disk_usage: DiskUsageFn
) -> None:
    free = disk_usage(target).free
    if free - needed < min_free_gb * _GB:
        raise InsufficientDiskSpace(
            f"Insufficient disk space on {target.anchor or target}: {free / _GB:.2f} GB free, "
            f"zipping needs up to {needed / _GB:.2f} GB and {min_free_gb:.1f} GB must remain free"
        )


def _archive_one(
    run: Path, today_root: Path, min_free_gb: float, disk_usage: DiskUsageFn
) -> tuple[int, int]:
    """Zip (or reuse a matching zip for) one run, then remove it. Returns (raw, zip) bytes."""
    files = _run_files(run)
    raw = sum(p.stat().st_size for p in files)
    zip_path = run.parent / f"{run.name}.zip"
    if zip_path.exists():
        verify_zip(run, zip_path)  # never overwrite: a mismatch raises and keeps both
    else:
        _check_free_space(today_root, raw, min_free_gb, disk_usage)
        write_zip(run, zip_path)
    try:
        _remove_tree(run)
    except OSError:
        if _run_files(run):  # files still there: a real failure
            raise
        # only an empty folder the sync filter refuses to delete; the zip is verified
    return raw, zip_path.stat().st_size


def archive_older_data(
    today_root: Path,
    *,
    keep_days: int = DEFAULT_KEEP_DAYS,
    apply: bool = False,
    now: datetime.datetime | None = None,
    min_free_gb: float = DEFAULT_MIN_FREE_GB,
    disk_usage: DiskUsageFn | None = None,
    sports: Iterable[str] | None = None,
    log: LogFn | None = None,
    max_seconds: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> ArchiveSummary:
    """Zip eligible runs. ``max_seconds`` stops starting new runs once spent (apply mode only).

    A large OneDrive backlog can take hours; the budget lets it drain over several daily passes
    instead of blocking the caller. A run already started is always finished.
    """
    disk_usage = disk_usage or shutil.disk_usage
    started = clock()
    deferred = 0
    emit = log or (lambda _msg: None)
    planned = zipped = skipped = before = after = 0
    errors: list[str] = []
    for sport, run in _candidates(today_root, keep_days, now or datetime.datetime.now(), sports):
        planned += 1
        if apply and max_seconds is not None and clock() - started >= max_seconds:
            deferred += 1
            continue
        try:
            if any(_is_cloud_placeholder(p) for p in _run_files(run)):
                skipped += 1
                emit(f"[SKIP] {sport}/{run.name}: has cloud-only files (sync first)")
                continue
            if not apply:
                before += sum(p.stat().st_size for p in _run_files(run))
                emit(f"[WOULD ZIP] {sport}/{run.name}")
                continue
            raw, packed = _archive_one(run, today_root, min_free_gb, disk_usage)
        except (ArchiveError, OSError, zipfile.BadZipFile) as exc:
            errors.append(f"{sport}/{run.name}: {exc}")
            emit(f"[FAIL] {sport}/{run.name}: {exc}")
            continue
        zipped, before, after = zipped + 1, before + raw, after + packed
        emit(f"[ZIPPED] {sport}/{run.name}: {raw / 2**20:.0f} MB -> {packed / 2**20:.0f} MB")
    if deferred:
        emit(f"[BUDGET] {max_seconds:.0f}s spent; {deferred} run(s) deferred to the next pass")
    return ArchiveSummary(planned, zipped, skipped, before, after, errors, deferred)


def _keep_days(value: str) -> int:
    try:
        days = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid --keep-days {value!r}") from exc
    if days < 0:
        raise argparse.ArgumentTypeError("--keep-days must be >= 0")
    return days


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--today-root", type=Path, default=DEFAULT_TODAY_ROOT)
    parser.add_argument("--keep-days", type=_keep_days, default=DEFAULT_KEEP_DAYS)
    parser.add_argument("--sport", action="append", choices=["NBA", "NFL", "NCAA"])
    parser.add_argument("--min-free-gb", type=float, default=DEFAULT_MIN_FREE_GB)
    parser.add_argument("--apply", action="store_true", help="write zips and remove folders")
    parser.add_argument("--max-seconds", type=float, default=None, help="stop starting new runs after this long")
    args = parser.parse_args(argv)

    summary = archive_older_data(
        args.today_root,
        keep_days=args.keep_days,
        apply=args.apply,
        min_free_gb=args.min_free_gb,
        sports=args.sport,
        log=print,
        max_seconds=args.max_seconds,
    )
    mode = "APPLIED" if args.apply else "DRY RUN (nothing changed; pass --apply to archive)"
    gb = 1 / _GB
    print(
        f"[{mode}] runs eligible: {summary.planned}, zipped: {summary.zipped}, "
        f"skipped cloud-only: {summary.skipped_cloud_only}, errors: {len(summary.errors)}"
    )
    if args.apply:
        print(f"raw {summary.bytes_before * gb:.2f} GB -> zipped {summary.bytes_after * gb:.2f} GB")
    else:
        print(f"would compress {summary.bytes_before * gb:.2f} GB of run folders (about 5-13x)")
    for err in summary.errors:
        print(f"[ERROR] {err}", file=sys.stderr)
    return 1 if summary.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
