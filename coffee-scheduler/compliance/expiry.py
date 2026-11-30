"""Warning tiers shared by waiver and employee credential validity."""

URGENT_EXPIRY_DAYS = 7
UPCOMING_EXPIRY_DAYS = 30


def upcoming_expiry_warning(days_until_expiry: int | None) -> str | None:
    if days_until_expiry is None or days_until_expiry <= 0:
        return None
    if days_until_expiry <= URGENT_EXPIRY_DAYS:
        return f"Action required: expires in {days_until_expiry} day(s)"
    if days_until_expiry <= UPCOMING_EXPIRY_DAYS:
        return f"Expires within {UPCOMING_EXPIRY_DAYS} days"
    return None
