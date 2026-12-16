# -*- coding: utf-8 -*-
"""AI 模型配置档案的规范化、激活和迁移。"""

import copy
import uuid


PROFILE_FIELDS = (
    "name", "provider", "base", "api_key", "model", "models",
    "max_tokens", "temperature", "context_window_k",
    "input_text", "input_image", "reasoning_enabled", "reasoning_map",
)

# 旧版顶层字段 -> 档案字段。这些字段在运行时由激活档案镜像到顶层，
# 保存前再把顶层值同步回激活档案，避免桌宠设置页与安小护设置页互相覆盖。
_MIRRORED_FIELDS = (
    ("ai_provider", "provider"),
    ("ai_base", "base"),
    ("ai_key", "api_key"),
    ("ai_model", "model"),
    ("ai_models", "models"),
    ("ai_max_tokens", "max_tokens"),
    ("ai_temperature", "temperature"),
    ("ai_context_window_k", "context_window_k"),
    ("ai_input_text", "input_text"),
    ("ai_input_image", "input_image"),
    ("ai_reasoning_enabled", "reasoning_enabled"),
    ("ai_reasoning_map", "reasoning_map"),
)

_REASONING_LEVELS = ("low", "medium", "high", "max")


def _clean_models(values, current_model=""):
    models = []
    for value in values or []:
        model = str(value or "").strip()
        if model and model not in models:
            models.append(model)
    current_model = str(current_model or "").strip()
    if current_model and current_model not in models:
        models.append(current_model)
    return models


def _clean_int(value, default, minimum, maximum):
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        number = default
    return max(minimum, min(maximum, number))


def _clean_float(value, default, minimum, maximum):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        number = default
    return max(minimum, min(maximum, number))


def _clean_bool(value, default=True):
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("false", "0", "off", "no", ""):
            return False
        if text in ("true", "1", "on", "yes"):
            return True
        return default
    if value is None:
        return default
    return bool(value)


def _clean_reasoning_map(value):
    source = value if isinstance(value, dict) else {}
    return {
        level: str(source.get(level, level) or level).strip() or level
        for level in _REASONING_LEVELS
    }


def new_profile(
        name="默认配置", provider="deepseek", base="", api_key="",
        model="", models=None, max_tokens=4096, temperature=0.5,
        context_window_k=128, input_text=True, input_image=True,
        reasoning_enabled=True, reasoning_map=None):
    return {
        "id": uuid.uuid4().hex,
        "name": str(name or "默认配置").strip() or "默认配置",
        "provider": str(provider or "custom").strip() or "custom",
        "base": str(base or "").strip(),
        "api_key": str(api_key or ""),
        "model": str(model or "").strip(),
        "models": _clean_models(models, model),
        "max_tokens": _clean_int(max_tokens, 4096, 256, 32768),
        "temperature": _clean_float(temperature, 0.5, 0.0, 2.0),
        "context_window_k": _clean_int(
            context_window_k, 128, 1, 1024),
        "input_text": _clean_bool(input_text, True),
        "input_image": _clean_bool(input_image, True),
        "reasoning_enabled": _clean_bool(reasoning_enabled, True),
        "reasoning_map": _clean_reasoning_map(reasoning_map),
    }


def legacy_profile(cfg):
    provider = str(cfg.get("ai_provider") or "deepseek").strip()
    return new_profile(
        name="默认配置",
        provider=provider,
        base=str(cfg.get("ai_base") or ""),
        api_key=str(cfg.get("ai_key") or ""),
        model=str(cfg.get("ai_model") or ""),
        models=cfg.get("ai_models") or [],
        max_tokens=cfg.get("ai_max_tokens", 4096),
        temperature=cfg.get("ai_temperature", 0.5),
        context_window_k=cfg.get("ai_context_window_k", 128),
        input_text=cfg.get("ai_input_text", True),
        input_image=cfg.get("ai_input_image", True),
        reasoning_enabled=cfg.get("ai_reasoning_enabled", True),
        reasoning_map=cfg.get("ai_reasoning_map"),
    )


