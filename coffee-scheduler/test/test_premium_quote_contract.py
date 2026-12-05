"""CS-091 Phase 0 — the shared PremiumQuote contract and its inert solver seam.

These are offline unit tests pinning the frozen contract (fail-closed validation) and the
objective seam's two invariants: no quotes → no terms (byte-identical objective), and a quote
present → fail closed (never silently dropped) until CS-091 implements the pricing.

Run: python3 -m unittest test.test_premium_quote_contract
"""
import unittest
from types import SimpleNamespace

from agents.scheduler.objective import ObjectiveError, schedule_scoped_premium_parts
from compliance.premium_quotes import schedule_scoped_premium_quotes
from contracts.premium import PREMIUM_SCOPES, PremiumQuote


class PremiumQuoteContract(unittest.TestCase):
    # spec: F11.ac70 — typed contract validates fail-closed.
    def test_valid_quote_roundtrips(self):
        quote = PremiumQuote(
            rule_id="NYC-FWW-CLOPEN", amount_cents=10000, scope="pair",
            identity=("t", "emp", "2026-01-05", "2026-01-06"), consent_required=True,
        )
        self.assertEqual(quote.amount_cents, 10000)
        self.assertEqual(quote.scope, "pair")
        self.assertTrue(quote.consent_required)
        self.assertFalse(
            PremiumQuote("R", 0, "change", ("k",)).consent_required  # default
        )

    def test_scope_catalogue(self):
        self.assertEqual(
            PREMIUM_SCOPES, {"per_assignment", "pair", "workday", "crew", "change"}
        )

    def test_empty_rule_id_rejected(self):
        with self.assertRaises(ValueError):
            PremiumQuote(rule_id="", amount_cents=1, scope="pair", identity=("k",))

    def test_unknown_scope_rejected(self):
        with self.assertRaises(ValueError):
            PremiumQuote(rule_id="R", amount_cents=1, scope="nope", identity=("k",))

    def test_non_int_amount_rejected(self):
        with self.assertRaises(ValueError):
            PremiumQuote(rule_id="R", amount_cents=1.5, scope="pair", identity=("k",))

    def test_bool_amount_rejected(self):
        # bool is an int subclass; a stray flag must not masquerade as a price.
        with self.assertRaises(ValueError):
            PremiumQuote(rule_id="R", amount_cents=True, scope="pair", identity=("k",))

    def test_negative_amount_rejected(self):
        with self.assertRaises(ValueError):
            PremiumQuote(rule_id="R", amount_cents=-1, scope="pair", identity=("k",))

    def test_non_tuple_identity_rejected(self):
        with self.assertRaises(ValueError):
            PremiumQuote(rule_id="R", amount_cents=1, scope="pair", identity=["k"])

    def test_empty_identity_rejected(self):
        with self.assertRaises(ValueError):
            PremiumQuote(rule_id="R", amount_cents=1, scope="pair", identity=())


class StubProducer(unittest.TestCase):
    # spec: F11.ac71 — producer is inert in Phase 0.
    def test_producer_yields_nothing(self):
        self.assertEqual(schedule_scoped_premium_quotes(inputs=object()), ())


class ObjectiveSeam(unittest.TestCase):
    # spec: F11.ac71 — no quotes means no terms; a quote present fails closed, never dropped.
    def test_no_quotes_no_terms(self):
        model = SimpleNamespace(premium_quotes=())
        self.assertEqual(schedule_scoped_premium_parts(model, targets={}), [])

    def test_quote_present_fails_closed(self):
        quote = PremiumQuote(rule_id="NYC-FWW-CLOPEN", amount_cents=10000,
                             scope="pair", identity=("emp", 0, 1))
        model = SimpleNamespace(premium_quotes=(quote,))
        with self.assertRaises(ObjectiveError):
            schedule_scoped_premium_parts(model, targets={})


if __name__ == "__main__":
    unittest.main()
