"""Bare-bones semantic HTML and compact Markdown renderers for ATB Market."""

from __future__ import annotations

import html
import json
from typing import Any
from urllib.parse import quote_plus

from .models import AtbProduct, AtbShop, CartState, CategoryNode, PromotionAction


def _e(val: Any) -> str:
    return html.escape("" if val is None else str(val))


def _page(title: str, body: str, query: str = "") -> str:
    nav = (
        "<nav>"
        "<a href='/'>Categories</a> | "
        "<a href='/promos'>Promos</a> | "
        "<a href='/shops'>Shops</a> | "
        "<a href='/cart'>Cart</a> | "
        "<a href='/orders'>Orders</a>"
        "</nav>"
        "<form action='/search' method='get'>"
        f"<input name='q' value='{_e(query)}' placeholder='Search ATB...'>"
        "<button type='submit'>Search</button>"
        "</form><hr>"
    )
    return (
        "<!DOCTYPE html><html lang='uk'><head><meta charset='utf-8'>"
        f"<title>{_e(title)}</title></head><body>"
        f"<h1>{_e(title)}</h1>{nav}{body}</body></html>"
    )


def _fmt_price(p: AtbProduct) -> str:
    cur = p.current_price
    if cur is None:
        return "—"
    if p.oldPrice and str(p.oldPrice) not in ("", str(p.newPrice)):
        disc = f" ({p.discountText})" if p.discountText else ""
        return f"{cur:.2f} UAH (was {p.oldPrice}{disc})"
    return f"{cur:.2f} UAH"


def products_to_markdown(products: list[AtbProduct], *, header: str = "") -> str:
    """Format ATB products as token-efficient Markdown."""
    if not products:
        return f"{header}\n_No products found._".strip()
    lines: list[str] = []
    if header:
        lines.append(f"## {header}")
    for p in products:
        stock = p.stockStatus or (f"stock:{p.inStockQuantity}" if p.inStockQuantity is not None else "")
        unit = p.pricePerUnitText or p.quantityType or ""
        extra = ", ".join(x for x in (unit, stock) if x)
        extra_str = f" ({extra})" if extra else ""
        lines.append(f"- **{p.title}** — {_fmt_price(p)}{extra_str} `code:{p.resolved_code}`")
    return "\n".join(lines)


def products_to_html(products: list[AtbProduct], *, title: str = "ATB Products", query: str = "") -> str:
    """Render bare-bones semantic HTML table for ATB products."""
    if not products:
        return _page(title, "<p>No products found.</p>", query=query)
    rows = []
    for p in products:
        code_q = quote_plus(p.resolved_code)
        rows.append(
            "<tr>"
            f"<td><a href='/product/{code_q}'>{_e(p.title)}</a></td>"
            f"<td>{_e(_fmt_price(p))}</td>"
            f"<td>{_e(p.pricePerUnitText or p.quantityType or '—')}</td>"
            f"<td>{_e(p.stockStatus or p.inStockQuantity or '—')}</td>"
            f"<td><code>{_e(p.resolved_code)}</code></td>"
            "</tr>"
        )
    table = (
        f"<p>{len(products)} items</p>"
        "<table><thead><tr><th>Title</th><th>Price</th><th>Unit</th><th>Stock</th><th>Code</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )
    return _page(title, table, query=query)


def categories_to_markdown(categories: list[CategoryNode]) -> str:
    """Format ATB categories hierarchy as Markdown."""
    lines = ["## ATB Categories"]
    for c in categories:
        lines.append(f"- **{c.label}** (`id:{c.id}`)")
        for child in c.nested[:15]:
            lines.append(f"  - {child.label} (`id:{child.id}`)")
    return "\n".join(lines)


def categories_to_html(categories: list[CategoryNode]) -> str:
    """Render bare-bones HTML category tree."""
    parts = ["<ul>"]
    for c in categories:
        parts.append(f"<li><a href='/category/{c.id}'><b>{_e(c.label)}</b></a> <code>{c.id}</code>")
        if c.nested:
            parts.append("<ul>")
            for sub in c.nested:
                parts.append(f"<li><a href='/category/{sub.id}'>{_e(sub.label)}</a> <code>{sub.id}</code></li>")
            parts.append("</ul>")
        parts.append("</li>")
    parts.append("</ul>")
    return _page("ATB Market Categories", "".join(parts))


def product_to_html(p: AtbProduct) -> str:
    """Render detailed bare-bones HTML page for one ATB product."""
    body = (
        f"<p><b>Price:</b> {_e(_fmt_price(p))}</p>"
        f"<p><b>Brand:</b> {_e(p.brand or '—')} | <b>Stock:</b> {_e(p.stockStatus or p.inStockQuantity or '—')}</p>"
        f"<p><b>ProductCode:</b> <code>{_e(p.resolved_code)}</code> | <b>Over18:</b> {_e(p.isOver18)}</p>"
        f"<pre>{_e(json.dumps(p.model_dump(mode='json'), ensure_ascii=False, indent=2))}</pre>"
    )
    return _page(p.title or p.resolved_code, body)


def shops_to_markdown(shops: list[AtbShop]) -> str:
    """Render ATB stores list in compact Markdown."""
    if not shops:
        return "_No shops found._"
    lines = ["## ATB Shops"]
    for s in shops:
        lines.append(
            f"- `shop_id:{s.id}` `city_id:{s.city_id}` (#{s.shop_num or '?'}) "
            f"**{s.city_name}, {s.street}** [{s.work_hours or '?'}]"
        )
    return "\n".join(lines)


def shops_to_html(shops: list[AtbShop]) -> str:
    """Render bare-bones HTML store table."""
    rows = [
        f"<tr><td><code>{s.id}</code></td><td><code>{s.city_id}</code></td>"
        f"<td>{_e(s.city_name)}</td><td>{_e(s.street)}</td><td>{_e(s.work_hours)}</td></tr>"
        for s in shops
    ]
    return _page(
        "ATB Shops",
        "<table><thead><tr><th>shop_id</th><th>city_id</th><th>City</th><th>Street</th><th>Hours</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>",
    )


def promos_to_markdown(promos: list[PromotionAction]) -> str:
    """Render active ATB promo campaigns."""
    if not promos:
        return "_No promo campaigns found._"
    return "\n".join(["## ATB Promotions", *(f"- **{p.label}** (`id:{p.id}`)" for p in promos)])


def cart_to_markdown(cart: CartState) -> str:
    """Render ATB cart state as concise Markdown."""
    if not cart.items:
        return "## ATB Cart\n_Cart is empty._"
    lines = ["## ATB Cart"]
    for item in cart.items:
        lines.append(
            f"- **{item.title or item.productCode}** × {item.quantity} — {item.newPrice or item.price or '?'} UAH `code:{item.productCode}`"
        )
    if cart.summary:
        lines.append(f"\nSummary: `{json.dumps(cart.summary, ensure_ascii=False)}`")
    return "\n".join(lines)


def json_pre_html(title: str, data: Any) -> str:
    """Render JSON data cleanly inside bare-bones HTML."""
    return _page(title, f"<pre>{_e(json.dumps(data, ensure_ascii=False, indent=2))}</pre>")
