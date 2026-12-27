"""Loose Ukrainian text matching: city names with typos, and ranking search hits by the query's words."""

from __future__ import annotations

import difflib
import re
from collections.abc import Hashable, Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import AtbProduct

# ATB titles mix in Latin look-alikes ("кypчaт", "шлiфований"); fold both sides to Cyrillic.
LOOKALIKES = str.maketrans("aceiopxyk", "асеіорхук")


def norm(text: str | None) -> str:
    """Lowercase, fold Latin look-alikes and apostrophes, keep letters and digits."""
    t = (text or "").lower().translate(LOOKALIKES)
    t = re.sub(r"[’ʼ'`]", "", t)
    return re.sub(r"[^0-9a-zа-яіїєґё]+", " ", t).strip()


def query_words(query: str) -> list[str]:
    return [w for w in norm(query).split() if len(w) >= 2 and not w.isdigit()]


def stems(query: str) -> list[str]:
    """Crude stems that survive Ukrainian endings: 'куряче' -> 'кур' (matches 'курчат'), 'банани' -> 'бан'."""
    return [w[: max(3, len(w) - 3)] for w in query_words(query)]


def best_matches(query: str, choices: dict[Hashable, Iterable[str | None]], cutoff: float = 0.75) -> list[Hashable]:
    """Keys whose names match the query: exact first, then containing it, else the closest spellings."""
    q = norm(query)
    if not q:
        return []
    exact: list[Hashable] = []
    partial: list[Hashable] = []
    flat: dict[str, Hashable] = {}
    for key, names in choices.items():
        ns = [norm(n) for n in names if n]
        flat.update({n: key for n in ns})
        if q in ns:
            exact.append(key)
        elif any(q in n for n in ns):
            partial.append(key)
    if exact or partial:
        return exact + partial
    return list(dict.fromkeys(flat[m] for m in difflib.get_close_matches(q, list(flat), n=3, cutoff=cutoff)))


def word_hits(stem_list: list[str], text: str | None) -> int:
    words = norm(text).split()
    return sum(1 for s in stem_list if any(w.startswith(s) for w in words))


def covers_query(p: AtbProduct, query: str) -> bool:
    st = stems(query)
    return bool(st) and word_hits(st, p.title) == len(st)


def relevance(p: AtbProduct, stem_list: list[str]) -> tuple[int, int]:
    """Sort key, lower is better: the product named by the first word of its title or aisle (ATB names lead with
    the noun: "Банан", "Горіхи, сухофрукти"), then more of the query's words in the title."""
    named = any(word_hits(stem_list, (norm(t).split() or [""])[0]) for t in (p.title, p.categoryName))
    return (0 if named else 1, -word_hits(stem_list, p.title))


def rank_products(products: list[AtbProduct], query: str) -> list[AtbProduct]:
    """Stable re-rank of search hits by relevance(); hits matching no query word (synonym noise) go last.

    When no hit is named by the query and most do not even mention it, the index matched a synonym
    ("помідори" -> "Томати"): keep its order."""
    st = stems(query)
    if not st:
        return products
    if not any(relevance(p, st)[0] == 0 for p in products) and 2 * sum(word_hits(st, p.title) > 0 for p in products) < len(products):
        return products
    return sorted(products, key=lambda p: relevance(p, st))