def normalize_profiles(cfg):
    """确保 cfg 至少有一个有效档案，并把激活档案镜像到旧字段。"""
    cfg = cfg if isinstance(cfg, dict) else {}
    raw_profiles = cfg.get("ai_profiles")
    active_hint = str(cfg.get("ai_active_profile") or "").strip()
    profiles = []
    seen_ids = set()
    seen_names = set()
    if isinstance(raw_profiles, list):
        for index, item in enumerate(raw_profiles, start=1):
            if not isinstance(item, dict):
                continue
            profile_id = str(item.get("id") or "").strip()
            if not profile_id or profile_id in seen_ids:
                profile_id = uuid.uuid4().hex
            use_top_level = (
                (active_hint and profile_id == active_hint)
                or (not active_hint and index == 1)
            )
            fallback = cfg if use_top_level else {}
            name = str(
                item.get("name") or "配置 {}".format(index)).strip()
            if not name:
                name = "配置 {}".format(index)
            base_name = name
            suffix = 2
            while name in seen_names:
                name = "{} ({})".format(base_name, suffix)
                suffix += 1
            profile = new_profile(
                name=name,
                provider=item.get("provider") or "custom",
                base=item.get("base") or "",
                api_key=item.get("api_key") or "",
                model=item.get("model") or "",
                models=item.get("models") or [],
                max_tokens=item.get(
                    "max_tokens",
                    fallback.get("ai_max_tokens", 4096)),
                temperature=item.get(
                    "temperature",
                    fallback.get("ai_temperature", 0.5)),
                context_window_k=item.get(
                    "context_window_k",
                    fallback.get("ai_context_window_k", 128)),
                input_text=item.get(
                    "input_text",
                    fallback.get("ai_input_text", True)),
                input_image=item.get(
                    "input_image",
                    fallback.get("ai_input_image", True)),
                reasoning_enabled=item.get(
                    "reasoning_enabled",
                    fallback.get("ai_reasoning_enabled", True)),
                reasoning_map=item.get(
                    "reasoning_map",
                    fallback.get("ai_reasoning_map")),
            )
            profile["id"] = profile_id
            profiles.append(profile)
            seen_ids.add(profile_id)
            seen_names.add(name)
    if not profiles:
        profiles = [legacy_profile(cfg)]
    active_id = active_hint
    if active_id not in {profile["id"] for profile in profiles}:
        active_id = profiles[0]["id"]
    cfg["ai_profiles"] = profiles
    cfg["ai_active_profile"] = active_id
    activate_profile(cfg, active_id)
    return cfg


def active_profile(cfg):
    profiles = cfg.get("ai_profiles")
    if not isinstance(profiles, list) or not profiles:
        profiles = [legacy_profile(cfg)]
    active_id = str(cfg.get("ai_active_profile") or "")
    for profile in profiles:
        if profile.get("id") == active_id:
            return profile
    return profiles[0]


def activate_profile(cfg, profile_id):
    profiles = cfg.setdefault("ai_profiles", [])
    profile = next(
        (item for item in profiles if item.get("id") == profile_id),
        None,
    )
    if profile is None:
        return False
    cfg["ai_active_profile"] = profile["id"]
    cfg["ai_provider"] = profile.get("provider") or "custom"
    cfg["ai_base"] = profile.get("base") or ""
    cfg["ai_key"] = profile.get("api_key") or ""
    cfg["ai_model"] = profile.get("model") or ""
    cfg["ai_models"] = copy.deepcopy(profile.get("models") or [])
    cfg["ai_max_tokens"] = profile.get("max_tokens", 4096)
    cfg["ai_temperature"] = profile.get("temperature", 0.5)
    cfg["ai_context_window_k"] = profile.get(
        "context_window_k", 128)
    cfg["ai_input_text"] = bool(profile.get("input_text", True))
    cfg["ai_input_image"] = bool(profile.get("input_image", True))
    cfg["ai_reasoning_enabled"] = bool(
        profile.get("reasoning_enabled", True))
    cfg["ai_reasoning_map"] = copy.deepcopy(
        _clean_reasoning_map(profile.get("reasoning_map")))
    return True


