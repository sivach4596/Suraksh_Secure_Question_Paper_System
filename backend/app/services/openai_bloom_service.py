"""Backend-only OpenAI GPT-5-mini secondary Bloom classifier with strict JSON Schema.

Handles structured output validation, retries with backoff, Retry-After, timeouts,
rate limits (HTTP 429), and billing/quota errors gracefully without ever logging API keys.
"""

from __future__ import annotations

import json
import logging
import random
import time
from typing import Any

import httpx

from ..config import settings

logger = logging.getLogger("suraksh.openai_bloom")

VALID_BLOOM_LEVELS = ("Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create")

BLOOM_JSON_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "bloom_classification",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "bloom_level": {
                    "type": "string",
                    "enum": list(VALID_BLOOM_LEVELS),
                },
                "explanation": {
                    "type": "string",
                },
            },
            "required": ["bloom_level", "explanation"],
            "additionalProperties": False,
        },
    },
}

SYSTEM_PROMPT = (
    "You are an expert in Revised Bloom's Taxonomy for university examination questions. "
    "Classify the full question context (not just the leading verb) into exactly ONE of the six levels: "
    "Remember, Understand, Apply, Analyze, Evaluate, Create. "
    "Return strict JSON with `bloom_level` and a concise `explanation` grounded in the question."
)


