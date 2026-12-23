# -*- coding: utf-8 -*-
"""AnhuToolbox 配置持久化 -- 保存/恢复用户设置"""
import os, json, copy

SETTINGS_FILE = None

# 前 3 项是与项目无关的全局偏好; 其余是旧版遗留项, 现在由「项目文件」保存,
# 只在本机还没有任何项目时作为默认项目的初始值。
DEFAULTS = {
    "last_project": "",
    "preset_visible": False,
    "preset_splitter": None,
    "update_skipped_version": "",
    "desktop_pet": {
        "enabled": False,
    },
    "window": {
        "close_behavior": "tray",
    },
    "remote": {
        "terminal_background": "",
    },
    "screenshot": {
        "save_dir": "",
        "filename_template": "截图_{date}_{time}",
        "app_name_prefix": False,
        "app_title_mode": "app",
        "auto_copy": True,
        "auto_copy_on_double_click": True,
        "auto_save": False,
        "save_on_copy": False,
        "open_capture_on_launch": False,
        "hide_toolbox_on_capture": False,
        "rotate_selection": True,
        "detect_mode": "controls",
        "exit_ask_mode": "never",
        "uniform_arrow": False,
        "image_format": "PNG",
        "image_quality": 92,
        "magnifier_zoom": 10,
        "picker_format": "hex",
        "picker_live": False,
        "default_color": "#E11D48",
        "default_width": 4,
        "text_bold": True,
        "text_italic": False,
        "text_shadow": True,
        "text_outline": False,
        "pin_topmost": True,
        "pin_shadow": True,
        "pin_text_enabled": True,
        "hotkey_capture": "F1",
        "hotkey_copy": "",
        "hotkey_quick_save": "Shift+F1",
        "hotkey_pin": "F3",
        "hotkey_toggle_pins": "Shift+F3",
        "hotkey_picker": "",
        "hotkey_record": "F2",
        "hotkey_ocr": "F4",
        "hotkey_ocr_copy": "Shift+F4",
        "hotkey_long": "Ctrl+Alt+L",
        "hotkey_save_window": "",
        "editor_copy": "Ctrl+C",
        "editor_save": "Ctrl+S",
        "editor_pin": "Ctrl+T",
        "editor_ocr": "Ctrl+O",
        "editor_ocr_copy": "Ctrl+Shift+C",
        "editor_long": "Ctrl+L",
        "editor_record": "F2",
        "editor_gif": "Ctrl+Shift+G",
        "editor_size": "Ctrl+R",
        "editor_undo": "Ctrl+Z",
        "editor_redo": "Ctrl+Y",
        "editor_all": "Ctrl+A",
        "editor_rect": "Ctrl+1",
        "editor_ellipse": "Ctrl+2",
        "editor_line": "Ctrl+3",
        "editor_arrow": "Ctrl+4",
        "editor_pen": "Ctrl+5",
        "editor_marker": "Ctrl+6",
        "editor_mosaic": "Ctrl+7",
        "editor_text": "Ctrl+8",
        "editor_number": "Ctrl+9",
        "editor_spotlight": "",
        "editor_lens": "",
        "editor_color": "C",
        "record_format": "MP4",
        "record_fps": 30,
        "record_quality": "high",
        "record_bitrate_kbps": 8000,
        "record_follow_save_dir": True,
        "record_dir": "",
        "record_audio": "microphone",
        "record_countdown": 3,
        "record_cursor": True,
        "record_click_ripple": True,
        "record_border": True,
        "ocr_enabled": True,
        "ocr_preserve_table": True,
        "block_apps": "",
        "yield_hotkey_fullscreen": False,
        "shortcut_record_f2_migrated": False,
    },
    "mode": "serial",
    "serial": {
        "port": "COM1", "baud": "115200", "data": "8",
        "stop": "1", "parity": "None", "flow": "None"
    },
    "tcpserver": {"port": 8888, "client_timeout": 30},
    "tcpclient": {"host": "127.0.0.1", "port": 8888, "local_port": ""},
    "send": {
        "hex_send": False, "crlf": True, "repeat": False,
        "interval": 1000, "checksum": "ModbusCRC16",
        "start_byte": 1, "end_byte_text": "末尾"
    },
    "log": {"hex_display": True, "timestamp": True, "timeout": 0}
}

