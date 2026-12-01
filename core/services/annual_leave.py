"""Calculate earned statutory days for recorded continuous service.

Leave usage, carryover, service interruptions and additional contractual
entitlements are separate from this calculation.
"""
from calendar import monthrange
from datetime import date


def _anniversary(day: date, year: int) -> date:
    return date(year, day.month, min(day.day, monthrange(year, day.month)[1]))


def earned_annual_leave(start: date | None, as_of: date, birth: date | None = None) -> int:
    """Sum each full year's entitlement at that year's vesting date."""
    if start is None or start > as_of:
        return 0
    total = 0
    for year in range(start.year + 1, as_of.year + 1):
        vested = _anniversary(start, year)
        if vested > as_of:
            break
        service_year = year - start.year
        days = 14 if service_year <= 5 else 20 if service_year < 15 else 26
        if birth is not None and birth <= start:
            age = year - birth.year - (vested < _anniversary(birth, year))
            if age <= 18 or age >= 50:
                days = max(days, 20)
        total += days
    return total
