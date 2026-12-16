"""Declarative global and in-editor shortcut definitions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable

from .hotkeys import HotkeyBinding, HotkeyParseError, parse_hotkey


@dataclass(frozen=True)
class ShortcutSpec:
    action: str
    label: str
    setting: str
    default: str


GLOBAL_SHORTCUTS: tuple[ShortcutSpec, ...] = (
    ShortcutSpec("capture", "截图", "hotkey_capture", "F1"),
    ShortcutSpec("copy", "选区后复制", "hotkey_copy", ""),
    ShortcutSpec("quick_save", "选区后快速保存", "hotkey_quick_save", "Shift+F1"),
    ShortcutSpec("pin", "剪贴板贴图", "hotkey_pin", "F3"),
    ShortcutSpec("toggle_pins", "显示/隐藏贴图", "hotkey_toggle_pins", "Shift+F3"),
    ShortcutSpec("picker", "屏幕取色", "hotkey_picker", ""),
    ShortcutSpec("record", "区域录屏", "hotkey_record", "Ctrl+Shift+R"),
    ShortcutSpec("ocr", "截图并识别文字", "hotkey_ocr", "F4"),
    ShortcutSpec("ocr_copy", "截图并复制识别结果", "hotkey_ocr_copy", "Shift+F4"),
    ShortcutSpec("long", "滚动长截图", "hotkey_long", "Ctrl+Alt+L"),
    ShortcutSpec("save_window", "保存光标下的窗口", "hotkey_save_window", ""),
)


EDITOR_SHORTCUTS: tuple[ShortcutSpec, ...] = (
    ShortcutSpec("copy", "复制选区", "editor_copy", "Ctrl+C"),
    ShortcutSpec("save", "保存选区", "editor_save", "Ctrl+S"),
    ShortcutSpec("pin", "贴到桌面", "editor_pin", "Ctrl+T"),
    ShortcutSpec("ocr", "识别文字", "editor_ocr", "Ctrl+O"),
    ShortcutSpec("ocr_copy", "复制 OCR 结果", "editor_ocr_copy", "Ctrl+Shift+C"),
    ShortcutSpec("long", "滚动长截图", "editor_long", "Ctrl+L"),
    ShortcutSpec("record", "区域录屏", "editor_record", "Ctrl+Shift+R"),
    ShortcutSpec("gif", "录制 GIF", "editor_gif", "Ctrl+Shift+G"),
    ShortcutSpec("size", "显示选区尺寸", "editor_size", "Ctrl+R"),
    ShortcutSpec("undo", "撤销", "editor_undo", "Ctrl+Z"),
    ShortcutSpec("redo", "重做", "editor_redo", "Ctrl+Y"),
    ShortcutSpec("all", "框选整个画面", "editor_all", "Ctrl+A"),
    ShortcutSpec("rect", "矩形工具", "editor_rect", "Ctrl+1"),
    ShortcutSpec("ellipse", "椭圆工具", "editor_ellipse", "Ctrl+2"),
    ShortcutSpec("line", "直线工具", "editor_line", "Ctrl+3"),
    ShortcutSpec("arrow", "箭头工具", "editor_arrow", "Ctrl+4"),
    ShortcutSpec("pen", "画笔工具", "editor_pen", "Ctrl+5"),
    ShortcutSpec("marker", "高亮笔工具", "editor_marker", "Ctrl+6"),
    ShortcutSpec("mosaic", "马赛克工具", "editor_mosaic", "Ctrl+7"),
    ShortcutSpec("text", "文字工具", "editor_text", "Ctrl+8"),
    ShortcutSpec("number", "序号工具", "editor_number", "Ctrl+9"),
    ShortcutSpec("spotlight", "聚光灯工具", "editor_spotlight", ""),
    ShortcutSpec("lens", "放大镜工具", "editor_lens", ""),
    ShortcutSpec("color", "取色工具", "editor_color", "C"),
)


def shortcut_settings_defaults() -> dict[str, str]:
    """Return the flat settings defaults used by both shortcut namespaces."""

    return {
        spec.setting: spec.default
        for spec in (*GLOBAL_SHORTCUTS, *EDITOR_SHORTCUTS)
    }


def normalize_shortcut(
    sequence: str,
    *,
    editor: bool = False,
) -> tuple[int, int]:
    """Validate and canonicalize a shortcut using the existing Win32 parser."""

    return parse_hotkey(str(sequence or "").strip(), allow_unmodified=editor)


def shortcut_conflicts(
    bindings: Iterable[tuple[str, str]],
    *,
    editor: bool = False,
) -> dict[str, str]:
    """Return duplicate-shortcut errors keyed by action.

    Empty bindings are allowed and never participate in conflict checks.
    """

    first_by_key: dict[tuple[int, int], str] = {}
    errors: dict[str, str] = {}
    for action, sequence in bindings:
        text = str(sequence or "").strip()
        if not text:
            continue
        try:
            key = normalize_shortcut(text, editor=editor)
        except HotkeyParseError as exc:
            errors[action] = str(exc)
            continue
        previous = first_by_key.get(key)
        if previous is not None:
            errors[action] = f"与“{previous}”使用了相同快捷键"
            errors.setdefault(previous, f"与“{action}”使用了相同快捷键")
        else:
            first_by_key[key] = action
    return errors


def configured_shortcut_bindings(
    getter: Callable[[str, object], object],
    specs: Iterable[ShortcutSpec],
) -> list[HotkeyBinding]:
    """Build global hotkey registrations from persisted settings."""

    return [
        HotkeyBinding(
            spec.action,
            str(getter(spec.setting, spec.default) or "").strip(),
        )
        for spec in specs
    ]
