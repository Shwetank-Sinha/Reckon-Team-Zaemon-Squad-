"""Private, thread-local travel slots. Store facts and bounded summaries, never a transcript."""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

try:
    from backend import understanding
except ImportError:
    import understanding


def single_trip(context: dict) -> dict | None:
    """Allow an ordinary destination lookup to become a calculation on a later turn."""
    places = context.get("places", [])
    if len(places) != 1 or context.get("intent") == "compare" or context.get("awaiting_place"):
        return None
    counts = {key: context[key] for key in ("night", "day", "week") if key in context}
    if "meal_day" in context:
        counts["meal_days"] = context["meal_day"]
    scope = context.get("category", "hotel")
    return {"legs": [{"location": places[0], "counts": counts}], "conflict": False,
            "hotel_only": scope == "hotel", "meals_only": scope == "meals",
            "meals_requested": scope != "hotel", "needs_review": False,
            "wants_total": True, "rates_only": False}


def scope(trip: dict) -> str:
    if trip.get("meals_only"):
        return "meals"
    if trip["hotel_only"] or (not trip.get("meals_requested") and all(
            "night" in leg["counts"] and "meal_days" not in leg["counts"] for leg in trip["legs"])):
        return "hotel"
    return "both"


def describe(trip: dict, memory: dict, query: str) -> None:
    """Derive a compact summary from known entities. Never copy arbitrary user text."""
    names = [leg["location"] for leg in trip["legs"]]
    mentioned = [name for name in understanding.locations(query) if name in names]
    if len(names) == 1:
        memory["active_entity"] = names[0]
    elif mentioned:
        memory["active_entity"] = mentioned[0] if len(mentioned) == 1 else None
    else:
        memory.setdefault("active_entity", None)
    facts = []
    for leg in trip["legs"]:
        place = leg["location"] if leg["location"] in understanding.LOCATIONS else "unknown destination"
        counts = leg["counts"]
        units = {"night": "nights", "day": "travel days", "week": "weeks", "meal_days": "meal days"}
        values = ", ".join(f"{counts[k]} {unit}" for k, unit in units.items() if k in counts)
        facts.append(f"{place.title()} ({values})" if values else place.title())
    memory["conversation_summary"] = "; ".join(facts)
    memory["calculation_scope"] = scope(trip)
    memory.setdefault("actual_expenses", {})
    memory.setdefault("previous_calculation", None)
    memory.setdefault("approval_context", {})
    memory.setdefault("missing_information", {})
    memory["context_confidence"] = "needs_clarification" if memory["missing_information"] else "clear"


def remember_single(context: dict, amount: float | None = None) -> dict:
    """Start fresh on a single-city lookup, including a switch to a different city."""
    trip = single_trip(context)
    if not trip:
        return {k: v for k, v in context.items() if k != "memory"}
    memory = {}
    describe(trip, memory, "")
    if amount is not None:
        memory["previous_calculation"] = {"scope": scope(trip), "inr": amount}
    return {**context, "memory": memory}


def apply_edit(reference: dict, edit: dict) -> dict:
    trip = deepcopy(reference)
    if edit["kind"] == "count":
        for leg in trip["legs"]:
            if leg["location"] == edit["place"]:
                leg["counts"][edit["key"]] = edit["value"]
        if edit["key"] == "meal_days":
            trip.update(hotel_only=False, meals_requested=True)
    elif edit["kind"] == "scope":
        category = edit["scope"]
        trip.update(hotel_only=category == "hotel", meals_only=category == "meals",
                    meals_requested=category != "hotel")
    if edit["kind"] in ("scope", "count", "approval", "report"):
        trip.update(wants_total=True, rates_only=False)
    return trip