class OpenAIBloomClassifier:
    """Backend-only client for OpenAI GPT-5-mini structured Bloom classification."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        timeout_seconds: float | None = None,
        max_retries: int | None = None,
        enabled: bool | None = None,
    ) -> None:
        self.api_key = (api_key if api_key is not None else settings.openai_api_key) or ""
        self.model = (model or settings.openai_model or "gpt-5-mini").strip()
        self.base_url = (base_url or settings.openai_base_url or "https://api.openai.com/v1").rstrip("/")
        self.timeout_seconds = float(timeout_seconds or settings.openai_timeout_seconds)
        self.max_retries = max(0, int(max_retries if max_retries is not None else settings.openai_max_retries))
        self.enabled = bool(settings.openai_bloom_enabled if enabled is None else enabled)

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key.strip())

    def public_status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "configured": self.is_configured,
            "model": self.model,
            "status_label": (
                f"Enabled ({self.model})"
                if self.enabled and self.is_configured
                else "Disabled – API billing not configured"
            ),
            "timeout_seconds": self.timeout_seconds,
            "max_retries": self.max_retries,
        }

    @staticmethod
    def _validate_payload(raw_text: str) -> dict[str, str]:
        try:
            data = json.loads(raw_text)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid JSON returned by OpenAI: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("OpenAI response must be a JSON object.")
        level = str(data.get("bloom_level") or "").strip()
        explanation = str(data.get("explanation") or "").strip()
        if level not in VALID_BLOOM_LEVELS:
            raise ValueError(f"Invalid Bloom level from OpenAI: {level!r}")
        if not explanation or len(explanation) < 5:
            raise ValueError("OpenAI response is missing a meaningful explanation.")
        return {"bloom_level": level, "explanation": explanation}

    @staticmethod
    def _classify_http_error(status_code: int, body_text: str) -> tuple[str, str, bool]:
        """Return (status_category, safe_message, retryable)."""
        lower = (body_text or "").lower()
        code = ""
        message = ""
        try:
            parsed = json.loads(body_text)
            err = parsed.get("error") if isinstance(parsed, dict) else None
            if isinstance(err, dict):
                code = str(err.get("code") or "").lower()
                message = str(err.get("message") or "")
        except Exception:
            message = ""

        safe_msg = message[:240] if message else f"OpenAI API returned HTTP {status_code}."
        if code == "insufficient_quota" or "insufficient_quota" in lower or "billing" in lower or "quota" in lower and "exceeded" in lower:
            return "quota_exceeded", "OpenAI API quota or billing credits exhausted.", False
        if status_code == 401 or status_code == 403:
            return "unavailable", "OpenAI API authentication failed or model access denied.", False
        if status_code == 404:
            return "unavailable", f"Configured OpenAI model is unavailable ({safe_msg}).", False
        if status_code == 429:
            return "rate_limited", "OpenAI API rate limit reached.", True
        if status_code >= 500:
            return "unavailable", f"OpenAI API temporary server error (HTTP {status_code}).", True
        return "error", safe_msg, False

    def classify_question(
        self,
        question: str,
        *,
        local_level: str | None = None,
        local_confidence: float | None = None,
        client: httpx.Client | None = None,
    ) -> dict[str, Any]:
        """Call OpenAI GPT-5-mini and return structured validated result or safe failure dict."""
        if not self.enabled:
            return {
                "ok": False,
                "status": "disabled",
                "model": self.model,
                "bloom_level": None,
                "explanation": None,
                "error": "Disabled – API billing not configured",
                "usage": None,
                "attempts": 0,
            }
        if not self.is_configured:
            return {
                "ok": False,
                "status": "unavailable",
                "model": self.model,
                "bloom_level": None,
                "explanation": None,
                "error": "OPENAI_API_KEY is not configured in the backend environment.",
                "usage": None,
                "attempts": 0,
            }

        user_prompt = f"Examination question:\n{question.strip()}"
        if local_level:
            user_prompt += f"\n\n(Primary classifier provisional label: {local_level}"
            if local_confidence is not None:
                user_prompt += f"; evaluate independently and do not blindly agree.)"
            else:
                user_prompt += "; evaluate independently and do not blindly agree.)"

        request_body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": BLOOM_JSON_SCHEMA,
            "max_completion_tokens": 600,
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self.base_url}/chat/completions"

        owns_client = client is None
        http = client or httpx.Client(timeout=self.timeout_seconds)
        last_status = "error"
        last_error = "OpenAI classification failed."
        attempts = 0

        try:
            for attempt in range(1, self.max_retries + 2):
                attempts = attempt
                try:
                    resp = http.post(url, headers=headers, json=request_body, timeout=self.timeout_seconds)
                except httpx.TimeoutException:
                    last_status = "timeout"
                    last_error = f"OpenAI request timed out after {self.timeout_seconds:.0f}s."
                    if attempt <= self.max_retries:
                        time.sleep(min(4.0, (0.6 * (2 ** (attempt - 1))) + random.uniform(0, 0.25)))
                        continue
                    break
                except httpx.RequestError as exc:
                    last_status = "unavailable"
                    last_error = f"OpenAI network error: {type(exc).__name__}."
                    if attempt <= self.max_retries:
                        time.sleep(min(4.0, (0.6 * (2 ** (attempt - 1))) + random.uniform(0, 0.25)))
                        continue
                    break

                if resp.status_code != 200:
                    cat, msg, retryable = self._classify_http_error(resp.status_code, resp.text)
                    last_status = cat
                    last_error = msg
                    if retryable and attempt <= self.max_retries:
                        retry_after_raw = resp.headers.get("Retry-After")
                        delay = 0.8 * (2 ** (attempt - 1)) + random.uniform(0, 0.3)
                        if retry_after_raw:
                            try:
                                delay = min(15.0, max(0.2, float(retry_after_raw)))
                            except ValueError:
                                pass
                        time.sleep(delay)
                        continue
                    break

                try:
                    data = resp.json()
                    choices = data.get("choices") or []
                    content = (choices[0].get("message") or {}).get("content") if choices else None
                    if not content:
                        finish = choices[0].get("finish_reason") if choices else None
                        raise ValueError(f"Empty response content (finish_reason={finish}).")
                    validated = self._validate_payload(content)
                    usage = data.get("usage")
                    return {
                        "ok": True,
                        "status": "ok",
                        "model": str(data.get("model") or self.model),
                        "bloom_level": validated["bloom_level"],
                        "explanation": validated["explanation"],
                        "error": None,
                        "usage": {
                            "prompt_tokens": (usage or {}).get("prompt_tokens"),
                            "completion_tokens": (usage or {}).get("completion_tokens"),
                            "total_tokens": (usage or {}).get("total_tokens"),
                        } if isinstance(usage, dict) else None,
                        "attempts": attempts,
                    }
                except ValueError as exc:
                    last_status = "invalid_response"
                    last_error = str(exc)
                    logger.warning("[openai_bloom] Invalid structured output on attempt %d: %s", attempt, exc)
                    if attempt <= self.max_retries:
                        time.sleep(0.4)
                        continue
                    break
        finally:
            if owns_client:
                http.close()

        return {
            "ok": False,
            "status": last_status,
            "model": self.model,
            "bloom_level": None,
            "explanation": None,
            "error": last_error,
            "usage": None,
            "attempts": attempts,
        }


openai_bloom_classifier = OpenAIBloomClassifier()
