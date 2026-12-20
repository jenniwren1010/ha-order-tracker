"""Three-tier order email extraction pipeline."""

from __future__ import annotations

from typing import Any

from ..const import AI_MODE_NONE, KNOWN_CARRIERS
from .llm_extractor import HttpGetFn, HttpPostFn, LlmTransientError, extract_with_llm
from .models import (
    CustomRule,
    EmailParseResult,
    RawEmailMessage,
    parse_custom_rules,
    parse_eml_bytes,
    parse_ignored_senders,
)
from .schema_org import parse_schema_org
from .uk_rules import parse_uk_rules

LLM_CONFIDENCE_THRESHOLD = 0.75


def _merge_enrichment(primary: EmailParseResult, secondary: EmailParseResult | None) -> EmailParseResult:
    """Fill missing fields on a Tier 1 result using Tier 2 details."""
    if secondary is None:
        return primary
    if not primary.expected_delivery_date and secondary.expected_delivery_date:
        primary.expected_delivery_date = secondary.expected_delivery_date
    if not primary.delivery_window and secondary.delivery_window:
        primary.delivery_window = secondary.delivery_window
    if not primary.carrier and secondary.carrier:
        primary.carrier = secondary.carrier
    if not primary.tracking_number and secondary.tracking_number:
        primary.tracking_number = secondary.tracking_number
    if not primary.tracking_url and secondary.tracking_url:
        primary.tracking_url = secondary.tracking_url
    if not primary.order_number and secondary.order_number:
        primary.order_number = secondary.order_number
    if not primary.order_total and secondary.order_total:
        primary.order_total = secondary.order_total
    if primary.items_summary == "Order items" and secondary.items_summary != "Order items":
        primary.items_summary = secondary.items_summary
    return primary


def _needs_llm_fallback(result: EmailParseResult | None) -> bool:
    if result is None:
        return True
    if result.confidence < LLM_CONFIDENCE_THRESHOLD:
        return True
    if not result.retailer or result.retailer == "Unknown Retailer" or result.retailer in KNOWN_CARRIERS:
        return True
    if not result.items_summary or result.items_summary == "Order items":
        return True
    if not result.expected_delivery_date and result.status not in ("delivered", "cancelled"):
        return True
    return False


async def parse_email(
    email_msg: RawEmailMessage,
    *,
    ai_mode: str = AI_MODE_NONE,
    ai_endpoint: str = "",
    ai_model: str = "",
    ai_api_key: str = "",
    ignored_senders: str | list[str] | None = None,
    custom_rules: str | list[CustomRule] | None = None,
    self_email: str = "",
    allow_llm: bool = True,
    meta: dict[str, Any] | None = None,
    session: Any | None = None,
    http_post: HttpPostFn | None = None,
    http_get: HttpGetFn | None = None,
) -> EmailParseResult | None:
    """Run the 3-tier extraction pipeline on a RawEmailMessage."""
    if meta is not None:
        meta.setdefault("llm_needed", False)
        meta.setdefault("llm_called", False)
        meta.setdefault("llm_deferred", False)
        meta.setdefault("llm_transient_error", False)

    # Ignored sender check
    sender_low = (email_msg.sender or "").lower()
    for pattern in parse_ignored_senders(ignored_senders):
        if pattern in sender_low:
            return None

    parsed_rules = parse_custom_rules(custom_rules)

    # Tier 1: Schema.org JSON-LD / Microdata
    tier1 = parse_schema_org(email_msg)
    # Tier 2: UK courier & retailer rule engine
    tier2 = parse_uk_rules(email_msg, custom_rules=parsed_rules)

    best: EmailParseResult | None = None
    if tier1 is not None:
        best = _merge_enrichment(tier1, tier2)
    elif tier2 is not None:
        best = tier2

    # Drop self-sent emails unless an explicit order number or tracking number matched
    self_low = (self_email or "").strip().lower()
    if self_low and self_low in sender_low:
        if best is None or (not best.order_number and not best.tracking_number):
            return None

    # Tier 3: Optional AI fallback when configured and confidence/fields are insufficient
    if ai_mode and ai_mode != AI_MODE_NONE and _needs_llm_fallback(best):
        if meta is not None:
            meta["llm_needed"] = True
        if not allow_llm:
            if meta is not None:
                meta["llm_deferred"] = True
            return best

        if meta is not None:
            meta["llm_called"] = True
        try:
            tier3 = await extract_with_llm(
                email_msg,
                ai_mode=ai_mode,
                endpoint=ai_endpoint,
                model=ai_model,
                api_key=ai_api_key,
                raise_on_transient=True,
                session=session,
                http_post=http_post,
                http_get=http_get,
            )
        except LlmTransientError as err:
            if meta is not None:
                meta["llm_deferred"] = True
                meta["llm_transient_error"] = True
                meta["llm_rate_limited"] = err.is_rate_limit
            return best

        if tier3 is not None:
            if best is None or tier3.confidence >= best.confidence:
                best = _merge_enrichment(tier3, best)
            else:
                best = _merge_enrichment(best, tier3)

    return best


__all__ = [
    "EmailParseResult",
    "RawEmailMessage",
    "CustomRule",
    "parse_email",
    "parse_eml_bytes",
    "parse_schema_org",
    "parse_uk_rules",
    "extract_with_llm",
]
