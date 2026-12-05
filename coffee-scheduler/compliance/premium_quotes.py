"""Produce schedule-scoped obligations once per solve from injected compliance evidence."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from contracts.premium import PremiumQuote

from .engine import CHANGE_PREMIUM_RULE, ComplianceConfigError, Proposal, Snapshot, judge


def schedule_scoped_premium_quotes(
    inputs: Any,
    legality: Any = None,
    *,
    schedule_changes: Iterable[tuple[Snapshot, Proposal]] = (),
) -> tuple[PremiumQuote, ...]:
    """Quote injected changes against their scoped snapshots.

    The publish and re-plan workflows own the future source of `schedule_changes`.
    """
    quotes: dict[tuple, PremiumQuote] = {}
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