def correction(text: str, memory: dict) -> str:
    """Normalize edit verbs before the existing unit and destination parser."""
    text = re.sub(r"\beligible meal days?\b", "meal days", text)
    text = re.sub(r"\bdays? (?:of|for) meals?\b", "meal days", text)
    text = re.sub(r"\b(?:for )?(?:both (?:cities|destinations)|each (?:city|destination))$", "each", text)
    text = re.sub(r"^(?:actually|sorry|instead|correction)[,:]?\s+", "", text)
    text = re.sub(r"^(?:please )?(?:make|change|update|correct)\s+", "", text)
    text = re.sub(r"\s+(?:instead|please)$", "", text)
    text = re.sub(r"\s+to\s+(?=\d)", " ", text)
    entity = memory.get("active_entity")
    if entity:
        text = re.sub(r"^(?:it|that|there)\s+", entity + " ", text)
        text = re.sub(r"\s+there$", " in " + entity, text)
    if set(memory.get("missing_information", {})) == {"eligible meal days"}:
        # A direct reply to the meal-day question can omit the word "meal".
        text = re.sub(r"(?<!meal )(?<!eligible )\bdays?\b", "meal days", text)
    return re.sub(r"^(?:it|that)\s+", "", text)


_MONEY = re.compile(r"(?<![\w.-])(₹|\$|inr|rs\.?|usd)\s*(\d{1,3}(?:,\d{2,3}){1,3}|\d{1,10})(?:\.(\d{1,2}))?(?![.,]\d|\w)")
_SCOPE = {
    "both": r"(?:also )?(?:include|add|count|with|plus) (?:the )?(?:meals?|per diem|food)(?: too| as well)?|meals? too|both hotels? and meals?",
    "hotel": r"(?:remove|exclude|without|no) (?:the )?(?:meals?|per diem|food)|(?:just|only) hotels?|hotels? only",
    "meals": r"(?:just|only) meals?|meals? only|(?:exclude|without|remove) hotels?",
}


def action(text: str, trip: dict, memory: dict) -> dict[str, Any] | None:
    """Recognize tightly scoped edits. More complex policy questions go to retrieval."""
    names = [leg["location"] for leg in trip["legs"]]
    places = understanding.locations(text)
    if any(p not in names for p in places) or re.search(r"\b(?:another|new|different) trip\b", text):
        return None
    pending = memory.get("pending_update")
    if pending and len(places) == 1 and text in (places[0], "in " + places[0], "for " + places[0]):
        return {**pending, "place": places[0]}
    if pending and pending["kind"] == "expense" and re.fullmatch(r"(?:(?:per |a |each )(?:night|day)|total|in total)", text):
        return {**pending, "unit": text.split()[-1]}
    for category, pattern in _SCOPE.items():
        if re.fullmatch(pattern, text):
            return {"kind": "scope", "scope": category}
    if re.fullmatch(r"(?:what (?:is|was|are|were) |show (?:me )?|remind me (?:of )?)?(?:my |the )?"
                    r"(?:actual (?:costs?|expenses?|spend)|expenses(?: so far)?)|"
                    r"how much (?:have i|did i) (?:spent|spend)(?: so far)?", text):
        return {"kind": "expenses"}
    if re.fullmatch(r"(?:what(?:'s| is) |show (?:me )?)?(?:my |the )?(?:trip summary|itinerary|trip details)", text):
        return {"kind": "summary"}
    if re.fullmatch(r"(?:how much (?:did it change|more|less)(?: is that)?|what(?:'s| is) the difference|what changed)", text):
        return {"kind": "difference"}
    if re.fullmatch(r"who (?:approves|must approve|needs to approve)(?: (?:this|that|it|my|the)(?: total| claim| trip)?)?"
                    r"|what approvals? (?:do i need|is required)|(?:what is )?(?:my |the )?approval status", text):
        return {"kind": "approval"}
    report = re.fullmatch(r"(?:my |the )?(manager|finance(?: head)?|department head|vp|cfo) "
                          r"(?:has )?(approved|rejected|declined)(?: (?:it|this|the trip|my trip|the claim|my claim))?", text)
    if report:
        return {"kind": "report", "role": report[1], "status": report[2]}
    # Explicit percentages are hypothetical. Never write them as an expense.
    percent = re.search(r"(?<![\d.-])(\d{1,3}(?:\.\d{1,2})?)\s*%", text)
    if (percent and text.count("%") == 1 and re.search(r"\b(?:exceed\w*|over|above|higher)\b", text)
            and re.search(r"\b(?:hotel|room|nightly)\b", text)
            and not re.search(r"\b(?:gst|tax|meals?|inclusive|below|under|less|not)\b|[₹$]", text)):
        if "there" in text.split() and not places and memory.get("active_entity"):
            places = [memory["active_entity"]]
        return {"kind": "overage", "percent": float(percent[1]), "places": places or names}
    amounts = list(_MONEY.finditer(text))
    if (len(amounts) != 1 or len(places) > 1
            or not re.search(r"\b(?:i (?:paid|spent|was charged)|cost me)\b", text)
            or re.search(r"\b(?:if|would|could|might|not|never|didn't|gst|tax|plus|inclusive|personal|alcohol|"
                         r"cab|flight|receipt|invoice|including|excluding|refund|tomorrow|split|duplicate)\b|%", text)):
        return None
    hotel, meals = understanding.expense_categories(text)
    if hotel == meals:
        return None
    match = amounts[0]
    unit = re.search(r"(?:/|\bper |\beach |\ba )(night|day)\b|\b(total)\b", text)
    place = places[0] if places else names[0] if len(names) == 1 else None
    if not place and re.search(r"\bthere\b", text):
        place = memory.get("active_entity")
    return {"kind": "expense", "place": place, "category": "hotel" if hotel else "meals",
            "currency": "USD" if match[1] in ("$", "usd") else "INR",
            "amount": float(match[2].replace(",", "") + "." + (match[3] or "0")),
            "unit": (unit[1] or unit[2]) if unit else None}


