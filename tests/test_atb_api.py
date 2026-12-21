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
from atb_api.render import cart_to_markdown, categories_to_html, products_to_html, products_to_markdown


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

        assert 1439 in [s.id for s in client.find_shops(city="Старий Самбір")]
        p1 = client.get_category_products(575, shop_id=200677, page=1)
        p2 = client.get_category_products(575, shop_id=200677, page=2)
        assert p1 and not {x.resolved_code for x in p1} & {x.resolved_code for x in p2}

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


# ---- Fixes from a live session at Старий Самбір (2026-12-21); fixtures mirror real ATB payloads.

from atb_api.match import rank_products  # noqa: E402
from atb_api.models import CartState, PromotionAction  # noqa: E402

_SHOPS_RAW = {
    "items": [
        {"id": 1439, "shopId": 200677, "shop_num": 677, "street": "вул. Л. Галицького, буд. 3В",
         "city": {"city_id": 1553, "name_uk": "Старий Самбір", "name_ru": "Старый Самбир"}},
        {"id": 945, "shopId": 101178, "shop_num": 1178, "street": "площа Ринок, 15",
         "city": {"city_id": 977, "name_uk": "Самбір", "name_ru": "Самбор"}},
        {"id": 1679, "shopId": 101494, "shop_num": 1494, "street": "вул. Городоцька, 64",
         "city": {"city_id": 433, "name_uk": "Львів", "name_ru": "Львов"}},
    ]
}


def _offline_client(tmp_path: Path) -> AtbClient:
    client = AtbClient(city_id=433, shop_id=1679, session_store=SessionStore(tmp_path / "s.json"))
    client._cache_shops(_SHOPS_RAW)
    return client


def test_city_names_typos_and_any_shop_id(tmp_path: Path) -> None:
    client = _offline_client(tmp_path)
    assert len(client.get_all_shops()) == 3  # /shopsaddresses answers {"items": [...]}

    def ids(city: str) -> list[int]:
        return [s.id for s in client.find_shops(city=city)]

    assert ids("Старий Самбір") == [1439]
    assert ids("Самбір") == [945, 1439]  # exact city first, then the one containing it
    assert ids("Стрий Самбір") == [1439]  # typo
    assert ids("старий самбiр") == [1439]  # Latin i
    assert ids("Самбор") == [945]  # Russian name
    assert ids("Київ") == []
    assert [s.id for s in client.find_shops(street="Городоцька 64")] == [1679]

    # One shop, either id: the city comes from the shop, not from the pinned Lviv session.
    assert client.resolve_target(None, 1439) == (1553, 1439)
    assert client.resolve_target(None, 200677) == (1553, 1439)
    assert client.resolve_target(433, 1439) == (1553, 1439)
    assert client.resolve_target() == (433, 1679)


def test_search_hit_discount_comes_from_oldprice_not_label() -> None:
    raw = {"total": 2, "results": {"item_groups": [{
        "category": {"id": "424", "name": "М'ясні та рибні консерви"},
        "items": [
            {"id": "171690_1", "name": "Консерви 185 г Своя Лінія Тунець", "price": 35.9, "oldprice": 65.9, "label": "Хіт"},
            {"id": "63121_1", "name": "Крупа 1 кг Розумний вибір рис", "price": 54.9, "label": "Хіт"},
        ],
    }]}}
    _, (tuna, rice) = AtbClient._parse_multisearch(raw)
    assert tuna.was_price == 65.9 and tuna.discountText == "-46%" and tuna.on_sale
    assert rice.was_price is None and rice.discountText is None and not rice.on_sale
    assert tuna.categoryId == "424" and tuna.fromSearchIndex


def test_catalog_join_gives_shop_price_and_flags_unstocked() -> None:
    hits = [
        AtbProduct(productCode=120014, title="Чіпси 60г", newPrice=19.9, categoryId="575", fromSearchIndex=True),
        AtbProduct(productCode=999, title="Чіпси 30г", newPrice=10.0, categoryId="575", fromSearchIndex=True),
        AtbProduct(productCode=5, title="Інше", newPrice=1.0, categoryId="1", fromSearchIndex=True),
    ]
    rows = {"575": [{"productCode": 120014, "title": "Чіпси 60г", "newPrice": "20.30", "oldPrice": 0, "inStockQuantity": 60}]}
    chips, gone, unknown = AtbClient._with_catalog_rows(hits, rows)
    assert chips.current_price == 20.30 and chips.inStockQuantity == 60 and not chips.fromSearchIndex
    assert gone.fromSearchIndex and gone.stockStatus == "not in shop catalog"
    assert unknown.stockStatus is None  # its catalog was not fetched: no claim either way


def test_rank_puts_the_named_product_first() -> None:
    def p(title: str, cat: str) -> AtbProduct:
        return AtbProduct(title=title, categoryName=cat)

    rice = rank_products([p("Серветки паперові з малюнком", "Серветки"), p("Крупа 1 кг рис довгозернистий", "Крупи")], "рис")
    assert rice[0].title.startswith("Крупа")
    nuts = rank_products([p("Паста 350 г Nutella горіхова", "Пасти шоколадно-горіхові"), p("Мигдаль 120 г", "Горіхи, сухофрукти")], "горіхи")
    assert nuts[0].title.startswith("Мигдаль")
    bananas = rank_products([p("Каша 240 г Gerber банан", "Дитяче харчування"), p("Банан", "Фрукти")], "банани")
    assert bananas[0].title == "Банан"
    thighs = rank_products([p("Яйце куряче 10 шт", "Яйця"), p("Стегно кypчaт-бpойлepів", "М'ясо")], "стегно куряче")
    assert thighs[0].title.startswith("Стегно")


def test_unit_price_promo_view_and_paging() -> None:
    fillet = AtbProduct(title="Філе Своя лінія куряче", newPrice="339.89", oldPrice="461.79", quantityType="кг")
    assert fillet.unit_price == (339.89, "kg") and fillet.on_sale
    tuna = AtbProduct(title="Консерви 185 г Тунець", newPrice="35.90", oldPrice="65.90")
    full = AtbProduct(title="Рис 1 кг", newPrice="54.90", oldPrice=0)
    assert [x.title for x in AtbClient.promo_view([fillet, full, tuna])] == [tuna.title, fillet.title]
    assert AtbClient.paginate(list(range(42)), 2, 40) == [40, 41]
    assert AtbClient.paginate(list(range(42)), None, 40) == list(range(42))


def test_cart_totals_and_promo_end_date() -> None:
    cart = CartState.model_validate({
        "items": [{"productCode": 1331, "title": "Живчик", "newPrice": "42.50", "inCartQuantity": 2}],
        "totalSum": 85, "dicsountSimple": 46.8, "minSumOrder": 199,
    })
    assert cart.total == 85.0 and cart.items[0].quantity == 2
    md = cart_to_markdown(cart)
    assert "× 2" in md and "**Total: 85.00 UAH**" in md and "minimum order 199" in md

    promo = PromotionAction.model_validate({"id": 551, "title": "Jacobs", "endDate": "23.12.2026 00:00:00",
                                            "description": "<p>Діє до 22 грудня&nbsp;включно</p>"})
    assert promo.last_day == "22.12.2026"
    assert promo.description_text == "Діє до 22 грудня включно"
