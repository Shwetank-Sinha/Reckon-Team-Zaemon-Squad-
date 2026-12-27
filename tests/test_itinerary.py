"""Exercise compound travel through the optimized chat entry point."""

import contextlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend import engine, ingest
from backend.config import POLICIES_PATH
from tests.eval_models import PolicyAwareMockModels


SCREENSHOT_PROMPT = (
    "i have 5 week trip to australia bangladesh and india , i am going to be "
    "staying 3 weeks in india aand 1 week each in australia and bangladesh"
)


class ItineraryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "test.db"
        self.client = SimpleNamespace(models=PolicyAwareMockModels())
        ingest.ingest_policies(POLICIES_PATH, self.db, client=self.client)

    def ask(self, query, session="test"):
        return engine.answer_query(query, session, db_path=self.db, client=self.client)

    def assert_partial(self, result):
        answer = result["answer"]
        for expected in ("Australia (Band A · 1 week)", "Bangladesh (Band C · 1 week)",
                         "India · 3 weeks", "$220/night", "$120/night", "$75/day", "$40/day",
                         "Which Indian city", "Department Head + Finance"):
            self.assertIn(expected, answer)
        self.assertNotIn("Combined cap", answer)
        self.assertNotIn("Subtotal", answer)
        self.assertEqual({engine.section_number(s["content"]) for s in result["sources"]}, {"1.1", "1.6"})
        self.assertEqual(result["tokens"]["prompt"], 0)
        self.assertGreater(result["costs"]["stage_04_retrieval"], 0)
        self.assertFalse(result["cache_hit"])

    def test_screenshot_and_city_followup(self):
        result = self.ask(SCREENSHOT_PROMPT)
        self.assert_partial(result)
        self.assertEqual(engine.get_session_state("test", self.db), result["session_state"])
        followup = self.ask("Mumbai")["answer"]
        for expected in ("Mumbai (Metro · 3 weeks)", "₹6,500/night", "$220/night", "$120/night"):
            # Existing formatters omit thousands separators on whole INR values.
            self.assertIn(expected.replace(",", ""), followup.replace(",", ""))
        self.assertNotIn("Combined cap", followup)

    def test_reordered_legs_and_vague_duration(self):
        self.assert_partial(self.ask(
            "One week each in Bangladesh and Australia, and three weeks in India. Five weeks total."
        ))
        result = self.ask("I'll spend two weeks in Japan and a few days in India. What are the hotel limits?")
        self.assertIn("$220/night", result["answer"])
        self.assertNotIn("Meals cap", result["answer"])
        self.assertIn("Which Indian city", result["answer"])

    def test_hotel_only_and_swapped_quantities(self):
        first = self.ask("Five nights in Sydney and three nights in Mumbai, hotel only.")
        next_turn = self.ask("Three nights in Sydney and five nights in Mumbai, without meals.")
        for result, usd, inr in ((first, 1100, 19500), (next_turn, 660, 32500)):
            self.assertIn(engine._fmt_usd(usd), result["answer"])
            self.assertIn(engine._fmt_inr(inr), result["answer"])
            self.assertIn("Combined cap", result["answer"])
            self.assertNotIn("Meals cap", result["answer"])
            self.assertFalse(result["cache_hit"])
        days = self.ask("Five days in Sydney and three days in Mumbai, hotel only.")
        self.assertNotIn("Combined cap", days["answer"])

    def test_separate_nights_and_meal_days(self):
        answer = self.ask("Three hotel nights and four meal days in Sydney, then two hotel nights in Mumbai.")["answer"]
        self.assertIn("$75/day (§1.6) × 4 = $300", answer)
        self.assertIn(engine._fmt_inr(13000), answer)
        self.assertNotIn("₹1200/day", answer)

    def test_unknown_destination_and_conflicting_total(self):
        answer = self.ask("Two nights in Sydney and two nights in Springfield, hotel only.")["answer"]
        self.assertIn("$220/night", answer)
        self.assertIn("which city and country", answer.lower())
        self.assertNotIn("Combined cap", answer)
        answer = self.ask("Five weeks total, one week in Australia and three weeks in India.")["answer"]
        self.assertIn("durations conflict", answer)
        self.assertNotIn("Combined cap", answer)

    def test_session_isolation_topic_switch_and_reset(self):
        self.ask(SCREENSHOT_PROMPT)
        self.assertNotIn("Australia", self.ask("Mumbai", "other")["answer"])
        self.ask("What is the payroll settlement SLA?")
        self.assertNotIn("Australia", self.ask("Mumbai")["answer"])
        self.ask(SCREENSHOT_PROMPT)
        engine.reset_session_or_all("test", db_path=self.db)
        self.assertNotIn("Australia", self.ask("Mumbai")["answer"])

    def test_unknown_policy_is_not_a_default_rate(self):
        with contextlib.closing(ingest.get_connection(self.db)) as conn, conn:
            conn.execute("DELETE FROM chunks WHERE content LIKE '%| 1.6 %'")
        result = self.ask(SCREENSHOT_PROMPT)
        self.assertIn("could not be verified", result["answer"])
        self.assertNotIn("$220/night", result["answer"])