_settings = None


def _coerce_bool(value, default):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on", "是"):
            return True
        if text in ("0", "false", "no", "off", "否", ""):
            return False
    return default


def _coerce_value(value, default):
    """按默认值类型清洗用户配置，防止损坏 JSON 导致启动崩溃。"""
    if isinstance(default, bool):
        return _coerce_bool(value, default)
    if isinstance(default, int) and not isinstance(default, bool):
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return default
    if isinstance(default, str):
        return default if value is None else str(value)
    if isinstance(default, dict):
        return copy.deepcopy(default)
    if default is None:
        if isinstance(value, (list, tuple)):
            return list(value)
        return None
    if isinstance(default, list):
        return list(value) if isinstance(value, (list, tuple)) else list(default)
    return value

def init(filepath):
    global SETTINGS_FILE, _settings
    SETTINGS_FILE = filepath
    _settings = copy.deepcopy(DEFAULTS)
    had_file = os.path.exists(filepath)
    if had_file:
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                saved = json.load(f)
            _deep_update(_settings, saved)
        except Exception as e:
            # 配置损坏时回退默认值，但记录原因便于排查
            print("[AnhuToolbox] 读取配置失败，已使用默认值:", e)
    if had_file:
        _migrate_record_shortcut_default()


def _migrate_record_shortcut_default():
    """将旧版默认的区域录屏 Ctrl+Shift+R 一次性迁移为 F2。

    仅在用户尚未迁移过且保存值仍是旧默认值时替换；迁移后用户可自由
    重新绑定 Ctrl+Shift+R。
    """

    screenshot = _settings.get("screenshot")
    if not isinstance(screenshot, dict):
        return
    if screenshot.get("shortcut_record_f2_migrated"):
        return
    for key in ("hotkey_record", "editor_record"):
        if str(screenshot.get(key) or "").strip().upper() == "CTRL+SHIFT+R":
            screenshot[key] = "F2"
    screenshot["shortcut_record_f2_migrated"] = True

def _deep_update(d, u):
    if not isinstance(u, dict):
        return
    for k, v in u.items():
        if k not in d:
            continue
        if isinstance(v, dict) and isinstance(d[k], dict):
            _deep_update(d[k], v)
        else:
            d[k] = _coerce_value(v, d[k])

def _prune(d, ref):
    """按默认值结构裁剪 -- 写盘时顺手清掉历史遗留的无用字段"""
    out = {}
    for k, v in (d or {}).items():
        if k not in ref:
            continue
        r = ref[k]
        out[k] = _prune(v, r) if isinstance(v, dict) and isinstance(r, dict) else v
    return out

def save():
    if not (SETTINGS_FILE and _settings):
        return True
    tmp = SETTINGS_FILE + ".tmp"
    try:
        os.makedirs(os.path.dirname(SETTINGS_FILE) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_prune(_settings, DEFAULTS), f, ensure_ascii=False, indent=2)
        os.replace(tmp, SETTINGS_FILE)
        return True
    except Exception as e:
        # 返回失败让调用方可以提示用户，而不是假装设置已经落盘
        print("[AnhuToolbox] 保存配置失败:", e)
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False

def get(path, default=None):
    keys = path.split(".")
    val = _settings or {}
    for k in keys:
        if isinstance(val, dict):
            val = val.get(k, default)
        else:
            return default
    return val

def set(path, value):
    keys = path.split(".")
    d = _settings or {}
    for k in keys[:-1]:
        child = d.get(k)
        if not isinstance(child, dict):
            child = {}
            d[k] = child
        d = child
    d[keys[-1]] = value