def first_expense(text: str, context: dict, reference: dict | None) -> tuple[dict | None, dict]:
    """A reported price can be the first known fact about a destination."""
    if not _MONEY.search(text):
        return None, {}
    places = understanding.locations(text)
    if len(places) != 1 or reference and any(leg["location"] == places[0] for leg in reference["legs"]):
        return None, {}
    trip = single_trip(context)
    if not trip or trip["legs"][0]["location"] != places[0]:
        return None, {}
    expense = action(text, trip, {})
    if not expense or expense["kind"] != "expense":
        return None, {}
    return apply_edit(trip, {"kind": "scope", "scope": expense["category"]}), expense


def prompt_context(text: str, trip: dict, memory: dict) -> dict:
    """Only pass the relevant, structured facts on contextual Gemini turns."""
    names = {leg["location"] for leg in trip["legs"]}
    places = understanding.locations(text)
    if (not set(places) <= names or not names <= understanding.LOCATIONS
            or re.search(r"\b(?:payroll|payout|settlement|another|different|new trip|compare|versus|mileage)\b", text)):
        return {}
    if not re.search(r"\b(?:there|these|those|both|my trip|the trip|my stay|my hotel|my claim|it|that|this)\b", text):
        return {}
    if not re.search(r"\b(?:receipts?|invoice|lost|gst|tax|over|exceed\w*|cost|expenses?|eligible|claim|hotel|meals?|"
                     r"lodging|stay|filing|reimburse\w*|approv\w*|trip|visa|insurance|booking|flight|nights?|"
                     r"spend|spent|paid|limit|cap|budget|cheaper|expensive|covered|included|allowed)\b", text):
        return {}
    context = {"trip": memory["conversation_summary"], "scope": memory["calculation_scope"]}
    if memory.get("active_entity") and re.search(r"\b(?:there|that city|that destination)\b", text):
        context["focus"] = memory["active_entity"]
    if re.search(r"\b(?:expenses?|cost|paid|spend|spent|claim|over|tax|gst)\b", text) and memory.get("actual_expenses"):
        targets = places or ([context["focus"]] if context.get("focus") else names)
        context["reported_expenses"] = {k: v for k, v in memory["actual_expenses"].items() if k in targets}
    reported = memory.get("approval_context", {}).get("reported")
    if reported and re.search(r"\bapprov\w*", text):
        context["reported_approvals"] = reported
    return context
