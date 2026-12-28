"""Local spelling repair and compact travel references for optimized chat."""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher, get_close_matches
from functools import lru_cache
from typing import Any

from babel import Locale

try:
    from backend import config
except ImportError:
    import config


# CLDR supplies names only. Policy §1.6 assigns other recognized foreign
# destinations to Band C after the explicit A/B and domestic rules.
COUNTRIES = frozenset(
    name.lower() for code, name in Locale.parse("en").territories.items()
    if len(code) == 2 and code not in {"EU", "EZ", "UN", "XA", "XB", "ZZ", "HK"}
)
LOCATIONS = COUNTRIES.union(config.BAND_A_LOCATIONS, config.BAND_B_LOCATIONS, config.BAND_C_LOCATIONS,
                            config.METRO_CITIES, config.TIER2_CITIES)
PLACE = "|".join(map(re.escape, sorted(LOCATIONS, key=lambda name: (-len(name), name))))
_PLACE_PATTERN = re.compile(rf"(?<![\w-])(?:{PLACE})(?![\w-])", re.I)
_ALIASES = {"america": "united states", "bangalore": "bengaluru", "calcutta": "kolkata", "gurgaon": "gurugram",
            "cochin": "kochi", "mysore": "mysuru", "vizag": "visakhapatnam"}
_SHORT_FORMS = {
    "goin": "going", "gonna": "going to", "wht": "what", "whats": "what is",
    "wanna": "want to", "pls": "please", "plz": "please", "wit": "with",
    "wth": "with", "cmpr": "compare", "compair": "compare", "vs": "versus",
    "nite": "night", "nites": "nights", "ngts": "nights", "accomodation": "accommodation",
    "htl": "hotel", "budgt": "budget", "reimb": "reimbursement", "nrs": "NPR",
    "meel": "meal", "nitee": "night", "comparision": "comparison",
}
_TERMS = frozenset("""
    hotel hotels meals meal nightly nights night accommodation budget reimbursement
    reimburse approval approve approves receipt receipts invoice payout payroll
    allowance travel lodging compare comparison difference versus limit limits
    eligible eligibility international domestic policy policies without excluding
    submission transfer mileage airfare invoices reimbursements allowances payment payments
    approved approvals transfers compared
""".split())
_COMPACT_PLACES = {name.replace(" ", ""): name for name in LOCATIONS if " " in name}
_VOCABULARY = sorted(_TERMS | _COMPACT_PLACES.keys() | {name for name in LOCATIONS if name.isalpha() and len(name) >= 5})
_PLACE_PARTS = {word for place in _COMPACT_PLACES.values() for word in place.split() if len(word) >= 3}
_PLACE_PREFIXES = {place[:2] for place in _COMPACT_PLACES if len(place) >= 8}
_PLACE_WORDS = re.compile(r"\b[a-z]+(?:[ -]+[a-z]+){1,2}\b", re.I)
_KEEP = frozenset("""
    above about after again amount another around asked before better bill bills
    business chain claim claims company costs could daily dates deals delay detail
    different does employee expense expenses final first flight flights food
    going guest higher history hostel hours ignore india last later leave less
    light lower might money months need never other over paid personal previous
    price prior private right rules salary same share should single split spent
    staying statement their there these those three today total trip under
    what where which while within would write wrong yours
""".split())


def locations(text: str) -> list[str]:
    """Keep mention order and collapse spelling aliases for the same destination."""
    names = (match[0].lower() for match in _PLACE_PATTERN.finditer(text))
    return list(dict.fromkeys(_ALIASES.get(name, name) for name in names))


@lru_cache(maxsize=1024)
def _repair(word: str) -> str:
    if word in _SHORT_FORMS:
        return _SHORT_FORMS[word]
    if word in _COMPACT_PLACES:
        return _COMPACT_PLACES[word]
    if word in _KEEP or word in _TERMS or word in LOCATIONS or word in _PLACE_PARTS or not 4 <= len(word) <= 18:
        return word
    # Short tokens need a unique, close match. Never expand country codes or IDs.
    matches = get_close_matches(word, _VOCABULARY, n=2, cutoff=0.80 if len(word) >= 5 else 0.88)
    if not matches:
        return word
    candidate = matches[0]
    best = SequenceMatcher(None, word, candidate)
    if len(matches) == 2 and matches[1].rstrip("s") != candidate.rstrip("s"):
        if best.ratio() - SequenceMatcher(None, word, matches[1]).ratio() < 0.04:
            return word
    edits = sum(max(end - start, stop - begin) for tag, start, end, begin, stop
                in best.get_opcodes() if tag != "equal")
    if edits > 1 and not (edits == 2 and (len(word) >= 8 or sorted(word) == sorted(candidate))):
        return word
    if len(word) <= 6 and word[0] != candidate[0]:
        return word
    return _COMPACT_PLACES.get(candidate, candidate)


