"""Unit tests for Tier 1 (Schema.org), Tier 2 (UK rules), and Tier 3 (LLM) parsers."""

from __future__ import annotations

from datetime import datetime, timezone

from conftest import load_fixture_bytes, run_async

from custom_components.order_tracker.const import (
    AI_MODE_GEMINI,
    AI_MODE_OLLAMA,
    CARRIER_AMAZON,
    CARRIER_DPD,
    CARRIER_EVRI,
    CARRIER_ROYAL_MAIL,
    STATUS_DELIVERED,
    STATUS_DISPATCHED,
    STATUS_IN_TRANSIT,
    STATUS_ORDERED,
    STATUS_OUT_FOR_DELIVERY,
)
from custom_components.order_tracker.parser import (
    RawEmailMessage,
    parse_email,
    parse_eml_bytes,
    parse_schema_org,
    parse_uk_rules,
)
from custom_components.order_tracker.parser.models import parse_custom_rules
from custom_components.order_tracker.parser.uk_rules import (
    parse_delivery_window,
    parse_uk_date,
)


def test_amazon_uk_confirmation_fixture():
    msg = parse_eml_bytes(load_fixture_bytes("amazon_uk_confirmation.eml"))
    result = parse_uk_rules(msg)
    assert result is not None
    assert result.retailer == "Amazon UK"
    assert result.order_number == "204-8821940-5512345"
    assert result.status == STATUS_ORDERED
    assert result.expected_delivery_date == "2026-12-22"
    assert "Anker USB-C Cable 2m" in result.items_summary
    assert "+ 1 more" in result.items_summary


def test_amazon_uk_dispatch_fixture():
    msg = parse_eml_bytes(load_fixture_bytes("amazon_uk_dispatch.eml"))
    result = parse_uk_rules(msg)
    assert result is not None
    assert result.retailer == "Amazon UK"
    assert result.order_number == "204-8821940-5512345"
    assert result.status == STATUS_DISPATCHED
    assert result.carrier == CARRIER_AMAZON
    assert result.tracking_number == "UK9988776655"
    assert result.expected_delivery_date == "2026-12-21"


def test_shopify_jsonld_tier1():
    msg = parse_eml_bytes(load_fixture_bytes("shopify_jsonld_confirmation.eml"))
    result = parse_schema_org(msg)
    assert result is not None
    assert result.retailer == "Peak Brew Roasters"
    assert result.order_number == "PB-1042"
    assert result.status == STATUS_ORDERED
    assert result.carrier == CARRIER_EVRI
    assert result.tracking_number == "H001234567890123"
    assert result.tracking_url == "https://www.evri.com/track/parcel/H001234567890123"
    assert result.expected_delivery_date == "2026-12-23"
    assert result.items_summary == "Monmouth Blend Beans 1kg + 1 more"
    assert result.confidence >= 0.9


def test_schema_org_microdata():
    html = """
    <div itemscope itemtype="http://schema.org/ParcelDelivery">
      <div itemprop="carrier" itemscope itemtype="http://schema.org/Organization">
        <meta itemprop="name" content="Royal Mail" />
      </div>
      <meta itemprop="trackingNumber" content="GB987654321GB" />
      <link itemprop="deliveryStatus" href="http://schema.org/OrderInTransit" />
      <time itemprop="expectedArrivalFrom" datetime="2026-12-22T09:00:00Z"></time>
      <time itemprop="expectedArrivalUntil" datetime="2026-12-22T12:00:00Z"></time>
      <div itemprop="partOfOrder" itemscope itemtype="http://schema.org/Order">
        <meta itemprop="orderNumber" content="JL-99881" />
        <div itemprop="merchant" itemscope itemtype="http://schema.org/Organization">
          <meta itemprop="name" content="John Lewis" />
        </div>
      </div>
    </div>
    """
    msg = RawEmailMessage(
        uid="1",
        message_id="<micro-1@example.com>",
        sender="John Lewis <orders@johnlewis.com>",
        subject="Your parcel is on its way",
        date="2026-12-19T08:00:00+00:00",
        text_body="",
        html_body=html,
    )
    res = parse_schema_org(msg)
    assert res is not None
    assert res.retailer == "John Lewis"
    assert res.order_number == "JL-99881"
    assert res.carrier == CARRIER_ROYAL_MAIL
    assert res.tracking_number == "GB987654321GB"
    assert res.expected_delivery_date == "2026-12-22"
    assert res.delivery_window == "09:00–12:00"
    assert res.tracking_url is not None and "GB987654321GB" in res.tracking_url