def update_active_profile(cfg, values):
    """把设置页表单值写入当前档案，并同步旧字段。"""
    profile = active_profile(cfg)
    profile["name"] = str(
        values.get("profile_name") or profile.get("name")
        or "默认配置").strip() or "默认配置"
    profile["provider"] = str(
        values.get("ai_provider") or "custom").strip() or "custom"
    profile["base"] = str(values.get("ai_base") or "").strip()
    profile["api_key"] = str(values.get("ai_key") or "")
    profile["model"] = str(values.get("ai_model") or "").strip()
    profile["models"] = _clean_models(
        values.get("ai_models") or [], profile["model"])
    if "ai_max_tokens" in values:
        profile["max_tokens"] = _clean_int(
            values.get("ai_max_tokens"), 4096, 256, 32768)
    if "ai_temperature" in values:
        profile["temperature"] = _clean_float(
            values.get("ai_temperature"), 0.5, 0.0, 2.0)
    if "ai_context_window_k" in values:
        profile["context_window_k"] = _clean_int(
            values.get("ai_context_window_k"), 128, 1, 1024)
    if "ai_input_text" in values:
        profile["input_text"] = _clean_bool(
            values.get("ai_input_text"), True)
    if "ai_input_image" in values:
        profile["input_image"] = _clean_bool(
            values.get("ai_input_image"), True)
    if "ai_reasoning_enabled" in values:
        profile["reasoning_enabled"] = _clean_bool(
            values.get("ai_reasoning_enabled"), True)
    if "ai_reasoning_map" in values:
        profile["reasoning_map"] = _clean_reasoning_map(
            values.get("ai_reasoning_map"))
    activate_profile(cfg, profile["id"])
    return profile


def sync_active_profile_from_settings(cfg):
    """把顶层运行配置同步回激活档案。

    顶层字段仍然是桌宠和聊天客户端实际读取的值；档案只负责持久化多套
    配置。任何直接修改顶层 AI 字段的入口（例如桌宠设置页）在保存或刷新
    选择器前都应调用本函数，否则下次 load_config 时会被旧档案覆盖。
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    profiles = cfg.get("ai_profiles")
    if not isinstance(profiles, list) or not profiles:
        normalize_profiles(cfg)
        return active_profile(cfg)
    profile = active_profile(cfg)
    for settings_key, profile_key in _MIRRORED_FIELDS:
        if settings_key not in cfg:
            continue
        if settings_key == "ai_models":
            profile[profile_key] = _clean_models(
                cfg.get("ai_models") or [],
                cfg.get("ai_model") or "",
            )
        elif settings_key == "ai_key":
            profile[profile_key] = str(cfg.get("ai_key") or "")
        elif settings_key == "ai_max_tokens":
            profile[profile_key] = _clean_int(
                cfg.get(settings_key), 4096, 256, 32768)
        elif settings_key == "ai_temperature":
            profile[profile_key] = _clean_float(
                cfg.get(settings_key), 0.5, 0.0, 2.0)
        elif settings_key == "ai_context_window_k":
            profile[profile_key] = _clean_int(
                cfg.get(settings_key), 128, 1, 1024)
        elif settings_key in (
                "ai_input_text", "ai_input_image",
                "ai_reasoning_enabled"):
            profile[profile_key] = _clean_bool(
                cfg.get(settings_key), True)
        elif settings_key == "ai_reasoning_map":
            profile[profile_key] = _clean_reasoning_map(
                cfg.get(settings_key))
        else:
            profile[profile_key] = str(
                cfg.get(settings_key) or "").strip()
    cfg["ai_profiles"] = profiles
    cfg["ai_active_profile"] = profile["id"]
    cfg["ai_models"] = copy.deepcopy(profile.get("models") or [])
    cfg["ai_max_tokens"] = profile.get("max_tokens", 4096)
    cfg["ai_temperature"] = profile.get("temperature", 0.5)
    cfg["ai_context_window_k"] = profile.get(
        "context_window_k", 128)
    cfg["ai_input_text"] = bool(profile.get("input_text", True))
    cfg["ai_input_image"] = bool(profile.get("input_image", True))
    cfg["ai_reasoning_enabled"] = bool(
        profile.get("reasoning_enabled", True))
    cfg["ai_reasoning_map"] = copy.deepcopy(
        _clean_reasoning_map(profile.get("reasoning_map")))
    return profile
