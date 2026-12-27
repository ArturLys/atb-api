"""Sync and async pure-HTTP clients for ATB Market (Ukraine) via curl_cffi."""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

from curl_cffi import requests as cffi_requests

from .exceptions import ApiResponseError, AtbError, AuthRequiredError, ShopRequiredError
from .models import (
    AtbProduct,
    AtbShop,
    CartState,
    CategoryNode,
    OtpChallenge,
    PromotionAction,
    product_from_multisearch,
    unit_price_key,
)
from .match import best_matches, norm, query_words, rank_products, relevance, stems
from .planner import find_similar
from .session import AtbSession, SessionStore, generate_pkce, normalize_phone

ONLINE_STORE_URL = "https://api.zakaz.atbmarket.com/api/v3"
OIDC_URL = "https://mobapp.atbmarket.com/auth"
REGISTER_URL = "https://mobapp.atbmarket.com/register"
MULTISEARCH_URL = "https://api.multisearch.io/"
OFFERS_API_URL = "https://offers.atbmarket.com/Offers_API_Client/api/client-promotions/v1"
USER_PROFILE_URL = "https://clientstorage.atbmarket.com"
CHECKS_API_URL = "https://ereceipt.atbmarket.com/EReceipt_MP/eReceipts/1.0"
BARCODES_API_URL = "https://customer.atbmarket.com/CustomerAPI/6/api"

DEFAULT_TESTZONE_TOKEN = "VF63PZSVqnKypU"
REGISTER_BASIC_AUTH = "Basic cmVnX3VzZXI6YmFzaWMqODhwYXNzd29yZCFwcm9kOTk="
OFFERS_API_KEY = "350fa845-82d3-4b1d-ba07-38581342fe1c"
MULTISEARCH_SITE_ID = 11280
MULTISEARCH_API_KEY = "63a6d0a760fd2d0562c4061b78e64754"
# multisearch ignores page/limit/offset; `categories` caps the hits per category group (default ~4, 10 total).
MULTISEARCH_GROUP_CAP = 100

SHOPS_TTL = 3600.0
CATALOG_TTL = 600.0
CATALOG_PAGE_SIZE = 40

NOT_IN_SHOP = "немає в цьому магазині"
ADULTS_ONLY = "18+, увімкни ATB_OVER_18"

NO_CACHE_HEADERS = {
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Expires": "0",
}

PACKAGING_DEFAULT = 1
PACKAGING_OWN_BAG = 3
IF_NO_PRODUCT_MAP: dict[str, int] = {
    "1": 1,
    "replace": 1,
    "замінити": 1,
    "2": 2,
    "remove": 2,
    "видалити": 2,
    "3": 3,
    "call": 3,
    "зателефонувати": 3,
}


