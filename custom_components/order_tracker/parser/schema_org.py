"""Tier 1 parser: Schema.org JSON-LD and HTML Microdata extraction."""

from __future__ import annotations

from datetime import datetime
from html.parser import HTMLParser
import json
import re
from typing import Any

from ..const import (
    CARRIER_AMAZON,
    CARRIER_DHL,
    CARRIER_DPD,
    CARRIER_EVRI,
    CARRIER_FEDEX,
    CARRIER_INPOST,
    CARRIER_OTHER,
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
    EmailParseResult,
    RawEmailMessage,
    build_tracking_url,
    summarize_items,
)

_SCHEMA_STATUS_MAP: dict[str, str] = {
    "orderprocessing": STATUS_ORDERED,
    "orderpaymentdue": STATUS_ORDERED,
    "orderplaced": STATUS_ORDERED,
    "orderconfirmed": STATUS_ORDERED,
    "orderdispatched": STATUS_DISPATCHED,
    "ordershipped": STATUS_DISPATCHED,
    "orderintransit": STATUS_IN_TRANSIT,
    "orderpickupavailable": STATUS_OUT_FOR_DELIVERY,
    "orderoutfordelivery": STATUS_OUT_FOR_DELIVERY,
    "orderdelivered": STATUS_DELIVERED,
    "ordercancelled": STATUS_CANCELLED,
    "ordercanceled": STATUS_CANCELLED,
    "orderreturned": STATUS_CANCELLED,
    "orderproblem": STATUS_DELAYED,
    "orderdelayed": STATUS_DELAYED,
}

_CARRIER_ALIASES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"royal\s*mail|parcelforce", re.I), CARRIER_ROYAL_MAIL),
    (re.compile(r"\bevri\b|\bhermes\b", re.I), CARRIER_EVRI),
    (re.compile(r"\bdpd\b", re.I), CARRIER_DPD),
    (re.compile(r"\byodel\b", re.I), CARRIER_YODEL),
    (re.compile(r"\bdhl\b", re.I), CARRIER_DHL),
    (re.compile(r"\bups\b", re.I), CARRIER_UPS),
    (re.compile(r"\bfedex\b", re.I), CARRIER_FEDEX),
    (re.compile(r"\binpost\b", re.I), CARRIER_INPOST),
    (re.compile(r"amazon\s*logistics|amzl", re.I), CARRIER_AMAZON),
]


def _normalize_carrier_name(raw: str | None) -> str | None:
    if not raw or not raw.strip():
        return None
    for pattern, canonical in _CARRIER_ALIASES:
        if pattern.search(raw):
            return canonical
    return CARRIER_OTHER