def test_royal_mail_due_today_fixture():
    msg = parse_eml_bytes(load_fixture_bytes("royal_mail_due_today.eml"))
    result = parse_uk_rules(msg)
    assert result is not None
    assert result.carrier == CARRIER_ROYAL_MAIL
    assert result.retailer == "Waterstones"
    assert result.status == STATUS_OUT_FOR_DELIVERY
    assert result.tracking_number == "GB123456789GB"
    assert result.expected_delivery_date == "2026-12-19"
    assert result.delivery_window == "10:00–13:00"
    assert result.tracking_url == "https://www.royalmail.com/track-your-item#/tracking-results/GB123456789GB"


def test_evri_pair_fixtures():
    ofd = parse_uk_rules(parse_eml_bytes(load_fixture_bytes("evri_out_for_delivery.eml")))
    deliv = parse_uk_rules(parse_eml_bytes(load_fixture_bytes("evri_delivered.eml")))
    assert ofd is not None and deliv is not None
    assert ofd.carrier == CARRIER_EVRI
    assert ofd.status == STATUS_OUT_FOR_DELIVERY
    assert ofd.delivery_window == "14:00–16:00"
    assert ofd.tracking_number == "H009876543210987"
    assert deliv.carrier == CARRIER_EVRI
    assert deliv.status == STATUS_DELIVERED
    assert deliv.tracking_number == "H009876543210987"
    assert deliv.tracking_url == "https://www.evri.com/track/parcel/H009876543210987"


def test_dpd_delivery_slot_fixture():
    msg = parse_eml_bytes(load_fixture_bytes("dpd_delivery_slot.eml"))
    result = parse_uk_rules(msg)
    assert result is not None
    assert result.carrier == CARRIER_DPD
    assert result.retailer == "Currys"
    assert result.status == STATUS_OUT_FOR_DELIVERY
    assert result.expected_delivery_date == "2026-12-19"
    assert result.delivery_window == "11:00–12:00"
    assert result.tracking_number == "15501234567890"
    assert result.tracking_url == "https://track.dpd.co.uk/search?reference=15501234567890"


def test_promo_newsletter_ignored():
    msg = parse_eml_bytes(load_fixture_bytes("promo_newsletter.eml"))
    result = run_async(parse_email(msg))
    assert result is None


def test_uk_date_formats_and_year_rollover():
    ref = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
    assert parse_uk_date("Estimated delivery: 24/12/2026", ref) == "2026-12-24"
    assert parse_uk_date("Expected by 2 January", ref) == "2027-01-02"
    assert parse_uk_date("Arriving Tomorrow between 10:00 and 11:00", ref) == "2026-12-30"
    assert parse_delivery_window("Tomorrow between 10:00 and 11:00") == "10:00–11:00"
    assert parse_delivery_window("Slot: 9am to 11am") == "09:00–11:00"


def test_custom_keyword_rule():
    rules = parse_custom_rules("localbakery.co.uk|bread box|Local Bakery|dispatched")
    msg = RawEmailMessage(
        uid="9",
        message_id="<bakery-1@example.com>",
        sender="info@localbakery.co.uk",
        subject="Your weekly bread box is ready",
        date="2026-12-19T08:00:00+00:00",
        text_body="See you soon!",
        html_body="",
    )
    res = parse_uk_rules(msg, custom_rules=rules)
    assert res is not None
    assert res.retailer == "Local Bakery"
    assert res.status == STATUS_DISPATCHED


def test_llm_gemini_fallback_and_non_order_guard():
    unusual_msg = RawEmailMessage(
        uid="10",
        message_id="<indie-1@example.com>",
        sender="hello@indieshop.co.uk",
        subject="Quick note about your parcel",
        date="2026-12-19T09:00:00+00:00",
        text_body="Cheers! We popped your ceramic mug in the post with Royal Mail today, arrives 22 Dec.",
        html_body="",
    )

    async def fake_gemini_order(_url, _payload, _headers):
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": (
                                    '{"is_order": true, "retailer": "Indie Shop", '
                                    '"items_summary": "Ceramic mug", "order_number": "IND-42", '
                                    '"status": "dispatched", "expected_delivery_date": "2026-12-22", '
                                    '"delivery_window": null, "carrier": "Royal Mail", '
                                    '"tracking_number": "GB111222333GB", "tracking_url": null, '
                                    '"confidence": 0.9}'
                                )
                            }
                        ]
                    }
                }
            ]
        }

    res = run_async(
        parse_email(
            unusual_msg,
            ai_mode=AI_MODE_GEMINI,
            ai_api_key="test-key",
            http_post=fake_gemini_order,
        )
    )
    assert res is not None
    assert res.retailer == "Indie Shop"
    assert res.items_summary == "Ceramic mug"
    assert res.tracking_url == "https://www.royalmail.com/track-your-item#/tracking-results/GB111222333GB"

    # Non-order marketing email must return None even when LLM is enabled
    async def fake_gemini_not_order(_url, _payload, _headers):
        return {"candidates": [{"content": {"parts": [{"text": '{"is_order": false}'}]}}]}

    promo = parse_eml_bytes(load_fixture_bytes("promo_newsletter.eml"))
    assert (
        run_async(
            parse_email(
                promo,
                ai_mode=AI_MODE_GEMINI,
                ai_api_key="test-key",
                http_post=fake_gemini_not_order,
            )
        )
        is None
    )


