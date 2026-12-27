from __future__ import annotations

import re

from twiggy_genie.agent.models import UserIntent

NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fifteen": 15,
    "twenty": 20,
}

ALLERGEN_KEYWORDS: dict[str, list[str]] = {
    "peanut": ["peanut", "peanuts", "groundnut", "groundnuts"],
    "tree_nut": [
        "tree nut",
        "tree nuts",
        "almond",
        "almonds",
        "cashew",
        "cashews",
        "pistachio",
        "walnut",
    ],
    "dairy": [
        "dairy",
        "milk",
        "paneer",
        "cheese",
        "butter",
        "ghee",
        "curd",
        "yogurt",
        "yoghurt",
        "cream",
    ],
    "egg": ["egg", "eggs", "omelette", "omelet"],
    "gluten": ["gluten", "wheat", "bread", "roti", "naan", "pasta", "noodles"],
    "soy": ["soy", "soya", "tofu"],
    "shellfish": ["shellfish", "prawn", "prawns", "shrimp", "shrimps", "crab", "lobster"],
}

CUISINE_HINTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("biryani",), "Biryani"),
    (("chinese", "manchurian", "fried rice", "noodles", "hakka"), "Chinese"),
    (("seafood", "prawn", "fish curry", "crab"), "Seafood"),
    (("healthy", "salad"), "Healthy"),
    (("north indian", "thali", "butter chicken"), "North Indian"),
    (("south indian", "dosa", "idli", "vada", "uttapam"), "South Indian"),
    (("street food", "chaat", "pani puri", "bhel"), "Street Food"),
    (("dessert", "desserts", "sweet", "gulab", "cake", "ice cream"), "Desserts"),
)

STOPWORDS = {
    "a",
    "an",
    "the",
    "i",
    "im",
    "i'm",
    "me",
    "my",
    "we",
    "us",
    "please",
    "want",
    "would",
    "like",
    "get",
    "give",
    "find",
    "order",
    "add",
    "bring",
    "send",
    "something",
    "anything",
    "nice",
    "good",
    "great",
    "best",
    "recommend",
    "recommended",
    "whatever",
    "they",
    "them",
    "it",
    "that",
    "this",
    "for",
    "from",
    "to",
    "of",
    "and",
    "or",
    "with",
    "without",
    "no",
    "not",
    "free",
    "allergic",
    "allergy",
    "under",
    "below",
    "less",
    "than",
    "max",
    "maximum",
    "budget",
    "within",
    "up",
    "upto",
    "rs",
    "inr",
    "rupees",
    "arrives",
    "arrive",
    "delivery",
    "deliver",
    "delivered",
    "eta",
    "minutes",
    "minute",
    "mins",
    "min",
    "office",
    "home",
    "lunch",
    "dinner",
    "breakfast",
    "snack",
    "food",
    "veg",
    "vegetarian",
    "nonveg",
    "non",
    "jain",
    "spicy",
    "spice",
    "light",
    "mild",
    "dessert",
    "desserts",
    "sweet",
    "chinese",
    "seafood",
    "healthy",
    "salad",
    "thali",
    "south",
    "indian",
    "north",
    "street",
    "chaat",
    "dosa",
    "idli",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "one",
    "people",
    "person",
    "servings",
    "serving",
    "plates",
    "plate",
    "bowls",
    "bowl",
    "portions",
    "portion",
    "more",
    "just",
    "only",
    "make",
    "set",
    "change",
    "quantity",
    "update",
    "in",
    "am",
    "is",
    "are",
    "be",
    "do",
    "does",
    "have",
    "has",
    "some",
    "any",
    "can",
    "could",
    "you",
    "your",
    "id",
    "d",
    "wanted",
}


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


def parse_quantity_word(value: str) -> int | None:
    value = value.strip().lower()
    if value.isdigit():
        return int(value)
    return NUMBER_WORDS.get(value)


def extract_quantity(message: str) -> int | None:
    text = normalize(message)
    match = re.search(
        r"\bfor\s+(one|two|three|four|five|six|seven|eight|nine|ten|twenty|\d+)\b", text
    )
    if match:
        return parse_quantity_word(match.group(1))
    match = re.search(
        r"\b(?:order|get|add|want|bring|send)\s+(\d+)\s+(?!min|mins|minutes|rupees|rs|inr)",
        text,
    )
    if match:
        return parse_quantity_word(match.group(1))
    match = re.search(
        r"\b(\d+)\s+(?=(?:paneer|chicken|mutton|veg|egg|prawn|biryani|dish|servings?|plates?|bowls?|portions?)\b)",
        text,
    )
    if match:
        return parse_quantity_word(match.group(1))
    return None


def extract_max_total(message: str) -> float | None:
    text = normalize(message)
    patterns = (
        r"(?:under|below|less\s+than|max(?:imum)?|budget(?:\s+of)?|within|up\s+to|upto|<=|≤)\s*(?:₹|rs\.?|inr)?\s*(\d+(?:\.\d+)?)(?!\s*(?:min|mins|minutes|km|rating|stars?))",
        r"(?:₹|rs\.?|inr)\s*(\d+(?:\.\d+)?)",
    )
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            value = float(match.group(1))
            if value > 0:
                return value
    return None


