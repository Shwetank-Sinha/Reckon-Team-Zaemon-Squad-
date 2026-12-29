"""Subsection dependencies and deterministic amounts for domestic expense questions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP


def section_number(content: str) -> str:
    heading = re.match(r"^\[Policy Section: [^|]+\| (\d+\.\d+)\b", content)
    return heading.group(1) if heading else ""


def transport_sections(query: str) -> tuple[str, ...]:
    """Keep transport modes distinct even when their routes and prices match."""
    text = query.casefold()
    sections = []
    if re.search(r"\b(?:flights?|airfare|air fare|air travel|air tickets?|flying|fly)\b", text):
        sections.append("1.7")
    if re.search(r"\b(?:local (?:travel|transport(?:ation)?|transit|conveyance)|ground transport|"
                 r"intra.city (?:business )?transit|cabs?|taxis?|auto.rickshaws?|buses|bus|trams?|metro (?:fare|ticket|ride)s?|"
                 r"(?:airport|station) transfers?)\b", text):
        sections.append("1.8")
    if re.search(r"\b(?:rail(?:way)?|trains?)\b(?! station)", text):
        sections.append("1.9")
    car = re.search(r"\b(?:cars?|vehicles?|mileage|two.wheelers?|four.wheelers?|fuel)\b",
                    text.replace("chair car", ""))
    road_cost = re.search(r"\b(?:tolls?|parking)\b", text)
    if car or (road_cost and not re.search(r"\b(?:upi|screenshots?|gst|receipts?)\b", text)):
        sections.append("1.10")
    return tuple(sections)


def policy_sections(query: str, tier: str | None) -> tuple[str, ...]:
    """Prefer complete sets of related rules over repeated hits on the same topic.

    Empty hints leave ranking to hybrid search. Numbers identify headings, never
    answer values. A named city needs classification; an explicit tier doesn't.
    """
    text = query.lower()

    def has(pattern: str) -> bool:
        return bool(re.search(rf"\b(?:{pattern})\b", text))

    hotel = has("hotel|nightly|stay|lodging|accommodation|room tariff")
    meals = has("meals?|per diem|food")
    modes = transport_sections(text)
    transit = bool(modes) or has("airport|transfers?|transit")
    approval = has("who approves?|approver|approval tier|approval required|approval matrix|combined claim|eligible total")
    if has("fraud|split|splits|splitting|duplicate|altered|alters|forged|falsified"):
        return ("2.5",)
    international = bool(tier and tier.startswith("Band ")) or has("international|overseas|abroad|bands? [abc]")
    if not modes and international and (hotel or meals or transit or has("visa|pre.trip|band|international")):
        return ("1.6",)
    if has("gym|spa|salon|fines?|cash tips?|entertainment") and not hotel:
        return ("2.5",)
    if has("alcohol|tobacco|vapes?") and not hotel and not meals:
        return ("1.3", "2.5")
    sections = []
    if international and modes:
        sections.append("1.6")
    elif hotel or meals:
        if not has("metro|tier.?(?:1|2)") and hotel and tier:
            sections.append("1.1")
        if hotel:
            sections.append("1.2")
        if meals:
            sections.append("1.3")
    elif has("tier|metro|classification"):
        sections.append("1.1")
    if transit and not international and (not modes or has("airport|station transfers?|mileage")):
        sections.append("1.4")
    if modes and not international and tier and "1.1" not in sections and any(code != "1.8" for code in modes):
        sections.append("1.1")
    # Domestic airport and station transfers already have their own per-leg rule.
    if not (modes == ("1.8",) and "1.4" in sections and not has("local travel|bands?")):
        sections.extend(modes)
    if has("personal(?! (?:car|vehicle))|mixed|extension|leave") and (hotel or transit or has("trip|travel")):
        sections.append("1.5")
    if approval or (has("approves?|approval|sign.off") and not has(
        "lost receipt|payout|payroll|pre.trip|pre.booking|final approval"
    )):
        sections.append("2.1")
    if has("receipts?|upi|screenshots?|gst bill|lost|invoice required|gst requirements?"):
        sections.append("2.2")
    if has("settlement|payout|payroll|sla|submit|submission|filed|filing|forfeited"):
        sections.append("2.3")
    if has("overrun|partial|over cap|above cap|exceeded|excess gst|minibar|inclusive of"):
        sections.append("2.4")
    if not sections and has("trip|itinerary|budget"):
        return ("1.1", "1.2", "1.6", "2.1")
    return tuple(sections)


def unsupported_question(query: str) -> bool:
    """Avoid treating a keyword such as 'travel' as evidence of an unrelated benefit or SLA."""
    text = query.lower()
    if re.search(r"\bvisa\b", text) and re.search(r"\b(?:processing|turnaround|appointment|wait time)\b", text):
        return True
    return bool(re.search(r"\b(?:broadband|home internet|pet relocation|pet transport|pet moving)\b", text))


@dataclass(frozen=True)
class Breakdown:
    eligible: Decimal
    employee: Decimal
    components: dict[str, Decimal]

    def render(self) -> str:
        def format_money(value: Decimal) -> str:
            return "₹" + f"{value:,.2f}".removesuffix(".00")

        lines = [f"**Eligible total: {format_money(self.eligible)}**",
                 f"- **Employee pays:** {format_money(self.employee)}"]
        lines.extend(f"- **{label}:** {format_money(value)}" for label, value in self.components.items())
        return "\n".join(lines)


def domestic_breakdown(query: str, tier: str | None, caps: dict[str, float]) -> Breakdown | None:
    """Compute unambiguous invoice arithmetic for the reasoning model.

    Unsupported combinations stay with the model. In particular do not multiply
    a whole invoice by its night count, assume every night is business, or
    apply an unstated GST rate.
    """
    if tier not in ("Metro", "Tier-2"):
        return None
    text = re.sub(r"(?<=\d),(?=\d)", "", query.lower())
    if not re.search(r"\b(?:hotel|stay|room)\b", text):
        return None
    nights = re.search(r"\b(\d+|one)\s+(business\s+)?nights?\b", text)
    if not nights:
        return None
    count = 1 if nights[1] == "one" else int(nights[1])
    if count <= 0:
        return None
    prefix = "metro" if tier == "Metro" else "tier2"
    rate = Decimal(str(caps[prefix + "_hotel"]))
    maximum = rate * count
    amounts = re.findall(r"₹\s*(\d+(?:\.\d+)?)", text)
    parts = {}
    if "airport" in text and "meal" in text:
        days = re.search(r"\b(\d+)\s+days?\s+(?:of\s+)?meals?", text)
        transfer = re.search(r"₹\s*(\d+(?:\.\d+)?)\s+airport (?:cab|taxi|transfer)", text)
        if (not days or not transfer or len(amounts) != 1 or "cap" not in text
                or "personal" in text or "alcohol" in text or "%" in text):
            return None
        cab = Decimal(transfer[1])
        allowed = min(cab, Decimal(str(caps["airport_leg"])))
        parts = {"Hotel": maximum, "Meals": int(days[1]) * Decimal(str(caps[prefix + "_meals"])),
                 "Airport cab": allowed}
        return Breakdown(sum(parts.values()), cab - allowed, parts)
    if not amounts or re.search(r"\b(?:meals?|transit|cab|flight|laundry|spa)\b", text):
        return None

    per_night = re.search(r"₹\s*(\d+(?:\.\d+)?)\s*(?:/|per )night\b", text)
    invoice = re.search(r"(?:billed|bill of|total of)\s*₹\s*(\d+(?:\.\d+)?)", text)
    if per_night and len(amounts) == 1 and "%" not in text:
        tariff = Decimal(per_night[1])
        personal = re.search(r"\b(\d+) personal nights?\b", text)
        if "personal" in text and not (personal and nights[2]):
            return None
        gross = tariff * (count + (int(personal[1]) if personal else 0))
        eligible = min(tariff, rate) * count
    elif invoice and not per_night and "personal" not in text:
        gross = Decimal(invoice[1])
        gst = re.search(r"inclusive of (\d+(?:\.\d+)?)% GST", text, re.I)
        excluded = re.search(r"including ₹\s*(\d+(?:\.\d+)?) (?:minibar|alcohol)", text)
        if gst and len(amounts) == 1 and count == 1 and "gstin" in text:
            fraction = Decimal(gst[1]) / 100
            base = gross / (1 + fraction)
            covered = min(base, maximum)
            tax = (covered * fraction).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            eligible = (covered + tax).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            parts = {"Eligible GST": tax, "Excess GST": (gross - base).quantize(Decimal("0.01")) - tax}
        elif excluded and len(amounts) == 2 and "%" not in text and (count == 1 or "equal" in text):
            eligible = min(gross - Decimal(excluded[1]), maximum)
        else:
            return None
    else:
        return None
    return Breakdown(eligible, gross - eligible, parts) if 0 <= eligible <= gross else None
