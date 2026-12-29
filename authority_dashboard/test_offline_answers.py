"""Regression checks for offline follow-ups against isolated policy and chat data."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from authority_dashboard.offline import LocalPolicy
from backend import engine, ingest
from backend.config import POLICIES_PATH


class OfflineAnswerTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(folder) / "engine.db"
        self.client = LocalPolicy()
        self.enterContext(patch("backend.engine.get_genai_client", side_effect=AssertionError))
        self.enterContext(patch("backend.ingest.get_genai_client", side_effect=AssertionError))
        ingest.ingest_policies(POLICIES_PATH, self.db, client=self.client)

    def dual(self, query, session="demo"):
        results = asyncio.run(engine.run_dual_chat(session, query, self.db, self.client))
        return results["baseline"], results["optimized"]

    def test_comparison_preserves_nights_and_asks_for_meal_days(self):
        self.dual("Compare the budgets for Nepal and Kolkata")
        for reply in self.dual("4 nights"):
            self.assertIn("$480", reply["answer"])
            self.assertIn("₹26,000", reply["answer"])
            self.assertIn("eligible meal days", reply["answer"])
            self.assertNotIn("Total cap", reply["answer"])
            self.assertNotIn("2.4", [engine.section_number(s["content"]) for s in reply["sources"]])
            self.assertEqual(reply["tokens"]["prompt"], 0)
        for reply in self.dual("5 meal days"):
            self.assertIn("Total cap $680", reply["answer"])
            self.assertIn("Total cap ₹32,000", reply["answer"])
        engine.reset_session_or_all("demo", db_path=self.db)
        for reply in self.dual("4 nights"):
            self.assertEqual(reply["model_used"], "clarification_prompt")
            self.assertFalse(reply["sources"])
        for reply in self.dual("Kolkata"):
            self.assertIn("₹26,000", reply["answer"])
            self.assertNotIn("Nepal", reply["answer"])

    def test_specific_rates_and_changes(self):
        for question, expected, wrong in [
            ("Mumbai hotel limit?", "₹6,500/night", "₹4,000"),
            ("Jaipur daily meals?", "₹900/day", "₹1,200"),
            ("Nepal hotel cap?", "$120/night", "$220"),
            ("4 nights in Kolkata", "₹26,000", "₹8,000"),
            ("Do I need a receipt for ₹400?", "UPI", "above ₹500"),
            ("When do I need a GST invoice?", "above ₹500", "overrun"),
            ("When will I be paid?", "7 business days", "mileage"),
        ]:
            with self.subTest(question=question):
                for reply in self.dual(question, question):
                    self.assertIn(expected, reply["answer"])
                    self.assertNotIn(wrong, reply["answer"])
                    self.assertTrue(reply["sources"])

    def test_unsupported_expense_is_not_evidence(self):
        for reply in self.dual("Can I claim a new laptop in Mumbai?"):
            self.assertFalse(reply["sources"])
            self.assertIn("couldn't find", reply["answer"])
        for reply in self.dual("Who approves my claim?"):
            self.assertIn("amount", reply["answer"])
        for reply in self.dual("25000"):
            self.assertIn("Finance Head", reply["answer"])
            self.assertNotIn("VP / CFO", reply["answer"])

    def test_local_cache_keeps_policy_edits_and_different_questions_separate(self):
        question = "Mumbai hotel limit?"
        self.dual(question)
        self.assertTrue(self.dual(question)[1]["cache_hit"])
        edited = self.db.with_name("changed.md")
        edited.write_text(POLICIES_PATH.read_text(encoding="utf8").replace("₹6,500", "₹6,750"), encoding="utf8")
        ingest.ingest_policies(edited, self.db, client=self.client)
        for reply in self.dual(question):
            self.assertFalse(reply["cache_hit"])
            self.assertIn("₹6,750", reply["answer"])