def extract_eta(message: str) -> int | None:
    text = normalize(message)
    match = re.search(
        r"(?:arrives?|deliver(?:y|ed)?|eta)\s+(?:in\s+|within\s+)?(\d+)\s*(?:min|mins|minutes)",
        text,
    )
    if match:
        return int(match.group(1))
    match = re.search(r"(\d+)\s*(?:min|mins|minutes)\s*(?:eta|delivery|or less)", text)
    return int(match.group(1)) if match else None


def extract_exclude_allergens(message: str) -> list[str]:
    text = normalize(message)
    found: list[str] = []
    negative_markers = ("no ", "without ", "free", "allergic to ", "allergy to ", "avoid ", "no-")
    for allergen, words in ALLERGEN_KEYWORDS.items():
        for word in words:
            match = re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", text)
            if match:
                window = text[max(0, match.start() - 24) : match.end() + 12]
                if any(marker in window for marker in negative_markers):
                    found.append(allergen)
                    break
    return sorted(set(found))


def extract_requested_diet(message: str) -> str | None:
    text = normalize(message)
    if "jain" in text:
        return "jain"
    if (
        "non-veg" in text
        or "nonveg" in text
        or "non veg" in text
        or "chicken" in text
        or "mutton" in text
        or "prawn" in text
        or "fish" in text
    ):
        return "nonveg"
    if "eggetarian" in text or "egg" in text:
        return "eggetarian"
    if "vegetarian" in text or re.search(r"\bveg\b", text):
        return "veg"
    return None


def extract_cuisine(message: str) -> str | None:
    text = normalize(message)
    for hints, cuisine in CUISINE_HINTS:
        if any(hint in text for hint in hints):
            return cuisine
    return None


