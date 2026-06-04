from __future__ import annotations

import json
import logging
import os
from collections.abc import AsyncIterator

import httpx

from .models import AppConfig, Message, ProviderConfig


class LLMError(Exception):
    """Readable error safe to display in the TUI."""


class OpenAICompatibleClient:
    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def build_messages(self, history: list[Message]) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = []
        system_prompt = self.config.chat.system_prompt
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        for message in history[-self.config.chat.max_history_messages :]:
            if message.role in {"user", "assistant", "system"}:
                messages.append({"role": message.role, "content": message.content})
        return messages

    async def stream_chat(
        self,
        provider: ProviderConfig,
        model: str,
        messages: list[dict[str, str]],
    ) -> AsyncIterator[str]:
        api_key = provider.api_key or os.environ.get(provider.api_key_env)
        if not api_key:
            if provider.api_key_env:
                raise LLMError(
                    f"缺少 API 密钥：发送消息前请先设置环境变量 {provider.api_key_env}。"
                )
            raise LLMError(f"服务商 {provider.name} 缺少 API 密钥。")

        payload = {
            "model": model,
            "messages": messages,
            "temperature": self.config.chat.temperature,
            "max_tokens": self.config.chat.max_tokens,
            "stream": True,
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        url = f"{provider.base_url}/chat/completions"

        try:
            async with httpx.AsyncClient(timeout=None) as client:
                async with client.stream("POST", url, headers=headers, json=payload) as response:
                    if response.status_code < 200 or response.status_code >= 300:
                        body = (await response.aread()).decode("utf-8", errors="replace")
                        logging.error(
                            "LLM API returned non-2xx status %s from provider %s: %s",
                            response.status_code,
                            provider.name,
                            _safe_error_body(body),
                        )
                        raise LLMError(
                            f"{provider.name} 接口返回错误 {response.status_code}：{_safe_error_body(body)}"
                        )

                    async for line in response.aiter_lines():
                        line = line.strip()
                        if not line or not line.startswith("data:"):
                            continue
                        data = line.removeprefix("data:").strip()
                        if data == "[DONE]":
                            break
                        chunk = _parse_delta(data)
                        if chunk:
                            yield chunk
        except LLMError:
            raise
        except httpx.HTTPError as exc:
            logging.exception("Network error while calling provider %s", provider.name)
            raise LLMError(f"调用 {provider.name} 时网络出错：{exc}") from exc

    async def list_models(self, base_url: str, api_key: str) -> list[str]:
        url = f"{base_url.rstrip('/')}/models"
        headers = {"Authorization": f"Bearer {api_key}"}
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            logging.exception("Network error while listing models.")
            raise LLMError(f"拉取模型列表时网络出错：{exc}") from exc

        if response.status_code < 200 or response.status_code >= 300:
            body = response.text
            logging.error(
                "Model list API returned non-2xx status %s: %s",
                response.status_code,
                _safe_error_body(body),
            )
            raise LLMError(f"拉取模型列表失败 {response.status_code}：{_safe_error_body(body)}")

        try:
            payload = response.json()
        except json.JSONDecodeError as exc:
            logging.exception("Model list response was not JSON.")
            raise LLMError("模型列表响应不是合法的 JSON。") from exc

        data = payload.get("data")
        if not isinstance(data, list):
            raise LLMError("模型列表响应中没有 data 数组。")
        models = sorted(
            str(item["id"])
            for item in data
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        )
        if not models:
            raise LLMError("服务商返回的模型列表为空。")
        return models


def _parse_delta(data: str) -> str:
    try:
        parsed = json.loads(data)
    except json.JSONDecodeError:
        logging.warning("Failed to parse streaming chunk as JSON.")
        return ""

    try:
        return parsed["choices"][0].get("delta", {}).get("content") or ""
    except (KeyError, IndexError, TypeError):
        logging.warning("Unexpected streaming chunk shape.")
        return ""


def _safe_error_body(body: str) -> str:
    text = " ".join(body.split())
    if len(text) > 500:
        return text[:500] + "..."
    return text or "empty response body"