def _repair_place_phrases(text: str) -> str:
    """Check overlapping spans, preserving prepositions and comparison connectors."""
    result = []
    start = 0
    for word in re.finditer(r"\b[a-z]+\b", text, re.I):
        if word.start() < start:
            continue
        phrase = _PLACE_WORDS.match(text, word.start())
        if not phrase:
            continue
        parts = list(re.finditer(r"[a-z]+", phrase[0].lower()))
        first = parts[0][0]
        for size in range(len(parts), 1, -1):
            last = parts[size - 1]
            if first not in _PLACE_PARTS and last[0] not in _PLACE_PARTS and first[:2] not in _PLACE_PREFIXES:
                continue
            compact = "".join(part[0] for part in parts[:size])
            corrected = _repair(compact)
            if corrected not in LOCATIONS or len(corrected.split()) != size:
                continue
            original = phrase[0][:last.end()]
            result.extend((text[start:phrase.start()], original if original.lower() == corrected else corrected))
            start = phrase.start() + last.end()
            break
    return "".join(result) + text[start:]


def normalize(text: str) -> str:
    def replace(match: re.Match) -> str:
        word = match[0].lower()
        fixed = _repair(word)
        return match[0] if fixed == word else fixed

    text = re.sub(r"\b[a-zA-Z]+\b", replace, _repair_place_phrases(text))
    text = re.sub(r"\b(\d{1,3})\s*dys\b", r"\1 days", text, flags=re.I)
    text = re.sub(r"\b(\d{1,3})\s*(?:nts|nites?)\b", r"\1 nights", text, flags=re.I)
    return re.sub(r"\b(\d{1,3})(days?|nights?)\b", r"\1 \2", text, flags=re.I)


@dataclass
class TravelQuery:
    text: str
    context: dict[str, Any]
    question: str = ""
    show_rates: bool = False


_COMPARE = re.compile(r"\b(?:compare[ds]?|comparison|versus|difference|cheaper|more expensive)\b")
_HOTEL = re.compile(r"\b(?:hotels?|stay|lodging|accommodation|room)\b")
_MEAL = re.compile(r"\b(?:meals?|per diem|food)\b")
_NO_MEALS = re.compile(r"\b(?:without|no|exclude|excluding)\s+(?:meals?|food|per diem)\b")
_BUDGET = re.compile(r"\b(?:budget|travel allowance|how much can i spend)\b")
_OTHER = re.compile(r"\b(?:receipts?|invoice|payout|payroll|filing|lost|claim|gst|tax|billed|spent|"
                    r"approval|approves?|personal|alcohol|visa|flight|cab|transit|mileage|airport)\b")
_COUNT = re.compile(r"\b(\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
                    r"[\s-]+(?:(?:eligible|business|hotel)\s+)?(meal days?|days?|nights?|weeks?)\b")
_NUMBERS = "zero one two three four five six seven eight nine ten eleven twelve".split()


def expense_categories(text: str) -> tuple[bool, bool]:
    """Distinguish similar questions about different travel expenses."""
    return bool(_HOTEL.search(text)), bool(_MEAL.search(text))


def _quantities(text: str) -> dict[str, int]:
    counts = {}
    text = re.sub(r"\bdays? (?:of|for) meals?\b", "meal days", text)
    text = re.sub(r"\bmeals? (?:for |on )?(?:all )?(\d+) days?\b", r"\1 meal days", text)
    for value, unit in _COUNT.findall(text):
        number = int(value) if value.isdigit() else _NUMBERS.index(value)
        counts[unit.rstrip("s").replace(" ", "_")] = number
    return counts


def _comparison(text: str, context: dict[str, Any], places: list[str],
                previous: dict[str, Any]) -> TravelQuery:
    """Only substitute a previous destination when there is a single referent."""
    lower = text.lower().strip(" .!?")
    prior = previous.get("places", [])
    implicit = (re.search(r"\b(?:it|its|this|that|there|same)\b", lower)
                or re.search(r"\bcompare\s+(?:(?:the|my|hotel|meals?|budget|rates?|caps?)\s+)*(?:with|to)\b", lower)
                or re.match(r"^(?:with|to|versus)\b", lower)
                or previous.get("awaiting_place") and re.fullmatch(PLACE, lower)
                or not re.search(r"\b(?:with|to|versus|and|between)\b", lower))
    if len(places) == 1 and len(prior) == 1 and places != prior and implicit:
        places = prior + places
    elif not places and len(prior) == 2 and re.search(r"\b(?:both|them|these|those)\b", lower):
        places = prior
    context["intent"] = "compare"
    context["places"] = places or prior
    if len(places) != 2 or "india" in places:
        context["awaiting_place"] = True
        known = context["places"]
        if len(known) == 1 and known[0] != "india":
            question = f"Which destination should I compare with {known[0].title()}?"
        else:
            question = "Which two destinations should I compare? For India, please give the city."
        return TravelQuery(text, context, question)
    units = [unit.rstrip("s") for _, unit in _COUNT.findall(lower)]
    if len(set(units)) < len(units):
        for key in ("night", "day", "week", "meal_day"):
            context.pop(key, None)
        return TravelQuery(text, context, "Which duration should I use for both destinations?")
    return TravelQuery(text, context, show_rates=True)


