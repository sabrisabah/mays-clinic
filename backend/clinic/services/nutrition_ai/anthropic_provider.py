"""NutritionAIProvider implementation for Anthropic's Claude, calling the
Messages API directly via `requests` (already a project dependency, so no
new package). Mirrors openai_provider.py: every failure is caught here and
re-raised as NutritionAIError with a doctor-safe Arabic message. Nothing
about the request, key, or raw response body is logged or shown.

Enable with these environment variables on the server (Railway):
    NUTRITION_AI_ENABLED=true
    NUTRITION_AI_PROVIDER=anthropic
    ANTHROPIC_API_KEY=<key from console.anthropic.com>
    ANTHROPIC_NUTRITION_MODEL=claude-sonnet-5-5      (optional)
"""
import json
import logging
import os
import re

import requests
from django.conf import settings

from .base import NutritionAIProvider, NutritionAIError
from .prompts import SYSTEM_PROMPT, build_user_message

ANTHROPIC_MESSAGES_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_API_VERSION = "2023-06-01"
DEFAULT_MODEL = "claude-sonnet-5-5"

logger = logging.getLogger(__name__)

# Same guard as the OpenAI provider: refuse to parse oversized bodies.
MAX_RESPONSE_BYTES = 2_000_000


def _scaled_limits(cycle_length_days, base_timeout, base_max_tokens):
    """Multi-day cycles produce proportionally more output, so scale the
    output budget and timeout with cycle length. Capped below gunicorn's
    worker timeout (90s in railway.toml/Procfile)."""
    max_tokens = min(20000, base_max_tokens * cycle_length_days)
    timeout = min(80, base_timeout + 10 * (cycle_length_days - 1))
    return timeout, max_tokens


def _resolve_api_key() -> str:
    return (getattr(settings, "ANTHROPIC_API_KEY", "") or os.environ.get("ANTHROPIC_API_KEY", "")).strip()


def _extract_json_text(text: str) -> str:
    """Claude usually returns bare JSON when told to, but tolerate a
    ```json fence or stray whitespace around it."""
    text = text.strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    if fenced:
        return fenced.group(1)
    return text


class AnthropicNutritionAIProvider(NutritionAIProvider):
    name = "anthropic"

    def generate_plan(self, context: dict) -> dict:
        api_key = _resolve_api_key()
        if not api_key:
            raise NutritionAIError("لم يتم إعداد مفتاح خدمة الذكاء الاصطناعي على الخادم", category="not_configured")

        model = (os.environ.get("ANTHROPIC_NUTRITION_MODEL", "") or DEFAULT_MODEL).strip()
        base_timeout = getattr(settings, "NUTRITION_AI_TIMEOUT_SECONDS", 60)
        base_max_tokens = getattr(settings, "NUTRITION_AI_MAX_OUTPUT_TOKENS", 6000)
        cycle_length_days = (context.get("generation_request") or {}).get("cycle_length_days", 1)
        timeout, max_tokens = _scaled_limits(cycle_length_days, base_timeout, base_max_tokens)

        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "system": SYSTEM_PROMPT,
            "messages": [
                {"role": "user", "content": build_user_message(context)},
            ],
        }
        headers = {
            "x-api-key": api_key,
            "anthropic-version": ANTHROPIC_API_VERSION,
            "content-type": "application/json",
        }

        try:
            resp = requests.post(ANTHROPIC_MESSAGES_URL, json=payload, headers=headers, timeout=timeout)
        except requests.Timeout:
            raise NutritionAIError("انتهت مهلة الاتصال بخدمة الذكاء الاصطناعي — حاول مرة أخرى", category="timeout")
        except requests.RequestException:
            raise NutritionAIError("تعذر الاتصال بخدمة الذكاء الاصطناعي — حاول مرة أخرى لاحقاً", category="network_error")

        if len(resp.content or b"") > MAX_RESPONSE_BYTES:
            raise NutritionAIError("استجابة خدمة الذكاء الاصطناعي أكبر من الحد المسموح", category="response_too_large")

        if resp.status_code in (401, 403):
            raise NutritionAIError("مفتاح خدمة الذكاء الاصطناعي غير صالح — يرجى مراجعة إعدادات الخادم", category="not_configured")
        if resp.status_code == 429:
            raise NutritionAIError("تم تجاوز الحد المسموح لطلبات خدمة الذكاء الاصطناعي حالياً — حاول لاحقاً", category="rate_limited")
        if resp.status_code >= 400:
            try:
                err_type = (resp.json().get("error") or {}).get("type", "unknown")
            except Exception:
                err_type = "unparseable"
            logger.warning("anthropic nutrition call failed: status=%s type=%s", resp.status_code, err_type)
            raise NutritionAIError("تعذر توليد المقترح — حدث خطأ من مزوّد خدمة الذكاء الاصطناعي", category="provider_error")

        try:
            envelope = resp.json()
        except ValueError:
            raise NutritionAIError("تعذر تفسير استجابة خدمة الذكاء الاصطناعي", category="malformed_response")

        # Output cut off at max_tokens means the JSON is incomplete. Say so
        # explicitly rather than letting the JSON parser fail with a vague error.
        if envelope.get("stop_reason") == "max_tokens":
            raise NutritionAIError("المقترح طويل جداً ولم يكتمل — جرّب عدداً أقل من الوجبات أو أياماً أقل", category="malformed_response")

        try:
            blocks = envelope["content"]
            message_text = "".join(
                b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"
            )
        except (KeyError, TypeError):
            raise NutritionAIError("استجابة خدمة الذكاء الاصطناعي بصيغة غير متوقعة", category="malformed_response")

        try:
            parsed = json.loads(_extract_json_text(message_text))
        except (ValueError, TypeError):
            raise NutritionAIError("تعذر تفسير المقترح الناتج من الذكاء الاصطناعي كبيانات JSON صحيحة", category="malformed_response")

        if not isinstance(parsed, dict):
            raise NutritionAIError("شكل المقترح الناتج من الذكاء الاصطناعي غير صالح", category="malformed_response")

        usage = envelope.get("usage") or {}
        parsed["usage"] = {
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
        }
        return parsed
