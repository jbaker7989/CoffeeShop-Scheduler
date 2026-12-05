"""Producer of schedule/crew-scoped :class:`PremiumQuote` obligations.

Phase 0 ships the seam only: it yields nothing, so the solver objective is byte-identical
to today. The parallel stories fill it in:

* CS-021g — emit a ``pair``-scoped quote for a priced ``NYC-FWW-CLOPEN`` clopening, with a
  stable ``(tenant, employer, employee, dayD, dayD+1, rule_id)`` identity, regardless of
  consent.
* CS-021b — emit a ``change``-scoped quote for a priced ``NYC-FWW-CHANGE-PREMIUM`` schedule
  change, keyed by the changed shift against a posted-schedule baseline.

Keeping the producer separate from ``legality_from_compliance`` (which is strictly
per-candidate) lets CS-091 collect the schedule-scoped obligations once per solve.
"""

from __future__ import annotations

from typing import Any

from contracts.premium import PremiumQuote


def schedule_scoped_premium_quotes(inputs: Any, legality: Any = None) -> tuple[PremiumQuote, ...]:
    """Return every schedule/crew-scoped premium obligation for this solve.

    Phase 0: returns ``()``. CS-021g/CS-021b populate the clopening and change branches.
    """
    return ()