class _AtbBase:
    """Shared request/response, OIDC PKCE, and schema helpers for sync & async clients."""

    def __init__(
        self,
        *,
        city_id: int | None = None,
        shop_id: int | None = None,
        token: str | None = None,
        is_over_18: bool | None = None,
        testzone_token: str | None = None,
        impersonate: str = "chrome",
        session_store: SessionStore | None = None,
        timeout: float = 25.0,
    ) -> None:
        self.session_store = session_store or SessionStore()
        self.session: AtbSession = self.session_store.load()
        if token:
            self.session.access_token = token
        if city_id is not None:
            self.session.city_id = int(city_id)
        if shop_id is not None:
            self.session.shop_id = int(shop_id)
        if is_over_18 is not None:
            self.session.is_over_18 = bool(is_over_18)

        self.testzone_token = (
            testzone_token
            or os.environ.get("ATB_TESTZONE_TOKEN")
            or DEFAULT_TESTZONE_TOKEN
        )
        self.impersonate = impersonate
        self.timeout = timeout
        self._shops: list[AtbShop] | None = None
        self._shops_at = 0.0
        self._tree: tuple[float, bool, list[CategoryNode]] | None = None
        self._catalogs: dict[tuple[int, int, int, bool], tuple[float, list[dict[str, Any]]]] = {}

    def _session_target(
        self,
        city_id: int | None = None,
        shop_id: int | None = None,
    ) -> tuple[int, int]:
        cid = city_id if city_id is not None else self.session.city_id
        sid = shop_id if shop_id is not None else self.session.shop_id
        if cid is None or sid is None:
            raise ShopRequiredError(
                "city_id and shop_id are required (pass them explicitly, set ATB_CITY_ID / "
                "ATB_SHOP_ID, or run 'atb set-shop --city-id <ID> --shop-id <ID>')."
            )
        return int(cid), int(sid)

    @staticmethod
    def _find_shop(shops: list[AtbShop], ref: int | str | None) -> AtbShop | None:
        """Match a shop by its catalog id (1439) or its 6-digit shopId (200677)."""
        if ref is None or not str(ref).strip().isdigit():
            return None
        num = int(ref)
        return next((s for s in shops if s.id == num), None) or next((s for s in shops if s.shopId == num), None)

    def _pick_target(self, shops: list[AtbShop], city_id: int | None, shop_id: int | None) -> tuple[int, int]:
        """(cityId, shop.id) for the given or pinned shop; the shop's own city wins over city_id."""
        ref = shop_id if shop_id is not None else self.session.shop_id
        shop = self._find_shop(shops, ref)
        if shop is not None and shop.city_id is not None:
            return int(shop.city_id), int(shop.id)
        return self._session_target(city_id, shop_id)

    def _shops_cached(self) -> list[AtbShop] | None:
        return self._shops if self._shops is not None and time.time() - self._shops_at < SHOPS_TTL else None

    def _tree_cached(self) -> list[CategoryNode] | None:
        hit = self._tree
        return hit[2] if hit and hit[1] == self.session.is_over_18 and time.time() - hit[0] < SHOPS_TTL else None

    def _cache_tree(self, raw: Any) -> list[CategoryNode]:
        tree = self._parse_categories(raw)
        self._tree = (time.time(), self.session.is_over_18, tree)
        return tree

    def _age_params(self) -> dict[str, str]:
        return {"isOver18": str(self.session.is_over_18).lower()}

    def _cache_shops(self, raw: Any) -> list[AtbShop]:
        self._shops, self._shops_at = self._parse_shops(raw), time.time()
        return self._shops

    @staticmethod
    def _city_choices(shops: list[AtbShop]) -> dict[int, list[str | None]]:
        out: dict[int, list[str | None]] = {}
        for s in shops:
            if s.city_id is not None:
                out.setdefault(s.city_id, [s.city.get("name_uk"), s.city.get("name_ru")])
        return out

    @classmethod
    def _filter_shops(cls, shops: list[AtbShop], *, city: str | None, street: str | None, limit: int) -> list[AtbShop]:
        if city and city.strip():
            order = {cid: i for i, cid in enumerate(best_matches(city, cls._city_choices(shops)))}
            shops = sorted((s for s in shops if s.city_id in order), key=lambda s: order[s.city_id])
        if street and street.strip():
            sq = norm(street)
            shops = [s for s in shops if sq in norm(s.street)]
        return shops[:limit]

    @staticmethod
    def paginate(items: list[Any], page: int | None, per_page: int) -> list[Any]:
        """ATB returns whole lists (catalog, search); pages are cut locally. page=None keeps everything."""
        if page is None:
            return items
        start = (max(1, int(page)) - 1) * per_page
        return items[start : start + per_page]

    def _catalog_cached(self, key: tuple[int, int, int, bool]) -> list[dict[str, Any]] | None:
        hit = self._catalogs.get(key)
        return hit[1] if hit and time.time() - hit[0] < CATALOG_TTL else None

    def _cache_catalog(self, key: tuple[int, int, int, bool], raw: Any) -> list[dict[str, Any]]:
        rows = [r for r in (raw.get("products", []) if isinstance(raw, dict) else []) if isinstance(r, dict)]
        self._catalogs[key] = (time.time(), rows)
        return rows

    @staticmethod
    def _with_catalog_rows(products: list[AtbProduct], rows_by_cat: dict[str, list[dict[str, Any]]]) -> list[AtbProduct]:
        """Swap search-index hits for the shop's own catalog cards (the prices the cart charges, stock, discount).
        A hit missing from a fetched catalog is not sold at that shop right now; it keeps its index price."""
        index = {cat: {str(r.get("productCode")): r for r in rows} for cat, rows in rows_by_cat.items()}
        out: list[AtbProduct] = []
        for p in products:
            cat_rows = index.get(str(p.categoryId))
            row = cat_rows.get(p.resolved_code) if cat_rows is not None else None
            if row is None:
                out.append(p.model_copy(update={"stockStatus": NOT_IN_SHOP}) if cat_rows is not None else p)
                continue
            out.append(AtbProduct.model_validate(
                {**row, "brand": p.brand, "url": p.url, "categoryId": p.categoryId, "categoryName": p.categoryName}
            ))
        return out

    def _needs_age_check(self, products: list[AtbProduct]) -> bool:
        return not self.session.is_over_18 and any(p.stockStatus == NOT_IN_SHOP for p in products)

    @staticmethod
    def _label_adult(products: list[AtbProduct], tree: list[CategoryNode]) -> list[AtbProduct]:
        """Alcohol and tobacco aisles are left out of the category tree until isOver18 is set: say so, not "not sold"."""
        visible = {str(n.id) for c in tree for n in (c, *c.nested)}
        return [
            p.model_copy(update={"stockStatus": ADULTS_ONLY})
            if p.stockStatus == NOT_IN_SHOP and str(p.categoryId) not in visible else p
            for p in products
        ]

    @staticmethod
    def _sold_out_last(products: list[AtbProduct]) -> list[AtbProduct]:
        """Keep the ranking, but a page should open with what is on the shelf."""
        return sorted(products, key=lambda p: p.inStockQuantity is None or p.inStockQuantity <= 0)

    @staticmethod
    def _search_params(query: str, shop_id: int) -> dict[str, Any]:
        return {
            "id": MULTISEARCH_SITE_ID,
            "key": MULTISEARCH_API_KEY,
            "lang": "uk",
            "query": query,
            "q": query,
            "location": int(shop_id),
            "categories": MULTISEARCH_GROUP_CAP,
        }

    @staticmethod
    def _merge_unique(lists: list[Any]) -> list[AtbProduct]:
        seen: set[str] = set()
        out: list[AtbProduct] = []
        for lst in lists:
            for p in lst if isinstance(lst, list) else []:
                if p.resolved_code not in seen:
                    seen.add(p.resolved_code)
                    out.append(p)
        return out

    @staticmethod
    def promo_view(products: list[AtbProduct], query: str = "") -> list[AtbProduct]:
        """Only really discounted items, cheapest per kg / L first (ATB's own percentages are inflated);
        with a query, items that are the searched product stay ahead of ones that merely mention it."""
        st = stems(query)
        return sorted((p for p in products if p.on_sale), key=lambda p: (relevance(p, st)[0] if st else 0, unit_price_key(p)))

    @property
    def _bearer_token(self) -> str | None:
        """Return JWT token expected by ATB APIs (id_token first, access_token fallback)."""
        return self.session.id_token or self.session.access_token

    def _store_headers(
        self,
        *,
        require_auth: bool = False,
        shop_id: int | None = None,
        extra: dict[str, str] | None = None,
    ) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "testzonetoken": self.testzone_token,
        }
        resolved_shop = shop_id if shop_id is not None else self.session.shop_id
        if resolved_shop is not None:
            headers["Shop-ID"] = str(resolved_shop)
        tok = self._bearer_token
        if require_auth:
            if not tok:
                raise AuthRequiredError(
                    "Authentication required. Run 'atb login --phone +380XXXXXXXXX' "
                    "or set ATB_TOKEN."
                )
            headers["Authorization"] = f"Bearer {tok}"
        elif tok:
            headers["Authorization"] = f"Bearer {tok}"
        if extra:
            headers.update(extra)
        return headers

    def _target_params(
        self,
        params: dict[str, Any] | None = None,
        *,
        city_id: int | None = None,
        shop_id: int | None = None,
        include_target: bool = True,
    ) -> dict[str, Any]:
        merged = dict(params or {})
        if include_target:
            cid = city_id if city_id is not None else self.session.city_id
            sid = shop_id if shop_id is not None else self.session.shop_id
            if cid is not None:
                merged.setdefault("cityId", int(cid))
            if sid is not None:
                merged.setdefault("shopId", int(sid))
            merged.setdefault("isOver18", str(self.session.is_over_18).lower())
        return {k: v for k, v in merged.items() if v is not None}

    @staticmethod
    def _parse_response(resp: Any, *, allow_redirect: bool = False) -> Any:
        try:
            data = resp.json()
        except Exception:
            data = resp.text
        if resp.status_code >= 400 or (not allow_redirect and resp.status_code >= 300):
            if isinstance(data, dict):
                msg = str(data.get("message") or data.get("error_description") or data.get("error") or data)
            else:
                msg = str(data)[:250]
            raise ApiResponseError(resp.status_code, msg, payload=data)
        return data

    def _save_otp_challenge(self, phone: str, raw: Any) -> OtpChallenge:
        data = raw if isinstance(raw, dict) else {}
        sms_token = str(data.get("token") or "")
        if not sms_token:
            raise ApiResponseError(200, "No SMS token returned by /register/login", payload=raw)
        exp = None
        # Decode JWT exp if present without adding extra JWT dependencies.
        parts = sms_token.split(".")
        if len(parts) >= 2:
            import base64
            import json as _json

            try:
                pad = "=" * ((4 - len(parts[1]) % 4) % 4)
                claims = _json.loads(base64.urlsafe_b64decode(parts[1] + pad))
                if isinstance(claims.get("exp"), (int, float)):
                    exp = float(claims["exp"])
            except Exception:
                exp = None
        self.session.phone = phone
        self.session.sms_token = sms_token
        self.session.sms_token_expires_at = exp
        self.session_store.save(self.session)
        return OtpChallenge(phone=phone, sms_token=sms_token, expires_at=exp)

    @staticmethod
    def _extract_auth_code(resp: Any, data: Any) -> str:
        if isinstance(data, dict) and data.get("code"):
            return str(data["code"])
        loc = resp.headers.get("Location") or resp.headers.get("location") or str(resp.url)
        q = parse_qs(urlparse(loc).query)
        if q.get("code"):
            return str(q["code"][0])
        raise ApiResponseError(resp.status_code, "Failed to extract OIDC auth code", payload=data)

    def _apply_oidc_tokens(self, phone: str, raw: Any) -> AtbSession:
        data = raw if isinstance(raw, dict) else {}
        access = data.get("access_token")
        if not access:
            raise ApiResponseError(200, "No access_token returned by /auth/token", payload=raw)
        self.session.access_token = str(access)
        if data.get("refresh_token"):
            self.session.refresh_token = str(data["refresh_token"])
        if data.get("id_token"):
            self.session.id_token = str(data["id_token"])
        if isinstance(data.get("expires_in"), (int, float)):
            self.session.expires_at = time.time() + float(data["expires_in"])
        self.session.phone = phone
        self.session.sms_token = None
        self.session_store.save(self.session)
        return self.session

    @staticmethod
    def _parse_shops(raw: Any) -> list[AtbShop]:
        rows = raw if isinstance(raw, list) else (raw.get("items") or raw.get("shops") or raw.get("data") or []) if isinstance(raw, dict) else []
        return [AtbShop.model_validate(r) for r in rows if isinstance(r, dict)]

    @staticmethod
    def _parse_categories(raw: Any) -> list[CategoryNode]:
        rows = raw if isinstance(raw, list) else raw.get("categories", raw.get("data", [])) if isinstance(raw, dict) else []
        return [CategoryNode.model_validate(r) for r in rows if isinstance(r, dict)]

    @staticmethod
    def _parse_multisearch(raw: Any, *, limit: int | None = None) -> tuple[int, list[AtbProduct]]:
        if not isinstance(raw, dict):
            return 0, []
        total = int(raw.get("total") or 0)
        results = raw.get("results")
        groups = results.get("item_groups") or [] if isinstance(results, dict) else []
        products: list[AtbProduct] = []
        seen: set[str] = set()
        for grp in groups:
            cat = grp.get("category") if isinstance(grp.get("category"), dict) else None
            for item in grp.get("items") or []:
                row = item[0] if isinstance(item, list) and item else item
                if not isinstance(row, dict):
                    continue
                prod = product_from_multisearch(row, cat)
                code = prod.resolved_code
                if code and code in seen:
                    continue
                if code:
                    seen.add(code)
                products.append(prod)
                if limit is not None and len(products) >= limit:
                    return total, products
        return total, products

    def _apply_pickup_result(self, cid: int, old_or_sid: int, res: Any) -> Any:
        self.session.city_id = cid
        if isinstance(res, dict) and res.get("oldShopId"):
            self.session.shop_id = int(res["oldShopId"])
        else:
            self.session.shop_id = old_or_sid
        self.session_store.save(self.session)
        return res

    def _profile_headers(self) -> dict[str, str]:
        tok = self._bearer_token
        if not tok:
            raise AuthRequiredError("Authentication required to access ATB user profile.")
        return {
            "Accept": "application/json",
            "API-Key": OFFERS_API_KEY,
            "Authorization": f"Bearer {tok}",
            "User-Agent": "okhttp/4.12.0",
        }

    @staticmethod
    def normalize_if_no_product(value: int | str) -> int:
        """Normalize ATB missing-item preference (1=replace no call, 2=remove, 3=call)."""
        key = str(value).strip().lower()
        if key not in IF_NO_PRODUCT_MAP:
            raise ValueError(
                f"Invalid if_no_product={value!r}. Expected 1/'replace', 2/'remove', or 3/'call'."
            )
        return IF_NO_PRODUCT_MAP[key]

    @staticmethod
    def build_pickup_order_payload(
        checkout_data: dict[str, Any],
        *,
        slot: str,
        day: str = "today",
        paymethod: str = "cash",
        if_no_product: int | str = 1,
        own_bag: bool = False,
        user_name: str = "",
        user_email: str = "",
        note: str = "",
        other_recipient_name: str | None = None,
        other_recipient_phone: str | None = None,
        available_slots: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Build exact ATB POST /checkout payload for store pickup ('Самовивіз')."""
        if day not in ("today", "tomorrow"):
            raise ValueError("day must be 'today' or 'tomorrow'.")
        dates = checkout_data.get("date") if isinstance(checkout_data, dict) else None
        date_val = (dates or {}).get("tomorrowStart" if day == "tomorrow" else "todayStart")
        if date_val is None:
            raise ValueError(f"Checkout data missing date window for day={day!r}.")

        allowed_pm = set((checkout_data.get("paymethod") or {}).values()) if isinstance(checkout_data, dict) else set()
        pm = str(paymethod).strip().lower()
        if pm not in ("cash", "abank") or (allowed_pm and pm not in allowed_pm):
            raise ValueError(f"Unsupported ATB paymethod={paymethod!r}. Allowed: {sorted(allowed_pm or {'cash', 'abank'})}.")

        resolved_slot = str(slot).strip()
        if not resolved_slot:
            raise ValueError("Time slot is required for ATB pickup checkout.")
        if available_slots:
            by_val = {str(s.get("value") or "").strip(): str(s.get("value") or "").strip() for s in available_slots}
            by_txt = {str(s.get("text") or "").strip(): str(s.get("value") or "").strip() for s in available_slots}
            if resolved_slot in by_val:
                resolved_slot = by_val[resolved_slot]
            elif resolved_slot in by_txt and by_txt[resolved_slot]:
                resolved_slot = by_txt[resolved_slot]
            else:
                opts = [f"{s.get('value')} ({s.get('text')})" for s in available_slots]
                raise ValueError(f"Invalid pickup slot {slot!r}. Available for {day}: {', '.join(opts)}")

        is_other = bool((other_recipient_name or "").strip() or (other_recipient_phone or "").strip())
        clean_name = user_name.strip()
        clean_email = user_email.strip()
        if not is_other and (not clean_name or "@" not in clean_email):
            raise ValueError(
                "ATB checkout requires user_name and a valid user_email when ordering for yourself "
                "(your ATB UserInfo profile currently has them unset)."
            )

        return {
            "date": date_val,
            "slot": resolved_slot,
            "if_no_product": _AtbBase.normalize_if_no_product(if_no_product),
            "paymethod": pm,
            "note": note.strip() or None,
            "other_recipient_name": (other_recipient_name or "").strip() or None,
            "other_recipient_phone": (other_recipient_phone or "").strip() or None,
            "delivery_entrance": None,
            "delivery_flat": None,
            "delivery_floor": None,
            "user_name": clean_name or ("-" if is_other else ""),
            "user_email": clean_email or ("-" if is_other else ""),
            "packs": PACKAGING_OWN_BAG if own_bag else PACKAGING_DEFAULT,
        }


class AsyncAtbClient(_AtbBase):
    """Asynchronous curl_cffi client for ATB Market."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._session: cffi_requests.AsyncSession | None = None

    async def __aenter__(self) -> AsyncAtbClient:
        self._ensure_session()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.aclose()

    def _ensure_session(self) -> cffi_requests.AsyncSession:
        if self._session is None:
            self._session = cffi_requests.AsyncSession(impersonate=self.impersonate, timeout=self.timeout)
        return self._session

    async def aclose(self) -> None:
        """Close the underlying curl_cffi AsyncSession."""
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def _store_request(
        self,
        method: str,
        path: str,
        *,
        require_auth: bool = False,
        include_target: bool = True,
        city_id: int | None = None,
        shop_id: int | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
    ) -> Any:
        s = self._ensure_session()
        url = f"{ONLINE_STORE_URL}/{path.lstrip('/')}"
        hdrs = self._store_headers(require_auth=require_auth, shop_id=shop_id)
        q = self._target_params(
            params,
            city_id=city_id,
            shop_id=shop_id,
            include_target=include_target,
        )
        resp = await s.request(method, url, headers=hdrs, params=q or None, json=json_body)
        return self._parse_response(resp)

    # ---- Auth (5-step OIDC PKCE) ----

    async def request_otp(self, phone: str) -> OtpChallenge:
        """Request SMS verification code via POST /register/login."""
        norm = normalize_phone(phone)
        s = self._ensure_session()
        resp = await s.request(
            "POST",
            f"{REGISTER_URL}/login",
            headers={"Authorization": REGISTER_BASIC_AUTH, "Accept": "application/json"},
            json={"phoneNumber": norm},
        )
        data = self._parse_response(resp)
        return self._save_otp_challenge(norm, data)

    async def verify_otp(
        self,
        otp: str,
        *,
        phone: str | None = None,
        sms_token: str | None = None,
    ) -> AtbSession:
        """Complete 5-step OIDC PKCE verification with SMS OTP and save tokens."""
        target_phone = normalize_phone(phone or self.session.phone or "")
        tok = sms_token or self.session.sms_token
        if not tok:
            raise AtbError("Missing sms_token. Call request_otp(phone) first.")

        s = self._ensure_session()
        verifier, challenge = generate_pkce()
        r_auth = await s.request(
            "GET",
            f"{OIDC_URL}/auth",
            params={
                "client_id": "third_mobile",
                "scope": "openid phone",
                "prompt": "login",
                "response_type": "code",
                "code_challenge_method": "S256",
                "code_challenge": challenge,
            },
            headers={"Accept": "application/json", **NO_CACHE_HEADERS},
            allow_redirects=True,
        )
        auth_data = self._parse_response(r_auth)
        login_uid = (
            (auth_data.get("uid") or auth_data.get("loginUID"))
            if isinstance(auth_data, dict)
            else None
        )
        if not login_uid:
            raise ApiResponseError(r_auth.status_code, "No uid/loginUID from /auth/auth", payload=auth_data)

        r_inter = await s.request(
            "POST",
            f"{OIDC_URL}/third_mobile/interaction/{login_uid}/login",
            data={"token": tok, "otp": str(otp).strip()},
            headers={"Accept": "application/json", **NO_CACHE_HEADERS},
        )
        inter_data = self._parse_response(r_inter)
        return_to = inter_data.get("returnTo") if isinstance(inter_data, dict) else None
        if not return_to:
            raise ApiResponseError(r_inter.status_code, "No returnTo from interaction/login", payload=inter_data)

        ret_url = return_to if str(return_to).startswith("http") else urljoin(f"{OIDC_URL}/", str(return_to).lstrip("/"))
        r_code = await s.request(
            "GET",
            ret_url,
            headers={"Accept": "application/json", **NO_CACHE_HEADERS},
            allow_redirects=False,
        )
        if r_code.status_code in (301, 302, 303, 307, 308):
            loc = r_code.headers.get("Location") or r_code.headers.get("location") or ""
            if "code=" not in loc and loc:
                r_code = await s.request(
                    "GET",
                    urljoin(ret_url, loc),
                    headers={"Accept": "application/json", **NO_CACHE_HEADERS},
                    allow_redirects=False,
                )
        code_data = self._parse_response(r_code, allow_redirect=True)
        auth_code = self._extract_auth_code(r_code, code_data)

        r_tok = await s.request(
            "POST",
            f"{OIDC_URL}/token",
            data={
                "code": auth_code,
                "code_verifier": verifier,
                "grant_type": "authorization_code",
                "client_id": "third_mobile",
            },
            headers={"Accept": "application/json"},
        )
        tok_data = self._parse_response(r_tok)
        return self._apply_oidc_tokens(target_phone, tok_data)

    async def refresh_auth(self) -> AtbSession:
        """Refresh access_token using persisted refresh_token."""
        if not self.session.refresh_token:
            raise AuthRequiredError("No refresh_token saved. Re-authenticate with OTP.")
        s = self._ensure_session()
        resp = await s.request(
            "POST",
            f"{OIDC_URL}/token",
            data={
                "refresh_token": self.session.refresh_token,
                "grant_type": "refresh_token",
                "client_id": "third_mobile",
            },
            headers={"Accept": "application/json"},
        )
        data = self._parse_response(resp)
        return self._apply_oidc_tokens(self.session.phone or "", data)

    # ---- Public Discovery & Catalog ----

    async def get_all_shops(self, *, refresh: bool = False) -> list[AtbShop]:
        """List all ATB Market shops nationwide (cached for an hour)."""
        cached = None if refresh else self._shops_cached()
        if cached is not None:
            return cached
        return self._cache_shops(await self._store_request("GET", "/shopsaddresses", include_target=False))

    async def resolve_shop(self, shop_ref: int | str) -> AtbShop | None:
        """Find a shop by catalog id (1439) or 6-digit shopId (200677)."""
        return self._find_shop(await self.get_all_shops(), shop_ref)

    async def resolve_target(self, city_id: int | None = None, shop_id: int | None = None) -> tuple[int, int]:
        """(cityId, shop.id) for a shop given by either id; the city comes from the shop itself."""
        try:
            shops = await self.get_all_shops()
        except AtbError:
            shops = []
        return self._pick_target(shops, city_id, shop_id)

    async def find_shops(
        self,
        *,
        city: str | None = None,
        street: str | None = None,
        limit: int = 25,
    ) -> list[AtbShop]:
        """Search all ATB shops by city name (typos tolerated) and/or street fragment."""
        return self._filter_shops(await self.get_all_shops(), city=city, street=street, limit=limit)

    async def find_city_ids(self, city: str) -> list[int]:
        """cityIds whose name matches (exact, partial, then closest spelling)."""
        return [int(c) for c in best_matches(city, self._city_choices(await self.get_all_shops()))]

    async def get_pickup_shops(self, city_id: int | None = None) -> list[AtbShop]:
        """List ATB self-pickup shops in a given cityId."""
        cid = city_id if city_id is not None else self.session.city_id
        if cid is None:
            raise ShopRequiredError("city_id is required to list pickup shops.")
        raw = await self._store_request(
            "POST",
            "/receiving/get-pickup-shops",
            include_target=False,
            json_body={"cityId": int(cid)},
        )
        return self._parse_shops(raw)

    async def get_delivery_types(self) -> Any:
        """Fetch supported ATB delivery methods."""
        return await self._store_request("GET", "/receiving/get-delivery-types", include_target=False)

    async def get_categories(self) -> list[CategoryNode]:
        """Fetch ATB top-level and nested catalog categories."""
        cached = self._tree_cached()
        if cached is not None:
            return cached
        return self._cache_tree(await self._store_request("GET", "/catalog/list", include_target=False, params=self._age_params()))

    async def _catalog_rows(self, cid: int, sid: int, category_id: int | str) -> list[dict[str, Any]]:
        key = (cid, sid, int(category_id), self.session.is_over_18)
        cached = self._catalog_cached(key)
        if cached is not None:
            return cached
        raw = await self._store_request("GET", f"/catalog/{category_id}", city_id=cid, shop_id=sid)
        return self._cache_catalog(key, raw)

    async def get_category_products(
        self,
        category_id: int,
        *,
        city_id: int | None = None,
        shop_id: int | None = None,
        page: int | None = None,
        per_page: int = CATALOG_PAGE_SIZE,
    ) -> list[AtbProduct]:
        """Products in a category for one shop. ATB sends the whole category at once; page cuts it locally."""
        cid, sid = await self.resolve_target(city_id, shop_id)
        rows = await self._catalog_rows(cid, sid, category_id)
        return self.paginate([AtbProduct.model_validate(r) for r in rows], page, per_page)

    async def get_promotions(
        self,
        *,
        city_id: int | None = None,
        shop_id: int | None = None,
    ) -> list[PromotionAction]:
        """Active promo campaigns for a store (each with up to 5 sample products, no end date)."""
        cid, sid = await self.resolve_target(city_id, shop_id)
        raw = await self._store_request("GET", "/promo/actions", city_id=cid, shop_id=sid)
        rows = raw if isinstance(raw, list) else raw.get("actions", raw.get("data", [])) if isinstance(raw, dict) else []
        return [PromotionAction.model_validate(r) for r in rows if isinstance(r, dict)]

    async def get_promotion(
        self,
        promo_id: int,
        *,
        city_id: int | None = None,
        shop_id: int | None = None,
        limit: int = 500,
    ) -> PromotionAction:
        """One campaign with its endDate, description and up to `limit` products at the shop."""
        cid, sid = await self.resolve_target(city_id, shop_id)
        raw = await self._store_request(
            "GET", f"/promo/actions/{promo_id}", city_id=cid, shop_id=sid, params={"limit": limit}
        )
        return PromotionAction.model_validate(raw)

    async def _search_index(self, query: str, shop_id: int) -> list[AtbProduct]:
        s = self._ensure_session()
        resp = await s.request(
            "GET", MULTISEARCH_URL, params=self._search_params(query, shop_id), headers={"Accept": "application/json"}
        )
        return self._parse_multisearch(self._parse_response(resp))[1]

    async def _shop_cards(self, products: list[AtbProduct], cid: int, sid: int) -> list[AtbProduct]:
        cats = {str(p.categoryId) for p in products if p.categoryId is not None}
        rows = await asyncio.gather(*(self._catalog_rows(cid, sid, c) for c in cats), return_exceptions=True)
        cards = self._with_catalog_rows(products, {c: r for c, r in zip(cats, rows) if isinstance(r, list)})
        return self._label_adult(cards, await self.get_categories()) if self._needs_age_check(cards) else cards

    async def search_products(
        self,
        query: str,
        *,
        shop_id: int | None = None,
        page: int = 1,
        limit: int = 25,
        promo_only: bool = False,
    ) -> tuple[int, list[AtbProduct]]:
        """Search one shop: multisearch.io finds the items, the shop's catalog supplies their real price and stock.

        Returns (matches, this page). A phrase with no hit is retried word by word; hits are ranked by the
        query's words. promo_only keeps discounted items, cheapest per kg / L first.
        """
        if shop_id is None and self.session.shop_id is None:
            raise ShopRequiredError("shop_id is required for ATB product search.")
        cid, sid = await self.resolve_target(None, shop_id)
        hits = await self._search_index(query, sid)
        words = query_words(query)
        if not hits and len(words) > 1:
            parts = await asyncio.gather(*(self._search_index(w, sid) for w in words[:4]), return_exceptions=True)
            hits = self._merge_unique(list(parts))
        hits = rank_products(hits, query)
        if promo_only:
            hits = self.promo_view(await self._shop_cards(hits, cid, sid), query)
            return len(hits), self.paginate(hits, page, limit)
        return len(hits), self._sold_out_last(await self._shop_cards(self.paginate(hits, page, limit), cid, sid))

    async def get_product(
        self,
        product_code: int | str,
        *,
        city_id: int | None = None,
        shop_id: int | None = None,
    ) -> AtbProduct:
        """Fetch extended product details by ATB productCode."""
        cid, sid = await self.resolve_target(city_id, shop_id)
        raw = await self._store_request(
            "GET",
            f"/product/{product_code}/extended",
            city_id=cid,
            shop_id=sid,
        )
        return AtbProduct.model_validate(raw)

    async def get_substitutes(
        self,
        product: AtbProduct | int | str,
        *,
        city_id: int | None = None,
        shop_id: int | None = None,
        limit: int = 5,
    ) -> list[AtbProduct]:
        """In-stock products from the same aisle, closest to `product` (an extended card or a code) first."""
        if not isinstance(product, AtbProduct):
            product = await self.get_product(product, city_id=city_id, shop_id=shop_id)
        if product.categoryId is None:
            return []
        aisle = await self.get_category_products(int(product.categoryId), city_id=city_id, shop_id=shop_id)
        return find_similar(product, aisle, limit=limit)

    # ---- Authenticated: favourites, cart, receiving, time slots, orders & receipts ----

    async def get_favorites(self, *, city_id: int | None = None, shop_id: int | None = None) -> list[AtbProduct]:
        """The account's favourites ('Обране' in the app), priced for one shop."""
        cid, sid = await self.resolve_target(city_id, shop_id)
        raw = await self._store_request("GET", "/wishlist/list", require_auth=True, city_id=cid, shop_id=sid)
        return [AtbProduct.model_validate(r) for r in raw or [] if isinstance(r, dict)]

    async def set_favorite(self, product_code: int | str, favorite: bool = True) -> Any:
        """Add a product to the account's favourites, or take it out with favorite=False."""
        return await self._store_request(
            "POST",
            "/wishlist/add" if favorite else "/wishlist/remove",
            require_auth=True,
            json_body={"productCode": int(product_code)},
        )

    async def set_self_pickup(self, *, city_id: int | None = None, shop_id: int | None = None) -> Any:
        """Pin self-pickup store (accepts either catalog shop.id like 1679 or external shop.shopId like 101494)."""
        cid, sid = await self.resolve_target(city_id, shop_id)
        try:
            res = await self._store_request(
                "POST",
                "/receiving/set-self-pickup",
                require_auth=True,
                include_target=False,
                shop_id=sid,
                json_body={"cityId": cid, "shopId": sid},
            )
            return self._apply_pickup_result(cid, sid, res)
        except ApiResponseError as exc:
            if exc.status_code != 400:
                raise
            pickups = await self.get_pickup_shops(cid)
            match = next((s for s in pickups if s.id == sid and s.shopId), None)
            if not match or not match.shopId:
                raise
            res = await self._store_request(
                "POST",
                "/receiving/set-self-pickup",
                require_auth=True,
                include_target=False,
                shop_id=sid,
                json_body={"cityId": cid, "shopId": int(match.shopId)},
            )
            return self._apply_pickup_result(cid, sid, res)

    async def get_receiving_method(self) -> Any:
        """Return currently selected receiving method for the authenticated account."""
        return await self._store_request("GET", "/receiving/user-receiving-method", require_auth=True)

    async def get_cart(self, *, city_id: int | None = None, shop_id: int | None = None) -> CartState:
        """Fetch live shopping cart."""
        cid, sid = await self.resolve_target(city_id, shop_id)
        raw = await self._store_request("GET", "/cart", require_auth=True, city_id=cid, shop_id=sid)
        return CartState.model_validate(raw if isinstance(raw, dict) else {"items": raw or []})

    async def modify_cart(
        self,
        product_code: int | str,
        quantity: float | int,
        *,
        comment: str = "",
        city_id: int | None = None,
        shop_id: int | None = None,
    ) -> Any:
        """Add, update, or remove (quantity=0) an item in the ATB cart."""
        cid, sid = await self.resolve_target(city_id, shop_id)
        body = {
            "cityId": cid,
            "shopId": sid,
            "productCode": int(product_code) if str(product_code).isdigit() else str(product_code),
            "quantity": quantity,
            "comment": comment,
            "isOver18": self.session.is_over_18,
        }
        return await self._store_request(
            "POST",
            "/cart",
            require_auth=True,
            include_target=False,
            shop_id=sid,
            json_body=body,
        )

    async def clear_cart(self, *, city_id: int | None = None, shop_id: int | None = None) -> Any:
        """Clear all items from the ATB shopping cart."""
        cid, sid = await self.resolve_target(city_id, shop_id)
        return await self._store_request(
            "GET",
            "/cart/clear",
            require_auth=True,
            city_id=cid,
            shop_id=sid,
        )

    async def get_checkout_data(self, *, city_id: int | None = None, shop_id: int | None = None) -> Any:
        """Preview checkout options/totals (read-only, does not place order)."""
        cid, sid = await self.resolve_target(city_id, shop_id)
        return await self._store_request("GET", "/checkout/data", require_auth=True, city_id=cid, shop_id=sid)

    async def get_time_slots(
        self,
        *,
        day: str = "today",
        delivery_service: int | None = None,
        check_data: int | None = None,
        city_id: int | None = None,
        shop_id: int | None = None,
    ) -> Any:
        """Fetch available pickup/delivery time slots for 'today' or 'tomorrow'."""
        cid, sid = await self.resolve_target(city_id, shop_id)
        if check_data is None:
            cd = await self.get_checkout_data(city_id=cid, shop_id=sid)
            dates = cd.get("date") if isinstance(cd, dict) else {}
            check_data = (dates or {}).get("tomorrowStart" if day == "tomorrow" else "todayStart")
        if delivery_service is None:
            rec = await self.get_receiving_method()
            delivery_service = int(rec.get("receivingMethodId", 1)) if isinstance(rec, dict) else 1
        return await self._store_request(
            "GET",
            "/checkout/time-slots",
            require_auth=True,
            city_id=cid,
            shop_id=sid,
            params={"checkData": check_data, "deliveryService": delivery_service},
        )

    async def get_active_orders(self) -> Any:
        """List active online ATB orders."""
        return await self._store_request("GET", "/orders/active", require_auth=True)

    async def get_active_order(self, order_id: int | str) -> Any:
        """Fetch details for a single active ATB order (includes pickup receiving_code when ready)."""
        return await self._store_request("GET", f"/orders/active/{order_id}", require_auth=True)

    async def get_completed_orders(self) -> Any:
        """List completed online ATB orders."""
        return await self._store_request("GET", "/orders/completed", require_auth=True)

    async def get_order_statuses(self) -> Any:
        """Fetch ATB order status label mappings (requires auth)."""
        return await self._store_request("GET", "/orders/statuses", require_auth=True, include_target=False)

    async def get_profile(self) -> Any:
        """Fetch authenticated customer profile (/UserInfo from clientstorage.atbmarket.com)."""
        s = self._ensure_session()
        resp = await s.request("GET", f"{USER_PROFILE_URL}/UserInfo", headers=self._profile_headers())
        return self._parse_response(resp)

    async def get_cancel_reasons(self) -> Any:
        """Fetch ATB cancel reasons (/cabinet/get-cancel-payd-reasons). May return HTTP 403 if disabled."""
        return await self._store_request("GET", "/cabinet/get-cancel-payd-reasons", require_auth=True)

    async def cancel_order(
        self,
        order_id: int | str,
        *,
        reason: int | str | None = None,
        text: str = "",
        confirm_cancel: bool = False,
    ) -> Any:
        """Cancel an ATB order ONLY when confirm_cancel=True is passed explicitly."""
        if not confirm_cancel:
            raise ValueError("Refusing to cancel an ATB order without confirm_cancel=True.")
        body: dict[str, Any] = {
            "orderId": int(order_id) if str(order_id).isdigit() else str(order_id),
        }
        if reason is not None:
            body["reason"] = reason
        if text.strip():
            body["text"] = text.strip()
        return await self._store_request("POST", "/cabinet/cancel-order", require_auth=True, json_body=body)

    async def get_receipts(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        sort_by: str = "date",
        client_id: str | None = None,
    ) -> Any:
        """Fetch ATB digital e-receipts for the authenticated phone number."""
        tok = self._bearer_token
        if not tok:
            raise AuthRequiredError("Authentication required to fetch ATB receipts.")
        cid = client_id or self.session.phone
        if not cid:
            raise ValueError("Phone number/clientId required to query receipts.")
        s = self._ensure_session()
        resp = await s.request(
            "POST",
            f"{CHECKS_API_URL}/getReceipts",
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {tok}",
            },
            json={
                "clientId": cid,
                "checkSortBy": sort_by,
                "checkOffset": offset,
                "checkLimit": limit,
            },
        )
        return self._parse_response(resp)

    async def create_order(self, order_payload: dict[str, Any], *, confirm_purchase: bool = False) -> Any:
        """Submit a real order ONLY if confirm_purchase=True is explicitly provided."""
        if not confirm_purchase:
            raise ValueError("Refusing to submit a live ATB order without confirm_purchase=True.")
        return await self._store_request("POST", "/checkout", require_auth=True, json_body=order_payload)


