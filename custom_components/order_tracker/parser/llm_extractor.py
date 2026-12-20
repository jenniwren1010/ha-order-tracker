"""Tier 3 parser: Optional LLM fallback (local Ollama or Google Gemini API)."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Awaitable, Callable

from ..const import (
    AI_MODE_GEMINI,
    AI_MODE_NONE,
    AI_MODE_OLLAMA,
    ALL_STATUSES,
    DEFAULT_GEMINI_ENDPOINT,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_OLLAMA_ENDPOINT,
    DEFAULT_OLLAMA_MODEL,
    STATUS_ORDERED,
)
from .models import (
    EmailParseResult,
    RawEmailMessage,
    build_tracking_url,
    is_bad_tracking_url,
)
from .uk_rules import strip_html_to_text

_LOGGER = logging.getLogger(__name__)

MAX_BODY_CHARS = 3000

_SYSTEM_PROMPT = """You extract online shopping order and parcel delivery details from emails for a UK Home Assistant user.
Return STRICT JSON ONLY (no markdown fences, no commentary) matching this schema:
{
  "is_order": true or false,
  "retailer": "string or null",
  "items_summary": "short human-readable summary or null",
  "order_number": "string or null",
  "status": "ordered" | "dispatched" | "in_transit" | "out_for_delivery" | "delivered" | "delayed" | "cancelled",
  "expected_delivery_date": "YYYY-MM-DD or null",
  "delivery_window": "HH:MM–HH:MM or null",
  "carrier": "Royal Mail" | "Evri" | "DPD" | "Yodel" | "DHL" | "UPS" | "FedEx" | "InPost" | "Amazon Logistics" | "Other" | null,
  "tracking_number": "string or null",
  "tracking_url": "string or null",
  "order_total": "string like '£24.99' or null",
  "confidence": 0.0 to 1.0
}
If this is a courier email (Royal Mail, Evri, DPD, Yodel, DHL, InPost, UPS, FedEx), look closely for ANY hidden sender/shop/marketplace clue (e.g. "sent by", "sender:", "on behalf of", brand name, eBay, Vinted, Etsy, Shopify) and put the SHOP name in "retailer" while keeping the courier in "carrier".
If the email is a promotional newsletter, marketing email, password reset, bank statement, or otherwise NOT a real shopping order or delivery update, return {"is_order": false}."""


def clean_email_for_llm(email_msg: RawEmailMessage, max_chars: int = MAX_BODY_CHARS) -> str:
    """Strip HTML boilerplate/tracking pixels and truncate body cleanly."""
    if email_msg.text_body:
        text = email_msg.text_body
    else:
        html_cleaned = re.sub(
            r"<img[^>]*(?:width=[\"']?1[\"']?|height=[\"']?1[\"']?|tracking|pixel|open)[^>]*>",
            " ",
            email_msg.html_body,
            flags=re.I,
        )
        text = strip_html_to_text(html_cleaned)

    # Collapse long URLs / tracking junk
    text = re.sub(r"https?://\S{120,}", "[link]", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rsplit(" ", 1)[0] + "..."
    return text


def _build_prompt(email_msg: RawEmailMessage) -> str:
    body = clean_email_for_llm(email_msg)
    return (
        f"{_SYSTEM_PROMPT}\n\n"
        f"Email Date: {email_msg.date}\n"
        f"From: {email_msg.sender}\n"
        f"Subject: {email_msg.subject}\n\n"
        f"Body:\n{body}"
    )


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    if not raw_text:
        return None
    text = raw_text.strip()
    # Strip optional markdown code fences
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, flags=re.S)
        if not m:
            return None
        try:
            parsed = json.loads(m.group(0))
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None


def _coerce_result(payload: dict[str, Any], email_msg: RawEmailMessage) -> EmailParseResult | None:
    if payload.get("is_order") is False:
        return None
    retailer = str(payload.get("retailer") or "").strip()
    if not retailer:
        return None

    status = str(payload.get("status") or STATUS_ORDERED).strip().lower()
    if status not in ALL_STATUSES:
        status = STATUS_ORDERED

    expected_date = payload.get("expected_delivery_date")
    if isinstance(expected_date, str):
        expected_date = expected_date.strip()
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", expected_date):
            expected_date = None
    else:
        expected_date = None

    carrier = payload.get("carrier")
    carrier = str(carrier).strip() if carrier else None
    tracking_number = payload.get("tracking_number")
    tracking_number = str(tracking_number).strip() if tracking_number else None
    tracking_url = payload.get("tracking_url")
    tracking_url = str(tracking_url).strip() if tracking_url else None
    if tracking_url and is_bad_tracking_url(tracking_url):
        tracking_url = None
    if not tracking_url and carrier and tracking_number:
        tracking_url = build_tracking_url(carrier, tracking_number)

    try:
        confidence = float(payload.get("confidence", 0.75))
    except (TypeError, ValueError):
        confidence = 0.75

    order_total = payload.get("order_total")
    order_total = str(order_total).strip() if order_total else None

    return EmailParseResult(
        retailer=retailer,
        items_summary=str(payload.get("items_summary") or "Order items").strip(),
        order_number=str(payload["order_number"]).strip() if payload.get("order_number") else None,
        status=status,
        expected_delivery_date=expected_date,
        delivery_window=str(payload["delivery_window"]).strip() if payload.get("delivery_window") else None,
        carrier=carrier,
        tracking_number=tracking_number,
        tracking_url=tracking_url,
        order_total=order_total,
        source_email_date=email_msg.date,
        confidence=max(0.0, min(1.0, confidence)),
    )


class LlmTransientError(Exception):
    """Raised when an LLM request fails due to a transient error (timeout, 429, 5xx)."""

    def __init__(self, message: str, *, is_rate_limit: bool = False) -> None:
        super().__init__(message)
        self.is_rate_limit = is_rate_limit


def _is_rate_limit_error(err: Exception) -> bool:
    status = getattr(err, "status", None)
    if status == 429:
        return True
    msg = str(err).lower()
    return any(tok in msg for tok in ("429", "rate limit", "too many requests"))


HttpPostFn = Callable[[str, dict[str, Any], dict[str, str]], Awaitable[dict[str, Any]]]
HttpGetFn = Callable[[str], Awaitable[dict[str, Any]]]

_DISCOVERED_GEMINI_MODEL: str | None = None
_EXCLUDED_MODEL_TOKENS = ("embedding", "tts", "image", "audio", "live", "imagen", "veo", "whisper")


def _is_transient_error(err: Exception) -> bool:
    if isinstance(err, TimeoutError):
        return True
    status = getattr(err, "status", None)
    if isinstance(status, int) and (status == 429 or 500 <= status <= 599):
        return True
    msg = str(err).lower()
    return any(
        tok in msg
        for tok in (
            "timeout",
            "timed out",
            "503",
            "502",
            "504",
            "500",
            "429",
            "service unavailable",
            "rate limit",
            "too many requests",
            "connection reset",
            "temporarily unavailable",
        )
    )


async def _default_post(
    url: str,
    json_payload: dict[str, Any],
    headers: dict[str, str],
    session: Any | None = None,
) -> dict[str, Any]:
    """Perform an async JSON POST using the provided aiohttp session."""
    import aiohttp

    timeout = aiohttp.ClientTimeout(total=35)
    if session is not None:
        async with session.post(url, json=json_payload, headers=headers, timeout=timeout) as resp:
            resp.raise_for_status()
            return await resp.json()

    async with aiohttp.ClientSession(timeout=timeout) as temp_session:
        async with temp_session.post(url, json=json_payload, headers=headers) as resp:
            resp.raise_for_status()
            return await resp.json()


async def _default_get(url: str, session: Any | None = None) -> dict[str, Any]:
    """Perform an async JSON GET using the provided aiohttp session."""
    import aiohttp

    timeout = aiohttp.ClientTimeout(total=20)
    if session is not None:
        async with session.get(url, timeout=timeout) as resp:
            resp.raise_for_status()
            return await resp.json()

    async with aiohttp.ClientSession(timeout=timeout) as temp_session:
        async with temp_session.get(url) as resp:
            resp.raise_for_status()
            return await resp.json()


async def _discover_gemini_model(
    base_url: str,
    api_key: str,
    *,
    session: Any | None = None,
    http_get: HttpGetFn | None = None,
) -> str | None:
    """Query Gemini's models endpoint and pick a working Flash model supporting generateContent."""
    global _DISCOVERED_GEMINI_MODEL
    if _DISCOVERED_GEMINI_MODEL:
        return _DISCOVERED_GEMINI_MODEL

    list_url = f"{base_url.rstrip('/')}?key={api_key.strip()}"
    try:
        if http_get is not None:
            data = await http_get(list_url)
        else:
            data = await _default_get(list_url, session=session)
    except Exception as err:
        _LOGGER.warning("Unable to discover available Gemini models: %s", err)
        return None

    models = data.get("models") or []
    candidates: list[str] = []
    for entry in models:
        if not isinstance(entry, dict):
            continue
        methods = entry.get("supportedGenerationMethods") or []
        if "generateContent" not in methods:
            continue
        name = str(entry.get("name") or "").strip()
        if name.startswith("models/"):
            name = name[len("models/"):]
        low = name.lower()
        if "flash" not in low:
            continue
        if any(tok in low for tok in _EXCLUDED_MODEL_TOKENS):
            continue
        candidates.append(name)

    if not candidates:
        return None

    # Prefer gemini-flash-latest, then newer flash models
    chosen: str | None = None
    for preferred in ("gemini-flash-latest", "gemini-2.5-flash", "gemini-2.5-flash-lite"):
        if preferred in candidates:
            chosen = preferred
            break
    if chosen is None:
        candidates.sort(reverse=True)
        chosen = candidates[0]

    _DISCOVERED_GEMINI_MODEL = chosen
    _LOGGER.info("Auto-selected available Gemini model: %s", chosen)
    return chosen


