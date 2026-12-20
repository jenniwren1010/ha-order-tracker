"""Unit tests for OrderTrackerCoordinator with mocked IMAP client."""

from __future__ import annotations

from types import SimpleNamespace

from conftest import _FakeHass, load_fixture_bytes, run_async

from custom_components.order_tracker.const import (
    EVENT_STATUS_CHANGED,
    STATUS_DELIVERED,
    STATUS_DISPATCHED,
)
from custom_components.order_tracker.coordinator import OrderTrackerCoordinator
from custom_components.order_tracker.imap_client import ImapAuthError
from custom_components.order_tracker.parser import parse_eml_bytes


class _FakeImapClient:
    def __init__(self, messages, error: Exception | None = None) -> None:
        self.messages = messages
        self.error = error
        self.calls = 0

    async def async_fetch_new_emails(self, _hass, *, lookback_days, processed_ids):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return [m for m in self.messages if m.dedup_key not in processed_ids]


def _make_entry(options=None):
    return SimpleNamespace(
        entry_id="test_entry_1",
        data={
            "imap_host": "imap.gmail.com",
            "imap_port": 993,
            "email": "test@example.com",
            "password": "app-password",
            "folder": "Orders",
        },
        options=options or {},
    )


def test_coordinator_ingests_merges_deduplicates_and_emits_events():
    hass = _FakeHass()
    msgs = [
        parse_eml_bytes(load_fixture_bytes("amazon_uk_confirmation.eml"), uid="1"),
        parse_eml_bytes(load_fixture_bytes("amazon_uk_dispatch.eml"), uid="2"),
        parse_eml_bytes(load_fixture_bytes("shopify_jsonld_confirmation.eml"), uid="3"),
        parse_eml_bytes(load_fixture_bytes("promo_newsletter.eml"), uid="4"),
    ]
    fake_imap = _FakeImapClient(msgs)
    coordinator = OrderTrackerCoordinator(hass, _make_entry(), imap_client=fake_imap)

    data = run_async(coordinator._async_update_data())
    assert data["last_error"] is None
    assert data["last_scan"] is not None
    # Amazon (merged to 1) + Shopify (1); newsletter ignored
    assert len(data["active"]) == 2

    amz = next(o for o in data["active"] if o["retailer"] == "Amazon UK")
    assert amz["status"] == STATUS_DISPATCHED
    assert "Anker USB-C Cable 2m" in amz["items_summary"]

    status_events = [e for e in hass.bus.events if e[0] == EVENT_STATUS_CHANGED]
    # 3 events: Amazon ordered, Amazon dispatched, Shopify ordered
    assert len(status_events) == 3

    # Second scan must skip already processed Message-IDs and emit no duplicate events
    hass.bus.events.clear()
    data2 = run_async(coordinator._async_update_data())
    assert len(data2["active"]) == 2
    assert len(hass.bus.events) == 0


def test_coordinator_surfaces_imap_errors_gracefully():
    hass = _FakeHass()
    fake_imap = _FakeImapClient([], error=ImapAuthError("Bad credentials"))
    coordinator = OrderTrackerCoordinator(hass, _make_entry(), imap_client=fake_imap)

    data = run_async(coordinator._async_update_data())
    assert data["last_error"] == "Bad credentials"
    assert data["last_scan"] is not None


def test_coordinator_manual_crud_and_events():
    hass = _FakeHass()
    fake_imap = _FakeImapClient([])
    coordinator = OrderTrackerCoordinator(hass, _make_entry(), imap_client=fake_imap)

    order = run_async(
        coordinator.async_add_order(
            retailer="Boots",
            items_summary="Thermometer",
            expected_delivery_date="2026-12-22",
        )
    )
    assert len(coordinator.data["active"]) == 1

    # Cannot archive before confirming receipt
    assert run_async(coordinator.async_archive_order(order.order_id)) is None
    assert len(coordinator.data["active"]) == 1

    # Confirming receipt marks delivered and enables archiving
    confirmed = run_async(coordinator.async_confirm_received(order.order_id))
    assert confirmed is not None and confirmed.status == STATUS_DELIVERED
    assert confirmed.receipt_confirmed is True
    assert len(coordinator.data["active"]) == 0
    assert len(coordinator.data["delivered_recent"]) == 1

    archived = run_async(coordinator.async_archive_order(order.order_id))
    assert archived is not None and archived.archived is True
    assert len(coordinator.data["delivered_recent"]) == 0

    event_types = [e[0] for e in hass.bus.events]
    assert event_types == [EVENT_STATUS_CHANGED, EVENT_STATUS_CHANGED]


