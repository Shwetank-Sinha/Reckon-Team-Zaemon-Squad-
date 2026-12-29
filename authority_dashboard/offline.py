"""Run the local policy search and review inbox with persistent SQLite storage."""
import argparse
import hashlib
import os
import re
from pathlib import Path
from types import SimpleNamespace

import uvicorn

from backend.policy import policy_sections, section_number


def terms(text):
    return {word.removesuffix("s") for word in re.findall(r"\w+", text.casefold())
            if len(word) > 2 and word not in {"the", "for", "and", "can", "what", "how", "are", "with"}}


class LocalPolicy:
    """Local retrieval with scoped answers from the current indexed policy."""
    @property
    def models(self):
        return self

    def embed_content(self, model, contents, config):
        values = [0.0] * config.output_dimensionality
        for word in terms(contents):
            digest = hashlib.blake2s(word.encode(), digest_size=4).digest()
            values[int.from_bytes(digest, "little") % len(values)] += 1
        return SimpleNamespace(embeddings=[SimpleNamespace(values=values)])

    @staticmethod
    def resolve_request(request, state, previous, amount):
        # Import after run() sets the offline database path used by backend.config.
        from backend import understanding

        context = request.context
        if request.question or request.show_rates:
            return request
        text = request.text.lower().strip(" .!?")
        if previous.get("awaiting_amount") and re.fullmatch(r"(?:₹|rs\.?|inr)?\s*\d[\d,]*(?:\.\d{1,2})?", text):
            value = re.sub(r"^(?:₹|rs\.?|inr)\s*", "", text)
            return understanding.TravelQuery(f"Who approves ₹{value}?", {})
        if (re.search(r"\bwho approves?\b", text) and policy_sections(text, None) == ("2.1",)
                and amount is None):
            return understanding.TravelQuery(
                request.text, {"awaiting_amount": True},
                "What is the total eligible claim amount in INR? Approval depends on the combined claim.")
        places = context.get("places", [])
        if len(places) == 1:
            place = re.escape(places[0])
            if context.get("night") and re.fullmatch(
                    rf"(?:{place} (?:for )?)?(?:for )?\w+ (?:hotel )?nights?(?: (?:in |at )?{place})?", text):
                return understanding.TravelQuery(f"{context['night']} nights in {places[0]} hotel",
                                                 {**context, "intent": "hotel"})
            days = context.get("meal_day") or context.get("day")
            if days and context.get("intent") == "meals" and text == f"{places[0]} meals limit":
                return understanding.TravelQuery(f"{days} days of meals in {places[0]}", context)
        # A number of nights on its own is never a request about cap overruns.
        if context.get("night") and re.fullmatch(r"(?:for )?\w+ (?:hotel )?nights?", text):
            if state.get("city_tier"):
                return understanding.TravelQuery(f"hotel for {context['night']} nights", context)
            return understanding.TravelQuery(request.text, {**context, "intent": "hotel", "awaiting_place": True},
                                             "Which city or country is the hotel stay in?")
        if (context.get("intent") == "meals" and not context.get("places") and not state.get("city_tier")
                and not re.search(r"\b(?:metro|tier|band|client|alcohol|tobacco|carry)\b", text)):
            return understanding.TravelQuery(request.text, {**context, "awaiting_place": True},
                                             "Which city or country should I use for the meal cap?")
        return request

    @staticmethod
    def section_hints(query, tier):
        if re.search(r"\b(?:when|how long)\b.*\b(?:paid|payment|pay me|settled)\b", query, re.I):
            return ("2.3",)
        if re.search(r"\b(?:gst|invoices?|receipts?)\b", query, re.I) and not re.search(
                r"\b(?:hotel|room|split|fraud|altered|duplicate|foreign|currency|exchange)\b", query, re.I):
            return ("2.2",)
        return policy_sections(query, tier)

    def extract(self, query, chunks, tier=None, amount=None):
        """Select the applicable clause, keeping only supporting citations."""
        from backend import understanding

        text = query.casefold()
        hints = self.section_hints(query, tier)
        sections = {section_number(c["content"]): c for c in chunks}
        chunks.clear()

        def lines(code):
            body = sections.get(code, {}).get("content", "").partition("\n")[2]
            return [line.strip().removeprefix("- ") for line in body.splitlines() if line.strip()]

        def cite(code, answer):
            chunks.append(sections[code])
            return answer

        if hints == ("2.1",) and amount is not None and "$" not in text:
            for line in lines("2.1"):
                label, _, rule = line.replace("**", "").partition(":")
                bounds = [float(n.replace(",", "")) for n in re.findall(r"₹([\d,]+)", label)]
                if not bounds or not rule:
                    continue
                if ((label.startswith("≤") and amount <= bounds[0])
                        or (label.startswith(">") and amount > bounds[0])
                        or (len(bounds) == 2 and bounds[0] <= amount <= bounds[1])):
                    total = f"{amount:,.2f}".removesuffix(".00")
                    return cite("2.1", f"For a combined claim of **₹{total}**, {rule.strip()}")

        if hints == ("2.2",):
            if "lost" in text or "missing" in text:
                selected = [line for line in lines("2.2") if "lost" in line.casefold()]
            else:
                selected = [line for line in lines("2.2") if "lost" not in line.casefold()]
                if amount is not None and "$" not in text:
                    for line in selected:
                        limit = re.search(r"\(([>≤])\s*₹([\d,]+)\)", line)
                        if limit and (amount > float(limit[2].replace(",", ""))) == (limit[1] == ">"):
                            return cite("2.2", line)
            if selected:
                return cite("2.2", "\n".join("- " + line for line in selected))

        if hints == ("2.3",):
            payout = re.search(r"\b(?:paid|payment|pay me|payout|payroll|settled|settlement)\b", text)
            for line in lines("2.3"):
                if ("payroll" if payout else "submission") in line.casefold():
                    return cite("2.3", line)

        hotel, meals = understanding.expense_categories(text)
        if tier and (hotel or meals) and not re.search(
                r"\b(?:gst|excess|personal|client|alcohol|tobacco|carry|laundry|minibar|upgrades?|spa|"
                r"excluded|approval|invoices?|receipts?|spent|billed|overrun|split|fraud|duplicate)\b", text):
            places = understanding.locations(text)
            label = f"{places[0].title()} ({tier})" if len(places) == 1 else tier
            rates = []
            for wanted, unit, code in ((hotel, "night", "1.2"), (meals, "day", "1.3")):
                if not wanted:
                    continue
                if tier.startswith("Band "):
                    code = "1.6"
                for line in lines(code):
                    if not line.startswith("**" + tier):
                        continue
                    rate = re.search(rf"[₹$][\d,.]+/{unit}\b", line)
                    if rate:
                        rates.append(("Hotel" if unit == "night" else "Meals") + " **" + rate[0] + "**")
                        if sections[code] not in chunks:
                            chunks.append(sections[code])
                        break
            if rates:
                if "1.1" in sections and "1.1" in hints:
                    chunks.insert(0, sections["1.1"])
                return f"**{label}** — " + ". ".join(rates) + "."

        # Score individual rules. A generic word such as "claim" or "limit"
        # must not turn an unsupported expense into a confident policy answer.
        keywords = terms(text) - terms("claim reimbursement reimburse reimbursed policy expense eligible "
                                      "how much would should could have new get paid does limit cap need "
                                      "allowed company covered this that from per day night about will "
                                      "travel trip business when where only also please tell")
        if not hints:
            for place in understanding.locations(text):
                keywords -= terms(place)
        best, score = None, 0
        for code in hints or sections:
            for line in lines(code):
                overlap = keywords & terms(line)
                strength = 2 * len(overlap) + len(overlap & terms(line.partition(":")[0]))
                if strength > score:
                    best, score = (code, line), strength
        if best:
            return cite(*best)
        return "I couldn't find a matching rule in the local reimbursement policy. Please specify the expense and destination, or check with HR."


def run(port):
    directory = Path(__file__).resolve().parent / "private"
    os.environ["RECKON_DB_PATH"] = str(directory / "offline.db")
    os.environ.setdefault("RECKON_AUDIT_PATH", str(directory / "offline-audit.db"))
    from backend.main import app

    app.state.offline = True
    app.state.provider = LocalPolicy()
    uvicorn.run(app, host="127.0.0.1", port=port, access_log=False, proxy_headers=False)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=3360)
    run(parser.parse_args().port)


if __name__ == "__main__":
    main()