def test_llm_ollama_fallback():
    msg = RawEmailMessage(
        uid="11",
        message_id="<ollama-1@example.com>",
        sender="team@crafty.co.uk",
        subject="Heads up from Crafty",
        date="2026-12-19T10:00:00+00:00",
        text_body="Your yarn bundle is on the van for 20 Dec.",
        html_body="",
    )

    async def fake_ollama(_url, payload, _headers):
        assert payload["format"] == "json"
        return {
            "response": (
                '{"is_order": true, "retailer": "Crafty", "items_summary": "Yarn bundle", '
                '"status": "in_transit", "expected_delivery_date": "2026-12-20", "confidence": 0.88}'
            )
        }

    res = run_async(
        parse_email(
            msg,
            ai_mode=AI_MODE_OLLAMA,
            ai_endpoint="http://localhost:11434/api/generate",
            http_post=fake_ollama,
        )
    )
    assert res is not None
    assert res.retailer == "Crafty"
    assert res.expected_delivery_date == "2026-12-20"


def test_gemini_404_auto_discovers_working_model_and_enriches_items():
    from custom_components.order_tracker.parser import llm_extractor

    llm_extractor._DISCOVERED_GEMINI_MODEL = None

    class _Http404Error(Exception):
        status = 404

    calls: list[str] = []

    async def fake_post(url, _payload, _headers):
        calls.append(url)
        if "gemini-2.5-flash" in url:
            raise _Http404Error("404 Not Found")
        assert "gemini-flash-latest" in url
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": (
                                    '{"is_order": true, "retailer": "IKEA", '
                                    '"items_summary": "BILLY Bookcase White", '
                                    '"order_number": "15509998887777", '
                                    '"status": "out_for_delivery", '
                                    '"expected_delivery_date": "2026-12-19", '
                                    '"delivery_window": "10:00–11:00", '
                                    '"carrier": "DPD", "confidence": 0.94}'
                                )
                            }
                        ]
                    }
                }
            ]
        }

    async def fake_get(_url):
        return {
            "models": [
                {
                    "name": "models/gemini-flash-latest",
                    "supportedGenerationMethods": ["generateContent"],
                },
                {
                    "name": "models/text-embedding-004",
                    "supportedGenerationMethods": ["embedContent"],
                },
            ]
        }

    # Has generic "Order items" from deterministic parser so Tier 3 should enrich it
    msg = RawEmailMessage(
        uid="12",
        message_id="<ikea-1@example.com>",
        sender="DPD <noreply@dpd.co.uk>",
        subject="Your IKEA parcel is out for delivery today between 10:00 and 11:00",
        date="2026-12-19T08:00:00+00:00",
        text_body="Parcel number: 15509998887777. Containing your BILLY Bookcase White.",
        html_body="",
    )
    res = run_async(
        parse_email(
            msg,
            ai_mode=AI_MODE_GEMINI,
            ai_model="gemini-2.5-flash",
            ai_api_key="test-key",
            http_post=fake_post,
            http_get=fake_get,
        )
    )
    assert res is not None
    assert res.items_summary == "BILLY Bookcase White"
    assert len(calls) == 2
    llm_extractor._DISCOVERED_GEMINI_MODEL = None


def test_self_sent_email_without_order_or_tracking_is_ignored():
    msg = RawEmailMessage(
        uid="13",
        message_id="<self-1@example.com>",
        sender="Alex Shopper <shopper@example.com>",
        subject="Your order question",
        date="2026-12-19T08:00:00+00:00",
        text_body="Hi, just checking on your order from last week.",
        html_body="",
    )
    res = run_async(parse_email(msg, self_email="shopper@example.com"))
    assert res is None


