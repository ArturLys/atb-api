"""Offline unit tests and live public API smoke tests for atb-api."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import psutil
import pytest

from atb_api import (
    AsyncAtbClient,
    AtbClient,
    AtbProduct,
    AuthRequiredError,
    SessionStore,
    generate_pkce,
    normalize_phone,
)
from atb_api.models import product_from_multisearch
from atb_api.render import categories_to_html, products_to_html, products_to_markdown


def test_phone_and_pkce() -> None:
    assert normalize_phone("0731234567") == "+380731234567"
    assert normalize_phone("+380731234567") == "+380731234567"
    verifier, challenge = generate_pkce()
    assert len(verifier) == 128
    assert "=" not in challenge
    assert len(challenge) >= 43


def test_multisearch_parsing_and_render() -> None:
    sample_ms = {
        "total": 42,
        "results": {
            "item_groups": [
                {
                    "items": [
                        {
                            "id": "135089_1",
                            "name": "Молоко 0,9 кг Своя Лінія 1%",
                            "price": 52.6,
                            "brand": "Своя Лінія",
                            "is_presence": True,
                            "label": "Хіт",
                        }
                    ]
                }
            ]
        },
    }
    total, prods = AtbClient._parse_multisearch(sample_ms)
    assert total == 42
    assert len(prods) == 1
    assert prods[0].resolved_code == "135089"
    assert prods[0].current_price == 52.6

    md = products_to_markdown(prods, header="Milk")
    assert "135089" in md and "52.60 UAH" in md
    html_out = products_to_html(prods, title="Milk")
    assert "/product/135089" in html_out


def test_auth_required_and_order_safety_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ATB_TOKEN", raising=False)
    store = SessionStore(tmp_path / "atb_sess.json")
    client = AtbClient(city_id=433, shop_id=1679, session_store=store)
    with pytest.raises(AuthRequiredError):
        client.get_cart()

    with pytest.raises(ValueError, match="confirm_purchase=True"):
        client.create_order({"items": []})

    async def _async_guard() -> None:
        async with AsyncAtbClient(city_id=433, shop_id=1679, session_store=store, token="fake") as ac:
            with pytest.raises(ValueError, match="confirm_purchase=True"):
                await ac.create_order({"items": []})

    asyncio.run(_async_guard())


def test_oidc_verify_otp_uses_uid_and_saves_tokens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = SessionStore(tmp_path / "atb_otp.json")
    client = AtbClient(city_id=433, shop_id=1679, session_store=store)
    client.session.phone = "+380731234567"
    client.session.sms_token = "sms-jwt"

    class FakeResp:
        def __init__(self, status_code: int, payload: dict, headers: dict | None = None, url: str = "") -> None:
            self.status_code = status_code
            self._payload = payload
            self.headers = headers or {}
            self.url = url
            self.text = ""

        def json(self) -> dict:
            return self._payload

    class FakeSession:
        def request(self, method: str, url: str, **kwargs):  # type: ignore[no-untyped-def]
            if url.endswith("/auth/auth"):
                return FakeResp(200, {"uid": "uid-123"})
            if url.endswith("/interaction/uid-123/login"):
                return FakeResp(200, {"returnTo": "https://mobapp.atbmarket.com/auth/auth/uid-123"})
            if url.endswith("/auth/auth/uid-123"):
                return FakeResp(200, {"code": "auth-code-999"})
            if url.endswith("/auth/token"):
                return FakeResp(200, {"access_token": "acc-1", "refresh_token": "ref-1", "expires_in": 3600})
            raise AssertionError(f"Unexpected request: {method} {url}")

        def close(self) -> None:
            pass

    client._session = FakeSession()  # type: ignore[assignment]
    sess = client.verify_otp("429438")
    assert sess.access_token == "acc-1"
    assert sess.refresh_token == "ref-1"


def test_live_public_atb_and_low_memory(tmp_path: Path) -> None:
    # Public non-personal lookup: find Kyiv city shops or known public Lviv pickup store 1679 (city 433)
    store = SessionStore(tmp_path / "atb_live.json")
    with AtbClient(city_id=433, shop_id=1679, session_store=store) as client:
        cats = client.get_categories()
        assert len(cats) >= 15
        html_cats = categories_to_html(cats)
        assert "ATB Market Categories" in html_cats

        total, hits = client.search_products("молоко", limit=5)
        assert total > 0 and len(hits) > 0

        code = hits[0].resolved_code
        if code:
            ext = client.get_product(code)
            assert isinstance(ext, AtbProduct)
            assert ext.title

        promos = client.get_promotions()
        assert len(promos) > 0

        rss_mb = psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
        assert rss_mb < 160, f"Unexpectedly high RSS memory: {rss_mb:.1f} MB"


def test_build_pickup_order_payload_and_cancel_guards(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "pickup.json")
    client = AtbClient(city_id=433, shop_id=1679, session_store=store, token="tok")
    checkout_data = {
        "date": {"todayStart": 1796076000, "tomorrowStart": 1796162400},
        "paymethod": {"online": "abank", "cash": "cash"},
    }
    slots = [{"value": "68400-72000", "text": "19:00 - 20:00"}]

    # Translates human slot text and maps string preferences accurately
    payload = client.build_pickup_order_payload(
        checkout_data,
        slot="19:00 - 20:00",
        day="today",
        paymethod="cash",
        if_no_product="replace",
        own_bag=True,
        user_name="Test User",
        user_email="test@example.com",
        note="Без дзвінка",
        available_slots=slots,
    )
    assert payload == {
        "date": 1796076000,
        "slot": "68400-72000",
        "if_no_product": 1,
        "paymethod": "cash",
        "note": "Без дзвінка",
        "other_recipient_name": None,
        "other_recipient_phone": None,
        "delivery_entrance": None,
        "delivery_flat": None,
        "delivery_floor": None,
        "user_name": "Test User",
        "user_email": "test@example.com",
        "packs": 3,
    }

    with pytest.raises(ValueError, match="user_name and a valid user_email"):
        client.build_pickup_order_payload(
            checkout_data,
            slot="68400-72000",
            available_slots=slots,
        )

    with pytest.raises(ValueError, match="confirm_cancel=True"):
        client.cancel_order(12345)

    with pytest.raises(ValueError, match="confirm_purchase=True"):
        client.create_order(payload)
