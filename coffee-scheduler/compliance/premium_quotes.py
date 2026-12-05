"""Produce schedule-scoped premium quotes independently of per-candidate legality."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from compliance.engine import CLOPEN_RULE_ID, ComplianceConfigError, evaluate
from contracts.premium import PremiumQuote


def schedule_scoped_premium_quotes(inputs: Any, legality: Any = None) -> tuple[PremiumQuote, ...]:
    """Price the clopening evaluations supplied with the week's solver inputs.

    Each (snapshot, proposal) describes a solver scenario with an opening and its week
    spans. Price what the scenario would cost if worked. Consent remains a solver
    constraint, and the projections never become attendance evidence.
    """
    quotes = {}
    for snapshot, proposal in getattr(inputs, "clopening_evaluations", ()):
        rules = tuple(rule for rule in snapshot.rules if rule.rule_id == CLOPEN_RULE_ID)
        if not rules:
            continue
        projected = replace(proposal, week_shifts=(
            None if proposal.week_shifts is None else
            [replace(span, worked=True) for span in proposal.week_shifts]
        ))
        # Evaluate only the clopening policy, including when the store has a meal-period opt-in.
        evaluation = evaluate(projected, snapshot=replace(snapshot, rules=rules, meal_period_policy=None))
        for result in evaluation.binding:
            if result.pair_identity is None:
                continue
            quote = PremiumQuote(
                rule_id=result.rule_id,
                amount_cents=int(result.premium_cost_usd * 100),
                scope="pair",
                identity=result.pair_identity,
                consent_required=True,
            )
            if quotes.setdefault(quote.identity, quote) != quote:
                raise ComplianceConfigError(f"conflicting amounts for clopening pair {quote.identity!r}")
    return tuple(quotes.values())
