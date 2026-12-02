"""The optional model step for item categories (categories.py step 4). Off unless MODEL is set and LiteLLM is installed.

The model sees one item's words and the shop name only, never the photo or the person, and must answer with one of the
fixed categories. Its answer is always marked for a person to check.
"""
from __future__ import annotations

import os
from typing import Callable

from .categories import CATEGORIES

PROMPT = ("Pick the spending category for one item on a shop bill. Answer with exactly one of: "
          + ", ".join(CATEGORIES) + ". Item: {description}. Shop: {shop}.")


def model_categorizer() -> Callable[[str, str], str | None] | None:
    model = os.environ.get("MODEL", "").strip()
    if not model:
        return None
    try:
        import litellm
    except ImportError:
        return None

    def ask(description: str, shop: str) -> str | None:
        try:
            reply = litellm.completion(model=model, api_key=os.environ.get("MODEL_API_KEY") or None, max_tokens=10,
                                       temperature=0, timeout=10,
                                       messages=[{"role": "user", "content": PROMPT.format(
                                           description=description[:120], shop=shop[:80])}])
            answer = (reply.choices[0].message.content or "").strip().strip(".").casefold()
        except Exception:
            return None  # no answer is fine: the item is left for a person
        return answer if answer in CATEGORIES else None

    return ask
