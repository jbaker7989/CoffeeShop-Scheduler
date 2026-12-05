"""Shared priced-premium contract between the compliance engine and the CP-SAT solver.

The compliance engine prices *per-assignment* premiums inline and returns them on
``LegalityVerdict.premiums`` (one candidate, one shift). Some Fair Workweek premiums are
inherently **schedule- or crew-scoped** — a clopening is a *pair* of shifts on consecutive
days, a schedule-change premium compares a posted baseline against a changed shift — so they
cannot be decided from a single candidate. Those are emitted as :class:`PremiumQuote`
obligations carrying a stable ``identity`` the solver turns into a cost term over the
assignment variables that identity names.

Producers: CS-021g (clopening ``pair`` quotes) and CS-021b (schedule-change ``change``
quotes). Consumer: CS-091 (``agents/scheduler/objective.py``), which prices any quote
regardless of which rule produced it. This module is deliberately dependency-free so both
the ``compliance`` and ``agents.scheduler`` packages can import it without a cycle.
"""

from __future__ import annotations

from dataclasses import dataclass

# Scope governs how the solver interprets ``identity`` and builds the cost term.
#   per_assignment — identity is a single (employee_id, slot_index) assignment var
#   pair           — identity names two assignment vars whose joint selection triggers the premium
#                    (clopening: close on day D + open on day D+1)
#   workday        — one obligation per employee per civil workday (e.g. spread of hours)
#   crew           — scoped to a crew/location rather than one employee
#   change         — a schedule change measured against a posted-schedule baseline
PREMIUM_SCOPES = frozenset({"per_assignment", "pair", "workday", "crew", "change"})


@dataclass(frozen=True, slots=True)
class PremiumQuote:
    """A priced, solver-ready premium obligation with a stable identity.

    ``amount_cents`` is integer cents so the CP-SAT objective never carries a float or a
    ``Decimal``. ``consent_required`` records whether employee consent governs the
    *legality* of the underlying arrangement; it never removes the premium — pricing is
    independent of consent (NYC §20-1231 / §20-1222: "you do not give up your right to
    premium pay when you agree to a schedule change").
    """

    rule_id: str
    amount_cents: int
    scope: str
    identity: tuple
    consent_required: bool = False

    def __post_init__(self) -> None:
        if not self.rule_id:
            raise ValueError("PremiumQuote requires a non-empty rule_id")
        if self.scope not in PREMIUM_SCOPES:
            raise ValueError(
                f"PremiumQuote scope {self.scope!r} not in {sorted(PREMIUM_SCOPES)}"
            )
        # bool is an int subclass; reject it so a stray flag cannot masquerade as a price.
        if isinstance(self.amount_cents, bool) or not isinstance(self.amount_cents, int):
            raise ValueError("PremiumQuote amount_cents must be an int (solver-ready cents)")
        if self.amount_cents < 0:
            raise ValueError("PremiumQuote amount_cents must be non-negative")
        if not isinstance(self.identity, tuple):
            raise ValueError("PremiumQuote identity must be a tuple (stable obligation key)")
        if not self.identity:
            raise ValueError("PremiumQuote identity must be non-empty")
