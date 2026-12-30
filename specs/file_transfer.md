# File Transfer Pro

## What it does

Recursively copies all files from a source directory to a destination directory. `parallel_copy` validates paths, probes destination media type with `rotational_for_path`, then routes to one of two copy paths:

- **HDD or unknown destination** (`hdd_copy`): single-threaded `os.walk` plus `shutil.copy2`. Before walking, it builds a destination size index (one recursive scan when resume is enabled) so matching files are skipped without rereading content.
- **SSD destination** (`ssd_copy`): collects copy pairs with the same resume logic, then runs `shutil.copy2` in a `ThreadPoolExecutor` (default worker count `cpu_count // 2`, at least 1).

On Windows, when the destination is rotational and `OS_TOOLKIT_ROBOCOPY=1`, an optional robocopy backend may run for large trees (see Guarantees) before falling back to `hdd_copy`.

At verbosity 1 or 2, both paths print periodic progress (`files_done/total_files`) as a percentage of the total source. SSD mode gets the totals from its initial scan. HDD mode runs an extra source scan before copying when progress is shown; `verbosity=0` skips that extra scan. Progress includes copied, skipped, and failed files, but speed and ETA use only bytes actually copied. The final summary shows duration and copied, skipped, and failed counts and bytes. Verbosity 2 adds the extra `done ...` line. The job continues after file or directory failures and returns `False` if anything failed.

There is no prescan size-bucket summary, no file-ordering strategy, no adaptive worker tuning, and no multiprocessing pool on the production path.

## Inputs

Required: source directory path, destination directory path.

Optional: worker count (SSD path only; default `cpu_count // 2`); verbosity level 0 (quiet), 1 (normal), or 2 (verbose); dry-run flag.

Optional defaults file `file_transfer_config.py` may set SOURCE, DEST, WORKERS, VERBOSITY, DRY_RUN, and HDD_FILE_COUNT_THRESHOLD (robocopy large-tree threshold). Command-line arguments override config values.

## Outputs

Optional startup banner from the CLI. Progress lines at verbosity 1 or 2 while work runs. Final summary at every verbosity: duration and counts for copied, skipped, and failed (HDD/SSD paths), or robocopy summary when that backend completes. For HDD and SSD copies, the summary includes bytes; for actual transfers it also shows the average copy speed. A dry run on either path prints would-copy counts and bytes and skipped counts, without changing anything on disk.

The final summary lists the first 20 failures with their paths and errors, and reports how many more failures occurred. The failed count includes failed file copies, unreadable source directories, and destination directories that could not be created. Files that cannot be copied because their destination directory failed are also counted as failed.

The copy function returns `False` when validation fails, robocopy fails with exit code ≥ 8, or any file or directory operation failed; `True` when every file was copied or skipped as already up to date. The CLI exits with code 1 when the copy function returns `False`. This also applies to source directory read errors found during a dry run.

## Guarantees

Dry-run changes nothing on disk on either the HDD or SSD path: it creates no directories and copies no files. Re-running against an existing destination skips files where the destination already exists with the same byte size as the source (no content hash). Outside a dry run, parent directories are created before each copy. The tool does not delete or truncate source files.

**Windows long paths**

On Windows, both HDD and SSD paths use extended-length paths for source traversal, destination directory creation, file copies, and the resume index. This supports paths longer than the legacy 260-character limit without requiring the Windows long-path setting. UNC shares use the extended UNC form. Listed failure paths are shown without the extended prefix. Linux and macOS paths are unchanged.

**Drive-root sources**

If the source is a filesystem or drive root, `parallel_copy` prints a warning and continues: a plain file copy is not a restorable system backup. A destination inside the source is rejected, including a destination on the same drive when the source is that drive's root.

**Media routing**

Destination is treated as slow (HDD or unknown rotational) when `rotational_for_path` is not `False`; otherwise the SSD threaded path is used. Slow destinations do not use `ThreadPoolExecutor`; worker count applies only on the SSD path.

**Source stat calls**

Per-file `os.stat` on the source runs for every file and verbosity level, so the final summary can report bytes. A file whose source size cannot be read is not treated as already copied during resume. At `verbosity=0`, no progress lines are printed and the HDD pre-scan is skipped, but the final summary is still printed. The extra `done ...` line is printed only at `verbosity=2`.

**Robocopy backend (Windows, opt-in)**

Set `OS_TOOLKIT_ROBOCOPY=1` to attempt robocopy for HDD destinations when the source file count exceeds `HDD_FILE_COUNT_THRESHOLD` (default 50 000) and the run is not a dry-run. Requires robocopy on PATH. Exit codes 0–1 = success; 2–3 = partial (warned); ≥ 8 = error. Falls back to `hdd_copy` if robocopy is not found or not selected. Not enabled by default; no behaviour change without the env var.

## Known limits

Resume uses size equality only, not content hash or modification time. A failed file or directory is reported but does not abort the whole job. The optional robocopy backend keeps its own exit codes and summary. There is no sync, merge, or delete mode. Output does not go under `runs/`. `worker.py` and `strategies.py` are not used by the production copy path (test infrastructure only).

## Adversarial surfaces

Missing source or destination; destination inside source; empty source tree; permission denied during copy; disk full; very many small files; very large files; user interrupt; partial destination from a prior run; cross-device copies; Windows paths longer than legacy limits.
