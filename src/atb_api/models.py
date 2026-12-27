"""Pydantic v2 models for ATB Market API entities."""

from __future__ import annotations

import html
import re
from datetime import datetime, timedelta
from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

_WEIGHT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(кг|kg|г|гр|g|л|l|мл|ml)\b", re.IGNORECASE)
# "25 ф/п х 2г", "100 шт*5г": the pack holds N portions of this size.
_MULTI_RE = re.compile(r"(\d+)\s*(?:ф/п|пак\w*|шт)?\.?\s*[*xх×]\s*(\d+(?:[.,]\d+)?)\s*(кг|kg|г|гр|g|л|l|мл|ml)\b", re.IGNORECASE)
_PIECES_RE = re.compile(r"(\d+)\s*шт\b", re.IGNORECASE)
_UNIT_SCALE = {"кг": (1.0, "kg"), "kg": (1.0, "kg"), "г": (1000.0, "kg"), "гр": (1000.0, "kg"), "g": (1000.0, "kg"),
               "л": (1.0, "L"), "l": (1.0, "L"), "мл": (1000.0, "L"), "ml": (1000.0, "L")}


def _num(val: Any) -> float | None:
    try:
        f = float(str(val).replace(",", "."))
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


class _LooseModel(BaseModel):
    """Base model preserving extra upstream fields."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)


class AtbShop(_LooseModel):
    """ATB retail shop returned by /shopsaddresses or /receiving/get-pickup-shops."""

    id: int
    shopId: int | None = None
    shop_num: int | None = None
    shop_name: str | None = None
    street: str = ""
    work_hours: str | None = None
    geo_lat: str | float | None = None
    geo_long: str | float | None = None
    region: dict[str, Any] = Field(default_factory=dict)
    city: dict[str, Any] = Field(default_factory=dict)

    @property
    def city_id(self) -> int | None:
        val = self.city.get("city_id") or self.city.get("id")
        return int(val) if val is not None else None

    @property
    def city_name(self) -> str:
        return str(self.city.get("name_uk") or self.city.get("name") or "")


class CategoryNode(_LooseModel):
    """Catalog category node from /catalog/list."""

    id: int
    name: str | None = None
    title: str | None = None
    parentId: int | None = None
    iconUrl: str | None = None
    subCategories: list[CategoryNode] = Field(
        default_factory=list, validation_alias=AliasChoices("subcategories", "subCategories", "children")
    )

    @property
    def label(self) -> str:
        return str(self.title or self.name or self.id)

    @property
    def nested(self) -> list[CategoryNode]:
        return self.subCategories


class PromotionAction(_LooseModel):
    """Promo campaign from /promo/actions (5 sample products) or /promo/actions/{id} (endDate, all products)."""

    id: int
    title: str | None = None
    name: str | None = None
    description: str | None = None
    endDate: str | None = None
    totalProducts: int | None = None
    products: list[AtbProduct] = Field(default_factory=list)

    @property
    def label(self) -> str:
        return str(self.title or self.name or self.id).strip()

    @property
    def last_day(self) -> str | None:
        """Last day the campaign runs, e.g. '22.12.2026' for endDate '23.12.2026 00:00:00'."""
        if not self.endDate:
            return None
        try:
            end = datetime.strptime(self.endDate.strip(), "%d.%m.%Y %H:%M:%S")
        except ValueError:
            return self.endDate
        if end.time() == datetime.min.time():
            end -= timedelta(days=1)
        return end.strftime("%d.%m.%Y")

    @property
    def description_text(self) -> str:
        """Campaign description without HTML."""
        text = re.sub(r"<[^>]+>", " ", self.description or "")
        return re.sub(r"\s+", " ", html.unescape(text)).strip()


class AtbProduct(_LooseModel):
    """Normalized ATB product from catalog, extended details, or multisearch."""

    id: int | str | None = None
    productCode: int | str | None = None
    title: str = ""
    oldPrice: str | float | None = None
    newPrice: str | float | None = None
    cardPrice: str | float | None = None
    discountText: str | None = None
    pricePerUnitText: str | None = None
    quantityType: str | None = None
    step: float | int = 1
    inCartQuantity: float | int = 0
    inStockQuantity: float | int | None = None
    stockStatus: str | None = None
    isOver18: bool = False
    imageUrl: str | None = None
    brand: str | None = None
    url: str | None = None
    categoryId: int | str | None = None
    categoryName: str | None = None
    fromSearchIndex: bool = False

    @property
    def resolved_code(self) -> str:
        """Return ATB productCode (used for /cart and /product/{code}/extended)."""
        if self.productCode is not None:
            return str(self.productCode)
        if self.id is not None:
            return str(self.id).split("_", 1)[0]
        return ""

    @property
    def current_price(self) -> float | None:
        for val in (self.newPrice, self.oldPrice):
            if val is not None and str(val) != "":
                try:
                    return float(val)
                except ValueError:
                    pass
        return None

    @property
    def was_price(self) -> float | None:
        """Pre-discount price when the item is really discounted, else None."""
        old, cur = _num(self.oldPrice), self.current_price
        return old if old and cur and old > cur + 0.004 else None

    @property
    def on_sale(self) -> bool:
        return self.was_price is not None

    @property
    def is_weighed(self) -> bool:
        return str(self.quantityType or "").strip().lower() in ("кг", "kg")

    @property
    def brand_name(self) -> str | None:
        """Brand from the search index, or the 'Торгова марка' attribute of the extended card."""
        if self.brand:
            return self.brand
        for a in (self.model_extra or {}).get("attibutes") or []:  # ATB's own spelling
            if isinstance(a, dict) and a.get("label_slug") == "torgova-marka":
                return str(a.get("value") or "") or None
        return None

    @property
    def pack_size(self) -> tuple[float, str] | None:
        """(amount, 'kg' | 'L' | 'pc') read from the title: "0,9 кг", "25 ф/п х 2г", "10 шт"."""
        title = self.title or ""
        count, m = 1.0, _MULTI_RE.search(title)
        if m:
            count, size, unit_text = float(m.group(1)), m.group(2), m.group(3)
        elif m := _WEIGHT_RE.search(title):
            size, unit_text = m.group(1), m.group(2)
        elif m := _PIECES_RE.search(title):
            return (float(m.group(1)), "pc") if int(m.group(1)) else None
        else:
            return None
        qty = _num(size)
        scale, unit = _UNIT_SCALE[unit_text.lower()]
        return (count * qty / scale, unit) if qty and count else None

    @property
    def unit_price(self) -> tuple[float, str] | None:
        """(price, 'kg' | 'L' | 'pc'): weighed goods are priced per kg, packs by the size in the title."""
        cur = self.current_price
        if not cur or cur <= 0:
            return None
        if self.is_weighed:
            return round(cur, 2), "kg"
        size = self.pack_size
        return (round(cur / size[0], 2), size[1]) if size else None


class CartItem(_LooseModel):
    """Line item inside ATB shopping cart."""

    productCode: int | str
    title: str | None = None
    quantity: float | int = Field(1, validation_alias=AliasChoices("inCartQuantity", "quantity"))
    price: float | str | None = None
    newPrice: float | str | None = None
    comment: str | None = None


CART_TOTAL_KEYS = ("totalSum", "totalAtbCard", "totalOffDiscount", "dicsountSimple", "discountProductCoupon",
                   "cashbackSum", "weight", "minSumOrder")


class CartState(_LooseModel):
    """Shopping cart payload returned by GET/POST /cart (totals arrive as top-level keys)."""

    items: list[CartItem] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _collect_totals(cls, data: Any) -> Any:
        if isinstance(data, dict) and not data.get("summary"):
            data = {**data, "summary": {k: data[k] for k in CART_TOTAL_KEYS if k in data}}
        return data

    @property
    def total(self) -> float | None:
        try:
            return float(self.summary["totalSum"])
        except (KeyError, TypeError, ValueError):
            return None


class OtpChallenge(_LooseModel):
    """Pending SMS OTP login state returned by request_otp."""

    phone: str
    sms_token: str
    expires_at: int | float | None = None
    status: int | None = None


def product_from_multisearch(item: dict[str, Any], category: dict[str, Any] | None = None) -> AtbProduct:
    """Convert a multisearch.io hit into normalized AtbProduct.

    The index prices lag the shop's own prices by a few percent (fromSearchIndex=True); its `label`
    ('Хіт', 'Власна марка АТБ') is a marketing badge, not a discount, so discountText comes from oldprice.
    """
    raw_id = str(item.get("id") or "")
    code_str = raw_id.split("_", 1)[0] if raw_id else ""
    code_val: int | str | None = int(code_str) if code_str.isdigit() else (code_str or None)
    price, old = _num(item.get("price")), _num(item.get("oldprice") or item.get("old_price"))
    on_sale = bool(price and old and old > price + 0.004)
    weighed = str((item.get("params_data") or {}).get("Ваговий") or "").lower() == "так"
    cat = category or {}
    return AtbProduct(
        id=raw_id,
        productCode=code_val,
        title=str(item.get("name") or "").strip(),
        newPrice=item.get("price"),
        oldPrice=old if on_sale else None,
        discountText=f"-{round((1 - price / old) * 100)}%" if on_sale else None,
        quantityType="кг" if weighed else None,
        brand=item.get("brand"),
        imageUrl=item.get("picture"),
        url=item.get("url"),
        categoryId=cat.get("id"),
        categoryName=cat.get("name"),
        stockStatus="в наявності" if item.get("is_presence") else "немає в наявності",
        fromSearchIndex=True,
        label=item.get("label"),
    )


def unit_price_key(p: AtbProduct) -> tuple[int, float]:
    """Sort key: cheapest per kg / L first, items without a weight last (by plain price)."""
    up = p.unit_price
    if up and up[1] != "pc":
        return 0, up[0]
    return 1, p.current_price or 0.0


PromotionAction.model_rebuild()