def _is_not_found_error(err: Exception) -> bool:
    if getattr(err, "status", None) == 404:
        return True
    msg = str(err)
    return "404" in msg or "Not Found" in msg


async def extract_with_llm(
    email_msg: RawEmailMessage,
    *,
    ai_mode: str = AI_MODE_NONE,
    endpoint: str = "",
    model: str = "",
    api_key: str = "",
    raise_on_transient: bool = False,
    session: Any | None = None,
    http_post: HttpPostFn | None = None,
    http_get: HttpGetFn | None = None,
) -> EmailParseResult | None:
    """Tier 3: Optional AI fallback using local Ollama or Google Gemini API."""
    global _DISCOVERED_GEMINI_MODEL
    if ai_mode == AI_MODE_NONE or not ai_mode:
        return None

    prompt = _build_prompt(email_msg)
    headers = {"Content-Type": "application/json"}

    try:
        if ai_mode == AI_MODE_OLLAMA:
            url = (endpoint or DEFAULT_OLLAMA_ENDPOINT).strip()
            selected_model = (model or DEFAULT_OLLAMA_MODEL).strip()
            payload = {
                "model": selected_model,
                "prompt": prompt,
                "format": "json",
                "stream": False,
            }
            if http_post is not None:
                resp_data = await http_post(url, payload, headers)
            else:
                resp_data = await _default_post(url, payload, headers, session=session)
            raw_text = str(resp_data.get("response") or "")

        elif ai_mode == AI_MODE_GEMINI:
            if not api_key:
                _LOGGER.warning("Gemini AI fallback enabled, but no API key is configured")
                return None
            base_url = (endpoint or DEFAULT_GEMINI_ENDPOINT).rstrip("/")
            selected_model = (_DISCOVERED_GEMINI_MODEL or model or DEFAULT_GEMINI_MODEL).strip()
            payload = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "temperature": 0.1,
                },
            }

            async def _call_gemini(model_name: str) -> dict[str, Any]:
                req_url = f"{base_url}/{model_name}:generateContent?key={api_key.strip()}"
                if http_post is not None:
                    return await http_post(req_url, payload, headers)
                return await _default_post(req_url, payload, headers, session=session)

            try:
                resp_data = await _call_gemini(selected_model)
            except Exception as err:
                if not _is_not_found_error(err):
                    raise
                _LOGGER.warning(
                    "Gemini model '%s' returned 404; discovering an available Flash model",
                    selected_model,
                )
                _DISCOVERED_GEMINI_MODEL = None
                discovered = await _discover_gemini_model(
                    base_url,
                    api_key,
                    session=session,
                    http_get=http_get,
                )
                if not discovered or discovered == selected_model:
                    raise
                resp_data = await _call_gemini(discovered)

            candidates = resp_data.get("candidates") or []
            parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
            raw_text = str(parts[0].get("text") or "") if parts else ""
        else:
            return None
    except Exception as err:
        _LOGGER.warning("LLM extraction failed (%s): %s", ai_mode, err)
        if raise_on_transient and _is_transient_error(err):
            raise LlmTransientError(str(err), is_rate_limit=_is_rate_limit_error(err)) from err
        return None

    parsed_json = _extract_json_object(raw_text)
    if parsed_json is None:
        return None
    return _coerce_result(parsed_json, email_msg)
