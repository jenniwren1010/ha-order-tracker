"""Normalized data models for emails, parse results, orders, and custom rules."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from email import message_from_bytes, policy
from email.utils import parsedate_to_datetime
import html as _html
import re
from typing import Any
from urllib.parse import quote, urlparse
import uuid

from ..const import (
    ALL_STATUSES,
    CARRIER_TRACKING_URLS,
    MAX_EMAIL_SNIPPET_CHARS,
    STATUS_ORDERED,
)


def utc_now_iso() -> str:
    """Return current UTC timestamp as an ISO 8601 string."""
    return datetime.now(timezone.utc).isoformat()


def normalize_retailer(name: str | None) -> str:
    """Normalize a retailer name for deduplication matching."""
    if not name:
        return ""
    cleaned = re.sub(r"\b(ltd|limited|plc|inc|co\.?\s*uk|uk\s+ltd)\b", "", name, flags=re.I)
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned.lower()).strip()
    return cleaned


def normalize_order_number(order_number: str | None) -> str:
    """Normalize an order number for deduplication matching."""
    if not order_number:
        return ""
    return re.sub(r"[\s#]+", "", order_number.strip()).upper()


def normalize_tracking_number(tracking_number: str | None) -> str:
    """Normalize a tracking number for deduplication matching."""
    if not tracking_number:
        return ""
    return re.sub(r"[\s\-]+", "", tracking_number.strip()).upper()


_BAD_TRACKING_URL_RE = re.compile(
    r"(?:"
    r"ebayadservices\.com|marketingtracking|/impression\b|"
    r"doubleclick\.net|google-analytics\.com|googletagmanager\.com|"
    r"unsubscribe|pixel|beacon|open\.email|mailto:|"
    r"\.(?:gif|png|jpe?g|svg|webp|ico|css|js)(?:\?|$)"
    r")",
    re.I,
)


def is_bad_tracking_url(url: str | None) -> bool:
    """Return True if a URL is a tracking pixel, ad/analytics link, or bare homepage."""
    if not url or not isinstance(url, str):
        return True
    cleaned = url.strip()
    if not cleaned.lower().startswith(("http://", "https://")):
        return True
    if _BAD_TRACKING_URL_RE.search(cleaned):
        return True
    parsed = urlparse(cleaned)
    if parsed.path.strip("/") == "" and not parsed.query and not parsed.fragment:
        return True
    return False


def build_tracking_url(carrier: str | None, tracking_number: str | None) -> str | None:
    """Construct a UK carrier tracking URL when a template exists."""
    if not carrier or not tracking_number:
        return None
    template = CARRIER_TRACKING_URLS.get(carrier)
    if not template:
        return None
    cleaned = normalize_tracking_number(tracking_number)
    if not cleaned:
        return None
    return template.format(tracking=quote(cleaned, safe=""))


def summarize_items(items: list[str]) -> str:
    """Return a short human-readable summary for a list of item names."""
    cleaned: list[str] = []
    for raw in items:
        item = re.sub(r"\s+", " ", (raw or "").strip())
        if not item:
            continue
        if len(item) > 55:
            item = item[:52].rstrip() + "..."
        if item not in cleaned:
            cleaned.append(item)
    if not cleaned:
        return "Order items"
    if len(cleaned) == 1:
        return cleaned[0]
    return f"{cleaned[0]} + {len(cleaned) - 1} more"


def parse_email_datetime(date_header: str | None) -> datetime:
    """Parse an RFC 2822 email Date header into a timezone-aware datetime."""
    if date_header:
        try:
            dt = parsedate_to_datetime(date_header)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except (TypeError, ValueError, IndexError):
            pass
    return datetime.now(timezone.utc)


def coerce_iso_datetime(value: str | datetime | None) -> str:
    """Convert a datetime or string to an ISO 8601 UTC string."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.isoformat()
        except ValueError:
            return parse_email_datetime(text).isoformat()
    return utc_now_iso()