def test_coordinator_confirm_received_archive_immediately():
    hass = _FakeHass()
    fake_imap = _FakeImapClient([])
    coordinator = OrderTrackerCoordinator(hass, _make_entry(), imap_client=fake_imap)

    order = run_async(
        coordinator.async_add_order(
            retailer="Argos",
            items_summary="Kettle",
            expected_delivery_date="2026-12-20",
        )
    )
    archived = run_async(
        coordinator.async_confirm_received(order.order_id, archive_immediately=True)
    )
    assert archived is not None
    assert archived.receipt_confirmed is True
    assert archived.archived is True
    assert len(coordinator.data["active"]) == 0
    assert len(coordinator.data["delivered_recent"]) == 0


def test_coordinator_bulk_confirm_and_force_rescan():
    hass = _FakeHass()
    msgs = [
        parse_eml_bytes(load_fixture_bytes("amazon_uk_confirmation.eml"), uid="1"),
    ]
    fake_imap = _FakeImapClient(msgs)
    coordinator = OrderTrackerCoordinator(hass, _make_entry(), imap_client=fake_imap)

    data = run_async(coordinator._async_update_data())
    assert len(data["active"]) == 1
    oid = data["active"][0]["order_id"]

    # Normal scan skips processed IDs
    run_async(coordinator.async_scan_now(force_rescan=False))
    assert fake_imap.calls == 2
    assert len(coordinator.store.processed_ids) == 1

    # Force rescan clears processed IDs and re-fetches
    run_async(coordinator.async_scan_now(force_rescan=True))
    assert fake_imap.calls == 3

    # Bulk confirm & archive clears the order cleanly
    count = run_async(coordinator.async_confirm_and_archive_bulk([oid]))
    assert count == 1
    assert len(coordinator.data["active"]) == 0
    assert len(coordinator.data["delivered_recent"]) == 0


def test_coordinator_retries_transient_llm_error_then_succeeds():
    from custom_components.order_tracker.const import AI_MODE_GEMINI, MAX_LLM_RETRIES
    from custom_components.order_tracker.parser import RawEmailMessage

    class _Http503(Exception):
        status = 503

    attempts = {"count": 0}

    async def flaky_gemini(_url, _payload, _headers):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise _Http503("503 Service Unavailable")
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": (
                                    '{"is_order": true, "retailer": "SampleShop", '
                                    '"items_summary": "Wool Scarf", '
                                    '"order_number": "SMP-100", '
                                    '"status": "ordered", '
                                    '"expected_delivery_date": "2026-12-24", '
                                    '"confidence": 0.92}'
                                )
                            }
                        ]
                    }
                }
            ]
        }

    msg = RawEmailMessage(
        uid="10",
        message_id="<flaky-1@example.com>",
        sender="orders@sampleshop.example.co.uk",
        subject="Order SMP-100 confirmed",
        date="2026-12-19T09:00:00+00:00",
        text_body="Thanks for your order SMP-100.",
        html_body="",
    )
    hass = _FakeHass()
    entry = _make_entry(options={"ai_mode": AI_MODE_GEMINI, "ai_api_key": "fake-key"})
    coordinator = OrderTrackerCoordinator(
        hass, entry, imap_client=_FakeImapClient([msg]), http_post=flaky_gemini
    )

    # First scan hits 503: order saved with generic items, email stays queued for retry
    d1 = run_async(coordinator._async_update_data())
    assert len(d1["active"]) == 1
    assert d1["active"][0]["items_summary"] == "Order items"
    assert not coordinator.store.is_processed(msg.dedup_key)
    assert coordinator.store.retry_counts.get(msg.dedup_key) == 1

    # Second scan succeeds: enriches item summary and marks processed
    d2 = run_async(coordinator._async_update_data())
    assert d2["active"][0]["items_summary"] == "Wool Scarf"
    assert coordinator.store.is_processed(msg.dedup_key)
    assert msg.dedup_key not in coordinator.store.retry_counts

    # Permanent 503 stops retrying after MAX_LLM_RETRIES
    msg2 = RawEmailMessage(
        uid="11",
        message_id="<flaky-2@example.com>",
        sender="orders@sampleshop.example.co.uk",
        subject="Order SMP-200 confirmed",
        date="2026-12-19T10:00:00+00:00",
        text_body="Thanks for your order SMP-200.",
        html_body="",
    )

    async def always_503(_url, _payload, _headers):
        raise _Http503("503 Service Unavailable")

    c2 = OrderTrackerCoordinator(
        hass, entry, imap_client=_FakeImapClient([msg2]), http_post=always_503
    )
    for _ in range(MAX_LLM_RETRIES):
        run_async(c2._async_update_data())
    assert c2.store.is_processed(msg2.dedup_key)


