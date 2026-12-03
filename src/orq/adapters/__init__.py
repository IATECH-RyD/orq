"""One adapter per CLI. Each builds the command line and normalizes the event stream."""

from __future__ import annotations

from .base import Adapter, RunSpec


def get_adapter(engine: str) -> Adapter:
    if engine == "claude":
        from .claude import ClaudeAdapter

        return ClaudeAdapter()
    if engine == "agy":
        from .agy import AgyAdapter

        return AgyAdapter()
    if engine == "codex":
        from .codex import CodexAdapter

        return CodexAdapter()
    if engine == "ollama":
        from .ollama import OllamaAdapter

        return OllamaAdapter()
    raise ValueError(f"motor desconocido: {engine!r}")


__all__ = ["Adapter", "RunSpec", "get_adapter"]