def _map_schema_status(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    token = raw.rstrip("/").rsplit("/", 1)[-1]
    token = re.sub(r"[^a-z]", "", token.lower())
    return _SCHEMA_STATUS_MAP.get(token)


def _schema_type_matches(item_type: Any, targets: tuple[str, ...]) -> bool:
    if isinstance(item_type, list):
        return any(_schema_type_matches(t, targets) for t in item_type)
    if not isinstance(item_type, str):
        return False
    short = item_type.rstrip("/").rsplit("/", 1)[-1].lower()
    return short in targets


def _parse_iso_dt_parts(value: str | None) -> tuple[str | None, str | None]:
    """Return (YYYY-MM-DD, HH:MM or None) from an ISO 8601 date/datetime string."""
    if not value or not isinstance(value, str):
        return None, None
    text = value.strip()
    m_date = re.match(r"^(\d{4}-\d{2}-\d{2})", text)
    if not m_date:
        return None, None
    date_part = m_date.group(1)
    if "T" in text or " " in text:
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return date_part, f"{dt.hour:02d}:{dt.minute:02d}"
        except ValueError:
            pass
    return date_part, None


def _extract_arrival(obj: dict[str, Any]) -> tuple[str | None, str | None]:
    """Extract (expected_delivery_date, delivery_window) from a Schema.org object."""
    arr_from = obj.get("expectedArrivalFrom")
    arr_until = obj.get("expectedArrivalUntil")
    d_from, t_from = _parse_iso_dt_parts(arr_from if isinstance(arr_from, str) else None)
    d_until, t_until = _parse_iso_dt_parts(arr_until if isinstance(arr_until, str) else None)

    expected_date = d_until or d_from
    window: str | None = None
    if d_from and d_until and d_from == d_until and t_from and t_until and t_from != t_until:
        window = f"{t_from}–{t_until}"
    return expected_date, window


def _extract_name(value: Any) -> str | None:
    if isinstance(value, str):
        cleaned = re.sub(r"\s+", " ", value).strip()
        return cleaned or None
    if isinstance(value, dict):
        return _extract_name(value.get("name"))
    if isinstance(value, list):
        for item in value:
            name = _extract_name(item)
            if name:
                return name
    return None


def _extract_item_names(obj: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for key in ("acceptedOffer", "orderedItem", "itemShipped"):
        raw = obj.get(key)
        if not raw:
            continue
        entries = raw if isinstance(raw, list) else [raw]
        for entry in entries:
            if isinstance(entry, str):
                names.append(entry)
            elif isinstance(entry, dict):
                item_offered = entry.get("itemOffered")
                if isinstance(item_offered, dict) and item_offered.get("name"):
                    names.append(str(item_offered["name"]))
                elif entry.get("name"):
                    names.append(str(entry["name"]))
                elif isinstance(entry.get("orderedItem"), dict) and entry["orderedItem"].get("name"):
                    names.append(str(entry["orderedItem"]["name"]))
    return names


class _JsonLdAndMicrodataParser(HTMLParser):
    """Stdlib HTMLParser extracting JSON-LD scripts and Schema.org Microdata."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.json_ld_blocks: list[str] = []
        self._in_json_ld = False
        self._json_ld_buf: list[str] = []

        # Microdata stack: each entry is {"type": str, "props": dict, "prop_name": str | None, "text": list}
        self.microdata_objects: list[dict[str, Any]] = []
        self._tag_stack: list[dict[str, Any]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        tag_lower = tag.lower()

        if tag_lower == "script" and "application/ld+json" in attr_map.get("type", "").lower():
            self._in_json_ld = True
            self._json_ld_buf = []
            return

        itemprop = attr_map.get("itemprop") or None
        is_scope = "itemscope" in attr_map
        itemtype = attr_map.get("itemtype") or ""

        node: dict[str, Any] = {
            "tag": tag_lower,
            "itemprop": itemprop,
            "is_scope": is_scope,
            "obj": None,
            "value": None,
            "text": [],
        }

        if is_scope:
            obj: dict[str, Any] = {"@type": itemtype} if itemtype else {}
            node["obj"] = obj
            if not self._find_enclosing_scope():
                self.microdata_objects.append(obj)
            elif itemprop:
                parent_obj = self._find_enclosing_scope()
                if parent_obj is not None:
                    self._assign_prop(parent_obj, itemprop, obj)
        elif itemprop:
            val: str | None = None
            if tag_lower == "meta":
                val = attr_map.get("content")
            elif tag_lower in ("a", "link", "area"):
                val = attr_map.get("href")
            elif tag_lower == "time":
                val = attr_map.get("datetime") or None
            elif tag_lower in ("img", "embed", "iframe"):
                val = attr_map.get("src")
            elif tag_lower == "data":
                val = attr_map.get("value")
            node["value"] = val

        # Void elements do not have matching end tags
        if tag_lower in ("meta", "link", "img", "br", "hr", "input", "area", "embed"):
            if itemprop and not is_scope and node["value"] is not None:
                parent_obj = self._find_enclosing_scope()
                if parent_obj is not None:
                    self._assign_prop(parent_obj, itemprop, node["value"])
            return

        self._tag_stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower == "script" and self._in_json_ld:
            self._in_json_ld = False
            block = "".join(self._json_ld_buf).strip()
            if block:
                self.json_ld_blocks.append(block)
            self._json_ld_buf = []
            return

        if not self._tag_stack:
            return
        # Pop matching tag
        idx = -1
        for i in range(len(self._tag_stack) - 1, -1, -1):
            if self._tag_stack[i]["tag"] == tag_lower:
                idx = i
                break
        if idx == -1:
            return

        node = self._tag_stack.pop(idx)
        # Truncate any unclosed child tags
        del self._tag_stack[idx:]

        if node["itemprop"] and not node["is_scope"]:
            val = node["value"]
            if val is None:
                val = re.sub(r"\s+", " ", "".join(node["text"])).strip()
            if val:
                parent_obj = self._find_enclosing_scope()
                if parent_obj is not None:
                    self._assign_prop(parent_obj, node["itemprop"], val)

    def handle_data(self, data: str) -> None:
        if self._in_json_ld:
            self._json_ld_buf.append(data)
            return
        for node in reversed(self._tag_stack):
            if node["itemprop"] and not node["is_scope"] and node["value"] is None:
                node["text"].append(data)
                break

    def _find_enclosing_scope(self) -> dict[str, Any] | None:
        for node in reversed(self._tag_stack):
            if node["is_scope"] and node["obj"] is not None:
                return node["obj"]
        return None

    @staticmethod
    def _assign_prop(obj: dict[str, Any], prop: str, value: Any) -> None:
        for key in prop.split():
            if key in obj:
                if isinstance(obj[key], list):
                    obj[key].append(value)
                else:
                    obj[key] = [obj[key], value]
            else:
                obj[key] = value


def _flatten_json_ld(data: Any) -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = []
    if isinstance(data, list):
        for item in data:
            objects.extend(_flatten_json_ld(item))
    elif isinstance(data, dict):
        if isinstance(data.get("@graph"), list):
            objects.extend(_flatten_json_ld(data["@graph"]))
        objects.append(data)
    return objects


def _format_schema_price(price: Any, currency: Any = None) -> str | None:
    if price is None:
        return None
    raw = str(price).strip()
    if not raw:
        return None
    m = re.search(r"(\d+(?:,\d{3})*(?:\.\d{1,2})?)", raw)
    if not m:
        return None
    amount = m.group(1)
    try:
        formatted = f"{float(amount.replace(',', '')):,.2f}"
    except ValueError:
        formatted = amount
    cur = str(currency or "").strip().upper()
    if cur == "GBP" or "£" in raw:
        return f"£{formatted}"
    if cur == "EUR" or "€" in raw:
        return f"€{formatted}"
    if cur == "USD" or "$" in raw:
        return f"${formatted}"
    if cur:
        return f"{cur} {formatted}"
    return f"£{formatted}"


def _extract_from_object(
    obj: dict[str, Any],
    email_msg: RawEmailMessage,
) -> EmailParseResult | None:
    obj_type = obj.get("@type")
    is_parcel = _schema_type_matches(obj_type, ("parceldelivery",))
    is_order = _schema_type_matches(obj_type, ("order",))
    if not is_parcel and not is_order:
        return None

    retailer: str | None = None
    order_number: str | None = None
    order_total: str | None = None
    status: str | None = None
    items: list[str] = []
    carrier_raw: str | None = None
    tracking_number: str | None = None
    tracking_url: str | None = None
    expected_date: str | None = None
    delivery_window: str | None = None

    if is_order:
        retailer = _extract_name(obj.get("merchant")) or _extract_name(obj.get("seller"))
        order_number = str(obj.get("orderNumber") or "").strip() or None
        order_total = _format_schema_price(obj.get("price"), obj.get("priceCurrency"))
        status = _map_schema_status(obj.get("orderStatus"))
        items.extend(_extract_item_names(obj))

        delivery = obj.get("orderDelivery")
        if isinstance(delivery, list) and delivery:
            delivery = delivery[0]
        if isinstance(delivery, dict):
            carrier_raw = _extract_name(delivery.get("carrier")) or _extract_name(delivery.get("provider"))
            tracking_number = str(delivery.get("trackingNumber") or "").strip() or None
            tracking_url = str(delivery.get("trackingUrl") or "").strip() or None
            d_date, d_win = _extract_arrival(delivery)
            expected_date = d_date or expected_date
            delivery_window = d_win or delivery_window
            d_status = _map_schema_status(delivery.get("deliveryStatus"))
            if d_status:
                status = d_status
            items.extend(_extract_item_names(delivery))

        if not expected_date:
            expected_date, delivery_window = _extract_arrival(obj)

    if is_parcel:
        carrier_raw = _extract_name(obj.get("carrier")) or _extract_name(obj.get("provider"))
        tracking_number = str(obj.get("trackingNumber") or "").strip() or None
        tracking_url = str(obj.get("trackingUrl") or "").strip() or None
        expected_date, delivery_window = _extract_arrival(obj)
        status = _map_schema_status(obj.get("deliveryStatus")) or STATUS_IN_TRANSIT
        items.extend(_extract_item_names(obj))

        part_of = obj.get("partOfOrder")
        if isinstance(part_of, dict):
            order_number = str(part_of.get("orderNumber") or "").strip() or order_number
            retailer = (
                _extract_name(part_of.get("merchant"))
                or _extract_name(part_of.get("seller"))
                or retailer
            )
            if not status:
                status = _map_schema_status(part_of.get("orderStatus"))
            items.extend(_extract_item_names(part_of))

    if not retailer and obj.get("originAddress"):
        retailer = _extract_name(obj.get("originAddress"))
    if not retailer:
        # Try deriving a friendly retailer from sender display name
        m = re.match(r'^"?([^"<]+)"?\s*<', email_msg.sender or "")
        if m:
            retailer = m.group(1).strip()

    if not retailer and not order_number and not tracking_number:
        return None

    carrier = _normalize_carrier_name(carrier_raw)
    if not tracking_url and carrier and tracking_number:
        tracking_url = build_tracking_url(carrier, tracking_number)

    if not status:
        status = STATUS_DISPATCHED if tracking_number else STATUS_ORDERED

    confidence = 0.85
    if retailer and (order_number or tracking_number) and expected_date:
        confidence = 0.95
    elif not retailer:
        confidence = 0.65

    return EmailParseResult(
        retailer=retailer or "Unknown Retailer",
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
        confidence=confidence,
    )


def parse_schema_org(email_msg: RawEmailMessage) -> EmailParseResult | None:
    """Tier 1: Parse Schema.org JSON-LD and Microdata from an email's HTML body."""
    if not email_msg.html_body:
        return None

    parser = _JsonLdAndMicrodataParser()
    try:
        parser.feed(email_msg.html_body)
        parser.close()
    except Exception:
        return None

    candidates: list[dict[str, Any]] = []

    for block in parser.json_ld_blocks:
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            # Handle occasional trailing commas or HTML entities safely
            cleaned = re.sub(r",\s*([}\]])", r"\1", block)
            try:
                data = json.loads(cleaned)
            except json.JSONDecodeError:
                continue
        candidates.extend(_flatten_json_ld(data))

    candidates.extend(parser.microdata_objects)

    best: EmailParseResult | None = None
    for obj in candidates:
        result = _extract_from_object(obj, email_msg)
        if result is None:
            continue
        if best is None or result.confidence > best.confidence:
            best = result
    return best
