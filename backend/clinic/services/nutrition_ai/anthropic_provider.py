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
import time
from concurrent.futures import ThreadPoolExecutor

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
    try:
        per_day = max(1000, int(os.environ.get("NUTRITION_AI_TOKENS_PER_DAY", "3500")))
    except ValueError:
        per_day = 3500
    max_tokens = min(20000, per_day * cycle_length_days + 1000)
    timeout = min(80, base_timeout + 10 * (cycle_length_days - 1))
    return timeout, max_tokens


def _resolve_api_key() -> str:
    return (getattr(settings, "ANTHROPIC_API_KEY", "") or os.environ.get("ANTHROPIC_API_KEY", "")).strip()


def _thinking_settings(model: str) -> dict:
    """Turn off (or minimise) the model's hidden thinking. Newer Claude models
    think by default, and on this long prompt that thinking consumed the whole
    max_tokens budget before any JSON was written (output_tokens == max_tokens,
    empty text). Haiku 5.5 accepts thinking=disabled at effort high or below;
    Sonnet 5.5 rejects "disabled" but "between_tools" turns up-front thinking
    off; other models just get low effort."""
    m = (model or "").lower()
    settings_ = {"output_config": {"effort": os.environ.get("ANTHROPIC_EFFORT", "low")}}
    if "haiku-5" in m:
        settings_["thinking"] = {"type": "disabled"}
    elif "sonnet-5-5" in m:
        settings_["thinking"] = {"type": "between_tools"}
    return settings_


def _extract_json_text(text: str) -> str:
    """Claude usually returns bare JSON when told to, but tolerate a
    ```json fence or stray whitespace around it."""
    text = text.strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    if fenced:
        return fenced.group(1)
    return text


# Gentle, non-binding variety hints so parallel batches (which cannot see each
# other) do not all pick the same protein source.
_VARIETY_HINTS = [
    "نوّع في هذه الأيام بأطباق الدجاج والبيض",
    "نوّع في هذه الأيام بأطباق السمچ",
    "نوّع في هذه الأيام بأطباق اللحم الهبرة",
    "نوّع في هذه الأيام بأطباق الدجاج المشوي والخضرة",
]

# Warning lines that only describe the request mechanics, not the patient.
_INTERNAL_WARNING_MARKERS = (
    "days_to_generate", "cycle_length", "variety_hint", "total_cycle", "generation_request",
    "food_catalogue", "dietary_restrictions", "لا يلزم", "تم توليد الأيام", "كما طُلب", "قاعدة العيادة",
    "لم يرد أي صنف", "التركيز على",
)
MAX_MERGED_WARNINGS = 6


def _clean_warnings(warnings):
    out = []
    for w in warnings:
        w = (w or "").strip()
        if not w or any(m in w for m in _INTERNAL_WARNING_MARKERS):
            continue
        if any(w == x or w in x or x in w for x in out):
            continue
        out.append(w)
    return out[:MAX_MERGED_WARNINGS]