def test_order_total_extraction_across_tiers():
    # Tier 2 UK regex on Amazon UK confirmation fixture (contains "Order total: £20.49")
    amz = parse_uk_rules(parse_eml_bytes(load_fixture_bytes("amazon_uk_confirmation.eml")))
    assert amz is not None
    assert amz.order_total == "£20.49"

    # Tier 1 Schema.org JSON-LD price + priceCurrency
    html = """
    <script type="application/ld+json">
    {
      "@context": "http://schema.org",
      "@type": "Order",
      "merchant": {"@type": "Organization", "name": "Demo Store"},
      "orderNumber": "DM-77",
      "price": "49.5",
      "priceCurrency": "GBP",
      "acceptedOffer": [{"@type": "Offer", "itemOffered": {"@type": "Product", "name": "Lamp"}}]
    }
    </script>
    """
    msg = RawEmailMessage(
        uid="99",
        message_id="<price-1@example.com>",
        sender="Demo Store <orders@demostore.example.co.uk>",
        subject="Order #DM-77 confirmed",
        date="2026-12-19T12:00:00+00:00",
        text_body="",
        html_body=html,
    )
    t1 = parse_schema_org(msg)
    assert t1 is not None
    assert t1.order_total == "£49.50"


def test_royal_mail_sender_clue_and_courier_llm_trigger():
    msg = RawEmailMessage(
        uid="100",
        message_id="<rm-clue-1@example.com>",
        sender="Royal Mail <no-reply@royalmail.com>",
        subject="Your Tracked 48 parcel is due today",
        date="2026-12-20T07:30:00+00:00",
        text_body="Sender: Cotswold Tea Co.\nTracking number: GB111222333GB\nDue today between 10:00 and 12:00.",
        html_body="",
    )
    res = parse_uk_rules(msg)
    assert res is not None
    assert res.carrier == CARRIER_ROYAL_MAIL
    assert res.retailer == "Cotswold Tea Co"

    # When NO sender clue exists, retailer falls back to Royal Mail -> must trigger Gemini fallback
    mystery = RawEmailMessage(
        uid="101",
        message_id="<rm-mystery-1@example.com>",
        sender="Royal Mail <no-reply@royalmail.com>",
        subject="Your parcel is due today",
        date="2026-12-20T07:30:00+00:00",
        text_body="Your Tracked 48 parcel GB444555666GB is due today.",
        html_body="",
    )
    llm_called = {"flag": False}

    async def fake_gemini(_url, _payload, _headers):
        llm_called["flag"] = True
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": (
                                    '{"is_order": true, "retailer": "Royal Mail", '
                                    '"items_summary": "Order items", '
                                    '"status": "out_for_delivery", "carrier": "Royal Mail", '
                                    '"confidence": 0.8}'
                                )
                            }
                        ]
                    }
                }
            ]
        }

    out = run_async(
        parse_email(
            mystery,
            ai_mode=AI_MODE_GEMINI,
            ai_api_key="test-key",
            http_post=fake_gemini,
        )
    )
    assert out is not None
    assert llm_called["flag"] is True


def test_royal_mail_delivery_is_due_date_and_direct_tracking_url():
    msg = RawEmailMessage(
        uid="102",
        message_id="<rm-due-1@example.com>",
        sender="Royal Mail <no-reply@royalmail.com>",
        subject="Your Royal Mail parcel is on its way",
        date="2026-12-19T08:00:00+00:00",
        text_body=(
            "We've received your parcel.\n"
            "Delivery is due: Monday, 21 December 2026*\n"
            "Delivery is estimated between: 11:00am and 3:00pm*\n"
            "Want to track your parcel? AB123456789GB\n"
        ),
        html_body='<a href="https://www.parcelforce.com/">Parcelforce</a><p>AB123456789GB</p>',
    )
    res = parse_uk_rules(msg)
    assert res is not None
    assert res.carrier == CARRIER_ROYAL_MAIL
    assert res.tracking_number == "AB123456789GB"
    assert res.expected_delivery_date == "2026-12-21"
    assert res.delivery_window == "11:00–15:00"
    assert res.tracking_url == "https://www.royalmail.com/track-your-item#/tracking-results/AB123456789GB"


def test_ebay_with_courier_status_and_skips_marketing_tracking_pixel():
    msg = RawEmailMessage(
        uid="103",
        message_id="<ebay-courier-1@example.com>",
        sender="eBay <ebay@ebay.com>",
        subject="Your package is now with its courier.",
        date="2026-12-18T08:00:00+00:00",
        text_body="Posted with Royal Mail. Order number: 11-22222-33333. Track package.",
        html_body=(
            '<img src="https://www.ebayadservices.com/marketingtracking/v1/impression?mkevt=4" />'
            '<p>Posted with Royal Mail. Order number: 11-22222-33333.</p>'
            '<a href="https://www.ebay.co.uk/vod/FetchOrderDetails?orderId=11-22222-33333">Track package</a>'
        ),
    )
    res = parse_uk_rules(msg)
    assert res is not None
    assert res.retailer == "eBay UK"
    assert res.carrier == CARRIER_ROYAL_MAIL
    assert res.status == STATUS_IN_TRANSIT
    assert res.tracking_url == "https://www.ebay.co.uk/vod/FetchOrderDetails?orderId=11-22222-33333"
