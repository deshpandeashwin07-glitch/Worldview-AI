"""AI provider switch.

Worldview AI never calls a paid AI API. Two providers exist:
  - NoneProvider:   no model at all. The rest of the system works without it.
  - OllamaProvider: a local model served by Ollama on this computer (free).

A larger local model after a RAM upgrade is just a different model name in
config/settings.yaml - no code change.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Protocol

import httpx

from worldview.config import Config

log = logging.getLogger(__name__)

# Hosts the Ollama provider may talk to. Anything else is refused so that a
# config mistake can never send data to a remote (possibly paid) service.
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class AIUnavailable(RuntimeError):
    """The AI provider cannot be used right now (disabled, not running, etc.)."""


@dataclass
class Generation:
    text: str
    model: str
    prompt_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0

    @property
    def tokens_per_second(self) -> float:
        return self.output_tokens / self.seconds if self.seconds > 0 else 0.0


class AIProvider(Protocol):
    name: str

    def available(self) -> tuple[bool, str]: ...
    def generate(self, prompt: str, system: str | None = None) -> Generation: ...


class NoneProvider:
    """Used when ai.provider is 'none'. Callers must skip AI-written sections."""

    name = "none"

    def available(self) -> tuple[bool, str]:
        return False, "AI provider is set to 'none' (no local model configured)"

    def generate(self, prompt: str, system: str | None = None) -> Generation:
        raise AIUnavailable("AI provider is 'none'; written assessments are skipped")


class OllamaProvider:
    name = "ollama"

    def __init__(self, base_url: str, model: str, timeout: float = 300,
                 max_output_tokens: int = 600, temperature: float = 0.2):
        host = httpx.URL(base_url).host
        if host not in LOCAL_HOSTS:
            raise ValueError(f"Ollama base_url must point to this computer, got host '{host}'")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.max_output_tokens = max_output_tokens
        self.temperature = temperature

    def installed_models(self) -> list[str]:
        resp = httpx.get(f"{self.base_url}/api/tags", timeout=10)
        resp.raise_for_status()
        return [m["name"] for m in resp.json().get("models", [])]

    def available(self) -> tuple[bool, str]:
        try:
            models = self.installed_models()
        except httpx.HTTPError as exc:
            return False, f"Ollama is not reachable at {self.base_url} ({exc.__class__.__name__})"
        wanted = self.model if ":" in self.model else f"{self.model}:latest"
        if wanted not in models:
            return False, (f"Model '{self.model}' is not installed. Run: ollama pull {self.model}. "
                           f"Installed: {', '.join(models) or 'none'}")
        return True, f"Ollama ready with {self.model}"

    def generate(self, prompt: str, system: str | None = None) -> Generation:
        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": self.temperature, "num_predict": self.max_output_tokens},
        }
        if system:
            payload["system"] = system
        start = time.perf_counter()
        try:
            resp = httpx.post(f"{self.base_url}/api/generate", json=payload, timeout=self.timeout)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise AIUnavailable(f"Ollama request failed: {exc}") from exc
        data = resp.json()
        elapsed = time.perf_counter() - start
        # Ollama reports its own generation time in nanoseconds; prefer it when present.
        eval_seconds = data.get("eval_duration", 0) / 1e9 or elapsed
        return Generation(
            text=data.get("response", "").strip(),
            model=self.model,
            prompt_tokens=data.get("prompt_eval_count", 0),
            output_tokens=data.get("eval_count", 0),
            seconds=eval_seconds,
        )


def get_provider(config: Config) -> AIProvider:
    name = config.ai_provider
    if name == "none":
        return NoneProvider()
    if name == "ollama":
        o = config.settings["ai"]["ollama"]
        return OllamaProvider(o["base_url"], o["model"], o.get("timeout_seconds", 300),
                              o.get("max_output_tokens", 600), o.get("temperature", 0.2))
    raise ValueError(f"Unknown AI provider '{name}'. Allowed: none, ollama")
