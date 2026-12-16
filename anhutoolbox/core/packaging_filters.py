"""Deterministic trimming rules for the PyInstaller release payload."""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence


AnalysisEntry = tuple[str, str, str]

# These files originate in capture/engine, but the main application also loads
# them dynamically. Keep their root copies while removing the capture-only ones.
_SHARED_CAPTURE_RUNTIME = frozenset({
    "libffi-8.dll",
    "msvcp140.dll",
})

_WEBENGINE_LOCALE_DIR = "pyside6/translations/qtwebengine_locales/"
_WEBENGINE_LOCALES = frozenset({"en-us.pak", "zh-cn.pak"})
_PYSIDE_TRANSLATIONS_DIR = "pyside6/translations/"


def _destination(entry: Sequence[str]) -> str:
    return str(entry[0]).replace("\\", "/")


def _basename(destination: str) -> str:
    return destination.rsplit("/", 1)[-1].casefold()


def _is_inside(path: str, root: str) -> bool:
    normalized_path = os.path.normcase(os.path.abspath(path))
    normalized_root = os.path.normcase(os.path.abspath(root))
    try:
        return os.path.commonpath([normalized_path, normalized_root]) == normalized_root
    except ValueError:
        return False


def _prune_capture_duplicates(
    binaries: Iterable[AnalysisEntry],
    capture_engine_dir: str,
) -> tuple[list[AnalysisEntry], int]:
    capture_files = {
        entry.name.casefold()
        for entry in os.scandir(capture_engine_dir)
        if entry.is_file()
    }
    kept: list[AnalysisEntry] = []
    removed = 0
    for entry in binaries:
        destination = _destination(entry)
        basename = destination.casefold()
        is_root_copy = "/" not in destination
        redundant = (
            is_root_copy
            and basename not in _SHARED_CAPTURE_RUNTIME
            and basename in capture_files
            and _is_inside(str(entry[1]), capture_engine_dir)
        )
        if redundant:
            removed += 1
        else:
            kept.append(entry)
    return kept, removed


def _prune_pyside_resources(
    datas: Iterable[AnalysisEntry],
) -> tuple[list[AnalysisEntry], dict[str, int]]:
    kept: list[AnalysisEntry] = []
    counts = {
        "webengine_debug": 0,
        "webengine_locales": 0,
        "qt_translations": 0,
    }
    for entry in datas:
        destination = _destination(entry)
        lowered = destination.casefold()
        basename = _basename(destination)

        if (
            lowered.startswith("pyside6/resources/")
            and (basename.endswith(".debug.pak") or basename.endswith(".debug.bin"))
        ):
            counts["webengine_debug"] += 1
            continue

        if lowered.startswith(_WEBENGINE_LOCALE_DIR):
            if basename not in _WEBENGINE_LOCALES:
                counts["webengine_locales"] += 1
                continue

        if (
            lowered.startswith(_PYSIDE_TRANSLATIONS_DIR)
            and basename.endswith(".qm")
            and not basename.endswith("_zh_cn.qm")
        ):
            counts["qt_translations"] += 1
            continue

        kept.append(entry)
    return kept, counts


def prune_release_payload(
    binaries: Sequence[AnalysisEntry],
    datas: Sequence[AnalysisEntry],
    capture_engine_dir: str,
) -> tuple[list[AnalysisEntry], list[AnalysisEntry], dict[str, int]]:
    """Return release TOCs with duplicated and debug-only payload removed."""
    kept_datas, counts = _prune_pyside_resources(datas)
    kept_binaries, capture_duplicates = _prune_capture_duplicates(
        binaries,
        capture_engine_dir,
    )
    counts["capture_duplicates"] = capture_duplicates
    counts["removed_total"] = sum(counts.values())
    return kept_binaries, kept_datas, counts
