"""Pydantic v2 models for ATB Market API entities."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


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
    subCategories: list[CategoryNode] = Field(default_factory=list)
    children: list[CategoryNode] = Field(default_factory=list)

    @property
    def label(self) -> str:
        return str(self.title or self.name or self.id)

    @property
    def nested(self) -> list[CategoryNode]:
        return self.subCategories or self.children


class PromotionAction(_LooseModel):
    """Promotional action returned by /promo/actions."""

    id: int
    title: str | None = None
    name: str | None = None
    description: str | None = None

    @property
    def label(self) -> str:
        return str(self.title or self.name or self.id)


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


class CartItem(_LooseModel):
    """Line item inside ATB shopping cart."""

    productCode: int | str
    title: str | None = None
    quantity: float | int = 1
    price: float | str | None = None
    newPrice: float | str | None = None
    comment: str | None = None


class CartState(_LooseModel):
    """Shopping cart payload returned by GET/POST /cart."""

    items: list[CartItem] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)


class OtpChallenge(_LooseModel):
    """Pending SMS OTP login state returned by request_otp."""

    phone: str
    sms_token: str
    expires_at: int | float | None = None
    status: int | None = None


def product_from_multisearch(item: dict[str, Any]) -> AtbProduct:
    """Convert a multisearch.io hit into normalized AtbProduct."""
    raw_id = str(item.get("id") or "")
    code_str = raw_id.split("_", 1)[0] if raw_id else ""
    code_val: int | str | None = int(code_str) if code_str.isdigit() else (code_str or None)
    return AtbProduct(
        id=raw_id,
        productCode=code_val,
        title=str(item.get("name") or ""),
        newPrice=item.get("price"),
        oldPrice=item.get("old_price"),
        discountText=str(item.get("label") or "") or None,
        brand=item.get("brand"),
        imageUrl=item.get("picture"),
        url=item.get("url"),
        stockStatus="в наявності" if item.get("is_presence") else "немає в наявності",
        raw=item,
    )
