"""Long paths, error handling, dry run, and progress honesty for file transfer."""

import os
import shutil

import pytest

from os_toolkit.analysis.usage import index_file_sizes
from os_toolkit.core.paths import extended_path, is_under, strip_extended_path
from os_toolkit.transfer import copy as copy_mod
from os_toolkit.transfer.copy import hdd_copy, parallel_copy, ssd_copy

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows only")


def _long_tree(root):
    """Create root/<deep dirs>/leaf.txt with a path well over 300 characters."""
    deep = str(root)
    for i in range(6):
        deep = os.path.join(deep, f"segment{i}_" + "x" * 45)
    os.makedirs(extended_path(deep), exist_ok=True)
    leaf = os.path.join(deep, "leaf.txt")
    with open(extended_path(leaf), "wb") as fh:
        fh.write(b"long path content")
    short = os.path.join(str(root), "short.txt")
    with open(short, "wb") as fh:
        fh.write(b"short")
    assert len(leaf) > 300
    return os.path.relpath(leaf, str(root))


def _read(path):
    with open(extended_path(path), "rb") as fh:
        return fh.read()


def _exists(path):
    return os.path.exists(extended_path(path))


def _rmtree(path):
    shutil.rmtree(extended_path(str(path)), ignore_errors=True)


@pytest.fixture
def trees(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    rel = _long_tree(src)
    yield src, dst, rel
    _rmtree(src)
    _rmtree(dst)


# --- paths helpers -------------------------------------------------------


@windows_only
def test_extended_path_unc():
    assert extended_path("\\\\server\\share\\dir\\f.txt") == "\\\\?\\UNC\\server\\share\\dir\\f.txt"
    assert extended_path("\\\\?\\UNC\\server\\share") == "\\\\?\\UNC\\server\\share"
    assert extended_path("\\\\?\\C:\\already") == "\\\\?\\C:\\already"


@windows_only
def test_strip_extended_path():
    assert strip_extended_path("\\\\?\\C:\\a\\b") == "C:\\a\\b"
    assert strip_extended_path("\\\\?\\UNC\\server\\share\\x") == "\\\\server\\share\\x"
    assert strip_extended_path("C:\\plain") == "C:\\plain"


@windows_only
def test_is_under_drive_root():
    assert is_under("C:\\Users\\hites", "C:\\")
    assert not is_under("D:\\backup", "C:\\")
    assert is_under("C:\\", "C:\\")


def test_is_under_sibling_prefix_still_rejected(tmp_path):
    root = tmp_path / "root"
    other = tmp_path / "root2"
    root.mkdir()
    other.mkdir()
    assert not is_under(str(other), str(root))


# --- long paths end to end ----------------------------------------------


@pytest.mark.parametrize("copier", [hdd_copy, ssd_copy])
def test_long_path_copy_and_resume(trees, copier, capsys):
    src, dst, rel = trees
    assert copier(str(src), str(dst), verbosity=1) is True
    assert _read(os.path.join(str(dst), rel)) == b"long path content"
    assert _read(os.path.join(str(dst), "short.txt")) == b"short"
    capsys.readouterr()

    assert copier(str(src), str(dst), verbosity=1) is True
    out = capsys.readouterr().out
    assert "Skipped     :      2 files" in out
    assert "Copied      :      0 files" in out


def test_resume_index_includes_long_paths(trees):
    src, dst, rel = trees
    hdd_copy(str(src), str(dst), verbosity=0)
    sizes = index_file_sizes(str(dst))
    assert sizes.get(rel) == len(b"long path content")
    assert sizes.get("short.txt") == len(b"short")


@windows_only
@pytest.mark.parametrize("copier", [hdd_copy, ssd_copy])
def test_destination_dirs_created_with_extended_prefix(tmp_path, monkeypatch, copier):
    src = tmp_path / "src"
    (src / "d").mkdir(parents=True)
    (src / "d" / "f.txt").write_bytes(b"x")
    seen = []
    real = os.makedirs

    def spy(path, *a, **k):
        seen.append(str(path))
        return real(path, *a, **k)

    monkeypatch.setattr(os, "makedirs", spy)
    copier(str(src), str(tmp_path / "dst"), verbosity=0)
    assert seen
    assert all(p.startswith("\\\\?\\") for p in seen)


# --- errors do not crash the run ----------------------------------------


@pytest.mark.parametrize("copier", [hdd_copy, ssd_copy])
def test_directory_failure_is_logged_and_run_continues(tmp_path, copier, capsys):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    (src / "blocked").mkdir(parents=True)
    (src / "ok").mkdir()
    (src / "blocked" / "b.txt").write_bytes(b"b")
    (src / "ok" / "o.txt").write_bytes(b"o")
    dst.mkdir()
    (dst / "blocked").write_bytes(b"a file, not a directory")

    assert copier(str(src), str(dst), verbosity=1) is False
    out = capsys.readouterr().out
    assert (dst / "ok" / "o.txt").read_bytes() == b"o"
    assert "Failed      :      2" in out
    assert "Failures (2):" in out
    assert "blocked" in out


def test_unreadable_source_file_is_counted_failed(tmp_path, monkeypatch, capsys):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    (src / "good.txt").write_bytes(b"good")
    (src / "bad.txt").write_bytes(b"bad")
    real = shutil.copy2

    def flaky(s, d, *a, **k):
        if str(s).endswith("bad.txt"):
            raise PermissionError("locked")
        return real(s, d, *a, **k)

    monkeypatch.setattr(shutil, "copy2", flaky)
    assert hdd_copy(str(src), str(dst), verbosity=1) is False
    out = capsys.readouterr().out
    assert (dst / "good.txt").exists()
    assert "Copied      :      1 files" in out
    assert "Failed      :      1 files" in out
    assert "locked" in out


# --- dry run -------------------------------------------------------------


@pytest.mark.parametrize("copier", [hdd_copy, ssd_copy])
def test_dry_run_creates_nothing(tmp_path, copier):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    (src / "a" / "b").mkdir(parents=True)
    (src / "a" / "b" / "f.txt").write_bytes(b"x")
    assert copier(str(src), str(dst), dry_run=True, verbosity=0) is True
    assert not dst.exists()


# --- progress and speed --------------------------------------------------


def test_hdd_progress_uses_full_source_total(tmp_path, monkeypatch):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    for i in range(5):
        (src / f"f{i}.bin").write_bytes(b"x" * 100)
    calls = []
    real = copy_mod.format_progress_bar

    def spy(bytes_done, bytes_total, *a, **k):
        calls.append((bytes_done, bytes_total, k.get("speed_bytes")))
        return real(bytes_done, bytes_total, *a, **k)

    monkeypatch.setattr(copy_mod, "format_progress_bar", spy)
    monkeypatch.setattr(copy_mod, "_maybe_progress", _force_progress(copy_mod))
    hdd_copy(str(src), str(dst), verbosity=1)
    assert calls
    assert all(total == 500 for _, total, _ in calls)
    assert calls[0][0] < 500


def test_speed_excludes_skipped_bytes(tmp_path, monkeypatch, capsys):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    (src / "f.bin").write_bytes(b"x" * 1000)
    hdd_copy(str(src), str(dst), verbosity=0)
    speeds = []
    real = copy_mod.format_progress_bar

    def spy(*a, **k):
        speeds.append(k.get("speed_bytes"))
        return real(*a, **k)

    monkeypatch.setattr(copy_mod, "format_progress_bar", spy)
    monkeypatch.setattr(copy_mod, "_maybe_progress", _force_progress(copy_mod))
    hdd_copy(str(src), str(dst), verbosity=1)
    assert speeds and all(s == 0 for s in speeds)


def _force_progress(mod):
    real = mod._maybe_progress

    def forced(files_done, total_files, bytes_done, bytes_total, elapsed, verbosity, last_at, speed_bytes=None):
        return real(files_done, total_files, bytes_done, bytes_total, elapsed, verbosity, 0.0, speed_bytes)

    return forced


# --- drive root warning --------------------------------------------------


def test_drive_root_source_warns(tmp_path, monkeypatch, capsys):
    src = tmp_path / "src"
    src.mkdir()
    (src / "f.txt").write_bytes(b"x")
    monkeypatch.setattr(copy_mod, "_is_drive_root", lambda p: True)
    parallel_copy(str(src), str(tmp_path / "dst"), workers=1, verbosity=0, _dst_rotational=True)
    assert "drive root" in capsys.readouterr().out


@windows_only
def test_is_drive_root_detection():
    assert copy_mod._is_drive_root("C:\\")
    assert not copy_mod._is_drive_root("C:\\Users")
