"""
copy — directory copy with HDD/SSD paths and optional robocopy backend.
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from os_toolkit.core.format import format_progress_bar, human_readable_size
from os_toolkit.core.paths import extended_path, is_under, strip_extended_path

_MAX_LISTED_FAILURES = 20


def _dest_cache(dest: str, resume: bool) -> dict[str, int]:
    if not resume or not os.path.isdir(extended_path(dest)):
        return {}
    from os_toolkit.analysis.usage import index_file_sizes

    return index_file_sizes(dest)


def _rel_dir(dirpath: str, src: str) -> str:
    """Relative directory of a walked path, tolerating extended-length prefixes."""
    return os.path.relpath(strip_extended_path(dirpath), strip_extended_path(src))


def _is_drive_root(path: str) -> bool:
    """True when path is a filesystem root such as C:\\ or /."""
    plain = strip_extended_path(os.path.abspath(path))
    return os.path.dirname(plain) == plain


class _Stats:
    """Counters for one transfer run."""

    def __init__(self) -> None:
        self.copied = 0
        self.skipped = 0
        self.failed = 0
        self.copied_bytes = 0
        self.skipped_bytes = 0
        self.failed_bytes = 0
        self.processed_bytes = 0
        self.done = 0
        self.failures: list[tuple[str, str]] = []

    def fail(self, path: str, exc: BaseException, size: int = 0) -> None:
        self.failed += 1
        self.failed_bytes += size
        self.failures.append((strip_extended_path(path), str(exc)))

    def skip(self, size: int) -> None:
        self.skipped += 1
        self.skipped_bytes += size
        self.processed_bytes += size
        self.done += 1

    def copy_ok(self, size: int) -> None:
        self.copied += 1
        self.copied_bytes += size
        self.processed_bytes += size
        self.done += 1

    def copy_failed(self, path: str, exc: BaseException, size: int) -> None:
        self.fail(path, exc, size)
        self.processed_bytes += size
        self.done += 1


def _scan_source_totals(src: str) -> tuple[int, int]:
    """Return (file_count, total_bytes) for progress reporting."""
    files = 0
    total = 0
    for dirpath, _, filenames in os.walk(extended_path(src)):
        for f in filenames:
            files += 1
            try:
                total += os.stat(os.path.join(dirpath, f)).st_size
            except OSError:
                pass
    return files, total


def _maybe_progress(
    files_done: int,
    total_files: int,
    bytes_done: int,
    bytes_total: int,
    elapsed: float,
    verbosity: int,
    last_at: float,
    speed_bytes: Optional[int] = None,
) -> float:
    if verbosity < 1:
        return last_at
    now = time.time()
    if files_done % 1000 == 0 or now - last_at >= 2.0:
        line = format_progress_bar(
            bytes_done,
            bytes_total,
            elapsed,
            files_done,
            total_files,
            speed_bytes=speed_bytes,
        )
        sys.stdout.write(f"\r{line}  ")
        sys.stdout.flush()
        return now
    return last_at


def _print_transfer_summary(
    duration: float,
    dry_run: bool,
    copied: int,
    skipped: int,
    failed: int,
    dryrun_count: int,
    bytes_actually_copied: int,
    bytes_dryrun: int,
    skipped_bytes: Optional[int] = None,
    failed_bytes: Optional[int] = None,
    failures: Optional[list[tuple[str, str]]] = None,
) -> None:
    avg_speed = (
        f"{human_readable_size(int(bytes_actually_copied / duration))}/s"
        if bytes_actually_copied > 0 and duration > 0
        else "--"
    )
    print(f"\nTransfer complete  - {duration:.1f} s\n")
    if dry_run:
        print(
            f"    {'Would copy':<12}: {dryrun_count:>6,} files  ({human_readable_size(bytes_dryrun)})"
        )
        print(f"    {'Skipped':<12}: {skipped:>6,} files  (already up to date)")
    else:
        print(
            f"    {'Copied':<12}: {copied:>6,} files  ({human_readable_size(bytes_actually_copied)})"
        )
        skip_bytes = (
            f"  ({human_readable_size(skipped_bytes)})" if skipped_bytes is not None else ""
        )
        print(
            f"    {'Skipped':<12}: {skipped:>6,} files{skip_bytes}  (already up to date)"
        )
        fail_bytes = (
            f"  ({human_readable_size(failed_bytes)})" if failed_bytes is not None else ""
        )
        print(f"    {'Failed':<12}: {failed:>6,} files{fail_bytes}")
        print(f"    {'Avg speed':<12}: {avg_speed}")
    if failures:
        print(f"\n    Failures ({len(failures):,}):")
        for path, err in failures[:_MAX_LISTED_FAILURES]:
            print(f"      {path}: {err}")
        hidden = len(failures) - _MAX_LISTED_FAILURES
        if hidden > 0:
            print(f"      ... and {hidden:,} more")


def _finish(
    stats: _Stats,
    t0: float,
    dry_run: bool,
    verbosity: int,
    dryrun_bytes: int = 0,
) -> bool:
    duration = time.time() - t0
    if verbosity >= 1:
        sys.stdout.write("\n")
    _print_transfer_summary(
        duration,
        dry_run,
        stats.copied,
        stats.skipped,
        stats.failed,
        stats.copied,
        stats.copied_bytes if not dry_run else 0,
        dryrun_bytes,
        skipped_bytes=stats.skipped_bytes,
        failed_bytes=stats.failed_bytes,
        failures=stats.failures,
    )
    if verbosity >= 2:
        print(
            f"done {duration:.1f}s copied={stats.copied} "
            f"skipped={stats.skipped} failed={stats.failed}"
        )
    return stats.failed == 0


def _source_has_files(source_dir: str) -> bool:
    for _, _, filenames in os.walk(extended_path(source_dir)):
        if filenames:
            return True
    return False


def _source_file_count(source_dir: str) -> int:
    return sum(len(fs) for _, _, fs in os.walk(extended_path(source_dir)))


def _resume_match(dest_sizes: dict[str, int], rf: str, src_size: Optional[int]) -> bool:
    if not dest_sizes or src_size is None:
        return False
    return dest_sizes.get(rf) == src_size


def hdd_copy(
    src: str, dst: str, resume: bool = True, dry_run: bool = False, verbosity: int = 1
) -> bool:
    src, dst = os.path.abspath(src), os.path.abspath(dst)
    dest_sizes = _dest_cache(dst, resume)
    stats = _Stats()
    total_files = total_bytes = 0
    if verbosity >= 1:
        total_files, total_bytes = _scan_source_totals(src)
    last_at, t0 = time.time(), time.time()

    def _walk_error(exc: OSError) -> None:
        stats.fail(exc.filename or src, exc)

    for dirpath, _, filenames in os.walk(extended_path(src), onerror=_walk_error):
        rel = _rel_dir(dirpath, src)
        d = dst if rel == "." else os.path.join(dst, rel)
        dir_ok = True
        if not dry_run:
            try:
                os.makedirs(extended_path(d), exist_ok=True)
            except OSError as exc:
                dir_ok = False
                stats.fail(d, exc)
        for f in filenames:
            sp = os.path.join(dirpath, f)
            src_size: Optional[int] = None
            try:
                src_size = os.stat(extended_path(sp)).st_size
            except OSError:
                src_size = None
            size = src_size or 0
            rf = f if rel == "." else os.path.join(rel, f)
            if _resume_match(dest_sizes, rf, src_size):
                stats.skip(size)
            elif not dir_ok:
                stats.copy_failed(sp, OSError("destination directory unavailable"), size)
            elif dry_run:
                stats.copy_ok(size)
            else:
                try:
                    shutil.copy2(extended_path(sp), extended_path(os.path.join(d, f)))
                    stats.copy_ok(size)
                except OSError as exc:
                    stats.copy_failed(sp, exc, size)
            last_at = _maybe_progress(
                stats.done,
                total_files,
                stats.processed_bytes,
                total_bytes,
                time.time() - t0,
                verbosity,
                last_at,
                speed_bytes=stats.copied_bytes,
            )
    dryrun_bytes = stats.copied_bytes if dry_run else 0
    return _finish(stats, t0, dry_run, verbosity, dryrun_bytes)


def ssd_copy(
    src: str,
    dst: str,
    workers: int = 8,
    resume: bool = True,
    dry_run: bool = False,
    verbosity: int = 1,
) -> bool:
    src, dst = os.path.abspath(src), os.path.abspath(dst)
    dest_sizes = _dest_cache(dst, resume)
    stats = _Stats()
    pairs: list[tuple[str, str, int]] = []
    skipped_bytes = 0
    walk_errors: list[tuple[str, OSError]] = []

    def _walk_error(exc: OSError) -> None:
        walk_errors.append((exc.filename or src, exc))

    for dirpath, _, filenames in os.walk(extended_path(src), onerror=_walk_error):
        rel = _rel_dir(dirpath, src)
        for f in filenames:
            sp = os.path.join(dirpath, f)
            rf = f if rel == "." else os.path.join(rel, f)
            src_size: Optional[int] = None
            try:
                src_size = os.stat(extended_path(sp)).st_size
            except OSError:
                src_size = None
            size = src_size or 0
            if _resume_match(dest_sizes, rf, src_size):
                stats.skip(size)
                skipped_bytes += size
                continue
            pairs.append((sp, extended_path(os.path.join(dst, rf)), size))
    for path, exc in walk_errors:
        stats.fail(path, exc)

    total_files = stats.skipped + len(pairs)
    total_bytes = skipped_bytes + sum(size for _, _, size in pairs)
    t0 = time.time()
    if dry_run:
        for _, _, size in pairs:
            stats.copy_ok(size)
        return _finish(stats, t0, True, verbosity, stats.copied_bytes)

    failed_dirs: set[str] = set()
    dirs = {os.path.dirname(dp) for _, dp, _ in pairs}
    for d in dirs:
        try:
            os.makedirs(extended_path(d), exist_ok=True)
        except OSError as exc:
            failed_dirs.add(d)
            stats.fail(d, exc)
    last_at = time.time()

    def _copy_pair(pair: tuple[str, str, int]) -> None:
        nonlocal last_at
        s, d, size = pair
        if os.path.dirname(d) in failed_dirs:
            stats.copy_failed(s, OSError("destination directory unavailable"), size)
        else:
            try:
                shutil.copy2(extended_path(s), d)
                stats.copy_ok(size)
            except OSError as exc:
                stats.copy_failed(s, exc, size)
        last_at = _maybe_progress(
            stats.done,
            total_files,
            stats.processed_bytes,
            total_bytes,
            time.time() - t0,
            verbosity,
            last_at,
            speed_bytes=stats.copied_bytes,
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(_copy_pair, pairs))
    return _finish(stats, t0, False, verbosity)


def parallel_copy(
    source_dir: str,
    destination_dir: str,
    workers: int = 8,
    verbosity: int = 1,
    dry_run: bool = False,
    strategy: str = "balanced",
    adaptive: bool = False,
    hdd_max_workers: int = 1,
    unknown_media_max_workers: int = 2,
    hdd_file_count_threshold: int = 50_000,
    _dst_rotational: Optional[bool] = None,
) -> bool:
    """Copy source to destination. Returns False on validation failure."""
    del strategy, adaptive, hdd_max_workers, unknown_media_max_workers

    if not os.path.exists(source_dir):
        print(f"ERROR: Source directory does not exist: {source_dir}")
        return False
    if not os.path.isdir(source_dir):
        print(f"ERROR: Source is not a directory: {source_dir}")
        return False

    source_abs = os.path.abspath(source_dir)
    dest_abs = os.path.abspath(destination_dir)
    if is_under(dest_abs, source_abs):
        print(
            f"ERROR: Destination cannot be inside source:\n"
            f"  source: {source_dir}\n"
            f"  dest:   {destination_dir}"
        )
        return False
    if _is_drive_root(source_abs):
        print(
            f"WARNING: Source {source_dir} is a drive root. A plain file copy is "
            "not a restorable system backup; Windows system folders such as "
            "Windows\\WinSxS cannot be restored from it."
        )
    if not _source_has_files(source_dir):
        print(f"WARNING: No files found in {source_dir}")
        return False

    from os_toolkit.core.storage import rotational_for_path
    from os_toolkit.transfer.robocopy import (
        robocopy_enabled,
        robocopy_on_path,
        run_robocopy_copy,
        should_use_robocopy,
    )

    if _dst_rotational is None:
        dst_rot = rotational_for_path(dest_abs)
    else:
        dst_rot = _dst_rotational
    is_slow_dest = dst_rot is not False

    if is_slow_dest:
        if (
            robocopy_enabled()
            and not dry_run
            and should_use_robocopy(
                dst_rotational=dst_rot,
                file_count=_source_file_count(source_dir),
                threshold=hdd_file_count_threshold,
                dry_run=dry_run,
                workers=1,
            )
        ):
            if verbosity >= 1:
                print("Robocopy backend: OS_TOOLKIT_ROBOCOPY=1")
            if robocopy_on_path():
                start_time = time.time()
                try:
                    rc, _out, robocopy_files, robocopy_bytes = run_robocopy_copy(
                        source_abs, destination_dir
                    )
                except FileNotFoundError:
                    if verbosity >= 0:
                        print(
                            "Warning: OS_TOOLKIT_ROBOCOPY=1 set but robocopy not found; "
                            "using walk path"
                        )
                else:
                    duration = time.time() - start_time
                    if rc in (2, 3) and verbosity >= 1:
                        print(f"Warning: robocopy exit {rc} (some files skipped)")
                    if rc >= 8:
                        print(f"ERROR: robocopy failed with exit code {rc}")
                        return False
                    _print_transfer_summary(
                        duration, False, robocopy_files, 0, 0, 0, robocopy_bytes, 0
                    )
                    return True
            elif verbosity >= 0:
                print(
                    "Warning: OS_TOOLKIT_ROBOCOPY=1 set but robocopy not found; "
                    "using walk path"
                )
        return hdd_copy(source_dir, destination_dir, dry_run=dry_run, verbosity=verbosity)

    return ssd_copy(
        source_dir,
        destination_dir,
        workers=max(1, workers),
        dry_run=dry_run,
        verbosity=verbosity,
    )