def resolve(text: str, previous: dict[str, Any]) -> TravelQuery:
    """Bind short follow-ups to one prior travel request, never to the transcript."""
    text = normalize(text)
    lower = text.lower().strip(" .!?")
    places = locations(text)
    prior = previous.get("places", [])
    comparing = bool(_COMPARE.search(lower))
    hotel, meals = expense_categories(lower)
    budget = bool(_BUDGET.search(lower))
    bare_place = bool(re.fullmatch(rf"(?:(?:in|for|what about|how about|and|with) )?(?:{PLACE})", lower))
    counts = _quantities(lower)
    currencies = list(dict.fromkeys(re.findall(r"\b(?:inr|npr|usd)\b", lower)))
    awaiting_pair = previous.get("awaiting_place") and previous.get("intent") == "compare"
    if awaiting_pair and (len(places) == 2 or bare_place):
        comparing = True
    if _OTHER.search(lower) or (len(places) > 1 and not comparing):
        # Keep invoice and itinerary clauses intact for the existing specialized paths.
        context = {"places": places, "intent": "rates", **counts} if len(places) == 1 and (hotel or meals) else {}
        return TravelQuery(text, context)

    if not places and re.search(r"\b(?:metro|tier[ -]?[12]|band [abc])\b", lower):
        return TravelQuery(text, {})

    if not comparing and (hotel or meals or budget) and not places and re.search(
        r"\b(?:in|to|at)\s+(?!(?:the|a|my|an|inr|usd|npr|metro|tier|band|india)\b)[a-z]+[.!?]*$", lower
    ):
        intent = "budget" if budget else "meals" if meals else "hotel"
        return TravelQuery(text, {"intent": intent, "awaiting_place": True, **counts},
                           "Which city and country do you mean?")

    if previous.get("awaiting_place") and bare_place:
        comparing = previous["intent"] == "compare"
        if not comparing and previous["intent"] != "budget":
            text = f"{places[0]} {previous['intent']} limit?"
            if previous.get("night"):
                text = f"{previous['night']} nights in {places[0]} hotel"
            return TravelQuery(text, {**previous, "places": places, "awaiting_place": False})

    if comparing and not (places or prior or hotel or meals or budget):
        return TravelQuery(text, {})
    if not (comparing or hotel or meals or budget or places or counts or currencies):
        return TravelQuery(text, {})

    followup = not places or bare_place or (comparing and len(places) == 1)
    context = dict(previous) if followup else {}
    context.pop("awaiting_place", None)
    if counts:
        context.update(counts)
    if currencies:
        context["currencies"] = currencies
    quantity_reply = bool(counts and previous.get("intent") in ("budget", "compare") and not places)
    if _NO_MEALS.search(lower):
        context["category"] = "hotel"
    elif (hotel or meals or "night" in counts) and not quantity_reply:
        if not meals and (hotel or not budget):
            context["category"] = "hotel"
        elif hotel or "night" in counts:
            context["category"] = "both"
        else:
            context["category"] = "meals"
    elif budget:
        context["category"] = "both"

    if comparing:
        return _comparison(text, context, places, previous)
    if bare_place and previous:
        intent = previous.get("category", "hotel")
        if intent == "both" or previous.get("intent") in ("budget", "compare"):
            budget = True
        else:
            text = f"{places[0]} {intent} limit?"
            hotel = intent == "hotel"
    if places:
        context["places"] = places
    if budget and not (hotel or meals):
        context["intent"] = "budget"
    if not quantity_reply and (hotel or meals) and not (previous.get("intent") == "compare" and not places):
        context["intent"] = "hotel" if hotel else "meals"
    if context.get("intent") == "compare" and awaiting_pair:
        return _comparison(text, context, places, previous)
    if context.get("intent") in ("budget", "compare"):
        if not context.get("places") or "india" in context["places"]:
            context["awaiting_place"] = True
            return TravelQuery(text, context, "Which destination is this budget for? For India, please give the city.")
        return TravelQuery(text, context, show_rates=True)
    if not places and prior and len(prior) == 1 and (hotel or meals or counts):
        if counts and not (hotel or meals) and previous.get("intent") == "hotel":
            text = f"hotel for {text}"
        text = f"{text} in {prior[0]}"
    return TravelQuery(text, context)
