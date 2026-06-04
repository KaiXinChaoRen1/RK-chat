from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .models import AppConfig, ChatConfig, ProviderConfig


class ConfigError(Exception):
    """Raised when config.yaml is missing or invalid."""


def load_config(path: str | Path = "config.yaml") -> AppConfig:
    config_path = Path(path)
    if not config_path.exists():
        raise ConfigError(
            "config.yaml not found. Copy config.example.yaml to config.yaml and set your API key environment variable."
        )

    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"Failed to parse config.yaml: {exc}") from exc

    providers = _parse_providers(raw.get("providers"))
    default_provider = _require_str(raw, "default_provider")
    if default_provider not in providers:
        raise ConfigError(f"default_provider '{default_provider}' is not defined in providers.")

    chat_raw = raw.get("chat") or {}
    chat = ChatConfig(
        max_history_messages=int(chat_raw.get("max_history_messages", 20)),
        system_prompt=str(chat_raw.get("system_prompt", "")),
        temperature=float(chat_raw.get("temperature", 0.7)),
        max_tokens=int(chat_raw.get("max_tokens", 4096)),
    )

    return AppConfig(providers=providers, default_provider=default_provider, chat=chat)


def _parse_providers(raw: Any) -> dict[str, ProviderConfig]:
    if not isinstance(raw, dict) or not raw:
        raise ConfigError("config.yaml must define at least one provider.")

    providers: dict[str, ProviderConfig] = {}
    for name, value in raw.items():
        if not isinstance(value, dict):
            raise ConfigError(f"Provider '{name}' must be a mapping.")
        provider_type = _require_str(value, "type", f"providers.{name}")
        if provider_type != "openai_compatible":
            raise ConfigError(
                f"Provider '{name}' has unsupported type '{provider_type}'. Only openai_compatible is supported."
            )
        providers[str(name)] = ProviderConfig(
            name=str(name),
            type=provider_type,
            base_url=_require_str(value, "base_url", f"providers.{name}").rstrip("/"),
            api_key_env=_require_str(value, "api_key_env", f"providers.{name}"),
            default_model=_require_str(value, "default_model", f"providers.{name}"),
        )
    return providers


def _require_str(raw: dict[str, Any], key: str, prefix: str = "") -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        name = f"{prefix}.{key}" if prefix else key
        raise ConfigError(f"config.yaml must define non-empty string '{name}'.")
    return value.strip()
