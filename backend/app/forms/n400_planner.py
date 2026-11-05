"""Filing date planner: when can this applicant safely file, and what would a trip do to that date?

Uses the same day counts as the filing analysis. "Clean" means no absence in the statutory period is
over 180 days. "With rebuttal" allows absences of 181 to 364 days, which are presumed to break
continuity unless the applicant proves otherwise.
"""

from __future__ import annotations

from datetime import date, timedelta

from pydantic import BaseModel

from ..schema import Profile
from .n400 import Eligibility as E, N400Answers
from .n400_analysis import (
    BREAK_DAYS, CONTINUOUS, EARLY_FILING_DAYS, PRESUMPTION_DAYS, REQUIREMENTS, Absence, _add_months, _add_years, _mdy,
    _overlap, _parse, _state_residence_start, absences_from, presence_in_period,
)

MAX_YEARS_AHEAD = 8


class PlannedTrip(BaseModel):
    date_left_us: str | None = None
    date_returned_us: str | None = None


def _constraints(p: Profile, basis: E, years: int, lpr: date) -> list[dict]:
    """Dates fixed by the facts, whatever the trips are."""
    out = [{"label": f"{years} years as a resident, less the 90-day early filing window",
            "date": _add_years(lpr, years) - timedelta(days=EARLY_FILING_DAYS)}]
    if dob := _parse(p.date_of_birth):
        out.append({"label": "Turns 18", "date": _add_years(dob, 18)})
    if start := _state_residence_start(p):
        out.append({"label": "3 months living in the filing state", "date": _add_months(start, 3)})
    if basis == E.SPOUSE_OF_CITIZEN and p.spouse:
        if married := _parse(p.spouse.date_of_marriage):
            out.append({"label": "3 years of marriage", "date": _add_years(married, 3)})
        if became := _parse(p.spouse.date_became_citizen):
            out.append({"label": "Spouse a citizen for 3 years", "date": _add_years(became, 3)})
    return out


def _longest_in_period(absences: list[Absence], day: date, years: int, lpr: date) -> int:
    start = max(_add_years(day, -years), lpr)
    end = day - timedelta(days=1)
    return max((_overlap(a.first_day_abroad, a.last_day_abroad, start, end) for a in absences), default=0)


def _abroad_on(absences: list[Absence], day: date) -> bool:
    return any(a.left <= day <= a.back for a in absences)


def _first_date(start: date, absences: list[Absence], years: int, required: int, lpr: date, limit: int) -> date | None:
    for offset in range(366 * MAX_YEARS_AHEAD):
        day = start + timedelta(days=offset)
        if (not _abroad_on(absences, day) and presence_in_period(absences, day, years, lpr)[0] >= required
                and _longest_in_period(absences, day, years, lpr) <= limit):
            return day
    return None


def _scenario(absences: list[Absence], constraints: list[dict], today: date, years: int, required: int, lpr: date,
              not_before: date | None = None) -> dict:
    start = max([today, *(c["date"] for c in constraints), *([not_before] if not_before else [])])
    clean = _first_date(start, absences, years, required, lpr, PRESUMPTION_DAYS)
    rebuttal = _first_date(start, absences, years, required, lpr, BREAK_DAYS - 1)
    reasons = [c["label"] for c in constraints if c["date"] == start and start > today]
    if clean and clean > start:
        if presence_in_period(absences, start, years, lpr)[0] < required:
            reasons.append(f"Enough days in the US ({required} needed)")
        if _longest_in_period(absences, start, years, lpr) > PRESUMPTION_DAYS:
            reasons.append("A long trip leaving the statutory period")
        if _abroad_on(absences, start):
            reasons.append("Being back in the US")
    if clean and not reasons:
        reasons.append("Nothing on file is holding this back")
    return {
        "clean_date": clean.isoformat() if clean else None,
        "rebuttal_date": rebuttal.isoformat() if rebuttal and rebuttal != clean else None,
        "reasons": reasons,
    }


