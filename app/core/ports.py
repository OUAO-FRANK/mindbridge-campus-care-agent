"""Stable capability contracts between the application layer and adapters."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol

from app.schemas.dtos import AiMessage


class ChatProvider(Protocol):
    def complete(self, messages: list[AiMessage]) -> str:
        ...

    def stream(self, messages: list[AiMessage]) -> AsyncIterator[str]:
        ...


class EmbeddingProvider(Protocol):
    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        ...


class ShortTermMemory(Protocol):
    def load_recent(self, session_public_id: str) -> list[AiMessage]:
        ...

    def append(self, session_public_id: str, role: str, content: str) -> None:
        ...

    def replace(self, session_public_id: str, messages: list[AiMessage]) -> None:
        ...


class ToolGateway(Protocol):
    async def handle_report(self, report_id: int, risk_level: str | None) -> list[str]:
        ...
