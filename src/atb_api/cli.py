"""CLI entrypoint for atb-api."""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any

from .client import AtbClient
from .exceptions import AtbError
from .login_page import LoginPage, open_in_browser
from .render import (
    cart_to_markdown,
    categories_to_html,
    categories_to_markdown,
    products_to_html,
    products_to_markdown,
    promos_to_markdown,
    shops_to_html,
    shops_to_markdown,
)
from .session import SessionStore
from .web import serve_html


def _dump_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def build_parser() -> argparse.ArgumentParser:
    """Build argument parser for atb CLI."""
    p = argparse.ArgumentParser(
        prog="atb",
        description="Lightweight pure-HTTP CLI and bare-bones HTML browser for ATB Market.",
    )
    p.add_argument("--city-id", type=int, help="Override ATB cityId")
    p.add_argument("--shop-id", type=int, help="Override ATB shop.id")
    p.add_argument("--format", choices=["md", "html", "json"], default="md")

    sub = p.add_subparsers(dest="cmd", required=True)

    s_req = sub.add_parser("request-otp", help="Send SMS OTP login code to phone")
    s_req.add_argument("--phone", required=True)

    s_ver = sub.add_parser("verify-otp", help="Verify SMS OTP via OIDC PKCE and save tokens")
    s_ver.add_argument("--code", required=True)
    s_ver.add_argument("--phone")

    s_login = sub.add_parser("login", help="Interactive phone + SMS OTP login")
    s_login.add_argument("--phone")
    s_login.add_argument("--web", action="store_true", help="Type the phone and code on a local browser page instead")
    sub.add_parser("logout", help="Forget the saved ATB login (keeps the pinned shop)")

    sub.add_parser("status", help="Show local ATB session info")

    s_pin = sub.add_parser("set-shop", help="Pin default city_id and shop_id locally")
    s_pin.add_argument("--city-id", type=int, required=True)
    s_pin.add_argument("--shop-id", type=int, required=True)

    s_shops = sub.add_parser("shops", help="Find ATB shops by city/street")
    s_shops.add_argument("--city")
    s_shops.add_argument("--street")
    s_shops.add_argument("--limit", type=int, default=20)

    sub.add_parser("categories", help="List ATB catalog categories")

    s_cat = sub.add_parser("category", help="List products in category ID")
    s_cat.add_argument("category_id", type=int)
    s_cat.add_argument("--page", type=int, default=1)

    s_search = sub.add_parser("search", help="Search ATB inventory via multisearch")
    s_search.add_argument("query")
    s_search.add_argument("--page", type=int, default=1)
    s_search.add_argument("--limit", type=int, default=20)

    s_prod = sub.add_parser("product", help="Get extended details for productCode")
    s_prod.add_argument("product_code")

    s_sub = sub.add_parser("substitutes", help="In-stock stand-ins for productCode from the same aisle")
    s_sub.add_argument("product_code")

    sub.add_parser("favorites", help="Show the account's favourites (requires login)")
    sub.add_parser("promos", help="List active promo campaigns")
    sub.add_parser("cart", help="Show live ATB cart (requires login)")
    sub.add_parser("slots", help="Show pickup/delivery time slots (requires login)")
    sub.add_parser("orders", help="Show active and completed orders (requires login)")

    s_rec = sub.add_parser("receipts", help="Fetch digital e-receipts (requires login)")
    s_rec.add_argument("--limit", type=int, default=10)

    s_srv = sub.add_parser("serve", help="Start tiny bare-bones HTML server (~35 MB RAM)")
    s_srv.add_argument("--host", default="127.0.0.1")
    s_srv.add_argument("--port", type=int, default=8762)
    return p


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    if args.cmd == "serve":
        serve_html(host=args.host, port=args.port, city_id=args.city_id, shop_id=args.shop_id)
        return 0

    try:
        with AtbClient(city_id=args.city_id, shop_id=args.shop_id) as client:
            if args.cmd == "request-otp":
                ch = client.request_otp(args.phone)
                print(_dump_json({"phone": ch.phone, "expires_at": ch.expires_at, "sms_token_saved": True}))
            elif args.cmd == "verify-otp":
                sess = client.verify_otp(args.code, phone=args.phone)
                print(
                    _dump_json(
                        {
                            "authenticated": sess.is_authenticated,
                            "phone": sess.phone,
                            "city_id": sess.city_id,
                            "shop_id": sess.shop_id,
                            "session_file": str(client.session_store.path),
                        }
                    )
                )
            elif args.cmd == "logout":
                client.session_store.clear_tokens()
                print("Logged out.")
            elif args.cmd == "login" and args.web:
                page = LoginPage(client)
                url = page.start()
                open_in_browser(url)
                print(f"Finish signing in here: {url}")
                while page.is_open:
                    time.sleep(0.5)
                print("Logged in." if page.done else "The page timed out, nothing changed.")
                return 0 if page.done else 1
            elif args.cmd == "login":
                phone = args.phone or input("Phone (+380XXXXXXXXX): ").strip()
                ch = client.request_otp(phone)
                print(f"OTP sent to {ch.phone}.")
                code = input("Enter SMS code: ").strip()
                sess = client.verify_otp(code, phone=ch.phone)
                print(f"Logged in. Session saved to {client.session_store.path} (auth={sess.is_authenticated}).")
            elif args.cmd == "status":
                print(
                    _dump_json(
                        {
                            "session_file": str(client.session_store.path),
                            "authenticated": client.session.is_authenticated,
                            "phone": client.session.phone,
                            "city_id": client.session.city_id,
                            "shop_id": client.session.shop_id,
                            "expires_at": client.session.expires_at,
                        }
                    )
                )
            elif args.cmd == "set-shop":
                store = SessionStore()
                sess = store.load()
                sess.city_id = args.city_id
                sess.shop_id = args.shop_id
                path = store.save(sess)
                print(f"Saved city_id={sess.city_id} shop_id={sess.shop_id} to {path}")
            elif args.cmd == "shops":
                shops = client.find_shops(city=args.city, street=args.street, limit=args.limit)
                if args.format == "json":
                    print(_dump_json([s.model_dump(mode="json") for s in shops]))
                elif args.format == "html":
                    print(shops_to_html(shops))
                else:
                    print(shops_to_markdown(shops))
            elif args.cmd == "categories":
                cats = client.get_categories()
                if args.format == "json":
                    print(_dump_json([c.model_dump(mode="json") for c in cats]))
                elif args.format == "html":
                    print(categories_to_html(cats))
                else:
                    print(categories_to_markdown(cats))
            elif args.cmd == "category":
                items = client.get_category_products(args.category_id, page=args.page)
                if args.format == "json":
                    print(_dump_json([i.model_dump(mode="json") for i in items]))
                elif args.format == "html":
                    print(products_to_html(items, title=f"Категорія {args.category_id}"))
                else:
                    print(products_to_markdown(items, header=f"Категорія {args.category_id}"))
            elif args.cmd == "search":
                total, items = client.search_products(args.query, page=args.page, limit=args.limit)
                if args.format == "json":
                    print(_dump_json({"total": total, "items": [i.model_dump(mode="json") for i in items]}))
                elif args.format == "html":
                    print(products_to_html(items, title=f"Пошук: {args.query} ({total})", query=args.query))
                else:
                    print(products_to_markdown(items, header=f"Пошук: {args.query} ({total})"))
            elif args.cmd == "product":
                prod = client.get_product(args.product_code)
                print(_dump_json(prod.model_dump(mode="json")) if args.format == "json" else products_to_markdown([prod], header="Товар"))
            elif args.cmd in ("substitutes", "favorites"):
                items = client.get_favorites() if args.cmd == "favorites" else client.get_substitutes(args.product_code)
                head = "Обране" if args.cmd == "favorites" else f"Заміни для {args.product_code}"
                print(_dump_json([i.model_dump(mode="json") for i in items]) if args.format == "json" else products_to_markdown(items, header=head))
            elif args.cmd == "promos":
                promos = client.get_promotions()
                print(_dump_json([p.model_dump(mode="json") for p in promos]) if args.format == "json" else promos_to_markdown(promos))
            elif args.cmd == "cart":
                cart = client.get_cart()
                print(_dump_json(cart.model_dump(mode="json")) if args.format == "json" else cart_to_markdown(cart))
            elif args.cmd == "slots":
                print(_dump_json(client.get_time_slots()))
            elif args.cmd == "orders":
                print(_dump_json({"active": client.get_active_orders(), "completed": client.get_completed_orders()}))
            elif args.cmd == "receipts":
                print(_dump_json(client.get_receipts(limit=args.limit)))
        return 0
    except (AtbError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