def plan(profile: Profile, answers: N400Answers, trip: PlannedTrip | None = None, today: date | None = None) -> dict:
    today = today or date.today()
    p, basis = profile, answers.eligibility
    lpr = _parse(p.date_became_permanent_resident)
    missing = [label for label, value in (("basis of eligibility", basis), ("resident date", lpr)) if not value]
    if missing:
        return {"ready": False, "message": f"Enter the {' and '.join(missing)} to see the earliest filing date."}
    if basis not in REQUIREMENTS:
        return {"ready": False, "message": "This basis of eligibility has service-based or waived rules, so no date is calculated."}

    years, required = REQUIREMENTS[basis]
    absences = absences_from(p)
    constraints = _constraints(p, basis, years, lpr)
    current = _scenario(absences, constraints, today, years, required, lpr)
    result = {
        "ready": True,
        "statutory_years": years,
        "days_required": required,
        "constraints": sorted(
            [{"label": c["label"], "date": c["date"].isoformat()} for c in constraints], key=lambda c: c["date"], reverse=True),
        "current": current,
        "with_trip": None,
        "notes": [],
        "authority": {"label": CONTINUOUS[0], "url": CONTINUOUS[1]},
    }
    if not trip or not (trip.date_left_us or trip.date_returned_us):
        return result

    left, back = _parse(trip.date_left_us), _parse(trip.date_returned_us)
    if not left or not back:
        result["notes"].append({"severity": "verify", "text": "Enter both trip dates to see the effect."})
        return result
    if back <= left:
        result["notes"].append({"severity": "critical", "text": "The return date must be after the departure date."})
        return result

    planned = Absence(len(absences), left, back)
    all_trips = [*absences, planned]
    result["with_trip"] = _scenario(all_trips, constraints, today, years, required, lpr)
    after = _scenario(all_trips, constraints, today, years, required, lpr, not_before=back + timedelta(days=1))
    result["with_trip"]["after_return_date"] = after["clean_date"]
    result["with_trip"]["rebuttal_after_return_date"] = after["rebuttal_date"]
    notes = result["notes"]
    days = planned.days
    if any(left <= a.back and a.left <= back for a in absences):
        notes.append({"severity": "verify", "text": "This trip overlaps a trip already listed."})
    if days >= BREAK_DAYS:
        notes.append({"severity": "critical", "text": f"{days} days abroad breaks continuous residence unless Form N-470 is approved."})
    elif days > PRESUMPTION_DAYS:
        notes.append({"severity": "critical", "text": f"{days} days abroad is presumed to break continuous residence."})
    elif days >= 150:
        notes.append({"severity": "verify", "text": f"{days} days abroad is close to the 180-day limit, so a change of plans could push it over."})

    filing = _parse(answers.planned_filing_date)
    clean = result["with_trip"]["clean_date"]
    if not filing and clean and date.fromisoformat(clean) < left:
        notes.append({"severity": "risk", "text": "Filing before leaving is possible, but residence must continue from filing "
                      "until the oath, so a long absence can still lead to denial, and it could clash with biometrics or the "
                      "interview."})
    if filing:
        if left <= filing <= back:
            notes.append({"severity": "critical", "text": f"The planned filing date, {_mdy(filing)}, falls during this trip."})
        elif filing < left:
            notes.append({"severity": "risk", "text": f"The trip starts after the planned filing date, {_mdy(filing)}. Residence must "
                          "continue from filing until the oath, so a long absence can still lead to denial, and it could "
                          "clash with biometrics or the interview."})
        else:
            with_trip = result["with_trip"]["clean_date"]
            if with_trip and filing < date.fromisoformat(with_trip):
                notes.append({"severity": "critical", "text": f"With this trip, the planned filing date of {_mdy(filing)} is too early. "
                              f"The earliest clean date is {_mdy(date.fromisoformat(with_trip))}."})
    return result