def extract_restaurant(message: str) -> str | None:
    match = re.search(
        r"\bfrom\s+(.+?)(?:\s*,|\s+and\s+(?:get|order)|$)",
        message.strip(),
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    value = match.group(1).strip(" .,!?")
    if not value or value.lower() in {"menu", "here", "there"}:
        return None
    return value


def extract_dish_query(message: str, restaurant: str | None) -> tuple[str | None, str | None]:
    text = message
    if restaurant:
        text = re.sub(re.escape(restaurant), " ", text, flags=re.IGNORECASE)
    text = normalize(text)
    # Remove price/ETA numbers and allergen/diet phrases.
    tokens = re.findall(r"[a-z0-9]+", text)
    kept: list[str] = []
    for token in tokens:
        if token.isdigit():
            continue
        if token in STOPWORDS:
            continue
        if token in {
            "peanut",
            "peanuts",
            "groundnut",
            "dairy",
            "milk",
            "gluten",
            "wheat",
            "soy",
            "soya",
            "egg",
            "eggs",
            "shellfish",
            "prawn",
            "prawns",
            "shrimp",
            "crab",
            "tree",
            "nut",
            "nuts",
            "almond",
            "cashew",
        }:
            # Keep food-defining words such as prawn or egg when they are the dish.
            if token in {"prawn", "prawns", "egg", "eggs"} and not any(
                marker in text for marker in ("allergic", "allergy", "without", "no ")
            ):
                kept.append(token)
            continue
        kept.append(token)
    if not kept:
        return None, None
    query = " ".join(kept)
    return query, query


def is_ambiguous(intent: UserIntent) -> bool:
    if intent.action != "order" and intent.action != "browse":
        return False
    criteria = (
        intent.cuisine,
        intent.restaurant,
        intent.query,
        intent.dish,
        intent.spicy,
        intent.light,
        intent.dessert,
        intent.requested_diet,
        bool(intent.exclude_allergens),
    )
    return not any(criteria)


def parse_intent(message: str) -> UserIntent:
    raw = message.strip()
    text = normalize(raw)
    intent = UserIntent(message=raw)

    # Approval and decline phrases are explicit user signals. The executor still
    # requires pending server-side preview state before any order can be placed.
    approval_words = (
        "yes",
        "yep",
        "yeah",
        "ok",
        "okay",
        "confirm",
        "confirmed",
        "approve",
        "approved",
        "go ahead",
        "place it",
        "place the order",
        "order it",
        "do it",
        "i approve",
    )
    approved = any(
        re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", text)
        for word in approval_words
    )
    blocked = any(
        word in text
        for word in ("cancel", "remove", "track", "preview", "make it", "change")
    )
    if approved and not blocked:
        intent.action = "approve"
        return intent
    if text in {"no", "nope", "not now", "stop", "dont", "don't", "decline"} or text.startswith(
        "no "
    ):
        intent.action = "decline"
        return intent

    uuid_pattern = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    order_uuid = re.search(uuid_pattern, text)
    if order_uuid:
        intent.order_id = order_uuid.group(0)

    if re.search(
        r"\b(track|where is my order|order status|status of my order|track my order)\b", text
    ):
        intent.action = "track"
        return intent
    if re.search(r"\bcancel\b", text) and ("order" in text or intent.order_id):
        intent.action = "cancel_order"
        return intent
    if re.search(r"\b(clear|empty)\s+(?:my\s+)?cart\b|\bremove everything\b|\bstart over\b", text):
        intent.action = "clear_cart"
        return intent
    if re.search(
        r"\b(preview|review\s+(?:my\s+)?order|checkout|show\s+(?:me\s+)?(?:the\s+)?(?:order|preview))\b",
        text,
    ):
        intent.action = "preview"
        return intent

    # Quantity edits such as "make it two" or "change quantity to 3".
    edit_patterns = (
        r"\bmake\s+(?:it|that|them)\s+(one|two|three|four|five|six|seven|eight|nine|ten|twenty|\d+)\b",
        r"\b(?:change|set|update)\s+(?:the\s+)?quantity(?:\s+of\s+(.+?))?\s+to\s+(\d+)\b",
        r"\b(?:change|set|update)\s+(?:the\s+)?(.+?)\s+to\s+(\d+)\b",
        r"\b(?:i\s+want|give\s+me|add)\s+(one|two|three|four|five|six|seven|eight|nine|ten|twenty|\d+)\s+more\b",
        r"\b(one|two|three|four|five|six|seven|eight|nine|ten|twenty|\d+)\s+more\b",
        r"^\s*(\d+)\s*$",
    )
    for index, pattern in enumerate(edit_patterns):
        match = re.search(pattern, text)
        if match:
            if index == 0:
                qty = parse_quantity_word(match.group(1))
                intent.action = "edit_quantity"
                intent.quantity = qty
                return intent
            if index == 1:
                qty = parse_quantity_word(match.group(2))
                intent.action = "edit_quantity"
                intent.quantity = qty
                intent.target_dish = (
                    match.group(1).strip() if match.lastindex and match.group(1) else None
                )
                return intent
            if index == 2:
                qty = parse_quantity_word(match.group(2))
                intent.action = "edit_quantity"
                intent.quantity = qty
                intent.target_dish = match.group(1).strip()
                return intent
            qty = parse_quantity_word(match.group(1))
            intent.action = "edit_quantity"
            intent.quantity = qty
            return intent

    swap_match = re.search(
        r"\b(?:swap|replace|change)\s+(?:the\s+)?(.+?)\s+(?:for|with|to)\s+(.+?)\s*$",
        text,
    )
    if swap_match:
        intent.action = "swap_item"
        intent.target_dish = swap_match.group(1).strip(" .,!?")
        hint = swap_match.group(2).strip(" .,!?")
        intent.replacement_hint = hint
        intent.less_spicy = any(
            word in hint for word in ("less spicy", "milder", "mild", "less spice")
        )
        if not any(
            word in hint for word in ("something", "anything", "less spicy", "milder", "mild")
        ):
            intent.dish = hint
        return intent

    remove_match = re.search(r"\b(?:remove|delete|take out|drop)\s+(?:the\s+)?(.+?)\s*$", text)
    if remove_match:
        intent.action = "remove_item"
        target = remove_match.group(1).strip(" .,!?")
        if target not in {"it", "them", "item", "that"}:
            intent.target_dish = target
        return intent

    # Main order / browse intent.
    intent.action = "order"
    intent.restaurant = extract_restaurant(raw)
    text_without_restaurant = (
        normalize(re.sub(re.escape(intent.restaurant), " ", raw, flags=re.IGNORECASE))
        if intent.restaurant
        else text
    )
    intent.cuisine = extract_cuisine(text_without_restaurant)
    intent.query, intent.dish = extract_dish_query(raw, intent.restaurant)
    intent.quantity = extract_quantity(raw)
    intent.max_total = extract_max_total(raw)
    intent.max_eta_minutes = extract_eta(raw)
    intent.spicy = bool(re.search(r"\b(spicy|spice|hot)\b", text_without_restaurant))
    intent.light = bool(re.search(r"\b(light|lighter)\b", text_without_restaurant))
    intent.dessert = intent.cuisine == "Desserts"
    intent.exclude_allergens = extract_exclude_allergens(raw)
    intent.requested_diet = extract_requested_diet(raw)
    if intent.cuisine == "Biryani" and intent.query:
        # Keep biryani in the query; it is the dish name too.
        pass
    intent.ambiguous = is_ambiguous(intent)
    if intent.ambiguous:
        intent.action = "clarify"
    return intent


def find_allergen_terms_in_text(message: str) -> set[str]:
    text = normalize(message)
    found: set[str] = set()
    for allergen, words in ALLERGEN_KEYWORDS.items():
        if any(re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", text) for word in words):
            found.add(allergen)
    return found
