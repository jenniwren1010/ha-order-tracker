"""Unit tests for OrderStore deduplication, monotonic status merges, and archiving."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from conftest import _FakeHass, load_fixture_bytes

from custom_components.order_tracker.const import (
    CARRIER_ROYAL_MAIL,
    STATUS_CANCELLED,
    STATUS_DELAYED,
    STATUS_DELIVERED,
    STATUS_DISPATCHED,
    STATUS_IN_TRANSIT,
    STATUS_ORDERED,
    STATUS_OUT_FOR_DELIVERY,
)
from custom_components.order_tracker.parser import parse_eml_bytes, parse_uk_rules
from custom_components.order_tracker.parser.models import EmailParseResult
from custom_components.order_tracker.store import OrderStore


def test_confirmation_dispatch_delivered_merge_preserves_items():
    store = OrderStore(_FakeHass())

    confirm = parse_uk_rules(parse_eml_bytes(load_fixture_bytes("amazon_uk_confirmation.eml")))
    dispatch = parse_uk_rules(parse_eml_bytes(load_fixture_bytes("amazon_uk_dispatch.eml")))
    assert confirm is not None and dispatch is not None

    o1, old1, ch1 = store.upsert_from_parse_result(confirm, email_id="m1")
    assert old1 is None and ch1 is True
    original_items = o1.items_summary
    assert "Anker USB-C Cable 2m" in original_items

    o2, old2, ch2 = store.upsert_from_parse_result(dispatch, email_id="m2")
    assert o2.order_id == o1.order_id
    assert old2 == STATUS_ORDERED
    assert ch2 is True
    assert o2.status == STATUS_DISPATCHED
    assert o2.items_summary == original_items
    assert o2.expected_delivery_date == "2026-12-21"
    assert o2.tracking_number == "UK9988776655"

    delivered_email = EmailParseResult(
        retailer="Amazon UK",
        items_summary="Order items",
        order_number=None,
        status=STATUS_DELIVERED,
        tracking_number="UK9988776655",
        source_email_date="2026-12-21T14:00:00+00:00",
    )
    o3, old3, ch3 = store.upsert_from_parse_result(delivered_email, email_id="m3")
    assert o3.order_id == o1.order_id
    assert len(store.orders) == 1
    assert old3 == STATUS_DISPATCHED
    assert ch3 is True
    assert o3.status == STATUS_DELIVERED
    assert o3.items_summary == original_items


def test_monotonic_status_never_downgrades_out_of_order():
    store = OrderStore(_FakeHass())
    evri_deliv = parse_uk_rules(parse_eml_bytes(load_fixture_bytes("evri_delivered.eml")))
    evri_ofd = parse_uk_rules(parse_eml_bytes(load_fixture_bytes("evri_out_for_delivery.eml")))
    assert evri_deliv is not None and evri_ofd is not None

    # Deliver first, then process older out_for_delivery email
    order, _, _ = store.upsert_from_parse_result(evri_deliv, email_id="d1")
    assert order.status == STATUS_DELIVERED

    merged, old_status, changed = store.upsert_from_parse_result(evri_ofd, email_id="d2")
    assert merged.order_id == order.order_id
    assert merged.status == STATUS_DELIVERED
    assert old_status == STATUS_DELIVERED
    assert changed is False


def test_same_retailer_14_day_fallback_match():
    store = OrderStore(_FakeHass())
    initial = EmailParseResult(
        retailer="Boots",
        items_summary="Vitamin D3 Tablets",
        order_number="BT-1001",
        status=STATUS_ORDERED,
        source_email_date="2026-12-10T10:00:00+00:00",
    )
    update = EmailParseResult(
        retailer="Boots",
        items_summary="Order items",
        order_number=None,
        status=STATUS_IN_TRANSIT,
        carrier=CARRIER_ROYAL_MAIL,
        tracking_number="GB555666777GB",
        expected_delivery_date="2026-12-14",
        source_email_date="2026-12-12T10:00:00+00:00",
    )
    o1, _, _ = store.upsert_from_parse_result(initial, email_id="b1")
    o2, old2, ch2 = store.upsert_from_parse_result(update, email_id="b2")
    assert o1.order_id == o2.order_id
    assert old2 == STATUS_ORDERED and ch2 is True
    assert o2.items_summary == "Vitamin D3 Tablets"
    assert o2.tracking_number == "GB555666777GB"


def test_delayed_and_cancelled_transitions():
    store = OrderStore(_FakeHass())
    o1, _, _ = store.upsert_from_parse_result(
        EmailParseResult(
            retailer="John Lewis",
            items_summary="Kettle",
            order_number="JL-1",
            status=STATUS_IN_TRANSIT,
            source_email_date="2026-12-15T10:00:00+00:00",
        )
    )
    o2, old2, ch2 = store.upsert_from_parse_result(
        EmailParseResult(
            retailer="John Lewis",
            items_summary="Order items",
            order_number="JL-1",
            status=STATUS_DELAYED,
            source_email_date="2026-12-16T10:00:00+00:00",
        )
    )
    assert o2.order_id == o1.order_id and old2 == STATUS_IN_TRANSIT and ch2 is True
    assert o2.status == STATUS_DELAYED

    # Recovering to out_for_delivery when newer
    o3, old3, ch3 = store.upsert_from_parse_result(
        EmailParseResult(
            retailer="John Lewis",
            items_summary="Order items",
            order_number="JL-1",
            status=STATUS_OUT_FOR_DELIVERY,
            source_email_date="2026-12-17T08:00:00+00:00",
        )
    )
    assert old3 == STATUS_DELAYED and ch3 is True and o3.status == STATUS_OUT_FOR_DELIVERY

    # Cancelled always applies
    o4, _, ch4 = store.upsert_from_parse_result(
        EmailParseResult(
            retailer="John Lewis",
            items_summary="Order items",
            order_number="JL-1",
            status=STATUS_CANCELLED,
            source_email_date="2026-12-17T09:00:00+00:00",
        )
    )
    assert ch4 is True and o4.status == STATUS_CANCELLED


def test_auto_archive_and_sorting_and_arriving_today():
    store = OrderStore(_FakeHass())
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)

    store.add_manual_order(
        retailer="NoDateShop",
        items_summary="Thing",
        status=STATUS_ORDERED,
        expected_delivery_date=None,
    )
    store.add_manual_order(
        retailer="OverdueShop",
        items_summary="Late Parcel",
        status=STATUS_IN_TRANSIT,
        expected_delivery_date="2026-12-16",
    )
    today_order = store.add_manual_order(
        retailer="TodayShop",
        items_summary="Due Today",
        status=STATUS_DISPATCHED,
        expected_delivery_date="2026-12-19",
    )

    # Courier-delivered email WITHOUT user confirmation must NEVER auto-archive or archive manually
    unconfirmed_delivered, _, _ = store.upsert_from_parse_result(
        EmailParseResult(
            retailer="EvriShop",
            items_summary="Unconfirmed Box",
            order_number="EV-99",
            status=STATUS_DELIVERED,
            source_email_date=(now - timedelta(days=10)).isoformat(),
        ),
        email_id="ev-99",
    )
    assert unconfirmed_delivered.receipt_confirmed is False

    old_confirmed = store.add_manual_order(
        retailer="OldDeliv",
        items_summary="Old Box",
        status=STATUS_DELIVERED,
    )
    old_confirmed.receipt_confirmed_at = (now - timedelta(days=4)).isoformat()
    old_confirmed.delivered_at = (now - timedelta(days=4)).isoformat()

    recent_confirmed = store.add_manual_order(
        retailer="RecentDeliv",
        items_summary="New Box",
        status=STATUS_DELIVERED,
    )
    recent_confirmed.receipt_confirmed_at = (now - timedelta(days=1)).isoformat()
    recent_confirmed.delivered_at = (now - timedelta(days=1)).isoformat()

    active = store.get_active_orders()
    assert [o.retailer for o in active] == ["OverdueShop", "TodayShop", "NoDateShop"]

    arriving = store.get_arriving_today(today=date(2026, 12, 19))
    assert [o.order_id for o in arriving] == [today_order.order_id]

    # Archiving unconfirmed order MUST be blocked
    assert store.archive_order(unconfirmed_delivered.order_id) is None
    assert unconfirmed_delivered.archived is False

    # Auto-archive ONLY archives confirmed delivered orders past threshold
    archived_count = store.auto_archive_delivered(archive_after_days=3, now=now)
    assert archived_count == 1
    assert old_confirmed.archived is True
    assert recent_confirmed.archived is False
    assert unconfirmed_delivered.archived is False

    # clear_delivered ONLY archives confirmed delivered orders
    cleared = store.clear_delivered()
    assert cleared == 1
    assert recent_confirmed.archived is True
    assert unconfirmed_delivered.archived is False
    assert [o.order_id for o in store.get_delivered_recent()] == [unconfirmed_delivered.order_id]

    # Once user confirms receipt, archiving works
    confirmed, old_status = store.confirm_received(unconfirmed_delivered.order_id)
    assert confirmed is not None
    assert old_status == STATUS_DELIVERED
    assert confirmed.receipt_confirmed is True
    assert store.archive_order(unconfirmed_delivered.order_id) is not None
    assert unconfirmed_delivered.archived is True


def test_confirm_received_archive_immediately():
    store = OrderStore(_FakeHass())
    order = store.add_manual_order(
        retailer="Boots",
        items_summary="Suncream",
        status=STATUS_IN_TRANSIT,
    )
    assert store.archive_order(order.order_id) is None

    updated, old_status = store.confirm_received(order.order_id, archive_immediately=True)
    assert updated is not None
    assert old_status == STATUS_IN_TRANSIT
    assert updated.status == STATUS_DELIVERED
    assert updated.receipt_confirmed is True
    assert updated.receipt_confirmed_at is not None
    assert updated.archived is True


def test_bulk_confirm_and_archive_and_force_rescan_preserves_archived():
    store = OrderStore(_FakeHass())
    o1 = store.add_manual_order(retailer="ShopA", items_summary="Order items", status=STATUS_DELIVERED)
    o1.receipt_confirmed = False
    o2 = store.add_manual_order(retailer="ShopB", items_summary="Lamp", status=STATUS_ORDERED)

    results = store.confirm_and_archive_bulk([o1.order_id, o2.order_id, "missing-id"])
    assert len(results) == 2
    assert o1.archived is True and o1.receipt_confirmed is True
    assert o2.archived is True and o2.receipt_confirmed is True

    # Force rescan must never un-archive archived orders
    store.clear_processed_ids()
    rescan_res = EmailParseResult(
        retailer="ShopB",
        items_summary="Lamp Deluxe",
        status=STATUS_IN_TRANSIT,
        source_email_date="2026-12-19T12:00:00+00:00",
    )
    # Manually match via tracking number
    o2.tracking_number = "TRK-12345"
    rescan_res.tracking_number = "TRK-12345"
    merged, _, changed = store.upsert_from_parse_result(rescan_res, email_id="m-rescan")
    assert merged.order_id == o2.order_id
    assert merged.archived is True
    assert changed is False


def test_requeue_generic_item_emails_only_touches_non_archived_generic():
    store = OrderStore(_FakeHass())
    generic_active = store.add_manual_order(retailer="ShopOne", items_summary="Order items", status=STATUS_ORDERED)
    generic_active.source_email_ids = ["eid-generic-active"]
    store.mark_processed("eid-generic-active")
    store.record_retry("eid-generic-active")

    named_active = store.add_manual_order(retailer="ShopTwo", items_summary="Toaster", status=STATUS_ORDERED)
    named_active.source_email_ids = ["eid-named-active"]
    store.mark_processed("eid-named-active")

    generic_archived = store.add_manual_order(retailer="ShopThree", items_summary="Order items", status=STATUS_DELIVERED)
    generic_archived.source_email_ids = ["eid-generic-archived"]
    generic_archived.archived = True
    store.mark_processed("eid-generic-archived")

    count = store.requeue_generic_item_emails()
    assert count == 1
    assert not store.is_processed("eid-generic-active")
    assert "eid-generic-active" not in store.retry_counts
    assert store.is_processed("eid-named-active")
    assert store.is_processed("eid-generic-archived")


def test_rescan_matches_by_source_email_id_and_never_duplicates():
    store = OrderStore(_FakeHass())
    first = EmailParseResult(
        retailer="SampleShop",
        items_summary="Order items",
        order_number=None,
        status=STATUS_ORDERED,
        source_email_date="2026-10-01T10:00:00+00:00",
    )
    o1, _, _ = store.upsert_from_parse_result(first, email_id="msg-shared-1")
    assert len(store.orders) == 1

    # Re-scan far outside 14 days with no order number / tracking number, enriched item name
    rescanned = EmailParseResult(
        retailer="SampleShop",
        items_summary="Canvas Tote Bag",
        order_number=None,
        status=STATUS_ORDERED,
        source_email_date="2026-10-01T10:00:00+00:00",
    )
    o2, _, _ = store.upsert_from_parse_result(rescanned, email_id="msg-shared-1")
    assert o2.order_id == o1.order_id
    assert len(store.orders) == 1
    assert o2.items_summary == "Canvas Tote Bag"


def test_deduplicate_orders_merges_email_order_and_tracking_duplicates():
    store = OrderStore(_FakeHass())
    a1 = store.add_manual_order(retailer="DemoStore", items_summary="Order items", status=STATUS_ORDERED)
    a1.source_email_ids = ["same-email-1"]
    a1.created_at = "2026-10-01T09:00:00+00:00"
    a2 = store.add_manual_order(retailer="DemoStore", items_summary="Ceramic Bowl", status=STATUS_DISPATCHED)
    a2.source_email_ids = ["same-email-1"]
    a2.receipt_confirmed = True
    a2.created_at = "2026-10-02T09:00:00+00:00"

    b1 = store.add_manual_order(
        retailer="ParcelShop", items_summary="Jacket", status=STATUS_ORDERED, order_number="PS-99"
    )
    b1.created_at = "2026-11-01T09:00:00+00:00"
    b2 = store.add_manual_order(
        retailer="ParcelShop",
        items_summary="Order items",
        status=STATUS_IN_TRANSIT,
        order_number="PS-99",
        tracking_number="TRK-998877",
    )
    b2.created_at = "2026-11-02T09:00:00+00:00"

    c1 = store.add_manual_order(
        retailer="CourierOnly", items_summary="Order items", status=STATUS_OUT_FOR_DELIVERY, tracking_number="ZZ112233"
    )
    c1.created_at = "2026-12-01T09:00:00+00:00"
    c2 = store.add_manual_order(
        retailer="CourierOnly", items_summary="Book", status=STATUS_DELIVERED, tracking_number="ZZ112233"
    )
    c2.created_at = "2026-12-02T09:00:00+00:00"

    removed = store.deduplicate_orders()
    assert removed == 3
    assert len(store.orders) == 3

    demo = store.orders[a1.order_id]
    assert demo.items_summary == "Ceramic Bowl"
    assert demo.status == STATUS_DISPATCHED
    assert demo.receipt_confirmed is True

    ps = store.orders[b1.order_id]
    assert ps.items_summary == "Jacket"
    assert ps.status == STATUS_IN_TRANSIT
    assert ps.tracking_number == "TRK-998877"

    co = store.orders[c1.order_id]
    assert co.items_summary == "Book"
    assert co.status == STATUS_DELIVERED


def test_nickname_merge_dismiss_unarchive_and_email_history():
    store = OrderStore(_FakeHass())
    o1, _, _ = store.upsert_from_parse_result(
        EmailParseResult(
            retailer="SampleBooks",
            items_summary="Hardback Guide",
            order_number="SB-1",
            order_total="£19.99",
            status=STATUS_ORDERED,
            source_email_date="2026-12-10T10:00:00+00:00",
        ),
        email_id="e-sb-1",
        email_history_entry={
            "email_id": "e-sb-1",
            "date": "2026-12-10T10:00:00+00:00",
            "sender": "orders@samplebooks.example.co.uk",
            "subject": "Order SB-1 confirmed",
            "snippet": "Thanks for ordering Hardback Guide. Total: £19.99.",
            "detected_status": STATUS_ORDERED,
            "extracted_items": "Hardback Guide",
            "order_total": "£19.99",
        },
    )
    o2, _, _ = store.upsert_from_parse_result(
        EmailParseResult(
            retailer="DPD",
            items_summary="Order items",
            carrier="DPD",
            tracking_number="15501112223333",
            status=STATUS_OUT_FOR_DELIVERY,
            source_email_date="2026-12-12T08:00:00+00:00",
        ),
        email_id="e-dpd-1",
        email_history_entry={
            "email_id": "e-dpd-1",
            "date": "2026-12-12T08:00:00+00:00",
            "sender": "noreply@dpd.example.co.uk",
            "subject": "Parcel arriving today",
            "snippet": "Your parcel 15501112223333 is out for delivery.",
            "detected_status": STATUS_OUT_FOR_DELIVERY,
            "extracted_items": "Order items",
            "order_total": None,
        },
    )
    assert o1 is not None and o2 is not None

    # Set nickname
    updated, _ = store.update_order(o1.order_id, nickname="Dad's Book")
    assert updated is not None and updated.nickname == "Dad's Book"

    # Merge courier-only o2 into o1
    merged, _ = store.merge_orders(o2.order_id, o1.order_id)
    assert merged is not None
    assert o2.order_id not in store.orders
    assert merged.nickname == "Dad's Book"
    assert merged.items_summary == "Hardback Guide"
    assert merged.order_total == "£19.99"
    assert merged.status == STATUS_OUT_FOR_DELIVERY
    assert merged.tracking_number == "15501112223333"
    assert len(merged.email_history) == 2
    assert [e["email_id"] for e in merged.email_history] == ["e-sb-1", "e-dpd-1"]

    # Confirm, archive, then unarchive
    store.confirm_received(merged.order_id, archive_immediately=True)
    assert len(store.get_archived_orders()) == 1
    restored = store.unarchive_order(merged.order_id)
    assert restored is not None and restored.archived is False
    assert len(store.get_archived_orders()) == 0

    # Dismiss non-order with ignore_sender=True prevents resurrection
    fake, _, _ = store.upsert_from_parse_result(
        EmailParseResult(
            retailer="RandomClub",
            items_summary="Monthly Statement",
            status=STATUS_ORDERED,
            source_email_date="2026-12-15T09:00:00+00:00",
        ),
        email_id="e-fake-1",
        email_history_entry={
            "email_id": "e-fake-1",
            "date": "2026-12-15T09:00:00+00:00",
            "sender": "News <news@randomclub.example.co.uk>",
            "subject": "Monthly update",
            "snippet": "Hello!",
            "detected_status": STATUS_ORDERED,
            "extracted_items": "Monthly Statement",
            "order_total": None,
        },
    )
    assert fake is not None
    dismissed = store.dismiss_order(fake.order_id, ignore_sender=True)
    assert dismissed is not None
    assert fake.order_id not in store.orders
    assert store.is_dismissed_email("e-fake-1")
    assert store.is_dismissed_sender("News <news@randomclub.example.co.uk>")
    # Re-upserting dismissed email must return None
    resurrect, _, _ = store.upsert_from_parse_result(
        EmailParseResult(retailer="RandomClub", items_summary="Monthly Statement"),
        email_id="e-fake-1",
    )
    assert resurrect is None


def test_different_tracking_numbers_never_fuzzy_merge_same_courier():
    store = OrderStore(_FakeHass())
    o1, _, _ = store.upsert_from_parse_result(
        EmailParseResult(
            retailer="Royal Mail",
            items_summary="Order items",
            carrier="Royal Mail",
            tracking_number="AB111111111GB",
            status=STATUS_DISPATCHED,
            expected_delivery_date="2026-12-21",
            source_email_date="2026-12-19T06:00:00+00:00",
        ),
        email_id="rm-1",
    )
    o2, _, _ = store.upsert_from_parse_result(
        EmailParseResult(
            retailer="Royal Mail",
            items_summary="Order items",
            carrier="Royal Mail",
            tracking_number="AB222222222GB",
            status=STATUS_DISPATCHED,
            expected_delivery_date="2026-12-21",
            source_email_date="2026-12-19T12:00:00+00:00",
        ),
        email_id="rm-2",
    )
    assert o1 is not None and o2 is not None
    assert o1.order_id != o2.order_id
    assert len(store.orders) == 2

    # Follow-up email with matching tracking number merges into o1
    o1_upd, _, changed = store.upsert_from_parse_result(
        EmailParseResult(
            retailer="Royal Mail",
            items_summary="Order items",
            carrier="Royal Mail",
            tracking_number="AB111111111GB",
            status=STATUS_OUT_FOR_DELIVERY,
            source_email_date="2026-12-21T07:00:00+00:00",
        ),
        email_id="rm-1-ofd",
    )
    assert o1_upd is not None and o1_upd.order_id == o1.order_id
    assert o1_upd.status == STATUS_OUT_FOR_DELIVERY
    assert changed is True
    assert len(store.orders) == 2

    # Legacy bad tracking URLs are sanitized by deduplicate_orders()
    o1.tracking_url = "https://www.parcelforce.com/"
    o2.tracking_url = "https://www.ebayadservices.com/marketingtracking/v1/impression?mkevt=4"
    cleaned = store.deduplicate_orders()
    assert cleaned == 2
    assert o1.tracking_url == "https://www.royalmail.com/track-your-item#/tracking-results/AB111111111GB"
    assert o2.tracking_url == "https://www.royalmail.com/track-your-item#/tracking-results/AB222222222GB"