def test_coordinator_per_scan_cap_defers_remaining_emails():
    from custom_components.order_tracker.const import AI_MODE_GEMINI, MAX_LLM_CALLS_PER_SCAN
    from custom_components.order_tracker.parser import RawEmailMessage

    msgs = [
        RawEmailMessage(
            uid=str(i),
            message_id=f"<batch-{i}@example.com>",
            sender="orders@batchshop.example.co.uk",
            subject=f"Order B-{i} confirmed",
            date=f"2026-12-{1 + (i % 19):02d}T10:00:00+00:00",
            text_body=f"Thanks for your order B-{i}.",
            html_body="",
        )
        for i in range(MAX_LLM_CALLS_PER_SCAN + 2)
    ]

    async def ok_gemini(_url, _payload, _headers):
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": (
                                    '{"is_order": true, "retailer": "BatchShop", '
                                    '"items_summary": "Sample Item", '
                                    '"status": "ordered", "confidence": 0.9}'
                                )
                            }
                        ]
                    }
                }
            ]
        }

    hass = _FakeHass()
    entry = _make_entry(options={"ai_mode": AI_MODE_GEMINI, "ai_api_key": "fake-key"})
    coordinator = OrderTrackerCoordinator(
        hass, entry, imap_client=_FakeImapClient(msgs), http_post=ok_gemini
    )

    # First scan processes newest MAX_LLM_CALLS_PER_SCAN and leaves 2 queued
    run_async(coordinator._async_update_data())
    assert len(coordinator.store.processed_ids) == MAX_LLM_CALLS_PER_SCAN
    assert len(coordinator.store.retry_counts) == 0

    # Second scan catches up the remaining 2 cleanly
    run_async(coordinator._async_update_data())
    assert len(coordinator.store.processed_ids) == MAX_LLM_CALLS_PER_SCAN + 2


def test_coordinator_429_opens_circuit_without_burning_retries():
    from custom_components.order_tracker.const import AI_MODE_GEMINI
    from custom_components.order_tracker.parser import RawEmailMessage

    class _Http429(Exception):
        status = 429

    calls = {"count": 0}

    async def rate_limited_gemini(_url, _payload, _headers):
        calls["count"] += 1
        raise _Http429("429 Too Many Requests")

    msgs = [
        RawEmailMessage(
            uid=str(i),
            message_id=f"<rl-{i}@example.com>",
            sender="orders@rlshop.example.co.uk",
            subject=f"Order RL-{i} confirmed",
            date=f"2026-12-1{i}T10:00:00+00:00",
            text_body=f"Thanks for your order RL-{i}.",
            html_body="",
        )
        for i in range(4)
    ]

    hass = _FakeHass()
    entry = _make_entry(options={"ai_mode": AI_MODE_GEMINI, "ai_api_key": "fake-key"})
    coordinator = OrderTrackerCoordinator(
        hass, entry, imap_client=_FakeImapClient(msgs), http_post=rate_limited_gemini
    )

    run_async(coordinator._async_update_data())
    # Must stop immediately after the very first 429
    assert calls["count"] == 1
    # Must NOT burn retry counters or permanently mark processed
    assert len(coordinator.store.retry_counts) == 0
    assert len(coordinator.store.processed_ids) == 0


