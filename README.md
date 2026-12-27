# atb-api: Python-клієнт для АТБ

[![PyPI](https://img.shields.io/pypi/v/atb-market-api)](https://pypi.org/project/atb-market-api/)
[![CI](https://github.com/ArturLys/atb-api/actions/workflows/ci.yml/badge.svg)](https://github.com/ArturLys/atb-api/actions/workflows/ci.yml)

[In English](https://github.com/ArturLys/atb-api/blob/main/README.en.md)

Бібліотека й консольна команда для АТБ-Маркет: ціни, акції, залишки в конкретному магазині, пошук, кошик, обране, самовивіз і чеки. Працює через той самий API, що й мобільний застосунок АТБ, звичайними HTTP-запитами, без браузера й емулятора.

Проєкт неофіційний, з компанією АТБ не пов'язаний. Офіційного відкритого API в АТБ немає, тому після оновлення їхнього застосунку щось може зламатися.

Якщо тобі потрібен АТБ у Claude чи Cursor, а не в коді, бери [atb-mcp](https://github.com/ArturLys/atb-mcp).

## Встановлення

```bash
pip install atb-market-api
```

Пакет на PyPI називається `atb-market-api`, бо ім'я `atb-api` там зайняте. Імпортується як `atb_api`.

## Python

```python
from atb_api import AtbClient

with AtbClient() as atb:
    shop = atb.find_shops(city="Львів", street="Городоцька")[0]
    total, items = atb.search_products("гречка", shop_id=shop.id, limit=5)
    for p in items:
        print(p.title, p.current_price, p.unit_price, p.inStockQuantity)

    # Чим замінити перший товар, якщо його розберуть
    for p in atb.get_substitutes(items[0], shop_id=shop.id):
        print(p.title, p.current_price)
```

`unit_price` повертає ціну за кілограм, літр або штуку, наприклад `(96.9, 'kg')`. Є й асинхронний `AsyncAtbClient` з такими самими методами.

## Команда `atb`

```bash
atb shops --city Київ --street Хрещатик
atb set-shop --city-id 433 --shop-id 1679

atb search "молоко"
atb promos
atb categories
atb product 135089
atb substitutes 135089

atb login --phone +380XXXXXXXXX    # або atb login --web, тоді номер і код вводиш у браузері
atb cart
atb favorites
atb orders
atb receipts
atb logout

atb serve                          # проста сторінка з каталогом на http://127.0.0.1:8762
```

З `--format json` команда віддає дані для скриптів: `atb --format json search "кава"`.

Створити чи скасувати замовлення з командного рядка не можна. У коді для цього треба явно передати `confirm_purchase=True` або `confirm_cancel=True`.

## Налаштування

| Змінна | Для чого |
|---|---|
| `ATB_SHOP_ID`, `ATB_CITY_ID` | Магазин за замовчуванням |
| `ATB_OVER_18` | `true`, щоб АТБ віддавав ціни й залишки алкоголю та тютюну |
| `ATB_TOKEN` | Готовий токен замість збереженого входу |
| `ATB_SESSION_FILE` | Інше місце для файлу сесії, типово `~/.config/atb/session.json` |

Адреси, параметри й дивні місця цього API описано в [API.md](https://github.com/ArturLys/atb-mcp/blob/main/API.md).

Ліцензія [MIT](https://github.com/ArturLys/atb-api/blob/main/LICENSE).
