"""Offline GenAI boundary for engine tests and load_test.py.

This is an extractive stand-in, not a measurement of Gemini quality. It sees
only the production prompt. It has no access to the case table, policy file,
database, router, expected values or in-process session.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from types import SimpleNamespace

import numpy as np


def extract(pattern, text):
    match = re.search(pattern, text, re.I)
    return match[1] if match else ""


def as_int(value):
    return int(value.replace(",", "")) if value else 0


def decision(amount, matrix):
    """Read the upper bounds from the approval excerpt in the prompt."""
    automatic = extract(r"≤ ₹([\d,]+): Auto-approved", matrix)
    ranges = re.findall(r"₹[\d,]+ [–-] ₹([\d,]+):", matrix)
    if not automatic or len(ranges) != 2:
        return ""
    if amount <= as_int(automatic):
        label = "Auto-approved"
    elif amount <= as_int(ranges[0]):
        label = "Manager approval"
    elif amount <= as_int(ranges[1]):
        label = "Finance Head approval following Manager sign-off"
    else:
        label = "VP / CFO approval in addition to Manager and Finance review"
    return f"₹{amount:,} is {label}." if label == "Auto-approved" else f"₹{amount:,} requires {label}."


def respond(prompt):
    query = re.split(r"\n(?:Query|Current Question): ", prompt)[-1].lower()
    state = json.loads(extract(r"^State: (.+)", prompt) or "{}")
    context = re.split(r"(?:Retrieved )?Policies:\n", prompt)[-1].rsplit("\nQuery:", 1)[0]
    context = context.rsplit("\nCurrent Question:", 1)[0].replace("**", "")
    # Split both compact optimized excerpts and verbatim baseline chunks.
    sections = dict(re.findall(
        r"(?:^|\n)(?:- \[|[^\n]*?\[Policy Section: [^|]+\| )(\d+\.\d+)"
        r"(.*?)(?=\n(?:- \[\d+\.\d+\]|[^\n]*?\[Policy Section: )|\Z)",
        context, re.S | re.M,
    ))
    amount = state.get("amount") or as_int(extract(r"₹([\d,]+)", query))
    if isinstance(amount, float) and amount.is_integer():
        amount = int(amount)
    tier = state.get("city_tier")
    if not tier:
        cities = extract(r"Explicit List\): ([^.]+)", sections.get("1.1", ""))
        if cities:
            tier = "Metro" if any(city.strip().lower() in query for city in cities.split(",")) else "Tier-2"

    def rule(code, pattern):
        return extract(pattern, sections.get(code, ""))

    def cap(code, label):
        name = "Metro / Tier-1" if tier == "Metro" else tier
        if name:
            return rule(code, rf"{re.escape(name)} {label}: (₹[\d,]+/\w+)")
        return ""

    if tier and tier.startswith("Band "):
        limits = rule("1.6", tier + r" — .*?(Hotel cap [^.]+)")
        approval = rule("1.6", r"Mandatory Pre-Trip Approval: ([^.]+)")
        return f"{tier}. {limits}. {approval}."
    if "Verified calculation:" in prompt:
        details = [decision(amount, sections.get("2.1", ""))]
        if rule("2.4", r"(partial approval)"):
            details.append(f"Partial approval at {cap('1.2', 'Nightly Cap')}.")
        if "minibar" in query and rule("1.2", r"(minibar charges)"):
            details.append("Minibar charges are excluded.")
        if "personal" in query:
            details.append(rule("1.5", r"(written Manager approval prior to booking)"))
        return " ".join(details)
    if "lost receipt" in query:
        limit = rule("2.2", r"Lost receipts above ₹([\d,]+)")
        if limit and amount > as_int(limit):
            return f"₹{amount:,} is not reimbursable."
        return rule("2.2", r"Lost-Receipt Declaration Cap: ([^.]+)")
    if "screenshot" in query:
        limit = rule("2.2", r"Small Expenses \(≤ ₹([\d,]+)\)")
        if limit and amount <= as_int(limit):
            return f"UPI screenshot is accepted at ₹{amount:,} without a formal bill."
        if rule("2.2", r"(itemized GST tax invoice)"):
            return "UPI screenshot is insufficient. An itemized GST tax invoice is mandatory."
    if "split" in query:
        return rule("2.5", r"triggers (immediate [^.]+)")
    if "filing" in query:
        return rule("2.3", r"Submission Window: (.*?forfeited\.)")
    if "payout" in query:
        return rule("2.3", r"Payroll Settlement SLA: ([^.]+)")
    if "gym" in query and rule("2.5", r"(gym fees)"):
        return "Gym membership fees are not reimbursable."
    if "airport" in query and "transit" in query:
        return rule("1.4", r"(Airport / Railway Station Transfers: .+?₹[\d,]+/day)")
    if "alcohol" in query:
        return rule("1.3", r"Alcohol & Tobacco Exclusion: (Alcohol.+?strictly excluded)")
    if "approv" in query:
        return decision(amount, sections.get("2.1", ""))
    if "meal" in query:
        exclusion = rule("1.3", r"Alcohol & Tobacco Exclusion: (Alcohol.+?strictly excluded)")
        return f"{tier} meal cap is {cap('1.3', 'Daily Meal Cap')}. {exclusion}."
    if "hotel" in query or "stay" in query:
        return f"{tier} hotel cap is {cap('1.2', 'Nightly Cap')}."
    return "The reimbursement policies do not specify this."


class PolicyAwareMockModels:
    """Hashed word features with common synonyms, including the Bangalore alias."""

    synonyms = {
        "stay": "hotel", "accommodation": "hotel", "lodging": "hotel",
        "rate": "cap", "limit": "cap", "max": "cap", "maximum": "cap",
        "bangalore": "bengaluru", "approves": "approval", "approve": "approval",
        "meals": "meal", "nights": "night", "nightly": "night",
    }

    def embed_content(self, model, contents, config=None):
        vector = np.zeros(getattr(config, "output_dimensionality", 256), dtype=np.float32)
        for word in set(re.findall(r"[a-z0-9]+", contents.lower())):
            if word in {"a", "the", "of", "in", "is", "my", "what", "and", "for", "at"}:
                continue
            feature = self.synonyms.get(word, word)
            index = int.from_bytes(hashlib.sha256(feature.encode()).digest()[:4], "little")
            vector[index % len(vector)] = 0.5 if feature == "night" else 1.0
        return SimpleNamespace(embeddings=[SimpleNamespace(values=vector.tolist())])

    def generate_content(self, model, contents, config=None):
        answer = respond(contents) or "No matching policy excerpt."
        instruction = getattr(config, "system_instruction", "") or ""
        usage = SimpleNamespace(prompt_token_count=math.ceil(len(instruction + "\n" + contents) / 4),
                                candidates_token_count=math.ceil(len(answer) / 4))
        return SimpleNamespace(text=answer, usage_metadata=usage)
