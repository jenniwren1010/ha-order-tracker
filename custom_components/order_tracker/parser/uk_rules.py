"""Tier 2 parser: UK retailer, courier, date, and delivery-window rule engine."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import html
import re
from typing import Any

from ..const import (
    CARRIER_AMAZON,
    CARRIER_DHL,
    CARRIER_DPD,
    CARRIER_EVRI,
    CARRIER_FEDEX,
    CARRIER_INPOST,
    CARRIER_ROYAL_MAIL,
    CARRIER_UPS,
    CARRIER_YODEL,
    STATUS_CANCELLED,
    STATUS_DELAYED,
    STATUS_DELIVERED,
    STATUS_DISPATCHED,
    STATUS_IN_TRANSIT,
    STATUS_ORDERED,
    STATUS_OUT_FOR_DELIVERY,
)
from .models import (
    CustomRule,
    EmailParseResult,
    RawEmailMessage,
    build_tracking_url,
    is_bad_tracking_url,
    normalize_tracking_number,
    summarize_items,
)

# Month lookup for UK textual dates
_MONTHS: dict[str, int] = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

_WEEKDAY_RE = r"(?:mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:rs(?:day)?)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)"
_MONTH_RE = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"

# Patterns used to detect strong order/shipping intent
_ORDER_CUE_RE = re.compile(
    r"\b("
    r"order\s+(?:confirmation|confirmed|number|#|no\.?|placed|dispatched|shipped|update|receipt)|"
    r"your\s+order|thank\s+you\s+for\s+your\s+order|thanks\s+for\s+your\s+order|"
    r"dispatched|on\s+its\s+way|out\s+for\s+delivery|due\s+today|has\s+been\s+delivered|"
    r"your\s+parcel\s+(?:is|has|will)|delivery\s+(?:slot|window|update|confirmation)|"
    r"tracking\s+(?:number|code|id|reference)|parcel\s+reference|shipped"
    r")\b",
    re.I,
)

# Promotional / newsletter indicators
_PROMO_CUE_RE = re.compile(
    r"\b("
    r"unsubscribe|newsletter|exclusive\s+offer|promo\s+code|discount\s+code|"
    r"\d{1,2}%\s*off|flash\s+sale|winter\s+sale|summer\s+sale|black\s+friday|"
    r"limited\s+time\s+only|shop\s+now|deals\s+of\s+the\s+day|manage\s+preferences|"
    r"special\s+offer|clearance|don'?t\s+miss\s+out"
    r")\b",
    re.I,
)

# Retailer detection rules: (sender_regex, subject_or_body_regex, canonical_name)
_RETAILER_RULES: list[tuple[re.Pattern[str], re.Pattern[str] | None, str]] = [
    (re.compile(r"amazon\.co\.uk|amazon\.com", re.I), re.compile(r"amazon(?:\.co\.uk|\s+uk)", re.I), "Amazon UK"),
    (re.compile(r"ebay\.co\.uk|ebay\.com", re.I), re.compile(r"\bebay\b", re.I), "eBay UK"),
    (re.compile(r"etsy\.com", re.I), re.compile(r"\betsy\b", re.I), "Etsy"),
    (re.compile(r"johnlewis\.com", re.I), re.compile(r"john\s+lewis", re.I), "John Lewis"),
    (re.compile(r"boots\.com", re.I), re.compile(r"\bboots\b", re.I), "Boots"),
    (re.compile(r"argos\.co\.uk", re.I), re.compile(r"\bargos\b", re.I), "Argos"),
    (re.compile(r"currys\.co\.uk", re.I), re.compile(r"\bcurrys\b", re.I), "Currys"),
    (re.compile(r"marksandspencer\.com", re.I), re.compile(r"marks\s*&\s*spencer|m&s", re.I), "M&S"),
    (re.compile(r"next\.co\.uk", re.I), None, "Next"),
    (re.compile(r"asos\.com", re.I), re.compile(r"\basos\b", re.I), "ASOS"),
    (re.compile(r"screwfix\.com", re.I), re.compile(r"\bscrewfix\b", re.I), "Screwfix"),
    (re.compile(r"toolstation\.com", re.I), re.compile(r"\btoolstation\b", re.I), "Toolstation"),
    (re.compile(r"ikea\.com", re.I), re.compile(r"\bikea\b", re.I), "IKEA"),
    (re.compile(r"dunelm\.com", re.I), re.compile(r"\bdunelm\b", re.I), "Dunelm"),
]

# Courier detection rules: (regex, canonical_name)
_COURIER_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"royal\s*mail|royalmail\.com|parcelforce", re.I), CARRIER_ROYAL_MAIL),
    (re.compile(r"\bevri\b|evri\.com|\bhermes\b|myhermes", re.I), CARRIER_EVRI),
    (re.compile(r"\bdpd\b|dpd\.co\.uk|dpdlocal", re.I), CARRIER_DPD),
    (re.compile(r"\byodel\b|yodel\.co\.uk", re.I), CARRIER_YODEL),
    (re.compile(r"\bdhl\b|dhl\.com|dhlparcel", re.I), CARRIER_DHL),
    (re.compile(r"\bups\b|ups\.com", re.I), CARRIER_UPS),
    (re.compile(r"\bfedex\b|fedex\.com", re.I), CARRIER_FEDEX),
    (re.compile(r"\binpost\b|inpost\.co\.uk", re.I), CARRIER_INPOST),
    (re.compile(r"amazon\s*logistics|amzl", re.I), CARRIER_AMAZON),
]

# Carrier-specific tracking number patterns
_TRACKING_PATTERNS: dict[str, list[re.Pattern[str]]] = {
    CARRIER_ROYAL_MAIL: [
        re.compile(r"\b([A-Z]{2}\d{9}GB)\b"),
        re.compile(r"(?:tracking\s*(?:number|no\.?|code|ref(?:erence)?)[:\s#]*)([A-Z0-9]{11,22})\b", re.I),
    ],
    CARRIER_EVRI: [
        re.compile(r"(?:tracking\s*(?:number|no\.?|code|id)|parcel\s*(?:number|id))[:\s#]*([A-Z0-9]{12,20})\b", re.I),
        re.compile(r"\b([A-Z]\d{2}[A-Z0-9]{11,15}|\d{16})\b"),
    ],
    CARRIER_DPD: [
        re.compile(r"(?:parcel\s*(?:number|no\.?|reference)|tracking\s*(?:number|no\.?|ref))[:\s#]*(\d{10,14})\b", re.I),
    ],
    CARRIER_YODEL: [
        re.compile(r"(?:tracking\s*(?:number|no\.?)|parcel\s*id)[:\s#]*(JD\d{14,18}|[A-Z0-9]{12,20})\b", re.I),
    ],
    CARRIER_DHL: [
        re.compile(r"(?:waybill|tracking\s*(?:number|no\.?)|shipment\s*number)[:\s#]*([A-Z0-9]{10,20})\b", re.I),
    ],
    CARRIER_UPS: [
        re.compile(r"\b(1Z[A-Z0-9]{16})\b"),
    ],
    CARRIER_FEDEX: [
        re.compile(r"(?:tracking\s*(?:number|no\.?))[:\s#]*(\d{12,15})\b", re.I),
    ],
    CARRIER_INPOST: [
        re.compile(r"(?:tracking\s*(?:number|no\.?)|parcel\s*code)[:\s#]*([A-Z0-9]{10,24})\b", re.I),
    ],
    CARRIER_AMAZON: [
        re.compile(r"\b(UK\d{10,14}|TBC\d{10,14})\b"),
    ],
}

_GENERIC_TRACKING_RE = re.compile(
    r"(?:tracking\s*(?:number|no\.?|code|id|ref(?:erence)?)|parcel\s*(?:number|reference))[:\s#]*([A-Z0-9][A-Z0-9\-]{7,24})\b",
    re.I,
)

# Order number patterns
_ORDER_NUMBER_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\b(\d{3}-\d{7}-\d{7})\b"),  # Amazon UK format
    re.compile(r"\b(\d{2}-\d{5}-\d{5})\b"),  # eBay UK format
    re.compile(
        r"(?:order\s*(?:number|no\.?|id|ref(?:erence)?)|order\s*#)[:\s#]*([A-Z0-9][A-Z0-9\-]{3,24})\b",
        re.I,
    ),
    re.compile(r"#([A-Z]{0,3}\d{4,12})\b"),
]

# Tracking link extraction from HTML/plain text
_TRACKING_URL_RE = re.compile(
    r"https?://[^\s\"'<>]*(?:track(?:ing)?|parcel|shipment|delivery-status)[^\s\"'<>]*",
    re.I,
)
_ANCHOR_RE = re.compile(
    r"<a\b[^>]*\bhref\s*=\s*[\"']?(https?://[^\"'\s>]+)[\"']?[^>]*>(.*?)</a>",
    re.I | re.S,
)
_TRACK_ANCHOR_TEXT_RE = re.compile(
    r"\b(?:track\s*(?:your\s*)?(?:package|parcel|order|item|delivery|shipment)|check\s+status|follow\s+progress)\b",
    re.I,
)

# Status detection ordered from strongest/most specific
_STATUS_RULES: list[tuple[str, re.Pattern[str]]] = [
    (STATUS_CANCELLED, re.compile(r"\b(order\s+(?:has\s+been\s+)?cancel+ed|cancel+ation\s+confirmed|refund\s+issued)\b", re.I)),
    (STATUS_DELIVERED, re.compile(r"\b(has\s+been\s+delivered|was\s+delivered|we(?:'ve| have)\s+delivered|parcel\s+delivered|delivered\s+to\s+your|delivered\s+today\s+at)\b", re.I)),
    (STATUS_OUT_FOR_DELIVERY, re.compile(r"\b(out\s+for\s+delivery|due\s+(?:to\s+be\s+delivered\s+)?today|arriving\s+today|will\s+(?:be\s+)?deliver(?:ed)?\s+today|delivering\s+(?:your\s+parcel\s+)?today|be\s+with\s+you\s+today)\b", re.I)),
    (STATUS_DELAYED, re.compile(r"\b(delayed|running\s+late|delivery\s+delay|unable\s+to\s+deliver|rescheduled)\b", re.I)),
    (STATUS_DISPATCHED, re.compile(r"\b(dispatched|has\s+shipped|on\s+its\s+way|left\s+our\s+warehouse|ready\s+for\s+dispatch|posted\s+with|has\s+been\s+posted)\b", re.I)),
    (STATUS_IN_TRANSIT, re.compile(r"\b(in\s+transit|at\s+(?:our|the)\s+(?:depot|hub|sorting|mail\s+centre)|received\s+your\s+parcel|we(?:'ve| have)\s+got\s+your\s+parcel|with\s+(?:its|the|our)\s+courier|handed\s+(?:over\s+)?to\s+(?:the\s+)?courier|arriving\s+(?:tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday|\d))\b", re.I)),
    (STATUS_ORDERED, re.compile(r"\b(order\s+(?:confirmation|confirmed|placed)|thank\s+you\s+for\s+your\s+order|thanks\s+for\s+your\s+order|order\s+received)\b", re.I)),
]


def strip_html_to_text(raw_html: str) -> str:
    """Convert HTML into clean readable plain text without external libraries."""
    if not raw_html:
        return ""
    text = re.sub(r"<(script|style|head)[^>]*>.*?</\1>", " ", raw_html, flags=re.I | re.S)
    text = re.sub(r"<(br|p|div|tr|li|h[1-6])[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def _resolve_year_for_month_day(month: int, day: int, ref_date: date, explicit_year: int | None) -> date | None:
    if explicit_year is not None:
        if explicit_year < 100:
            explicit_year += 2000
        try:
            return date(explicit_year, month, day)
        except ValueError:
            return None
    try:
        candidate = date(ref_date.year, month, day)
    except ValueError:
        return None
    # Handle December -> January year rollover
    if (ref_date - candidate).days > 60:
        try:
            candidate = date(ref_date.year + 1, month, day)
        except ValueError:
            return None
    return candidate


def _extract_date_from_snippet(snippet: str, ref_date: date) -> str | None:
    low = snippet.lower()

    if re.search(r"\btomorrow\b", low):
        return (ref_date + timedelta(days=1)).isoformat()
    if re.search(r"\btoday\b", low):
        return ref_date.isoformat()

    # Numeric UK date: DD/MM/YYYY or DD/MM/YY
    m_num = re.search(r"\b(\d{1,2})[/\-](\d{1,2})[/\-](\d{2,4})\b", snippet)
    if m_num:
        d, mo, y = int(m_num.group(1)), int(m_num.group(2)), int(m_num.group(3))
        resolved = _resolve_year_for_month_day(mo, d, ref_date, y)
        if resolved:
            return resolved.isoformat()

    # Textual UK date: [Weekday] DD[st/nd/rd/th] Month [YYYY]
    m_txt = re.search(
        rf"(?:{_WEEKDAY_RE}[,\s]+)?\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_RE})(?:[,\s]+(\d{{4}}))?\b",
        snippet,
        re.I,
    )
    if m_txt:
        d = int(m_txt.group(1))
        mo = _MONTHS[m_txt.group(2).lower()]
        y = int(m_txt.group(3)) if m_txt.group(3) else None
        resolved = _resolve_year_for_month_day(mo, d, ref_date, y)
        if resolved:
            return resolved.isoformat()

    # Alternate textual date: Month DD, YYYY
    m_alt = re.search(
        rf"\b({_MONTH_RE})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:[,\s]+(\d{{4}}))?\b",
        snippet,
        re.I,
    )
    if m_alt:
        mo = _MONTHS[m_alt.group(1).lower()]
        d = int(m_alt.group(2))
        y = int(m_alt.group(3)) if m_alt.group(3) else None
        resolved = _resolve_year_for_month_day(mo, d, ref_date, y)
        if resolved:
            return resolved.isoformat()

    return None


def parse_uk_date(text: str, reference_dt: datetime) -> str | None:
    """Extract a UK-formatted expected delivery date relative to reference_dt."""
    ref_date = reference_dt.date()

    # Prefer dates near explicit delivery cues
    cue_pattern = re.compile(
        r"\b(?:arriving|estimated\s+delivery|expected(?:\s+(?:delivery|by|arrival|on))?|"
        r"delivery\s+is\s+(?:due|expected|estimated|scheduled)|"
        r"due(?:\s+(?:for\s+delivery|by|to\s+arrive|on))?|"
        r"deliver(?:ed|y)\s+(?:on|by|date|between)|"
        r"will\s+arrive|delivery\s+estimated)[:\s]+([^\n.]{3,70})",
        re.I,
    )
    for m in cue_pattern.finditer(text):
        found = _extract_date_from_snippet(m.group(1), ref_date)
        if found:
            return found

    # Special subject/phrase patterns like "due today" / "arriving tomorrow"
    if re.search(r"\b(?:due|arriving|out\s+for\s+delivery)\s+today\b", text, re.I):
        return ref_date.isoformat()
    if re.search(r"\b(?:due|arriving|deliver(?:ed|ing)?)\s+tomorrow\b", text, re.I):
        return (ref_date + timedelta(days=1)).isoformat()

    # Fallback: "Tomorrow between 10:00 and 11:00"
    if re.search(r"\btomorrow\s+between\s+\d{1,2}[:.]\d{2}\b", text, re.I):
        return (ref_date + timedelta(days=1)).isoformat()

    return None


def _to_24h(hour: int, minute: int, meridiem: str | None) -> str | None:
    if meridiem:
        mer = meridiem.lower()
        if mer == "pm" and hour < 12:
            hour += 12
        elif mer == "am" and hour == 12:
            hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return f"{hour:02d}:{minute:02d}"


def parse_delivery_window(text: str) -> str | None:
    """Extract a delivery time slot like '11:00–12:00' from UK courier text."""
    # e.g. "between 11:00 and 12:00" or "between 10:30 and 11:30"
    m_between = re.search(
        r"\bbetween\s+(\d{1,2})[:.](\d{2})\s*(am|pm)?\s*(?:and|to|[-–—])\s*(\d{1,2})[:.](\d{2})\s*(am|pm)?\b",
        text,
        re.I,
    )
    if m_between:
        start = _to_24h(int(m_between.group(1)), int(m_between.group(2)), m_between.group(3))
        end = _to_24h(int(m_between.group(4)), int(m_between.group(5)), m_between.group(6))
        if start and end:
            return f"{start}–{end}"

    # e.g. "11:00–12:00" or "11:00 - 12:00"
    m_range = re.search(
        r"\b(\d{1,2}):(\d{2})\s*[-–—]\s*(\d{1,2}):(\d{2})\b",
        text,
    )
    if m_range:
        start = _to_24h(int(m_range.group(1)), int(m_range.group(2)), None)
        end = _to_24h(int(m_range.group(3)), int(m_range.group(4)), None)
        if start and end:
            return f"{start}–{end}"

    # e.g. "10am to 11am" or "between 10am and 12pm"
    m_ampm = re.search(
        r"\b(?:between\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\s*(?:and|to|[-–—])\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b",
        text,
        re.I,
    )
    if m_ampm:
        start = _to_24h(int(m_ampm.group(1)), int(m_ampm.group(2) or 0), m_ampm.group(3))
        end = _to_24h(int(m_ampm.group(4)), int(m_ampm.group(5) or 0), m_ampm.group(6))
        if start and end:
            return f"{start}–{end}"

    return None


def _detect_carrier(sender: str, subject: str, body: str) -> str | None:
    # Check sender & subject first (most reliable)
    header_text = f"{sender}\n{subject}"
    for pattern, canonical in _COURIER_RULES:
        if pattern.search(header_text):
            return canonical
    for pattern, canonical in _COURIER_RULES:
        if pattern.search(body):
            return canonical
    return None


_SKIP_RETAILER_WORDS = {
    "royal mail", "evri", "dpd", "yodel", "dhl", "ups", "fedex", "inpost",
    "amazon logistics", "tracked", "express", "latest", "recent", "new",
    "online", "next", "today", "special", "local", "royal", "first", "second",
    "signed", "standard", "priority", "delivery", "parcel", "order", "item",
    "your", "our", "the", "this", "that", "no-reply", "noreply", "orders",
}


def _clean_retailer_candidate(raw: str | None) -> str | None:
    if not raw:
        return None
    candidate = re.sub(r"\s+", " ", raw).strip().rstrip(".,;:-")
    if len(candidate) < 2 or len(candidate) > 40:
        return None
    for _sender_re, text_re, name in _RETAILER_RULES:
        if text_re and text_re.search(candidate):
            return name
    low = candidate.lower()
    if low in _SKIP_RETAILER_WORDS:
        return None
    # Reject single generic adjectives that aren't shop names
    words = low.split()
    if len(words) == 1 and words[0] in _SKIP_RETAILER_WORDS:
        return None
    return candidate


def _detect_retailer(sender: str, subject: str, body: str, carrier: str | None) -> str | None:
    combined = f"{subject}\n{body}"

    # 1. Explicit UK courier sender clues ("Sender: Cotswold Tea Co.", "Sent by: ...", "on behalf of ...")
    clue_patterns = [
        re.compile(
            r"\b(?i:sent\s+by|sender|dispatched\s+by|shipped\s+by|merchant|retailer)\s*[:\-]\s*([A-Z][A-Za-z0-9&'’\-. ]{1,38}?)(?=\s+(?i:is|has|will|using|via|with)\b|[,\n!]|$)",
        ),
        re.compile(
            r"\b(?:on\s+behalf\s+of|brought\s+to\s+you\s+by|parcel\s+sent\s+by)\s+([A-Z][A-Za-z0-9&'’\-. ]{1,38}?)(?=\s+(?:is|has|will|arriving|today|tomorrow|due|was|can|with|via)\b|[.,!\n](?!\w)|$)",
            re.I,
        ),
        re.compile(
            r"\b(?:[Yy]our|[Aa])\s+(?:order|parcel|delivery)\s+(?:from|with)\s+([A-Z][A-Za-z0-9&'’\-. ]{1,36}?)(?=\s+(?:is|has|will|arriving|today|tomorrow|due|was|can)\b|[.,!\n](?!\w)|$)",
        ),
        re.compile(
            r"\b[Yy]our\s+([A-Z][A-Za-z0-9&'’\-]+(?:\s+[A-Z][A-Za-z0-9&'’\-]+){0,2})\s+(?:parcel|order|delivery)\b",
        ),
    ]
    for pat in clue_patterns:
        for m in pat.finditer(combined):
            cleaned = _clean_retailer_candidate(m.group(1))
            if cleaned:
                return cleaned

    # 2. Known UK retailer domain / brand patterns
    for sender_re, text_re, name in _RETAILER_RULES:
        if sender_re.search(sender):
            return name
    for _sender_re, text_re, name in _RETAILER_RULES:
        if text_re and text_re.search(subject):
            return name
    for _sender_re, text_re, name in _RETAILER_RULES:
        if text_re and text_re.search(body):
            return name

    # 3. Sender display name (skip pure courier names if no merchant found)
    m_display = re.match(r'^"?([^"<@]+)"?\s*<', sender or "")
    if m_display:
        display = m_display.group(1).strip()
        display = re.sub(r"\s+(?:orders?|noreply|no-reply|notifications?|updates?|uk)$", "", display, flags=re.I).strip()
        if display and display.lower() not in ("no-reply", "noreply", "orders"):
            return display

    # 4. Fallback to courier name if courier-only email
    return carrier


def _extract_tracking_number(text: str, carrier: str | None) -> str | None:
    if carrier and carrier in _TRACKING_PATTERNS:
        for pat in _TRACKING_PATTERNS[carrier]:
            m = pat.search(text)
            if m:
                val = m.group(1).strip().rstrip(".")
                if len(val) >= 8 and not val.isalpha():
                    return val
    m_gen = _GENERIC_TRACKING_RE.search(text)
    if m_gen:
        val = m_gen.group(1).strip().rstrip(".")
        if len(val) >= 8 and not val.isalpha():
            return val
    return None


def _extract_order_number(subject: str, body: str) -> str | None:
    combined = f"{subject}\n{body}"
    for pat in _ORDER_NUMBER_PATTERNS:
        m = pat.search(combined)
        if m:
            val = m.group(1).strip().rstrip(".")
            if len(val) >= 4 and any(ch.isdigit() for ch in val):
                return val
    return None


def _extract_tracking_url(text: str, html_body: str, carrier: str | None, tracking_number: str | None) -> str | None:
    direct_url = build_tracking_url(carrier, tracking_number)
    norm_trk = normalize_tracking_number(tracking_number)

    anchors: list[tuple[str, str]] = []
    if html_body:
        for m in _ANCHOR_RE.finditer(html_body):
            href = html.unescape(m.group(1)).strip().rstrip(").,;\"'")
            if is_bad_tracking_url(href):
                continue
            label = strip_html_to_text(m.group(2))
            anchors.append((href, label))

    # 1. If we have a tracking number, prefer an email link that embeds it, else the direct carrier URL
    if norm_trk:
        for href, _label in anchors:
            if norm_trk in href.upper():
                return href
        if text:
            for m in _TRACKING_URL_RE.finditer(text):
                url = html.unescape(m.group(0)).rstrip(").,;\"'")
                if not is_bad_tracking_url(url) and norm_trk in url.upper():
                    return url
        if direct_url:
            return direct_url

    # 2. Explicit "Track package" / "Track order" button anchor in HTML
    for href, label in anchors:
        if _TRACK_ANCHOR_TEXT_RE.search(label):
            return href

    # 3. Anchor hrefs matching tracking URL keywords (ignoring <img src> pixels)
    for href, _label in anchors:
        if _TRACKING_URL_RE.match(href):
            return href

    # 4. Plain-text tracking URLs
    if text:
        for m in _TRACKING_URL_RE.finditer(text):
            url = html.unescape(m.group(0)).rstrip(").,;\"'")
            if not is_bad_tracking_url(url):
                return url

    return direct_url


def _extract_items(subject: str, body: str) -> list[str]:
    items: list[str] = []

    # Explicit "Item: ..." / "Items: ..." / "Ordered item: ..." lines on the same line
    for m in re.finditer(
        r"^(?:item|items|product|ordered\s+item|item\s+ordered)s?[ \t]*[:\-][ \t]*([^\n]+)$",
        body,
        re.I | re.M,
    ):
        line = m.group(1).strip()
        if line and len(line) > 2:
            items.append(line)

    # Quantity x Item Name lines (common in UK confirmations)
    if not items:
        for m in re.finditer(r"^\s*\d+\s*[x×]\s+(.+?)(?:\s+£\d+(?:\.\d{2})?)?\s*$", body, re.M):
            name = m.group(1).strip()
            if name and len(name) > 2:
                items.append(name)

    # Amazon-style quoted item in subject: `Dispatched: "Anker USB-C Cable..."`
    if not items:
        m_subj = re.search(r"[:\-]\s*[\"“]([^\"”]{3,80})[\"”]", subject)
        if m_subj:
            items.append(m_subj.group(1).strip())

    # Amazon-style "Your order of <item>"
    if not items:
        m_of = re.search(r"\byour\s+order\s+of\s+([^\n.!]{3,80})", f"{subject}\n{body}", re.I)
        if m_of:
            items.append(m_of.group(1).strip())

    return items


def _detect_status(subject: str, body: str) -> str | None:
    # Subject carries highest signal
    for status, pat in _STATUS_RULES:
        if pat.search(subject):
            return status
    # Strip common future/conditional boilerplate ("once your items have dispatched", "when it ships")
    cleaned_body = re.sub(
        r"\b(?:once|when|before|as\s+soon\s+as|until)\s+[^.!?\n]{0,60}\b(?:dispatched|shipped|delivered)\b",
        " ",
        body,
        flags=re.I,
    )
    for status, pat in _STATUS_RULES:
        if pat.search(cleaned_body):
            return status
    return None


def _is_promotional_noise(subject: str, body: str) -> bool:
    combined = f"{subject}\n{body}"
    has_promo = bool(_PROMO_CUE_RE.search(combined))
    if not has_promo:
        return False
    # Check if there is a genuine order/shipping/tracking cue overriding the promo footer
    strong_order_cue = re.search(
        r"\b(order\s*(?:number|no\.?|#|confirmed|confirmation|dispatched|shipped)|"
        r"out\s+for\s+delivery|due\s+today|has\s+been\s+delivered|tracking\s*(?:number|code|id)|"
        r"\d{3}-\d{7}-\d{7})\b",
        combined,
        re.I,
    )
    return not bool(strong_order_cue)


def parse_order_total(text: str) -> str | None:
    """Extract a UK order total (e.g. '£20.49') from email text."""
    if not text:
        return None
    patterns = [
        re.compile(
            r"\b(?:order\s+total|grand\s+total|total\s+(?:paid|charged|cost|amount|to\s+pay|price)|amount\s+(?:paid|charged)|total)\b"
            r"[^\n£€$0-9]{0,20}(?:(£|€|\$|GBP|EUR|USD)\s*)(\d{1,3}(?:,\d{3})*(?:\.\d{2})?)",
            re.I,
        ),
        re.compile(
            r"\b(?:order\s+total|grand\s+total|total\s+paid)\b[^\n£€$]{0,12}(\d{1,3}(?:,\d{3})*\.\d{2})\s*(GBP|EUR|USD)\b",
            re.I,
        ),
    ]
    for pat in patterns:
        m = pat.search(text)
        if not m:
            continue
        g1, g2 = m.group(1).strip(), m.group(2).strip()
        if g1.upper() in ("GBP", "EUR", "USD", "£", "€", "$"):
            sym, amt = g1, g2
        else:
            amt, sym = g1, g2
        try:
            val = float(amt.replace(",", ""))
        except ValueError:
            continue
        if val <= 0 or val > 100000:
            continue
        sym_up = sym.upper()
        prefix = "£" if sym_up in ("£", "GBP") else ("€" if sym_up in ("€", "EUR") else "$")
        return f"{prefix}{val:,.2f}"
    return None


def parse_uk_rules(
    email_msg: RawEmailMessage,
    custom_rules: list[CustomRule] | None = None,
) -> EmailParseResult | None:
    """Tier 2: Extract order info using UK courier, retailer, and custom keyword rules."""
    plain_body = email_msg.text_body or strip_html_to_text(email_msg.html_body)
    combined = f"{email_msg.subject}\n{plain_body}"

    # Check user-defined custom rules first
    matched_custom: CustomRule | None = None
    for rule in custom_rules or []:
        if rule.matches(email_msg.sender, email_msg.subject):
            matched_custom = rule
            break

    # Reject promotional/newsletter emails unless a custom rule explicitly matched
    if matched_custom is None and _is_promotional_noise(email_msg.subject, plain_body):
        return None

    carrier = _detect_carrier(email_msg.sender, email_msg.subject, plain_body)
    order_number = _extract_order_number(email_msg.subject, plain_body)
    tracking_number = _extract_tracking_number(combined, carrier)
    status = _detect_status(email_msg.subject, plain_body)

    if matched_custom is None:
        has_order_cue = bool(_ORDER_CUE_RE.search(combined))
        if not has_order_cue and not order_number and not tracking_number:
            return None

    retailer = (
        (matched_custom.retailer if matched_custom and matched_custom.retailer else None)
        or _detect_retailer(email_msg.sender, email_msg.subject, plain_body, carrier)
        or "Unknown Retailer"
    )

    if status is None:
        if matched_custom:
            status = matched_custom.default_status
        elif tracking_number:
            status = STATUS_DISPATCHED
        else:
            status = STATUS_ORDERED

    expected_date = parse_uk_date(combined, email_msg.datetime)
    delivery_window = parse_delivery_window(combined)
    tracking_url = _extract_tracking_url(combined, email_msg.html_body, carrier, tracking_number)
    items = _extract_items(email_msg.subject, plain_body)
    order_total = parse_order_total(plain_body)

    # Confidence scoring
    confidence = 0.45
    if retailer and retailer != "Unknown Retailer":
        confidence += 0.15
    if order_number or tracking_number:
        confidence += 0.15
    if carrier:
        confidence += 0.1
    if expected_date:
        confidence += 0.1
    if items:
        confidence += 0.05
    if matched_custom:
        confidence = max(confidence, 0.8)

    return EmailParseResult(
        retailer=retailer,
        items_summary=summarize_items(items),
        order_number=order_number,
        status=status,
        expected_delivery_date=expected_date,
        delivery_window=delivery_window,
        carrier=carrier,
        tracking_number=tracking_number,
        tracking_url=tracking_url,
        order_total=order_total,
        source_email_date=email_msg.date,
        confidence=round(min(confidence, 0.95), 2),
    )