@dataclass
class RawEmailMessage:
    """Extracted representation of a raw email message."""

    uid: str
    message_id: str
    sender: str
    subject: str
    date: str  # ISO 8601 datetime string
    text_body: str
    html_body: str

    @property
    def datetime(self) -> datetime:
        """Return message date as a timezone-aware datetime."""
        try:
            dt = datetime.fromisoformat(self.date.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            return datetime.now(timezone.utc)

    @property
    def dedup_key(self) -> str:
        """Stable identifier for processed-email deduplication."""
        if self.message_id:
            return self.message_id.strip()
        return f"uid:{self.uid}"


def parse_eml_bytes(raw_bytes: bytes, uid: str = "") -> RawEmailMessage:
    """Parse raw RFC 822 / .eml bytes into a RawEmailMessage."""
    msg = message_from_bytes(raw_bytes, policy=policy.default)
    message_id = str(msg.get("Message-ID", "") or "").strip()
    sender = str(msg.get("From", "") or "").strip()
    subject = str(msg.get("Subject", "") or "").strip()
    date_header = str(msg.get("Date", "") or "").strip()
    dt = parse_email_datetime(date_header)

    text_parts: list[str] = []
    html_parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            disposition = str(part.get_content_disposition() or "").lower()
            if disposition == "attachment":
                continue
            ctype = part.get_content_type()
            if ctype not in ("text/plain", "text/html"):
                continue
            try:
                content = part.get_content()
            except (LookupError, UnicodeDecodeError):
                payload = part.get_payload(decode=True) or b""
                content = payload.decode("utf-8", errors="replace")
            if isinstance(content, bytes):
                content = content.decode("utf-8", errors="replace")
            if ctype == "text/plain":
                text_parts.append(content)
            else:
                html_parts.append(content)
    else:
        ctype = msg.get_content_type()
        try:
            content = msg.get_content()
        except (LookupError, UnicodeDecodeError):
            payload = msg.get_payload(decode=True) or b""
            content = payload.decode("utf-8", errors="replace")
        if isinstance(content, bytes):
            content = content.decode("utf-8", errors="replace")
        if ctype == "text/html":
            html_parts.append(content)
        else:
            text_parts.append(content)

    return RawEmailMessage(
        uid=str(uid),
        message_id=message_id,
        sender=sender,
        subject=subject,
        date=dt.isoformat(),
        text_body="\n".join(text_parts).strip(),
        html_body="\n".join(html_parts).strip(),
    )


@dataclass
class CustomRule:
    """User-defined keyword rule configured in Options Flow."""

    sender_contains: str = ""
    subject_contains: str = ""
    retailer: str = ""
    default_status: str = STATUS_ORDERED

    def matches(self, sender: str, subject: str) -> bool:
        """Return True if this rule matches the sender and/or subject."""
        s_low = (sender or "").lower()
        subj_low = (subject or "").lower()
        has_cond = False
        if self.sender_contains:
            has_cond = True
            if self.sender_contains.lower() not in s_low:
                return False
        if self.subject_contains:
            has_cond = True
            if self.subject_contains.lower() not in subj_low:
                return False
        return has_cond


def parse_custom_rules(raw_rules: str | list[CustomRule] | None) -> list[CustomRule]:
    """Parse newline-delimited custom rule strings (`sender|subject|retailer|status`)."""
    if not raw_rules:
        return []
    if isinstance(raw_rules, list):
        return [r for r in raw_rules if isinstance(r, CustomRule)]
    rules: list[CustomRule] = []
    for line in raw_rules.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 2:
            continue
        sender_kw = parts[0]
        subject_kw = parts[1]
        retailer = parts[2] if len(parts) >= 3 else ""
        status = parts[3].lower() if len(parts) >= 4 and parts[3] else STATUS_ORDERED
        if status not in ALL_STATUSES:
            status = STATUS_ORDERED
        if sender_kw or subject_kw:
            rules.append(
                CustomRule(
                    sender_contains=sender_kw,
                    subject_contains=subject_kw,
                    retailer=retailer,
                    default_status=status,
                )
            )
    return rules


def parse_ignored_senders(raw_ignored: str | list[str] | None) -> list[str]:
    """Parse comma- or newline-separated ignored sender patterns."""
    if not raw_ignored:
        return []
    if isinstance(raw_ignored, list):
        return [s.strip().lower() for s in raw_ignored if s and s.strip()]
    tokens = re.split(r"[,\n;]+", raw_ignored)
    return [t.strip().lower() for t in tokens if t.strip()]


@dataclass
class EmailParseResult:
    """Normalized output from any tier of the extraction pipeline."""

    retailer: str
    items_summary: str
    order_number: str | None = None
    status: str = STATUS_ORDERED
    expected_delivery_date: str | None = None  # YYYY-MM-DD
    delivery_window: str | None = None  # e.g. "11:00–12:00"
    carrier: str | None = None
    tracking_number: str | None = None
    tracking_url: str | None = None
    order_total: str | None = None
    source_email_date: str = field(default_factory=utc_now_iso)
    confidence: float = 0.5

    def __post_init__(self) -> None:
        if self.status not in ALL_STATUSES:
            self.status = STATUS_ORDERED
        self.confidence = max(0.0, min(1.0, float(self.confidence)))
        if not self.tracking_url and self.carrier and self.tracking_number:
            self.tracking_url = build_tracking_url(self.carrier, self.tracking_number)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-safe dict."""
        return asdict(self)


@dataclass
class Order:
    """Persistent tracked order record."""

    order_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    retailer: str = "Unknown Retailer"
    items_summary: str = "Order items"
    nickname: str | None = None
    order_number: str | None = None
    order_total: str | None = None
    status: str = STATUS_ORDERED
    expected_delivery_date: str | None = None  # YYYY-MM-DD
    delivery_window: str | None = None
    carrier: str | None = None
    tracking_number: str | None = None
    tracking_url: str | None = None
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    delivered_at: str | None = None
    receipt_confirmed: bool = False
    receipt_confirmed_at: str | None = None
    archived: bool = False
    source_email_ids: list[str] = field(default_factory=list)
    email_history: list[dict[str, Any]] = field(default_factory=list)
    last_email_date: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-safe dict."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Order:
        """Deserialize an Order from persistent storage."""
        status = data.get("status", STATUS_ORDERED)
        if status not in ALL_STATUSES:
            status = STATUS_ORDERED
        return cls(
            order_id=str(data.get("order_id") or uuid.uuid4()),
            retailer=str(data.get("retailer") or "Unknown Retailer"),
            items_summary=str(data.get("items_summary") or "Order items"),
            nickname=(str(data["nickname"]).strip() or None) if data.get("nickname") else None,
            order_number=data.get("order_number") or None,
            order_total=(str(data["order_total"]).strip() or None) if data.get("order_total") else None,
            status=status,
            expected_delivery_date=data.get("expected_delivery_date") or None,
            delivery_window=data.get("delivery_window") or None,
            carrier=data.get("carrier") or None,
            tracking_number=data.get("tracking_number") or None,
            tracking_url=data.get("tracking_url") or None,
            created_at=str(data.get("created_at") or utc_now_iso()),
            updated_at=str(data.get("updated_at") or utc_now_iso()),
            delivered_at=data.get("delivered_at") or None,
            receipt_confirmed=bool(data.get("receipt_confirmed", False)),
            receipt_confirmed_at=data.get("receipt_confirmed_at") or None,
            archived=bool(data.get("archived", False)),
            source_email_ids=list(data.get("source_email_ids") or []),
            email_history=[
                dict(e) for e in (data.get("email_history") or []) if isinstance(e, dict)
            ],
            last_email_date=data.get("last_email_date") or None,
        )


def build_email_snippet(email_msg: RawEmailMessage, max_chars: int = MAX_EMAIL_SNIPPET_CHARS) -> str:
    """Create a clean, readable plain-text snippet of an email for Order Details."""
    if email_msg.text_body:
        text = email_msg.text_body
    elif email_msg.html_body:
        text = re.sub(r"<(script|style|head)[^>]*>.*?</\1>", " ", email_msg.html_body, flags=re.I | re.S)
        text = re.sub(r"<(br|p|div|tr|li|h[1-6])[^>]*>", "\n", text, flags=re.I)
        text = re.sub(r"<[^>]+>", " ", text)
        text = _html.unescape(text)
    else:
        text = ""
    text = re.sub(r"https?://\S{90,}", "[link]", text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rsplit(" ", 1)[0].rstrip() + "..."
    return text


def build_email_history_entry(
    email_msg: RawEmailMessage,
    result: EmailParseResult | None,
) -> dict[str, Any]:
    """Build a compact persistent history entry for an email linked to an order."""
    return {
        "email_id": email_msg.dedup_key,
        "date": email_msg.date,
        "sender": (email_msg.sender or "").strip()[:160],
        "subject": (email_msg.subject or "").strip()[:200],
        "snippet": build_email_snippet(email_msg),
        "detected_status": result.status if result else None,
        "extracted_items": result.items_summary if result else None,
        "order_total": result.order_total if result else None,
    }