class AtbClient(_AtbBase):
    """Synchronous curl_cffi client for ATB Market."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._session: cffi_requests.Session | None = None

    def __enter__(self) -> AtbClient:
        self._ensure_session()
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _ensure_session(self) -> cffi_requests.Session:
        if self._session is None:
            self._session = cffi_requests.Session(impersonate=self.impersonate, timeout=self.timeout)
        return self._session

    def close(self) -> None:
        """Close the underlying curl_cffi Session."""
        if self._session is not None:
            self._session.close()
            self._session = None

    def _store_request(
        self,
        method: str,
        path: str,
        *,
        require_auth: bool = False,
        include_target: bool = True,
        city_id: int | None = None,
        shop_id: int | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
    ) -> Any:
        s = self._ensure_session()
        url = f"{ONLINE_STORE_URL}/{path.lstrip('/')}"
        hdrs = self._store_headers(require_auth=require_auth, shop_id=shop_id)
        q = self._target_params(params, city_id=city_id, shop_id=shop_id, include_target=include_target)
        resp = s.request(method, url, headers=hdrs, params=q or None, json=json_body)
        return self._parse_response(resp)

    def request_otp(self, phone: str) -> OtpChallenge:
        """Request SMS verification code via POST /register/login."""
        norm = normalize_phone(phone)
        s = self._ensure_session()
        resp = s.request(
            "POST",
            f"{REGISTER_URL}/login",
            headers={"Authorization": REGISTER_BASIC_AUTH, "Accept": "application/json"},
            json={"phoneNumber": norm},
        )
        return self._save_otp_challenge(norm, self._parse_response(resp))

    def verify_otp(
        self,
        otp: str,
        *,
        phone: str | None = None,
        sms_token: str | None = None,
    ) -> AtbSession:
        """Complete 5-step OIDC PKCE verification with SMS OTP and save tokens."""
        target_phone = normalize_phone(phone or self.session.phone or "")
        tok = sms_token or self.session.sms_token
        if not tok:
            raise AtbError("Missing sms_token. Call request_otp(phone) first.")

        s = self._ensure_session()
        verifier, challenge = generate_pkce()
        r_auth = s.request(
            "GET",
            f"{OIDC_URL}/auth",
            params={
                "client_id": "third_mobile",
                "scope": "openid phone",
                "prompt": "login",
                "response_type": "code",
                "code_challenge_method": "S256",
                "code_challenge": challenge,
            },
            headers={"Accept": "application/json", **NO_CACHE_HEADERS},
            allow_redirects=True,
        )
        auth_data = self._parse_response(r_auth)
        login_uid = (
            (auth_data.get("uid") or auth_data.get("loginUID"))
            if isinstance(auth_data, dict)
            else None
        )
        if not login_uid:
            raise ApiResponseError(r_auth.status_code, "No uid/loginUID from /auth/auth", payload=auth_data)

        r_inter = s.request(
            "POST",
            f"{OIDC_URL}/third_mobile/interaction/{login_uid}/login",
            data={"token": tok, "otp": str(otp).strip()},
            headers={"Accept": "application/json", **NO_CACHE_HEADERS},
        )
        inter_data = self._parse_response(r_inter)
        return_to = inter_data.get("returnTo") if isinstance(inter_data, dict) else None
        if not return_to:
            raise ApiResponseError(r_inter.status_code, "No returnTo from interaction/login", payload=inter_data)

        ret_url = return_to if str(return_to).startswith("http") else urljoin(f"{OIDC_URL}/", str(return_to).lstrip("/"))
        r_code = s.request(
            "GET",
            ret_url,
            headers={"Accept": "application/json", **NO_CACHE_HEADERS},
            allow_redirects=False,
        )
        if r_code.status_code in (301, 302, 303, 307, 308):
            loc = r_code.headers.get("Location") or r_code.headers.get("location") or ""
            if "code=" not in loc and loc:
                r_code = s.request(
                    "GET",
                    urljoin(ret_url, loc),
                    headers={"Accept": "application/json", **NO_CACHE_HEADERS},
                    allow_redirects=False,
                )
        code_data = self._parse_response(r_code, allow_redirect=True)
        auth_code = self._extract_auth_code(r_code, code_data)

        r_tok = s.request(
            "POST",
            f"{OIDC_URL}/token",
            data={
                "code": auth_code,
                "code_verifier": verifier,
                "grant_type": "authorization_code",
                "client_id": "third_mobile",
            },
            headers={"Accept": "application/json"},
        )
        return self._apply_oidc_tokens(target_phone, self._parse_response(r_tok))

    def get_all_shops(self, *, refresh: bool = False) -> list[AtbShop]:
        """List all ATB Market shops nationwide (cached for an hour)."""
        cached = None if refresh else self._shops_cached()
        if cached is not None:
            return cached
        return self._cache_shops(self._store_request("GET", "/shopsaddresses", include_target=False))

    def resolve_shop(self, shop_ref: int | str) -> AtbShop | None:
        """Find a shop by catalog id (1439) or 6-digit shopId (200677)."""
        return self._find_shop(self.get_all_shops(), shop_ref)

    def resolve_target(self, city_id: int | None = None, shop_id: int | None = None) -> tuple[int, int]:
        """(cityId, shop.id) for a shop given by either id; the city comes from the shop itself."""
        try:
            shops = self.get_all_shops()
        except AtbError:
            shops = []
        return self._pick_target(shops, city_id, shop_id)

    def find_shops(self, *, city: str | None = None, street: str | None = None, limit: int = 25) -> list[AtbShop]:
        """Search all ATB shops by city name (typos tolerated) and/or street fragment."""
        return self._filter_shops(self.get_all_shops(), city=city, street=street, limit=limit)

    def find_city_ids(self, city: str) -> list[int]:
        """cityIds whose name matches (exact, partial, then closest spelling)."""
        return [int(c) for c in best_matches(city, self._city_choices(self.get_all_shops()))]

    def get_pickup_shops(self, city_id: int | None = None) -> list[AtbShop]:
        """List ATB self-pickup shops in a given cityId."""
        cid = city_id if city_id is not None else self.session.city_id
        if cid is None:
            raise ShopRequiredError("city_id is required to list pickup shops.")
        return self._parse_shops(
            self._store_request(
                "POST",
                "/receiving/get-pickup-shops",
                include_target=False,
                json_body={"cityId": int(cid)},
            )
        )

    def get_delivery_types(self) -> Any:
        """Fetch supported ATB delivery methods."""
        return self._store_request("GET", "/receiving/get-delivery-types", include_target=False)

    def get_categories(self) -> list[CategoryNode]:
        """Fetch ATB catalog categories."""
        cached = self._tree_cached()
        if cached is not None:
            return cached
        return self._cache_tree(self._store_request("GET", "/catalog/list", include_target=False, params=self._age_params()))

    def _catalog_rows(self, cid: int, sid: int, category_id: int | str) -> list[dict[str, Any]]:
        key = (cid, sid, int(category_id), self.session.is_over_18)
        cached = self._catalog_cached(key)
        if cached is not None:
            return cached
        return self._cache_catalog(key, self._store_request("GET", f"/catalog/{category_id}", city_id=cid, shop_id=sid))

    def get_category_products(
        self,
        category_id: int,
        *,
        city_id: int | None = None,
        shop_id: int | None = None,
        page: int | None = None,
        per_page: int = CATALOG_PAGE_SIZE,
    ) -> list[AtbProduct]:
        """Products in a category for one shop. ATB sends the whole category at once; page cuts it locally."""
        cid, sid = self.resolve_target(city_id, shop_id)
        rows = self._catalog_rows(cid, sid, category_id)
        return self.paginate([AtbProduct.model_validate(r) for r in rows], page, per_page)

    def get_promotions(self, *, city_id: int | None = None, shop_id: int | None = None) -> list[PromotionAction]:
        """Active promo campaigns for a store (each with up to 5 sample products, no end date)."""
        cid, sid = self.resolve_target(city_id, shop_id)
        raw = self._store_request("GET", "/promo/actions", city_id=cid, shop_id=sid)
        rows = raw if isinstance(raw, list) else raw.get("actions", raw.get("data", [])) if isinstance(raw, dict) else []
        return [PromotionAction.model_validate(r) for r in rows if isinstance(r, dict)]

    def get_promotion(
        self, promo_id: int, *, city_id: int | None = None, shop_id: int | None = None, limit: int = 500
    ) -> PromotionAction:
        """One campaign with its endDate, description and up to `limit` products at the shop."""
        cid, sid = self.resolve_target(city_id, shop_id)
        raw = self._store_request("GET", f"/promo/actions/{promo_id}", city_id=cid, shop_id=sid, params={"limit": limit})
        return PromotionAction.model_validate(raw)

    def _search_index(self, query: str, shop_id: int) -> list[AtbProduct]:
        resp = self._ensure_session().request(
            "GET", MULTISEARCH_URL, params=self._search_params(query, shop_id), headers={"Accept": "application/json"}
        )
        return self._parse_multisearch(self._parse_response(resp))[1]

    def _shop_cards(self, products: list[AtbProduct], cid: int, sid: int) -> list[AtbProduct]:
        rows: dict[str, list[dict[str, Any]]] = {}
        for c in {str(p.categoryId) for p in products if p.categoryId is not None}:
            try:
                rows[c] = self._catalog_rows(cid, sid, c)
            except AtbError:
                pass
        cards = self._with_catalog_rows(products, rows)
        return self._label_adult(cards, self.get_categories()) if self._needs_age_check(cards) else cards

    def search_products(
        self,
        query: str,
        *,
        shop_id: int | None = None,
        page: int = 1,
        limit: int = 25,
        promo_only: bool = False,
    ) -> tuple[int, list[AtbProduct]]:
        """Search one shop; same behaviour as AsyncAtbClient.search_products."""
        if shop_id is None and self.session.shop_id is None:
            raise ShopRequiredError("shop_id is required for ATB product search.")
        cid, sid = self.resolve_target(None, shop_id)
        hits = self._search_index(query, sid)
        words = query_words(query)
        if not hits and len(words) > 1:
            hits = self._merge_unique([self._search_index(w, sid) for w in words[:4]])
        hits = rank_products(hits, query)
        if promo_only:
            hits = self.promo_view(self._shop_cards(hits, cid, sid), query)
            return len(hits), self.paginate(hits, page, limit)
        return len(hits), self._sold_out_last(self._shop_cards(self.paginate(hits, page, limit), cid, sid))

    def get_product(
        self,
        product_code: int | str,
        *,
        city_id: int | None = None,
        shop_id: int | None = None,
    ) -> AtbProduct:
        """Fetch extended product details by ATB productCode."""
        cid, sid = self.resolve_target(city_id, shop_id)
        raw = self._store_request("GET", f"/product/{product_code}/extended", city_id=cid, shop_id=sid)
        return AtbProduct.model_validate(raw)

    def get_substitutes(
        self,
        product: AtbProduct | int | str,
        *,
        city_id: int | None = None,
        shop_id: int | None = None,
        limit: int = 5,
    ) -> list[AtbProduct]:
        """In-stock products from the same aisle, closest to `product` (an extended card or a code) first."""
        if not isinstance(product, AtbProduct):
            product = self.get_product(product, city_id=city_id, shop_id=shop_id)
        if product.categoryId is None:
            return []
        aisle = self.get_category_products(int(product.categoryId), city_id=city_id, shop_id=shop_id)
        return find_similar(product, aisle, limit=limit)

    # ---- Authenticated: favourites, cart, receiving, time slots, orders & receipts ----

    def get_favorites(self, *, city_id: int | None = None, shop_id: int | None = None) -> list[AtbProduct]:
        """The account's favourites ('Обране' in the app), priced for one shop."""
        cid, sid = self.resolve_target(city_id, shop_id)
        raw = self._store_request("GET", "/wishlist/list", require_auth=True, city_id=cid, shop_id=sid)
        return [AtbProduct.model_validate(r) for r in raw or [] if isinstance(r, dict)]

    def set_favorite(self, product_code: int | str, favorite: bool = True) -> Any:
        """Add a product to the account's favourites, or take it out with favorite=False."""
        return self._store_request(
            "POST",
            "/wishlist/add" if favorite else "/wishlist/remove",
            require_auth=True,
            json_body={"productCode": int(product_code)},
        )

    def set_self_pickup(self, *, city_id: int | None = None, shop_id: int | None = None) -> Any:
        """Pin self-pickup store (accepts either catalog shop.id like 1679 or external shop.shopId like 101494)."""
        cid, sid = self.resolve_target(city_id, shop_id)
        try:
            res = self._store_request(
                "POST",
                "/receiving/set-self-pickup",
                require_auth=True,
                include_target=False,
                shop_id=sid,
                json_body={"cityId": cid, "shopId": sid},
            )
            return self._apply_pickup_result(cid, sid, res)
        except ApiResponseError as exc:
            if exc.status_code != 400:
                raise
            pickups = self.get_pickup_shops(cid)
            match = next((s for s in pickups if s.id == sid and s.shopId), None)
            if not match or not match.shopId:
                raise
            res = self._store_request(
                "POST",
                "/receiving/set-self-pickup",
                require_auth=True,
                include_target=False,
                shop_id=sid,
                json_body={"cityId": cid, "shopId": int(match.shopId)},
            )
            return self._apply_pickup_result(cid, sid, res)

    def get_cart(self, *, city_id: int | None = None, shop_id: int | None = None) -> CartState:
        """Fetch live shopping cart."""
        cid, sid = self.resolve_target(city_id, shop_id)
        raw = self._store_request("GET", "/cart", require_auth=True, city_id=cid, shop_id=sid)
        return CartState.model_validate(raw if isinstance(raw, dict) else {"items": raw or []})

    def modify_cart(
        self,
        product_code: int | str,
        quantity: float | int,
        *,
        comment: str = "",
        city_id: int | None = None,
        shop_id: int | None = None,
    ) -> Any:
        """Add, update, or remove (quantity=0) an item in the cart."""
        cid, sid = self.resolve_target(city_id, shop_id)
        body = {
            "cityId": cid,
            "shopId": sid,
            "productCode": int(product_code) if str(product_code).isdigit() else str(product_code),
            "quantity": quantity,
            "comment": comment,
            "isOver18": self.session.is_over_18,
        }
        return self._store_request(
            "POST",
            "/cart",
            require_auth=True,
            include_target=False,
            shop_id=sid,
            json_body=body,
        )

    def clear_cart(self, *, city_id: int | None = None, shop_id: int | None = None) -> Any:
        """Clear ATB cart."""
        cid, sid = self.resolve_target(city_id, shop_id)
        return self._store_request("GET", "/cart/clear", require_auth=True, city_id=cid, shop_id=sid)

    def get_time_slots(
        self,
        *,
        day: str = "today",
        delivery_service: int | None = None,
        check_data: int | None = None,
        city_id: int | None = None,
        shop_id: int | None = None,
    ) -> Any:
        """Fetch available pickup/delivery time slots for 'today' or 'tomorrow'."""
        cid, sid = self.resolve_target(city_id, shop_id)
        if check_data is None:
            cd = self.get_checkout_data(city_id=cid, shop_id=sid)
            dates = cd.get("date") if isinstance(cd, dict) else {}
            check_data = (dates or {}).get("tomorrowStart" if day == "tomorrow" else "todayStart")
        if delivery_service is None:
            rec = self.get_receiving_method()
            delivery_service = int(rec.get("receivingMethodId", 1)) if isinstance(rec, dict) else 1
        return self._store_request(
            "GET",
            "/checkout/time-slots",
            require_auth=True,
            city_id=cid,
            shop_id=sid,
            params={"checkData": check_data, "deliveryService": delivery_service},
        )

    def get_active_orders(self) -> Any:
        return self._store_request("GET", "/orders/active", require_auth=True)

    def get_active_order(self, order_id: int | str) -> Any:
        """Fetch details for a single active ATB order (includes pickup receiving_code when ready)."""
        return self._store_request("GET", f"/orders/active/{order_id}", require_auth=True)

    def get_completed_orders(self) -> Any:
        return self._store_request("GET", "/orders/completed", require_auth=True)

    def get_order_statuses(self) -> Any:
        """Fetch ATB order status label mappings."""
        return self._store_request("GET", "/orders/statuses", require_auth=True, include_target=False)

    def get_profile(self) -> Any:
        """Fetch authenticated customer profile (/UserInfo from clientstorage.atbmarket.com)."""
        s = self._ensure_session()
        resp = s.request("GET", f"{USER_PROFILE_URL}/UserInfo", headers=self._profile_headers())
        return self._parse_response(resp)

    def get_cancel_reasons(self) -> Any:
        """Fetch ATB cancel reasons (/cabinet/get-cancel-payd-reasons). May return HTTP 403 if disabled."""
        return self._store_request("GET", "/cabinet/get-cancel-payd-reasons", require_auth=True)

    def cancel_order(
        self,
        order_id: int | str,
        *,
        reason: int | str | None = None,
        text: str = "",
        confirm_cancel: bool = False,
    ) -> Any:
        """Cancel an ATB order ONLY when confirm_cancel=True is passed explicitly."""
        if not confirm_cancel:
            raise ValueError("Refusing to cancel an ATB order without confirm_cancel=True.")
        body: dict[str, Any] = {
            "orderId": int(order_id) if str(order_id).isdigit() else str(order_id),
        }
        if reason is not None:
            body["reason"] = reason
        if text.strip():
            body["text"] = text.strip()
        return self._store_request("POST", "/cabinet/cancel-order", require_auth=True, json_body=body)

    def get_checkout_data(self, *, city_id: int | None = None, shop_id: int | None = None) -> Any:
        """Preview checkout options/totals (read-only)."""
        cid, sid = self.resolve_target(city_id, shop_id)
        return self._store_request("GET", "/checkout/data", require_auth=True, city_id=cid, shop_id=sid)

    def get_receiving_method(self) -> Any:
        """Return active receiving method."""
        return self._store_request("GET", "/receiving/user-receiving-method", require_auth=True)

    def get_receipts(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        sort_by: str = "date",
        client_id: str | None = None,
    ) -> Any:
        """Fetch ATB digital e-receipts."""
        tok = self._bearer_token
        if not tok:
            raise AuthRequiredError("Authentication required to fetch ATB receipts.")
        cid = client_id or self.session.phone
        if not cid:
            raise ValueError("Phone number/clientId required to query receipts.")
        s = self._ensure_session()
        resp = s.request(
            "POST",
            f"{CHECKS_API_URL}/getReceipts",
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {tok}",
            },
            json={
                "clientId": cid,
                "checkSortBy": sort_by,
                "checkOffset": offset,
                "checkLimit": limit,
            },
        )
        return self._parse_response(resp)

    def refresh_auth(self) -> AtbSession:
        """Refresh access_token using persisted refresh_token."""
        if not self.session.refresh_token:
            raise AuthRequiredError("No refresh_token saved. Re-authenticate with OTP.")
        s = self._ensure_session()
        resp = s.request(
            "POST",
            f"{OIDC_URL}/token",
            data={
                "refresh_token": self.session.refresh_token,
                "grant_type": "refresh_token",
                "client_id": "third_mobile",
            },
            headers={"Accept": "application/json"},
        )
        return self._apply_oidc_tokens(self.session.phone or "", self._parse_response(resp))

    def create_order(self, order_payload: dict[str, Any], *, confirm_purchase: bool = False) -> Any:
        """Submit a real order ONLY if confirm_purchase=True is explicitly provided."""
        if not confirm_purchase:
            raise ValueError("Refusing to submit a live ATB order without confirm_purchase=True.")
        return self._store_request("POST", "/checkout", require_auth=True, json_body=order_payload)
