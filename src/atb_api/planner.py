"""Substitutes and shopping-list maths over products ATB already returned. No requests in here."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .match import LOOKALIKES, norm, stems
from .models import AtbProduct, unit_price_key

_PERCENT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")
# Someone may depend on these, so a stand-in without the word is never a silent swap.
_DIET_RE = re.compile(r"без ?лактоз|без ?глютен|без (?:доданого )?цукру|веган|діабет|для дітей|дитяч|стерил|гіпоалерг")
# How a sausage, ham or fish is made: smoked, dry-cured, cooked, salted.
_MADE_RE = re.compile(r"\b([внсхг]/[квсп]|вар)\b")
_SIZE_WORDS = {"кг", "гр", "мл", "шт", "уп", "фас", "гат", "пак"}


def _percent(title: str) -> float | None:
    m = _PERCENT_RE.search(title or "")
    return float(m.group(1).replace(",", ".")) if m else None


def _same_percent(a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return a == b
    return abs(a - b) <= 0.1 * max(a, b)


def _title_stems(p: AtbProduct) -> list[str]:
    """Stems that say what the product is: no numbers, units or brand."""
    brand = set(stems(p.brand_name or ""))
    words = [w for w in norm(p.title).split() if len(w) >= 3 and w not in _SIZE_WORDS and not any(ch.isdigit() for ch in w)]
    return [s for s in dict.fromkeys(stems(" ".join(words))) if s not in brand]


def _has(stem: str, p: AtbProduct) -> bool:
    return any(w.startswith(stem) for w in norm(p.title).split())


def _diet(p: AtbProduct) -> set[str]:
    return {m.replace(" ", "") for m in _DIET_RE.findall(norm(p.title))}


def _made(p: AtbProduct) -> set[str]:
    return set(_MADE_RE.findall(p.title.lower().translate(LOOKALIKES)))


def _same_noun(own: list[str], p: AtbProduct) -> bool:
    """The other title opens with one of our words: "Папір туалетний" for "Туалетний папір", not "Продукт молоковмісний"
    for "Сметана"."""
    first = (norm(p.title).split() or [""])[0]
    return any(first.startswith(s) for s in own)


def _size_ratio(a: AtbProduct, b: AtbProduct) -> float | None:
    """How many times bigger b's pack is; None when the two are sold in different units."""
    if a.is_weighed and b.is_weighed:
        return 1.0
    x, y = a.pack_size, b.pack_size
    if not x or not y:
        return 1.0 if x == y and a.is_weighed == b.is_weighed else None
    return y[0] / x[0] if x[1] == y[1] else None


def find_similar(product: AtbProduct, aisle: list[AtbProduct], *, limit: int = 5, strict: bool = False) -> list[AtbProduct]:
    """In-stock products from the same aisle that can stand in for `product`, closest first.

    strict=True is for automatic swaps: same kind (every word that other brands in the aisle use too), the same fat
    percentage give or take a tenth, and a pack of about the same size.
    """
    own = _title_stems(product)
    if not own:
        return []
    others = [p for p in aisle if p.resolved_code != product.resolved_code]
    # Loose fruit, vegetables and meat have no brand or line in the title, so every word there is the kind.
    # In a pack's title it is the words other brands use too: "зелений" is, Верес's own line "Європейський" is not.
    brand = stems(product.brand_name or "")
    rivals = [p for p in others if not brand or not all(_has(s, p) for s in brand)]
    kind = own if product.is_weighed else [s for s in own if sum(_has(s, p) for p in rivals) >= 2] or own[:1]
    fat = _percent(product.title)
    scored = []
    for p in others:
        shared = sum(_has(s, p) for s in own)
        ratio = _size_ratio(product, p)
        if not shared or not p.inStockQuantity or p.current_price is None or ratio is None:
            continue
        p_fat = _percent(p.title)
        noun = _same_noun(own, p)
        lost_diet = len(_diet(product) - _diet(p))
        if strict and not (noun and not lost_diet and _made(p) == _made(product) and all(_has(s, p) for s in kind) and _same_percent(fat, p_fat) and 0.75 <= ratio <= 1.5):
            continue
        fat_gap = abs(p_fat - fat) if fat is not None and p_fat is not None else (0.0 if fat == p_fat else 5.0)
        # Every extra shared word weighs as much as a 5-point fat difference or a pack twice the size.
        # The first word is the noun ("Томати тепличні"), so it counts twice.
        distance = -shared - _has(own[0], p) + (0 if noun else 2) + 4 * lost_diet + fat_gap / 5 + abs(max(ratio, 1 / ratio) - 1)
        scored.append((round(distance, 3), unit_price_key(p), p))
    scored.sort(key=lambda row: row[:2])
    return [p for *_, p in scored[:limit]]


@dataclass
class ListLine:
    """One shopping-list line priced at the shop."""

    code: str
    quantity: float
    product: AtbProduct | None = None
    error: str | None = None
    substitutes: list[AtbProduct] = field(default_factory=list)

    @property
    def stock(self) -> float | None:
        q = self.product.inStockQuantity if self.product else None
        return float(q) if q is not None else None

    @property
    def available(self) -> bool:
        return self.product is not None and self.product.current_price is not None and bool(self.stock)

    @property
    def short(self) -> bool:
        """On the shelf, but less than asked for."""
        return self.available and self.stock is not None and self.stock < self.quantity

    @property
    def total(self) -> float:
        return round((self.product.current_price or 0) * self.quantity, 2) if self.available and self.product else 0.0

    @property
    def saved(self) -> float:
        was = self.product.was_price if self.available and self.product else None
        return round((was - (self.product.current_price or 0)) * self.quantity, 2) if was and self.product else 0.0


@dataclass
class Swap:
    line: ListLine
    product: AtbProduct

    @property
    def saving(self) -> float:
        return round(self.line.total - (self.product.current_price or 0) * self.line.quantity, 2)


def list_total(lines: list[ListLine]) -> float:
    return round(sum(line.total for line in lines), 2)


def cheaper_swaps(lines: list[ListLine], aisles: dict[str, list[AtbProduct]], over_by: float) -> list[Swap]:
    """Fewest swaps that save `over_by`: biggest savings first, stopping once the list fits."""
    options = []
    for line in lines:
        if not line.available or line.product is None:
            continue
        aisle = aisles.get(str(line.product.categoryId)) or []
        pool = [p for p in find_similar(line.product, aisle, limit=50, strict=True) if (p.inStockQuantity or 0) >= line.quantity]
        own = line.product.unit_price
        pool = [p for p in pool if not own or not p.unit_price or p.unit_price[0] < own[0]]
        best = min(pool, key=lambda p: p.current_price or 0, default=None)
        if best is not None and Swap(line, best).saving > 0:
            options.append(Swap(line, best))
    options.sort(key=lambda s: -s.saving)
    chosen: list[Swap] = []
    for swap in options:
        if over_by <= 0:
            break
        chosen.append(swap)
        over_by -= swap.saving
    return chosen
