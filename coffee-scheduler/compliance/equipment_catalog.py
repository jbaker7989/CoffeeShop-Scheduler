"""Approved, effective-dated equipment classification catalog for minor occupations (CS-021j).

A device key is cleared or barred for 14–15-year-olds only by an approved catalog record that names
its 29 CFR §570.34 (permitted) or §570.33 (prohibited) paragraph, an authoritative source URL and an
approval reference, for a half-open ``[effective_from, effective_to)`` period. Records come only from
the RLS-scoped ``minor_equipment_classifications`` table (migration 0057); requests cannot supply them.

Resolution fails closed: any key that is malformed, unknown, not in force, conflicting or backed by a
malformed record is ``UNKNOWN``, which the occupation rule treats as a denial. Record validation is
repeated here, independently of the database constraints, so a row that reaches the engine by any
other path cannot clear a device either. See docs/sdd-cs021j.md.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

KEY_PATTERN = re.compile(r"[a-z0-9]+(?:_[a-z0-9]+)*")
KEY_MAX_LENGTH = 64
# Surrounding whitespace that key normalization may strip: ASCII only, so a Unicode space (NBSP,
# ideographic space) is a malformed character rather than silently removed.
ASCII_WHITESPACE = " \t\n\r\x0b\x0c"
# Only the equipment-specific paragraphs reviewed for CS-021j may classify a device. §570.34(i)
# (kitchen machines such as coffee grinders and automatic coffee machines) is the one permitted
# equipment exception; §570.33(e) (power-driven machinery) is the one prohibition. A broad,
# unrelated paragraph such as §570.34(a) office work cannot clear a device. Adding a paragraph is a
# reviewed change to this map AND the migration's CHECK constraint.
CITATIONS = {
    "PERMITTED": frozenset({"29 CFR 570.34(i)"}),
    "RESTRICTED": frozenset({"29 CFR 570.33(e)"}),
}
SOURCE_HOSTS = frozenset({"www.ecfr.gov", "www.dol.gov", "www.federalregister.gov"})
# The one source-URL rule, shared verbatim with migration 0057's ``minor_equipment_source_url_wellformed``
# CHECK so a value the database accepts is exactly a value the resolver accepts: lowercase ``https``, an
# allow-listed host with no userinfo or port, then a ``/`` path of printable, non-space ASCII only. Any
# C0 control (U+0000-U+001F, including tab/newline), space, DEL (U+007F), C1 control or other non-ASCII
# character makes the record malformed. ``urlsplit`` alone is not enough: it silently strips leading C0
# controls and embedded tab/CR/LF, so a damaged URL could otherwise parse as a trusted one.
SOURCE_URL_PATTERN = re.compile(
    r"^https://(www\.ecfr\.gov|www\.dol\.gov|www\.federalregister\.gov)/[!-~]*$"
)
APPROVAL_MAX_LENGTH = 120


@dataclass(frozen=True)
class EquipmentClassification:
    """One approved classification of a device key for one reviewed operation and period."""

    tenant_id: str
    classification_id: str
    equipment_key: str
    operation_code: str
    classification: str
    cfr_citation: str
    source_url: str
    approval_reference: str
    approved_on: date
    effective_from: date
    effective_to: date | None


@dataclass(frozen=True)
class EquipmentResolution:
    """The outcome of resolving one device key on one date.

    ``status`` is ``APPROVED`` (with ``record``) or ``UNKNOWN`` (with ``record=None``) and ``reason``
    names why: ``approved``, ``malformed_key``, ``unknown_key``, ``malformed_record``,
    ``not_in_force`` or ``conflicting``.
    """

    equipment_key: str | None
    status: str
    reason: str
    record: EquipmentClassification | None = None

    @property
    def classification(self) -> str:
        return self.record.classification if self.record is not None else "UNKNOWN"


def normalize_equipment_key(raw) -> str | None:
    """Fold surrounding ASCII whitespace and ASCII case only; return None when the result is malformed.

    No punctuation, spacing, plural or alias rewriting: a legal decision must not depend on a fuzzy
    match, so ``automatic-coffee-machine`` is malformed rather than the approved
    ``automatic_coffee_machine``. Any non-ASCII character makes the key malformed BEFORE case folding,
    because ``str.lower`` folds compatibility characters into ASCII (U+212A KELVIN SIGN lowers to
    ``k``), which would let a look-alike key match an approved one.
    """
    if not isinstance(raw, str) or not raw.isascii():
        return None
    key = raw.strip(ASCII_WHITESPACE).lower()
    if len(key) > KEY_MAX_LENGTH or not KEY_PATTERN.fullmatch(key):
        return None
    return key


def _is_date(value) -> bool:
    """A calendar date exactly: ``datetime`` (a ``date`` subclass) and strings are malformed."""
    return type(value) is date


def _is_approval_reference(value) -> bool:
    """Non-blank printable ASCII with no surrounding whitespace, ≤ ``APPROVAL_MAX_LENGTH``."""
    return (
        isinstance(value, str) and 0 < len(value) <= APPROVAL_MAX_LENGTH and value.isascii()
        and value.isprintable() and value == value.strip(ASCII_WHITESPACE)
    )


def _is_source_url(value) -> bool:
    """Exactly ``SOURCE_URL_PATTERN`` (``fullmatch``, so ``$`` cannot accept a trailing newline)."""
    return isinstance(value, str) and SOURCE_URL_PATTERN.fullmatch(value) is not None


def _record_is_well_formed(record) -> bool:
    """Validate one catalog row independently of the database; never raises."""
    if type(record) is not EquipmentClassification:
        return False
    try:
        classification = record.classification
        citations = CITATIONS.get(classification) if isinstance(classification, str) else None
        return (
            isinstance(record.tenant_id, str) and record.tenant_id != ""
            and isinstance(record.classification_id, str) and record.classification_id != ""
            # ``isinstance`` first: ``normalize_equipment_key(None)`` is None, so a None field would
            # otherwise compare equal to its own normalization and pass.
            and isinstance(record.equipment_key, str)
            and normalize_equipment_key(record.equipment_key) == record.equipment_key
            and isinstance(record.operation_code, str)
            and normalize_equipment_key(record.operation_code) == record.operation_code
            and citations is not None
            and isinstance(record.cfr_citation, str) and record.cfr_citation in citations
            and _is_source_url(record.source_url)
            and _is_approval_reference(record.approval_reference)
            and _is_date(record.approved_on) and _is_date(record.effective_from)
            and (record.effective_to is None
                 or (_is_date(record.effective_to) and record.effective_to > record.effective_from))
        )
    except Exception:  # noqa: BLE001 — a damaged row must deny, never crash the verdict
        return False


def _record_key(record) -> str | None:
    """The normalized key a row describes, or None when the row has no readable key."""
    if type(record) is not EquipmentClassification:
        return None
    return normalize_equipment_key(record.equipment_key)


def resolve_equipment(catalog, raw_key, on: date | None) -> EquipmentResolution:
    """Resolve ``raw_key`` on ``on`` to exactly one approved, in-force record, else UNKNOWN.

    Records are matched by their normalized key so a stored key that is not already in canonical
    form is still caught as malformed for the key it was meant to describe. A malformed record for
    the key fails the whole lookup closed, even beside a valid one: catalog damage must not be
    papered over by picking the record that happens to parse. A missing ``on`` date fails closed
    rather than defaulting to today, because a historical shift must use its own date.
    """
    key = normalize_equipment_key(raw_key)
    if key is None:
        return EquipmentResolution(None, "UNKNOWN", "malformed_key")
    try:
        rows = tuple(catalog)
    except TypeError:
        return EquipmentResolution(key, "UNKNOWN", "malformed_record")
    # A row whose key cannot be read might describe this key, so it fails every lookup closed.
    keys = [_record_key(record) for record in rows]
    if any(row_key is None for row_key in keys):
        return EquipmentResolution(key, "UNKNOWN", "malformed_record")
    matches = [record for record, row_key in zip(rows, keys, strict=True) if row_key == key]
    if not matches:
        return EquipmentResolution(key, "UNKNOWN", "unknown_key")
    if not all(_record_is_well_formed(record) for record in matches):
        return EquipmentResolution(key, "UNKNOWN", "malformed_record")
    if not _is_date(on):
        return EquipmentResolution(key, "UNKNOWN", "not_in_force")
    in_force = [record for record in matches
                if record.effective_from <= on
                and (record.effective_to is None or on < record.effective_to)]
    if not in_force:
        return EquipmentResolution(key, "UNKNOWN", "not_in_force")
    if len(in_force) > 1:
        return EquipmentResolution(key, "UNKNOWN", "conflicting")
    return EquipmentResolution(key, "APPROVED", "approved", in_force[0])
