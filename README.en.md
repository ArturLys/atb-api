# atb-api: Python client for ATB Market

[Українською](https://github.com/ArturLys/atb-api/blob/main/README.md)

A library and a command line tool for ATB Market (АТБ), the Ukrainian grocery chain: prices, promos, stock in a particular shop, search, cart, favourites, pickup and receipts. It talks to the same API as ATB's mobile app over plain HTTP, with no browser or emulator.

Unofficial, with no connection to ATB. ATB has no public API, so an update of their app can break things.

If you want ATB in Claude or Cursor rather than in code, use [atb-mcp](https://github.com/ArturLys/atb-mcp).

```bash
pip install atb-market-api
```

The PyPI package is called `atb-market-api` because `atb-api` was taken. The import is `atb_api`.

```python
from atb_api import AtbClient

with AtbClient() as atb:
    shop = atb.find_shops(city="Львів", street="Городоцька")[0]
    total, items = atb.search_products("гречка", shop_id=shop.id, limit=5)
    for p in items:
        print(p.title, p.current_price, p.unit_price, p.inStockQuantity)

    for p in atb.get_substitutes(items[0], shop_id=shop.id):
        print(p.title, p.current_price)
```

`unit_price` is the price per kilo, litre or piece, e.g. `(96.9, 'kg')`. `AsyncAtbClient` has the same methods.

On the command line, `atb --help` lists everything. `atb shops --city Київ` and `atb search "молоко"` are good places to start, and `--format json` gives output for scripts. Orders can't be placed or cancelled from the command line; in code that takes an explicit `confirm_purchase=True` or `confirm_cancel=True`.

| Variable | Purpose |
|---|---|
| `ATB_SHOP_ID`, `ATB_CITY_ID` | Default shop |
| `ATB_OVER_18` | `true` to get price and stock of alcohol and tobacco |
| `ATB_TOKEN` | A token to use instead of the saved login |
| `ATB_SESSION_FILE` | Another place for the session file, by default `~/.config/atb/session.json` |

Endpoints, parameters and oddities of the API are written down in [API.md](https://github.com/ArturLys/atb-mcp/blob/main/API.md).

License: [MIT](https://github.com/ArturLys/atb-api/blob/main/LICENSE).
