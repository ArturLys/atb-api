# atb-api

Unofficial Python client, CLI, and bare-bones HTML browser for **ATB Market** (`atbmarket.com`) in Ukraine. Uses `curl_cffi` TLS impersonation and pure HTTP instead of running Android emulators or headless Chromium (~35–45 MB RAM).

> **Educational & Community Project**
> This repository is an unofficial wrapper documented for personal scripts, meal planning, and research. ATB's mobile API relies on Cloudflare protection, internal test tokens, and custom OIDC endpoints that can change with app updates or WAF adjustments. Failures surface explicitly via `AuthRequiredError` and `ApiResponseError`.

## Why `curl_cffi` + `Accept: application/json`

Standard Python HTTP libraries hit Cloudflare 403 challenges on `api.zakaz.atbmarket.com`, and the Yii backend defaults to XML unless `Accept: application/json` is set. `atb-api` pairs `curl_cffi` (`impersonate="chrome"`) with exact mobile headers (`Accept: application/json`, `testzonetoken`, `Shop-ID`) and `multisearch.io` inventory search.

## What It Covers

- **Store directory & self-pickup locations** (`/shopsaddresses`, `/receiving/get-pickup-shops`, automatically handling ATB's internal `id` vs `shopId` mapping).
- **Catalog, promotions & fast product search** (`/catalog/list`, `/catalog/{id}`, `/promo/actions`, `/promo/actions/{id}`, `/product/{code}/extended`, `api.multisearch.io`). Search hits get the shop's own price and stock from its catalog; city names tolerate typos; a shop can be given by `id` or `shopId`.
- **5-step OIDC PKCE OTP authentication** (`/register/login` -> `/auth/auth` -> `/third_mobile/interaction/{uid}/login` -> auth code -> `/auth/token`, using `id_token` Bearer auth) saved locally to `~/.config/atb/session.json`.
- **Live cart, pickup slots, orders, e-receipts & checkout builder** (`/cart`, `GET /cart/clear`, `/checkout/data`, `/checkout/time-slots`, `/orders/active`, `/orders/completed`, `/orders/statuses`, `UserInfo`, `ereceipt.atbmarket.com`).
- **Order safety**: checkout order submission (`POST /checkout`) and cancellation (`POST /cabinet/cancel-order`) require explicit `confirm_purchase=True` / `confirm_cancel=True` in code and default to in-store cash pickup (`paymethod="cash"`); CLI commands never place or cancel orders.

## Installation

```bash
pip install git+https://github.com/ArturLys/atb-api.git
# or locally:
pip install -e .
```

## Python Usage

```python
from atb_api import AtbClient

with AtbClient(city_id=433, shop_id=1679) as client:
    total, items = client.search_products("молоко", limit=5)
    for item in items:
        print(item.title, item.current_price, item.resolved_code)
```

## CLI Quick Reference

```bash
# Find ATB stores without logging in
atb shops --city Київ --street Хрещатик

# Pin cityId and catalog shop.id locally
atb set-shop --city-id 433 --shop-id 1679

# Search inventory, inspect categories, fetch extended stock/ATB Card price
atb search "молоко"
atb categories
atb product 135089
atb search "гречка" --format html

# Sign in via SMS OTP + OIDC PKCE
atb login --phone +380XXXXXXXXX
# Or non-interactive 2-step flow:
atb request-otp --phone +380XXXXXXXXX
atb verify-otp --code 123456

# Cart, pickup time slots, orders, e-receipts
atb cart
atb slots
atb orders
atb receipts

# Bare-bones semantic HTML frontend (~35 MB RAM)
atb serve --port 8762
```

## Configuration

- `ATB_TOKEN`: JWT `id_token` Bearer override
- `ATB_CITY_ID`: Default `cityId`
- `ATB_SHOP_ID`: Default ATB store `id` (`Shop-ID` and multisearch `location`)
- `ATB_SESSION_FILE`: Custom session JSON path

Looking for MCP server integration? See **[atb-mcp](https://github.com/ArturLys/atb-mcp)**.
