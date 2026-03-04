"""File system walker for discovering and reading source files in a repository."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from axon.config.ignore import should_ignore
from axon.config.languages import get_language, is_supported

MAX_FILE_SIZE_BYTES = 2 * 1024 * 1024  # 2 MiB
MAX_WALK_DEPTH = 50


@dataclass
class FileEntry:
    """A source file discovered during walking."""

    path: str  # relative path from repo root (e.g., "src/auth/validate.py")
    content: str  # full file content
    language: str  # "python", "typescript", "javascript"

def discover_files(
    repo_path: Path,
    gitignore_patterns: list[str] | None = None,
    max_walk_depth: int = MAX_WALK_DEPTH,
) -> list[Path]:
    """Discover supported source file paths without reading their content.

    Walks *repo_path* recursively and returns paths that are not ignored and
    have a supported language extension.  Useful for incremental indexing where
    you want to check paths before reading.

    Parameters
    ----------
    repo_path:
        Root directory of the repository to walk.
    gitignore_patterns:
        Optional list of gitignore-style patterns (e.g. from
        :func:`axon.config.ignore.load_gitignore`).

    Returns
    -------
    list[Path]
        List of absolute :class:`Path` objects for each discovered file.
    """
    repo_path = repo_path.resolve()
    discovered: list[Path] = []

    for root, dirnames, filenames in os.walk(repo_path, topdown=True, followlinks=False):
        root_path = Path(root)
        relative_root = root_path.relative_to(repo_path)

        depth = len(relative_root.parts)
        if depth >= max_walk_depth:
            dirnames[:] = []

        dirnames[:] = [
            dirname
            for dirname in dirnames
            if not (root_path / dirname).is_symlink()
            and not should_ignore((root_path / dirname).relative_to(repo_path), gitignore_patterns)
        ]

        for filename in filenames:
            file_path = root_path / filename

            if file_path.is_symlink():
                continue

            if not file_path.is_file():
                continue

            relative = file_path.relative_to(repo_path)

            if should_ignore(relative, gitignore_patterns):
                continue

            if not is_supported(file_path):
                continue

            discovered.append(file_path)

    return discovered

def read_file(
    repo_path: Path,
    file_path: Path,
    max_file_size_bytes: int = MAX_FILE_SIZE_BYTES,
) -> FileEntry | None:
    """Read a single file and return a :class:`FileEntry`, or ``None`` on failure.

    Returns ``None`` when the file cannot be decoded as UTF-8 (binary files),
    when the file is empty, or when an OS-level error occurs.
    """
    try:
        relative = file_path.relative_to(repo_path)
    except ValueError:
        return None

    try:
        if file_path.is_symlink():
            return None

        if file_path.stat().st_size > max_file_size_bytes:
            return None

        content = file_path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, ValueError, OSError):
        return None

    if not content:
        return None

    language = get_language(file_path)
    if language is None:
        return None

    return FileEntry(
        path=str(relative),
        content=content,
        language=language,
    )

def walk_repo(
    repo_path: Path,
    gitignore_patterns: list[str] | None = None,
    max_workers: int = 8,
    max_file_size_bytes: int = MAX_FILE_SIZE_BYTES,
    max_walk_depth: int = MAX_WALK_DEPTH,
) -> list[FileEntry]:
    """Walk a repository and return all supported source files with their content.

    Discovers files using the same filtering logic as :func:`discover_files`,
    then reads their content in parallel using a :class:`ThreadPoolExecutor`.

    Parameters
    ----------
    repo_path:
        Root directory of the repository to walk.
    gitignore_patterns:
        Optional list of gitignore-style patterns (e.g. from
        :func:`axon.config.ignore.load_gitignore`).
    max_workers:
        Maximum number of threads for parallel file reading.  Defaults to 8.

    Returns
    -------
    list[FileEntry]
        Sorted (by path) list of :class:`FileEntry` objects for every
        discovered source file.
    """
    repo_path = repo_path.resolve()
    file_paths = discover_files(
        repo_path,
        gitignore_patterns,
        max_walk_depth=max_walk_depth,
    )

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        results = executor.map(
            lambda fp: read_file(
                repo_path,
                fp,
                max_file_size_bytes=max_file_size_bytes,
            ),
            file_paths,
        )

    entries = [entry for entry in results if entry is not None]
    entries.sort(key=lambda e: e.path)
    return entries
