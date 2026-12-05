"""Produce schedule-scoped premium obligations once per solve from injected compliance evidence.

Clopening pairs (CS-021g) come from the week's solver inputs; schedule changes (CS-021b) are
injected by the publish/re-plan workflows. Both are priced here, independently of per-candidate
legality, into :class:`PremiumQuote`s the solver objective (CS-091) prices.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from contracts.premium import PremiumQuote

from .engine import (
    CHANGE_PREMIUM_RULE,
    CLOPEN_RULE_ID,
    ComplianceConfigError,
    Proposal,
    Snapshot,
    evaluate,
    judge,
)


def schedule_scoped_premium_quotes(
    inputs: Any,
    legality: Any = None,
    *,
    schedule_changes: Iterable[tuple[Snapshot, Proposal]] = (),
) -> tuple[PremiumQuote, ...]:
    """Produce clopening (``pair``) and schedule-change (``change``) quotes for this solve.

    Clopening pairs are priced from ``inputs.clopening_evaluations``; schedule changes from the
    injected ``schedule_changes`` (owned by the publish/re-plan workflows). Consent stays a solver
    constraint; projections never become attendance evidence.
    """
    quotes: dict[tuple, PremiumQuote] = {}

    # CS-021g: clopening pairs from the week's solver inputs. Price what each scenario would cost
    # if worked; the projection never becomes attendance evidence.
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

    # CS-021b: injected schedule changes quoted against their scoped snapshots.
    for snapshot, proposal in schedule_changes:
        if proposal.schedule_change_event is None:
            continue
        rules = [rule for rule in snapshot.rules if rule.rule_id == CHANGE_PREMIUM_RULE]
        if not rules:
            continue
        for result in judge(replace(snapshot, rules=rules), proposal).binding:
            if result.result != "PREMIUM":
                continue
            quote = PremiumQuote(
                result.rule_id, int(result.premium_cost_usd) * 100, "change", result.premium_identity,
            )
            prior = quotes.setdefault(quote.identity, quote)
            if prior != quote:
                raise ComplianceConfigError(f"{quote.rule_id} has conflicting prices for one change")

    return tuple(quotes.values())
