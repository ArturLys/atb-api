"""Ultra-lightweight (~35 MB RAM) bare-bones HTTP HTML frontend for ATB Market."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from .client import AtbClient
from .exceptions import AtbError
from .render import (
    categories_to_html,
    json_pre_html,
    product_to_html,
    products_to_html,
    shops_to_html,
)


def make_handler(
    client: AtbClient,
    *,
    default_city_id: int | None = None,
    default_shop_id: int | None = None,
) -> type[BaseHTTPRequestHandler]:
    """Create a bare-bones semantic HTML handler backed by AtbClient."""

    class AtbHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_html(self, html_doc: str, status: int = HTTPStatus.OK) -> None:
            body = html_doc.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            cid = int(qs["city_id"][0]) if qs.get("city_id") else default_city_id
            sid = int(qs["shop_id"][0]) if qs.get("shop_id") else default_shop_id
            try:
                if parsed.path == "/":
                    self._send_html(categories_to_html(client.get_categories()))
                elif parsed.path == "/search":
                    q = (qs.get("q") or [""])[0]
                    limit = int((qs.get("limit") or ["30"])[0])
                    total, items = client.search_products(q, shop_id=sid, limit=limit)
                    self._send_html(products_to_html(items, title=f"ATB Search: {q} ({total} total)", query=q))
                elif parsed.path.startswith("/category/"):
                    cat_id = int(unquote(parsed.path.split("/category/", 1)[1]))
                    page = int((qs.get("page") or ["1"])[0])
                    items = client.get_category_products(cat_id, city_id=cid, shop_id=sid, page=page)
                    self._send_html(products_to_html(items, title=f"ATB Category {cat_id}"))
                elif parsed.path.startswith("/product/"):
                    code = unquote(parsed.path.split("/product/", 1)[1])
                    prod = client.get_product(code, city_id=cid, shop_id=sid)
                    self._send_html(product_to_html(prod))
                elif parsed.path == "/promos":
                    promos = [p.model_dump(mode="json") for p in client.get_promotions(city_id=cid, shop_id=sid)]
                    self._send_html(json_pre_html("ATB Promotions", promos))
                elif parsed.path == "/shops":
                    city = (qs.get("city") or [None])[0]
                    street = (qs.get("street") or [None])[0]
                    shops = client.find_shops(city=city, street=street, limit=60)
                    self._send_html(shops_to_html(shops))
                elif parsed.path == "/cart":
                    cart = client.get_cart(city_id=cid, shop_id=sid)
                    self._send_html(json_pre_html("ATB Cart", cart.model_dump(mode="json")))
                elif parsed.path == "/orders":
                    self._send_html(
                        json_pre_html(
                            "ATB Orders",
                            {
                                "active": client.get_active_orders(),
                                "completed": client.get_completed_orders(),
                            },
                        )
                    )
                else:
                    self._send_html(json_pre_html("Not Found", {"path": parsed.path}), HTTPStatus.NOT_FOUND)
            except (AtbError, ValueError) as exc:
                self._send_html(json_pre_html("ATB Error", {"error": str(exc)}), HTTPStatus.BAD_REQUEST)

    return AtbHandler


def serve_html(
    *,
    host: str = "127.0.0.1",
    port: int = 8762,
    city_id: int | None = None,
    shop_id: int | None = None,
) -> None:
    """Run lightweight local HTTP HTML browser for ATB Market."""
    client = AtbClient(city_id=city_id, shop_id=shop_id)
    server = ThreadingHTTPServer(
        (host, port),
        make_handler(client, default_city_id=client.session.city_id, default_shop_id=client.session.shop_id),
    )
    print(f"Serving bare-bones ATB HTML at http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        client.close()
