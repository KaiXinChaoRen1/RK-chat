from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    type: str
    base_url: str
    api_key_env: str
    default_model: str
    api_key: str | None = None
    models: tuple[str, ...] = ()


@dataclass(frozen=True)
class ChatConfig:
    max_history_messages: int = 20
    system_prompt: str = ""
    temperature: float = 0.7
    max_tokens: int = 4096


@dataclass(frozen=True)
class AppConfig:
    providers: dict[str, ProviderConfig]
    default_provider: str
    chat: ChatConfig

    @property
    def default_provider_config(self) -> ProviderConfig:
        return self.providers[self.default_provider]


@dataclass(frozen=True)
class Conversation:
    id: int
    title: str
    provider: str
    model: str
    created_at: str
    updated_at: str
    archived: bool = False


@dataclass(frozen=True)
class Message:
    id: int
    conversation_id: int
    role: str
    content: str
    provider: str | None
    model: str | None
    input_tokens: int | None
    output_tokens: int | None
    created_at: str
