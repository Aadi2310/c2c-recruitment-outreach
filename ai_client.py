"""Provider-ordered JSON and text generation for Gemini, OpenRouter, and Groq."""
from __future__ import annotations
import json
import logging
import re
import time
from collections.abc import Sequence
from config import get_settings
from errors import AIError

logger = logging.getLogger(__name__)
_RETRYABLE = {429, 500, 502, 503, 504}


def configured_providers() -> list[str]:
    """Return providers with both an API key and a model configured."""
    s = get_settings()
    return [name for name, key, model in (("gemini", s.gemini_api_key, s.gemini_model),
            ("openrouter", s.openrouter_api_key, s.openrouter_model), ("groq", s.groq_api_key, s.groq_model)) if key and model]


def _request(provider: str, system: str, user: str, temperature: float, max_tokens: int) -> tuple[str, int | None, int]:
    """Call one chat-completion provider without exposing credentials in URLs or logs."""
    import requests
    s = get_settings()
    if provider == "gemini":
        key, model = s.gemini_api_key, s.gemini_model
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        response = requests.post(url, headers={"x-goog-api-key": key}, json={"system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens}}, timeout=(10, 60))
        if response.status_code != 200:
            try: retry_after = min(30, max(0, int(response.headers.get("Retry-After", "0"))))
            except (TypeError, ValueError): retry_after = 0
            return "", response.status_code, retry_after
        payload = response.json()
        if payload.get("promptFeedback", {}).get("blockReason"):
            return "", 200, 0
        candidates = payload.get("candidates", [])
        return ("".join(part.get("text", "") for part in candidates[0].get("content", {}).get("parts", [])) if candidates else ""), None, 0
    if provider == "openrouter":
        key, model, url = s.openrouter_api_key, s.openrouter_model, "https://openrouter.ai/api/v1/chat/completions"
    elif provider == "groq":
        key, model, url = s.groq_api_key, s.groq_model, "https://api.groq.com/openai/v1/chat/completions"
    else:
        raise ValueError(f"unknown AI provider {provider}")
    response = requests.post(url, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
              "temperature": temperature, "max_tokens": max_tokens}, timeout=(10, 60))
    if response.status_code != 200:
        try: retry_after = min(30, max(0, int(response.headers.get("Retry-After", "0"))))
        except (TypeError, ValueError): retry_after = 0
        return "", response.status_code, retry_after
    choices = response.json().get("choices", [])
    return (choices[0].get("message", {}).get("content", "") if choices else ""), None, 0


def _generate(system: str, user: str, providers: Sequence[str], temperature: float, max_tokens: int,
              required_keys: Sequence[str] | None = None) -> tuple[object, str]:
    """Try configured providers with bounded retries and return parsed or raw content."""
    import requests
    s = get_settings()
    configured = {"gemini": bool(s.gemini_api_key and s.gemini_model),
                  "openrouter": bool(s.openrouter_api_key and s.openrouter_model),
                  "groq": bool(s.groq_api_key and s.groq_model)}
    chosen = [p for p in providers if configured.get(p, False)]
    if not chosen:
        raise AIError("No AI provider configured")
    failures: list[str] = []
    for provider in chosen:
        for attempt, delay in enumerate((0, 2, 5)):
            if delay:
                time.sleep(delay)
            try:
                content, status, retry_after = _request(provider, system, user, temperature, max_tokens)
                if status is not None:
                    failures.append(f"{provider}:{status}")
                    logger.warning("AI provider %s returned HTTP status %s", provider, status)
                    if status in _RETRYABLE and attempt < 2:
                        if retry_after:
                            time.sleep(retry_after)
                        continue
                    break
                if not content.strip():
                    failures.append(f"{provider}:empty")
                    continue
                if required_keys is None:
                    return content.strip(), provider
                cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", content.strip(), flags=re.I)
                try:
                    parsed = json.loads(cleaned)
                except json.JSONDecodeError:
                    try:
                        parsed = json.loads(cleaned[cleaned.index("{"):cleaned.rindex("}") + 1])
                    except (ValueError, json.JSONDecodeError):
                        failures.append(f"{provider}:invalid_json")
                        continue
                if not isinstance(parsed, dict) or any(key not in parsed for key in required_keys):
                    failures.append(f"{provider}:missing_keys")
                    continue
                return parsed, provider
            except (requests.Timeout, requests.ConnectionError) as exc:
                failures.append(f"{provider}:{type(exc).__name__}")
                logger.warning("AI provider %s request failed: %s", provider, type(exc).__name__)
                if attempt == 2:
                    break
            except Exception as exc:
                failures.append(f"{provider}:{type(exc).__name__}")
                break
    raise AIError("AI providers failed: " + ", ".join(failures))


def generate_json(system: str, user: str, *, providers: Sequence[str], required_keys: Sequence[str],
                  temperature: float = 0.3, max_tokens: int = 4096) -> tuple[dict, str]:
    """Generate and validate a JSON object from configured providers."""
    result, provider = _generate(system, user, providers, temperature, max_tokens, required_keys)
    return result, provider


def generate_text(system: str, user: str, *, providers: Sequence[str], temperature: float = 0.5,
                  max_tokens: int = 200) -> tuple[str, str]:
    """Generate non-empty text from configured providers."""
    result, provider = _generate(system, user, providers, temperature, max_tokens)
    return str(result), provider