def test_coordinator_backfill_history_attaches_snippets_without_llm_or_duplicates():
    from custom_components.order_tracker.const import AI_MODE_GEMINI

    llm_calls = {"count": 0}

    async def fail_if_called(_url, _payload, _headers):
        llm_calls["count"] += 1
        raise AssertionError("LLM should not be called for already-processed emails during backfill")

    msg = parse_eml_bytes(load_fixture_bytes("amazon_uk_confirmation.eml"), uid="1")
    hass = _FakeHass()
    entry = _make_entry(options={"ai_mode": AI_MODE_GEMINI, "ai_api_key": "fake-key"})
    coordinator = OrderTrackerCoordinator(
        hass, entry, imap_client=_FakeImapClient([msg]), http_post=fail_if_called
    )

    # Initial scan populates order, then simulate pre-v1.3.0 state without email_history/order_total
    run_async(coordinator._async_update_data())
    assert len(coordinator.store.orders) == 1
    order = next(iter(coordinator.store.orders.values()))
    order.email_history = []
    order.order_total = None

    # Backfill attaches email_history + £20.49 without calling LLM or duplicating order
    run_async(coordinator.async_scan_now(backfill_history=True))
    assert llm_calls["count"] == 0
    assert len(coordinator.store.orders) == 1
    assert len(order.email_history) == 1
    assert order.order_total == "£20.49"
    assert "Anker USB-C Cable" in order.email_history[0]["snippet"]


def test_coordinator_backfill_splits_conflicting_carrier_parcels_and_repairs_urls():
    from custom_components.order_tracker.const import AI_MODE_GEMINI
    from custom_components.order_tracker.parser import RawEmailMessage

    msg1 = RawEmailMessage(
        uid="20",
        message_id="<rm-split-1@example.com>",
        sender="Royal Mail <no-reply@royalmail.com>",
        subject="Your Royal Mail parcel is on its way",
        date="2026-12-19T06:00:00+00:00",
        text_body="Delivery is due: Monday, 21 December 2026*\nTracking: AB111111111GB",
        html_body='<a href="https://www.parcelforce.com/">Parcelforce</a>',
    )
    msg2 = RawEmailMessage(
        uid="21",
        message_id="<rm-split-2@example.com>",
        sender="Royal Mail <no-reply@royalmail.com>",
        subject="Your Royal Mail parcel is on its way",
        date="2026-12-19T12:00:00+00:00",
        text_body="Delivery is due: Monday, 21 December 2026*\nTracking: AB222222222GB",
        html_body='<a href="https://www.parcelforce.com/">Parcelforce</a>',
    )

    async def fail_llm(_url, _payload, _headers):
        raise AssertionError("LLM must not be called during backfill")

    hass = _FakeHass()
    entry = _make_entry(options={"ai_mode": AI_MODE_GEMINI, "ai_api_key": "fake-key"})
    coordinator = OrderTrackerCoordinator(
        hass, entry, imap_client=_FakeImapClient([msg1, msg2]), http_post=fail_llm
    )

    # Simulate pre-v1.3.2 bug where both Royal Mail emails were merged into one order with bad URL & no ETA
    merged_legacy = coordinator.store.add_manual_order(
        retailer="Royal Mail",
        items_summary="Order items",
        status="dispatched",
        carrier="Royal Mail",
        tracking_number="AB222222222GB",
        tracking_url="https://www.parcelforce.com/",
    )
    merged_legacy.source_email_ids = [msg1.dedup_key, msg2.dedup_key]
    coordinator.store.mark_processed(msg1.dedup_key)
    coordinator.store.mark_processed(msg2.dedup_key)

    run_async(coordinator.async_scan_now(backfill_history=True))

    assert len(coordinator.store.orders) == 2
    by_trk = {o.tracking_number: o for o in coordinator.store.orders.values()}
    assert set(by_trk.keys()) == {"AB111111111GB", "AB222222222GB"}
    for trk, ord_obj in by_trk.items():
        assert ord_obj.expected_delivery_date == "2026-12-21"
        assert ord_obj.tracking_url == f"https://www.royalmail.com/track-your-item#/tracking-results/{trk}"
        assert len(ord_obj.source_email_ids) == 1
