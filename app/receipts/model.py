"""The optional model step for item categories (categories.py step 4), through the LiteLLM gateway (app/llm.py).
Off when no gateway is set up.

The model sees one item's words and the shop name only, never the photo or the person, and must answer with one of the
fixed categories. Its answer is always marked for a person to check.
"""
from __future__ import annotations

from typing import Callable

from .. import llm
from .categories import CATEGORIES

PROMPT = ("Pick the spending category for one item on a shop bill. Answer with exactly one of: "
          + ", ".join(CATEGORIES) + ". Item: {description}. Shop: {shop}.")


def model_categorizer() -> Callable[[str, str], str | None] | None:
    if not llm.on():
        return None

    def ask(description: str, shop: str) -> str | None:
        try:
            message = llm.chat([{"role": "user", "content": PROMPT.format(description=description[:120],
                                                                          shop=shop[:80])}],
                               purpose="receipts.category", max_tokens=10, timeout=10)
        except llm.ModelOff:
            return None  # no answer is fine: the item is left for a person
        answer = (message.get("content") or "").strip().strip(".").casefold()
        return answer if answer in CATEGORIES else None

    return ask
