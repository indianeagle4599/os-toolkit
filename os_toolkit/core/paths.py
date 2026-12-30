"""
paths — normalization, Windows extended paths, relative paths.
"""

import os
from typing import Union

PathLike = Union[str, os.PathLike]

_EXT = "\\\\?\\"
_EXT_UNC = "\\\\?\\UNC\\"


def extended_path(path: PathLike) -> str:
    """Prefix path for Windows extended-length path support (>260 chars).

    Drive paths get the four-character extended prefix; UNC paths get the
    extended UNC prefix so the result is a valid extended path.
    Paths that already carry the prefix are returned unchanged.
    """
    path = os.fspath(path)
    if os.name != "nt":
        return path
    if path.startswith(_EXT):
        return path
    absolute = os.path.abspath(path)
    if absolute.startswith(_EXT):
        return absolute
    if absolute.startswith("\\\\"):
        return _EXT_UNC + absolute[2:]
    return _EXT + absolute


def strip_extended_path(path: PathLike) -> str:
    """Remove a Windows extended-length prefix, if present."""
    path = os.fspath(path)
    if path.startswith(_EXT_UNC):
        return "\\\\" + path[len(_EXT_UNC) :]
    if path.startswith(_EXT):
        return path[len(_EXT) :]
    return path


def rel_path(root: PathLike, path: PathLike) -> str:
    """Relative path from root; empty string when path is root."""
    rel = os.path.relpath(os.fspath(path), os.fspath(root))
    return "" if rel == "." else rel


def path_parts(rel: str) -> tuple:
    """Split a relative path into lowercase tuple segments."""
    if not rel:
        return ()
    return tuple(part for part in str(rel).replace("\\", "/").split("/") if part)


def is_under(child: PathLike, parent: PathLike) -> bool:
    """True when child is parent or a path inside parent."""
    child_abs = os.path.normcase(os.path.abspath(os.fspath(child)))
    parent_abs = os.path.normcase(os.path.abspath(os.fspath(parent)))
    if child_abs == parent_abs:
        return True
    # A drive or share root already ends with a separator ("c:\\").
    prefix = parent_abs if parent_abs.endswith(os.sep) else parent_abs + os.sep
    return child_abs.startswith(prefix)