def _split_days(total_days, per_call):
    """Split 1..total_days into the fewest balanced chunks of <= per_call days.
    7 days with per_call=3 -> [[1,2,3],[4,5],[6,7]]."""
    n_chunks = -(-total_days // per_call)
    base, extra = divmod(total_days, n_chunks)
    chunks, start = [], 1
    for i in range(n_chunks):
        size = base + (1 if i < extra else 0)
        chunks.append(list(range(start, start + size)))
        start += size
    return chunks


class AnthropicNutritionAIProvider(NutritionAIProvider):
    name = "anthropic"

    @property
    def model_name(self):
        return (os.environ.get("ANTHROPIC_NUTRITION_MODEL", "") or DEFAULT_MODEL).strip()

    def generate_plan(self, context: dict) -> dict:
        """Short cycles go in one call. A longer cycle is split into day
        batches generated in PARALLEL (so total wall time ~= one batch, which
        keeps it under the 90s gunicorn limit), then merged into one proposal
        that the normal validator checks as a whole."""
        gen = context.get("generation_request") or {}
        cycle = int(gen.get("cycle_length_days", 1) or 1)
        try:
            per_call = max(1, int(os.environ.get("NUTRITION_AI_DAYS_PER_CALL", "3")))
        except ValueError:
            per_call = 3
        if cycle <= per_call:
            return self._call_once(context)

        chunks = _split_days(cycle, per_call)
        contexts = []
        for i, days in enumerate(chunks):
            ctx = dict(context)
            g = dict(gen)
            g["total_cycle_days"] = cycle
            g["cycle_length_days"] = len(days)
            g["days_to_generate"] = days
            g["variety_hint"] = _VARIETY_HINTS[i % len(_VARIETY_HINTS)]
            ctx["generation_request"] = g
            contexts.append(ctx)

        with ThreadPoolExecutor(max_workers=len(contexts)) as pool:
            futures = [pool.submit(self._call_once, c) for c in contexts]
            results = [f.result() for f in futures]  # re-raises NutritionAIError

        meals, warnings = [], []
        in_tok = out_tok = 0
        for days, res in zip(chunks, results):
            wanted = set(days)
            for m in res.get("meals") or []:
                try:
                    d = int(m.get("day_number", 0))
                except (TypeError, ValueError, AttributeError):
                    continue
                if d in wanted:  # drop any day the batch was not asked for
                    meals.append(m)
            for w in res.get("warnings") or []:
                if w not in warnings:
                    warnings.append(w)
            u = res.get("usage") or {}
            in_tok += u.get("input_tokens") or 0
            out_tok += u.get("output_tokens") or 0
        restrictions = context.get("dietary_restrictions") or {}
        notes = []
        if restrictions.get("gluten_free"):
            notes.append("خالية من الغلوتين")
        if restrictions.get("ibs_friendly"):
            notes.append("مراعية للقولون العصبي")
        summary = f"دورة من {cycle} أيام متنوعة تتكرر طوال مدة الخطة"
        if notes:
            summary += "، " + " و".join(notes)
        summary += "."
        return {
            "summary": summary,
            "warnings": _clean_warnings(warnings),
            "meals": meals,
            "usage": {"input_tokens": in_tok, "output_tokens": out_tok},
        }

    def _call_once(self, context: dict) -> dict:
        """One request, with a single quick retry when the model's output was
        cut off or unparseable (an occasional runaway generation). The retry
        is skipped when the first attempt already used too much of the
        90s gunicorn budget."""
        started = time.monotonic()
        try:
            return self._request_once(context)
        except NutritionAIError as exc:
            if exc.category == "malformed_response" and (time.monotonic() - started) < 35:
                logger.warning("anthropic nutrition: retrying once after malformed/truncated response")
                return self._request_once(context)
            raise

    def _request_once(self, context: dict) -> dict:
        api_key = _resolve_api_key()
        if not api_key:
            raise NutritionAIError("لم يتم إعداد مفتاح خدمة الذكاء الاصطناعي على الخادم", category="not_configured")

        model = (os.environ.get("ANTHROPIC_NUTRITION_MODEL", "") or DEFAULT_MODEL).strip()
        base_timeout = getattr(settings, "NUTRITION_AI_TIMEOUT_SECONDS", 60)
        base_max_tokens = getattr(settings, "NUTRITION_AI_MAX_OUTPUT_TOKENS", 6000)
        gen_req = context.get("generation_request") or {}
        cycle_length_days = len(gen_req.get("days_to_generate") or []) or gen_req.get("cycle_length_days", 1)
        timeout, max_tokens = _scaled_limits(cycle_length_days, base_timeout, base_max_tokens)

        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "system": SYSTEM_PROMPT,
            **_thinking_settings(model),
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

        if resp.status_code == 400 and ("thinking" in payload or "output_config" in payload):
            logger.warning("anthropic nutrition: 400 with thinking/effort settings, retrying without them")
            payload.pop("thinking", None)
            payload.pop("output_config", None)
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
            _txt = "".join(b.get("text", "") for b in (envelope.get("content") or []) if isinstance(b, dict))
            logger.warning("anthropic nutrition output truncated: output_tokens=%s max_tokens=%s days=%s model=%s tail=%r",
                           (envelope.get("usage") or {}).get("output_tokens"), max_tokens, cycle_length_days, model, _txt[-300:])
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
